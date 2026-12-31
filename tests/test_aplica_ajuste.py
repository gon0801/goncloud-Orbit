"""Aplica y regresa ajustes de campana (BIDS 02, V.3): PG + MockTransport,
cero HTTP vivo. Patron de `test_api_write.py` (reversa_manual)."""

from __future__ import annotations

import copy
import datetime as dt
import json
import os
import socket
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path

import httpx
import psycopg
import pytest
from test_schema import _postgres_obligatorio_ausente, _test_dsn

from app import apply, apply_ajustes
from app.ads.campana_config import ConfigCampana
from app.ads.client import AdsApiError, AdsApiErrorMutacion
from app.ads.config import AdsCredentials
from app.campana_ajustes import (
    CambiarAjusteUbicacion,
    CambiarPresupuesto,
    LimitarFueraDeAmazon,
    planea_ajuste,
)

ROOT = Path(__file__).resolve().parents[1]
ORDEN = (
    "0001_initial.sql",
    "0002_apply.sql",
    "0060_bids02_base_lectura.sql",
    "0061_bids02_campana_config.sql",
    "0067_bids02_campana_ajuste.sql",
)
EXTERNA = "93529333080113"
PERFIL_MX_RAW = {
    "profileId": 101010,
    "countryCode": "MX",
    "currencyCode": "MXN",
    "accountInfo": {"type": "seller", "name": "Test MX", "validPaymentMethod": True},
}

_skip_db = pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)


@contextmanager
def _db(prefijo: str):
    from psycopg import sql as pgsql

    dsn = _test_dsn()
    db = f"{prefijo}_{socket.gethostname().lower()}_{os.getpid()}"
    admin = psycopg.connect(dsn, autocommit=True)
    conn = None
    try:
        admin.execute(pgsql.SQL("CREATE DATABASE {}").format(pgsql.Identifier(db)))
        conn = psycopg.connect(dsn, dbname=db, autocommit=True)
        conn.execute("SET TIME ZONE 'UTC'")
        for nombre in ORDEN:
            conn.execute((ROOT / "migrations" / nombre).read_text(encoding="utf-8"))
        yield conn
    finally:
        if conn is not None:
            conn.close()
        admin.execute(
            pgsql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(pgsql.Identifier(db))
        )
        admin.close()


def _vigente_config() -> ConfigCampana:
    return ConfigCampana(
        campana_externa=EXTERNA,
        presupuesto_diario=Decimal("100"),
        moneda="MXN",
        estrategia_puja="LEGACY_FOR_SALES",
        ajuste_top_pct=0,
        ajuste_resto_pct=0,
        ajuste_producto_pct=40,
        fuera_de_amazon=None,
    )


def _plan(conn, camp: int, ajuste):
    """Planea desde la vigente LEIDA (como la ruta: lo leido manda)."""
    from app.ads.campana_config import config_vigente

    return planea_ajuste(
        config_vigente(conn, camp), ajuste, campana_id=camp, plataforma="amazon_mx"
    )


def _siembra(conn, config: ConfigCampana | None = None) -> tuple[int, int]:
    """Campana MX ENABLED + una observacion de config. Devuelve
    (campana_id, config_id)."""
    from app.ads.campana_config import guarda_config

    camp = conn.execute(
        "INSERT INTO ad_entity (platform, kind, external_id) VALUES ('amazon_mx',"
        " 'campaign', %s) RETURNING id",
        (EXTERNA,),
    ).fetchone()[0]
    conn.execute(
        "INSERT INTO ad_entity_state (ad_entity_id, status, synced_at) VALUES"
        " (%s, 'ENABLED', now())",
        (camp,),
    )
    guarda_config(conn, "amazon_mx", [config or _vigente_config()], dt.datetime.now(dt.UTC))
    cfg = conn.execute(
        "SELECT id FROM ads_campana_config_observation WHERE ad_entity_id = %s", (camp,)
    ).fetchone()[0]
    return camp, cfg


def _creds_fake(monkeypatch) -> None:
    creds = AdsCredentials(
        client_id="fake-client-id",
        client_secret="fake-client-secret",
        refresh_token="fake-refresh-token",
    )
    monkeypatch.setattr(
        AdsCredentials, "from_secrets_dir", classmethod(lambda cls, *a, **kw: creds)
    )


def _payload_list(config: ConfigCampana) -> dict:
    """Payload con el shape del list de campanas para una config."""
    from app.ads.campana_config import cuerpo_put_campana

    return cuerpo_put_campana(config)


def _handler_campanas(remoto: dict, *, divergente: ConfigCampana | None = None):
    """Amazon mock: token + profiles MX + PUT campaigns (aplica al remoto)
    + readback por POST /sp/campaigns/list. Con `divergente`, el list
    devuelve otra config (Amazon no aplico)."""
    vistos: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.amazon.com":
            return httpx.Response(200, json={"access_token": "fake", "expires_in": 3600})
        vistos.append(request)
        path, metodo = request.url.path, request.method
        if metodo == "GET" and path == "/v2/profiles":
            return httpx.Response(200, json=[PERFIL_MX_RAW])
        if metodo == "PUT" and path == "/sp/campaigns":
            obj = json.loads(request.content)["campaigns"][0]
            remoto[str(obj["campaignId"])] = {k: v for k, v in obj.items() if k != "campaignId"}
            return httpx.Response(207, json={"campaigns": [{"code": "200"}]})
        if metodo == "POST" and path == "/sp/campaigns/list":
            ext = json.loads(request.content)["campaignIdFilter"]["include"][0]
            cuerpo = remoto[str(ext)]
            if divergente is not None:
                cuerpo = {k: v for k, v in _payload_list(divergente).items() if k != "campaignId"}
            return httpx.Response(200, json={"campaigns": [{"campaignId": str(ext), **cuerpo}]})
        raise AssertionError(f"request inesperado: {metodo} {path}")

    return handler, vistos


def _puts(vistos: list[httpx.Request]) -> list[dict]:
    return [json.loads(r.content)["campaigns"][0] for r in vistos if r.method == "PUT"]


def _handler_mezcla(remoto: dict):
    """Amazon mock con la semantica sellada por V.0: el PUT aplica solo
    las llaves que trae (lo demas queda); placement 0 borra; el list
    devuelve la campana entera."""
    vistos: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.amazon.com":
            return httpx.Response(200, json={"access_token": "fake", "expires_in": 3600})
        vistos.append(request)
        path, metodo = request.url.path, request.method
        if metodo == "GET" and path == "/v2/profiles":
            return httpx.Response(200, json=[PERFIL_MX_RAW])
        if metodo == "PUT" and path == "/sp/campaigns":
            obj = json.loads(request.content)["campaigns"][0]
            camp = remoto[str(obj["campaignId"])]
            for llave, valor in obj.items():
                if llave == "campaignId":
                    continue
                if llave == "dynamicBidding":
                    db = camp.setdefault("dynamicBidding", {})
                    if "strategy" in valor:
                        db["strategy"] = valor["strategy"]
                    actuales = {
                        e["placement"]: e["percentage"] for e in db.get("placementBidding", [])
                    }
                    for e in valor.get("placementBidding", []):
                        if e["percentage"] == 0:
                            actuales.pop(e["placement"], None)
                        else:
                            actuales[e["placement"]] = e["percentage"]
                    db["placementBidding"] = [
                        {"percentage": v, "placement": k} for k, v in actuales.items()
                    ]
                else:
                    camp[llave] = valor
            return httpx.Response(207, json={"campaigns": [{"code": "200"}]})
        if metodo == "POST" and path == "/sp/campaigns/list":
            ext = json.loads(request.content)["campaignIdFilter"]["include"][0]
            cuerpo = copy.deepcopy(remoto[str(ext)])
            return httpx.Response(200, json={"campaigns": [{"campaignId": str(ext), **cuerpo}]})
        raise AssertionError(f"request inesperado: {metodo} {path}")

    return handler, vistos


@contextmanager
def _db_dsn(prefijo: str):
    """Como _db, pero entrega (conn, dsn_db) para abrir mas conexiones
    contra la misma base (rutas reales: sin autocommit)."""
    from psycopg import sql as pgsql

    dsn = _test_dsn()
    db = f"{prefijo}_{socket.gethostname().lower()}_{os.getpid()}"
    admin = psycopg.connect(dsn, autocommit=True)
    conn = None
    try:
        admin.execute(pgsql.SQL("CREATE DATABASE {}").format(pgsql.Identifier(db)))
        conn = psycopg.connect(dsn, dbname=db, autocommit=True)
        conn.execute("SET TIME ZONE 'UTC'")
        for nombre in ORDEN:
            conn.execute((ROOT / "migrations" / nombre).read_text(encoding="utf-8"))
        yield conn, f"{dsn.rsplit('/', 1)[0]}/{db}"
    finally:
        if conn is not None:
            conn.close()
        admin.execute(
            pgsql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(pgsql.Identifier(db))
        )
        admin.close()


def _observa(conn, camp: int, config: ConfigCampana) -> None:
    """Lo que haria el sync: guarda la config que lee de Amazon."""
    conn.execute(
        "INSERT INTO ads_campana_config_observation (ad_entity_id, observed_at,"
        " presupuesto_diario, presupuesto_moneda, estrategia_puja, ajuste_top_pct,"
        " ajuste_resto_pct, ajuste_producto_pct, fuera_de_amazon)"
        " VALUES (%s, now(), %s, %s, %s, %s, %s, %s, %s)",
        (
            camp,
            config.presupuesto_diario,
            config.moneda,
            config.estrategia_puja,
            config.ajuste_top_pct,
            config.ajuste_resto_pct,
            config.ajuste_producto_pct,
            config.fuera_de_amazon,
        ),
    )


@_skip_db
def test_aplica_presupuesto_confirma_y_guarda_vigente(monkeypatch):
    with _db("orbit_aj_aplica") as conn:
        camp, _cfg = _siembra(conn)
        remoto = {EXTERNA: {"budget": {"budget": 100.0, "budgetType": "DAILY"}}}
        handler, vistos = _handler_campanas(remoto)
        _creds_fake(monkeypatch)
        plan = _plan(
            conn,
            camp,
            CambiarPresupuesto(presupuesto_diario=Decimal("120")),
        )
        hecho = apply_ajustes.aplica_ajuste_campana(
            conn,
            plan,
            huella=plan.huella(),
            confirmacion="APLICAR AJUSTE",
            actor="dueno",
            transport=httpx.MockTransport(handler),
        )
        assert hecho.confirmada is True
        assert [p["budget"]["budget"] for p in _puts(vistos)] == [120.0]
        fila = conn.execute(
            "SELECT clase, confirmado_el IS NOT NULL, go_literal FROM campana_ajuste WHERE id = %s",
            (hecho.ajuste_id,),
        ).fetchone()
        assert fila == ("presupuesto", True, "APLICAR AJUSTE")
        from app.ads.campana_config import config_vigente

        assert config_vigente(conn, camp).presupuesto_diario == Decimal("120")


@_skip_db
def test_segunda_vez_misma_huella_no_repite_put(monkeypatch):
    with _db("orbit_aj_idem") as conn:
        camp, _cfg = _siembra(conn)
        remoto = {EXTERNA: {"budget": {"budget": 100.0, "budgetType": "DAILY"}}}
        handler, vistos = _handler_campanas(remoto)
        _creds_fake(monkeypatch)
        plan = _plan(
            conn,
            camp,
            CambiarPresupuesto(presupuesto_diario=Decimal("120")),
        )
        kwargs: dict = dict(
            huella=plan.huella(),
            confirmacion="APLICAR AJUSTE",
            actor="dueno",
            transport=httpx.MockTransport(handler),
        )
        primero = apply_ajustes.aplica_ajuste_campana(conn, plan, **kwargs)
        segundo = apply_ajustes.aplica_ajuste_campana(conn, plan, **kwargs)
        assert segundo.ajuste_id == primero.ajuste_id
        assert segundo.confirmada is True
        assert len(_puts(vistos)) == 1, "idempotente: un solo PUT por huella"
        assert conn.execute("SELECT count(*) FROM campana_ajuste").fetchone()[0] == 1


@_skip_db
def test_huella_vieja_devuelve_plan_nuevo_sin_http(monkeypatch):
    with _db("orbit_aj_vieja") as conn:
        camp, _cfg = _siembra(conn)
        plan = _plan(
            conn,
            camp,
            CambiarPresupuesto(presupuesto_diario=Decimal("120")),
        )
        _creds_fake(monkeypatch)

        def _nada(request: httpx.Request) -> httpx.Response:
            raise AssertionError("jamas debe salir a la red")

        from dataclasses import replace

        from app.ads.campana_config import guarda_config

        guarda_config(
            conn,
            "amazon_mx",
            [replace(_vigente_config(), presupuesto_diario=Decimal("110"))],
            dt.datetime.now(dt.UTC),
        )
        with pytest.raises(apply_ajustes.HuellaDesactualizada) as exc:
            apply_ajustes.aplica_ajuste_campana(
                conn,
                plan,
                huella=plan.huella(),
                confirmacion="APLICAR AJUSTE",
                actor="dueno",
                transport=httpx.MockTransport(_nada),
            )
        assert exc.value.plan_nuevo.despues.presupuesto_diario == Decimal("120")
        assert exc.value.plan_nuevo.antes.presupuesto_diario == Decimal("110")


@_skip_db
def test_literal_distinto_no_toca_nada(monkeypatch):
    with _db("orbit_aj_lit") as conn:
        camp, _cfg = _siembra(conn)
        plan = _plan(
            conn,
            camp,
            CambiarPresupuesto(presupuesto_diario=Decimal("120")),
        )

        def _nada(request: httpx.Request) -> httpx.Response:
            raise AssertionError("jamas debe salir a la red")

        with pytest.raises(apply_ajustes.ConfirmacionInvalida):
            apply_ajustes.aplica_ajuste_campana(
                conn,
                plan,
                huella=plan.huella(),
                confirmacion="aplicar ajuste",
                actor="dueno",
                transport=httpx.MockTransport(_nada),
            )
        assert conn.execute("SELECT count(*) FROM campana_ajuste").fetchone()[0] == 0


@_skip_db
def test_put_rechazado_deja_fila_pendiente_y_manda_una_campana(monkeypatch):
    """PUT rechazado (207 con errores): propaga, la fila YA existe
    pendiente (pre-HTTP) y el PUT trae una sola campana sin `state`."""
    with _db("orbit_aj_rech") as conn:
        camp, _cfg = _siembra(conn)
        vistos: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.host == "api.amazon.com":
                return httpx.Response(200, json={"access_token": "fake", "expires_in": 3600})
            vistos.append(request)
            path, metodo = request.url.path, request.method
            if metodo == "GET" and path == "/v2/profiles":
                return httpx.Response(200, json=[PERFIL_MX_RAW])
            if metodo == "PUT" and path == "/sp/campaigns":
                return httpx.Response(
                    207, json={"campaigns": [{"code": "400", "description": "nope"}]}
                )
            raise AssertionError(f"request inesperado: {metodo} {path}")

        _creds_fake(monkeypatch)
        plan = _plan(
            conn,
            camp,
            CambiarPresupuesto(presupuesto_diario=Decimal("120")),
        )
        with pytest.raises(AdsApiErrorMutacion, match="nope"):
            apply_ajustes.aplica_ajuste_campana(
                conn,
                plan,
                huella=plan.huella(),
                confirmacion="APLICAR AJUSTE",
                actor="dueno",
                transport=httpx.MockTransport(handler),
            )
        (put,) = [r for r in vistos if r.method == "PUT"]
        cuerpo = json.loads(put.content)["campaigns"]
        assert len(cuerpo) == 1
        assert "state" not in cuerpo[0]
        fila = conn.execute(
            "SELECT confirmado_el FROM campana_ajuste WHERE huella = %s", (plan.huella(),)
        ).fetchone()
        assert fila is not None and fila[0] is None


