"""VENTAS 01 C.2 (prueba C3): una sola meta de ACoS en Resumen y Dinero.

La meta sale del ultimo ciclo propio de cada mercado (`resume_of IS NULL`): una
reanudacion posterior no la borra ni la cambia. `/api/dashboard/resumen` y la
pagina de Dinero dicen la misma meta; Mercado Libre queda «Sin meta».
"""

from __future__ import annotations

import datetime as dt
import json

import pytest
from fastapi.testclient import TestClient
from test_schema import _postgres_obligatorio_ausente

from app.main import app
from tests.helpers.pg import db_desde_template

_skip_db = pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)

CERRADO = dt.datetime(2026, 12, 30, 12, 0, tzinfo=dt.UTC)


def _notas(meta: str) -> str:
    return json.dumps({"target": {"procedencia": "margen_plataforma", "target_aplicado": meta}})


def _ciclo(conn, platform: str, notas: str, *, resume_of: int | None = None) -> int:
    return conn.execute(
        "INSERT INTO optimizer_cycle (motor, mode, platform, status, finished_at,"
        " decisions_count, notes, resume_of)"
        " VALUES ('ads_optimizer', 'shadow', %s::platform, 'done', %s, 0, %s, %s)"
        " RETURNING id",
        (platform, CERRADO, notas, resume_of),
    ).fetchone()[0]


def _cierra_tx3(conn, ciclo: int) -> None:
    conn.execute(
        "UPDATE optimizer_cycle SET decision_committed_at = finished_at WHERE id = %s",
        (ciclo,),
    )


@_skip_db
def test_c3_la_meta_del_ciclo_propio_sobrevive_a_la_reanudacion(monkeypatch):
    with db_desde_template("orbit_ventas_c3") as (conn, dsn):
        propio_mx = _ciclo(conn, "amazon_mx", _notas("31.84"))
        _cierra_tx3(conn, propio_mx)
        _ciclo(conn, "amazon_mx", _notas("12.00"), resume_of=propio_mx)
        propio_us = _ciclo(conn, "amazon_us", _notas("38.00"))
        _cierra_tx3(conn, propio_us)
        _ciclo(conn, "amazon_us", _notas("15.00"), resume_of=propio_us)
        # MeLi tiene su propio ciclo con meta, pero el Resumen no le inventa meta de canal.
        _ciclo(conn, "meli", _notas("25.00"))
        conn.commit()

        monkeypatch.setenv("ORBIT_DSN_READ", dsn)
        cliente = TestClient(app)

        resp = cliente.get("/api/dashboard/resumen")
        assert resp.status_code == 200, resp.text
        metas = resp.json()["metas_acos"]
        assert metas["amazon_mx"] == "31.84"
        assert metas["amazon_us"] == "38.00"
        assert metas["meli"] is None

        for plataforma, esperada in (("amazon_mx", "31.84 %"), ("amazon_us", "38.00 %")):
            pagina = cliente.get("/donde-poner-el-dinero", params={"plataforma": plataforma})
            assert pagina.status_code == 200, pagina.text
            assert f"meta {esperada}" in pagina.text

        resumen = cliente.get("/")
        assert resumen.status_code == 200, resumen.text
        assert "Meta 31.84 %" in resumen.text
        inicio_meli = resumen.text.index('data-canal-lista="meli"')
        assert '<span class="canal-meta">Sin meta</span>' in resumen.text[inicio_meli:]

        ajustes = cliente.get("/api/dashboard/settings")
        assert ajustes.status_code == 200, ajustes.text
        assert "resumen_acos_objetivo" not in ajustes.json()
