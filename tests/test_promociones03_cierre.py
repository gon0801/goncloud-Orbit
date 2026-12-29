"""MELI FIXES 02 2.3: el cierre por observacion es una transaccion por oferta.

Entrada real: `ingesta_promos` de MeLi y de Amazon. Justo despues de que el
cierre lee las acciones efectivas, OTRA conexion marca `superada` la accion de
en medio (lo que hace un "Salir" mientras corre la ingesta). Las demas ofertas
y la huerfana deben cerrarse igual.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import logging
from decimal import Decimal

import httpx
import psycopg
import pytest
from psycopg.types.json import Json

from app.promos.acciones import cerrar_acciones_por_observacion
from app.promos.amazon import ingesta_promos as ingesta_amazon
from app.promos.meli import ingesta_promos as ingesta_meli
from tests.helpers.pg import db_desde_template, pg_disponible
from tests.helpers.promos01 import corrida

pytestmark = pytest.mark.skipif(not pg_disponible(), reason="sin Postgres local")

PROMO = "P-MLM1"
OFERTAS_MELI = ("MLM1", "MLM2", "MLM3")
OFERTAS_AMAZON = ("SKU-A", "SKU-B", "SKU-C")
AHORA = dt.datetime.now(dt.UTC).replace(microsecond=0)


@contextlib.contextmanager
def _supera_tras_leer(conn, dsn: str, accion_id: int):
    """Desde otra conexion, justo despues del SELECT de las acciones efectivas."""
    ejecutar = conn.execute
    hecho: list[int] = []

    def _execute(query, *args, **kwargs):
        cursor = ejecutar(query, *args, **kwargs)
        texto = " ".join(str(query).split())
        if (
            not hecho
            and texto.startswith("SELECT")
            and "FROM promo_accion" in texto
            and "estado IN ('aceptada', 'enviada_sin_acuse')" in texto
        ):
            with psycopg.connect(dsn, autocommit=True) as otra:
                otra.execute(
                    "UPDATE promo_accion SET estado = 'superada' WHERE id = %s", (accion_id,)
                )
            hecho.append(accion_id)
        return cursor

    conn.execute = _execute
    try:
        yield hecho
    finally:
        del conn.execute


def _siembra(
    conn,
    *,
    plataforma: str,
    promo_ref: str,
    externo: str,
    estado: str,
    creada_en: dt.datetime,
    ventana: tuple[dt.datetime, dt.datetime] | None = None,
) -> int:
    inicio, fin = ventana or (None, None)
    pid = conn.execute(
        "INSERT INTO promo_accion"
        " (platform, promo_ref, clave_oferta, externo, accion, estado, modo,"
        "  precio_pedido, precio_pedido_currency, ventana_inicio, ventana_fin, creada_en)"
        " VALUES (%s, %s, '', %s, 'aceptar', 'pendiente', 'live', %s, 'MXN', %s, %s, %s)"
        " RETURNING id",
        (plataforma, promo_ref, externo, Decimal("1100"), inicio, fin, creada_en),
    ).fetchone()[0]
    if estado != "pendiente":
        conn.execute(
            "UPDATE promo_accion SET estado = %s, acuse = '{}'::jsonb, sellada_en = %s"
            " WHERE id = %s",
            (estado, creada_en, pid),
        )
    return int(pid)


def _estados(conn, ids: list[int]) -> list[str]:
    filas = conn.execute(
        "SELECT estado FROM promo_accion WHERE id = ANY(%s) ORDER BY id", (ids,)
    ).fetchall()
    return [fila[0] for fila in filas]


class _ClienteMeli:
    """Las tres lecturas de MeLi con tres publicaciones en la promocion."""

    ultimo_estado = None
    ultimo_retry_after = None

    _ITEM = {"type": "DEAL", "status": "started", "price": 1100, "original_price": 1189}

    def get(self, path, params=None):
        if path == "/users/me":
            return {"id": 135734858}, AHORA
        if path == "/seller-promotions/users/135734858":
            return {
                "results": [{"id": PROMO, "type": "DEAL", "name": "Descuentos"}],
                "paging": {"total": 1},
            }, AHORA
        if path == f"/seller-promotions/promotions/{PROMO}/items":
            return {
                "results": [{"id": item, **self._ITEM} for item in OFERTAS_MELI],
                "paging": {},
            }, AHORA
        raise AssertionError(f"GET inesperado {path}")

    def get_lista(self, path, params=None):
        return [{"id": "REF-1", **self._ITEM}], AHORA


class _ClienteAmazonVacio:
    """Promotions API sin promociones; la foto sale de Listings."""

    def get(self, path, params=None, limitador=None):
        return httpx.Response(200, json={"promotions": [], "totalResults": 0})


def test_meli_superada_durante_el_cierre_no_frena_las_demas(caplog):
    with db_desde_template("orbit_promos03_cie_meli", autocommit=True) as (conn, dsn):
        ahora = conn.execute("SELECT now()").fetchone()[0]
        sellada = ahora - dt.timedelta(minutes=6)
        a, b, c = (
            _siembra(
                conn,
                plataforma="meli",
                promo_ref=PROMO,
                externo=externo,
                estado="aceptada",
                creada_en=sellada,
            )
            for externo in OFERTAS_MELI
        )
        huerfana = _siembra(
            conn,
            plataforma="meli",
            promo_ref=PROMO,
            externo="MLM9",
            estado="pendiente",
            creada_en=sellada,
        )
        with caplog.at_level(logging.WARNING), _supera_tras_leer(conn, dsn, b) as hecho:
            resultado = ingesta_meli(
                conn, "meli", cliente=_ClienteMeli(), ahora=dt.datetime.now(dt.UTC)
            )
        assert resultado.ok is True, resultado.skip_reason
        assert hecho == [b]
        assert _estados(conn, [a, b, c, huerfana]) == [
            "observada_activa",
            "superada",
            "observada_activa",
            "terminada_sin_observar",
        ]
        assert "el cierre por observacion fallo" not in caplog.text


def _listing_con_descuento(
    conn, sku: str, observed_at: dt.datetime, ventana: tuple[dt.datetime, dt.datetime]
) -> None:
    inicio, fin = (momento.strftime("%Y-%m-%dT%H:%M:%SZ") for momento in ventana)
    conn.execute(
        "INSERT INTO spapi_listing_estado_observation"
        " (seller_sku, asin, platform, status, product_type, last_updated_date,"
        "  api_version, observed_at, ingest_run_id, our_price, our_price_currency,"
        "  descuentos, descuento_estado)"
        " VALUES (%s, %s, 'amazon_mx', 'BUYABLE', 'STORAGE_BOX', NULL, '2021-08-01', %s,"
        "         NULL, 1200, 'MXN', %s, 'vigente_o_futuro')",
        (
            sku,
            f"ASIN-{sku}",
            observed_at,
            Json(
                [{"currency": "MXN", "value_with_tax": "1100", "start_at": inicio, "end_at": fin}]
            ),
        ),
    )


def test_amazon_superada_durante_el_cierre_no_frena_las_demas(caplog):
    with db_desde_template("orbit_promos03_cie_amz", autocommit=True) as (conn, dsn):
        ahora = conn.execute("SELECT now()").fetchone()[0].astimezone(dt.UTC).replace(microsecond=0)
        sellada = ahora - dt.timedelta(minutes=10)
        ventana = (ahora + dt.timedelta(hours=1), ahora + dt.timedelta(days=1))
        for sku in OFERTAS_AMAZON:
            _listing_con_descuento(conn, sku, ahora, ventana)
        a, b, c = (
            _siembra(
                conn,
                plataforma="amazon_mx",
                promo_ref="discounted_price",
                externo=sku,
                estado="aceptada",
                creada_en=sellada,
                ventana=ventana,
            )
            for sku in OFERTAS_AMAZON
        )
        huerfana = _siembra(
            conn,
            plataforma="amazon_mx",
            promo_ref="discounted_price",
            externo="SKU-ORF",
            estado="pendiente",
            creada_en=sellada,
            ventana=ventana,
        )
        with caplog.at_level(logging.WARNING), _supera_tras_leer(conn, dsn, b) as hecho:
            resultado = ingesta_amazon(
                conn, "amazon_mx", cliente=_ClienteAmazonVacio(), ahora=ahora
            )
        assert resultado.ok is True, resultado.skip_reason
        assert hecho == [b]
        assert _estados(conn, [a, b, c, huerfana]) == [
            "observada_activa",
            "superada",
            "observada_activa",
            "terminada_sin_observar",
        ]
        assert "el cierre por observacion fallo" not in caplog.text


def test_el_cierre_de_meli_rechaza_una_corrida_de_amazon():
    with db_desde_template("orbit_promos03_cie_ajena", autocommit=True) as (conn, _dsn):
        run = corrida(conn, platform="amazon_mx", finished_at=AHORA)
        assert cerrar_acciones_por_observacion(conn, run) == {
            "cerradas": 0,
            "motivo": "no es una corrida de promociones",
        }