@_skip_db
def test_readback_divergente_deja_sin_confirmar(monkeypatch):
    with _db("orbit_aj_div") as conn:
        camp, _cfg = _siembra(conn)
        remoto = {EXTERNA: {"budget": {"budget": 100.0, "budgetType": "DAILY"}}}
        handler, vistos = _handler_campanas(remoto, divergente=_vigente_config())
        _creds_fake(monkeypatch)
        plan = _plan(
            conn,
            camp,
            CambiarPresupuesto(presupuesto_diario=Decimal("120")),
        )
        with pytest.raises(apply_ajustes.AjusteNoConfirmado):
            apply_ajustes.aplica_ajuste_campana(
                conn,
                plan,
                huella=plan.huella(),
                confirmacion="APLICAR AJUSTE",
                actor="dueno",
                transport=httpx.MockTransport(handler),
            )
        fila = conn.execute(
            "SELECT confirmado_el FROM campana_ajuste WHERE huella = %s", (plan.huella(),)
        ).fetchone()
        assert fila[0] is None
        assert len(_puts(vistos)) == 1


@_skip_db
def test_regresa_aplica_antes_y_segundo_regreso_rechazado(monkeypatch):
    with _db("orbit_aj_reg") as conn:
        camp, _cfg = _siembra(conn)
        remoto = {EXTERNA: {"budget": {"budget": 100.0, "budgetType": "DAILY"}}}
        handler, vistos = _handler_campanas(remoto)
        _creds_fake(monkeypatch)
        plan = _plan(
            conn,
            camp,
            CambiarPresupuesto(presupuesto_diario=Decimal("120")),
        )
        hecho = apply_ajustes.aplica_ajuste_campana(
            conn,
            plan,
            huella=plan.huella(),
            confirmacion="APLICAR AJUSTE",
            actor="dueno",
            transport=httpx.MockTransport(handler),
        )
        regreso = apply_ajustes.regresa_ajuste_campana(
            conn,
            ajuste_id=hecho.ajuste_id,
            actor="dueno",
            transport=httpx.MockTransport(handler),
        )
        assert regreso.confirmada is True
        assert [p["budget"]["budget"] for p in _puts(vistos)] == [120.0, 100.0]
        fila = conn.execute(
            "SELECT regresa_a, go_literal, confirmado_el IS NOT NULL FROM campana_ajuste"
            " WHERE id = %s",
            (regreso.ajuste_id,),
        ).fetchone()
        assert fila == (hecho.ajuste_id, "REGRESAR AJUSTE", True)
        from app.ads.campana_config import config_vigente

        assert config_vigente(conn, camp).presupuesto_diario == Decimal("100")
        with pytest.raises(apply_ajustes.AjusteYaRegresado):
            apply_ajustes.regresa_ajuste_campana(
                conn,
                ajuste_id=hecho.ajuste_id,
                actor="dueno",
                transport=httpx.MockTransport(handler),
            )


@_skip_db
def test_reaplica_tras_regreso_hace_put_nuevo(monkeypatch):
    """Panel: aplica->regresa->reaplica el mismo plan manda un tercer PUT
    (el early-return idempotente solo vale si el vigente sigue en destino)."""
    with _db("orbit_aj_reap") as conn:
        camp, _cfg = _siembra(conn)
        remoto = {EXTERNA: {"budget": {"budget": 100.0, "budgetType": "DAILY"}}}
        handler, vistos = _handler_campanas(remoto)
        _creds_fake(monkeypatch)
        plan = _plan(conn, camp, CambiarPresupuesto(presupuesto_diario=Decimal("120")))
        transporte = httpx.MockTransport(handler)
        hecho = apply_ajustes.aplica_ajuste_campana(
            conn,
            plan,
            huella=plan.huella(),
            confirmacion="APLICAR AJUSTE",
            actor="dueno",
            transport=transporte,
        )
        apply_ajustes.regresa_ajuste_campana(
            conn, ajuste_id=hecho.ajuste_id, actor="dueno", transport=transporte
        )
        plan2 = _plan(conn, camp, CambiarPresupuesto(presupuesto_diario=Decimal("120")))
        assert plan2.huella() == plan.huella()
        hecho2 = apply_ajustes.aplica_ajuste_campana(
            conn,
            plan2,
            huella=plan2.huella(),
            confirmacion="APLICAR AJUSTE",
            actor="dueno",
            transport=transporte,
        )
        assert hecho2.confirmada is True
        assert hecho2.ajuste_id != hecho.ajuste_id
        assert [p["budget"]["budget"] for p in _puts(vistos)] == [120.0, 100.0, 120.0]


@_skip_db
def test_r07m_huella_existente_de_otra_clase_no_pasa(monkeypatch):
    """R07-M (M07): una fila con la misma huella pero de otra clase no
    se reusa ni se pisa; aplicar con esa huella es error de datos."""
    with _db("orbit_aj_m07") as conn:
        camp, cfg = _siembra(conn)
        remoto = {EXTERNA: {"budget": {"budget": 100.0, "budgetType": "DAILY"}}}
        handler, _vistos = _handler_campanas(remoto)
        _creds_fake(monkeypatch)
        plan = _plan(conn, camp, CambiarPresupuesto(presupuesto_diario=Decimal("120")))
        conn.execute(
            "INSERT INTO campana_ajuste (campana_id, platform, clase, antes_config_id,"
            " despues, huella, actor, go_literal) VALUES (%s, 'amazon_mx',"
            " 'ajuste_ubicacion', %s, '{}'::jsonb, %s, 'dueno', 'APLICAR AJUSTE')",
            (camp, cfg, plan.huella()),
        )
        conn.commit()
        with pytest.raises(ValueError, match="otra campana o clase"):
            apply_ajustes.aplica_ajuste_campana(
                conn,
                plan,
                huella=plan.huella(),
                confirmacion="APLICAR AJUSTE",
                actor="dueno",
                transport=httpx.MockTransport(handler),
            )


@_skip_db
def test_r07_09c_reintento_reusa_la_pendiente_hn(monkeypatch):
    """R07-09C: reaplicar tras un regreso con readback divergente deja
    la H#2 pendiente; el reintento la confirma en vez de abrir una H#3
    que la deja huerfana para siempre."""
    with _db("orbit_aj_09c") as conn:
        camp, _cfg = _siembra(conn)
        remoto = {EXTERNA: {"budget": {"budget": 100.0, "budgetType": "DAILY"}}}
        handler_ok, vistos = _handler_campanas(remoto)
        _creds_fake(monkeypatch)
        plan = _plan(conn, camp, CambiarPresupuesto(presupuesto_diario=Decimal("120")))
        transporte_ok = httpx.MockTransport(handler_ok)
        hecho = apply_ajustes.aplica_ajuste_campana(
            conn,
            plan,
            huella=plan.huella(),
            confirmacion="APLICAR AJUSTE",
            actor="dueno",
            transport=transporte_ok,
        )
        apply_ajustes.regresa_ajuste_campana(
            conn, ajuste_id=hecho.ajuste_id, actor="dueno", transport=transporte_ok
        )
        handler_div, _v2 = _handler_campanas(remoto, divergente=_vigente_config())
        with pytest.raises(apply_ajustes.AjusteNoConfirmado):
            apply_ajustes.aplica_ajuste_campana(
                conn,
                plan,
                huella=plan.huella(),
                confirmacion="APLICAR AJUSTE",
                actor="dueno",
                transport=httpx.MockTransport(handler_div),
            )
        base = plan.huella()
        filas = conn.execute(
            "SELECT id, huella, confirmado_el IS NOT NULL FROM campana_ajuste"
            " WHERE huella = %s OR huella LIKE %s ORDER BY id",
            (base, base + "#%"),
        ).fetchall()
        pendientes = [f for f in filas if f[1].endswith("#2") and not f[2]]
        assert len(pendientes) == 1
        id_h2 = pendientes[0][0]
        hecho2 = apply_ajustes.aplica_ajuste_campana(
            conn,
            plan,
            huella=base,
            confirmacion="APLICAR AJUSTE",
            actor="dueno",
            transport=transporte_ok,
        )
        assert hecho2.ajuste_id == id_h2
        assert hecho2.confirmada is True
        filas = conn.execute(
            "SELECT huella, confirmado_el IS NOT NULL FROM campana_ajuste"
            " WHERE huella = %s OR huella LIKE %s ORDER BY id",
            (base, base + "#%"),
        ).fetchall()
        assert [f[0] for f in filas if f[0].endswith("#3")] == []
        assert [f for f in filas if not f[1]] == []


@_skip_db
def test_r07_09c_reconcilia_sella_la_pendiente_hn(monkeypatch):
    """R07-09C: si el sync observa el destino antes del reintento, la
    ruta entra por reconcilia (AjusteSinCambio) y esa puerta tambien
    sella la H#2 pendiente en vez de devolver la fila base ya sellada
    y dejar la H#2 huerfana con su efecto vivo."""
    with _db("orbit_aj_09c_rec") as conn:
        camp, _cfg = _siembra(conn)
        remoto = {EXTERNA: {"budget": {"budget": 100.0, "budgetType": "DAILY"}}}
        handler_ok, _vistos = _handler_campanas(remoto)
        _creds_fake(monkeypatch)
        plan = _plan(conn, camp, CambiarPresupuesto(presupuesto_diario=Decimal("120")))
        transporte_ok = httpx.MockTransport(handler_ok)
        hecho = apply_ajustes.aplica_ajuste_campana(
            conn,
            plan,
            huella=plan.huella(),
            confirmacion="APLICAR AJUSTE",
            actor="dueno",
            transport=transporte_ok,
        )
        apply_ajustes.regresa_ajuste_campana(
            conn, ajuste_id=hecho.ajuste_id, actor="dueno", transport=transporte_ok
        )
        handler_div, _v2 = _handler_campanas(remoto, divergente=_vigente_config())
        with pytest.raises(apply_ajustes.AjusteNoConfirmado):
            apply_ajustes.aplica_ajuste_campana(
                conn,
                plan,
                huella=plan.huella(),
                confirmacion="APLICAR AJUSTE",
                actor="dueno",
                transport=httpx.MockTransport(handler_div),
            )
        base = plan.huella()
        filas = conn.execute(
            "SELECT id, huella, confirmado_el IS NOT NULL FROM campana_ajuste"
            " WHERE huella = %s OR huella LIKE %s ORDER BY id",
            (base, base + "#%"),
        ).fetchall()
        pendientes = [f for f in filas if f[1].endswith("#2") and not f[2]]
        assert len(pendientes) == 1
        id_h2 = pendientes[0][0]
        from app.ads.campana_config import guarda_config

        guarda_config(conn, "amazon_mx", [plan.despues], dt.datetime.now(dt.UTC))
        conn.commit()
        hecho2 = apply_ajustes.reconcilia_ajuste_campana(
            conn,
            camp,
            "presupuesto",
            CambiarPresupuesto(presupuesto_diario=Decimal("120")),
            huella=base,
            actor="dueno",
        )
        assert hecho2.ajuste_id == id_h2
        assert hecho2.confirmada is True
        filas = conn.execute(
            "SELECT confirmado_el IS NOT NULL FROM campana_ajuste"
            " WHERE huella = %s OR huella LIKE %s",
            (base, base + "#%"),
        ).fetchall()
        assert [f for f in filas if not f[0]] == []


@_skip_db
def test_r07_09c_reconcilia_sella_todas_las_pendientes(monkeypatch):
    """R07-09C: con dos pendientes de la misma huella (el residuo que
    el defecto previo pudo dejar), la reconciliacion sella las dos si
    su destino ya es el vigente; sellar solo la primera deja la otra
    huerfana."""
    with _db("orbit_aj_09c_rec2") as conn:
        camp, _cfg = _siembra(conn)
        remoto = {EXTERNA: {"budget": {"budget": 100.0, "budgetType": "DAILY"}}}
        handler_ok, _vistos = _handler_campanas(remoto)
        _creds_fake(monkeypatch)
        plan = _plan(conn, camp, CambiarPresupuesto(presupuesto_diario=Decimal("120")))
        transporte_ok = httpx.MockTransport(handler_ok)
        hecho = apply_ajustes.aplica_ajuste_campana(
            conn,
            plan,
            huella=plan.huella(),
            confirmacion="APLICAR AJUSTE",
            actor="dueno",
            transport=transporte_ok,
        )
        apply_ajustes.regresa_ajuste_campana(
            conn, ajuste_id=hecho.ajuste_id, actor="dueno", transport=transporte_ok
        )
        handler_div, _v2 = _handler_campanas(remoto, divergente=_vigente_config())
        with pytest.raises(apply_ajustes.AjusteNoConfirmado):
            apply_ajustes.aplica_ajuste_campana(
                conn,
                plan,
                huella=plan.huella(),
                confirmacion="APLICAR AJUSTE",
                actor="dueno",
                transport=httpx.MockTransport(handler_div),
            )
        base = plan.huella()
        conn.execute(
            "INSERT INTO campana_ajuste (campana_id, platform, clase, antes_config_id,"
            " despues, huella, actor, go_literal)"
            " SELECT campana_id, platform, clase, antes_config_id, despues,"
            " %s, actor, go_literal FROM campana_ajuste WHERE huella = %s",
            (base + "#3", base + "#2"),
        )
        from app.ads.campana_config import guarda_config

        guarda_config(conn, "amazon_mx", [plan.despues], dt.datetime.now(dt.UTC))
        conn.commit()
        hecho2 = apply_ajustes.reconcilia_ajuste_campana(
            conn,
            camp,
            "presupuesto",
            CambiarPresupuesto(presupuesto_diario=Decimal("120")),
            huella=base,
            actor="dueno",
        )
        assert hecho2.confirmada is True
        filas = conn.execute(
            "SELECT confirmado_el IS NOT NULL FROM campana_ajuste"
            " WHERE huella = %s OR huella LIKE %s",
            (base, base + "#%"),
        ).fetchall()
        assert [f for f in filas if not f[0]] == []


