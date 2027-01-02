"""VENTAS 01 C.7: las pantallas dicen de que ajuste sale la meta.

Resumen, Dinero, Ajustes y Temporadas llevan la fecha del ciclo que fijo la
meta (`optimizer_cycle.started_at`) y, si la configuracion vigente se guardo
despues de ese ajuste (`config_version.created_at`), avisan de que entra en el
siguiente. Si el motor no pudo medir el margen y va acercando la meta a la de
Ajustes, no dicen «sale de tu margen».
"""

from __future__ import annotations

import datetime as dt
import json

import pytest
from fastapi.testclient import TestClient
from psycopg.types.json import Json
from test_schema import _postgres_obligatorio_ausente

from app.main import app
from tests.helpers.pg import db_desde_template

_skip_db = pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)

INICIO = dt.datetime(2026, 12, 30, 12, 0, tzinfo=dt.UTC)
CONFIG_ANTES = dt.datetime(2026, 12, 1, 0, 0, tzinfo=dt.UTC)
CONFIG_DESPUES = dt.datetime(2026, 12, 31, 10, 0, tzinfo=dt.UTC)
AVISO_CONFIG = (
    "La configuración o los objetivos se guardaron después del ajuste del 30 dic:"
    " entran en el siguiente ajuste."
)


def _config(conn, settings: dict, *, creada: dt.datetime) -> int:
    return conn.execute(
        "INSERT INTO config_version (label, settings, created_at) VALUES (%s, %s, %s) RETURNING id",
        ("test-c7", Json(settings), creada),
    ).fetchone()[0]


def _ciclo(conn, plataforma: str, notas: dict, *, inicio: dt.datetime = INICIO) -> int:
    cid = conn.execute(
        "INSERT INTO optimizer_cycle (motor, mode, platform, status, started_at, finished_at,"
        " decisions_count, notes)"
        " VALUES ('ads_optimizer', 'live', %s::platform, 'done', %s, %s, 0, %s) RETURNING id",
        (plataforma, inicio, inicio, json.dumps(notas)),
    ).fetchone()[0]
    conn.execute(
        "UPDATE optimizer_cycle SET decision_committed_at = finished_at WHERE id = %s",
        (cid,),
    )
    return cid


def _medido(meta: str) -> dict:
    return {
        "target": {
            "version": "target_v2",
            "procedencia": "margen_plataforma",
            "motivo_abstencion": None,
            "convergiendo_a_setting": False,
            "target_aplicado": meta,
        }
    }


def _convergente(meta: str) -> dict:
    return {
        "target": {
            "version": "target_v2",
            "procedencia": None,
            "motivo_abstencion": "ventana_corta",
            "convergiendo_a_setting": True,
            "target_aplicado": meta,
        }
    }


def _cliente(monkeypatch, dsn: str) -> TestClient:
    monkeypatch.setenv("ORBIT_DSN_READ", dsn)
    return TestClient(app)


@_skip_db
def test_c7_las_cuatro_pantallas_dicen_la_fecha_del_ajuste(monkeypatch):
    with db_desde_template("orbit_c7_fecha") as (conn, dsn):
        _config(conn, {"ads_optimizer_mode": "live"}, creada=CONFIG_ANTES)
        _ciclo(conn, "amazon_mx", _medido("31.84"))
        _ciclo(conn, "amazon_us", _medido("19.44"))
        conn.commit()
        cliente = _cliente(monkeypatch, dsn)

        resumen = cliente.get("/")
        assert resumen.status_code == 200, resumen.text
        assert "Meta 31.84 % · ajuste del 30 dic" in resumen.text
        assert "Meta 19.44 % · ajuste del 30 dic" in resumen.text

        dinero = cliente.get("/donde-poner-el-dinero", params={"plataforma": "amazon_mx"})
        assert dinero.status_code == 200, dinero.text
        assert "meta 31.84 % (ajuste del 30 dic)" in dinero.text

        ajustes = cliente.get("/settings")
        assert ajustes.status_code == 200, ajustes.text
        assert "viene de: Margen de la plataforma · ajuste del 30 dic" in ajustes.text

        temporadas = cliente.get("/settings/temporadas")
        assert temporadas.status_code == 200, temporadas.text
        assert "Hoy tu meta es 31.84 % (sale de tu margen; ajuste del 30 dic)." in temporadas.text
        assert "Hoy tu meta es 19.44 % (sale de tu margen; ajuste del 30 dic)." in temporadas.text

        for html in (resumen.text, dinero.text, ajustes.text, temporadas.text):
            assert "entra en el siguiente ajuste" not in html


