"""PROMOCIONES 01 P6: botones de escritura en la pantalla /promociones.

Con el modo `off` (clave ausente) "Aplicar" sale deshabilitado con el motivo
"modo apagado" y "Salir" habilitado; con `live`, "Aplicar" se habilita dentro
del rango de la invitacion. Amazon estrena su propia escritura en P7. La CSP no
permite JS en linea.
"""

from __future__ import annotations

import datetime as dt
import re

import pytest
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from app.api import _conexion_lectura
from app.main import app
from tests.helpers.pg import db_desde_template, pg_disponible
from tests.helpers.promos01 import corrida, cuenta, promo

pytestmark = pytest.mark.skipif(not pg_disponible(), reason="sin Postgres local")

AHORA = dt.datetime.now(dt.UTC).replace(microsecond=0)
HACE_1H = AHORA - dt.timedelta(hours=1)
HACE_2H = AHORA - dt.timedelta(hours=2)


@pytest.fixture
def base(monkeypatch):
    with db_desde_template("orbit_promos_p6_ui", autocommit=True) as (conn, _dsn):
        app.dependency_overrides[_conexion_lectura] = lambda: conn
        try:
            yield conn, TestClient(app)
        finally:
            app.dependency_overrides.pop(_conexion_lectura, None)


def _siembra(conn) -> None:
    run = corrida(conn, platform="meli", finished_at=HACE_2H)
    lid = cuenta(conn, external_id="MLM1", sku="SKU-1", observada_en=HACE_1H)
    promo(
        conn,
        run_id=run,
        promo_ref="P-MELI-DEAL",
        tipo="DEAL",
        externo="MLM1",
        listing_id=lid,
        observed_at=HACE_2H,
        precio_lista="1189",
        precio_min="470.84",
        precio_max="1129.54",
        precio_sugerido="980.00",
        limite_aceptar=AHORA + dt.timedelta(days=20),
    )
    promo(
        conn,
        run_id=run,
        promo_ref="LGH-MLM1",
        tipo="LIGHTNING",
        nombre="Relámpago de la tarde",
        externo="MLM1",
        listing_id=lid,
        estado="pendiente",
        precio_promo="840.65",
        inicio=AHORA - dt.timedelta(minutes=30),
        fin=AHORA + dt.timedelta(hours=3),
        observed_at=HACE_2H,
    )
    # PROMOCIONES 02 A2: solo DEAL pinta «Salir»; esta oferta activa es DEAL.
    promo(
        conn,
        run_id=run,
        promo_ref="P-MELI-DEAL-ACTIVA",
        tipo="DEAL",
        nombre="Oferta del día en curso",
        externo="MLM1",
        listing_id=lid,
        estado="activa",
        precio_promo="900.00",
        inicio=AHORA - dt.timedelta(hours=1),
        fin=AHORA + dt.timedelta(hours=3),
        observed_at=HACE_2H,
    )


def _boton(html: str, atributo: str) -> str:
    hallado = re.search(rf"<button[^>]*{atributo}[^>]*>", html)
    assert hallado is not None, f"no se encontro el boton {atributo}"
    return hallado.group(0)


def test_off_deshabilita_aplicar_con_motivo_y_deja_salir(base):
    conn, cliente = base
    _siembra(conn)
    html = cliente.get("/promociones").text
    assert 'data-modo-escritura="off"' in html
    assert 'id="promos-modo-apagado"' in html
    assert "Modo apagado" in html
    assert "disabled" in _boton(html, "data-accion-aplicar")
    assert 'aria-describedby="promos-modo-apagado"' in _boton(html, "data-accion-aplicar")
    assert "disabled" not in _boton(html, "data-accion-salir")
    assert 'id="promos-token"' in html
    # Sin JS en linea: todo <script> lleva src o es el JSON inerte.
    sueltos = re.findall(r"<script(?![^>]*(?:src=|type=\"application/json\"))", html)
    assert sueltos == []


def test_live_habilita_aplicar_dentro_del_rango(base):
    conn, cliente = base
    _siembra(conn)
    conn.execute(
        "INSERT INTO config_version (label, settings) VALUES ('P6 live', %s)",
        (Jsonb({"promos_escritura": {"meli": "live"}}),),
    )
    html = cliente.get("/promociones").text
    assert 'data-modo-escritura="live"' in html
    assert 'id="promos-modo-encendido"' in html
    assert "Modo encendido" in html
    assert "disabled" not in _boton(html, "data-accion-aplicar")
    assert 'min="470.84"' in html
    assert 'max="1129.54"' in html
    assert 'value="980"' in html
    # Salir sigue disponible en live.
    assert "disabled" not in _boton(html, "data-accion-salir")


def test_amazon_estrena_su_escritura_en_p7(base):
    """P7 abrio la escritura de Amazon: la vista ya trae su seccion y su token.

    La prueba de P6 queda como candado de que la seccion de Amazon es la suya
    (formulario de precio rebajado), no la de MeLi.
    """
    conn, cliente = base
    _siembra(conn)
    conn.execute(
        "INSERT INTO config_version (label, settings) VALUES ('P6 live', %s)",
        (Jsonb({"promos_escritura": {"meli": "live", "amazon_mx": "live"}}),),
    )
    html = cliente.get("/promociones?plataforma=amazon_mx").text
    assert 'data-modo-escritura="live"' in html
    assert 'id="promos-amazon-form"' in html
    assert 'id="promos-token"' in html
    assert "data-accion-aplicar" in html
    assert "data-accion-salir" in html