@_skip_db
def test_r07_09c_reintento_no_reusa_la_pendiente_de_otro_plan(monkeypatch):
    """PR #739 (Kimi #1): con una H#2 pendiente del plan de 120 y otra
    pendiente del plan de 150 en la misma campana y clase, reintentar el
    de 120 responde AjusteEnCurso: su id nace despues de la 150 y no veria
    esa orden, que pudo llegar a Amazon sin readback ni sync."""
    with _db("orbit_aj_09c_otro") as conn:
        camp, _cfg = _siembra(conn)
        remoto = {EXTERNA: {"budget": {"budget": 100.0, "budgetType": "DAILY"}}}
        handler_ok, _vistos = _handler_campanas(remoto)
        _creds_fake(monkeypatch)
        transporte_ok = httpx.MockTransport(handler_ok)
        plan_120 = _plan(conn, camp, CambiarPresupuesto(presupuesto_diario=Decimal("120")))
        hecho = apply_ajustes.aplica_ajuste_campana(
            conn,
            plan_120,
            huella=plan_120.huella(),
            confirmacion="APLICAR AJUSTE",
            actor="dueno",
            transport=transporte_ok,
        )
        apply_ajustes.regresa_ajuste_campana(
            conn, ajuste_id=hecho.ajuste_id, actor="dueno", transport=transporte_ok
        )
        handler_div, _v2 = _handler_campanas(remoto, divergente=_vigente_config())
        transporte_div = httpx.MockTransport(handler_div)
        plan_150 = _plan(conn, camp, CambiarPresupuesto(presupuesto_diario=Decimal("150")))
        with pytest.raises(apply_ajustes.AjusteNoConfirmado):
            apply_ajustes.aplica_ajuste_campana(
                conn,
                plan_150,
                huella=plan_150.huella(),
                confirmacion="APLICAR AJUSTE",
                actor="dueno",
                transport=transporte_div,
            )
        # Con 150 pendiente, reintentar 120 se rechaza: el acto no puede nacer
        # con un id que ya no ve la orden de 150.
        with pytest.raises(apply_ajustes.AjusteEnCurso, match="otra orden pendiente"):
            apply_ajustes.aplica_ajuste_campana(
                conn,
                plan_120,
                huella=plan_120.huella(),
                confirmacion="APLICAR AJUSTE",
                actor="dueno",
                transport=transporte_ok,
            )
        filas = conn.execute(
            "SELECT id, huella, confirmado_el IS NOT NULL FROM campana_ajuste ORDER BY id"
        ).fetchall()
        (id_otra,) = [f[0] for f in filas if f[1] == plan_150.huella()]
        assert not [f for f in filas if f[1] == plan_120.huella() + "#2"], (
            "el reenvio rechazado no crea H#2"
        )
        assert dict((f[0], f[2]) for f in filas)[id_otra] is False


@_skip_db
def test_r07_09c_reconcilia_con_huella_de_otro_plan_no_sella(monkeypatch):
    """R07-09C: si el vigente observado es el destino de OTRO plan,
    reconciliar con la huella de este responde HuellaDesactualizada y
    la H#2 pendiente sigue sin sellar."""
    from app.ads.campana_config import guarda_config

    with _db("orbit_aj_09c_rec_otro") as conn:
        camp, _cfg = _siembra(conn)
        remoto = {EXTERNA: {"budget": {"budget": 100.0, "budgetType": "DAILY"}}}
        handler_ok, _vistos = _handler_campanas(remoto)
        _creds_fake(monkeypatch)
        transporte_ok = httpx.MockTransport(handler_ok)
        plan_150 = _plan(conn, camp, CambiarPresupuesto(presupuesto_diario=Decimal("150")))
        hecho = apply_ajustes.aplica_ajuste_campana(
            conn,
            plan_150,
            huella=plan_150.huella(),
            confirmacion="APLICAR AJUSTE",
            actor="dueno",
            transport=transporte_ok,
        )
        apply_ajustes.regresa_ajuste_campana(
            conn, ajuste_id=hecho.ajuste_id, actor="dueno", transport=transporte_ok
        )
        handler_div, _v2 = _handler_campanas(remoto, divergente=_vigente_config())
        with pytest.raises(apply_ajustes.AjusteNoConfirmado):
            apply_ajustes.aplica_ajuste_campana(
                conn,
                plan_150,
                huella=plan_150.huella(),
                confirmacion="APLICAR AJUSTE",
                actor="dueno",
                transport=httpx.MockTransport(handler_div),
            )
        plan_120 = _plan(conn, camp, CambiarPresupuesto(presupuesto_diario=Decimal("120")))
        guarda_config(conn, "amazon_mx", [plan_120.despues], dt.datetime.now(dt.UTC))
        conn.commit()
        with pytest.raises(apply_ajustes.HuellaDesactualizada):
            apply_ajustes.reconcilia_ajuste_campana(
                conn,
                camp,
                "presupuesto",
                CambiarPresupuesto(presupuesto_diario=Decimal("120")),
                huella=plan_150.huella(),
                actor="dueno",
            )
        pendientes = conn.execute(
            "SELECT huella FROM campana_ajuste WHERE confirmado_el IS NULL ORDER BY id"
        ).fetchall()
        assert [f[0] for f in pendientes] == [plan_150.huella() + "#2"]


@_skip_db
def test_regreso_fallido_se_puede_reintentar(monkeypatch):
    """Panel: regreso con readback divergente deja pendiente reintentable
    (como el aplica); el reintento confirma y un tercero se rechaza."""
    with _db("orbit_aj_reint") as conn:
        camp, _cfg = _siembra(conn)
        remoto = {EXTERNA: {"budget": {"budget": 100.0, "budgetType": "DAILY"}}}
        _creds_fake(monkeypatch)
        plan = _plan(conn, camp, CambiarPresupuesto(presupuesto_diario=Decimal("120")))
        handler_ok, _vistos = _handler_campanas(remoto)
        hecho = apply_ajustes.aplica_ajuste_campana(
            conn,
            plan,
            huella=plan.huella(),
            confirmacion="APLICAR AJUSTE",
            actor="dueno",
            transport=httpx.MockTransport(handler_ok),
        )
        from dataclasses import replace

        divergente = replace(_vigente_config(), presupuesto_diario=Decimal("999"))
        handler_mal, _vistos_mal = _handler_campanas(remoto, divergente=divergente)
        with pytest.raises(apply_ajustes.AjusteNoConfirmado):
            apply_ajustes.regresa_ajuste_campana(
                conn,
                ajuste_id=hecho.ajuste_id,
                actor="dueno",
                transport=httpx.MockTransport(handler_mal),
            )
        handler_ok2, _vistos2 = _handler_campanas(remoto)
        regreso = apply_ajustes.regresa_ajuste_campana(
            conn,
            ajuste_id=hecho.ajuste_id,
            actor="dueno",
            transport=httpx.MockTransport(handler_ok2),
        )
        assert regreso.confirmada is True
        with pytest.raises(apply_ajustes.AjusteYaRegresado):
            apply_ajustes.regresa_ajuste_campana(
                conn,
                ajuste_id=hecho.ajuste_id,
                actor="dueno",
                transport=httpx.MockTransport(handler_ok2),
            )


@_skip_db
def test_regresa_inexistente_da_404(monkeypatch):
    with _db("orbit_aj_404") as conn:
        _creds_fake(monkeypatch)

        def _nada(request: httpx.Request) -> httpx.Response:
            raise AssertionError("jamas debe salir a la red")

        with pytest.raises(apply_ajustes.AjusteInexistente):
            apply_ajustes.regresa_ajuste_campana(
                conn, ajuste_id=999, actor="dueno", transport=httpx.MockTransport(_nada)
            )


def test_config_leida_elige_por_id_entre_varias():
    """Panel, unitario: el list trae otra campana primero; el readback
    elige la pedida por id (nunca items[0])."""
    from app.apply_ajustes import _config_leida

    class _ListFake:
        def list_sellado(self, _path, _body):
            return httpx.Response(
                200,
                json={
                    "campaigns": [
                        {"campaignId": "1", "budget": {"budget": 999.0}},
                        {
                            "campaignId": EXTERNA,
                            "budget": {"budget": 120.0, "budgetType": "DAILY"},
                        },
                    ]
                },
            )

    leida = _config_leida(_ListFake(), "amazon_mx", EXTERNA)
    assert leida is not None
    assert leida.campana_externa == EXTERNA
    assert leida.presupuesto_diario == Decimal("120")


@_skip_db
def test_readback_cruza_por_id_y_no_por_items_0(monkeypatch):
    """Panel: list que trae otra campana primero no confirma (cruce por
    id); si solo trae la ajena, no hay falso exito."""
    with _db("orbit_aj_cruce") as conn:
        camp, _cfg = _siembra(conn)
        _creds_fake(monkeypatch)
        plan = _plan(conn, camp, CambiarPresupuesto(presupuesto_diario=Decimal("120")))

        def handler_ajena(request: httpx.Request) -> httpx.Response:
            if request.url.host == "api.amazon.com":
                return httpx.Response(200, json={"access_token": "fake", "expires_in": 3600})
            if request.method == "GET" and request.url.path == "/v2/profiles":
                return httpx.Response(200, json=[PERFIL_MX_RAW])
            if request.method == "PUT" and request.url.path == "/sp/campaigns":
                return httpx.Response(207, json={"campaigns": [{"code": "200"}]})
            if request.method == "POST" and request.url.path == "/sp/campaigns/list":
                return httpx.Response(
                    200,
                    json={
                        "campaigns": [
                            {
                                "campaignId": "1",
                                "budget": {"budget": 120.0, "budgetType": "DAILY"},
                            }
                        ]
                    },
                )
            raise AssertionError(f"request inesperado: {request.method} {request.url.path}")

        with pytest.raises(apply_ajustes.AjusteNoConfirmado):
            apply_ajustes.aplica_ajuste_campana(
                conn,
                plan,
                huella=plan.huella(),
                confirmacion="APLICAR AJUSTE",
                actor="dueno",
                transport=httpx.MockTransport(handler_ajena),
            )


@_skip_db
def test_pendiente_con_destino_observado_se_reconcilia_sin_put(monkeypatch):
    """Panel: PUT salio pero el readback fallo; el sync observo el
    destino: el reintento sella sin un segundo PUT."""
    with _db("orbit_aj_recon") as conn:
        camp, _cfg = _siembra(conn)
        remoto = {EXTERNA: {"budget": {"budget": 100.0, "budgetType": "DAILY"}}}
        _creds_fake(monkeypatch)
        plan = _plan(conn, camp, CambiarPresupuesto(presupuesto_diario=Decimal("120")))
        handler_mal, _v = _handler_campanas(remoto, divergente=_vigente_config())
        with pytest.raises(apply_ajustes.AjusteNoConfirmado):
            apply_ajustes.aplica_ajuste_campana(
                conn,
                plan,
                huella=plan.huella(),
                confirmacion="APLICAR AJUSTE",
                actor="dueno",
                transport=httpx.MockTransport(handler_mal),
            )
        # El sync observa lo que el PUT si aplico (= plan.despues).
        remoto[EXTERNA] = {"budget": {"budget": 120.0, "budgetType": "DAILY"}}
        despues = plan.despues
        conn.execute(
            "INSERT INTO ads_campana_config_observation (ad_entity_id, observed_at,"
            " presupuesto_diario, presupuesto_moneda, estrategia_puja, ajuste_top_pct,"
            " ajuste_resto_pct, ajuste_producto_pct, fuera_de_amazon)"
            " VALUES (%s, now(), %s, %s, %s, %s, %s, %s, %s)",
            (
                camp,
                despues.presupuesto_diario,
                despues.moneda,
                despues.estrategia_puja,
                despues.ajuste_top_pct,
                despues.ajuste_resto_pct,
                despues.ajuste_producto_pct,
                despues.fuera_de_amazon,
            ),
        )
        conn.commit()
        handler_ok, vistos = _handler_campanas(remoto)

        def _sin_put(request: httpx.Request) -> httpx.Response:
            assert request.method != "PUT", "la reconciliacion no hace PUT"
            return handler_ok(request)

        hecho = apply_ajustes.aplica_ajuste_campana(
            conn,
            plan,
            huella=plan.huella(),
            confirmacion="APLICAR AJUSTE",
            actor="dueno",
            transport=httpx.MockTransport(_sin_put),
        )
        assert hecho.confirmada is True
        assert _puts(vistos) == []


@_skip_db
def test_huella_ajena_no_confirma_otra_campana(monkeypatch):
    """Panel: huella de un plan de otra campana no confirma nada (422)."""
    with _db("orbit_aj_huella") as conn:
        camp, _cfg = _siembra(conn)
        camp_b = conn.execute(
            "INSERT INTO ad_entity (platform, kind, external_id) VALUES ('amazon_mx',"
            " 'campaign', '00000000000001') RETURNING id"
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO ad_entity_state (ad_entity_id, status, synced_at) VALUES"
            " (%s, 'ENABLED', now())",
            (camp_b,),
        )
        conn.execute(
            "INSERT INTO ads_campana_config_observation (ad_entity_id, observed_at,"
            " presupuesto_diario, presupuesto_moneda) VALUES (%s, now(), 100, 'MXN')",
            (camp_b,),
        )
        _creds_fake(monkeypatch)
        plan_a = _plan(conn, camp, CambiarPresupuesto(presupuesto_diario=Decimal("120")))
        plan_b = _plan(conn, camp_b, CambiarPresupuesto(presupuesto_diario=Decimal("120")))
        remoto = {EXTERNA: {"budget": {"budget": 100.0, "budgetType": "DAILY"}}}
        handler, _vistos = _handler_campanas(remoto)
        apply_ajustes.aplica_ajuste_campana(
            conn,
            plan_a,
            huella=plan_a.huella(),
            confirmacion="APLICAR AJUSTE",
            actor="dueno",
            transport=httpx.MockTransport(handler),
        )

        def _nada(request: httpx.Request) -> httpx.Response:
            raise AssertionError("jamas debe salir a la red")

        with pytest.raises(ValueError, match="otra campana"):
            apply_ajustes.aplica_ajuste_campana(
                conn,
                plan_b,
                huella=plan_a.huella(),
                confirmacion="APLICAR AJUSTE",
                actor="dueno",
                transport=httpx.MockTransport(_nada),
            )


@_skip_db
def test_doble_aplica_simultaneo_no_explota_ni_duplica_acto(monkeypatch):
    """B9: dos hilos aplican el mismo plan a la vez con conexiones como
    la ruta (sin autocommit): ambos confirman (reintentando el 409),
    sale UN solo PUT y queda una sola fila."""
    import threading

    with _db_dsn("orbit_aj_race") as (conn, dsn_db):
        camp, _cfg = _siembra(conn)
        _creds_fake(monkeypatch)
        remoto = {EXTERNA: {"budget": {"budget": 100.0, "budgetType": "DAILY"}}}
        handler, vistos = _handler_campanas(remoto)
        plan = _plan(conn, camp, CambiarPresupuesto(presupuesto_diario=Decimal("120")))
        resultados: list = []

        def _corre():
            import time

            import psycopg

            hilo_conn = psycopg.connect(dsn_db)
            try:
                import app.apply_ajustes as ap

                for _intento in range(10):
                    try:
                        hecho = ap.aplica_ajuste_campana(
                            hilo_conn,
                            plan,
                            huella=plan.huella(),
                            confirmacion="APLICAR AJUSTE",
                            actor="dueno",
                            transport=httpx.MockTransport(handler),
                        )
                        resultados.append(("ok", hecho.confirmada, hecho.ajuste_id))
                        return
                    except ap.AjusteEnCurso:
                        hilo_conn.rollback()
                        time.sleep(0.05)
                resultados.append(("error", "reintentos agotados", None))
            except Exception as exc:  # noqa: BLE001 - el test clasifica
                resultados.append(("error", type(exc).__name__, None))
            finally:
                hilo_conn.close()

        hilos = [threading.Thread(target=_corre) for _ in range(2)]
        for h in hilos:
            h.start()
        for h in hilos:
            h.join(timeout=60)
        assert len(resultados) == 2
        for estado, _detalle, _aid in resultados:
            assert estado == "ok", resultados
        assert all(detalle is True for _, detalle, _aid in resultados)
        assert resultados[0][2] == resultados[1][2]
        assert len(_puts(vistos)) == 1, resultados
        filas = conn.execute("SELECT count(*) FROM campana_ajuste").fetchone()[0]
        assert filas == 1, resultados


