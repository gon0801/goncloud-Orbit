"""PROMOCIONES 01 P7: formulario de precio rebajado de Amazon en /promociones.

Con el modo `off` (clave ausente) el formulario existe y "Aplicar" sale
deshabilitado con el motivo "modo apagado"; "Salir" sigue habilitado y avisa
que quita tambien lo puesto en Seller Central. Con `live`, "Aplicar" se
habilita. La CSP no permite JS en linea.
"""

from __future__ import annotations

import datetime as dt
import re

import pytest
from fastapi.testclient import TestClient
from psycopg.types.json import Json

from app.api import _conexion_lectura
from app.main import app
from tests.helpers.pg import db_desde_template, pg_disponible
from tests.helpers.promos01 import cuenta

pytestmark = pytest.mark.skipif(not pg_disponible(), reason="sin Postgres local")

AHORA = dt.datetime.now(dt.UTC).replace(microsecond=0)
HACE_1H = AHORA - dt.timedelta(hours=1)
SKU = "9C-IXLT-VNZQ"
ASIN = "B0D89WBJCX"


@pytest.fixture
def base(monkeypatch):
    with db_desde_template("orbit_promos_p7_ui", autocommit=True) as (conn, _dsn):
        app.dependency_overrides[_conexion_lectura] = lambda: conn
        try:
            yield conn, TestClient(app)
        finally:
            app.dependency_overrides.pop(_conexion_lectura, None)


def _siembra(conn) -> None:
    cuenta(
        conn,
        platform="amazon_mx",
        external_id=ASIN,
        sku=SKU,
        observada_en=HACE_1H,
        precio="768.90",
    )
    conn.execute(
        "INSERT INTO spapi_listing_estado_observation"
        " (seller_sku, asin, platform, status, product_type, last_updated_date,"
        "  api_version, observed_at, ingest_run_id, our_price, our_price_currency,"
        "  descuentos, descuento_estado)"
        " VALUES (%s, %s, 'amazon_mx', 'BUYABLE', 'STORAGE_BOX', NULL, '2021-08-01',"
        "         %s, NULL, 768.90, 'MXN', NULL, 'ninguno')",
        (SKU, ASIN, HACE_1H),
    )


def _boton(html: str, atributo: str) -> str:
    hallado = re.search(rf"<button[^>]*{atributo}[^>]*>", html)
    assert hallado is not None, f"no se encontro el boton {atributo}"
    return hallado.group(0)


def _sin_js_en_linea(html: str) -> None:
    sueltos = re.findall(r"<script(?![^>]*(?:src=|type=\"application/json\"))", html)
    assert sueltos == []


def test_off_muestra_el_formulario_con_aplicar_deshabilitado_y_salir_habilitado(base):
    conn, cliente = base
    _siembra(conn)
    html = cliente.get("/promociones?plataforma=amazon_mx").text
    assert 'data-modo-escritura="off"' in html
    assert 'id="promos-amazon-form"' in html
    assert 'id="promos-modo-apagado"' in html
    assert "Modo apagado" in html
    assert 'name="precio_rebajado"' in html
    assert 'name="inicio"' in html
    assert 'name="fin"' in html
    assert f">{SKU}<" in html or f'value="{SKU}"' in html
    assert "disabled" in _boton(html, "data-accion-aplicar")
    assert 'aria-describedby="promos-modo-apagado"' in _boton(html, "data-accion-aplicar")
    assert "disabled" not in _boton(html, "data-accion-salir")
    assert 'id="promos-token"' in html
    # El aviso de Salir nombra Seller Central: quita tambien lo puesto ahi.
    assert "Seller Central" in html
    _sin_js_en_linea(html)


def test_live_habilita_aplicar_y_deja_salir_habilitado(base):
    conn, cliente = base
    _siembra(conn)
    conn.execute(
        "INSERT INTO config_version (label, settings) VALUES ('P7 live', %s)",
        (Json({"promos_escritura": {"amazon_mx": "live"}}),),
    )
    html = cliente.get("/promociones?plataforma=amazon_mx").text
    assert 'data-modo-escritura="live"' in html
    assert 'id="promos-modo-encendido"' in html
    assert "Modo encendido" in html
    assert "disabled" not in _boton(html, "data-accion-aplicar")
    assert "disabled" not in _boton(html, "data-accion-salir")
    _sin_js_en_linea(html)


def test_meli_conserva_su_escritura(base):
    conn, cliente = base
    _siembra(conn)
    html = cliente.get("/promociones").text
    assert 'data-modo-escritura="off"' in html
    assert 'id="promos-token"' in html
    # Amazon no aparece en la vista de MeLi.
    assert 'id="promos-amazon-form"' not in html
