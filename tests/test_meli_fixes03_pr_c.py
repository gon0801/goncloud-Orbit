"""MELI FIXES 03, PR C: plazo de reloj por corrida (1.4), catalogo incompleto
(1.5), un solo mapa de SKU (1.6c) y mas de 1,000 preguntas y reclamos (1.6e).

Cada prueba entra por la funcion real del flujo. Sin red: transportes falsos y
un reloj falso que avanza mientras se atienden las peticiones.
"""

from __future__ import annotations

import datetime as dt
import json
from decimal import Decimal

import httpx
import pytest
from helpers.pg import db_desde_template
from test_envios_meli_ingesta import MeliFalso as EnviosFalso
from test_envios_meli_ingesta import _envio, _orden
from test_estimacion_meli_commit import NOW as NOW_ESTIMACION
from test_estimacion_meli_commit import RESPUESTA_FEE, _puente_vacio, _semilla
from test_estimacion_meli_commit import _db_dsn as _db_estimacion
from test_fabrica_f2 import _skip_db
from test_ledger_sync import _fila, _snapshot
from test_meli_ads_ingesta import AHORA as AHORA_ADS
from test_meli_ads_ingesta import AYER, ApiFalsa, _metricas
from test_promociones02_c_ingesta import (
    AHORA,
    SpapiFalso,
    _activa,
    _cliente_amazon,
    _detalle_amazon,
    _listing_amazon,
    _observacion_amazon,
)
from test_reputacion import _ITEM, _QUESTIONS, _mock_meli_completo
from test_schema import _test_dsn

from app.envios import meli_ingesta
from app.estimacion_ingest import ejecutar_ingesta as ejecutar_estimacion
from app.ledger import sync_ledger
from app.meli import catalogo
from app.meli.client import ClienteMeli, MeliCredentials, ReputacionError
from app.meli.write_client import MeliWriteClient
from app.meli_ads.ingesta import ingestar_meli_ads
from app.promos.amazon import ingesta_promos as ingesta_amazon
from app.promos.meli import ingesta_promos as ingesta_meli
from app.reputacion import ejecuta_snapshot
from app.spapi.client import SpapiClient
from app.spapi.write_client import SpapiWriteClient

pytestmark = _skip_db


class Reloj:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


@pytest.fixture
def reloj(monkeypatch):
    """Reloj falso para los clientes que las entradas construyen por dentro."""
    falso = Reloj()
    monkeypatch.setattr("app.http_base._reloj", falso, raising=False)
    return falso


