"""Numero crudo (REAL de SQLite, texto o Decimal) -> dinero exacto de la columna.

El umbral 10**-(decimales+1) separa el ruido binario de un REAL de SQLite
(residuo <= 1e-13) de una precision genuina, que empieza en 1e-5 para 4
decimales.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation

# Diez digitos enteros: el tope de NUMERIC(14,4) y de NUMERIC(18,8). Mas que
# esto no cabe en la columna y `quantize` puede levantar InvalidOperation.
_MAX_DINERO = Decimal(10) ** 10

NO_NUMERICO = "no_numerico"
NO_FINITO = "no_finito"
FUERA_DE_RANGO = "fuera_de_rango"
MAS_DECIMALES = "mas_decimales"


def dinero_de_real(valor, decimales: int = 4) -> tuple[Decimal | None, str | None]:
    """Numero crudo (REAL de SQLite, texto o Decimal) -> (Decimal cuantizado, motivo)."""
    if valor is None or isinstance(valor, bool):
        return None, NO_NUMERICO
    try:
        dec = Decimal(str(valor))
    except (InvalidOperation, ValueError):
        return None, NO_NUMERICO
    if not dec.is_finite():
        return None, NO_FINITO
    if abs(dec) >= _MAX_DINERO:
        return None, FUERA_DE_RANGO
    try:
        cuantizado = dec.quantize(Decimal(1).scaleb(-decimales))
    except InvalidOperation:
        return None, FUERA_DE_RANGO
    if abs(dec - cuantizado) >= Decimal(1).scaleb(-(decimales + 1)):
        return None, MAS_DECIMALES
    return cuantizado, None