@_skip_db
def test_c7_config_mas_nueva_que_el_ciclo_avisa_en_las_cuatro(monkeypatch):
    with db_desde_template("orbit_c7_nueva") as (conn, dsn):
        _config(conn, {"ads_optimizer_mode": "live"}, creada=CONFIG_DESPUES)
        _ciclo(conn, "amazon_mx", _medido("31.84"))
        conn.commit()
        cliente = _cliente(monkeypatch, dsn)

        resumen = cliente.get("/")
        assert resumen.status_code == 200, resumen.text
        assert AVISO_CONFIG in resumen.text
        assert "Meta 31.84 % · ajuste del 30 dic" in resumen.text

        dinero = cliente.get("/donde-poner-el-dinero", params={"plataforma": "amazon_mx"})
        assert dinero.status_code == 200, dinero.text
        assert AVISO_CONFIG in dinero.text

        ajustes = cliente.get("/settings")
        assert ajustes.status_code == 200, ajustes.text
        assert AVISO_CONFIG in ajustes.text

        temporadas = cliente.get("/settings/temporadas")
        assert temporadas.status_code == 200, temporadas.text
        assert AVISO_CONFIG in temporadas.text

        api = cliente.get("/api/dashboard/settings")
        assert api.status_code == 200, api.text
        plats = {p["plataforma"]: p for p in api.json()["plataformas"]}
        assert plats["amazon_mx"]["target_ajuste"]["config_despues"] is True
        assert plats["amazon_mx"]["target_ajuste"]["fecha"].startswith("2026-12-30")


@_skip_db
def test_c7_sin_medir_no_dice_sale_de_tu_margen(monkeypatch):
    with db_desde_template("orbit_c7_sinmedir") as (conn, dsn):
        _config(
            conn,
            {"ads_optimizer_mode": "live", "ads_target_acos_pct_amazon_mx": 20},
            creada=CONFIG_ANTES,
        )
        _ciclo(conn, "amazon_mx", _convergente("30.50"))
        conn.commit()
        cliente = _cliente(monkeypatch, dsn)

        temporadas = cliente.get("/settings/temporadas")
        assert temporadas.status_code == 200, temporadas.text
        assert (
            "Hoy tu meta es 30.50 % (el motor no pudo medir el margen y va acercando la meta"
            " a la de Ajustes; ajuste del 30 dic)."
        ) in temporadas.text
        assert "sale de tu margen" not in temporadas.text

        ajustes = cliente.get("/settings")
        assert ajustes.status_code == 200, ajustes.text
        assert (
            "viene de: Ajustes (el motor no pudo medir el margen y va acercando la meta a la"
            " de Ajustes) · ajuste del 30 dic"
        ) in ajustes.text
        assert "viene de: Margen de la plataforma" not in ajustes.text

        dinero = cliente.get("/donde-poner-el-dinero", params={"plataforma": "amazon_mx"})
        assert dinero.status_code == 200, dinero.text
        assert (
            "meta 30.50 % (el motor no pudo medir el margen; va acercando la meta a la de"
            " Ajustes; ajuste del 30 dic)"
        ) in dinero.text

        api = cliente.get("/api/dashboard/settings")
        assert api.status_code == 200, api.text
        plats = {p["plataforma"]: p for p in api.json()["plataformas"]}
        assert plats["amazon_mx"]["target_ajuste"]["sin_medir"] is True
        assert plats["amazon_mx"]["target_vigente"] == {
            "valor": "30.50",
            "peldano": "margen_plataforma",
        }
