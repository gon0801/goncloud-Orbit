"""Particion variable/fijo de comisiones de Amazon (REPRICING 02 F.3).

`partir_fees` parte el arbol con el MISMO predicado que `derivar_ref_fijo`
(ReferralFee unico con monto positivo): variable es el ReferralFee, fijo es
el resto.
"""

from __future__ import annotations

from decimal import Decimal

from app.estimacion_amazon import partir_fees
from app.estimacion_venta import DetalleFee


def _detalles(*pares: tuple[str, str]) -> tuple[DetalleFee, ...]:
    return tuple(DetalleFee(fee_type=tipo, final_fee=Decimal(monto)) for tipo, monto in pares)


def test_partir_referral_unico():
    variable, fijo = partir_fees(
        _detalles(("FBAFees", "10.0000"), ("ReferralFee", "5.0000")), Decimal("15.0000")
    )
    assert (variable, fijo) == (Decimal("5.0000"), Decimal("10.0000"))


def test_partir_solo_referral_fijo_cero():
    variable, fijo = partir_fees(_detalles(("ReferralFee", "5.0000")), Decimal("5.0000"))
    assert (variable, fijo) == (Decimal("5.0000"), Decimal("0.0000"))


def test_partir_arbol_us():
    variable, fijo = partir_fees(
        _detalles(
            ("ReferralFee", "4.5000"),
            ("VariableClosingFee", "0.3000"),
            ("PerItemFee", "1.8000"),
        ),
        Decimal("6.6000"),
    )
    assert (variable, fijo) == (Decimal("4.5000"), Decimal("2.1000"))


def test_partir_sin_referral_da_motivo():
    assert partir_fees(_detalles(("FBAFees", "10.0000")), Decimal("10.0000")) == "fee_incompatible"


def test_partir_dos_referrals_da_motivo():
    assert (
        partir_fees(
            _detalles(("ReferralFee", "5.0000"), ("ReferralFee", "1.0000")),
            Decimal("6.0000"),
        )
        == "fee_incompatible"
    )


def test_partir_referral_cero_no_cuenta():
    assert (
        partir_fees(
            _detalles(("ReferralFee", "0.0000"), ("FBAFees", "10.0000")),
            Decimal("10.0000"),
        )
        == "fee_incompatible"
    )


def test_partir_y_derivar_coinciden_en_mismo_arbol():
    from app.precio.objetivo import derivar_ref_fijo

    detalles = _detalles(("FBAFees", "10.0000"), ("ReferralFee", "5.0000"))
    variable, fijo = partir_fees(detalles, Decimal("15.0000"))
    _ref, fijo_derivado = derivar_ref_fijo(detalles, Decimal("15.0000"), Decimal("116.0000"))
    assert fijo == fijo_derivado
