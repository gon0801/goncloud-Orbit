"""El mapa de SKU de Mercado Libre a producto: canonicos mas `meli_sku_alias`.

Lo usan el catalogo y el ledger para que un alias registrado valga en los dos.
"""

from __future__ import annotations

import psycopg

_SQL_PRODUCTOS = "SELECT odoo_sku, id FROM product ORDER BY odoo_sku"
_SQL_ALIASES = "SELECT seller_sku, product_id FROM meli_sku_alias ORDER BY seller_sku"


class AliasEnConflicto(Exception):
    """Un alias apunta a otro producto que el canonico del mismo SKU."""


def mapa_sku_producto(conn: psycopg.Connection) -> dict[str, int]:
    mapa: dict[str, int] = {}
    for sku, producto in conn.execute(_SQL_PRODUCTOS).fetchall():
        if isinstance(sku, str) and sku.strip():
            mapa.setdefault(sku.strip(), producto)
    for sku, producto in conn.execute(_SQL_ALIASES).fetchall():
        if sku in mapa and mapa[sku] != producto:
            raise AliasEnConflicto(f"alias en conflicto con producto canonico: {sku}")
        mapa[sku] = producto
    return mapa