@_skip_db
def test_carrera_insert_mismo_instante_pierde_con_409(monkeypatch):
    """B9/M15: los dos hilos pasan el SELECT sin ver fila e insertan a
    la vez (barrera en profiles, entre el SELECT y el INSERT): el
    perdedor recibe AjusteEnCurso (409), nunca un hecho confirmada
    sobre la fila pendiente del ganador; UN solo PUT."""
    import threading

    with _db_dsn("orbit_aj_m15") as (conn, dsn_db):
        camp, _cfg = _siembra(conn)
        _creds_fake(monkeypatch)
        remoto = {EXTERNA: {"budget": {"budget": 100.0, "budgetType": "DAILY"}}}
        base, vistos = _handler_campanas(remoto)
        plan = _plan(conn, camp, CambiarPresupuesto(presupuesto_diario=Decimal("120")))
        barrera = threading.Barrier(2, timeout=30)
        suelta_put = threading.Event()
        resultados: list = []

        def handler(request: httpx.Request) -> httpx.Response:
            if request.method == "GET" and request.url.path == "/v2/profiles":
                barrera.wait()
            if request.method == "PUT":
                assert suelta_put.wait(timeout=30), "el PUT quedo bloqueado"
            return base(request)

        def _corre():
            import psycopg

            hilo_conn = psycopg.connect(dsn_db)
            try:
                import app.apply_ajustes as ap

                hecho = ap.aplica_ajuste_campana(
                    hilo_conn,
                    plan,
                    huella=plan.huella(),
                    confirmacion="APLICAR AJUSTE",
                    actor="dueno",
                    transport=httpx.MockTransport(handler),
                )
                resultados.append(("ok", hecho.confirmada))
            except Exception as exc:  # noqa: BLE001 - el test clasifica
                resultados.append(("error", type(exc).__name__))
            finally:
                hilo_conn.close()

        hilos = [threading.Thread(target=_corre) for _ in range(2)]
        for h in hilos:
            h.start()
        import time as _time

        limite = _time.monotonic() + 20
        while len(resultados) < 1 and _time.monotonic() < limite:
            _time.sleep(0.05)
        assert resultados == [("error", "AjusteEnCurso")], resultados
        suelta_put.set()
        for h in hilos:
            h.join(timeout=60)
        assert sorted(resultados) == [("error", "AjusteEnCurso"), ("ok", True)], resultados
        assert len(_puts(vistos)) == 1, resultados


@_skip_db
def test_regresa_fuera_de_amazon_rechazado_sin_http(monkeypatch):
    """V.0 no sello el regreso de fuera_de_amazon: ni con la fila
    confirmada hay regreso (la pantalla tampoco presenta el boton)."""
    with _db("orbit_aj_fuerareg") as conn:
        camp, _cfg = _siembra(conn)
        remoto = {EXTERNA: {}}
        handler, _vistos = _handler_campanas(remoto)
        _creds_fake(monkeypatch)
        plan = _plan(conn, camp, LimitarFueraDeAmazon())
        hecho = apply_ajustes.aplica_ajuste_campana(
            conn,
            plan,
            huella=plan.huella(),
            confirmacion="APLICAR AJUSTE",
            actor="dueno",
            transport=httpx.MockTransport(handler),
        )
        assert hecho.confirmada is True

        def _nada(request: httpx.Request) -> httpx.Response:
            raise AssertionError("jamas debe salir a la red")

        with pytest.raises(apply_ajustes.AjusteSinRegreso, match="no tiene regreso sellado"):
            apply_ajustes.regresa_ajuste_campana(
                conn,
                ajuste_id=hecho.ajuste_id,
                actor="dueno",
                transport=httpx.MockTransport(_nada),
            )


@_skip_db
def test_aplica_ajuste_ubicacion_por_put_y_readback(monkeypatch):
    with _db("orbit_aj_ubi") as conn:
        camp, _cfg = _siembra(conn)
        remoto = _remoto_b11()
        handler, vistos = _handler_campanas(remoto)
        _creds_fake(monkeypatch)
        plan = _plan(
            conn,
            camp,
            CambiarAjusteUbicacion(ubicacion="paginas_de_producto", porcentaje=0),
        )
        hecho = apply_ajustes.aplica_ajuste_campana(
            conn,
            plan,
            huella=plan.huella(),
            confirmacion="APLICAR AJUSTE",
            actor="dueno",
            transport=httpx.MockTransport(handler),
        )
        assert hecho.confirmada is True
        (put,) = _puts(vistos)
        assert put["dynamicBidding"]["placementBidding"] == [
            {
                "placement": "PLACEMENT_PRODUCT_PAGE",
                "percentage": 0,
            }
        ]
        from app.ads.campana_config import config_vigente

        assert config_vigente(conn, camp).ajuste_producto_pct == 0


@_skip_db
def test_aplica_fuera_de_amazon_por_put_y_readback(monkeypatch):
    with _db("orbit_aj_fuera") as conn:
        camp, _cfg = _siembra(conn)
        remoto = {EXTERNA: {}}
        handler, vistos = _handler_campanas(remoto)
        _creds_fake(monkeypatch)
        plan = _plan(
            conn,
            camp,
            LimitarFueraDeAmazon(),
        )
        hecho = apply_ajustes.aplica_ajuste_campana(
            conn,
            plan,
            huella=plan.huella(),
            confirmacion="APLICAR AJUSTE",
            actor="dueno",
            transport=httpx.MockTransport(handler),
        )
        assert hecho.confirmada is True
        (put,) = _puts(vistos)
        assert put["offAmazonSettings"] == {"offAmazonBudgetControlStrategy": "MINIMIZE_SPEND"}


@_skip_db
def test_reconcilia_aplica_sin_autocommit_y_cierra_sin_commit(monkeypatch):
    """B3/M03: PUT aplicado + sync que observo el destino: la
    reconciliacion sella DURABLE aunque quien llama cierre sin commit
    (como _conexion_escritura de la ruta)."""
    with _db_dsn("orbit_aj_b3a") as (conn, dsn_db):
        camp, _cfg = _siembra(conn)
        remoto = {EXTERNA: {"budget": {"budget": 100.0, "budgetType": "DAILY"}}}
        _creds_fake(monkeypatch)
        plan = _plan(conn, camp, CambiarPresupuesto(presupuesto_diario=Decimal("120")))
        handler_mal, _v = _handler_campanas(remoto, divergente=_vigente_config())
        with pytest.raises(apply_ajustes.AjusteNoConfirmado):
            apply_ajustes.aplica_ajuste_campana(
                conn,
                plan,
                huella=plan.huella(),
                confirmacion="APLICAR AJUSTE",
                actor="dueno",
                transport=httpx.MockTransport(handler_mal),
            )
        _observa(conn, camp, plan.despues)
        handler_ok, vistos = _handler_campanas(remoto)

        def _sin_put(request: httpx.Request) -> httpx.Response:
            assert request.method != "PUT", "la reconciliacion no hace PUT"
            return handler_ok(request)

        c2 = psycopg.connect(dsn_db)
        try:
            hecho = apply_ajustes.aplica_ajuste_campana(
                c2,
                plan,
                huella=plan.huella(),
                confirmacion="APLICAR AJUSTE",
                actor="dueno",
                transport=httpx.MockTransport(_sin_put),
            )
            assert hecho.confirmada is True
        finally:
            c2.rollback()
            c2.close()
        assert _puts(vistos) == []
        confirmada = conn.execute(
            "SELECT confirmado_el IS NOT NULL FROM campana_ajuste WHERE huella = %s",
            (plan.huella(),),
        ).fetchone()[0]
        assert confirmada is True


@_skip_db
def test_reconcilia_regreso_sin_autocommit_y_cierra_sin_commit(monkeypatch):
    """B3/M17: lo mismo para el regreso (hijo pendiente + sync que
    observo el antes)."""
    with _db_dsn("orbit_aj_b3r") as (conn, dsn_db):
        camp, _cfg = _siembra(conn)
        remoto = {EXTERNA: {"budget": {"budget": 100.0, "budgetType": "DAILY"}}}
        _creds_fake(monkeypatch)
        plan = _plan(conn, camp, CambiarPresupuesto(presupuesto_diario=Decimal("120")))
        handler, _vistos = _handler_campanas(remoto)
        hecho = apply_ajustes.aplica_ajuste_campana(
            conn,
            plan,
            huella=plan.huella(),
            confirmacion="APLICAR AJUSTE",
            actor="dueno",
            transport=httpx.MockTransport(handler),
        )
        handler_mal, _v = _handler_campanas(remoto, divergente=plan.despues)
        with pytest.raises(apply_ajustes.AjusteNoConfirmado):
            apply_ajustes.regresa_ajuste_campana(
                conn,
                ajuste_id=hecho.ajuste_id,
                actor="dueno",
                transport=httpx.MockTransport(handler_mal),
            )
        _observa(conn, camp, plan.antes)
        handler_ok, vistos = _handler_campanas(remoto)

        def _sin_put(request: httpx.Request) -> httpx.Response:
            assert request.method != "PUT", "la reconciliacion no hace PUT"
            return handler_ok(request)

        c2 = psycopg.connect(dsn_db)
        try:
            reintento = apply_ajustes.regresa_ajuste_campana(
                c2,
                ajuste_id=hecho.ajuste_id,
                actor="dueno",
                transport=httpx.MockTransport(_sin_put),
            )
            assert reintento.confirmada is True
        finally:
            c2.rollback()
            c2.close()
        assert _puts(vistos) == []
        confirmada = conn.execute(
            "SELECT confirmado_el IS NOT NULL FROM campana_ajuste WHERE regresa_a = %s",
            (hecho.ajuste_id,),
        ).fetchone()[0]
        assert confirmada is True


@_skip_db
def test_reaplicar_y_regresar_otra_vez_no_choca_huella(monkeypatch):
    """B8: aplicar, regresar, re-aplicar, regresar: el segundo regreso
    confirma (nunca 500 por UNIQUE(huella))."""
    with _db("orbit_aj_b8") as conn:
        camp, _cfg = _siembra(conn)
        remoto = {EXTERNA: {"budget": {"budget": 100.0, "budgetType": "DAILY"}}}
        handler, _vistos = _handler_campanas(remoto)
        _creds_fake(monkeypatch)
        transporte = httpx.MockTransport(handler)

        def _aplica(monto: str):
            plan = _plan(conn, camp, CambiarPresupuesto(presupuesto_diario=Decimal(monto)))
            return apply_ajustes.aplica_ajuste_campana(
                conn,
                plan,
                huella=plan.huella(),
                confirmacion="APLICAR AJUSTE",
                actor="dueno",
                transport=transporte,
            )

        a1 = _aplica("120")
        r1 = apply_ajustes.regresa_ajuste_campana(
            conn, ajuste_id=a1.ajuste_id, actor="dueno", transport=transporte
        )
        assert r1.confirmada is True
        a2 = _aplica("120")
        assert a2.ajuste_id != a1.ajuste_id
        r2 = apply_ajustes.regresa_ajuste_campana(
            conn, ajuste_id=a2.ajuste_id, actor="dueno", transport=transporte
        )
        assert r2.confirmada is True
        assert remoto[EXTERNA]["budget"]["budget"] == 100.0


@_skip_db
def test_regresar_un_regreso_encadena_sin_500(monkeypatch):
    """B8: regresar un regreso rehace el ajuste; tres eslabones seguidos
    confirman (nunca 500 por UNIQUE(huella))."""
    with _db("orbit_aj_b8e") as conn:
        camp, _cfg = _siembra(conn)
        remoto = {EXTERNA: {"budget": {"budget": 100.0, "budgetType": "DAILY"}}}
        handler, _vistos = _handler_campanas(remoto)
        _creds_fake(monkeypatch)
        transporte = httpx.MockTransport(handler)
        plan = _plan(conn, camp, CambiarPresupuesto(presupuesto_diario=Decimal("120")))
        hecho = apply_ajustes.aplica_ajuste_campana(
            conn,
            plan,
            huella=plan.huella(),
            confirmacion="APLICAR AJUSTE",
            actor="dueno",
            transport=transporte,
        )
        previos = [120.0, 100.0, 120.0]
        actual = hecho.ajuste_id
        for esperado in previos:
            assert remoto[EXTERNA]["budget"]["budget"] == esperado
            paso = apply_ajustes.regresa_ajuste_campana(
                conn, ajuste_id=actual, actor="dueno", transport=transporte
            )
            assert paso.confirmada is True
            actual = paso.ajuste_id
        assert remoto[EXTERNA]["budget"]["budget"] == 100.0


def _remoto_b1(budget: float, top: int | None, producto: int = 40) -> dict:
    placements = []
    if top is not None:
        placements.append({"placement": "PLACEMENT_TOP", "percentage": top})
    placements.append({"placement": "PLACEMENT_PRODUCT_PAGE", "percentage": producto})
    return {
        EXTERNA: {
            "budget": {"budget": budget, "budgetType": "DAILY"},
            "dynamicBidding": {
                "strategy": "LEGACY_FOR_SALES",
                "placementBidding": placements,
            },
        }
    }


@_skip_db
def test_put_lleva_solo_la_llave_de_la_clase(monkeypatch):
    """B1: cada clase manda su llave sola, con la forma que sello su
    sonda (presupuesto: budget; ubicacion: dynamicBidding; fuera:
    offAmazonSettings)."""
    with _db("orbit_aj_b1k") as conn:
        camp, _cfg = _siembra(conn)
        remoto = _remoto_b1(100.0, None)
        handler, vistos = _handler_mezcla(remoto)
        _creds_fake(monkeypatch)
        transporte = httpx.MockTransport(handler)

        def _aplica(ajuste):
            plan = _plan(conn, camp, ajuste)
            return apply_ajustes.aplica_ajuste_campana(
                conn,
                plan,
                huella=plan.huella(),
                confirmacion="APLICAR AJUSTE",
                actor="dueno",
                transport=transporte,
            )

        assert _aplica(CambiarPresupuesto(presupuesto_diario=Decimal("120"))).confirmada
        assert _aplica(
            CambiarAjusteUbicacion(ubicacion="arriba_de_busqueda", porcentaje=50)
        ).confirmada
        assert _aplica(LimitarFueraDeAmazon()).confirmada
        llaves = [sorted(k for k in p if k != "campaignId") for p in _puts(vistos)]
        assert llaves == [["budget"], ["dynamicBidding"], ["offAmazonSettings"]]


@_skip_db
def test_ajuste_ubicacion_no_revierte_presupuesto_de_consola(monkeypatch):
    """B1 (deriva 1): el dueno subio el presupuesto en la consola tras
    el sync; un ajuste de ubicacion no lo revierte."""
    with _db("orbit_aj_b1a") as conn:
        camp, _cfg = _siembra(conn)
        remoto = _remoto_b1(300.0, None)
        handler, vistos = _handler_mezcla(remoto)
        _creds_fake(monkeypatch)
        plan = _plan(
            conn, camp, CambiarAjusteUbicacion(ubicacion="arriba_de_busqueda", porcentaje=20)
        )
        hecho = apply_ajustes.aplica_ajuste_campana(
            conn,
            plan,
            huella=plan.huella(),
            confirmacion="APLICAR AJUSTE",
            actor="dueno",
            transport=httpx.MockTransport(handler),
        )
        assert hecho.confirmada is True
        (put,) = _puts(vistos)
        assert "budget" not in put
        assert remoto[EXTERNA]["budget"]["budget"] == 300.0


