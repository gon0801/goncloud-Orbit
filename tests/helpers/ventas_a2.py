"""Helpers de siembra para las pruebas de VENTAS 01 A2 (migracion 0118)."""

from __future__ import annotations

import datetime as dt
import itertools
import re
from decimal import Decimal
from pathlib import Path

from tests.helpers.pg import MIGRATIONS_DIR

IDA = MIGRATIONS_DIR / "0118_ventas_a2_cuenta.sql"
REVERSA = MIGRATIONS_DIR / "0118_reversa_ventas_a2_cuenta.sql"
ROLES = ("app_read", "app_ingest", "app_decide", "app_admin")
_SIN_RELOJ = re.compile(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}(?:\.\d+)?\+00")
_NUM = itertools.count()
MOMENTO = dt.datetime(2026, 12, 20, 12, 0, tzinfo=dt.UTC)


def _sql(ruta: Path) -> str:
    assert ruta.exists(), f"falta la migracion {ruta.name}"
    return ruta.read_text(encoding="utf-8")


def _hoy(conn) -> dt.date:
    return conn.execute("SELECT (now() AT TIME ZONE 'UTC')::date").fetchone()[0]


def _run(conn, *, source: str = "ventas_a2", ok: bool | None = False) -> int:
    return conn.execute(
        "INSERT INTO ingest_run (source, ok) VALUES (%s, %s) RETURNING id", (source, ok)
    ).fetchone()[0]


def marca_ledger_fresco(
    conn,
    *,
    momento: dt.datetime | None = None,
    copia_max: dt.datetime | None = None,
) -> int:
    """Corrida ok del libro y su copia por grupo contable. `momento` sella la
    corrida (por omision now()) y `copia_max` el max_created_at de la copia
    (por omision `momento`). La frescura del margen sale de ledger_copia
    (0118); en bases con la cadena anterior a 0117 basta la corrida ok."""
    if momento is None:
        momento = conn.execute("SELECT now()").fetchone()[0]
    copia_max = copia_max if copia_max is not None else momento
    run = conn.execute(
        "INSERT INTO ingest_run (source, started_at, finished_at, ok)"
        " VALUES ('accounting_ledger_events', %s, %s, true) RETURNING id",
        (momento, momento),
    ).fetchone()[0]
    if conn.execute("SELECT to_regclass('public.ledger_copia')").fetchone()[0] is not None:
        for grupo in ("amazon", "meli"):
            conn.execute(
                "INSERT INTO ledger_copia (ingest_run_id, grupo, filas_leidas, max_created_at)"
                " VALUES (%s, %s, 10, %s)",
                (run, grupo, copia_max),
            )
    return run


def envejece_ledger(conn, *, dias: int = 10) -> int:
    """Corrida ok con la copia envejecida `dias`: la vista publica ledger_rancio."""
    viejo = conn.execute("SELECT now() - make_interval(days => %s)", (dias,)).fetchone()[0]
    return marca_ledger_fresco(conn, copia_max=viejo)


def _fresco(conn, momento: dt.datetime = MOMENTO) -> int:
    """Corrida ok del libro y su copia por grupo contable, misma marca de tiempo."""
    return marca_ledger_fresco(conn, momento=momento)


def _producto(conn, sku: str, *, costos=()):
    pid = conn.execute(
        "INSERT INTO product (odoo_sku, name) VALUES (%s, %s) RETURNING id", (sku, sku)
    ).fetchone()[0]
    for monto, desde, hasta in costos:
        conn.execute(
            "INSERT INTO sku_cost (product_id, cost_amount, cost_currency, includes_tax,"
            " valid_from, valid_to) VALUES (%s, %s, %s, true, %s, %s)",
            (pid, Decimal(monto[0]), monto[1], desde, hasta),
        )
    return pid


