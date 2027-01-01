"""Atribuidor de MeLi (REPRICING 02, M.2).

`ledger_event` es append-only: la atribucion vive en tabla aparte y la
escribe `app/ledger.py`. `Atribucion` solo existe si se pudo decidir; lo que
no se decide NO se escribe (una fila `indeterminado` quedaria fija para
siempre): la siguiente ingesta lo reintenta cuando llegue el dato.

VENTAS 01 D.1: el atribuidor usa la conexion de la ingesta y ya no abre la
suya; la publicacion de una venta de Amazon sale de su ASIN en `app/ledger.py`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

__all__ = ["Atribucion", "AtribuidorMeli"]

_SQL_POR_ITEM = "SELECT id FROM listing WHERE platform = 'meli' AND external_id = %s"
_SQL_POR_PRODUCTO = (
    "SELECT DISTINCT listing_id FROM listing_miembro"
    " WHERE platform = 'meli' AND product_id = %s AND activo"
)


@dataclass(frozen=True)
class Atribucion:
    """A que publicacion pertenece un evento del ledger."""

    listing_id: int
    variante: str | None
    resuelto_por: str

    def __post_init__(self) -> None:
        # Mismos valores que el CHECK de ledger_atribucion_resuelto_valido.
        validos = ("sku", "externo_unico", "producto_unico", "canal_orden", "asin")
        if self.resuelto_por not in validos:
            raise ValueError(f"resuelto_por invalido: {self.resuelto_por!r}")


class AtribuidorMeli:
    """Ventas de MeLi a su publicacion, por item o producto unico.

    Usa la conexion de la ingesta (`conn`), que es quien escribe: solo hace
    SELECT sobre tablas que la ingesta del ledger no escribe.
    """

    def __init__(self, conn: Any) -> None:
        self._conn = conn

    def atribuir(self, fila: Any) -> Atribucion | None:
        if getattr(fila, "kind", None) != "sale":
            return None
        if getattr(fila, "platform", None) != "meli":
            return None
        item = None
        crudo = getattr(fila, "payload", None)
        if isinstance(crudo, dict):
            renglon = crudo.get("row")
            if isinstance(renglon, dict):
                item = renglon.get("item_id")
        con_item = isinstance(item, str) and bool(item)
        product_id = getattr(fila, "product_id", None)
        con_producto = isinstance(product_id, int)
        if not con_item and not con_producto:
            return None
        if con_item:
            hallado = self._conn.execute(_SQL_POR_ITEM, (item,)).fetchone()
            if hallado is not None:
                return Atribucion(
                    listing_id=hallado[0], variante=None, resuelto_por="externo_unico"
                )
        if not con_producto:
            return None
        candidatos = self._conn.execute(_SQL_POR_PRODUCTO, (product_id,)).fetchall()
        if len(candidatos) == 1:
            return Atribucion(listing_id=candidatos[0][0], variante=None, resuelto_por="sku")
        return None