@_skip_db
def test_ajuste_presupuesto_no_revierte_ubicacion_de_consola(monkeypatch):
    """B1 (deriva 2): el dueno puso +50 % arriba en la consola tras el
    sync; un ajuste de presupuesto no lo borra."""
    with _db("orbit_aj_b1b") as conn:
        camp, _cfg = _siembra(conn)
        remoto = _remoto_b1(100.0, 50)
        handler, vistos = _handler_mezcla(remoto)
        _creds_fake(monkeypatch)
        plan = _plan(conn, camp, CambiarPresupuesto(presupuesto_diario=Decimal("120")))
        hecho = apply_ajustes.aplica_ajuste_campana(
            conn,
            plan,
            huella=plan.huella(),
            confirmacion="APLICAR AJUSTE",
            actor="dueno",
            transport=httpx.MockTransport(handler),
        )
        assert hecho.confirmada is True
        (put,) = _puts(vistos)
        assert "dynamicBidding" not in put
        tops = {
            p["placement"]: p["percentage"]
            for p in remoto[EXTERNA]["dynamicBidding"]["placementBidding"]
        }
        assert tops["PLACEMENT_TOP"] == 50


@_skip_db
def test_dos_clases_a_la_vez_dejan_los_dos_cambios(monkeypatch):
    """B1 (07): presupuesto + ubicacion planeados con el mismo vigente;
    el PUT de ubicacion sale despues de confirmar el presupuesto y no
    lo pisa: Amazon queda con los dos cambios."""
    import threading

    with _db_dsn("orbit_aj_b1c") as (conn, dsn_db):
        camp, _cfg = _siembra(conn)
        remoto = _remoto_b1(100.0, None)
        base, vistos = _handler_mezcla(remoto)
        _creds_fake(monkeypatch)
        pa = _plan(conn, camp, CambiarPresupuesto(presupuesto_diario=Decimal("120")))
        pb = _plan(
            conn, camp, CambiarAjusteUbicacion(ubicacion="arriba_de_busqueda", porcentaje=50)
        )
        b_en_put = threading.Event()
        a_termino = threading.Event()

        def handler(request: httpx.Request) -> httpx.Response:
            if request.method == "PUT":
                obj = json.loads(request.content)["campaigns"][0]
                es_b = any(
                    p["placement"] == "PLACEMENT_TOP" and p["percentage"] == 50
                    for p in obj.get("dynamicBidding", {}).get("placementBidding", [])
                )
                if es_b:
                    b_en_put.set()
                    assert a_termino.wait(timeout=30)
            return base(request)

        salidas: dict = {}

        def _tiro_b():
            import psycopg

            c = psycopg.connect(dsn_db)
            try:
                hecho = apply_ajustes.aplica_ajuste_campana(
                    c,
                    pb,
                    huella=pb.huella(),
                    confirmacion="APLICAR AJUSTE",
                    actor="dueno",
                    transport=httpx.MockTransport(handler),
                )
                salidas["b"] = hecho.confirmada
            finally:
                c.close()

        hb = threading.Thread(target=_tiro_b)
        hb.start()
        assert b_en_put.wait(timeout=30)
        hecho_a = apply_ajustes.aplica_ajuste_campana(
            conn,
            pa,
            huella=pa.huella(),
            confirmacion="APLICAR AJUSTE",
            actor="dueno",
            transport=httpx.MockTransport(handler),
        )
        a_termino.set()
        hb.join(timeout=60)
        assert hecho_a.confirmada is True
        assert salidas == {"b": True}
        assert remoto[EXTERNA]["budget"]["budget"] == 120.0
        tops = {
            p["placement"]: p["percentage"]
            for p in remoto[EXTERNA]["dynamicBidding"]["placementBidding"]
        }
        assert tops["PLACEMENT_TOP"] == 50


@_skip_db
def test_regresos_cruzados_solo_mueven_su_clase(monkeypatch):
    """B2 (seccion G): A = presupuesto 100->200, B = top +50. Regresar
    A deja el +50 % de B; regresar B no toca el presupuesto."""
    with _db("orbit_aj_b2g") as conn:
        camp, _cfg = _siembra(conn)
        remoto = _remoto_b1(100.0, None)
        handler, vistos = _handler_mezcla(remoto)
        _creds_fake(monkeypatch)
        transporte = httpx.MockTransport(handler)

        def _aplica(ajuste):
            plan = _plan(conn, camp, ajuste)
            return apply_ajustes.aplica_ajuste_campana(
                conn,
                plan,
                huella=plan.huella(),
                confirmacion="APLICAR AJUSTE",
                actor="dueno",
                transport=transporte,
            )

        a1 = _aplica(CambiarPresupuesto(presupuesto_diario=Decimal("200")))
        a2 = _aplica(CambiarAjusteUbicacion(ubicacion="arriba_de_busqueda", porcentaje=50))
        r1 = apply_ajustes.regresa_ajuste_campana(
            conn, ajuste_id=a1.ajuste_id, actor="dueno", transport=transporte
        )
        assert r1.confirmada is True
        put_a = _puts(vistos)[-1]
        assert sorted(k for k in put_a if k != "campaignId") == ["budget"]
        tops = {
            p["placement"]: p["percentage"]
            for p in remoto[EXTERNA]["dynamicBidding"]["placementBidding"]
        }
        assert tops["PLACEMENT_TOP"] == 50
        r2 = apply_ajustes.regresa_ajuste_campana(
            conn, ajuste_id=a2.ajuste_id, actor="dueno", transport=transporte
        )
        assert r2.confirmada is True
        put_b = _puts(vistos)[-1]
        assert "budget" not in put_b
        assert remoto[EXTERNA]["budget"]["budget"] == 100.0


@_skip_db
def test_readback_sin_dynamic_bidding_conserva_vigente_previo(monkeypatch):
    """B1/mezcla: el PUT parcial de presupuesto no mueve placements; si
    el list no los trae, el vigente conserva strategy y tops previos."""
    with _db("orbit_aj_b1m") as conn:
        from app.ads.campana_config import config_vigente

        camp, _cfg = _siembra(conn)
        remoto = {EXTERNA: {"budget": {"budget": 100.0, "budgetType": "DAILY"}}}
        handler, _vistos = _handler_campanas(remoto)
        _creds_fake(monkeypatch)
        plan = _plan(conn, camp, CambiarPresupuesto(presupuesto_diario=Decimal("120")))
        hecho = apply_ajustes.aplica_ajuste_campana(
            conn,
            plan,
            huella=plan.huella(),
            confirmacion="APLICAR AJUSTE",
            actor="dueno",
            transport=httpx.MockTransport(handler),
        )
        assert hecho.confirmada is True
        vigente = config_vigente(conn, camp)
        assert vigente.presupuesto_diario == Decimal("120")
        assert vigente.estrategia_puja == "LEGACY_FOR_SALES"
        assert (vigente.ajuste_top_pct, vigente.ajuste_producto_pct) == (0, 40)


@_skip_db
def test_regreso_con_vigente_ya_en_antes_no_manda_put(monkeypatch):
    """M10: el vigente volvio a antes por fuera (el sync observo un
    cambio manual): regresar responde AjusteYaRegresado sin PUT."""
    with _db("orbit_aj_m10") as conn:
        camp, _cfg = _siembra(conn)
        remoto = {EXTERNA: {"budget": {"budget": 100.0, "budgetType": "DAILY"}}}
        handler, vistos = _handler_campanas(remoto)
        _creds_fake(monkeypatch)
        transporte = httpx.MockTransport(handler)
        plan = _plan(conn, camp, CambiarPresupuesto(presupuesto_diario=Decimal("120")))
        hecho = apply_ajustes.aplica_ajuste_campana(
            conn,
            plan,
            huella=plan.huella(),
            confirmacion="APLICAR AJUSTE",
            actor="dueno",
            transport=transporte,
        )
        _observa(conn, camp, plan.antes)
        with pytest.raises(apply_ajustes.AjusteYaRegresado):
            apply_ajustes.regresa_ajuste_campana(
                conn, ajuste_id=hecho.ajuste_id, actor="dueno", transport=transporte
            )
        assert len(_puts(vistos)) == 1


@_skip_db
def test_aplica_campana_de_otra_plataforma_rechazado(monkeypatch):
    """M06: un plan cuya plataforma no es la de la campana no pasa."""
    with _db("orbit_aj_m06") as conn:
        from app.ads.campana_config import config_vigente

        camp, _cfg = _siembra(conn)
        remoto = {EXTERNA: {"budget": {"budget": 100.0, "budgetType": "DAILY"}}}
        handler, _vistos = _handler_campanas(remoto)
        _creds_fake(monkeypatch)
        plan = planea_ajuste(
            config_vigente(conn, camp),
            CambiarPresupuesto(presupuesto_diario=Decimal("120")),
            campana_id=camp,
            plataforma="amazon_us",
        )
        with pytest.raises(ValueError, match="no es de amazon_us"):
            apply_ajustes.aplica_ajuste_campana(
                conn,
                plan,
                huella=plan.huella(),
                confirmacion="APLICAR AJUSTE",
                actor="dueno",
                transport=httpx.MockTransport(handler),
            )


@_skip_db
def test_regresa_ajuste_sin_confirmar_rechazado(monkeypatch):
    """M08: regresar un ajuste pendiente (PUT salio, readback fallo)
    responde AjusteNoConfirmado, sin segundo PUT."""
    with _db("orbit_aj_m08") as conn:
        camp, _cfg = _siembra(conn)
        remoto = {EXTERNA: {"budget": {"budget": 100.0, "budgetType": "DAILY"}}}
        _creds_fake(monkeypatch)
        plan = _plan(conn, camp, CambiarPresupuesto(presupuesto_diario=Decimal("120")))
        handler_mal, _v = _handler_campanas(remoto, divergente=_vigente_config())
        with pytest.raises(apply_ajustes.AjusteNoConfirmado):
            apply_ajustes.aplica_ajuste_campana(
                conn,
                plan,
                huella=plan.huella(),
                confirmacion="APLICAR AJUSTE",
                actor="dueno",
                transport=httpx.MockTransport(handler_mal),
            )
        (ajuste_id,) = conn.execute("SELECT id FROM campana_ajuste").fetchone()
        handler_ok, vistos = _handler_campanas(remoto)
        with pytest.raises(apply_ajustes.AjusteNoConfirmado):
            apply_ajustes.regresa_ajuste_campana(
                conn,
                ajuste_id=ajuste_id,
                actor="dueno",
                transport=httpx.MockTransport(handler_ok),
            )
        assert _puts(vistos) == []


@_skip_db
def test_aplica_entidad_que_no_es_campana_rechazado(monkeypatch):
    """M12: aplicar sobre una entidad que no es campana no pasa."""
    with _db("orbit_aj_m12") as conn:
        from app.ads.campana_config import config_vigente

        camp, _cfg = _siembra(conn)
        kw = conn.execute(
            "INSERT INTO ad_entity (platform, kind, external_id, match_type,"
            " keyword_text) VALUES ('amazon_mx', 'keyword', 'k-m12', 'EXACT', 't')"
            " RETURNING id"
        ).fetchone()[0]
        remoto = {EXTERNA: {"budget": {"budget": 100.0, "budgetType": "DAILY"}}}
        handler, _vistos = _handler_campanas(remoto)
        _creds_fake(monkeypatch)
        plan = planea_ajuste(
            config_vigente(conn, camp),
            CambiarPresupuesto(presupuesto_diario=Decimal("120")),
            campana_id=kw,
            plataforma="amazon_mx",
        )
        with pytest.raises(ValueError, match="no es de amazon_mx"):
            apply_ajustes.aplica_ajuste_campana(
                conn,
                plan,
                huella=plan.huella(),
                confirmacion="APLICAR AJUSTE",
                actor="dueno",
                transport=httpx.MockTransport(handler),
            )


@_skip_db
def test_put_207_con_error_de_tope_aborta(monkeypatch):
    """M42: un 207 con errores de tope lanza (no cuenta como exito)."""
    with _db("orbit_aj_m42") as conn:
        from app.ads.client import AdsApiErrorMutacion

        camp, _cfg = _siembra(conn)
        remoto = {EXTERNA: {"budget": {"budget": 100.0, "budgetType": "DAILY"}}}
        base, _vistos = _handler_campanas(remoto)
        _creds_fake(monkeypatch)
        plan = _plan(conn, camp, CambiarPresupuesto(presupuesto_diario=Decimal("120")))

        def handler(request: httpx.Request) -> httpx.Response:
            if request.method == "PUT":
                return httpx.Response(
                    207, json={"errors": [{"errorType": "topeError", "index": 0}]}
                )
            return base(request)

        with pytest.raises(AdsApiErrorMutacion):
            apply_ajustes.aplica_ajuste_campana(
                conn,
                plan,
                huella=plan.huella(),
                confirmacion="APLICAR AJUSTE",
                actor="dueno",
                transport=httpx.MockTransport(handler),
            )


@_skip_db
def test_put_207_con_error_anidado_aborta(monkeypatch):
    """M43: un 207 con errores anidados por item lanza."""
    with _db("orbit_aj_m43") as conn:
        from app.ads.client import AdsApiErrorMutacion

        camp, _cfg = _siembra(conn)
        remoto = {EXTERNA: {"budget": {"budget": 100.0, "budgetType": "DAILY"}}}
        base, _vistos = _handler_campanas(remoto)
        _creds_fake(monkeypatch)
        plan = _plan(conn, camp, CambiarPresupuesto(presupuesto_diario=Decimal("120")))

        def handler(request: httpx.Request) -> httpx.Response:
            if request.method == "PUT":
                return httpx.Response(
                    207,
                    json={"campaigns": [{"errors": [{"errorType": "budgetError"}], "index": 0}]},
                )
            return base(request)

        with pytest.raises(AdsApiErrorMutacion):
            apply_ajustes.aplica_ajuste_campana(
                conn,
                plan,
                huella=plan.huella(),
                confirmacion="APLICAR AJUSTE",
                actor="dueno",
                transport=httpx.MockTransport(handler),
            )


@_skip_db
def test_fila_visible_desde_otra_conexion_cuando_sale_el_put(monkeypatch):
    """B10: la intencion pre-HTTP es durable: cuando sale el PUT, otra
    conexion ya ve la fila pendiente (M01 muere aqui tambien)."""
    with _db_dsn("orbit_aj_put") as (conn, dsn_db):
        camp, _cfg = _siembra(conn)
        remoto = {EXTERNA: {"budget": {"budget": 100.0, "budgetType": "DAILY"}}}
        base, _vistos = _handler_campanas(remoto)
        _creds_fake(monkeypatch)
        plan = _plan(conn, camp, CambiarPresupuesto(presupuesto_diario=Decimal("120")))
        visto: dict = {}

        def handler(request: httpx.Request) -> httpx.Response:
            if request.method == "PUT":
                with psycopg.connect(dsn_db, autocommit=True) as otra:
                    visto["filas"] = otra.execute(
                        "SELECT id, confirmado_el IS NOT NULL FROM campana_ajuste"
                    ).fetchall()
            return base(request)

        c2 = psycopg.connect(dsn_db)
        try:
            hecho = apply_ajustes.aplica_ajuste_campana(
                c2,
                plan,
                huella=plan.huella(),
                confirmacion="APLICAR AJUSTE",
                actor="dueno",
                transport=httpx.MockTransport(handler),
            )
        finally:
            c2.close()
        assert visto["filas"] == [(hecho.ajuste_id, False)]