def _venta(
    conn,
    run: int,
    *,
    platform: str = "amazon_mx",
    pid: int | None,
    fecha: dt.date,
    monto: str,
    moneda: str = "MXN",
    order_id: str | None = None,
    quantity: int = 1,
) -> int:
    return conn.execute(
        "INSERT INTO ledger_event (platform, kind, event_date, order_id, product_id,"
        " quantity, amount, amount_currency, ingest_run_id)"
        " VALUES (%s, 'sale', %s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (
            platform,
            fecha,
            order_id,
            pid,
            quantity if pid is not None else None,
            Decimal(monto),
            moneda,
            run,
        ),
    ).fetchone()[0]


def completa_desglose(conn, evento: int, *, articulo: str | None = None, envio: str = "0") -> None:
    """Desglose de una venta ya insertada; por omision articulo = amount
    (base = venta) y envio 0, la misma cuenta que la prueba ya suponia."""
    conn.execute(
        "INSERT INTO ledger_venta_desglose (ledger_event_id, articulo, envio_cobrado,"
        " moneda, articulo_original, envio_cobrado_original, moneda_original, ingest_run_id)"
        " SELECT id, COALESCE(%s::money_amount, amount), %s::money_amount, amount_currency,"
        " COALESCE(%s::money_amount, amount), %s::money_amount, amount_currency, ingest_run_id"
        " FROM ledger_event WHERE id = %s",
        (articulo, envio, articulo, envio, evento),
    )


def _desglose(
    conn,
    evento: int,
    run: int,
    *,
    articulo: str,
    envio: str = "0",
    moneda: str = "MXN",
) -> None:
    conn.execute(
        "INSERT INTO ledger_venta_desglose (ledger_event_id, articulo, envio_cobrado,"
        " moneda, articulo_original, envio_cobrado_original, moneda_original, ingest_run_id)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        (
            evento,
            Decimal(articulo),
            Decimal(envio),
            moneda,
            Decimal(articulo),
            Decimal(envio),
            moneda,
            run,
        ),
    )


def _cargo(
    conn,
    run: int,
    *,
    platform: str = "amazon_mx",
    fecha: dt.date,
    monto: str,
    fee_type: str | None,
    order_id: str | None = None,
    moneda: str = "MXN",
    kind: str = "fee",
    source_event_id: str | None = None,
    es_reversa: bool = False,
) -> int:
    return conn.execute(
        "INSERT INTO ledger_event (platform, kind, event_date, order_id, amount,"
        " amount_currency, fee_type, source_event_id, ingest_run_id, es_reversa)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (
            platform,
            kind,
            fecha,
            order_id,
            Decimal(monto),
            moneda,
            fee_type,
            source_event_id,
            run,
            es_reversa,
        ),
    ).fetchone()[0]


def _presencia(conn, evento: int, estado: str, run: int) -> None:
    conn.execute(
        "INSERT INTO ledger_presencia_evento (ledger_event_id, estado, ingest_run_id)"
        " VALUES (%s, %s, %s)",
        (evento, estado, run),
    )


def _familia(conn, platform: str, nombre: str, *, padre_id: int | None = None) -> int:
    slug = f"f_{next(_NUM)}"
    return conn.execute(
        "INSERT INTO familia (platform, nombre, slug, padre_id)"
        " VALUES (%s, %s, %s, %s) RETURNING id",
        (platform, nombre, slug, padre_id),
    ).fetchone()[0]


def _asigna(conn, pid: int, platform: str, familia_id: int) -> None:
    conn.execute(
        "INSERT INTO producto_familia (product_id, platform, familia_id) VALUES (%s, %s, %s)",
        (pid, platform, familia_id),
    )


def _fila(conn, vista: str, **filtros) -> dict:
    from psycopg.rows import dict_row

    where = " AND ".join(f"{k} = %s" for k in filtros) or "true"
    with conn.cursor(row_factory=dict_row) as cur:
        fila = cur.execute(
            f"SELECT * FROM {vista} WHERE {where}", tuple(filtros.values())
        ).fetchone()
    assert fila is not None, f"sin fila en {vista} para {filtros}"
    return fila


def _filas(conn, vista: str, order: str = "1, 2"):
    return conn.execute(f"SELECT * FROM {vista} ORDER BY {order}").fetchall()
