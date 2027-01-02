"""VENTAS cierre, punto 4: la venta sin producto se liga cuando aparece su
mapeo, con rastro en `ledger_reatribucion` y sin tocar nada mas.

Por la entrada real de la ingesta (`sync_ledger`) contra PostgreSQL: en
Amazon (ASIN -> publicacion) y en MeLi (SKU -> producto). Una venta guardada
sin cantidad no se liga (ledger_venta_con_cantidad la frena), se cuenta como
hueco y el resto de la corrida se ingiere.
"""

from __future__ import annotations

import json

import pytest
from test_schema import _postgres_obligatorio_ausente
from test_ventas_a1_ingesta import _sale, _snap

from app.ledger import sync_ledger
from tests.helpers.pg import db_desde_template

pytestmark = pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable ORBIT_TEST_DSN/localhost:5432",
)


def _producto(conn, sku: str) -> int:
    return conn.execute(
        "INSERT INTO product (odoo_sku, name) VALUES (%s, %s) RETURNING id", (sku, sku)
    ).fetchone()[0]


def _listing(conn, pid: int, *, ext: str, plataforma: str = "amazon_mx", sku: str = "SKU-L"):
    return conn.execute(
        "INSERT INTO listing (product_id, platform, external_id, seller_sku)"
        " VALUES (%s, %s, %s, %s) RETURNING id",
        (pid, plataforma, ext, sku),
    ).fetchone()[0]


def _venta_amazon(orden: str, asin: str, *, cantidad: int | None = 1) -> dict:
    carga: dict = {"ASIN": asin}
    if cantidad is not None:
        carga["QuantityShipped"] = cantidad
    return _sale(
        order_id=orden,
        quantity=cantidad,
        raw_payload=json.dumps(carga),
        dedupe_key=f"amazon|sale|{orden}",
    )


def _fila(conn, eid: int) -> dict:
    from psycopg.rows import dict_row

    with conn.cursor(row_factory=dict_row) as cur:
        return cur.execute("SELECT * FROM ledger_event WHERE id = %s", (eid,)).fetchone()


def _sin_producto(conn, eid: int) -> str:
    return conn.execute(
        "SELECT (to_jsonb(e) - 'product_id')::text FROM ledger_event e WHERE e.id = %s", (eid,)
    ).fetchone()[0]


def _auditoria(conn) -> list[tuple]:
    return conn.execute(
        "SELECT ledger_event_id, product_antes, product_despues FROM ledger_reatribucion"
        " ORDER BY id"
    ).fetchall()


def test_venta_de_amazon_sin_producto_se_liga_cuando_aparece_la_publicacion(tmp_path):
    with db_desde_template("orbit_cierre4_amz", autocommit=True) as (conn, _dsn):
        snap = _snap(tmp_path / "amz.db", [_venta_amazon("702-L1", "B0LIG00001")])

        r1 = sync_ledger(conn, snap)
        assert r1.ok and r1.rows_written == 1
        assert (r1.ventas_sin_asin, r1.sin_listing_para_asin) == (0, 1)
        eid = conn.execute("SELECT id FROM ledger_event").fetchone()[0]
        assert _fila(conn, eid)["product_id"] is None
        antes = _sin_producto(conn, eid)

        pid = _producto(conn, "SKU-LIG-A")
        _listing(conn, pid, ext="B0LIG00001", sku="SKU-LIG-A")
        r2 = sync_ledger(conn, snap)

        assert r2.ok and r2.rows_written == 0
        assert r2.reatribuidas == 1
        assert _fila(conn, eid)["product_id"] == pid
        assert _auditoria(conn) == [(eid, None, pid)]
        assert (
            conn.execute(
                "SELECT ingest_run_id FROM ledger_reatribucion WHERE ledger_event_id = %s", (eid,)
            ).fetchone()[0]
            == r2.run_id
        )
        # solo cambio product_id: el resto de la fila es identico
        assert _sin_producto(conn, eid) == antes

        r3 = sync_ledger(conn, snap)
        assert r3.ok and r3.rows_written == 0 and r3.reatribuidas == 0
        assert _auditoria(conn) == [(eid, None, pid)]