@_skip_db
def test_put_500_sale_como_error_de_amazon(monkeypatch):
    """No-bloq 3: PUT con 500 persistente lanza AdsApiError (502 por
    HTTP via _ERRORES_AJUSTE), no 500."""
    with _db("orbit_aj_e500") as conn:
        camp, _cfg = _siembra(conn)
        remoto = {EXTERNA: {"budget": {"budget": 100.0, "budgetType": "DAILY"}}}
        base, _vistos = _handler_campanas(remoto)
        _creds_fake(monkeypatch)
        plan = _plan(conn, camp, CambiarPresupuesto(presupuesto_diario=Decimal("120")))

        def handler(request: httpx.Request) -> httpx.Response:
            if request.method == "PUT":
                return httpx.Response(500, json={"message": "caido"})
            return base(request)

        with pytest.raises(AdsApiError):
            apply_ajustes.aplica_ajuste_campana(
                conn,
                plan,
                huella=plan.huella(),
                confirmacion="APLICAR AJUSTE",
                actor="dueno",
                transport=httpx.MockTransport(handler),
            )


@_skip_db
def test_readback_500_sale_como_error_de_amazon(monkeypatch):
    """No-bloq 3: readback con 500 persistente lanza AdsApiError (502
    por HTTP), con la fila pendiente reintentable."""
    with _db("orbit_aj_r500") as conn:
        import time

        camp, _cfg = _siembra(conn)
        monkeypatch.setattr(time, "sleep", lambda _s: None)
        remoto = {EXTERNA: {"budget": {"budget": 100.0, "budgetType": "DAILY"}}}
        base, _vistos = _handler_campanas(remoto)
        _creds_fake(monkeypatch)
        plan = _plan(conn, camp, CambiarPresupuesto(presupuesto_diario=Decimal("120")))

        def handler(request: httpx.Request) -> httpx.Response:
            if request.method == "POST" and request.url.path == "/sp/campaigns/list":
                return httpx.Response(500, json={"message": "caido"})
            return base(request)

        with pytest.raises(AdsApiError):
            apply_ajustes.aplica_ajuste_campana(
                conn,
                plan,
                huella=plan.huella(),
                confirmacion="APLICAR AJUSTE",
                actor="dueno",
                transport=httpx.MockTransport(handler),
            )
        fila = conn.execute(
            "SELECT confirmado_el IS NULL FROM campana_ajuste WHERE huella = %s",
            (plan.huella(),),
        ).fetchone()[0]
        assert fila is True


@_skip_db
def test_fila_regreso_visible_desde_otra_conexion_cuando_sale_el_put(monkeypatch):
    """M02: la intencion pre-HTTP del regreso es durable: cuando sale
    su PUT, otra conexion ya ve la fila hija pendiente."""
    with _db_dsn("orbit_aj_rput") as (conn, dsn_db):
        camp, _cfg = _siembra(conn)
        remoto = {EXTERNA: {"budget": {"budget": 100.0, "budgetType": "DAILY"}}}
        base, _vistos = _handler_campanas(remoto)
        _creds_fake(monkeypatch)
        plan = _plan(conn, camp, CambiarPresupuesto(presupuesto_diario=Decimal("120")))
        hecho = apply_ajustes.aplica_ajuste_campana(
            conn,
            plan,
            huella=plan.huella(),
            confirmacion="APLICAR AJUSTE",
            actor="dueno",
            transport=httpx.MockTransport(base),
        )
        visto: dict = {}

        def handler(request: httpx.Request) -> httpx.Response:
            if request.method == "PUT":
                with psycopg.connect(dsn_db, autocommit=True) as otra:
                    visto["filas"] = otra.execute(
                        "SELECT id, regresa_a, confirmado_el IS NOT NULL FROM campana_ajuste"
                        " WHERE regresa_a IS NOT NULL"
                    ).fetchall()
            return base(request)

        c2 = psycopg.connect(dsn_db)
        try:
            hijo = apply_ajustes.regresa_ajuste_campana(
                c2,
                ajuste_id=hecho.ajuste_id,
                actor="dueno",
                transport=httpx.MockTransport(handler),
            )
        finally:
            c2.close()
        assert visto["filas"] == [(hijo.ajuste_id, hecho.ajuste_id, False)]


def _remoto_b11(estrategia="LEGACY_FOR_SALES", top=0, resto=0, producto=40):
    return {
        EXTERNA: {
            "budget": {"budget": 100.0, "budgetType": "DAILY"},
            "dynamicBidding": {
                "strategy": estrategia,
                "placementBidding": [
                    {"placement": "PLACEMENT_TOP", "percentage": top},
                    {"placement": "PLACEMENT_REST_OF_SEARCH", "percentage": resto},
                    {"placement": "PLACEMENT_PRODUCT_PAGE", "percentage": producto},
                ],
            },
        }
    }


def _tops_b11(remoto):
    return {
        p["placement"]: p["percentage"]
        for p in remoto[EXTERNA]["dynamicBidding"]["placementBidding"]
    }


@_skip_db
def test_ubicacion_no_toca_otro_placement_de_consola(monkeypatch):
    """B11: el dueno puso +30 % en resto en la consola tras el sync;
    cambiar arriba de busqueda manda SOLO ese placement."""
    with _db("orbit_aj_b11a") as conn:
        camp, _cfg = _siembra(conn)
        remoto = _remoto_b11(resto=30)
        handler, vistos = _handler_mezcla(remoto)
        _creds_fake(monkeypatch)
        plan = _plan(
            conn, camp, CambiarAjusteUbicacion(ubicacion="arriba_de_busqueda", porcentaje=20)
        )
        hecho = apply_ajustes.aplica_ajuste_campana(
            conn,
            plan,
            huella=plan.huella(),
            confirmacion="APLICAR AJUSTE",
            actor="dueno",
            transport=httpx.MockTransport(handler),
        )
        assert hecho.confirmada is True
        (put,) = _puts(vistos)
        assert put["dynamicBidding"]["placementBidding"] == [
            {"placement": "PLACEMENT_TOP", "percentage": 20}
        ]
        assert _tops_b11(remoto)["PLACEMENT_REST_OF_SEARCH"] == 30


@_skip_db
def test_ubicacion_aborta_si_la_estrategia_viva_difiere(monkeypatch):
    """AUTO-04: el dueno cambio la estrategia en la consola tras el sync.
    Los techos de la politica dependen de ella, asi que la lectura viva
    manda y el ajuste se aborta sin PUT."""
    with _db("orbit_aj_b11b") as conn:
        camp, _cfg = _siembra(conn)
        remoto = _remoto_b11(estrategia="AUTO_FOR_SALES")
        handler, vistos = _handler_mezcla(remoto)
        _creds_fake(monkeypatch)
        plan = _plan(
            conn, camp, CambiarAjusteUbicacion(ubicacion="arriba_de_busqueda", porcentaje=20)
        )
        with pytest.raises(apply_ajustes.CambioExternoDetectado):
            apply_ajustes.aplica_ajuste_campana(
                conn,
                plan,
                huella=plan.huella(),
                confirmacion="APLICAR AJUSTE",
                actor="dueno",
                transport=httpx.MockTransport(handler),
            )
        assert _puts(vistos) == []
        assert remoto[EXTERNA]["dynamicBidding"]["strategy"] == "AUTO_FOR_SALES"


@_skip_db
def test_regresar_ubicacion_solo_restaura_su_placement(monkeypatch):
    """B11: A = top 0->20, B = resto 0->30. Regresar A deja el +30 % de
    B; regresar B no vuelve a subir A."""
    with _db("orbit_aj_b11c") as conn:
        camp, _cfg = _siembra(conn)
        remoto = _remoto_b11()
        handler, vistos = _handler_mezcla(remoto)
        _creds_fake(monkeypatch)
        transporte = httpx.MockTransport(handler)

        def _aplica(ubicacion, pct):
            plan = _plan(conn, camp, CambiarAjusteUbicacion(ubicacion=ubicacion, porcentaje=pct))
            return apply_ajustes.aplica_ajuste_campana(
                conn,
                plan,
                huella=plan.huella(),
                confirmacion="APLICAR AJUSTE",
                actor="dueno",
                transport=transporte,
            )

        a1 = _aplica("arriba_de_busqueda", 20)
        a2 = _aplica("resto_de_busqueda", 30)
        r1 = apply_ajustes.regresa_ajuste_campana(
            conn, ajuste_id=a1.ajuste_id, actor="dueno", transport=transporte
        )
        assert r1.confirmada is True
        assert _puts(vistos)[-1]["dynamicBidding"]["placementBidding"] == [
            {"placement": "PLACEMENT_TOP", "percentage": 0}
        ]
        assert _tops_b11(remoto)["PLACEMENT_REST_OF_SEARCH"] == 30
        r2 = apply_ajustes.regresa_ajuste_campana(
            conn, ajuste_id=a2.ajuste_id, actor="dueno", transport=transporte
        )
        assert r2.confirmada is True
        assert _puts(vistos)[-1]["dynamicBidding"]["placementBidding"] == [
            {"placement": "PLACEMENT_REST_OF_SEARCH", "percentage": 0}
        ]
        assert _tops_b11(remoto).get("PLACEMENT_TOP", 0) == 0


@_skip_db
def test_reconcilia_sella_aunque_otro_campo_haya_cambiado(monkeypatch):
    """B12: PUT aplicado + sync que observo el campo del ajuste con OTRO
    campo distinto: la reconciliacion sella (Amazon tiene el ajuste)."""
    import time
    from dataclasses import replace

    from app.ads.campana_config import guarda_config

    with _db("orbit_aj_b12") as conn:
        camp, _cfg = _siembra(conn)
        remoto = _remoto_b11()
        base, vistos = _handler_mezcla(remoto)
        _creds_fake(monkeypatch)
        monkeypatch.setattr(time, "sleep", lambda _s: None)
        ajuste = CambiarAjusteUbicacion(ubicacion="arriba_de_busqueda", porcentaje=20)
        plan = _plan(conn, camp, ajuste)
        cae = {"si": True}

        def con_readback_caido(request: httpx.Request) -> httpx.Response:
            if (
                cae["si"]
                and request.method == "POST"
                and request.url.path == "/sp/campaigns/list"
                and any(r.method == "PUT" for r in vistos)
            ):
                return httpx.Response(500, json={"message": "caido"})
            return base(request)

        with pytest.raises(AdsApiError):
            apply_ajustes.aplica_ajuste_campana(
                conn,
                plan,
                huella=plan.huella(),
                confirmacion="APLICAR AJUSTE",
                actor="dueno",
                transport=httpx.MockTransport(con_readback_caido),
            )
        cae["si"] = False
        import datetime as dt

        guarda_config(
            conn,
            "amazon_mx",
            [replace(_vigente_config(), ajuste_top_pct=20, presupuesto_diario=Decimal("150"))],
            dt.datetime.now(dt.UTC),
        )
        hecho = apply_ajustes.reconcilia_ajuste_campana(
            conn, camp, "ajuste_ubicacion", ajuste, huella=plan.huella(), actor="dueno"
        )
        assert hecho.confirmada is True
        fila = conn.execute(
            "SELECT confirmado_el IS NOT NULL FROM campana_ajuste WHERE huella = %s",
            (plan.huella(),),
        ).fetchone()[0]
        assert fila is True


@_skip_db
def test_reconcilia_con_campo_distinto_no_sella(monkeypatch):
    """N6: si ni el campo del ajuste esta en el destino, la
    reconciliacion responde desactualizada sin sellar."""
    import time
    from dataclasses import replace

    from app.ads.campana_config import guarda_config

    with _db("orbit_aj_n6") as conn:
        camp, _cfg = _siembra(conn)
        remoto = _remoto_b11()
        base, vistos = _handler_mezcla(remoto)
        _creds_fake(monkeypatch)
        monkeypatch.setattr(time, "sleep", lambda _s: None)
        ajuste = CambiarAjusteUbicacion(ubicacion="arriba_de_busqueda", porcentaje=20)
        plan = _plan(conn, camp, ajuste)
        cae = {"si": True}

        def con_readback_caido(request: httpx.Request) -> httpx.Response:
            if (
                cae["si"]
                and request.method == "POST"
                and request.url.path == "/sp/campaigns/list"
                and any(r.method == "PUT" for r in vistos)
            ):
                return httpx.Response(500, json={"message": "caido"})
            return base(request)

        with pytest.raises(AdsApiError):
            apply_ajustes.aplica_ajuste_campana(
                conn,
                plan,
                huella=plan.huella(),
                confirmacion="APLICAR AJUSTE",
                actor="dueno",
                transport=httpx.MockTransport(con_readback_caido),
            )
        import datetime as dt

        guarda_config(
            conn,
            "amazon_mx",
            [replace(_vigente_config(), ajuste_top_pct=30)],
            dt.datetime.now(dt.UTC),
        )
        with pytest.raises(apply_ajustes.HuellaDesactualizada):
            apply_ajustes.reconcilia_ajuste_campana(
                conn, camp, "ajuste_ubicacion", ajuste, huella=plan.huella(), actor="dueno"
            )
        fila = conn.execute(
            "SELECT confirmado_el IS NOT NULL FROM campana_ajuste WHERE huella = %s",
            (plan.huella(),),
        ).fetchone()[0]
        assert fila is False


@_skip_db
def test_candado_perdido_responde_en_curso_sin_put(monkeypatch):
    """N8: otra conexion retiene el candado del acto: aplicar responde
    AjusteEnCurso (409) sin PUT."""
    with _db_dsn("orbit_aj_n8") as (conn, dsn_db):
        camp, _cfg = _siembra(conn)
        remoto = {EXTERNA: {"budget": {"budget": 100.0, "budgetType": "DAILY"}}}
        base, vistos = _handler_campanas(remoto)
        _creds_fake(monkeypatch)
        plan = _plan(conn, camp, CambiarPresupuesto(presupuesto_diario=Decimal("120")))
        c1 = psycopg.connect(dsn_db)
        c2 = psycopg.connect(dsn_db)
        try:
            c1.execute(
                "SELECT pg_advisory_xact_lock(hashtext(%s))",
                (f"campana:{camp}:presupuesto_diario",),
            )
            with pytest.raises(apply_ajustes.AjusteEnCurso):
                apply_ajustes.aplica_ajuste_campana(
                    c2,
                    plan,
                    huella=plan.huella(),
                    confirmacion="APLICAR AJUSTE",
                    actor="dueno",
                    transport=httpx.MockTransport(base),
                )
            assert _puts(vistos) == []
        finally:
            c1.rollback()
            c1.close()
            c2.close()


@_skip_db
def test_acto_ya_confirmado_no_repite_put(monkeypatch):
    """N9: si otro intento ya confirmo la fila cuando se toma el
    candado, se vuelve sin PUT (unidad sobre _aplica_y_confirma: por
    el camino publico el interleaving no es determinista)."""
    with _db("orbit_aj_n9") as conn:
        from app.ads.campana_config import cuerpo_put_campana

        camp, _cfg = _siembra(conn)
        remoto = {EXTERNA: {"budget": {"budget": 100.0, "budgetType": "DAILY"}}}
        handler, _vistos = _handler_campanas(remoto)
        _creds_fake(monkeypatch)
        plan = _plan(conn, camp, CambiarPresupuesto(presupuesto_diario=Decimal("120")))
        hecho = apply_ajustes.aplica_ajuste_campana(
            conn,
            plan,
            huella=plan.huella(),
            confirmacion="APLICAR AJUSTE",
            actor="dueno",
            transport=httpx.MockTransport(handler),
        )
        assert hecho.confirmada is True

        class _Stub:
            def __init__(self):
                self.puts = []

            def ajustar_campana(self, externa, cuerpo):
                self.puts.append((externa, cuerpo))

            def list_sellado(self, _path, _body):
                class _R:
                    def json(s):
                        return {"campaigns": [cuerpo_put_campana(plan.despues)]}

                return _R()

        stub = _Stub()
        apply_ajustes._aplica_y_confirma(
            conn,
            stub,
            plan.plataforma,
            plan.clase,
            plan.despues,
            plan.ajuste,
            campana_id=camp,
            ajuste_id=hecho.ajuste_id,
            previa=plan.antes,
        )
        assert stub.puts == []


