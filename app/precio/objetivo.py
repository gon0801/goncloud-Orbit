"""Objetivo de precio por forma cerrada (REPRICING 01 A.2, S4 #3 y #11).

De `contribucion = I - C - F - L - R` con `I = P / d + E` (E es el envio
cobrado; `I = P` donde no hay impuesto al precio), `R = r * I`,
`F = ref * P + fijo` y `contribucion / I = goal` sale:

    P* = (C + fijo + L - E * (1 - r - goal)) / ((1 - r - goal) / d - ref)

Numerador o denominador <= 0 -> `goal_inalcanzable(margen_imposible)`, sin
dividir: nunca sale un precio objetivo de cero o negativo.

Las cotizaciones son `puerto.Cotizacion` con los fees ya partidos por
el adaptador: `ref1 = fees.variable / precio` y `fijo1 = fees.fijo`. La
conciliacion del arbol (`sum(final_fee) == total`) la valida quien construye
`Fees`; este modulo no vuelve a sumarla.

La maquina `paso` es pura: recibe las cotizaciones que YA existen (cero,
una o dos) y devuelve o bien `PideCotizacion(precio)` o bien el resultado
final. Nunca pide una tercera. `Fees.impuesto_pendiente` ->
`no_evaluado(impuesto_fee_pendiente)`; error ->
`no_evaluado(fee_error:<code>)`.

Redondeo (S4 #3 y #4): `P*` hacia arriba (`ROUND_CEILING`); el tope del
escalon `P_actual * (1 + escalon)` hacia abajo (`ROUND_FLOOR`) y el piso
hacia arriba.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from typing import TYPE_CHECKING

from app.estimacion_venta import DetalleFee
from app.precio.tipos import Importe, PideCotizacion, exigir_decimal

if TYPE_CHECKING:
    from app.precio.puerto import Cotizacion

__all__ = [
    "ErrorObjetivo",
    "ResultadoObjetivo",
    "derivar_ref_fijo",
    "precio_estrella",
    "margen_a_precio",
    "techo_centavo",
    "piso_centavo",
    "paso",
]

_CENTAVO = Decimal("0.01")


class ErrorObjetivo(Exception):
    """La forma cerrada no cierra: el motivo exacto viaja en el mensaje."""

    def __init__(self, motivo: str) -> None:
        super().__init__(motivo)
        self.motivo = motivo


@dataclass(frozen=True)
class ResultadoObjetivo:
    """Salida final de la maquina: verificado, no_evaluado o inalcanzable."""

    resultado: str
    motivo: str | None
    precio: Importe | None
    ref: Decimal
    fijo: Decimal

    def __post_init__(self) -> None:
        if self.resultado not in ("verificado", "no_evaluado", "goal_inalcanzable"):
            raise ValueError(f"resultado objetivo invalido: {self.resultado!r}")


def derivar_ref_fijo(
    detalles: tuple[DetalleFee, ...],
    fee_total: Decimal,
    p_cotizado: Decimal,
) -> tuple[Decimal, Decimal]:
    """`(ref, fijo)` desde `fee_details`; sin referral unico -> `ErrorObjetivo`."""
    exigir_decimal(fee_total, campo="fee_total")
    exigir_decimal(p_cotizado, campo="p_cotizado")
    referrals = [det for det in detalles if det.fee_type == "ReferralFee" and det.final_fee > 0]
    if len(referrals) != 1 or p_cotizado <= 0:
        raise ErrorObjetivo("fee_error:referral_ausente")
    ref = referrals[0].final_fee / p_cotizado
    return (ref, fee_total - referrals[0].final_fee)


def precio_estrella(
    costo: Decimal,
    fijo: Decimal,
    envio: Decimal,
    isr_tasa: Decimal,
    goal: Decimal,
    iva_divisor: Decimal,
    incluye_iva: bool,
    ref: Decimal,
    *,
    cobrado: Decimal,
) -> Decimal:
    """`P*` con ingreso `I = P/d + E`; sin P* <= 0 (`margen_imposible`)."""
    for campo, valor in (
        ("costo", costo),
        ("fijo", fijo),
        ("envio", envio),
        ("isr_tasa", isr_tasa),
        ("goal", goal),
        ("iva_divisor", iva_divisor),
        ("ref", ref),
        ("cobrado", cobrado),
    ):
        exigir_decimal(valor, campo=campo)
    divisor = iva_divisor if incluye_iva else Decimal(1)
    margen = Decimal(1) - isr_tasa - goal
    numerador = costo + fijo + envio - cobrado * margen
    denominador = margen / divisor - ref
    if numerador <= 0 or denominador <= 0:
        raise ErrorObjetivo("margen_imposible")
    return numerador / denominador


def margen_a_precio(
    precio: Decimal,
    costo: Decimal,
    ref: Decimal,
    fijo: Decimal,
    envio: Decimal,
    isr_tasa: Decimal,
    iva_divisor: Decimal,
    incluye_iva: bool,
    *,
    cobrado: Decimal,
) -> Decimal:
    """`m(P) = contribucion / I` con `I = P/d + E` y `F = ref * P + fijo`."""
    for campo, valor in (
        ("precio", precio),
        ("costo", costo),
        ("ref", ref),
        ("fijo", fijo),
        ("envio", envio),
        ("isr_tasa", isr_tasa),
        ("iva_divisor", iva_divisor),
        ("cobrado", cobrado),
    ):
        exigir_decimal(valor, campo=campo)
    divisor = iva_divisor if incluye_iva else Decimal(1)
    ingreso = precio / divisor + cobrado
    fees = ref * precio + fijo
    contribucion = ingreso - costo - fees - envio - isr_tasa * ingreso
    return contribucion / ingreso


def techo_centavo(precio: Decimal) -> Decimal:
    """Redondeo al centavo hacia arriba (S4 #3: `P*`; S4 #4: `P_goal`, piso)."""
    return exigir_decimal(precio, campo="precio").quantize(_CENTAVO, rounding=ROUND_CEILING)


def piso_centavo(precio: Decimal) -> Decimal:
    """Redondeo al centavo hacia abajo (S4 #3: tope del escalon)."""
    return exigir_decimal(precio, campo="precio").quantize(_CENTAVO, rounding=ROUND_FLOOR)


def _revisar_cotizacion(cot: Cotizacion, moneda: str) -> str | None:
    """Motivo exacto si la cotizacion no sirve; `None` si sirve.

    La moneda distinta revienta con `ValueError` a proposito: esa
    cotizacion la pide el propio motor, asi que es un invariante interno,
    no un dato malo de la fuente (r3-K1). El `error_code` ya llega con el
    prefijo `fee_error:` cuando corresponde (lo pone el adaptador); si no
    lo trae, se le antepone aqui una sola vez.
    """
    if cot.precio.moneda != moneda:
        raise ValueError(f"cotizacion en {cot.precio.moneda}, se esperaba {moneda}")
    if cot.error_code is not None:
        if cot.error_code.startswith("fee_error:"):
            return cot.error_code
        return f"fee_error:{cot.error_code}"
    assert cot.fees is not None
    if cot.fees.impuesto_pendiente:
        return "impuesto_fee_pendiente"
    return None


def paso(
    *,
    costo: Decimal,
    fijo: Decimal,
    envio: Decimal,
    isr_tasa: Decimal,
    goal: Decimal,
    iva_divisor: Decimal,
    incluye_iva: bool,
    ref: Decimal,
    moneda: str,
    tolerancia: Decimal,
    cotizaciones: tuple[Cotizacion, ...],
    cobrado: Decimal,
    fee_variable_multiplicador: Decimal = Decimal("1"),
) -> PideCotizacion | ResultadoObjetivo:
    """Un paso de la maquina de cotizaciones (cero, una o dos ya hechas)."""
    exigir_decimal(tolerancia, campo="tolerancia")
    exigir_decimal(cobrado, campo="cobrado")
    exigir_decimal(fee_variable_multiplicador, campo="fee_variable_multiplicador")
    if fee_variable_multiplicador < Decimal("1"):
        raise ValueError("fee_variable_multiplicador menor que 1")
    if len(cotizaciones) > 2:
        raise ValueError("la maquina nunca recibe mas de dos cotizaciones")
    for cot in cotizaciones:
        motivo = _revisar_cotizacion(cot, moneda)
        if motivo is not None:
            return ResultadoObjetivo("no_evaluado", motivo, None, ref, fijo)

    def estrella(fijo_: Decimal, ref_: Decimal) -> Decimal:
        return precio_estrella(
            costo, fijo_, envio, isr_tasa, goal, iva_divisor, incluye_iva, ref_, cobrado=cobrado
        )

    def margen(precio_: Decimal, ref_: Decimal, fijo_: Decimal) -> Decimal:
        return margen_a_precio(
            precio_, costo, ref_, fijo_, envio, isr_tasa, iva_divisor, incluye_iva, cobrado=cobrado
        )

    if not cotizaciones:
        try:
            p = estrella(fijo, ref)
        except ErrorObjetivo as exc:
            return ResultadoObjetivo("goal_inalcanzable", exc.motivo, None, ref, fijo)
        return PideCotizacion(Importe(techo_centavo(p), moneda), 1)
    primera = cotizaciones[0]
    assert primera.fees is not None
    ref1 = (primera.fees.variable.valor * fee_variable_multiplicador) / primera.precio.valor
    fijo1 = primera.fees.fijo.valor
    if abs(margen(primera.precio.valor, ref1, fijo1) - goal) <= tolerancia:
        return ResultadoObjetivo("verificado", None, primera.precio, ref1, fijo1)
    if len(cotizaciones) == 1:
        try:
            p = estrella(fijo1, ref1)
        except ErrorObjetivo as exc:
            return ResultadoObjetivo("goal_inalcanzable", exc.motivo, None, ref1, fijo1)
        return PideCotizacion(Importe(techo_centavo(p), moneda), 2)
    segunda = cotizaciones[1]
    assert segunda.fees is not None
    ref2 = (segunda.fees.variable.valor * fee_variable_multiplicador) / segunda.precio.valor
    fijo2 = segunda.fees.fijo.valor
    if abs(margen(segunda.precio.valor, ref2, fijo2) - goal) <= tolerancia:
        return ResultadoObjetivo("verificado", None, segunda.precio, ref2, fijo2)
    return ResultadoObjetivo("goal_inalcanzable", "fee_no_lineal", None, ref2, fijo2)
