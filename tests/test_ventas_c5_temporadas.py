"""VENTAS 01 C.5: Temporadas muestra los porcentajes con dos decimales.

Contra la base d6bc48e3, `frase_meta_hoy`, los avisos y la vista previa sacan
la expansion completa del Decimal que sale del margen (26 decimales). Aqui se
pide la pagina servida (`/settings/temporadas`) y la vista previa que llena el
DOM de «Asi queda tu ano», sobre la base real y con un reloj que no importa:
los meses se eligen para que la fase de hoy salga siempre «mes normal».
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

META_MX = "26.66666666666666666666666667"
META_US = "19.44444444444444444444444444"
MESES_NORMALES = ",".join(["normal"] * 12)
MESES_DEFECTO = "baja,baja,alta,alta,baja,baja,normal,normal,normal,alta,alta,normal"
REGLAS = {
    "reduccion_baja_pct": "30",
    "dias_preparacion": "21",
    "mult_cortes_baja": "2",
    "aumento_presupuesto_alta_pct": "25",
}


def _config(conn, settings: dict) -> int:
    return conn.execute(
        "INSERT INTO config_version (label, settings, created_at) VALUES (%s, %s, %s) RETURNING id",
        ("test-c5", Json(settings), dt.datetime(2026, 12, 1, tzinfo=dt.UTC)),
    ).fetchone()[0]


def _ciclo_con_meta(conn, plataforma: str, valor: str) -> None:
    notes = {"target": {"procedencia": "margen_plataforma", "target_aplicado": valor}}
    inicio = dt.datetime(2026, 12, 30, 12, 0, tzinfo=dt.UTC)
    conn.execute(
        "INSERT INTO optimizer_cycle (motor, mode, platform, status, started_at, finished_at,"
        " decisions_count, notes) VALUES ('ads_optimizer', 'shadow', %s::platform,"
        " 'done', %s, %s, 0, %s)",
        (plataforma, inicio, inicio, json.dumps(notes)),
    )


def _previa(cliente, meses: str) -> dict:
    resp = cliente.get(
        "/api/ads-optimizer/temporada/vista-previa", params={"meses": meses, **REGLAS}
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


@_skip_db
def test_temporadas_frase_y_avisos_con_dos_decimales(monkeypatch):
    with db_desde_template("orbit_c5_temporadas") as (conn, dsn):
        _config(conn, {"ads_optimizer_mode": "shadow"})
        _ciclo_con_meta(conn, "amazon_mx", META_MX)
        _ciclo_con_meta(conn, "amazon_us", META_US)
        conn.commit()
        monkeypatch.setenv("ORBIT_DSN_READ", dsn)
        cliente = TestClient(app)

        html = cliente.get("/settings/temporadas")
        assert html.status_code == 200, html.text
        texto = html.text
        frase_mx = "Hoy tu meta es 26.67 % (sale de tu margen; ajuste del 30 dic)."
        frase_us = "Hoy tu meta es 19.44 % (sale de tu margen; ajuste del 30 dic)."
        assert frase_mx in texto
        assert frase_us in texto
        assert "entra en el siguiente ajuste" not in texto
        # Lo que escribe una persona (meta de temporada alta a 25) no lleva ceros de relleno.
        assert "En temporada alta: 25 %." in texto
        assert "25.00 %" not in texto
        assert "26.666" not in texto
        assert "19.444" not in texto

        previa = _previa(cliente, MESES_NORMALES)
        assert previa["resumen"]["frase_hoy"] == (
            "Hoy: mes normal. Meta de ACoS 19.44 % en US y 26.67 % en MX."
        )
        assert "26.666" not in json.dumps(previa, ensure_ascii=False)
        assert "19.444" not in json.dumps(previa, ensure_ascii=False)
        for plataforma in ("amazon_mx", "amazon_us"):
            detalle = previa["plataformas"][plataforma]
            assert detalle["frase_meta_hoy"] in (frase_mx, frase_us)


@_skip_db
def test_temporadas_proximos_comparten_los_dos_decimales(monkeypatch):
    with db_desde_template("orbit_c5_proximos") as (conn, dsn):
        _config(conn, {"ads_optimizer_mode": "shadow"})
        _ciclo_con_meta(conn, "amazon_mx", META_MX)
        _ciclo_con_meta(conn, "amazon_us", META_US)
        conn.commit()
        monkeypatch.setenv("ORBIT_DSN_READ", dsn)
        cliente = TestClient(app)

        previa = _previa(cliente, MESES_DEFECTO)
        frases = [evento["frase"] for evento in previa["resumen"]["proximos"]]
        # 30 y 25 los escribe una persona: salen como estaban, sin «30.00 %» ni «25.00 %».
        assert any("Orbit baja todas las pujas 30 %" in frase for frase in frases), frases
        assert any("Meta de ACoS 25 % en MX y US." in frase for frase in frases), frases
        for frase in frases:
            assert "30.00 %" not in frase
            assert "25.00 %" not in frase
            assert "30.000" not in frase
            assert "25.000" not in frase
