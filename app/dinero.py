"""De un numero crudo al dinero exacto de la columna (regla 4).

Una sola regla para las ingestas (costos, listings, tipos de cambio), el plan
del libro y los insumos de la estimacion. `dinero_de_real(valor, decimales=4)`
responde el `Decimal` cuantizado o el motivo por el que el numero no es dinero
usable. El signo y el cero los decide cada llamador.

El umbral separa el ruido binario de un float (residuo menor que
10**-(decimales+1)) de una precision genuina: un REAL de SQLite con dinero de
2 decimales arrastra residuos <= 1e-13 (medido: 506 de 2,708 filas en la
ingesta de costos) y una precision genuina de mas de 4 decimales empieza en
1e-5. Entre 1e-6 y 1e-5 no hay datos reales: el umbral queda a un orden de
magnitud de cada lado.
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
