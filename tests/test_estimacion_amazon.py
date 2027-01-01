"""Particion variable/fijo de comisiones (REPRICING 02 F.3).

`partir_fees` parte el arbol con el MISMO predicado que `derivar_ref_fijo`
(el tipo de comision con monto positivo unico): variable es ese detalle,
fijo es el resto. Vale para Amazon (`ReferralFee`) y MeLi (`SaleFee`).
"""

from __future__ import annotations

from decimal import Decimal

from app.estimacion_venta import DetalleFee, partir_fees


def _detalles(*pares: tuple[str, str]) -> tuple[DetalleFee, ...]:
    return tuple(DetalleFee(fee_type=tipo, final_fee=Decimal(monto)) for tipo, monto in pares)


def test_partir_referral_unico():
    variable, fijo = partir_fees(
        _detalles(("FBAFees", "10.0000"), ("ReferralFee", "5.0000")),
        Decimal("15.0000"),
        tipo="ReferralFee",
    )
    assert (variable, fijo) == (Decimal("5.0000"), Decimal("10.0000"))


def test_partir_solo_referral_fijo_cero():
    variable, fijo = partir_fees(
        _detalles(("ReferralFee", "5.0000")), Decimal("5.0000"), tipo="ReferralFee"
    )
    assert (variable, fijo) == (Decimal("5.0000"), Decimal("0.0000"))


def test_partir_arbol_us():
    variable, fijo = partir_fees(
        _detalles(
            ("ReferralFee", "4.5000"),
            ("VariableClosingFee", "0.3000"),
            ("PerItemFee", "1.8000"),
        ),
        Decimal("6.6000"),
        tipo="ReferralFee",
    )
    assert (variable, fijo) == (Decimal("4.5000"), Decimal("2.1000"))


def test_partir_sin_referral_da_motivo():
    assert (
        partir_fees(_detalles(("FBAFees", "10.0000")), Decimal("10.0000"), tipo="ReferralFee")
        == "fee_incompatible"
    )


def test_partir_dos_referrals_da_motivo():
    assert (
        partir_fees(
            _detalles(("ReferralFee", "5.0000"), ("ReferralFee", "1.0000")),
            Decimal("6.0000"),
            tipo="ReferralFee",
        )
        == "fee_incompatible"
    )


def test_partir_referral_cero_no_cuenta():
    assert (
        partir_fees(
            _detalles(("ReferralFee", "0.0000"), ("FBAFees", "10.0000")),
            Decimal("10.0000"),
            tipo="ReferralFee",
        )
        == "fee_incompatible"
    )


def test_partir_vale_para_salefee_de_meli():
    variable, fijo = partir_fees(
        _detalles(("SaleFee", "12.0000"), ("SaleFeeFixed", "3.0000")),
        Decimal("15.0000"),
        tipo="SaleFee",
    )
    assert (variable, fijo) == (Decimal("12.0000"), Decimal("3.0000"))
    assert (
        partir_fees(_detalles(("SaleFee", "12.0000")), Decimal("12.0000"), tipo="ReferralFee")
        == "fee_incompatible"
    )


def test_partir_y_derivar_coinciden_en_mismo_arbol():
    from app.precio.objetivo import derivar_ref_fijo

    detalles = _detalles(("FBAFees", "10.0000"), ("ReferralFee", "5.0000"))
    variable, fijo = partir_fees(detalles, Decimal("15.0000"), tipo="ReferralFee")
    _ref, fijo_derivado = derivar_ref_fijo(detalles, Decimal("15.0000"), Decimal("116.0000"))
    assert fijo == fijo_derivado
