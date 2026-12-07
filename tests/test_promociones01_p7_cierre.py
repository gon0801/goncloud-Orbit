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

SKU = "9C-IXLT-VNZQ"
ASIN = "B0D89WBJCX"
PLATAFORMA = "amazon_mx"
PRECIO = Decimal("767.90")


def _ahora(conn) -> dt.datetime:
    """Reloj de la BD al ejecutar la prueba, nunca el de la importacion.

    pytest importa todos los modulos al recolectar; en una suite larga un
    `AHORA` congelado queda antes del sello que la prueba pone con `now()` y
    la foto de Listings "previa" hace que el cierre no juzgue la accion.
    """
    return conn.execute("SELECT now()").fetchone()[0].astimezone(dt.UTC).replace(microsecond=0)


def _ventana(ahora: dt.datetime) -> list[dict]:
    inicio = ahora + dt.timedelta(hours=1)
    fin = inicio + dt.timedelta(days=1)
    return [
        {
            "currency": "MXN",
            "value_with_tax": "767.90",
            "start_at": inicio.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "end_at": fin.strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
    ]


class _ClienteVacio:
    """Promotions API sin promociones; la foto sale de Listings."""

    def get(self, path, params=None, limitador=None):
        return httpx.Response(200, json={"promotions": [], "totalResults": 0})


def _lista(conn, *, observed_at: dt.datetime | None = None, descuentos: list | None = None) -> None:
    observed_at = observed_at or _ahora(conn)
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


def _accion(
    conn,
    *,
    ahora: dt.datetime,
    accion: str = "aceptar",
    estado: str = "aceptada",
    precio: str | None = "767.90",
    ventana_inicio: dt.datetime | None = None,
    ventana_fin: dt.datetime | None = None,
    creada_en: dt.datetime | None = None,
    sellada_en: dt.datetime | None = None,
) -> int:
    if accion == "aceptar":
        ventana_inicio = ventana_inicio or ahora + dt.timedelta(hours=1)
        ventana_fin = ventana_fin or ventana_inicio + dt.timedelta(days=1)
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
            creada_en or sellada_en or ahora,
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
            observada_en=_ahora(conn),
            precio="768.90",
        )
        yield conn


def test_ventana_pedida_vista_queda_observada_activa(base):
    conn = base
    ahora = _ahora(conn)
    pid = _accion(
        conn,
        ahora=ahora,
        sellada_en=ahora - dt.timedelta(minutes=10),
        creada_en=ahora - dt.timedelta(minutes=10),
    )
    _lista(conn, descuentos=_ventana(ahora))
    resultado = ingesta_promos(conn, PLATAFORMA, cliente=_ClienteVacio(), ahora=ahora)
    assert resultado.ok is True, resultado.skip_reason
    assert _estado(conn, pid) == "observada_activa"


def test_salida_sin_descuento_queda_observada_no_activa(base):
    conn = base
    ahora = _ahora(conn)
    pid = _accion(
        conn,
        ahora=ahora,
        accion="salir",
        precio=None,
        ventana_inicio=None,
        ventana_fin=None,
        sellada_en=ahora - dt.timedelta(minutes=10),
        creada_en=ahora - dt.timedelta(minutes=10),
    )
    _lista(conn)
    resultado = ingesta_promos(conn, PLATAFORMA, cliente=_ClienteVacio(), ahora=ahora)
    assert resultado.ok is True, resultado.skip_reason
    assert _estado(conn, pid) == "observada_no_activa"


def test_huerfana_pendiente_la_cierra_la_lectura(base):
    conn = base
    ahora = _ahora(conn)
    pid = _accion(
        conn,
        ahora=ahora,
        estado="pendiente",
        creada_en=ahora - dt.timedelta(minutes=6),
    )
    _lista(conn)
    resultado = ingesta_promos(conn, PLATAFORMA, cliente=_ClienteVacio(), ahora=ahora)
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
    ahora = _ahora(conn)
    pid = _accion(
        conn,
        ahora=ahora,
        sellada_en=ahora - dt.timedelta(minutes=10),
        creada_en=ahora - dt.timedelta(minutes=10),
    )
    _lista(conn, observed_at=ahora - dt.timedelta(minutes=30))
    resultado = ingesta_promos(conn, PLATAFORMA, cliente=_ClienteVacio(), ahora=ahora)
    assert resultado.ok is True, resultado.skip_reason
    assert _estado(conn, pid) == "aceptada"


def test_listings_leido_antes_del_sello_no_juzga_el_salir(base):
    """Simetrico para Salir: una foto previa no lo marca `observada_activa`."""
    conn = base
    ahora = _ahora(conn)
    pid = _accion(
        conn,
        ahora=ahora,
        accion="salir",
        precio=None,
        ventana_inicio=None,
        ventana_fin=None,
        sellada_en=ahora - dt.timedelta(minutes=10),
        creada_en=ahora - dt.timedelta(minutes=10),
    )
    _lista(conn, observed_at=ahora - dt.timedelta(minutes=30))
    resultado = ingesta_promos(conn, PLATAFORMA, cliente=_ClienteVacio(), ahora=ahora)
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
                observada_en=_ahora(observador),
                precio="768.90",
            )
            ahora = _ahora(observador)
            pid = _accion(
                conn,
                ahora=ahora,
                sellada_en=ahora - dt.timedelta(minutes=10),
                creada_en=ahora - dt.timedelta(minutes=10),
            )
            _lista(conn, descuentos=_ventana(ahora))
            conn.commit()
            resultado = ingesta_promos(conn, PLATAFORMA, cliente=_ClienteVacio(), ahora=ahora)
            assert resultado.ok is True, resultado.skip_reason
            estado = observador.execute(
                "SELECT estado FROM promo_accion WHERE id = %s", (pid,)
            ).fetchone()[0]
            assert estado == "observada_activa"
        finally:
            observador.close()
