"""PROMOCIONES 01 P7: cierre por observacion del precio rebajado de Amazon.

Entrada real: `ingesta_promos(conn, "amazon_mx", cliente=...)`, que proyecta las
ventanas de `spapi_listing_estado_observation` a `promo_observacion` y despues
cierra la ultima accion efectiva de cada SKU (`cerrar_acciones_amazon_por_observacion`).
Cubre: ventana pedida vista como `pendiente` -> `observada_activa`, salida sin
descuento -> `observada_no_activa`, huerfana de mas de 5 minutos cerrada por la
lectura, y durabilidad con `autocommit=False` leida desde OTRA conexion.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

import httpx
import psycopg
import pytest
from psycopg.types.json import Json

from app.promos.amazon import ingesta_promos
from tests.helpers.pg import db_desde_template, pg_disponible
from tests.helpers.promos01 import cuenta

pytestmark = pytest.mark.skipif(not pg_disponible(), reason="sin Postgres local")

AHORA = dt.datetime.now(dt.UTC).replace(microsecond=0)
SKU = "9C-IXLT-VNZQ"
ASIN = "B0D89WBJCX"
PLATAFORMA = "amazon_mx"
INICIO = AHORA + dt.timedelta(hours=1)
FIN = INICIO + dt.timedelta(days=1)
PRECIO = Decimal("767.90")


class _ClienteVacio:
    """Promotions API sin promociones; la foto sale de Listings."""

    def get(self, path, params=None, limitador=None):
        return httpx.Response(200, json={"promotions": [], "totalResults": 0})


def _lista(conn, *, observed_at: dt.datetime = AHORA, descuentos: list | None = None) -> None:
    estado = "vigente_o_futuro" if descuentos else "ninguno"
    conn.execute(
        "INSERT INTO spapi_listing_estado_observation"
        " (seller_sku, asin, platform, status, product_type, last_updated_date,"
        "  api_version, observed_at, ingest_run_id, our_price, our_price_currency,"
        "  descuentos, descuento_estado)"
        " VALUES (%s, %s, %s, 'BUYABLE', 'STORAGE_BOX', NULL, '2021-08-01', %s,"
        "         NULL, %s, 'MXN', %s, %s)",
        (
            SKU,
            ASIN,
            PLATAFORMA,
            observed_at,
            Decimal("768.90"),
            Json(descuentos) if descuentos is not None else None,
            estado,
        ),
    )


def _ventana() -> list[dict]:
    return [
        {
            "currency": "MXN",
            "value_with_tax": "767.90",
            "start_at": INICIO.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "end_at": FIN.strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
    ]


def _accion(
    conn,
    *,
    accion: str = "aceptar",
    estado: str = "aceptada",
    precio: str | None = "767.90",
    ventana_inicio: dt.datetime | None = INICIO,
    ventana_fin: dt.datetime | None = FIN,
    creada_en: dt.datetime | None = None,
    sellada_en: dt.datetime | None = None,
) -> int:
    fila = conn.execute(
        "INSERT INTO promo_accion"
        " (platform, promo_ref, clave_oferta, externo, accion, estado, modo,"
        "  precio_pedido, precio_pedido_currency, ventana_inicio, ventana_fin, creada_en)"
        " VALUES (%s, 'discounted_price', '', %s, %s, 'pendiente', 'live', %s, %s, %s, %s, %s)"
        " RETURNING id",
        (
            PLATAFORMA,
            SKU,
            accion,
            Decimal(precio) if precio is not None else None,
            "MXN" if precio is not None else None,
            ventana_inicio,
            ventana_fin,
            creada_en or sellada_en or AHORA,
        ),
    ).fetchone()
    pid = int(fila[0])
    if estado != "pendiente":
        assert sellada_en is not None
        conn.execute(
            "UPDATE promo_accion SET estado = %s, acuse = '{}'::jsonb, sellada_en = %s"
            " WHERE id = %s",
            (estado, sellada_en, pid),
        )
    return pid


def _estado(conn, accion_id: int) -> str:
    return conn.execute("SELECT estado FROM promo_accion WHERE id = %s", (accion_id,)).fetchone()[0]


@pytest.fixture
def base():
    with db_desde_template("orbit_promos_p7_cie", autocommit=True) as (conn, _dsn):
        cuenta(
            conn,
            platform=PLATAFORMA,
            external_id=ASIN,
            sku=SKU,
            observada_en=AHORA,
            precio="768.90",
        )
        yield conn


def test_ventana_pedida_vista_queda_observada_activa(base):
    conn = base
    ahora_real = conn.execute("SELECT now()").fetchone()[0]
    pid = _accion(
        conn,
        sellada_en=ahora_real - dt.timedelta(minutes=10),
        creada_en=ahora_real - dt.timedelta(minutes=10),
    )
    _lista(conn, descuentos=_ventana())
    resultado = ingesta_promos(conn, PLATAFORMA, cliente=_ClienteVacio(), ahora=AHORA)
    assert resultado.ok is True, resultado.skip_reason
    assert _estado(conn, pid) == "observada_activa"


def test_salida_sin_descuento_queda_observada_no_activa(base):
    conn = base
    ahora_real = conn.execute("SELECT now()").fetchone()[0]
    pid = _accion(
        conn,
        accion="salir",
        precio=None,
        ventana_inicio=None,
        ventana_fin=None,
        sellada_en=ahora_real - dt.timedelta(minutes=10),
        creada_en=ahora_real - dt.timedelta(minutes=10),
    )
    _lista(conn)
    resultado = ingesta_promos(conn, PLATAFORMA, cliente=_ClienteVacio(), ahora=AHORA)
    assert resultado.ok is True, resultado.skip_reason
    assert _estado(conn, pid) == "observada_no_activa"


def test_huerfana_pendiente_la_cierra_la_lectura(base):
    conn = base
    ahora_real = conn.execute("SELECT now()").fetchone()[0]
    pid = _accion(
        conn,
        estado="pendiente",
        creada_en=ahora_real - dt.timedelta(minutes=6),
    )
    _lista(conn)
    resultado = ingesta_promos(conn, PLATAFORMA, cliente=_ClienteVacio(), ahora=AHORA)
    assert resultado.ok is True, resultado.skip_reason
    assert _estado(conn, pid) == "terminada_sin_observar"


def test_listings_leido_antes_del_sello_no_juzga_el_aceptar(base):
    """La foto de Listings anterior al sello no prueba nada: sigue `aceptada`.

    Es el caso del Aplicar pulsado entre las 05:00 y las 06:03 UTC (o de un
    GET de Listings que fallo en la pasada siguiente): la corrida arranca mas
    de 2 minutos despues del sello, pero la foto del SKU es anterior. Cerrarla
    `observada_no_activa` seria terminal y falso.
    """
    conn = base
    ahora_real = conn.execute("SELECT now()").fetchone()[0]
    pid = _accion(
        conn,
        sellada_en=ahora_real - dt.timedelta(minutes=10),
        creada_en=ahora_real - dt.timedelta(minutes=10),
    )
    _lista(conn, observed_at=AHORA - dt.timedelta(minutes=30))
    resultado = ingesta_promos(conn, PLATAFORMA, cliente=_ClienteVacio(), ahora=AHORA)
    assert resultado.ok is True, resultado.skip_reason
    assert _estado(conn, pid) == "aceptada"


def test_listings_leido_antes_del_sello_no_juzga_el_salir(base):
    """Simetrico para Salir: una foto previa no lo marca `observada_activa`."""
    conn = base
    ahora_real = conn.execute("SELECT now()").fetchone()[0]
    pid = _accion(
        conn,
        accion="salir",
        precio=None,
        ventana_inicio=None,
        ventana_fin=None,
        sellada_en=ahora_real - dt.timedelta(minutes=10),
        creada_en=ahora_real - dt.timedelta(minutes=10),
    )
    _lista(conn, observed_at=AHORA - dt.timedelta(minutes=30))
    resultado = ingesta_promos(conn, PLATAFORMA, cliente=_ClienteVacio(), ahora=AHORA)
    assert resultado.ok is True, resultado.skip_reason
    assert _estado(conn, pid) == "aceptada"


def test_ingesta_promos_cierra_durable_sin_autocommit():
    with db_desde_template("orbit_promos_p7_cie_durable", autocommit=False) as (conn, dsn):
        observador = psycopg.connect(dsn, autocommit=True)
        try:
            cuenta(
                conn,
                platform=PLATAFORMA,
                external_id=ASIN,
                sku=SKU,
                observada_en=AHORA,
                precio="768.90",
            )
            ahora_real = observador.execute("SELECT now()").fetchone()[0]
            pid = _accion(
                conn,
                sellada_en=ahora_real - dt.timedelta(minutes=10),
                creada_en=ahora_real - dt.timedelta(minutes=10),
            )
            _lista(conn, descuentos=_ventana())
            conn.commit()
            resultado = ingesta_promos(conn, PLATAFORMA, cliente=_ClienteVacio(), ahora=AHORA)
            assert resultado.ok is True, resultado.skip_reason
            estado = observador.execute(
                "SELECT estado FROM promo_accion WHERE id = %s", (pid,)
            ).fetchone()[0]
            assert estado == "observada_activa"
        finally:
            observador.close()