def test_venta_de_meli_sin_producto_se_liga_cuando_aparece_el_sku(tmp_path):
    fila = _sale(
        platform="meli",
        order_id="M-L1",
        sku="SKU-MELI-LIG",
        quantity=1,
        raw_payload="{}",
        dedupe_key="meli|sale|M-L1",
    )
    with db_desde_template("orbit_cierre4_meli", autocommit=True) as (conn, _dsn):
        snap = _snap(tmp_path / "meli.db", [fila])

        r1 = sync_ledger(conn, snap)
        assert r1.ok and r1.rows_written == 1
        assert r1.ventas_meli_sin_producto == 1
        eid = conn.execute("SELECT id FROM ledger_event").fetchone()[0]
        assert _fila(conn, eid)["product_id"] is None
        antes = _sin_producto(conn, eid)

        pid = _producto(conn, "SKU-MELI-LIG")
        r2 = sync_ledger(conn, snap)

        assert r2.ok and r2.rows_written == 0
        assert r2.reatribuidas == 1
        assert _fila(conn, eid)["product_id"] == pid
        assert _auditoria(conn) == [(eid, None, pid)]
        assert _sin_producto(conn, eid) == antes

        r3 = sync_ledger(conn, snap)
        assert r3.ok and r3.reatribuidas == 0
        assert _auditoria(conn) == [(eid, None, pid)]


def test_venta_guardada_sin_cantidad_no_se_liga_y_se_cuenta_como_hueco(tmp_path):
    """Una venta guardada sin cantidad no se liga aunque la copia la traiga con
    cantidad y su ASIN ya tenga publicacion: queda sin producto, el hueco se
    cuenta y el resto de la corrida se ingiere."""
    with db_desde_template("orbit_cierre4_sin_cant", autocommit=True) as (conn, _dsn):
        pid = _producto(conn, "SKU-LIG-B")
        _listing(conn, pid, ext="B0LIG00002", sku="SKU-LIG-B")
        sin_cantidad = _venta_amazon("702-L2", "B0LIG00002", cantidad=None)
        primera = _snap(tmp_path / "sin_cant.db", [sin_cantidad])

        r1 = sync_ledger(conn, primera)
        assert r1.ok and r1.rows_written == 1
        assert r1.venta_con_asin_sin_cantidad == 1
        eid = conn.execute("SELECT id FROM ledger_event").fetchone()[0]
        assert _fila(conn, eid)["product_id"] is None
        assert _fila(conn, eid)["quantity"] is None
        antes = _sin_producto(conn, eid)

        # La copia siguiente trae la cantidad y otra venta nueva.
        completa = _venta_amazon("702-L2", "B0LIG00002", cantidad=1)
        nueva = _venta_amazon("702-L3", "B0LIG00002", cantidad=1)
        segunda = _snap(tmp_path / "con_cant.db", [completa, nueva])
        r2 = sync_ledger(conn, segunda)

        assert r2.ok and r2.rows_written == 1
        assert r2.reatribuidas == 0
        assert r2.venta_con_asin_sin_cantidad == 1
        assert r2.sin_listing_para_asin == 0
        assert _fila(conn, eid)["product_id"] is None
        assert _sin_producto(conn, eid) == antes
        assert _auditoria(conn) == []
        nueva_id = conn.execute("SELECT id FROM ledger_event WHERE order_id = '702-L3'").fetchone()[
            0
        ]
        assert _fila(conn, nueva_id)["product_id"] == pid

        r3 = sync_ledger(conn, segunda)
        assert r3.ok and r3.rows_written == 0 and r3.reatribuidas == 0
        assert r3.venta_con_asin_sin_cantidad == 1
        assert _fila(conn, eid)["product_id"] is None
