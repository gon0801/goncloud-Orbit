"""PROMOCIONES 01 P1: migracion 0108 y su reversa.

(1) Aplica la 0108 sobre una base con las dos observaciones (0035 + 0054) y
    comprueba columnas, checks y grants.
(2) Una fila con `precio_original` y sin moneda se rechaza (regla 4).
(3) La reversa vuelve atras sin datos y se niega con un mensaje claro cuando
    ya hay filas con datos de PROMOCIONES 01.
"""

from __future__ import annotations

import itertools
import os
import socket
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import psycopg
import pytest
from test_schema import _postgres_obligatorio_ausente

RAIZ = Path(__file__).resolve().parents[1]

# Cadena minima con las DOS tablas que altera la 0108.
ORDEN = (
    "0001_initial.sql",
    "0028_estimacion_venta.sql",
    "0035_spapi_listings_inventario.sql",
    "0039_precio.sql",
    "0047_familias.sql",
    "0053_precio02_canal_meli.sql",
    "0054_precio02_base.sql",
)

AHORA = datetime(2026, 12, 4, 12, 0, 0, tzinfo=UTC)

_skip_sin_pg = pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)

_CONTADOR = itertools.count()


def _dsn_base() -> str:
    return os.environ.get("ORBIT_TEST_DSN", "postgresql://orbit:orbit@localhost:5432/postgres")


def _dsn_de_db(dsn_base: str, db: str) -> str:
    partes = urlsplit(dsn_base)
    return urlunsplit((partes.scheme, partes.netloc, "/" + db, partes.query, partes.fragment))


def _sql(nombre: str) -> str:
    return (RAIZ / "migrations" / nombre).read_text(encoding="utf-8")


@contextmanager
def _db(*, aplicada: bool = True):
    from psycopg import sql as pgsql

    dsn = _dsn_base()
    db = f"promos01p1_{socket.gethostname().lower()}_{os.getpid()}_{next(_CONTADOR)}"
    admin = psycopg.connect(dsn, autocommit=True)
    conn = None
    try:
        admin.execute(pgsql.SQL("CREATE DATABASE {}").format(pgsql.Identifier(db)))
        conn = psycopg.connect(_dsn_de_db(dsn, db), autocommit=True)
        conn.execute("SET TIME ZONE 'UTC'")
        for nombre in ORDEN:
            conn.execute(_sql(nombre))
        if aplicada:
            conn.execute(_sql("0108_promociones01_lista.sql"))
        yield conn
    finally:
        if conn is not None:
            conn.close()
        admin.execute(
            pgsql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(pgsql.Identifier(db))
        )
        admin.close()


def _columnas(conn, tabla: str) -> set[str]:
    return {
        fila[0]
        for fila in conn.execute(
            "SELECT column_name FROM information_schema.columns"
            " WHERE table_schema = 'public' AND table_name = %s",
            (tabla,),
        ).fetchall()
    }


def _fila_meli(conn, *, precio=None, moneda=None, precio_original=None, estado=None):
    return conn.execute(
        "INSERT INTO meli_publicacion_observation"
        " (item_id, metric_date, observed_at, estado, precio, moneda,"
        "  precio_original, precio_original_estado)"
        " VALUES ('MLM1', %s, %s, 'active', %s, %s, %s, %s)",
        (AHORA.date(), AHORA, precio, moneda, precio_original, estado),
    )


def _fila_amazon(conn, *, our_price=None, our_price_currency=None):
    return conn.execute(
        "INSERT INTO spapi_listing_estado_observation"
        " (seller_sku, platform, api_version, observed_at,"
        "  our_price, our_price_currency, descuento_estado)"
        " VALUES ('SKU-1', 'amazon_mx', '2021-08-01', %s, %s, %s, 'ninguno')",
        (AHORA, our_price, our_price_currency),
    )


