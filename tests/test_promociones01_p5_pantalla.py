"""PROMOCIONES 01 P5: lector de cuentas, modelo de vista, API y pantalla.

Las pruebas de base usan la plantilla canonica de Postgres (todas las
migraciones) y el mismo camino real: `leer_cuentas_para_promos`,
`carga_promociones`, `GET /api/promos`, `GET /api/promos/simulador` y
`GET /promociones` con `TestClient`.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from app import estimacion_reader
from app.api import _conexion_lectura
from app.main import app
from app.promos.evaluacion import CuentaBase, SinCuenta
from app.promos.lectura import carga_promociones
from tests.helpers.pg import db_desde_template, pg_disponible
from tests.helpers.promos01 import corrida, cuenta, promo

AHORA = dt.datetime.now(dt.UTC).replace(microsecond=0)
HACE_2H = AHORA - dt.timedelta(hours=2)
HACE_1H = AHORA - dt.timedelta(hours=1)

pytestmark = pytest.mark.skipif(not pg_disponible(), reason="sin Postgres local")


def _sin_floats(valor):
    if isinstance(valor, float):
        return False
    if isinstance(valor, dict):
        return all(_sin_floats(v) for v in valor.values())
    if isinstance(valor, (list, tuple)):
        return all(_sin_floats(v) for v in valor)
    return True


@pytest.fixture
def base(monkeypatch):
    with db_desde_template("orbit_promos_p5", autocommit=True) as (conn, _dsn):
        app.dependency_overrides[_conexion_lectura] = lambda: conn
        try:
            yield conn, TestClient(app)
        finally:
            app.dependency_overrides.pop(_conexion_lectura, None)


def _siembra(conn) -> dict:
    run = corrida(conn, platform="meli", finished_at=HACE_2H)
    lid1 = cuenta(conn, external_id="MLM1", sku="SKU-1", observada_en=HACE_1H)
    lid2 = cuenta(
        conn,
        external_id="MLM2",
        sku="SKU-2",
        nombre="Producto caro",
        precio="1880",
        fee_var="500.0000",
        costo="200.0000",
        envio="100.0000",
        isr="30.0000",
        ret_iva="30.0000",
        observada_en=HACE_1H,
    )
    promo(
        conn,
        run_id=run,
        promo_ref="P-MELI-DEAL",
        tipo="DEAL",
        externo="MLM1",
        listing_id=lid1,
        observed_at=HACE_2H,
        limite_aceptar=AHORA + dt.timedelta(days=20),
    )
    promo(
        conn,
        run_id=run,
        promo_ref="P-MELI-DEAL",
        tipo="DEAL",
        externo="MLM2",
        listing_id=lid2,
        precio_lista="1880",
        precio_min="376.00",
        precio_max="1786",
        precio_sugerido="1692",
        observed_at=HACE_2H,
        limite_aceptar=AHORA + dt.timedelta(days=20),
    )
    promo(
        conn,
        run_id=run,
        promo_ref="LGH-MLM1",
        tipo="LIGHTNING",
        nombre="Relámpago de la tarde",
        externo="MLM1",
        listing_id=lid1,
        estado="pendiente",
        precio_promo="840.65",
        inicio=AHORA - dt.timedelta(minutes=30),
        fin=AHORA + dt.timedelta(hours=3),
        observed_at=HACE_2H,
    )
    promo(
        conn,
        run_id=run,
        promo_ref="PRICE_DISCOUNT",
        tipo="PRICE_DISCOUNT",
        nombre=None,
        externo="MLM1",
        listing_id=lid1,
        es_invitacion=False,
        observed_at=HACE_2H,
    )
    lid_amazon = cuenta(
        conn,
        platform="amazon_mx",
        external_id="B0AMZ1",
        sku="AMZ-1",
        nombre="Producto de Amazon",
        observada_en=HACE_1H,
    )
    return {"run": run, "lid1": lid1, "lid2": lid2, "lid_amazon": lid_amazon}


# ---------------------------------------------------------------------------
# Lector de cuentas
# ---------------------------------------------------------------------------


def test_lector_toma_la_ultima_fila_y_no_filtra_por_s4(base):
    conn, _cliente = base
    lid = cuenta(
        conn,
        external_id="MLM3",
        sku="SKU-3",
        precio="1000",
        formula="S3",
        observada_en=AHORA - dt.timedelta(hours=47),
    )
    # Otra foto de la misma publicacion, mas nueva y con otro precio (S4).
    cuenta(
        conn,
        external_id="MLM3",
        sku="SKU-3",
        precio="1189",
        observada_en=AHORA - dt.timedelta(hours=1),
        listing_id=lid,
        sufijo="-b",
    )
    solo_s3 = cuenta(
        conn,
        external_id="MLM4",
        sku="SKU-4",
        precio="700",
        formula="S3",
        observada_en=AHORA - dt.timedelta(hours=47),
    )
    cuentas = estimacion_reader.leer_cuentas_para_promos(conn, [lid, solo_s3], as_of=AHORA)
    assert isinstance(cuentas[lid], CuentaBase)
    assert cuentas[lid].precio == Decimal("1189")
    # Sin filtro por formula: una fila S3 sirve y trae su retencion.
    assert isinstance(cuentas[solo_s3], CuentaBase)
    assert cuentas[solo_s3].precio == Decimal("700")


def test_lector_rechaza_filas_viejas_y_estados_no_disponibles(base):
    conn, _cliente = base
    vieja = cuenta(
        conn,
        external_id="MLM5",
        sku="SKU-5",
        observada_en=AHORA - dt.timedelta(hours=49),
    )
    no_disponible = cuenta(
        conn,
        external_id="MLM6",
        sku="SKU-6",
        observada_en=AHORA - dt.timedelta(hours=1),
        estado="desactualizada",
    )
    cuentas = estimacion_reader.leer_cuentas_para_promos(conn, [vieja, no_disponible], as_of=AHORA)
    assert isinstance(cuentas[vieja], SinCuenta)
    assert cuentas[vieja].vencida is True
    assert isinstance(cuentas[no_disponible], SinCuenta)
    assert cuentas[no_disponible].estado == "desactualizada"


# ---------------------------------------------------------------------------
# Modelo de vista
# ---------------------------------------------------------------------------


def test_carga_promociones_agrupa_invitaciones_y_corriendo(base):
    conn, _cliente = base
    semilla = _siembra(conn)
    datos = carga_promociones(conn, "meli", ahora=AHORA)
    assert [g["promo_ref"] for g in datos["invitaciones"]] == ["P-MELI-DEAL"]
    grupo = datos["invitaciones"][0]
    assert grupo["nombre"] == "Descuentos Navideños"
    assert {f["producto"]["externo"] for f in grupo["ofertas"]} == {"MLM1", "MLM2"}
    assert grupo["paga"] == "vendedor"
    primera = next(f for f in grupo["ofertas"] if f["producto"]["externo"] == "MLM1")
    assert primera["evaluacion_sugerido"]["veredicto"] == "te_cuesta_mucho"
    assert primera["evaluacion_minimo"]["veredicto"] == "te_cuesta_poco"
    # La caja «descuento minimo» usa `max_discounted_price` (5 %): 1129.54.
    # `min_discounted_price` (470.84, 60 %) NO es el precio que se evalua ahi.
    assert Decimal(primera["precio_minimo"]) == Decimal("1129.54")
    assert Decimal(primera["evaluacion_minimo"]["precio"]) == Decimal("1129.54")
    segunda = next(f for f in grupo["ofertas"] if f["producto"]["externo"] == "MLM2")
    assert Decimal(segunda["precio_minimo"]) == Decimal("1786")
    # Corriendo incluye el pending de MeLi (P2 #5 del relevo).
    assert [c["estado"] for c in datos["corriendo"]] == ["pendiente"]
    assert datos["corriendo"][0]["tipo"] == "LIGHTNING"
    assert datos["leido"]["horas"] == 2
    assert datos["leido"]["aviso"] is False
    assert {p["listing_id"] for p in datos["productos"]} == {semilla["lid1"], semilla["lid2"]}


def test_caja_de_descuento_minimo_usa_max_discounted_price(base):
    """`max_discounted_price` es el precio del descuento MINIMO (5 %).

    MeLi entrega `min_discounted_price` (el mas bajo, 60-80 % de descuento) y
    `max_discounted_price` (el mas alto, 5 %). La caja del diseno evalua el 5 %,
    como el bloque «precio descuento minimo» de `prototipo.py`.
    """
    conn, _cliente = base
    _siembra(conn)
    datos = carga_promociones(conn, "meli", ahora=AHORA)
    fila = next(
        f
        for grupo in datos["invitaciones"]
        for f in grupo["ofertas"]
        if f["producto"]["externo"] == "MLM1"
    )
    assert Decimal(fila["precio_minimo"]) == Decimal("1129.54")
    assert Decimal(fila["evaluacion_minimo"]["precio"]) == Decimal("1129.54")
    assert fila["evaluacion_minimo"]["veredicto"] == "te_cuesta_poco"
    assert Decimal(fila["precio_minimo"]) != Decimal("470.84")


def test_pierdes_dinero_no_imprime_none(base):
    """Con «Pierdes dinero» no hay venta extra: la frase de venta no se pinta."""
    conn, cliente = base
    run = corrida(conn, platform="meli", finished_at=HACE_2H)
    lid = cuenta(
        conn,
        external_id="MLM9",
        sku="SKU-9",
        precio="1000",
        fee_var="400.0000",
        costo="200.0000",
        envio="150.0000",
        isr="50.0000",
        ret_iva="50.0000",
        observada_en=HACE_1H,
    )
    promo(
        conn,
        run_id=run,
        promo_ref="P-PIERDE",
        tipo="DEAL",
        externo="MLM9",
        listing_id=lid,
        precio_lista="1000",
        precio_min="500",
        precio_max="950",
        precio_sugerido="400",
        observed_at=HACE_2H,
    )
    html = cliente.get("/promociones").text
    assert "Pierdes dinero" in html
    assert "Con la promoción pierdes dinero en cada pieza." in html
    assert "Necesitas vender None" not in html
    assert "Necesitas vender —" not in html


def test_aviso_arriba_pasadas_36_horas(base):
    conn, _cliente = base
    _siembra(conn)
    datos = carga_promociones(conn, "meli", ahora=AHORA + dt.timedelta(hours=35))
    assert datos["leido"]["horas"] == 37
    assert datos["leido"]["aviso"] is True


def test_plataforma_vacia_sin_lectura(base):
    conn, _cliente = base
    datos = carga_promociones(conn, "amazon_us", ahora=AHORA)
    assert datos["invitaciones"] == []
    assert datos["corriendo"] == []
    assert datos["leido"]["sin_lectura"] is True


# ---------------------------------------------------------------------------
# API de solo lectura
# ---------------------------------------------------------------------------


def test_api_promos_sin_floats_y_con_el_mismo_conteo(base):
    conn, cliente = base
    semilla = _siembra(conn)
    respuesta = cliente.get("/api/promos?plataforma=meli")
    assert respuesta.status_code == 200, respuesta.text
    cuerpo = respuesta.json()
    assert _sin_floats(cuerpo)
    assert cuerpo["invitaciones"][0]["ofertas"][0]["evaluacion_sugerido"]["ganancia_hoy"]
    assert isinstance(
        cuerpo["invitaciones"][0]["ofertas"][0]["evaluacion_sugerido"]["ganancia_hoy"], str
    )
    assert cuerpo["plataforma"] == "meli"
    assert len(cuerpo["productos"]) == 2
    assert cliente.get("/api/promos?plataforma=ebay").status_code == 422
    assert semilla["lid1"]


def test_simulador_recalcula_sin_guardar(base):
    conn, cliente = base
    semilla = _siembra(conn)
    antes = conn.execute("SELECT count(*) FROM promo_observacion").fetchone()[0]
    escenarios_antes = conn.execute("SELECT count(*) FROM estimacion_escenario").fetchone()[0]

    respuesta = cliente.get(
        "/api/promos/simulador",
        params={"plataforma": "meli", "listing_id": semilla["lid1"], "descuento_pct": "10"},
    )
    assert respuesta.status_code == 200, respuesta.text
    cuerpo = respuesta.json()
    assert _sin_floats(cuerpo)
    assert cuerpo["precio"] == "1070.10"
    assert cuerpo["evaluacion"]["veredicto"] in (
        "te_cuesta_poco",
        "te_cuesta_mucho",
        "pierdes_dinero",
    )

    otro = cliente.get(
        "/api/promos/simulador",
        params={"plataforma": "meli", "listing_id": semilla["lid1"], "descuento_pct": "30"},
    ).json()
    assert otro["evaluacion"]["venta_extra"] != cuerpo["evaluacion"]["venta_extra"]

    assert conn.execute("SELECT count(*) FROM promo_observacion").fetchone()[0] == antes
    assert (
        conn.execute("SELECT count(*) FROM estimacion_escenario").fetchone()[0] == escenarios_antes
    )


def test_simulador_valida_parametros(base):
    conn, cliente = base
    semilla = _siembra(conn)
    base_params = {"plataforma": "meli", "listing_id": semilla["lid1"]}
    assert (
        cliente.get(
            "/api/promos/simulador", params={**base_params, "descuento_pct": "0"}
        ).status_code
        == 422
    )
    assert (
        cliente.get(
            "/api/promos/simulador", params={**base_params, "descuento_pct": "100"}
        ).status_code
        == 422
    )


def test_simulador_amazon_cobra_el_cargo_del_cupon(base):
    conn, cliente = base
    lid = cuenta(
        conn, platform="amazon_mx", external_id="B0AMZ1", sku="AMZ-1", observada_en=HACE_1H
    )
    sin_cargo = cliente.get(
        "/api/promos/simulador",
        params={
            "plataforma": "amazon_mx",
            "listing_id": lid,
            "descuento_pct": "20",
        },
    ).json()
    con_cargo = cliente.get(
        "/api/promos/simulador",
        params={
            "plataforma": "amazon_mx",
            "listing_id": lid,
            "descuento_pct": "20",
            "cargo": "15",
        },
    ).json()
    assert con_cargo["evaluacion"]["cargo"] == "15"
    assert Decimal(con_cargo["evaluacion"]["ganancia_promo"]) == (
        Decimal(sin_cargo["evaluacion"]["ganancia_promo"]) - Decimal("15")
    )


# ---------------------------------------------------------------------------
# Pantalla
# ---------------------------------------------------------------------------


def test_pantalla_promociones_muestra_invitaciones_y_simulador(base):
    conn, cliente = base
    _siembra(conn)
    respuesta = cliente.get("/promociones")
    assert respuesta.status_code == 200, respuesta.text
    html = respuesta.text
    assert 'data-pantalla="promociones"' in html
    assert 'data-promocion="P-MELI-DEAL"' in html
    assert 'data-ofertas="2"' in html
    assert "Te cuesta mucho" in html
    assert "Te cuesta poco" in html
    assert "Con el descuento mínimo que acepta ($1,129.54)" in html
    # El precio mas bajo (470.84) NO se usa como cuenta; solo aparece como el
    # `min` del input de Aplicar que agrega P6.
    assert 'min="470.84"' in html
    assert html.count("470.84") == 1
    assert "Corriendo ahora" in html
    assert "Aceptada, por empezar" in html
    assert 'id="promos-simulador"' in html
    assert 'id="sim-producto"' in html
    assert 'id="sim-cargo"' not in html  # el cargo del cupon es solo de Amazon
    assert "Leído hace 2 hora" in html
    assert "/static/js/promociones.js" in html
    assert 'href="/promociones?plataforma=meli"' in html
    assert 'href="/promociones?plataforma=amazon_us"' in html
    assert "La cuenta no incluye el gasto en anuncios" in html
    assert "promos-supuesto" not in html
    # La CSP prohibe el JS en linea: todo <script> lleva src o es el JSON inerte.
    import re

    sueltos = re.findall(r"<script(?![^>]*(?:src=|type=\"application/json\"))", html)
    assert sueltos == []


def test_pantalla_amazon_tiene_el_cargo_del_cupon_e_invitaciones_vacias(base):
    conn, cliente = base
    _siembra(conn)
    html = cliente.get("/promociones?plataforma=amazon_mx").text
    assert 'data-pantalla="promociones"' in html
    assert 'id="sim-cargo"' in html
    assert "Hoy no hay invitaciones abiertas en Amazon MX" in html
    assert "Todavía no hay una lectura de promociones de Amazon MX" in html


def test_pantalla_vocabulario_invalido_es_422(base):
    _conn, cliente = base
    assert cliente.get("/promociones?plataforma=ebay").status_code == 422