@_skip_db
def test_regreso_con_clase_ya_en_antes_no_manda_put(monkeypatch):
    """N10: la clase volvio a antes por fuera (sync observo cambio
    manual) aunque el completo difiera: regresar responde
    AjusteYaRegresado sin PUT."""
    import datetime as dt
    from dataclasses import replace

    from app.ads.campana_config import guarda_config

    with _db("orbit_aj_n10") as conn:
        camp, _cfg = _siembra(conn)
        remoto = _remoto_b11()
        handler, vistos = _handler_mezcla(remoto)
        _creds_fake(monkeypatch)
        transporte = httpx.MockTransport(handler)
        plan = _plan(
            conn, camp, CambiarAjusteUbicacion(ubicacion="arriba_de_busqueda", porcentaje=50)
        )
        hecho = apply_ajustes.aplica_ajuste_campana(
            conn,
            plan,
            huella=plan.huella(),
            confirmacion="APLICAR AJUSTE",
            actor="dueno",
            transport=transporte,
        )
        assert hecho.confirmada is True
        guarda_config(
            conn,
            "amazon_mx",
            [replace(_vigente_config(), presupuesto_diario=Decimal("150"))],
            dt.datetime.now(dt.UTC),
        )
        with pytest.raises(apply_ajustes.AjusteYaRegresado):
            apply_ajustes.regresa_ajuste_campana(
                conn, ajuste_id=hecho.ajuste_id, actor="dueno", transport=transporte
            )
        assert len(_puts(vistos)) == 1


@_skip_db
def test_put_aborta_si_el_dueno_cambio_la_ubicacion_en_consola(monkeypatch):
    """AUTO-04: la lectura viva manda. Si la consola de Amazon tiene otro
    porcentaje que el juzgado, no se manda PUT (ni manual ni automatico)."""
    from app.ads.campana_config import cuerpo_put_campana

    with _db("orbit_aj_guard") as conn:
        camp, _cfg = _siembra(conn)
        remoto = {
            EXTERNA: {
                k: v for k, v in cuerpo_put_campana(_vigente_config()).items() if k != "campaignId"
            }
        }
        remoto[EXTERNA]["dynamicBidding"]["placementBidding"] = [
            {"placement": "PLACEMENT_TOP", "percentage": 25}
        ]
        handler, vistos = _handler_mezcla(remoto)
        _creds_fake(monkeypatch)
        plan = _plan(
            conn, camp, CambiarAjusteUbicacion(ubicacion="arriba_de_busqueda", porcentaje=15)
        )
        with pytest.raises(apply_ajustes.CambioExternoDetectado):
            apply_ajustes.aplica_ajuste_campana(
                conn,
                plan,
                huella=plan.huella(),
                confirmacion="APLICAR AJUSTE",
                actor="dueno",
                transport=httpx.MockTransport(handler),
            )
        assert _puts(vistos) == []


def test_config_leida_rechaza_campaigns_null_o_no_lista():
    """Punto 14a (#788): `campaigns: null` o no-lista devuelve None sin TypeError."""

    class _Resp:
        def __init__(self, payload):
            self._payload = payload

        def json(self):
            return self._payload

    class _Cli:
        def __init__(self, payload):
            self._payload = payload

        def list_sellado(self, _path, _body):
            return _Resp(self._payload)

    for payload in ({"campaigns": None}, {"campaigns": "invalido"}, {"campaigns": {}}, {}):
        assert apply_ajustes._config_leida(_Cli(payload), "amazon_mx", EXTERNA) is None


@_skip_db
def test_ya_en_destino_no_sella_orden_nueva_y_si_sella_al_recuperar(monkeypatch):
    """Punto 2 (#788): una orden manual nueva nunca se sella sin PUT aunque el
    dueno fije exactamente el valor destino entre la lectura previa y el
    candado; una orden pendiente de un intento anterior si sella al recuperar."""
    from app.ads.campana_config import cuerpo_put_campana

    with _db("orbit_aj_p2") as conn:
        camp, _cfg = _siembra(conn)
        _creds_fake(monkeypatch)
        plan = _plan(
            conn, camp, CambiarAjusteUbicacion(ubicacion="arriba_de_busqueda", porcentaje=15)
        )
        base = cuerpo_put_campana(_vigente_config())
        destino = copy.deepcopy(base)
        destino["dynamicBidding"]["placementBidding"] = [
            {"placement": "PLACEMENT_TOP", "percentage": 15},
            {"placement": "PLACEMENT_PRODUCT_PAGE", "percentage": 40},
        ]

        lecturas = [base, destino]
        puts = []

        def handler_nueva(request: httpx.Request) -> httpx.Response:
            if request.url.host == "api.amazon.com":
                return httpx.Response(200, json={"access_token": "fake", "expires_in": 3600})
            if request.method == "GET" and request.url.path == "/v2/profiles":
                return httpx.Response(200, json=[PERFIL_MX_RAW])
            if request.method == "POST" and request.url.path == "/sp/campaigns/list":
                item = lecturas.pop(0) if lecturas else destino
                return httpx.Response(200, json={"campaigns": [item]})
            if request.method == "PUT" and request.url.path == "/sp/campaigns":
                puts.append(request)
                return httpx.Response(207, json={"campaigns": [{"code": "200"}]})
            raise AssertionError(f"inesperado: {request.method} {request.url.path}")

        with pytest.raises(apply_ajustes.CambioExternoDetectado):
            apply_ajustes.aplica_ajuste_campana(
                conn,
                plan,
                huella=plan.huella(),
                confirmacion="APLICAR AJUSTE",
                actor="dueno",
                transport=httpx.MockTransport(handler_nueva),
            )
        assert puts == []
        assert conn.execute(
            "SELECT count(*), bool_and(confirmado_el IS NULL) FROM campana_ajuste"
        ).fetchone() == (1, True)

        hecho = apply_ajustes.aplica_ajuste_campana(
            conn,
            plan,
            huella=plan.huella(),
            confirmacion="APLICAR AJUSTE",
            actor="dueno",
            transport=httpx.MockTransport(handler_nueva),
        )
        assert hecho.confirmada is True
        assert puts == []
        assert conn.execute(
            "SELECT confirmado_el IS NOT NULL FROM campana_ajuste WHERE id = %s",
            (hecho.ajuste_id,),
        ).fetchone() == (True,)


@_skip_db
def test_aplica_y_regresa_cierran_cliente_http_solo_si_crearon_transporte(monkeypatch):
    """Punto 5 (#788) + sugerencia 1 de Opus: `aplica_ajuste_campana` y
    `regresa_ajuste_campana` cierran el cliente en `finally` (exito y error)
    cuando `transport is None`, y no cierran un transporte inyectado."""
    from app.ads.campana_config import cuerpo_put_campana
    from app.ads.client import AdsApiError

    with _db("orbit_aj_p5") as conn:
        camp, _cfg = _siembra(conn)
        _creds_fake(monkeypatch)
        remoto = {
            EXTERNA: {
                k: v for k, v in cuerpo_put_campana(_vigente_config()).items() if k != "campaignId"
            }
        }
        handler, _vistos = _handler_mezcla(remoto)

        cerrados_inyectado = []

        class _TransportEspia(httpx.MockTransport):
            def close(self) -> None:
                cerrados_inyectado.append("cerrado")
                super().close()

        espia_t = _TransportEspia(handler)
        plan = _plan(
            conn, camp, CambiarAjusteUbicacion(ubicacion="arriba_de_busqueda", porcentaje=20)
        )
        hecho = apply_ajustes.aplica_ajuste_campana(
            conn,
            plan,
            huella=plan.huella(),
            confirmacion="APLICAR AJUSTE",
            actor="dueno",
            transport=espia_t,
        )
        assert hecho.confirmada is True
        assert cerrados_inyectado == []

        reg = apply_ajustes.regresa_ajuste_campana(
            conn, ajuste_id=hecho.ajuste_id, actor="dueno", transport=espia_t
        )
        assert reg.confirmada is True
        assert cerrados_inyectado == []

        cerrados_propio = []

        class _ClienteEspia:
            def __init__(self, real, *, boom_list=False, boom_close=False):
                self._real = real
                self._boom_list = boom_list
                self._boom_close = boom_close

            def list_sellado(self, path, body):
                if self._boom_list:
                    raise AdsApiError("status=500")
                return self._real.list_sellado(path, body)

            def ajustar_campana(self, externa, cuerpo):
                return self._real.ajustar_campana(externa, cuerpo)

            def close(self):
                cerrados_propio.append("cerrado")
                if self._boom_close:
                    raise RuntimeError("boom close")
                self._real.close()

        real_fabrica = apply._cliente_ajuste

        def _instala(boom_list=False, boom_close=False):
            def _fabrica(plat, *, transport=None):
                real = real_fabrica(plat, transport=httpx.MockTransport(handler))
                return _ClienteEspia(real, boom_list=boom_list, boom_close=boom_close)

            monkeypatch.setattr(apply, "_cliente_ajuste", _fabrica)

        plan2 = _plan(
            conn, camp, CambiarAjusteUbicacion(ubicacion="arriba_de_busqueda", porcentaje=30)
        )
        _instala(boom_list=True, boom_close=True)
        with pytest.raises(AdsApiError, match="500"):
            apply_ajustes.aplica_ajuste_campana(
                conn, plan2, huella=plan2.huella(), confirmacion="APLICAR AJUSTE", actor="dueno"
            )
        assert len(cerrados_propio) == 1

        _instala(boom_list=False, boom_close=False)
        hecho2 = apply_ajustes.aplica_ajuste_campana(
            conn, plan2, huella=plan2.huella(), confirmacion="APLICAR AJUSTE", actor="dueno"
        )
        assert hecho2.confirmada is True
        assert len(cerrados_propio) == 2

        _instala(boom_list=True, boom_close=True)
        with pytest.raises(AdsApiError, match="500"):
            apply_ajustes.regresa_ajuste_campana(conn, ajuste_id=hecho2.ajuste_id, actor="dueno")
        assert len(cerrados_propio) == 3

        _instala(boom_list=False, boom_close=False)
        reg2 = apply_ajustes.regresa_ajuste_campana(conn, ajuste_id=hecho2.ajuste_id, actor="dueno")
        assert reg2.confirmada is True
        assert len(cerrados_propio) == 4


@_skip_db
def test_ubicacion_manual_falla_cerrado_con_lectura_vacia_o_sin_estrategia(monkeypatch):
    """P2-B: lectura viva vacia, nula, de otra campana o sin estrategia cierra
    fail-closed antes de insertar fila o mandar PUT en aplicar y regresar."""
    msg = "Amazon no devolvió la configuración completa de la campaña; no se envió el cambio"
    payloads_incompletos = (
        {"campaigns": []},
        {"campaigns": None},
        {"campaigns": [{"campaignId": "99999999999999", "dynamicBidding": {"strategy": "MANUAL"}}]},
        {"campaigns": [{"campaignId": EXTERNA}]},
        {"campaigns": [{"campaignId": EXTERNA, "dynamicBidding": {}}]},
    )

    def _handler_list_incompleto(payload, puts_out):
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.host == "api.amazon.com":
                return httpx.Response(200, json={"access_token": "fake", "expires_in": 3600})
            if request.method == "GET" and request.url.path == "/v2/profiles":
                return httpx.Response(200, json=[PERFIL_MX_RAW])
            if request.method == "POST" and request.url.path == "/sp/campaigns/list":
                return httpx.Response(200, json=payload)
            if request.method == "PUT" and request.url.path == "/sp/campaigns":
                puts_out.append(request)
                return httpx.Response(207, json={"campaigns": [{"code": "200"}]})
            raise AssertionError(f"request inesperado: {request.method} {request.url.path}")

        return handler

    with _db("orbit_aj_p2b_pre") as conn:
        camp, _cfg = _siembra(conn)
        _creds_fake(monkeypatch)
        plan = _plan(
            conn, camp, CambiarAjusteUbicacion(ubicacion="arriba_de_busqueda", porcentaje=20)
        )
        for payload in payloads_incompletos:
            puts: list[httpx.Request] = []
            with pytest.raises(apply_ajustes.AjusteNoConfirmado, match=msg):
                apply_ajustes.aplica_ajuste_campana(
                    conn,
                    plan,
                    huella=plan.huella(),
                    confirmacion="APLICAR AJUSTE",
                    actor="dueno",
                    transport=httpx.MockTransport(_handler_list_incompleto(payload, puts)),
                )
            assert puts == []
            assert conn.execute("SELECT count(*) FROM campana_ajuste").fetchone()[0] == 0

        # Aplica uno valido para probar el regreso con lectura vacia y sin estrategia.
        remoto = _remoto_b11()
        handler_ok, _vistos = _handler_mezcla(remoto)
        hecho = apply_ajustes.aplica_ajuste_campana(
            conn,
            plan,
            huella=plan.huella(),
            confirmacion="APLICAR AJUSTE",
            actor="dueno",
            transport=httpx.MockTransport(handler_ok),
        )
        assert hecho.confirmada is True
        for payload in ({"campaigns": []}, {"campaigns": [{"campaignId": EXTERNA}]}):
            puts_reg: list[httpx.Request] = []
            with pytest.raises(apply_ajustes.AjusteNoConfirmado, match=msg):
                apply_ajustes.regresa_ajuste_campana(
                    conn,
                    ajuste_id=hecho.ajuste_id,
                    actor="dueno",
                    transport=httpx.MockTransport(_handler_list_incompleto(payload, puts_reg)),
                )
            assert puts_reg == []
            assert conn.execute("SELECT count(*) FROM campana_ajuste").fetchone()[0] == 1