@_skip_sin_pg
def test_0108_agrega_las_columnas_de_las_dos_observaciones():
    with _db() as conn:
        meli = _columnas(conn, "meli_publicacion_observation")
        amazon = _columnas(conn, "spapi_listing_estado_observation")
    assert {"precio_original", "precio_original_estado"} <= meli
    assert {"our_price", "our_price_currency", "descuentos", "descuento_estado"} <= amazon


@_skip_sin_pg
def test_0108_conserva_los_grants_minimos():
    with _db() as conn:
        assert conn.execute(
            "SELECT has_table_privilege('app_ingest', 'meli_publicacion_observation', 'INSERT')"
        ).fetchone()[0]
        assert conn.execute(
            "SELECT has_table_privilege('app_read', 'spapi_listing_estado_observation', 'SELECT')"
        ).fetchone()[0]
        assert (
            conn.execute(
                "SELECT has_table_privilege('app_decide', 'meli_publicacion_observation', 'INSERT')"
            ).fetchone()[0]
            is False
        )


@_skip_sin_pg
def test_fila_con_precio_original_sin_moneda_se_rechaza():
    # `precio` y `moneda` vacios (pareja de la 0054); el monto nuevo sin
    # moneda es lo que la 0108 rechaza.
    with (
        _db() as conn,
        pytest.raises(psycopg.errors.CheckViolation, match="precio_original"),
    ):
        _fila_meli(conn, precio_original="2388.00", estado="con_original", moneda=None)


@_skip_sin_pg
def test_fila_con_estado_invalido_se_rechaza():
    with _db() as conn, pytest.raises(psycopg.errors.CheckViolation):
        _fila_meli(conn, precio_original=None, estado="raro", moneda=None)


@_skip_sin_pg
def test_monto_con_moneda_entra_y_se_lee():
    with _db() as conn:
        _fila_meli(
            conn,
            precio="1789.0000",
            moneda="MXN",
            precio_original="2388.0000",
            estado="con_original",
        )
        fila = conn.execute(
            "SELECT precio_original, precio_original_estado, moneda"
            " FROM meli_publicacion_observation"
        ).fetchone()
    assert str(fila[0]) == "2388.0000"
    assert fila[1] == "con_original"
    assert fila[2] == "MXN"


@_skip_sin_pg
def test_our_price_sin_su_moneda_se_rechaza():
    with _db() as conn, pytest.raises(psycopg.errors.CheckViolation, match="our_price"):
        _fila_amazon(conn, our_price="1295.86", our_price_currency=None)


@_skip_sin_pg
def test_reversa_sin_datos_vuelve_atras():
    with _db() as conn:
        conn.execute(_sql("0108_reversa_promociones01_lista.sql"))
        meli = _columnas(conn, "meli_publicacion_observation")
        amazon = _columnas(conn, "spapi_listing_estado_observation")
    assert "precio_original" not in meli
    assert "precio_original_estado" not in meli
    assert "our_price" not in amazon
    assert "descuento_estado" not in amazon


@_skip_sin_pg
def test_reversa_con_datos_se_niega_con_mensaje_claro():
    with _db() as conn:
        _fila_meli(
            conn,
            precio="1789.0000",
            moneda="MXN",
            precio_original="2388.0000",
            estado="con_original",
        )
        with pytest.raises(psycopg.errors.RestrictViolation) as excinfo:
            conn.execute(_sql("0108_reversa_promociones01_lista.sql"))
        mensaje = str(excinfo.value)
        assert "reversa 0108" in mensaje
        assert "precio_original" in mensaje
        assert "revierte solo el codigo" in mensaje
        # Las columnas siguen ahi: la reversa no dejo la base a medias.
        assert "precio_original" in _columnas(conn, "meli_publicacion_observation")


@_skip_sin_pg
def test_reversa_se_niega_tambien_con_datos_solo_de_amazon():
    with _db() as conn:
        _fila_amazon(conn, our_price="1295.86", our_price_currency="MXN")
        with pytest.raises(psycopg.errors.RestrictViolation, match="reversa 0108"):
            conn.execute(_sql("0108_reversa_promociones01_lista.sql"))
