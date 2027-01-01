"""Pruebas de propuestas visibles, abstenciones, alertas y autorizacion del total (AUTO05-04).

Cubre el contrato completo de AUTO05-04 contra PostgreSQL real y FastAPI TestClient:
1. Propuestas visibles (total antes/despues, donante, receptora, evidencia, estado) y
   abstenciones leidas de `presupuesto_evaluacion` (sin recomputar) en las 7 categorias.
2. `GET /api/ads-optimizer/presupuesto-lote/plan` (lectura sin token) y
   `POST /api/ads-optimizer/presupuesto-lote/autorizar-total` (Depends(exige_token) +
   ConexionEscritura): validacion estricta en servidor, 401/422, cero lotes/intentos/HTTP.
3. Fuente stale: alerta en pantalla y `digest_ciclo`, bloquea propuesta y no ofrece aplicar.
4. `optimizer_cycle.notes['presupuesto']` y `digest_ciclo` para las 5 alertas sin canal nuevo.
5. Seguridad UI: CSP, cero inline, sin mezcla MX/US ni reparto proporcional automatico.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import uuid
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql
from test_schema import _postgres_obligatorio_ausente

from app import cycle, notifica
from app.main import app
from app.optimizer.presupuesto import Dinero, PoliticaPresupuesto
from app.optimizer.temporada_config import CampanaTopada
from app.presupuesto_io import revision_config_campana
from tests.helpers.pg import db_desde_template

_ANCLA = dt.datetime(2026, 12, 13, 12, 0, tzinfo=dt.UTC)
_OBS_CFG = dt.datetime(2026, 11, 1, 8, 0, tzinfo=dt.UTC)
_OBS_MET = dt.datetime(2026, 12, 13, 6, 0, tzinfo=dt.UTC)
_W_INI = dt.date(2026, 11, 4)
_W_FIN = dt.date(2026, 12, 3)
_TOKEN_PRUEBA = "tok-auto05-04-prueba-segura"

_skip_db = pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN",
)


def _dsn_con_usuario(dsn: str, usuario: str, clave: str) -> str:
    p = urlsplit(dsn)
    host_port = f"{p.hostname}:{p.port}" if p.port else (p.hostname or "127.0.0.1")
    return urlunsplit((p.scheme, f"{usuario}:{clave}@{host_port}", p.path, p.query, p.fragment))


@contextmanager
def _entorno_web(monkeypatch, tmp_path: Path, prefijo: str = "a05_ui"):
    """Crea DB aislada con roles LOGIN reales `app_read` y `app_admin` + token de escritura."""
    with db_desde_template(prefijo, autocommit=True) as (conn, dsn_super):
        suf = uuid.uuid4().hex[:8]
        rol_r = f"u_read_{suf}"
        rol_a = f"u_admin_{suf}"
        clave = f"pw_{suf}"
        conn.execute(
            sql.SQL("CREATE ROLE {} LOGIN PASSWORD {} IN ROLE app_read").format(
                sql.Identifier(rol_r), sql.Literal(clave)
            )
        )
        conn.execute(
            sql.SQL("CREATE ROLE {} LOGIN PASSWORD {} IN ROLE app_admin").format(
                sql.Identifier(rol_a), sql.Literal(clave)
            )
        )
        sec_dir = tmp_path / f"sec_{suf}"
        sec_dir.mkdir(exist_ok=True)
        (sec_dir / "api_write_token").write_text(_TOKEN_PRUEBA, encoding="utf-8")
        monkeypatch.setenv("ORBIT_SECRETS_DIR", str(sec_dir))
        monkeypatch.setenv("ORBIT_DSN_READ", _dsn_con_usuario(dsn_super, rol_r, clave))
        monkeypatch.setenv("ORBIT_DSN_ADMIN", _dsn_con_usuario(dsn_super, rol_a, clave))
        try:
            yield conn, TestClient(app)
        finally:
            conn.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(rol_r)))
            conn.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(rol_a)))


def _siembra_grupo(
    conn: psycopg.Connection,
    *,
    platform: str,
    nombre_base: str,
    lote_fab: str,
    campanas: tuple[tuple[str, str, str, Decimal | None], ...],
) -> dict:
    moneda = "USD" if platform == "amazon_us" else "MXN"
    conn.execute(
        "INSERT INTO fabrica_lote (lote, platform, tipo_producto, nombre_base, go_literal,"
        " huella, plan, modo_goal, estado)"
        " VALUES (%s, %s::platform, 'collar', %s, 'CREAR', %s, '{}'::jsonb, 'shadow', 'applied')",
        (lote_fab, platform, nombre_base, f"hf-{lote_fab}"),
    )
    gid = conn.execute(
        "INSERT INTO campana_grupo (platform, tipo_producto, nombre_base, lote,"
        " target_acos_pct, target_derivado_pct, fraccion, target_procedencia, go_literal)"
        " VALUES (%s::platform, 'collar', %s, %s, 25.00, 25.00, 0.50,"
        " 'margen_plataforma', 'CREAR') RETURNING id",
        (platform, nombre_base, lote_fab),
    ).fetchone()[0]
    info_camps = []
    for rol, ext, nombre, presup in campanas:
        cid = conn.execute(
            "INSERT INTO ad_entity (platform, kind, external_id, name)"
            " VALUES (%s::platform, 'campaign', %s, %s) RETURNING id",
            (platform, ext, nombre),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO ad_entity_state (ad_entity_id, status, synced_at)"
            " VALUES (%s, 'ENABLED', %s)",
            (cid, _OBS_CFG),
        )
        cfg_id = None
        rev = None
        if presup is not None:
            cfg_id = conn.execute(
                "INSERT INTO ads_campana_config_observation (ad_entity_id, observed_at,"
                " presupuesto_diario, presupuesto_moneda, estrategia_puja)"
                " VALUES (%s, %s, %s, %s::currency, 'LEGACY_FOR_SALES') RETURNING id",
                (cid, _OBS_CFG, presup, moneda),
            ).fetchone()[0]
            rev = revision_config_campana(cfg_id, presup, moneda)
        ag_id = conn.execute(
            "INSERT INTO ad_entity (platform, kind, external_id, parent_id)"
            " VALUES (%s::platform, 'ad_group', %s, %s) RETURNING id",
            (platform, f"{ext}-ag", cid),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO campana_grupo_rol (grupo_id, rol, ad_entity_id, ad_group_ad_entity_id)"
            " VALUES (%s, %s::campana_rol, %s, %s)",
            (gid, rol, cid, ag_id),
        )
        info_camps.append(
            {
                "id": int(cid),
                "nombre": nombre,
                "cfg_id": None if cfg_id is None else int(cfg_id),
                "presupuesto": presup,
                "revision": rev,
            }
        )
    return {"grupo_id": int(gid), "moneda": moneda, "campanas": info_camps}


def _inserta_config_y_ciclo(
    conn: psycopg.Connection, platform: str, settings: dict, *, modo: str = "shadow"
) -> tuple[int, int]:
    cv_id = conn.execute(
        "INSERT INTO config_version (label, settings) VALUES ('test-ui', %s::jsonb) RETURNING id",
        (json.dumps(settings),),
    ).fetchone()[0]
    ciclo_id = conn.execute(
        "INSERT INTO optimizer_cycle (motor, mode, platform, status, finished_at, decisions_count)"
        " VALUES ('ads_optimizer', %s, %s::platform, 'done', %s, 0) RETURNING id",
        (modo, platform, _ANCLA),
    ).fetchone()[0]
    return int(cv_id), int(ciclo_id)


@_skip_db
def test_propuesta_explica_movimiento_y_abstenciones(monkeypatch, tmp_path):
    """La pantalla y el plan muestran donante, receptora, totales, evidencia, estado y
    abstenciones historicas leidas de `presupuesto_evaluacion` en las 7 categorias."""
    with _entorno_web(monkeypatch, tmp_path, "a05_prop") as (conn, client):
        g_prop = _siembra_grupo(
            conn,
            platform="amazon_mx",
            nombre_base="CollarOro",
            lote_fab="fab-prop-1",
            campanas=(
                ("category_exact", "mx-rec-1", "Collar Exacta MX", Decimal("100.05")),
                ("auto_discovery", "mx-don-1", "Collar Auto MX", Decimal("200.03")),
            ),
        )
        g_abst = _siembra_grupo(
            conn,
            platform="amazon_mx",
            nombre_base="CollarSinDatos",
            lote_fab="fab-abst-1",
            campanas=(
                ("category_exact", "mx-ab-1", "Camp Sin Datos", Decimal("150.00")),
                ("auto_discovery", "mx-ab-2", "Camp Inmadura", Decimal("120.00")),
                ("category_phrase", "mx-ab-3", "Camp Manual", Decimal("90.00")),
            ),
        )
        g_otros = _siembra_grupo(
            conn,
            platform="amazon_mx",
            nombre_base="CollarOtros",
            lote_fab="fab-abst-2",
            campanas=(
                ("category_exact", "mx-ot-1", "Camp Lote Abierto", Decimal("80.00")),
                ("auto_discovery", "mx-ot-2", "Camp Sin Receptora", Decimal("70.00")),
            ),
        )
        g_us = _siembra_grupo(
            conn,
            platform="amazon_us",
            nombre_base="NecklaceUS",
            lote_fab="fab-us-1",
            campanas=(
                ("category_exact", "us-rec-1", "Necklace Exact US", Decimal("25.00")),
                ("auto_discovery", "us-don-1", "Necklace Auto US", Decimal("30.00")),
            ),
        )
        cv_id, ciclo_id = _inserta_config_y_ciclo(
            conn,
            "amazon_mx",
            {
                "ads_presupuesto_amazon_mx": "shadow",
                f"ads_presupuesto_grupo_{g_prop['grupo_id']}": "shadow",
                f"ads_presupuesto_grupo_{g_abst['grupo_id']}": "shadow",
                f"ads_presupuesto_grupo_{g_otros['grupo_id']}": "shadow",
                "ads_presupuesto_amazon_us": "shadow",
                f"ads_presupuesto_grupo_{g_us['grupo_id']}": "shadow",
            },
        )
        rec, don = g_prop["campanas"][0], g_prop["campanas"][1]
        lid = conn.execute(
            "INSERT INTO presupuesto_lote (huella, cycle_id, config_version_id, grupo_id, platform,"
            " moneda, tipo, modo_origen, evidencia_sha256, total_antes, total_despues)"
            " VALUES ('h-prop-mx-1', %s, %s, %s, 'amazon_mx', 'MXN', 'redistribucion', 'shadow',"
            " 'abcdef1234567890abcdef1234567890', 300.08, 300.08) RETURNING id",
            (ciclo_id, cv_id, g_prop["grupo_id"]),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO decision (cycle_id, ad_entity_id, kind, decided_at, config_version_id,"
            " data_observed_at, window_start, window_end, old_value, new_value, value_currency,"
            " inputs, presupuesto_lote_id)"
            " VALUES (%s, %s, 'budget', %s, %s, %s, %s, %s, 200.03, 190.03, 'MXN', %s::jsonb, %s),"
            "        (%s, %s, 'budget', %s, %s, %s, %s, %s, 100.05, 110.05, 'MXN', %s::jsonb, %s)",
            (
                ciclo_id,
                don["id"],
                _ANCLA,
                cv_id,
                _OBS_MET,
                _W_INI,
                _W_FIN,
                json.dumps({"rol": "donante"}),
                lid,
                ciclo_id,
                rec["id"],
                _ANCLA,
                cv_id,
                _OBS_MET,
                _W_INI,
                _W_FIN,
                json.dumps({"rol": "receptora"}),
                lid,
            ),
        )

        def _ins_eval(
            gid: int, cid: int | None, mot: str, ev: str, lote_id: int | None = None
        ) -> None:
            conn.execute(
                "INSERT INTO presupuesto_evaluacion (cycle_id, config_version_id, grupo_id,"
                " campana_id, platform, moneda, modo, motivo, evidencia_sha256,"
                " data_observed_at, window_start, window_end, lote_id, detalle)"
                " VALUES (%s, %s, %s, %s, 'amazon_mx', 'MXN', 'shadow', %s, %s,"
                " %s, %s, %s, %s, '{}'::jsonb)",
                (ciclo_id, cv_id, gid, cid, mot, ev, _OBS_MET, _W_INI, _W_FIN, lote_id),
            )

        _ins_eval(g_prop["grupo_id"], None, "lote_creado", "abcdef1234567890", lid)
        _ins_eval(g_abst["grupo_id"], None, "sin_donante", "evabst01")
        _ins_eval(g_abst["grupo_id"], g_abst["campanas"][0]["id"], "sin_evidencia", "evabst01")
        _ins_eval(g_abst["grupo_id"], g_abst["campanas"][1]["id"], "evidencia_inmadura", "evabst01")
        _ins_eval(g_abst["grupo_id"], g_abst["campanas"][2]["id"], "cambio_externo", "evabst01")
        _ins_eval(g_otros["grupo_id"], None, "sin_receptora", "evabst02")
        _ins_eval(
            g_otros["grupo_id"],
            g_otros["campanas"][0]["id"],
            "lote_abierto_requiere_reconciliacion",
            "evabst02",
        )
        # Aunque lleguen metricas posteriores, las abstenciones NO se recomputan.
        run_m = conn.execute(
            "INSERT INTO ingest_run (source, ok)"
            " VALUES ('amazon_ads_reports_v3', true) RETURNING id"
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO ads_metric_observation (ad_entity_id, metric_date, observed_at,"
            " metric_currency, cost, ad_revenue, orders, clicks, impressions, ingest_run_id)"
            " VALUES (%s, %s, %s, 'MXN', 50.00, 400.00, 5, 10, 100, %s)",
            (g_abst["campanas"][0]["id"], _W_FIN, _ANCLA + dt.timedelta(hours=2), run_m),
        )

        # 1) GET /api/ads-optimizer/presupuesto-lote/plan (sin token, solo lectura)
        r_plan = client.get(
            "/api/ads-optimizer/presupuesto-lote/plan", params={"plataforma": "amazon_mx"}
        )
        assert r_plan.status_code == 200, r_plan.text
        plan = r_plan.json()
        assert plan["plataforma"] == "amazon_mx"
        assert plan["moneda"] == "MXN"
        por_gid = {g["grupo_id"]: g for g in plan["grupos"]}
        assert g_us["grupo_id"] not in por_gid, "US nunca se mezcla en MX"

        gp = por_gid[g_prop["grupo_id"]]
        prop = gp["propuesta"]
        assert prop is not None
        assert prop["total_antes"] == "300.08"
        assert prop["total_despues"] == "300.08"
        assert prop["moneda"] == "MXN"
        assert prop["estado"] == "shadow"
        assert prop["donante"]["campana_id"] == don["id"]
        assert prop["donante"]["antes"] == "200.03"
        assert prop["donante"]["despues"] == "190.03"
        assert prop["receptora"]["campana_id"] == rec["id"]
        assert prop["receptora"]["antes"] == "100.05"
        assert prop["receptora"]["despues"] == "110.05"
        assert prop["evidencia"]["sha256"] == "abcdef1234567890abcdef1234567890"
        assert prop["evidencia"]["window_start"] == _W_INI.isoformat()
        assert prop["evidencia"]["window_end"] == _W_FIN.isoformat()
        assert prop["puede_aplicar"] is False

        cats_abst = {ab["categoria"] for ab in por_gid[g_abst["grupo_id"]]["abstenciones"]}
        cats_otros = {ab["categoria"] for ab in por_gid[g_otros["grupo_id"]]["abstenciones"]}
        assert {"sin_donante", "sin_datos", "inmaduro", "cambio_manual"} <= cats_abst
        assert {"sin_receptora", "lote_abierto"} <= cats_otros

        # 2) GET /donde-poner-el-dinero (HTML server-rendered)
        r_html = client.get("/donde-poner-el-dinero", params={"plataforma": "amazon_mx"})
        assert r_html.status_code == 200, r_html.text
        html = r_html.text
        assert "data-presupuesto-grupos" in html
        assert "Collar Auto MX" in html
        assert "Collar Exacta MX" in html
        assert "300.08" in html
        assert "abcdef123456" in html
        assert "Camp Sin Datos" in html
        assert "sin_datos" in html
        assert "inmaduro" in html
        assert "cambio_manual" in html
        assert "sin_donante" in html
        assert "sin_receptora" in html
        assert "lote_abierto" in html
        assert "NecklaceUS" not in html
        assert "data-aplicar-propuesta" not in html
        assert "Mover 10.00 MXN diarios" in html
        assert "sin cambiar el total de 300.08 MXN" in html
        assert "Práctica: no se aplica a Amazon" in html
        assert "Por qué no hay propuesta" in html
        assert "modo shadow (plataforma shadow" not in html
        assert "data-detalle-tecnico" in html

        # 3) US aislado en su propio mercado
        r_us = client.get(
            "/api/ads-optimizer/presupuesto-lote/plan", params={"plataforma": "amazon_us"}
        )
        assert r_us.status_code == 200
        assert r_us.json()["moneda"] == "USD"
        assert [g["grupo_id"] for g in r_us.json()["grupos"]] == [g_us["grupo_id"]]


@_skip_db
def test_autorizar_total_exige_misma_moneda_destinos_y_token(monkeypatch, tmp_path):
    """1000 MXN solo para grupo MX; 401 sin/mal token; 422 campos/literal invalidos;
    ningun fallo crea autorizacion, lote, intento ni llamada externa."""
    llamadas_http: list[str] = []

    def _bloquea_http_externo(self, request, *args, **kwargs):
        llamadas_http.append(str(request.url))
        raise AssertionError(f"AUTO05-04 jamas debe enviar llamadas HTTP externas: {request.url}")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", _bloquea_http_externo)

    with _entorno_web(monkeypatch, tmp_path, "a05_auth") as (conn, client):
        g_mx = _siembra_grupo(
            conn,
            platform="amazon_mx",
            nombre_base="GrupoMX1000",
            lote_fab="fab-mx-1000",
            campanas=(
                ("category_exact", "mx-1000-a", "MX Camp A", Decimal("400.00")),
                ("auto_discovery", "mx-1000-b", "MX Camp B", Decimal("350.00")),
            ),
        )
        g_us = _siembra_grupo(
            conn,
            platform="amazon_us",
            nombre_base="GrupoUS50",
            lote_fab="fab-us-50",
            campanas=(
                ("category_exact", "us-50-a", "US Camp A", Decimal("25.00")),
                ("auto_discovery", "us-50-b", "US Camp B", Decimal("25.00")),
            ),
        )
        c1, c2 = g_mx["campanas"][0], g_mx["campanas"][1]
        c_us = g_us["campanas"][0]
        vence_ok = (dt.datetime.now(dt.UTC) + dt.timedelta(days=5)).isoformat()
        payload_ok = {
            "grupo_id": g_mx["grupo_id"],
            "moneda": "MXN",
            "total_nuevo": "1000.00",
            "destinos": {str(c1["id"]): "600.00", str(c2["id"]): "400.00"},
            "revisiones": {str(c1["id"]): c1["revision"], str(c2["id"]): c2["revision"]},
            "vence_el": vence_ok,
            "actor": "david",
            "confirmacion": "AUTORIZAR TOTAL",
        }
        headers_ok = {"x-orbit-token": _TOKEN_PRUEBA}

        # --- 401: sin token, token invalido o token por query string ---
        for hdrs, qs in (
            ({}, {}),
            ({"x-orbit-token": "invalido"}, {}),
            ({}, {"x-orbit-token": _TOKEN_PRUEBA}),
        ):
            r = client.post(
                "/api/ads-optimizer/presupuesto-lote/autorizar-total",
                json=payload_ok,
                headers=hdrs,
                params=qs,
            )
            assert r.status_code == 401, (hdrs, qs, r.status_code, r.text)

        # --- 422: moneda, campana USD, destinos, suma, float, revision, vencimiento, literal ---
        invalidos = [
            {**payload_ok, "moneda": "USD"},
            {
                **payload_ok,
                "destinos": {str(c1["id"]): "600.00", str(c_us["id"]): "400.00"},
                "revisiones": {str(c1["id"]): c1["revision"], str(c_us["id"]): c_us["revision"]},
            },
            {**payload_ok, "destinos": {str(c1["id"]): "1000.00"}},  # omite campana activa
            {
                **payload_ok,
                "destinos": {str(c1["id"]): "600.00", str(c2["id"]): "399.99"},
            },  # suma != total
            {**payload_ok, "total_nuevo": 1000.0},  # float prohibido
            {
                **payload_ok,
                "destinos": {str(c1["id"]): 600.5, str(c2["id"]): "399.50"},
            },  # float prohibido
            {**payload_ok, "total_nuevo": "1000.005"},  # no centavos exactos
            {
                **payload_ok,
                "revisiones": {str(c1["id"]): "cfg:999:400.00:MXN", str(c2["id"]): c2["revision"]},
            },
            {
                **payload_ok,
                "vence_el": (dt.datetime.now(dt.UTC) - dt.timedelta(minutes=5)).isoformat(),
            },
            {**payload_ok, "vence_el": "2026-12-20T12:00:00"},  # naive sin TZ
            {**payload_ok, "actor": "   "},
            {**payload_ok, "confirmacion": "APLICAR AJUSTE"},
            {**payload_ok, "confirmacion": "autorizar total"},
            {
                **payload_ok,
                "total_nuevo": "750.00",
                "destinos": {str(c1["id"]): "400.00", str(c2["id"]): "350.00"},
            },  # sin cambios
        ]
        for malo in invalidos:
            r = client.post(
                "/api/ads-optimizer/presupuesto-lote/autorizar-total",
                json=malo,
                headers=headers_ok,
            )
            assert r.status_code == 422, (malo, r.status_code, r.text)

        # Ningun fallo escribio nada en base ni hizo llamadas externas
        assert (
            conn.execute("SELECT count(*) FROM presupuesto_autorizacion_total").fetchone()[0] == 0
        )
        assert conn.execute("SELECT count(*) FROM presupuesto_lote").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM decision").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM apply_attempt").fetchone()[0] == 0
        assert llamadas_http == []

        # --- 200: autorizacion valida MXN solo registra en presupuesto_autorizacion_total ---
        r_ok = client.post(
            "/api/ads-optimizer/presupuesto-lote/autorizar-total",
            json=payload_ok,
            headers=headers_ok,
        )
        assert r_ok.status_code == 200, r_ok.text
        cuerpo = r_ok.json()
        auth_id = cuerpo["autorizacion_total_id"]
        assert isinstance(auth_id, int) and auth_id >= 1
        assert cuerpo["grupo_id"] == g_mx["grupo_id"]
        assert cuerpo["moneda"] == "MXN"
        assert cuerpo["total_nuevo"] == "1000.00"
        assert cuerpo["destinos"] == {str(c1["id"]): "600.00", str(c2["id"]): "400.00"}

        fila = conn.execute(
            "SELECT grupo_id, platform::text, moneda::text, total_nuevo,"
            " destinos, actor, go_literal"
            " FROM presupuesto_autorizacion_total WHERE id = %s",
            (auth_id,),
        ).fetchone()
        assert fila is not None
        assert fila[0] == g_mx["grupo_id"]
        assert fila[1] == "amazon_mx"
        assert fila[2] == "MXN"
        assert Decimal(fila[3]) == Decimal("1000.0000")
        assert fila[4] == {str(c1["id"]): "600.00", str(c2["id"]): "400.00"}
        assert fila[5] == "david"
        assert fila[6] == "AUTORIZAR TOTAL"

        # La autorizacion recien registrada aparece visible en plan y en HTML sin crear lote
        r_plan_post = client.get(
            "/api/ads-optimizer/presupuesto-lote/plan",
            params={"plataforma": "amazon_mx", "grupo_id": g_mx["grupo_id"]},
        )
        assert r_plan_post.status_code == 200
        auth_vis = r_plan_post.json()["grupo"]["autorizacion_total_vigente"]
        assert auth_vis is not None
        assert auth_vis["autorizacion_total_id"] == auth_id
        assert auth_vis["total_nuevo"] == "1000.00"
        assert auth_vis["moneda"] == "MXN"
        r_html_post = client.get("/donde-poner-el-dinero", params={"plataforma": "amazon_mx"})
        assert f'data-autorizacion-vigente="{auth_id}"' in r_html_post.text

        # Grupo inexistente o plataforma cruzada en /plan -> 422
        assert (
            client.get(
                "/api/ads-optimizer/presupuesto-lote/plan",
                params={"plataforma": "amazon_us", "grupo_id": g_mx["grupo_id"]},
            ).status_code
            == 422
        )
        assert (
            client.get(
                "/api/ads-optimizer/presupuesto-lote/plan",
                params={"grupo_id": 999999},
            ).status_code
            == 422
        )
        assert (
            client.get(
                "/api/ads-optimizer/presupuesto-lote/plan",
                params={"plataforma": "meli"},
            ).status_code
            == 422
        )
        # Grupo inexistente en /autorizar-total -> 422
        assert (
            client.post(
                "/api/ads-optimizer/presupuesto-lote/autorizar-total",
                json={**payload_ok, "grupo_id": 999999},
                headers=headers_ok,
            ).status_code
            == 422
        )

        # Cero lotes, decisiones, intentos ni efecto sobre USD
        assert conn.execute("SELECT count(*) FROM presupuesto_lote").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM decision").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM apply_attempt").fetchone()[0] == 0
        assert (
            conn.execute(
                "SELECT count(*) FROM presupuesto_autorizacion_total WHERE moneda = 'USD'"
            ).fetchone()[0]
            == 0
        )
        assert llamadas_http == []


@_skip_db
def test_fuente_stale_genera_alerta_y_bloquea_propuesta(monkeypatch, tmp_path):
    """La pantalla y el digest dicen fuente desactualizada y no ofrecen aplicar."""
    with _entorno_web(monkeypatch, tmp_path, "a05_stale") as (conn, client):
        g = _siembra_grupo(
            conn,
            platform="amazon_mx",
            nombre_base="GrupoStale",
            lote_fab="fab-stale-1",
            campanas=(
                ("category_exact", "mx-st-1", "Stale Exact", Decimal("100.00")),
                ("auto_discovery", "mx-st-2", "Stale Auto", Decimal("200.00")),
            ),
        )
        cv_id, ciclo1 = _inserta_config_y_ciclo(
            conn,
            "amazon_mx",
            {
                "ads_presupuesto_amazon_mx": "shadow",
                f"ads_presupuesto_grupo_{g['grupo_id']}": "shadow",
            },
        )
        # Lote shadow de un ciclo anterior
        lid = conn.execute(
            "INSERT INTO presupuesto_lote (huella, cycle_id, config_version_id, grupo_id, platform,"
            " moneda, tipo, modo_origen, evidencia_sha256, total_antes, total_despues)"
            " VALUES ('h-stale-prev', %s, %s, %s, 'amazon_mx', 'MXN', 'redistribucion', 'shadow',"
            " 'evstale000001', 300.00, 300.00) RETURNING id",
            (ciclo1, cv_id, g["grupo_id"]),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO decision (cycle_id, ad_entity_id, kind, decided_at, config_version_id,"
            " data_observed_at, window_start, window_end, old_value, new_value, value_currency,"
            " inputs, presupuesto_lote_id)"
            " VALUES (%s, %s, 'budget', %s, %s, %s, %s, %s, 200.00, 190.00, 'MXN',"
            ' \'{"rol":"donante"}\'::jsonb, %s),'
            " (%s, %s, 'budget', %s, %s, %s, %s, %s, 100.00, 110.00, 'MXN',"
            ' \'{"rol":"receptora"}\'::jsonb, %s)',
            (
                ciclo1,
                g["campanas"][1]["id"],
                _ANCLA - dt.timedelta(days=1),
                cv_id,
                _OBS_MET - dt.timedelta(days=1),
                _W_INI,
                _W_FIN,
                lid,
                ciclo1,
                g["campanas"][0]["id"],
                _ANCLA - dt.timedelta(days=1),
                cv_id,
                _OBS_MET - dt.timedelta(days=1),
                _W_INI,
                _W_FIN,
                lid,
            ),
        )
        # Ciclo mas reciente reporta evidencia_stale
        ciclo2 = conn.execute(
            "INSERT INTO optimizer_cycle (motor, mode, platform, status, finished_at,"
            " decisions_count)"
            " VALUES ('ads_optimizer', 'shadow', 'amazon_mx', 'done', %s, 0) RETURNING id",
            (_ANCLA,),
        ).fetchone()[0]
        obs_stale = _OBS_MET - dt.timedelta(days=4)
        for cid_ev, mot_ev in (
            (None, "sin_receptora"),
            (g["campanas"][0]["id"], "evidencia_stale"),
        ):
            conn.execute(
                "INSERT INTO presupuesto_evaluacion (cycle_id, config_version_id, grupo_id,"
                " campana_id, platform, moneda, modo, motivo, evidencia_sha256,"
                " data_observed_at, window_start, window_end, lote_id, detalle)"
                " VALUES (%s, %s, %s, %s, 'amazon_mx', 'MXN', 'shadow', %s, 'evstale000002',"
                " %s, %s, %s, NULL, '{}'::jsonb)",
                (ciclo2, cv_id, g["grupo_id"], cid_ev, mot_ev, obs_stale, _W_INI, _W_FIN),
            )

        r_plan = client.get(
            "/api/ads-optimizer/presupuesto-lote/plan",
            params={"plataforma": "amazon_mx", "grupo_id": g["grupo_id"]},
        )
        assert r_plan.status_code == 200, r_plan.text
        grp = r_plan.json()["grupo"]
        assert grp["fuente_stale"] is True
        assert "fuente desactualizada" in grp["alerta_stale"].lower()
        assert grp["propuesta"] is None, "con fuente stale la propuesta vieja queda bloqueada"

        r_html = client.get("/donde-poner-el-dinero", params={"plataforma": "amazon_mx"})
        assert r_html.status_code == 200
        assert "data-alerta-stale" in r_html.text
        assert "fuente desactualizada" in r_html.text.lower()
        assert "data-presupuesto-propuesta" not in r_html.text
        assert "data-aplicar-propuesta" not in r_html.text

        digest = notifica.digest_ciclo(
            {
                "cycle_id": ciclo2,
                "plataforma": "amazon_mx",
                "modo": "shadow",
                "status": "done",
                "decisions_count": 0,
                "presupuesto": {
                    "evaluaciones": 2,
                    "abstenciones": 1,
                    "lotes_abiertos": [],
                    "compensaciones": [],
                    "auth_bloqueado": False,
                    "fuente_stale": [g["grupo_id"]],
                },
            }
        )
        assert "fuente desactualizada" in digest.lower()


@_skip_db
def test_notes_presupuesto_y_digest_ciclo_alertas(monkeypatch):
    """optimizer_cycle.notes['presupuesto'] trae evaluaciones, abstenciones, lotes_abiertos,
    compensaciones y auth_bloqueado; digest_ciclo alerta las 5 condiciones sin canal nuevo."""
    # 1) Ciclo real con lotes abiertos / compensaciones en DB escribe notes['presupuesto']
    with db_desde_template("a05_notes") as (conn, _dsn):
        run_s = conn.execute(
            "INSERT INTO ingest_run (source, ok, started_at, finished_at)"
            " VALUES ('amazon_ads_structure_v2', true, %s, %s) RETURNING id",
            (_ANCLA - dt.timedelta(hours=2), _ANCLA - dt.timedelta(hours=1)),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO ads_listado_plataforma (ingest_run_id, platform,"
            " ad_groups_recibidos, product_ads_recibidos, product_ads_sin_grupo)"
            " VALUES (%s, 'amazon_mx', 2, 2, 0)",
            (run_s,),
        )
        g = _siembra_grupo(
            conn,
            platform="amazon_mx",
            nombre_base="GrupoNotes",
            lote_fab="fab-notes-1",
            campanas=(
                ("category_exact", "mx-nt-1", "Notes Exact", Decimal("100.00")),
                ("auto_discovery", "mx-nt-2", "Notes Auto", Decimal("200.00")),
            ),
        )
        cv_id, ciclo_prev = _inserta_config_y_ciclo(
            conn,
            "amazon_mx",
            {
                "ads_optimizer_mode": "shadow",
                "ads_presupuesto_amazon_mx": "shadow",
                f"ads_presupuesto_grupo_{g['grupo_id']}": "shadow",
            },
            modo="live",
        )
        # Sembramos un lote live en compensacion_pendiente (donante confirmada, receptora rechazada)
        lid_comp = conn.execute(
            "INSERT INTO presupuesto_lote (huella, cycle_id, config_version_id, grupo_id, platform,"
            " moneda, tipo, modo_origen, evidencia_sha256, total_antes, total_despues)"
            " VALUES ('h-comp-1', %s, %s, %s, 'amazon_mx', 'MXN', 'redistribucion', 'live',"
            " 'evcomp001', 300.00, 300.00) RETURNING id",
            (ciclo_prev, cv_id, g["grupo_id"]),
        ).fetchone()[0]
        d_don = conn.execute(
            "INSERT INTO decision (cycle_id, ad_entity_id, kind, decided_at, config_version_id,"
            " data_observed_at, window_start, window_end, old_value, new_value, value_currency,"
            " inputs, presupuesto_lote_id)"
            " VALUES (%s, %s, 'budget', %s, %s, %s, %s, %s, 200.00, 190.00, 'MXN',"
            ' \'{"rol":"donante"}\'::jsonb, %s) RETURNING id',
            (
                ciclo_prev,
                g["campanas"][1]["id"],
                _ANCLA - dt.timedelta(days=1),
                cv_id,
                _OBS_MET - dt.timedelta(days=1),
                _W_INI,
                _W_FIN,
                lid_comp,
            ),
        ).fetchone()[0]
        d_rec = conn.execute(
            "INSERT INTO decision (cycle_id, ad_entity_id, kind, decided_at, config_version_id,"
            " data_observed_at, window_start, window_end, old_value, new_value, value_currency,"
            " inputs, presupuesto_lote_id)"
            " VALUES (%s, %s, 'budget', %s, %s, %s, %s, %s, 100.00, 110.00, 'MXN',"
            ' \'{"rol":"receptora"}\'::jsonb, %s) RETURNING id',
            (
                ciclo_prev,
                g["campanas"][0]["id"],
                _ANCLA - dt.timedelta(days=1),
                cv_id,
                _OBS_MET - dt.timedelta(days=1),
                _W_INI,
                _W_FIN,
                lid_comp,
            ),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO apply_attempt (decision_id, seq, tipo, request_payload, quota_cobrada,"
            " resultado, finished_at)"
            " VALUES (%s, 1, 'normal', '{}'::jsonb, false, 'ok', %s),"
            "        (%s, 1, 'normal', '{}'::jsonb, false, 'fallo:403', %s)",
            (d_don, _ANCLA - dt.timedelta(hours=23), d_rec, _ANCLA - dt.timedelta(hours=23)),
        )
        conn.execute(
            "INSERT INTO decision_application (decision_id, confirmed_at, verify_ok, platform_ack)"
            " VALUES (%s, %s, true, '{}'::jsonb)",
            (d_don, _ANCLA - dt.timedelta(hours=23)),
        )
        conn.commit()

        from app import cycle_presupuesto

        politica = PoliticaPresupuesto(
            CampanaTopada(Decimal("0.90"), 5),
            5,
            dt.timedelta(hours=48),
            7,
            5,
            Decimal("0.70"),
            Decimal("0.10"),
            {"MXN": Dinero(Decimal("50.00"), "MXN")},
            {
                g["campanas"][0]["id"]: (
                    Dinero(Decimal("50.00"), "MXN"),
                    Dinero(Decimal("300.00"), "MXN"),
                ),
                g["campanas"][1]["id"]: (
                    Dinero(Decimal("50.00"), "MXN"),
                    Dinero(Decimal("300.00"), "MXN"),
                ),
            },
            Dinero(Decimal("50.00"), "MXN"),
            Dinero(Decimal("1000.00"), "MXN"),
        )
        monkeypatch.setattr(
            cycle_presupuesto, "carga_politica_para_grupo", lambda gid, s=None: politica
        )

        class _FakeCliente:
            def list_sellado(self, path, payload):
                return httpx.Response(200, json={"campaigns": []})

        class _FakeAp:
            def _cliente(self):
                return _FakeCliente()

            def close(self):
                pass

        res = cycle.atender_plataforma(
            conn,
            "amazon_mx",
            owner="test:a05-04",
            ahora=_ANCLA,
            solo_presupuestos=True,
            forzar=False,
            aplicador_factory=lambda *a, **k: _FakeAp(),
        )
        assert res.ciclo is not None
        notes_raw = conn.execute(
            "SELECT notes FROM optimizer_cycle WHERE id = %s", (res.ciclo.cycle_id,)
        ).fetchone()[0]
        notes = json.loads(notes_raw)
        pres = notes["presupuesto"]
        for clave in (
            "evaluaciones",
            "abstenciones",
            "lotes_abiertos",
            "compensaciones",
            "auth_bloqueado",
        ):
            assert clave in pres, f"falta clave {clave} en notes['presupuesto']: {pres}"
        assert pres["evaluaciones"] >= 1
        assert pres["abstenciones"] >= 1
        assert lid_comp in pres["lotes_abiertos"]
        assert lid_comp in pres["compensaciones"]
        assert pres["auth_bloqueado"] is True

    # 2) digest_ciclo alerta las 5 condiciones y permanece silencioso sin clave presupuesto
    base = {
        "cycle_id": 77,
        "plataforma": "amazon_mx",
        "modo": "shadow",
        "status": "done",
        "decisions_count": 0,
    }
    sin_p = notifica.digest_ciclo(base)
    assert "presupuesto" not in sin_p.lower()

    con_alertas = notifica.digest_ciclo(
        {
            **base,
            "presupuesto": {
                "evaluaciones": 3,
                "abstenciones": 2,
                "lotes_abiertos": [10, 11],
                "compensaciones": [11],
                "auth_bloqueado": True,
                "fuente_stale": [2],
                "incertidumbre_persistente": [10],
                "reversa_incompleta": [12],
            },
        }
    )
    bajo = con_alertas.lower()
    assert "fuente desactualizada" in bajo or "stale" in bajo
    assert "incertidumbre persistente" in bajo
    assert "efecto parcial" in bajo or "compensacion" in bajo
    assert "401/403" in bajo
    assert "reversa incompleta" in bajo


@_skip_db
def test_resumen_notas_detecta_incertidumbre_persistente_y_reversa_incompleta():
    """`resumen_notas_presupuesto` detecta en DB incertidumbre de ciclo previo y reversa abierta."""
    from app.presupuesto_io import EvaluacionPresupuesto, resumen_notas_presupuesto

    with db_desde_template("a05_alerts") as (conn, _dsn):
        g = _siembra_grupo(
            conn,
            platform="amazon_mx",
            nombre_base="GrupoAlertas",
            lote_fab="fab-al-1",
            campanas=(
                ("category_exact", "mx-al-1", "Al Exact", Decimal("100.00")),
                ("auto_discovery", "mx-al-2", "Al Auto", Decimal("200.00")),
            ),
        )
        cv_id, ciclo1 = _inserta_config_y_ciclo(
            conn,
            "amazon_mx",
            {
                "ads_presupuesto_amazon_mx": "live",
                f"ads_presupuesto_grupo_{g['grupo_id']}": "live",
            },
            modo="live",
        )
        ciclo2 = conn.execute(
            "INSERT INTO optimizer_cycle (motor, mode, platform, status, finished_at,"
            " decisions_count) VALUES ('ads_optimizer', 'live', 'amazon_mx', 'done', %s, 0)"
            " RETURNING id",
            (_ANCLA + dt.timedelta(hours=1),),
        ).fetchone()[0]
        # Lote original en ciclo1 con intento abierto -> estado incierto persistente en ciclo2
        lid_inc = conn.execute(
            "INSERT INTO presupuesto_lote (huella, cycle_id, config_version_id, grupo_id, platform,"
            " moneda, tipo, modo_origen, evidencia_sha256, total_antes, total_despues)"
            " VALUES ('h-al-inc', %s, %s, %s, 'amazon_mx', 'MXN', 'redistribucion', 'live',"
            " 'evalinc01', 300.00, 300.00) RETURNING id",
            (ciclo1, cv_id, g["grupo_id"]),
        ).fetchone()[0]
        d_inc = conn.execute(
            "INSERT INTO decision (cycle_id, ad_entity_id, kind, decided_at, config_version_id,"
            " data_observed_at, window_start, window_end, old_value, new_value, value_currency,"
            " inputs, presupuesto_lote_id)"
            " VALUES (%s, %s, 'budget', %s, %s, %s, %s, %s, 200.00, 190.00, 'MXN',"
            ' \'{"rol":"donante"}\'::jsonb, %s) RETURNING id',
            (ciclo1, g["campanas"][1]["id"], _ANCLA, cv_id, _OBS_MET, _W_INI, _W_FIN, lid_inc),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO apply_attempt (decision_id, seq, tipo, request_payload, quota_cobrada)"
            " VALUES (%s, 1, 'normal', '{}'::jsonb, false)",
            (d_inc,),
        )
        # Reversa live autorizada en ciclo1 que quedo sin completar (sin_intentos)
        ra_id = conn.execute(
            "INSERT INTO presupuesto_reversa_autorizacion (lote_id, actor, go_literal)"
            " VALUES (%s, 'david', 'REVERTIR LOTE') RETURNING id",
            (lid_inc,),
        ).fetchone()[0]
        lid_rev = conn.execute(
            "INSERT INTO presupuesto_lote (huella, cycle_id, config_version_id, grupo_id, platform,"
            " moneda, tipo, modo_origen, evidencia_sha256, total_antes, total_despues,"
            " reversa_de_lote_id, reversa_autorizacion_id)"
            " VALUES ('h-al-rev', %s, %s, %s, 'amazon_mx', 'MXN', 'reversa', 'live',"
            " 'evalrev01', 290.00, 300.00, %s, %s) RETURNING id",
            (ciclo1, cv_id, g["grupo_id"], lid_inc, ra_id),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO decision (cycle_id, ad_entity_id, kind, decided_at, config_version_id,"
            " data_observed_at, window_start, window_end, old_value, new_value, value_currency,"
            " inputs, presupuesto_lote_id)"
            " VALUES (%s, %s, 'budget', %s, %s, %s, %s, %s, 190.00, 200.00, 'MXN',"
            ' \'{"rol":"receptora"}\'::jsonb, %s)',
            (ciclo1, g["campanas"][1]["id"], _ANCLA, cv_id, _OBS_MET, _W_INI, _W_FIN, lid_rev),
        )
        conn.commit()

        ev_stale = EvaluacionPresupuesto(
            grupo_id=g["grupo_id"],
            campana_id=None,
            platform="amazon_mx",
            moneda="MXN",
            modo="live",
            motivo="evidencia_stale",
        )
        res = resumen_notas_presupuesto(
            conn,
            "amazon_mx",
            cycle_id=ciclo2,
            evals=(ev_stale,),
            abstenciones=1,
            lotes_live=(),
            lotes_shadow=(),
        )
        assert lid_inc in res["lotes_abiertos"]
        assert lid_inc in res["incertidumbre_persistente"]
        assert lid_rev in res["reversa_incompleta"]
        assert res["fuente_stale"] == [g["grupo_id"]]

        texto = notifica.digest_ciclo(
            {
                "cycle_id": ciclo2,
                "plataforma": "amazon_mx",
                "modo": "live",
                "status": "done",
                "decisions_count": 0,
                "presupuesto": res,
            }
        )
        assert "fuente desactualizada" in texto.lower()
        assert "incertidumbre persistente" in texto.lower()
        assert "reversa incompleta" in texto.lower()


@_skip_db
def test_resumen_notas_no_repite_alertas_de_terminales_viejos():
    """Un 401/403 o una reversa rechazada en un ciclo anterior no quedan alertando para siempre."""
    from app.presupuesto_io import resumen_notas_presupuesto

    with db_desde_template("a05_term") as (conn, _dsn):
        g = _siembra_grupo(
            conn,
            platform="amazon_mx",
            nombre_base="GrupoTerm",
            lote_fab="fab-tm-1",
            campanas=(
                ("category_exact", "mx-tm-1", "Term Exact", Decimal("100.00")),
                ("auto_discovery", "mx-tm-2", "Term Auto", Decimal("200.00")),
            ),
        )
        cv_id, ciclo1 = _inserta_config_y_ciclo(
            conn,
            "amazon_mx",
            {
                "ads_presupuesto_amazon_mx": "live",
                f"ads_presupuesto_grupo_{g['grupo_id']}": "live",
            },
            modo="live",
        )
        ciclo2 = conn.execute(
            "INSERT INTO optimizer_cycle (motor, mode, platform, status, finished_at,"
            " decisions_count) VALUES ('ads_optimizer', 'live', 'amazon_mx', 'done', %s, 0)"
            " RETURNING id",
            (_ANCLA + dt.timedelta(hours=1),),
        ).fetchone()[0]

        # 1) Lote live en ciclo1 con fallo:401 -> estado terminal 'rechazado'
        lid_401 = conn.execute(
            "INSERT INTO presupuesto_lote (huella, cycle_id, config_version_id, grupo_id, platform,"
            " moneda, tipo, modo_origen, evidencia_sha256, total_antes, total_despues)"
            " VALUES ('h-tm-401', %s, %s, %s, 'amazon_mx', 'MXN', 'redistribucion', 'live',"
            " 'evtm401', 300.00, 300.00) RETURNING id",
            (ciclo1, cv_id, g["grupo_id"]),
        ).fetchone()[0]
        d_401 = conn.execute(
            "INSERT INTO decision (cycle_id, ad_entity_id, kind, decided_at, config_version_id,"
            " data_observed_at, window_start, window_end, old_value, new_value, value_currency,"
            " inputs, presupuesto_lote_id)"
            " VALUES (%s, %s, 'budget', %s, %s, %s, %s, %s, 200.00, 190.00, 'MXN',"
            ' \'{"rol":"donante"}\'::jsonb, %s) RETURNING id',
            (ciclo1, g["campanas"][1]["id"], _ANCLA, cv_id, _OBS_MET, _W_INI, _W_FIN, lid_401),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO apply_attempt (decision_id, seq, tipo, request_payload, quota_cobrada,"
            " resultado, finished_at)"
            " VALUES (%s, 1, 'normal', '{}'::jsonb, false, 'fallo:401', %s)",
            (d_401, _ANCLA),
        )

        # 2) Reversa live en ciclo1 que quedo terminal 'rechazado' (sin efectos confirmados)
        ra_id = conn.execute(
            "INSERT INTO presupuesto_reversa_autorizacion (lote_id, actor, go_literal)"
            " VALUES (%s, 'david', 'REVERTIR LOTE') RETURNING id",
            (lid_401,),
        ).fetchone()[0]
        lid_rev_rej = conn.execute(
            "INSERT INTO presupuesto_lote (huella, cycle_id, config_version_id, grupo_id, platform,"
            " moneda, tipo, modo_origen, evidencia_sha256, total_antes, total_despues,"
            " reversa_de_lote_id, reversa_autorizacion_id)"
            " VALUES ('h-tm-rev', %s, %s, %s, 'amazon_mx', 'MXN', 'reversa', 'live',"
            " 'evtmrev', 300.00, 300.00, %s, %s) RETURNING id",
            (ciclo1, cv_id, g["grupo_id"], lid_401, ra_id),
        ).fetchone()[0]
        d_rev = conn.execute(
            "INSERT INTO decision (cycle_id, ad_entity_id, kind, decided_at, config_version_id,"
            " data_observed_at, window_start, window_end, old_value, new_value, value_currency,"
            " inputs, presupuesto_lote_id)"
            " VALUES (%s, %s, 'budget', %s, %s, %s, %s, %s, 190.00, 200.00, 'MXN',"
            ' \'{"rol":"receptora"}\'::jsonb, %s) RETURNING id',
            (ciclo1, g["campanas"][1]["id"], _ANCLA, cv_id, _OBS_MET, _W_INI, _W_FIN, lid_rev_rej),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO apply_attempt (decision_id, seq, tipo, request_payload, quota_cobrada,"
            " resultado, finished_at)"
            " VALUES (%s, 1, 'reversa', '{}'::jsonb, false, 'fallo:400', %s)",
            (d_rev, _ANCLA),
        )

        # 3) En ciclo2 las credenciales ya funcionan y un lote nuevo se confirma
        lid_ok = conn.execute(
            "INSERT INTO presupuesto_lote (huella, cycle_id, config_version_id, grupo_id, platform,"
            " moneda, tipo, modo_origen, evidencia_sha256, total_antes, total_despues)"
            " VALUES ('h-tm-ok', %s, %s, %s, 'amazon_mx', 'MXN', 'redistribucion', 'live',"
            " 'evtmok', 300.00, 300.00) RETURNING id",
            (ciclo2, cv_id, g["grupo_id"]),
        ).fetchone()[0]
        d_ok = conn.execute(
            "INSERT INTO decision (cycle_id, ad_entity_id, kind, decided_at, config_version_id,"
            " data_observed_at, window_start, window_end, old_value, new_value, value_currency,"
            " inputs, presupuesto_lote_id)"
            " VALUES (%s, %s, 'budget', %s, %s, %s, %s, %s, 200.00, 190.00, 'MXN',"
            ' \'{"rol":"donante"}\'::jsonb, %s) RETURNING id',
            (ciclo2, g["campanas"][1]["id"], _ANCLA, cv_id, _OBS_MET, _W_INI, _W_FIN, lid_ok),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO apply_attempt (decision_id, seq, tipo, request_payload, quota_cobrada,"
            " resultado, finished_at) VALUES (%s, 1, 'normal', '{}'::jsonb, false, 'ok', %s)",
            (d_ok, _ANCLA + dt.timedelta(hours=1)),
        )
        conn.execute(
            "INSERT INTO decision_application (decision_id, confirmed_at, verify_ok, platform_ack)"
            " VALUES (%s, %s, true, '{}'::jsonb)",
            (d_ok, _ANCLA + dt.timedelta(hours=1)),
        )
        conn.commit()

        # En el propio ciclo1 si alerta el 401 y la reversa rechazada
        res_c1 = resumen_notas_presupuesto(
            conn,
            "amazon_mx",
            cycle_id=ciclo1,
            evals=(),
            abstenciones=0,
            lotes_live=(),
            lotes_shadow=(),
        )
        assert res_c1["auth_bloqueado"] is True
        assert lid_rev_rej in res_c1["reversa_incompleta"]

        # En ciclo2 los terminales de ciclo1 ya NO disparan alertas permanentes
        res_c2 = resumen_notas_presupuesto(
            conn,
            "amazon_mx",
            cycle_id=ciclo2,
            evals=(),
            abstenciones=0,
            lotes_live=(lid_ok,),
            lotes_shadow=(),
        )
        assert res_c2["auth_bloqueado"] is False
        assert lid_rev_rej not in res_c2["reversa_incompleta"]
        digest_c2 = notifica.digest_ciclo(
            {
                "cycle_id": ciclo2,
                "plataforma": "amazon_mx",
                "modo": "live",
                "status": "done",
                "decisions_count": 1,
                "presupuesto": res_c2,
            }
        )
        assert "401/403" not in digest_c2
        assert "reversa incompleta" not in digest_c2.lower()


@_skip_db
def test_ciclo_normal_envia_alertas_presupuesto_por_canal_digest_existente(monkeypatch, tmp_path):
    """Un ciclo normal envia alertas de presupuesto por el digest Telegram sin canal nuevo."""
    sec_dir = tmp_path / "sec_tg"
    sec_dir.mkdir(exist_ok=True)
    (sec_dir / "telegram.json").write_text(
        json.dumps({"bot_token": "999999:AAF-fake-auto05", "chat_id": "12345"}),
        encoding="utf-8",
    )
    monkeypatch.setenv("ORBIT_SECRETS_DIR", str(sec_dir))
    enviados: list[dict] = []

    def _tg_handler(request: httpx.Request) -> httpx.Response:
        enviados.append({"url": str(request.url), **json.loads(request.content)})
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})

    monkeypatch.setattr(notifica, "_transporte_test", httpx.MockTransport(_tg_handler))
    notifica._reset()
    try:
        from app import cycle_notifica

        notas = cycle_notifica._fase_notifica(
            (),
            (),
            cycle_id=88,
            platform="amazon_mx",
            modo="shadow",
            status="done",
            decisions_count=0,
            notas_apply={},
            presupuesto={
                "evaluaciones": 2,
                "abstenciones": 1,
                "lotes_abiertos": [5],
                "compensaciones": [5],
                "auth_bloqueado": True,
                "fuente_stale": [2],
                "incertidumbre_persistente": [4],
                "reversa_incompleta": [6],
            },
        )
        assert notas == {}
        assert len(enviados) == 1
        texto = enviados[0]["text"].lower()
        assert "fuente desactualizada" in texto
        assert "incertidumbre persistente" in texto
        assert "efecto parcial" in texto
        assert "401/403" in texto
        assert "reversa incompleta" in texto
    finally:
        notifica._reset()


def test_html_y_js_sin_inline_ni_reparto_automatico():
    """Plantilla y JS cumplen CSP sin inline, exigen AUTORIZAR TOTAL y sin reparto automatico."""
    tpl = Path("app/templates/donde_poner_el_dinero.html").read_text(encoding="utf-8")
    js = Path("app/static/js/dinero.js").read_text(encoding="utf-8")
    assert "<style" not in tpl
    assert "data-presupuesto-grupos" in tpl
    assert "data-autorizar-total-form" in tpl
    assert "AUTORIZAR TOTAL" in tpl
    assert "/api/ads-optimizer/presupuesto-lote/plan" in js
    assert "/api/ads-optimizer/presupuesto-lote/autorizar-total" in js
    assert "AUTORIZAR TOTAL" in js
    assert "parseFloat" not in js


def test_dinero_js_autorizar_total_y_refrescar_plan():
    """Verifica con Node el cliente JS de autorizar total (sin reparto automatico ni float)."""
    import shutil
    import subprocess

    node = shutil.which("node")
    if not node:
        pytest.skip("Node no disponible en este entorno")
    formato_js = Path("app/static/js/formato.js").resolve()
    dinero_js = Path("app/static/js/dinero.js").resolve()
    guion = r"""
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const [formatoPath, dineroPath] = process.argv.slice(2);
const fmtSrc = fs.readFileSync(formatoPath, "utf8") + "\nreturn Orbit;";
global.Orbit = new Function("document", fmtSrc)({
  getElementById: () => ({textContent: '{"etiquetas":{},"sufijo_libre":[]}'}),
});
const inp1 = {
  dataset: {destinoCampana: "10", revisionCampana: "cfg:1:100.00:MXN"}, value: "150.00",
};
const inp2 = {
  dataset: {destinoCampana: "11", revisionCampana: "cfg:2:350.00:MXN"}, value: "400.00",
};
const hoy1 = {textContent: "(hoy 100.00 MXN)"};
const hoy2 = {textContent: "(hoy 350.00 MXN)"};
const estado = {textContent: ""};
const btnSubmit = {disabled: false};
const btnRef = {events: {}, addEventListener(e, f) { this.events[e] = f; }};
const form = {
  dataset: {grupoId: "2", moneda: "MXN", plataforma: "amazon_mx"},
  hidden: true,
  elements: {
    total_nuevo: {value: "550.00"},
    vence_el: {value: "2026-12-20T17:59"},
    actor: {value: "david"},
    token: {value: "tok-js"},
    confirmacion: {value: "AUTORIZAR TOTAL"},
  },
  events: {},
  addEventListener(e, f) { this.events[e] = f; },
  querySelector(sel) {
    if (sel === "[data-estado-autorizar]") return estado;
    if (sel === "[data-refrescar-plan-grupo]") return btnRef;
    if (sel === 'button[type="submit"]') return btnSubmit;
    if (sel === '[data-hoy-campana="10"]') return hoy1;
    if (sel === '[data-hoy-campana="11"]') return hoy2;
    return null;
  },
  querySelectorAll(sel) {
    if (sel === "input[data-destino-campana]") return [inp1, inp2];
    return [];
  },
};
const btnAbrir = {
  dataset: {abrirAutorizarTotal: "2"}, events: {}, addEventListener(e, f) { this.events[e] = f; },
};
const docEvents = {};
global.document = {
  querySelectorAll(sel) {
    if (sel === "button[data-abrir-autorizar-total]") return [btnAbrir];
    if (sel === "form[data-autorizar-total-form]") return [form];
    return [];
  },
  getElementById(id) { return id === "autorizar-total-2" ? form : null; },
  addEventListener(e, f) { docEvents[e] = f; },
};
const calls = [];
let planPayload = {
  moneda: "MXN",
  total_actual: "650.00",
  revisiones: {"10": "cfg:9:300.00:MXN", "11": "cfg:2:350.00:MXN"},
  campanas_activas: [
    {campana_id: 10, presupuesto_diario: "300.00", moneda: "MXN", revision: "cfg:9:300.00:MXN"},
    {campana_id: 11, presupuesto_diario: "350.00", moneda: "MXN", revision: "cfg:2:350.00:MXN"},
  ],
};
global.fetch = async (url, options = {}) => {
  calls.push({url, options});
  if (url.startsWith("/api/ads-optimizer/presupuesto-lote/plan")) {
    return {ok: true, status: 200, json: async () => planPayload};
  }
  return {ok: true, status: 200, json: async () => ({autorizacion_total_id: 42})};
};
vm.runInThisContext(fs.readFileSync(dineroPath, "utf8"));
(async () => {
  await docEvents.DOMContentLoaded();
  const tick = async () => {
    await new Promise(r => setImmediate(r));
    await new Promise(r => setImmediate(r));
  };
  btnAbrir.events.click();
  assert.equal(form.hidden, false);
  // Escenario del comentario: campana 10 paso de 100 a 300 fuera de la pantalla.
  // Actualizar revisiones debe pintar el nuevo "hoy", limpiar el destino cambiado,
  // limpiar total_nuevo y confirmacion, y bloquear el reenvio silencioso.
  btnRef.events.click();
  await tick();
  assert.equal(calls.length, 1);
  assert.ok(calls[0].url.includes("plataforma=amazon_mx") && calls[0].url.includes("grupo_id=2"));
  assert.equal(inp1.dataset.revisionCampana, "cfg:9:300.00:MXN");
  assert.equal(hoy1.textContent, "(hoy 300.00 MXN)");
  assert.equal(hoy2.textContent, "(hoy 350.00 MXN)");
  assert.equal(inp1.value, "", "destino de campana modificada se limpia");
  assert.equal(inp2.value, "400.00", "destino de campana sin cambio se conserva");
  assert.equal(form.elements.total_nuevo.value, "", "total_nuevo se limpia al cambiar base");
  assert.equal(form.elements.confirmacion.value, "", "literal se limpia al cambiar base");
  form.events.submit({preventDefault() {}});
  await tick();
  assert.equal(calls.length, 1, "sin reconfirmar tras cambio de revision no sale POST");
  assert.equal(estado.textContent, "Escribe AUTORIZAR TOTAL para confirmar.");

  // Si cambio la lista de campanas activas, no re-firma y exige recargar la pagina.
  planPayload = {
    moneda: "MXN",
    total_actual: "300.00",
    revisiones: {"10": "cfg:9:300.00:MXN"},
    campanas_activas: [
      {campana_id: 10, presupuesto_diario: "300.00", moneda: "MXN", revision: "cfg:9:300.00:MXN"},
    ],
  };
  form.elements.confirmacion.value = "AUTORIZAR TOTAL";
  btnRef.events.click();
  await tick();
  assert.equal(form.elements.confirmacion.value, "");
  assert.ok(estado.textContent.toLowerCase().includes("recarga"));

  // Con la revision ya vista y los nuevos montos escritos explicitamente, si envia POST.
  inp1.value = "350.00";
  inp2.value = "400.00";
  form.elements.total_nuevo.value = "750.00";
  form.elements.confirmacion.value = "AUTORIZAR TOTAL";
  form.events.submit({preventDefault() {}});
  await tick();
  assert.equal(calls.length, 3);
  assert.equal(calls[2].url, "/api/ads-optimizer/presupuesto-lote/autorizar-total");
  assert.equal(calls[2].options.headers["x-orbit-token"], "tok-js");
  const body = JSON.parse(calls[2].options.body);
  assert.deepEqual(body, {
    grupo_id: 2, moneda: "MXN", total_nuevo: "750.00",
    destinos: {"10": "350.00", "11": "400.00"},
    revisiones: {"10": "cfg:9:300.00:MXN", "11": "cfg:2:350.00:MXN"},
    vence_el: "2026-12-20T23:59:00.000Z", actor: "david", confirmacion: "AUTORIZAR TOTAL",
  });
  assert.equal(estado.textContent, "Autorización registrada (#42).");
})().catch(e => { console.error(e); process.exitCode = 1; });
"""
    res = subprocess.run(
        [node, "-", str(formato_js), str(dinero_js)],
        input=guion,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=15,
        env={**os.environ, "TZ": "America/Mexico_City"},
    )
    assert res.returncode == 0, res.stderr or res.stdout


def _fabrica_aplicador_cliente(cliente):
    class _ApFalso:
        def _cliente(self):
            return cliente

        def close(self):
            pass

    return lambda *a, **k: _ApFalso()


@contextmanager
def _canal_telegram_falso(monkeypatch, tmp_path: Path):
    sec_dir = tmp_path / f"sec_tg_{uuid.uuid4().hex[:6]}"
    sec_dir.mkdir(exist_ok=True)
    (sec_dir / "telegram.json").write_text(
        json.dumps({"bot_token": "999999:AAF-fake-post-apply", "chat_id": "12345"}),
        encoding="utf-8",
    )
    monkeypatch.setenv("ORBIT_SECRETS_DIR", str(sec_dir))
    enviados: list[dict] = []

    def _tg_handler(request: httpx.Request) -> httpx.Response:
        enviados.append({"url": str(request.url), **json.loads(request.content)})
        return httpx.Response(200, json={"ok": True, "result": {"message_id": len(enviados)}})

    monkeypatch.setattr(notifica, "_transporte_test", httpx.MockTransport(_tg_handler))
    notifica._reset()
    try:
        yield enviados
    finally:
        notifica._reset()


@_skip_db
def test_ciclo_real_post_apply_alerta_reversa_rechazada_400_y_no_repite_en_siguiente(
    monkeypatch, tmp_path
):
    """Orden real (tx3 -> apply con 400 en reversa -> notifica/digest_ciclo): alerta en ciclo N
    y no repite la reversa terminal vieja en ciclo N+1."""
    from test_apply_presupuestos import (
        ClienteSimuladoAmazon,
        _api_error,
        _cambia_modo,
        _parcha_politica,
        _siembra_escenario,
    )

    from app import apply_presupuestos
    from app.presupuesto_io import estado_lotes

    with (
        db_desde_template("a05_rev400") as (conn, _dsn),
        _canal_telegram_falso(monkeypatch, tmp_path) as enviados,
    ):
        env = _siembra_escenario(
            conn,
            bids_mode="shadow",
            presup_plat_mode="live",
            presup_grupo_mode="live",
        )
        _parcha_politica(monkeypatch, env)
        remoto = {
            env["ext_receptora"]: Decimal("100.05"),
            env["ext_donante"]: Decimal("200.03"),
        }
        cliente_ok = ClienteSimuladoAmazon(remoto)

        # Ciclo 0 (dia D): crea y confirma el lote live original
        r0 = cycle.atender_plataforma(
            conn,
            "amazon_mx",
            owner="test:rev400-0",
            ahora=_ANCLA,
            aplicador_factory=_fabrica_aplicador_cliente(cliente_ok),
        )
        assert r0.ciclo is not None
        (lote_orig,) = estado_lotes(conn, plataforma="amazon_mx")
        assert lote_orig.estado == "confirmado"

        # Dueno autoriza reversa y pasa el grupo a off (la reversa autorizada si ejecuta)
        apply_presupuestos.autoriza_reversa_lote(
            conn,
            lote_id=lote_orig.lote_id,
            actor="david",
            confirmacion="REVERTIR LOTE",
        )
        _cambia_modo(
            conn,
            platform="amazon_mx",
            grupo_id=env["grupo_id"],
            modo_plat="off",
            modo_grupo="off",
            bids_mode="shadow",
        )

        # Ciclo N (dia D+1): tx3 corre antes de apply; apply crea lote reversa y recibe 400
        def _falla_400(ext, _cuerpo, _cli):
            raise _api_error(f"HTTP 400 rechazo determinista en {ext}", 400)

        cliente_400 = ClienteSimuladoAmazon(cliente_ok.remoto, on_put=_falla_400)
        enviados.clear()
        r_n = cycle.atender_plataforma(
            conn,
            "amazon_mx",
            owner="test:rev400-n",
            ahora=_ANCLA + dt.timedelta(days=1),
            aplicador_factory=_fabrica_aplicador_cliente(cliente_400),
        )
        assert r_n.ciclo is not None
        revs = [lt for lt in estado_lotes(conn, plataforma="amazon_mx") if lt.tipo == "reversa"]
        assert len(revs) == 1
        lote_rev = revs[0]
        assert lote_rev.estado == "rechazado"
        assert lote_rev.cycle_id == r_n.ciclo.cycle_id

        notes_n = json.loads(
            conn.execute(
                "SELECT notes FROM optimizer_cycle WHERE id = %s", (r_n.ciclo.cycle_id,)
            ).fetchone()[0]
        )
        assert "presupuesto" in notes_n
        assert lote_rev.lote_id in notes_n["presupuesto"]["reversa_incompleta"]
        assert len(enviados) >= 1
        digest_n = enviados[-1]["text"]
        assert "reversa incompleta" in digest_n.lower(), digest_n
        assert str(lote_rev.lote_id) in digest_n

        # Ciclo N+1 (dia D+2): ingesta fresca + shadow sin nuevos fallos; terminal viejo NO repite
        ahora_n1 = _ANCLA + dt.timedelta(days=2)
        run_s2 = conn.execute(
            "INSERT INTO ingest_run (source, ok, started_at, finished_at)"
            " VALUES ('amazon_ads_structure_v2', true, %s, %s) RETURNING id",
            (ahora_n1 - dt.timedelta(hours=2), ahora_n1 - dt.timedelta(hours=1)),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO ads_listado_plataforma (ingest_run_id, platform,"
            " ad_groups_recibidos, product_ads_recibidos, product_ads_sin_grupo)"
            " VALUES (%s, 'amazon_mx', 2, 2, 0)",
            (run_s2,),
        )
        _cambia_modo(
            conn,
            platform="amazon_mx",
            grupo_id=env["grupo_id"],
            modo_plat="shadow",
            modo_grupo="shadow",
            bids_mode="shadow",
        )
        enviados.clear()
        r_n1 = cycle.atender_plataforma(
            conn,
            "amazon_mx",
            owner="test:rev400-n1",
            ahora=ahora_n1,
            aplicador_factory=_fabrica_aplicador_cliente(cliente_ok),
        )
        assert r_n1.ciclo is not None
        assert r_n1.ciclo.status == "done"
        notes_n1 = json.loads(
            conn.execute(
                "SELECT notes FROM optimizer_cycle WHERE id = %s", (r_n1.ciclo.cycle_id,)
            ).fetchone()[0]
        )
        assert notes_n1["presupuesto"]["reversa_incompleta"] == []
        assert len(enviados) >= 1
        digest_n1 = enviados[-1]["text"]
        assert "reversa incompleta" not in digest_n1.lower(), digest_n1


@_skip_db
def test_ciclo_real_post_apply_alerta_401_403_y_no_repite_en_siguiente(monkeypatch, tmp_path):
    """Orden real (tx3 -> apply con 401 -> notifica/digest_ciclo): alerta 401/403 en ciclo N
    y no repite el lote rechazado viejo en ciclo N+1 cuando se recuperan credenciales."""
    from test_apply_presupuestos import (
        ClienteSimuladoAmazon,
        _cambia_modo,
        _parcha_politica,
        _siembra_escenario,
    )

    from app.ads.client import AdsAuthError
    from app.presupuesto_io import estado_lotes

    with (
        db_desde_template("a05_auth401") as (conn, _dsn),
        _canal_telegram_falso(monkeypatch, tmp_path) as enviados,
    ):
        env = _siembra_escenario(
            conn,
            bids_mode="shadow",
            presup_plat_mode="live",
            presup_grupo_mode="live",
        )
        _parcha_politica(monkeypatch, env)
        remoto = {
            env["ext_receptora"]: Decimal("100.05"),
            env["ext_donante"]: Decimal("200.03"),
        }

        def _falla_401(ext, _cuerpo, _cli):
            err = AdsAuthError(f"HTTP 401 unauthorized en {ext}")
            err.status = 401
            raise err

        cliente_401 = ClienteSimuladoAmazon(remoto, on_put=_falla_401)

        # Ciclo N (dia D): tx3 crea lote live sin intentos (auth_bloqueado=False en tx3);
        # _fase_apply intenta PUT, recibe 401 y el lote queda rechazado terminal.
        r_n = cycle.atender_plataforma(
            conn,
            "amazon_mx",
            owner="test:auth401-n",
            ahora=_ANCLA,
            aplicador_factory=_fabrica_aplicador_cliente(cliente_401),
        )
        assert r_n.ciclo is not None
        (lote_401,) = estado_lotes(conn, plataforma="amazon_mx")
        assert lote_401.estado == "rechazado"
        assert lote_401.cycle_id == r_n.ciclo.cycle_id

        notes_n = json.loads(
            conn.execute(
                "SELECT notes FROM optimizer_cycle WHERE id = %s", (r_n.ciclo.cycle_id,)
            ).fetchone()[0]
        )
        assert notes_n["presupuesto"]["auth_bloqueado"] is True
        assert len(enviados) >= 1
        digest_n = enviados[-1]["text"]
        assert "401/403" in digest_n, digest_n

        # Ciclo N+1 (dia D+1): credenciales recuperadas (shadow sin errores 401/403)
        _cambia_modo(
            conn,
            platform="amazon_mx",
            grupo_id=env["grupo_id"],
            modo_plat="shadow",
            modo_grupo="shadow",
            bids_mode="shadow",
        )
        cliente_ok = ClienteSimuladoAmazon(remoto)
        enviados.clear()
        r_n1 = cycle.atender_plataforma(
            conn,
            "amazon_mx",
            owner="test:auth401-n1",
            ahora=_ANCLA + dt.timedelta(days=1),
            aplicador_factory=_fabrica_aplicador_cliente(cliente_ok),
        )
        assert r_n1.ciclo is not None
        notes_n1 = json.loads(
            conn.execute(
                "SELECT notes FROM optimizer_cycle WHERE id = %s", (r_n1.ciclo.cycle_id,)
            ).fetchone()[0]
        )
        assert notes_n1["presupuesto"]["auth_bloqueado"] is False
        assert enviados == [], "ciclo sano N+1 sin alertas no envia digest"


@_skip_db
def test_solo_presupuestos_recupera_alerta_reversa_400_en_digest(monkeypatch, tmp_path):
    """En `presupuesto-recupera` (`solo_presupuestos=True, forzar=True`), una reversa
    rechazada 400 tambien actualiza notes['presupuesto'] post-apply y envia alerta en digest."""
    from test_apply_presupuestos import (
        ClienteSimuladoAmazon,
        _api_error,
        _cambia_modo,
        _parcha_politica,
        _siembra_escenario,
    )

    from app import apply_presupuestos
    from app.presupuesto_io import estado_lotes

    with (
        db_desde_template("a05_solorev") as (conn, _dsn),
        _canal_telegram_falso(monkeypatch, tmp_path) as enviados,
    ):
        env = _siembra_escenario(
            conn,
            bids_mode="off",
            presup_plat_mode="live",
            presup_grupo_mode="live",
        )
        _parcha_politica(monkeypatch, env)
        remoto = {
            env["ext_receptora"]: Decimal("100.05"),
            env["ext_donante"]: Decimal("200.03"),
        }
        cliente_ok = ClienteSimuladoAmazon(remoto)
        r0 = cycle.atender_plataforma(
            conn,
            "amazon_mx",
            owner="test:srev-0",
            ahora=_ANCLA,
            solo_presupuestos=True,
            forzar=False,
            aplicador_factory=_fabrica_aplicador_cliente(cliente_ok),
        )
        assert r0.ciclo is not None
        (lote_orig,) = estado_lotes(conn, plataforma="amazon_mx")
        assert lote_orig.estado == "confirmado"

        apply_presupuestos.autoriza_reversa_lote(
            conn, lote_id=lote_orig.lote_id, actor="david", confirmacion="REVERTIR LOTE"
        )
        _cambia_modo(
            conn,
            platform="amazon_mx",
            grupo_id=env["grupo_id"],
            modo_plat="off",
            modo_grupo="off",
            bids_mode="off",
        )

        def _falla_400(ext, _cuerpo, _cli):
            raise _api_error(f"HTTP 400 rechazo determinista en {ext}", 400)

        cliente_400 = ClienteSimuladoAmazon(cliente_ok.remoto, on_put=_falla_400)
        enviados.clear()
        r_rec = cycle.atender_plataforma(
            conn,
            "amazon_mx",
            owner="test:srev-rec",
            ahora=_ANCLA + dt.timedelta(hours=1),
            solo_presupuestos=True,
            forzar=True,
            aplicador_factory=_fabrica_aplicador_cliente(cliente_400),
        )
        assert r_rec.ciclo is not None
        (lote_rev,) = [
            lt for lt in estado_lotes(conn, plataforma="amazon_mx") if lt.tipo == "reversa"
        ]
        assert lote_rev.estado == "rechazado"
        notes_rec = json.loads(
            conn.execute(
                "SELECT notes FROM optimizer_cycle WHERE id = %s", (r_rec.ciclo.cycle_id,)
            ).fetchone()[0]
        )
        assert lote_rev.lote_id in notes_rec["presupuesto"]["reversa_incompleta"]
        assert len(enviados) == 1
        assert "reversa incompleta" in enviados[0]["text"].lower()
        assert str(lote_rev.lote_id) in enviados[0]["text"]
