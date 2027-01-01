"""Particion variable/fijo de las comisiones de Amazon (REPRICING 02 F.3).

`partir_fees` parte el arbol con el MISMO predicado que `derivar_ref_fijo`:
el unico ReferralFee con monto positivo es la parte variable y el resto es
fijo.
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal

from app.estimacion_venta import DetalleFee

__all__ = ["partir_fees"]


def partir_fees(
    detalles: Sequence[DetalleFee], fee_total: Decimal
) -> tuple[Decimal, Decimal] | str:
    """`(variable, fijo)` desde el arbol; sin referral unico, `fee_incompatible`.

    Variable es el unico `ReferralFee` con monto positivo (top-level, igual
    que `derivar_ref_fijo`); fijo es `total - variable`. Un candado fija que
    los dos predicados coinciden.
    """
    referrals = [det for det in detalles if det.fee_type == "ReferralFee" and det.final_fee > 0]
    if len(referrals) != 1:
        return "fee_incompatible"
    return (referrals[0].final_fee, fee_total - referrals[0].final_fee)
