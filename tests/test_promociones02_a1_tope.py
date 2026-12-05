"""PROMOCIONES 02 A1: tope de descuento y precio de referencia.

Entradas reales: `crea_aceptar` (MeLi) y `crea_aceptar_amazon`, mas la funcion
pura `valida_tope` y `carga_promociones` (la pantalla usa la misma referencia).
Regla 9: todas fallan contra 44cb3d5b (no existian) y pasan con el cambio.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

import pytest

from app.promos import acciones, acciones_amazon
from app.promos.lectura import carga_promociones
from app.promos.modelo import PrecioFueraDelTope, valida_tope
from app.promos.referencia import SinReferencia
from tests.helpers.pg import db_desde_template, pg_disponible
from tests.helpers.promos01 import corrida, cuenta, promo

pytestmark = pytest.mark.skipif(not pg_disponible(), reason="sin Postgres local")

AHORA = dt.datetime.now(dt.UTC).replace(microsecond=0)
PROMO = "P-TOPE"
ITEM = "MLM1"


@pytest.fixture
def base():
    with db_desde_template("orbit_promos02_a1", autocommit=True) as (conn, _dsn):
        yield conn


def _config(conn, modo: str | None) -> None:
    from psycopg.types.json import Jsonb

    settings = {} if modo is None else {"promos_escritura": {"meli": modo}}
    conn.execute(
        "INSERT INTO config_version (label, settings) VALUES ('A1 fixture', %s)",
        (Jsonb(settings),),
    )


def _oferta(conn, tipo: str = "DEAL", externo: str = ITEM) -> None:
    run = corrida(conn, platform="meli", finished_at=AHORA)
    promo(
        conn,
        run_id=run,
        promo_ref=PROMO,
        tipo=tipo,
        externo=externo,
        precio_min="50",
        precio_max="1000",
        observed_at=AHORA,
    )


def _referencia(
    conn,
    *,
    item: str = ITEM,
    precio: str | None = "100",
    moneda: str | None = "MXN",
    estado: str | None = "ninguno",
    original: str | None = None,
    observed_at: dt.datetime = AHORA,
) -> None:
    conn.execute(
        "INSERT INTO meli_publicacion_observation"
        " (item_id, metric_date, observed_at, estado, precio, moneda,"
        "  precio_original, precio_original_estado)"
        " VALUES (%s, %s, %s, 'active', %s, %s, %s, %s)"
        " ON CONFLICT (item_id, observed_at) DO NOTHING",
        (item, observed_at.date(), observed_at, precio, moneda, original, estado),
    )


def _aceptar(conn, precio: Decimal, externo: str = ITEM) -> int:
    return acciones.crea_aceptar(
        conn,
        actor="prueba",
        plataforma="meli",
        promo_ref=PROMO,
        clave_oferta="",
        externo=externo,
        precio=precio,
        ahora=AHORA,
    )


def _lista_amazon(conn, *, our_price: str | None = "100", moneda: str | None = "MXN") -> None:
    conn.execute(
        "INSERT INTO spapi_listing_estado_observation"
        " (seller_sku, asin, platform, status, product_type, last_updated_date,"
        "  api_version, observed_at, ingest_run_id, our_price, our_price_currency,"
        "  descuentos, descuento_estado)"
        " VALUES ('SKU-1', 'B0TEST', 'amazon_mx', 'BUYABLE', 'STORAGE_BOX', NULL,"
        "         '2021-08-01', %s, NULL, %s, %s, NULL, 'ninguno')",
        (AHORA, our_price, moneda),
    )


def _config_amazon(conn) -> None:
    from psycopg.types.json import Jsonb

    conn.execute(
        "INSERT INTO config_version (label, settings) VALUES ('A1 amazon', %s)",
        (Jsonb({"promos_escritura": {"amazon_mx": "live"}}),),
    )


def _aceptar_amazon(conn, precio: Decimal) -> int:
    return acciones_amazon.crea_aceptar_amazon(
        conn,
        actor="prueba",
        plataforma="amazon_mx",
        externo="SKU-1",
        precio=precio,
        inicio=AHORA + dt.timedelta(days=1),
        fin=AHORA + dt.timedelta(days=2),
        ahora=AHORA,
    )


def test_valida_tope_en_el_limite_acepta():
    valida_tope(Decimal("70"), Decimal("100"), "MXN", "MXN")


def test_valida_tope_por_encima_del_30_rechaza():
    with pytest.raises(PrecioFueraDelTope, match="30 %"):
        valida_tope(Decimal("69.99"), Decimal("100"), "MXN", "MXN")


def test_valida_tope_precio_igual_a_la_referencia_rechaza():
    with pytest.raises(PrecioFueraDelTope, match="no es un descuento"):
        valida_tope(Decimal("100"), Decimal("100"), "MXN", "MXN")


def test_valida_tope_por_debajo_de_la_referencia_acepta():
    valida_tope(Decimal("99"), Decimal("100"), "MXN", "MXN")


def test_valida_tope_moneda_distinta_rechaza():
    with pytest.raises(PrecioFueraDelTope, match="moneda|referencia esta en"):
        valida_tope(Decimal("70"), Decimal("100"), "MXN", "USD")


def test_tope_meli_en_el_limite_inserta(base):
    conn = base
    _config(conn, "live")
    _oferta(conn)
    _referencia(conn)
    accion_id = _aceptar(conn, Decimal("70"))
    fila = conn.execute("SELECT count(*) FROM promo_accion WHERE id = %s", (accion_id,)).fetchone()
    assert fila[0] == 1


def test_tope_meli_por_encima_rechaza_sin_insertar(base):
    conn = base
    _config(conn, "live")
    _oferta(conn)
    _referencia(conn)
    with pytest.raises(acciones.PrecioFueraDeRango, match="30 %"):
        _aceptar(conn, Decimal("69.99"))
    assert conn.execute("SELECT count(*) FROM promo_accion").fetchone()[0] == 0


def test_tope_meli_sin_referencia_rechaza(base):
    conn = base
    _config(conn, "live")
    _oferta(conn)
    with pytest.raises(SinReferencia):
        _aceptar(conn, Decimal("70"))
    assert conn.execute("SELECT count(*) FROM promo_accion").fetchone()[0] == 0


def test_tope_meli_ilegible_rechaza(base):
    conn = base
    _config(conn, "live")
    _oferta(conn)
    _referencia(conn, precio="100", estado="ilegible")
    with pytest.raises(SinReferencia):
        _aceptar(conn, Decimal("70"))


def test_tope_meli_usa_precio_original_con_original(base):
    conn = base
    _config(conn, "live")
    _oferta(conn)
    # El precio rebajado (60) es mas bajo que 70 % de la referencia original
    # (100): el tope se mide contra 100, no contra 60.
    _referencia(conn, precio="60", estado="con_original", original="100")
    _aceptar(conn, Decimal("70"))


def test_tope_meli_moneda_distinta_rechaza(base):
    conn = base
    _config(conn, "live")
    _oferta(conn)
    _referencia(conn, moneda="USD")
    with pytest.raises(acciones.PrecioFueraDeRango, match="moneda|referencia esta en"):
        _aceptar(conn, Decimal("70"))


def test_tope_amazon_en_el_limite_inserta(base):
    conn = base
    _config_amazon(conn)
    _lista_amazon(conn)
    accion_id = _aceptar_amazon(conn, Decimal("70"))
    fila = conn.execute("SELECT count(*) FROM promo_accion WHERE id = %s", (accion_id,)).fetchone()
    assert fila[0] == 1


def test_tope_amazon_por_encima_rechaza(base):
    conn = base
    _config_amazon(conn)
    _lista_amazon(conn)
    with pytest.raises(acciones.PrecioFueraDeRango, match="30 %"):
        _aceptar_amazon(conn, Decimal("69.99"))
    assert conn.execute("SELECT count(*) FROM promo_accion").fetchone()[0] == 0


def test_tope_amazon_sin_our_price_rechaza(base):
    conn = base
    _config_amazon(conn)
    _lista_amazon(conn, our_price=None, moneda=None)
    with pytest.raises(SinReferencia):
        _aceptar_amazon(conn, Decimal("70"))


def test_lectura_usa_la_misma_referencia_que_el_servidor(base):
    conn = base
    _config(conn, "live")
    run = corrida(conn, platform="meli", finished_at=AHORA)
    lid = cuenta(conn, external_id=ITEM, sku="SKU-1", observada_en=AHORA, precio="100")
    promo(
        conn,
        run_id=run,
        promo_ref=PROMO,
        tipo="DEAL",
        externo=ITEM,
        listing_id=lid,
        observed_at=AHORA,
    )
    datos = carga_promociones(conn, "meli", ahora=AHORA)
    fila = datos["invitaciones"][0]["ofertas"][0]
    assert fila["precio_referencia"] == "100.0000"
    assert fila["se_puede_aplicar"] is True
