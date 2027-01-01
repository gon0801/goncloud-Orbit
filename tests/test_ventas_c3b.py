"""VENTAS 01 C.3b: textos viejos a lenguaje llano y pagina de error (P2 9 y 13).

La prueba de textos recorre las paginas servidas reales y exige cero de los
textos viejos de C.3b (las cuatro filas de Contribucion van en C.1). La de
error prueba la base caida (503) y una consulta fallida (500) en pagina HTML,
mientras el API y la salud siguen en JSON.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import re
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from test_schema import _postgres_obligatorio_ausente

from app import api_dashboard as dash
from app.main import app
from app.redaction import REDACTED, register_secret
from app.ui_metricas import _frase_tarjeta
from tests.helpers.pg import db_desde_template

_skip_db = pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)

INSTANTE = dt.datetime(2026, 12, 20, 12, 0, tzinfo=dt.UTC)

_CONFIG = {
    "ads_optimizer_mode": "shadow",
    "precio_aviso_dias_sin_evaluar": 3,
    "precio_catalogo_max_dias_sin_reportar": 7,
    "precio_cap_amazon_mx": 7,
    "precio_cap_amazon_us": 7,
    "precio_modo_global": "shadow",
    "precio_modo_universo": {
        "amazon_mx/fba": "off",
        "amazon_mx/fbm": "off",
        "amazon_us/fbm": "off",
        "meli/meli": "off",
    },
}

_VIEJOS = (
    "Totales del contrato",
    "Equivalente textual de la serie",
    "Maduración",
    "cobertura distinta entre periodos",
    "Vencimiento (UTC ISO",
    "Sin campaña receptora topada",
    "Actor",
    "Token",
    "bajaron -",
    "contribucion pre-cargos",
    "no decisoria",
    "sin halo",
    "con halo",
    "precio min multilisting",
    "catálogo incompleto",
)


@_skip_db
def test_textos_viejos_cero_en_las_paginas_servidas(monkeypatch):
    monkeypatch.setattr(dash, "_ahora_utc", lambda: INSTANTE)
    with db_desde_template("orbit_c3b_textos") as (conn, dsn):
        conn.execute(
            "INSERT INTO config_version (label, settings) VALUES ('t', %s)",
            (json.dumps(_CONFIG),),
        )
        conn.commit()
        monkeypatch.setenv("ORBIT_DSN_READ", dsn)
        cliente = TestClient(app)
        rutas = sorted(
            ruta
            for ruta in app.openapi()["paths"]
            if not ruta.startswith("/api") and ruta != "/health"
        )
        assert len(rutas) >= 20
        encontrados: list[tuple[str, str]] = []
        for ruta in rutas:
            resp = cliente.get(ruta)
            assert resp.status_code == 200, (ruta, resp.status_code)
            for viejo in _VIEJOS:
                if viejo in resp.text:
                    encontrados.append((ruta, viejo))
            if re.search(r"\bpp\b", resp.text):
                encontrados.append((ruta, "pp"))
        assert encontrados == []


def test_bajaron_sin_signo_y_con_espacio_antes_del_porcentaje():
    frase = _frase_tarjeta(
        bloque={"moneda": "MXN", "coverage": {}, "totals": {}},
        cost=Decimal("10"),
        rev=Decimal("100"),
        acos=None,
        meta=None,
        rev_pct=Decimal("-18.92"),
        acos_pp=Decimal("1.50"),
        series=[],
    )
    assert "bajaron 18.92 %" in frase
    assert "-18.92" not in frase
    assert " puntos" in frase
    assert " pp" not in frase


def test_pagina_con_la_base_caida_es_html_503_y_api_json(monkeypatch):
    monkeypatch.delenv("ORBIT_DSN_READ", raising=False)
    cliente = TestClient(app)
    for ruta in ("/", "/campanas"):
        resp = cliente.get(ruta)
        assert resp.status_code == 503, ruta
        assert resp.headers["content-type"].startswith("text/html")
        assert "No se pudieron leer los datos. Intenta de nuevo en un minuto." in resp.text
        assert '{"detail"' not in resp.text
        assert "ORBIT_DSN_READ" not in resp.text
        assert 'href="/"' in resp.text
        assert resp.headers.get("content-security-policy") == "default-src 'self'"
    api = cliente.get("/api/dashboard/resumen")
    assert api.status_code == 503
    assert api.headers["content-type"].startswith("application/json")
    assert "ORBIT_DSN_READ" in api.json()["detail"]
    assert cliente.get("/health").json() == {"status": "ok"}


@_skip_db
def test_pagina_con_consulta_fallida_es_html_500_y_api_json(monkeypatch, caplog):
    monkeypatch.setattr(dash, "_ahora_utc", lambda: INSTANTE)
    with db_desde_template("orbit_c3b_falla") as (conn, dsn):
        conn.execute(
            "INSERT INTO config_version (label, settings) VALUES ('t', %s)",
            (json.dumps(_CONFIG),),
        )
        conn.commit()
        monkeypatch.setenv("ORBIT_DSN_READ", dsn)

        secreto = "detalle-interno-secreto-c3b-9f3a"
        register_secret(secreto)

        def _revienta(*_args, **_kwargs):
            raise RuntimeError(f"detalle interno {secreto}")

        monkeypatch.setattr(dash, "resumen_multicanal", _revienta)
        cliente = TestClient(app, raise_server_exceptions=False)
        with caplog.at_level(logging.ERROR):
            resp = cliente.get("/")
        assert resp.status_code == 500
        assert resp.headers["content-type"].startswith("text/html")
        assert "No se pudieron leer los datos. Intenta de nuevo en un minuto." in resp.text
        assert secreto not in resp.text
        assert "Internal Server Error" not in resp.text
        assert resp.headers.get("content-security-policy") == "default-src 'self'"
        assert secreto not in caplog.text
        assert REDACTED in caplog.text
        assert "RuntimeError" in caplog.text
        registro = next(r for r in caplog.records if r.name == "app.main")
        assert secreto not in registro.getMessage()
        assert registro.exc_text is not None
        assert secreto not in registro.exc_text
        assert "RuntimeError" in registro.exc_text

        api = cliente.get("/api/dashboard/resumen")
        assert api.status_code == 500
        assert api.headers["content-type"].startswith("application/json")
        assert secreto not in api.text
        assert cliente.get("/health").json() == {"status": "ok"}


def test_pagina_con_5xx_scrub_warning_y_html_sin_detalle(monkeypatch, caplog):
    """El warning de los 5xx de app.main tambien pasa por SecretScrubFilter."""
    from fastapi import HTTPException

    from app.api import _conexion_lectura

    secreto = "secreto-warning-5xx-c3b-7c1d"
    register_secret(secreto)

    def _falla(*_args, **_kwargs):
        raise HTTPException(status_code=503, detail=f"sin conexion: {secreto}")

    monkeypatch.setattr(dash, "resumen_ads", _falla)
    app.dependency_overrides[_conexion_lectura] = lambda: None
    try:
        cliente = TestClient(app)
        with caplog.at_level(logging.WARNING):
            resp = cliente.get("/")
    finally:
        app.dependency_overrides.pop(_conexion_lectura, None)
    assert resp.status_code == 503
    assert resp.headers["content-type"].startswith("text/html")
    assert "No se pudieron leer los datos. Intenta de nuevo en un minuto." in resp.text
    assert secreto not in resp.text
    assert secreto not in caplog.text
    assert REDACTED in caplog.text
    registro = next(r for r in caplog.records if r.name == "app.main")
    assert secreto not in registro.getMessage()