def _transporte(reloj: Reloj, responde, avanza: dict | None = None):
    """`responde(request)` y avanza el reloj `avanza[path]` segundos."""
    pedidas: list[str] = []

    def manejar(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        pedidas.append(path)
        reloj.t += (avanza or {}).get(path, 0.0)
        return responde(request)

    transporte = httpx.MockTransport(manejar)
    transporte.pedidas = pedidas
    return transporte


def _secretos(tmp_path, monkeypatch):
    (tmp_path / "meli_tokens.json").write_text(
        json.dumps({"access_token": "tk-de-prueba-pr-c"}), encoding="utf-8"
    )
    monkeypatch.setenv("ORBIT_SECRETS_DIR", str(tmp_path))


def _cliente(transporte, **kw) -> ClienteMeli:
    return ClienteMeli(
        MeliCredentials("tk-de-prueba-pr-c"), transport=transporte, plazo_s=600, **kw
    )


def _corrida(conn, source: str) -> tuple:
    return conn.execute(
        "SELECT ok, rows_written, skip_reason FROM ingest_run WHERE source = %s"
        " ORDER BY id DESC LIMIT 1",
        (source,),
    ).fetchone()


def _cuenta(conn, tabla: str) -> int:
    return conn.execute(f"SELECT count(*) FROM {tabla}").fetchone()[0]


# --- 1.4: plazo de reloj, una entrada real por corrida -------------------------


def test_promos_meli_plazo_vencido_en_la_ultima_publicacion(tmp_path, monkeypatch, reloj):
    _secretos(tmp_path, monkeypatch)
    items = [f"MLM{i}" for i in range(1, 11)]

    def responde(request):
        path = request.url.path
        if path == "/users/me":
            return httpx.Response(200, json={"id": 7})
        if path.startswith("/seller-promotions/users/"):
            return httpx.Response(200, json={"results": [], "paging": {"total": 0}})
        return httpx.Response(200, json=[])

    transporte = _transporte(
        reloj, responde, {f"/seller-promotions/items/{i}": 70.0 for i in items}
    )
    with db_desde_template("orbit_fix03c_promos", base=_test_dsn(), autocommit=True) as (conn, _):
        for item in items:
            _activa(conn, item)
        resultado = ingesta_meli(conn, "meli", transport=transporte, ahora=AHORA)
        ok, escritas, motivo = _corrida(conn, "promos_meli")
        assert (resultado.ok, ok, escritas) == (False, False, 0)
        assert "plazo" in motivo
        assert _cuenta(conn, "promo_observacion") == 0
    # La publicacion que ya no cabia no salio a la red.
    assert sum(p.startswith("/seller-promotions/items/") for p in transporte.pedidas) == 9


def test_promos_meli_retry_after_largo_no_pasa_del_plazo(tmp_path, monkeypatch, reloj):
    """1 de cada 5 publicaciones pide esperar 3,600 s: sin plazo la corrida
    dormiria una hora y terminaria `ok`."""
    _secretos(tmp_path, monkeypatch)
    items = [f"MLM{i}" for i in range(100, 200)]

    def responde(request):
        path = request.url.path
        if path == "/users/me":
            return httpx.Response(200, json={"id": 7})
        if path.startswith("/seller-promotions/users/"):
            return httpx.Response(200, json={"results": [], "paging": {"total": 0}})
        if int(path.rsplit("MLM", 1)[1]) % 5 == 0:
            return httpx.Response(429, headers={"Retry-After": "3600"})
        return httpx.Response(200, json=[])

    def dormir(segundos):
        reloj.t += segundos

    with db_desde_template("orbit_fix03c_429", base=_test_dsn(), autocommit=True) as (conn, _):
        for item in items:
            _activa(conn, item)
        resultado = ingesta_meli(
            conn, "meli", transport=_transporte(reloj, responde), dormir=dormir, ahora=AHORA
        )
        assert resultado.ok is False
        assert _cuenta(conn, "promo_observacion") == 0
    assert reloj.t <= 600


def test_promos_amazon_plazo_vencido_en_la_ultima_lectura():
    reloj = Reloj()
    promos = [{"promotionId": f"P-{i}"} for i in range(1, 4)]
    fake = SpapiFalso(
        abiertas={"totalResults": 3, "promotions": promos},
        detalles={p["promotionId"]: _detalle_amazon(promo_ref=p["promotionId"]) for p in promos},
    )

    def responde(request):
        if request.url.host != "api.amazon.com":
            reloj.t += 160.0
        return fake(request)

    def dormir(segundos):
        reloj.t += segundos

    with db_desde_template("orbit_fix03c_amz", base=_test_dsn(), autocommit=True) as (conn, _):
        _listing_amazon(conn)
        _observacion_amazon(conn)
        cliente = SpapiClient(
            credentials={
                "lwa_app_id": "a",
                "lwa_client_secret": "b",
                "refresh_token": "c",
            },
            transport=httpx.MockTransport(responde),
            sleep=dormir,
            clock=reloj,
        )
        resultado = ingesta_amazon(
            conn, "amazon_mx", cliente=cliente, dormir=dormir, reloj=reloj, ahora=AHORA
        )
        ok, escritas, motivo = _corrida(conn, "promos_amazon_mx")
        assert (resultado.ok, ok, escritas) == (False, False, 0)
        assert "plazo" in motivo
        assert _cuenta(conn, "promo_observacion") == 0


def test_meli_ads_plazo_vencido_no_guarda_nada(reloj):
    api = ApiFalsa().campana("C1").anuncio("MLM1")
    api.dia("C1", AYER, _metricas("10", "100", clicks=3))
    api.dia("MLM1", AYER, _metricas("10", "100", clicks=3))

    def responde(request):
        datos, _ = api.get(request.url.path, dict(request.url.params))
        reloj.t += 200.0
        return httpx.Response(200, json=datos)

    with db_desde_template("orbit_fix03c_ads", base=_test_dsn(), autocommit=True) as (conn, _):
        cliente = _cliente(_transporte(reloj, responde), max_intentos=1)
        with pytest.raises(Exception, match="plazo"):
            ingestar_meli_ads(conn, cliente, ahora=AHORA_ADS)
        ok, escritas, motivo = _corrida(conn, "meli_ads_detalle")
        assert (ok, escritas) == (False, 0)
        assert "plazo" in motivo
        assert _cuenta(conn, "meli_ads_campana_obs") == 0


def test_envios_plazo_vencido_conserva_lo_leido_y_queda_parcial(reloj):
    falso = EnviosFalso(
        paginas=[[_orden(i, 100 + i) for i in range(1, 4)]],
        envios={str(100 + i): _envio(100 + i) for i in range(1, 4)},
    )
    transporte = _transporte(reloj, falso, {"/shipments/101": 400.0, "/shipments/102": 400.0})
    with db_desde_template("orbit_fix03c_envios", base=_test_dsn(), autocommit=True) as (conn, _):
        resultado = meli_ingesta.ejecutar_ingesta(
            conn,
            _cliente(transporte),
            ahora=dt.datetime(2026, 12, 2, 18, 0, tzinfo=dt.UTC),
        )
        ok, escritas, motivo = _corrida(conn, "envios_meli")
        assert resultado.ok is False and ok is False
        assert escritas == 2
        assert "envio_no_leido" in motivo


def test_reputacion_plazo_vencido_en_la_ultima_lectura(tmp_path, monkeypatch, reloj):
    _secretos(tmp_path, monkeypatch)
    completo = _mock_meli_completo()
    transporte = _transporte(
        reloj,
        completo.handle_request,
        {"/post-purchase/v1/claims/search": 700.0},
    )
    with db_desde_template("orbit_fix03c_rep", base=_test_dsn(), autocommit=True) as (conn, dsn):
        monkeypatch.setenv("ORBIT_DSN_INGEST", dsn)
        codigo = ejecuta_snapshot("meli", transport=transporte, secrets_dir=tmp_path)
        ok, escritas, motivo = _corrida(conn, "reputacion_meli")
        assert (codigo, ok, escritas) == (1, False, 0)
        assert "plazo" in motivo
    assert "/questions/search" not in transporte.pedidas


def test_estimacion_plazo_vencido_sella_fallida(tmp_path, reloj):
    with _db_estimacion() as dsn:
        import psycopg

        admin = psycopg.connect(dsn, autocommit=True)
        _semilla(admin)
        cliente = _cliente(_transporte(reloj, lambda _r: httpx.Response(200, json=RESPUESTA_FEE)))
        reloj.t += 700.0
        app_conn = psycopg.connect(dsn)
        try:
            resultado = ejecutar_estimacion(
                app_conn,
                ruta_sqlite=_puente_vacio(tmp_path),
                now_utc=NOW_ESTIMACION,
                meli_client=cliente,
            )
        finally:
            app_conn.close()
        assert resultado.ok is False
        assert resultado.meli_espera_agotada is True
        admin.close()


# --- 1.4 y 1.5: catalogo -------------------------------------------------------


def _item_catalogo(item_id: str) -> dict:
    return {**_ITEM, "id": item_id, "status": "active", "variations": [], "attributes": []}


def _catalogo_falso(items: list[str], *, errores: dict | None = None):
    errores = errores or {}

    def responde(request):
        path = request.url.path
        if path in errores:
            return httpx.Response(errores[path], json={"message": "x"})
        if path == "/users/me":
            return httpx.Response(200, json={"id": 7})
        if path == "/users/7/items/search":
            return httpx.Response(200, json={"results": items, "paging": {"total": len(items)}})
        if path.endswith("/visits/time_window"):
            return httpx.Response(200, json={"total_visits": 3})
        return httpx.Response(200, json=_item_catalogo(path.rsplit("/", 1)[-1]))

    return responde


def _sincroniza(conn, transporte, **kw):
    cliente = _cliente(transporte, max_intentos=1, **kw)
    try:
        return catalogo.sincronizar(conn, cliente, hoy=AHORA.date(), ahora=AHORA)
    finally:
        cliente.close()


@pytest.fixture
def base():
    with db_desde_template("orbit_fix03c_cat", base=_test_dsn(), autocommit=True) as (conn, _):
        yield conn


@pytest.mark.parametrize(
    "errores",
    [{"/items/MLM2": 401}, {"/users/me": 401}, {"/users/me": 403}, {"/users/7/items/search": 403}],
    ids=["pase_vence_en_la_2a", "401_en_users_me", "403_en_users_me", "403_en_el_scan"],
)
def test_catalogo_acceso_rechazado_detiene_y_deja_corrida_fallida(base, reloj, errores):
    transporte = _transporte(reloj, _catalogo_falso(["MLM1", "MLM2", "MLM3"], errores=errores))
    with pytest.raises(ReputacionError):
        _sincroniza(base, transporte)
    ok, escritas, motivo = _corrida(base, "meli_catalogo")
    assert (ok, escritas) == (False, 0)
    assert motivo
    assert _cuenta(base, "meli_publicacion_observation") == 0
    assert "/items/MLM3" not in transporte.pedidas


def test_catalogo_plazo_vencido_antes_de_las_visitas_de_la_ultima(base, reloj):
    transporte = _transporte(
        reloj, _catalogo_falso(["MLM1", "MLM2", "MLM3"]), {"/items/MLM3": 700.0}
    )
    with pytest.raises(Exception, match="plazo"):
        _sincroniza(base, transporte)
    ok, escritas, motivo = _corrida(base, "meli_catalogo")
    assert (ok, escritas) == (False, 0)
    assert "plazo" in motivo


def test_catalogo_publicacion_cerrada_404_es_salto_normal(base, reloj):
    transporte = _transporte(reloj, _catalogo_falso(["MLM1", "MLM2"], errores={"/items/MLM2": 404}))
    resultado = _sincroniza(base, transporte)
    ok, escritas, _motivo = _corrida(base, "meli_catalogo")
    assert (resultado.ok, ok, escritas) == (True, True, 1)


def test_catalogo_una_publicacion_con_500_queda_parcial_y_conserva_lo_leido(base, reloj):
    transporte = _transporte(
        reloj, _catalogo_falso(["MLM1", "MLM2", "MLM3"], errores={"/items/MLM2": 500})
    )
    resultado = _sincroniza(base, transporte)
    ok, escritas, motivo = _corrida(base, "meli_catalogo")
    assert (resultado.ok, ok, escritas) == (False, False, 2)
    assert motivo.startswith("parcial: 1 sin leer; ")


def test_catalogo_scan_truncado_queda_parcial(base, reloj):
    def responde(request):
        if request.url.path == "/users/7/items/search":
            return httpx.Response(200, json={"results": ["MLM1"], "paging": {"total": 5}})
        return _catalogo_falso(["MLM1"])(request)

    resultado = _sincroniza(base, _transporte(reloj, responde))
    ok, escritas, motivo = _corrida(base, "meli_catalogo")
    assert (resultado.ok, ok, escritas) == (False, False, 1)
    assert motivo.startswith("parcial: 0 sin leer; ")


# --- 1.4: escrituras con `Retry-After: 0` --------------------------------------


def _primero_429(ok: httpx.Response):
    pedidas: list[str] = []

    def responde(request):
        pedidas.append(request.method)
        if len(pedidas) == 1:
            return httpx.Response(429, headers={"Retry-After": "0"})
        return ok

    return httpx.MockTransport(responde), pedidas


def test_escritura_meli_no_gasta_el_reintento_al_instante():
    transporte, pedidas = _primero_429(httpx.Response(200, json={"id": "MLM1"}))
    dormidas: list[float] = []
    escritor = MeliWriteClient(
        modo_confirmado="live",
        creds=MeliCredentials("tk-de-prueba-pr-c"),
        transport=transporte,
        sleep=dormidas.append,
    )
    escritor.poner_precio("MLM1", [], Decimal("100"), "MXN")
    assert dormidas == [1.0]
    assert len(pedidas) == 2


def test_escritura_amazon_no_gasta_el_reintento_al_instante():
    transporte, pedidas = _primero_429(
        httpx.Response(200, json={"submissionId": "s", "status": "ACCEPTED"})
    )
    lector = _cliente_amazon(SpapiFalso())
    dormidas: list[float] = []
    escritor = SpapiWriteClient(
        platform="amazon_mx",
        modo_confirmado="live",
        lector=lector,
        transport=transporte,
        sleep=dormidas.append,
    )
    escritor.patch_listing("SKU-1", {"productType": "PRODUCT", "patches": []})
    assert dormidas == [1.0]
    assert len(pedidas) == 2


# --- 1.6c: el alias de SKU tambien en el ledger ---------------------------------


def test_ledger_aplica_el_alias_y_liga_la_venta_sin_producto(tmp_path):
    """1.6c + VENTAS cierre 4: el alias de SKU manda en el ledger. La venta
    que se quedo sin producto porque el alias no existia se liga en la corrida
    siguiente, con rastro en ledger_reatribucion; la nueva entra ligada."""
    with db_desde_template("orbit_fix03c_alias", base=_test_dsn(), autocommit=True) as (conn, _):
        pid = conn.execute(
            "INSERT INTO product (odoo_sku, name) VALUES ('CANON', 'x') RETURNING id"
        ).fetchone()[0]

        def venta(dedupe, order_id):
            return _fila(
                platform="meli",
                sku="SKU-VIEJO",
                order_id=order_id,
                dedupe_key=dedupe,
                raw_payload=json.dumps({"row": {}}),
            )

        def _tupla(f):
            return (
                f.platform,
                f.order_id,
                f.event_type,
                f.fee_category,
                f.sku,
                f.quantity,
                f.amount,
                f.currency,
                f.event_date,
                f.cogs_at_sale,
                f.raw_payload,
                f.dedupe_key,
            )

        sync_ledger(conn, _snapshot(tmp_path / "a.db", [_tupla(venta("meli|1", "900"))]))
        conn.execute(
            "INSERT INTO meli_sku_alias (seller_sku, product_id, evidencia)"
            " VALUES ('SKU-VIEJO', %s, 'foto')",
            (pid,),
        )
        sync_ledger(
            conn,
            _snapshot(
                tmp_path / "b.db",
                [_tupla(venta("meli|1", "900")), _tupla(venta("meli|2", "901"))],
            ),
        )
        filas = dict(
            conn.execute("SELECT order_id, product_id FROM ledger_event ORDER BY 1").fetchall()
        )
        assert filas == {"900": pid, "901": pid}
        assert conn.execute("SELECT count(*) FROM ledger_reatribucion").fetchone()[0] == 1


# --- 1.6e: mas de 1,000 preguntas y reclamos -----------------------------------


def test_reputacion_lee_1001_preguntas_y_1001_reclamos(tmp_path, monkeypatch, reloj):
    _secretos(tmp_path, monkeypatch)
    plantilla = _QUESTIONS["questions"][0]
    preguntas = [{**plantilla, "id": 5_000_000 + i} for i in range(1001)]
    reclamos = [{"id": i, "status": "opened" if i % 2 else "closed"} for i in range(1001)]
    completo = _mock_meli_completo()

    def responde(request):
        path = request.url.path
        params = request.url.params
        if path == "/questions/search":
            if params.get("search_type") == "scan":
                desde = int(params.get("scroll_id", "0"))
                return httpx.Response(
                    200,
                    json={
                        "total": 1001,
                        "questions": preguntas[desde : desde + 50],
                        "scroll_id": str(desde + 50),
                    },
                )
            desde = int(params["offset"])
            if desde + int(params["limit"]) > 1000:
                return httpx.Response(400, json={"message": "offset fuera de rango"})
            return httpx.Response(
                200, json={"total": 1001, "questions": preguntas[desde : desde + 50]}
            )
        if path == "/post-purchase/v1/claims/search":
            desde = int(params["offset"])
            return httpx.Response(
                200,
                json={"paging": {"total": 1001}, "data": reclamos[desde : desde + 50]},
            )
        return completo.handle_request(request)

    with db_desde_template("orbit_fix03c_1001", base=_test_dsn(), autocommit=True) as (conn, dsn):
        monkeypatch.setenv("ORBIT_DSN_INGEST", dsn)
        codigo = ejecuta_snapshot(
            "meli", transport=httpx.MockTransport(responde), secrets_dir=tmp_path
        )
        assert codigo == 0
        assert _cuenta(conn, "meli_question") == 1001
        assert conn.execute(
            "SELECT disputas_total, disputas_abiertas FROM seller_reputation_snapshot"
        ).fetchone() == (1001, 500)