@_skip_db
def test_ubicacion_manual_falla_cerrado_en_segunda_lectura_y_recuperacion(monkeypatch):
    """P2-B: la segunda lectura bajo candado y la recuperacion tambien fallan
    cerrado sin PUT; 401/403 y 500 pre-INSERT no dejan fila; reintentar con
    lectura completa reutiliza y sella la misma fila sin duplicarla."""
    import time

    from app.ads.campana_config import cuerpo_put_campana
    from app.ads.client import AdsApiError

    msg = "Amazon no devolvió la configuración completa de la campaña; no se envió el cambio"
    monkeypatch.setattr(time, "sleep", lambda _s: None)

    with _db("orbit_aj_p2b_lock") as conn:
        camp, _cfg = _siembra(conn)
        _creds_fake(monkeypatch)
        plan = _plan(
            conn, camp, CambiarAjusteUbicacion(ubicacion="arriba_de_busqueda", porcentaje=20)
        )

        # 403 y 500 pre-INSERT no dejan fila ni PUT.
        for codigo in (403, 500):
            puts_err: list[httpx.Request] = []

            def _handler_err(
                request: httpx.Request,
                status: int = codigo,
                puts_lista: list[httpx.Request] = puts_err,
            ) -> httpx.Response:
                if request.url.host == "api.amazon.com":
                    return httpx.Response(200, json={"access_token": "fake", "expires_in": 3600})
                if request.method == "GET" and request.url.path == "/v2/profiles":
                    return httpx.Response(200, json=[PERFIL_MX_RAW])
                if request.method == "POST" and request.url.path == "/sp/campaigns/list":
                    return httpx.Response(status, json={"message": f"http {status}"})
                if request.method == "PUT":
                    puts_lista.append(request)
                raise AssertionError(f"inesperado: {request.method} {request.url.path}")

            with pytest.raises(AdsApiError):
                apply_ajustes.aplica_ajuste_campana(
                    conn,
                    plan,
                    huella=plan.huella(),
                    confirmacion="APLICAR AJUSTE",
                    actor="dueno",
                    transport=httpx.MockTransport(_handler_err),
                )
            assert puts_err == []
            assert conn.execute("SELECT count(*) FROM campana_ajuste").fetchone()[0] == 0

        # Orden nueva: 1a lectura completa, 2a bajo candado vacia -> 0 PUTs, 1 fila pendiente.
        base = cuerpo_put_campana(_vigente_config())
        destino = copy.deepcopy(base)
        destino["dynamicBidding"]["placementBidding"] = [
            {"placement": "PLACEMENT_TOP", "percentage": 20},
            {"placement": "PLACEMENT_PRODUCT_PAGE", "percentage": 40},
        ]
        secuencia: list[dict] = [
            {"campaigns": [base]},
            {"campaigns": []},
            {"campaigns": [{"campaignId": EXTERNA}]},
            {"campaigns": [base]},
            {"campaigns": [destino]},
        ]
        puts: list[httpx.Request] = []

        def handler_seq(request: httpx.Request) -> httpx.Response:
            if request.url.host == "api.amazon.com":
                return httpx.Response(200, json={"access_token": "fake", "expires_in": 3600})
            if request.method == "GET" and request.url.path == "/v2/profiles":
                return httpx.Response(200, json=[PERFIL_MX_RAW])
            if request.method == "POST" and request.url.path == "/sp/campaigns/list":
                return httpx.Response(200, json=secuencia.pop(0))
            if request.method == "PUT" and request.url.path == "/sp/campaigns":
                puts.append(request)
                return httpx.Response(207, json={"campaigns": [{"code": "200"}]})
            raise AssertionError(f"inesperado: {request.method} {request.url.path}")

        transporte = httpx.MockTransport(handler_seq)
        with pytest.raises(apply_ajustes.AjusteNoConfirmado, match=msg):
            apply_ajustes.aplica_ajuste_campana(
                conn,
                plan,
                huella=plan.huella(),
                confirmacion="APLICAR AJUSTE",
                actor="dueno",
                transport=transporte,
            )
        assert puts == []
        (pend_id,) = conn.execute(
            "SELECT id FROM campana_ajuste WHERE confirmado_el IS NULL"
        ).fetchone()

        # Reintento (recuperando=True) con lectura sin dynamicBidding -> 0 PUTs, sin duplicar.
        with pytest.raises(apply_ajustes.AjusteNoConfirmado, match=msg):
            apply_ajustes.aplica_ajuste_campana(
                conn,
                plan,
                huella=plan.huella(),
                confirmacion="APLICAR AJUSTE",
                actor="dueno",
                transport=transporte,
            )
        assert puts == []
        assert conn.execute("SELECT count(*) FROM campana_ajuste").fetchone()[0] == 1

        # Reintento con lectura completa -> reutiliza pend_id, manda 1 PUT y sella.
        hecho = apply_ajustes.aplica_ajuste_campana(
            conn,
            plan,
            huella=plan.huella(),
            confirmacion="APLICAR AJUSTE",
            actor="dueno",
            transport=transporte,
        )
        assert (hecho.ajuste_id, hecho.confirmada, len(puts)) == (pend_id, True, 1)
        assert conn.execute("SELECT count(*) FROM campana_ajuste").fetchone()[0] == 1

        # Mismo patron en regreso: 1a completa, 2a sin strategy -> 0 PUTs; recuperacion
        # vacia -> 0 PUTs; recuperacion completa -> reutiliza fila hija y sella.
        secuencia.extend(
            [
                {"campaigns": [destino]},
                {"campaigns": [{"campaignId": EXTERNA, "dynamicBidding": {}}]},
                {"campaigns": []},
                {"campaigns": [destino]},
                {"campaigns": [base]},
            ]
        )
        with pytest.raises(apply_ajustes.AjusteNoConfirmado, match=msg):
            apply_ajustes.regresa_ajuste_campana(
                conn, ajuste_id=hecho.ajuste_id, actor="dueno", transport=transporte
            )
        assert len(puts) == 1
        (hijo_id,) = conn.execute(
            "SELECT id FROM campana_ajuste WHERE regresa_a = %s AND confirmado_el IS NULL",
            (hecho.ajuste_id,),
        ).fetchone()

        with pytest.raises(apply_ajustes.AjusteNoConfirmado, match=msg):
            apply_ajustes.regresa_ajuste_campana(
                conn, ajuste_id=hecho.ajuste_id, actor="dueno", transport=transporte
            )
        assert len(puts) == 1

        reg = apply_ajustes.regresa_ajuste_campana(
            conn, ajuste_id=hecho.ajuste_id, actor="dueno", transport=transporte
        )
        assert (reg.ajuste_id, reg.confirmada, len(puts)) == (hijo_id, True, 2)
        assert conn.execute("SELECT count(*) FROM campana_ajuste").fetchone()[0] == 2


@_skip_db
def test_orden_posterior_budget_live_invalida_ajuste_manual_y_shadow_no(monkeypatch):
    """AUTO05-05: decision(kind='budget') posterior de lote live invalida ajuste manual;
    un lote shadow o ajuste de ubicacion no invalidan."""
    from tests.helpers.pg import db_desde_template

    with db_desde_template("orbit_aj_ord_auto") as (conn, _dsn):
        camp, cfg_id = _siembra(conn)
        _creds_fake(monkeypatch)
        # Creamos grupo y estructura minima para lotes budget.
        conn.execute(
            "INSERT INTO fabrica_lote (lote, platform, tipo_producto, nombre_base, go_literal,"
            " huella, plan, modo_goal, estado)"
            " VALUES ('l-ord', 'amazon_mx', 'collar', 'O', 'CREAR', 'h-ord',"
            " '{}'::jsonb, 'shadow', 'applied')"
        )
        gid = conn.execute(
            "INSERT INTO campana_grupo (platform, tipo_producto, nombre_base, lote,"
            " target_acos_pct, target_derivado_pct, fraccion, target_procedencia, go_literal)"
            " VALUES ('amazon_mx', 'collar', 'O', 'l-ord', 25, 25, 0.50, 'margen_plataforma',"
            " 'CREAR') RETURNING id"
        ).fetchone()[0]
        ag_id = conn.execute(
            "INSERT INTO ad_entity (platform, kind, external_id, parent_id)"
            " VALUES ('amazon_mx', 'ad_group', 'ag-ord', %s) RETURNING id",
            (camp,),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO campana_grupo_rol (grupo_id, rol, ad_entity_id, ad_group_ad_entity_id)"
            " VALUES (%s, 'auto_discovery', %s, %s)",
            (gid, camp, ag_id),
        )
        cv = conn.execute(
            "INSERT INTO config_version (label, settings) VALUES ('ord-cv', '{}'::jsonb)"
            " RETURNING id"
        ).fetchone()[0]
        cyc = conn.execute(
            "INSERT INTO optimizer_cycle (mode, platform) VALUES ('live', 'amazon_mx') RETURNING id"
        ).fetchone()[0]

        t0 = dt.datetime(2026, 12, 13, 10, 0, tzinfo=dt.UTC)
        plan = _plan(conn, camp, CambiarPresupuesto(presupuesto_diario=Decimal("120")))
        # Insertamos ajuste manual pendiente en t0.
        aj_id = conn.execute(
            "INSERT INTO campana_ajuste (campana_id, platform, clase, antes_config_id, despues,"
            " huella, actor, go_literal, creado_el)"
            " VALUES (%s, 'amazon_mx', 'presupuesto', %s, %s::jsonb, %s, 'dueno',"
            " 'APLICAR AJUSTE', %s) RETURNING id",
            (camp, cfg_id, json.dumps(plan.despues.como_json()), plan.huella(), t0),
        ).fetchone()[0]
        # Lote SHADOW posterior (t0 + 5m) NO invalida el ajuste manual.
        l_sh = conn.execute(
            "INSERT INTO presupuesto_lote (huella, cycle_id, config_version_id, grupo_id,"
            " platform, moneda, tipo, modo_origen, evidencia_sha256, total_antes, total_despues)"
            " VALUES ('h-ord-sh', %s, %s, %s, 'amazon_mx', 'MXN', 'redistribucion', 'shadow',"
            " 'ev-sh', 100.00, 100.00) RETURNING id",
            (cyc, cv, gid),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO decision (cycle_id, ad_entity_id, kind, decided_at, config_version_id,"
            " data_observed_at, window_start, window_end, old_value, new_value, value_currency,"
            " inputs, presupuesto_lote_id)"
            " VALUES (%s, %s, 'budget', %s, %s, %s, '2026-11-04', '2026-12-03', 100.00, 90.00,"
            " 'MXN', '{}'::jsonb, %s)",
            (cyc, camp, t0 + dt.timedelta(minutes=5), cv, t0, l_sh),
        )
        conn.commit()
        assert (
            apply_ajustes._superada(
                conn,
                aj_id,
                campana_id=camp,
                clase="presupuesto",
                ajuste=plan.ajuste,
                incluir_pendientes=True,
            )
            is False
        )

        # Lote LIVE posterior (t0 + 10m) pendiente SI invalida el ajuste manual (cero PUT).
        l_lv = conn.execute(
            "INSERT INTO presupuesto_lote (huella, cycle_id, config_version_id, grupo_id,"
            " platform, moneda, tipo, modo_origen, evidencia_sha256, total_antes, total_despues)"
            " VALUES ('h-ord-lv', %s, %s, %s, 'amazon_mx', 'MXN', 'redistribucion', 'live',"
            " 'ev-lv', 100.00, 100.00) RETURNING id",
            (cyc, cv, gid),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO decision (cycle_id, ad_entity_id, kind, decided_at, config_version_id,"
            " data_observed_at, window_start, window_end, old_value, new_value, value_currency,"
            " inputs, presupuesto_lote_id)"
            " VALUES (%s, %s, 'budget', %s, %s, %s, '2026-11-04', '2026-12-03', 100.00, 90.00,"
            " 'MXN', '{}'::jsonb, %s)",
            (cyc, camp, t0 + dt.timedelta(minutes=10), cv, t0, l_lv),
        )
        conn.commit()
        assert (
            apply_ajustes._superada(
                conn,
                aj_id,
                campana_id=camp,
                clase="presupuesto",
                ajuste=plan.ajuste,
                incluir_pendientes=True,
            )
            is True
        )


@_skip_db
def test_empate_timestamp_orden_posterior_manual_gana_a_automatico():
    """AUTO05-05: en empate exacto (creado_el == decided_at), manual (prioridad 1) gana."""
    from app import apply_presupuestos
    from tests.helpers.pg import db_desde_template

    with db_desde_template("orbit_aj_empate") as (conn, _dsn):
        camp, cfg_id = _siembra(conn)
        conn.execute(
            "INSERT INTO fabrica_lote (lote, platform, tipo_producto, nombre_base, go_literal,"
            " huella, plan, modo_goal, estado)"
            " VALUES ('l-emp', 'amazon_mx', 'collar', 'E', 'CREAR', 'h-emp',"
            " '{}'::jsonb, 'shadow', 'applied')"
        )
        gid = conn.execute(
            "INSERT INTO campana_grupo (platform, tipo_producto, nombre_base, lote,"
            " target_acos_pct, target_derivado_pct, fraccion, target_procedencia, go_literal)"
            " VALUES ('amazon_mx', 'collar', 'E', 'l-emp', 25, 25, 0.50, 'margen_plataforma',"
            " 'CREAR') RETURNING id"
        ).fetchone()[0]
        ag_id = conn.execute(
            "INSERT INTO ad_entity (platform, kind, external_id, parent_id)"
            " VALUES ('amazon_mx', 'ad_group', 'ag-emp', %s) RETURNING id",
            (camp,),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO campana_grupo_rol (grupo_id, rol, ad_entity_id, ad_group_ad_entity_id)"
            " VALUES (%s, 'auto_discovery', %s, %s)",
            (gid, camp, ag_id),
        )
        cv = conn.execute(
            "INSERT INTO config_version (label, settings) VALUES ('emp-cv', '{}'::jsonb)"
            " RETURNING id"
        ).fetchone()[0]
        cyc = conn.execute(
            "INSERT INTO optimizer_cycle (mode, platform) VALUES ('live', 'amazon_mx') RETURNING id"
        ).fetchone()[0]
        t_eq = dt.datetime(2026, 12, 13, 11, 0, tzinfo=dt.UTC)
        plan = _plan(conn, camp, CambiarPresupuesto(presupuesto_diario=Decimal("120")))
        aj_id = conn.execute(
            "INSERT INTO campana_ajuste (campana_id, platform, clase, antes_config_id, despues,"
            " huella, actor, go_literal, creado_el)"
            " VALUES (%s, 'amazon_mx', 'presupuesto', %s, %s::jsonb, %s, 'dueno',"
            " 'APLICAR AJUSTE', %s) RETURNING id",
            (camp, cfg_id, json.dumps(plan.despues.como_json()), plan.huella(), t_eq),
        ).fetchone()[0]
        l_lv = conn.execute(
            "INSERT INTO presupuesto_lote (huella, cycle_id, config_version_id, grupo_id,"
            " platform, moneda, tipo, modo_origen, evidencia_sha256, total_antes, total_despues)"
            " VALUES ('h-emp-lv', %s, %s, %s, 'amazon_mx', 'MXN', 'redistribucion', 'live',"
            " 'ev-emp', 100.00, 100.00) RETURNING id",
            (cyc, cv, gid),
        ).fetchone()[0]
        dec_id = conn.execute(
            "INSERT INTO decision (cycle_id, ad_entity_id, kind, decided_at, config_version_id,"
            " data_observed_at, window_start, window_end, old_value, new_value, value_currency,"
            " inputs, presupuesto_lote_id)"
            " VALUES (%s, %s, 'budget', %s, %s, %s, '2026-11-04', '2026-12-03', 100.00, 90.00,"
            " 'MXN', '{}'::jsonb, %s) RETURNING id",
            (cyc, camp, t_eq, cv, t_eq, l_lv),
        ).fetchone()[0]
        conn.commit()

        # Manual NO es invalidado por la automatica en el mismo instante.
        assert (
            apply_ajustes._superada(
                conn,
                aj_id,
                campana_id=camp,
                clase="presupuesto",
                ajuste=plan.ajuste,
                incluir_pendientes=True,
            )
            is False
        )
        # Automatica SI es invalidada por el manual en el mismo instante.
        assert (
            apply_presupuestos.hay_orden_posterior_presupuesto(
                conn, campana_id=camp, decision_id=dec_id, decided_at=t_eq
            )
            is True
        )
