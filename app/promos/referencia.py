"""Precio de referencia para el tope de descuento (PROMOCIONES 02 A1).

Solo lectura. Una sola fuente para la pantalla y para el servidor (Regla 1):
lo que la pantalla muestra como referencia es lo que `crea_aceptar` valida.

Reglas (decision 2 del plan):

- Amazon: el `our_price` de la ultima lectura de Listings del `seller_sku`,
  con 36 h o menos.
- Mercado Libre: la ultima fila de `meli_publicacion_observation` del item con
  36 h o menos. Con `precio_original_estado = 'con_original'` se usa
  `precio_original`; con `'ninguno'` (o `NULL`, filas anteriores a la 0108) se
  usa `precio`; con `'ilegible'` no hay referencia, porque `precio` ya puede
  ser un precio rebajado y aplicar el tope sobre el daria un descuento en
  cascada.
- Sin referencia legible no se aplica (`SinReferencia`, 422): falla en cerrado.

Regla 4: devuelve `Decimal` con su moneda, nunca `float`.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

import psycopg

from app.promos.modelo import Moneda, Plataforma

__all__ = [
    "HORAS_REFERENCIA",
    "SinReferencia",
    "precio_de_referencia",
    "precios_de_referencia",
]

HORAS_REFERENCIA = 36
_AMAZON = ("amazon_mx", "amazon_us")

_SQL_AMAZON = """
SELECT our_price, our_price_currency
  FROM spapi_listing_estado_observation
 WHERE platform = %s AND seller_sku = %s AND our_price IS NOT NULL
   AND observed_at <= %s AND observed_at >= %s
 ORDER BY observed_at DESC, id DESC
 LIMIT 1
"""
_SQL_AMAZON_LOTE = """
SELECT DISTINCT ON (seller_sku)
       seller_sku, our_price, our_price_currency
  FROM spapi_listing_estado_observation
 WHERE platform = %s AND seller_sku = ANY(%s) AND our_price IS NOT NULL
   AND observed_at <= %s AND observed_at >= %s
 ORDER BY seller_sku, observed_at DESC, id DESC
"""
_SQL_MELI = """
SELECT precio, moneda, precio_original, precio_original_estado
  FROM meli_publicacion_observation
 WHERE item_id = %s AND observed_at <= %s AND observed_at >= %s
 ORDER BY observed_at DESC, id DESC
 LIMIT 1
"""
_SQL_MELI_LOTE = """
SELECT DISTINCT ON (item_id)
       item_id, precio, moneda, precio_original, precio_original_estado
  FROM meli_publicacion_observation
 WHERE item_id = ANY(%s) AND observed_at <= %s AND observed_at >= %s
 ORDER BY item_id, observed_at DESC, id DESC
"""


class SinReferencia(ValueError):
    """No hay un precio de referencia legible de 36 h o menos."""


def _momento(ahora: dt.datetime) -> dt.datetime:
    if ahora.tzinfo is None or ahora.utcoffset() is None:
        raise ValueError("ahora debe incluir zona horaria")
    return ahora.astimezone(dt.UTC)


def _de_amazon(precio: object, moneda: object) -> tuple[Decimal, Moneda] | None:
    if precio is None or moneda is None:
        return None
    return Decimal(str(precio)), str(moneda)  # type: ignore[return-value]


def _de_meli(
    precio: object, moneda: object, original: object, estado: object
) -> tuple[Decimal, Moneda] | None:
    if estado == "ilegible":
        return None
    if estado == "con_original":
        if original is None or moneda is None:
            return None
        return Decimal(str(original)), str(moneda)  # type: ignore[return-value]
    if precio is None or moneda is None:
        return None
    return Decimal(str(precio)), str(moneda)  # type: ignore[return-value]


def _claves(claves: list[str] | tuple[str, ...] | set[str]) -> list[str]:
    return sorted({str(clave) for clave in claves if str(clave).strip()})


def precio_de_referencia(
    conn: psycopg.Connection,
    plataforma: Plataforma,
    externo: str,
    ahora: dt.datetime,
) -> tuple[Decimal, Moneda]:
    """La referencia legible de una oferta o `SinReferencia` (falla en cerrado)."""
    momento = _momento(ahora)
    desde = momento - dt.timedelta(hours=HORAS_REFERENCIA)
    if plataforma in _AMAZON:
        fila = conn.execute(_SQL_AMAZON, (plataforma, externo, momento, desde)).fetchone()
        referencia = None if fila is None else _de_amazon(fila[0], fila[1])
    elif plataforma == "meli":
        fila = conn.execute(_SQL_MELI, (externo, momento, desde)).fetchone()
        referencia = None if fila is None else _de_meli(*fila)
    else:  # pragma: no cover - el vocabulario de `platform` ya lo impide
        raise ValueError(f"plataforma sin referencia: {plataforma!r}")
    if referencia is None:
        raise SinReferencia(
            f"sin precio de referencia reciente de {plataforma}/{externo}: "
            "no se puede aplicar desde aquí"
        )
    return referencia


def precios_de_referencia(
    conn: psycopg.Connection,
    plataforma: Plataforma,
    claves: list[str] | tuple[str, ...] | set[str],
    ahora: dt.datetime,
) -> dict[str, tuple[Decimal, Moneda]]:
    """Version por lote, mismo SQL y mismas reglas; omite las sin referencia."""
    momento = _momento(ahora)
    desde = momento - dt.timedelta(hours=HORAS_REFERENCIA)
    pendientes = _claves(claves)
    if not pendientes:
        return {}
    resultado: dict[str, tuple[Decimal, Moneda]] = {}
    if plataforma in _AMAZON:
        filas = conn.execute(_SQL_AMAZON_LOTE, (plataforma, pendientes, momento, desde)).fetchall()
        for clave, precio, moneda in filas:
            referencia = _de_amazon(precio, moneda)
            if referencia is not None:
                resultado[str(clave)] = referencia
        return resultado
    if plataforma == "meli":
        filas = conn.execute(_SQL_MELI_LOTE, (pendientes, momento, desde)).fetchall()
        for clave, precio, moneda, original, estado in filas:
            referencia = _de_meli(precio, moneda, original, estado)
            if referencia is not None:
                resultado[str(clave)] = referencia
        return resultado
    raise ValueError(f"plataforma sin referencia: {plataforma!r}")  # pragma: no cover
