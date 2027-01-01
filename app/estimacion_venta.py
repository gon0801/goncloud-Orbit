"""Calculador puro MARGEN ESTIMADO 01 A.4 — formula S3 sin IO.

Entrada congelada + politica versionada -> contribucion, porcentaje, componentes,
estado y motivos. Sin DB, HTTP ni imports del motor Ads.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

_MAX_DECIMALES = Decimal("0.0001")
_MAX_DINERO = Decimal(10) ** 10

EXCLUSIONES_FIJAS: tuple[str, ...] = (
    "ads",
    "reembolsos",
    "almacenamiento",
    "devoluciones",
    "costos_periodicos",
    "gastos_generales",
)

ESTADOS_DESACTUALIZADA = frozenset(
    {
        "oferta_desactualizada",
        "oferta_futura",
        "costo_desactualizado",
        "costo_no_vigente",
    }
)

# REPRICING 02 0.a: la estimacion es duena de sus motivos. Todo literal que
# emitan los modulos de estimacion vive aqui; el motor arma su vocabulario de
# `no_evaluado` con este conjunto mas los suyos. Una prueba recorre los
# literales con ast y exige el superconjunto: un motivo nuevo ya no puede
# caer en `estimacion_motivo_desconocido` sin que esa prueba falle.
MOTIVOS_ESTIMACION: tuple[str, ...] = (
    "costo_ambiguo",
    "costo_ausente",
    "costo_base_fiscal_ausente",
    "costo_desactualizado",
    "costo_impuesto_incompatible",
    "costo_invalido",
    "costo_no_vigente",
    "envio_sin_historia",
    "fee_ausente",
    "fee_incompatible",
    "fee_invalido",
    "fee_item_error",
    "fee_no_disponible",
    "fee_universo_no_soportado",
    "fx_ausente",
    "fx_desactualizado",
    "fx_direccion_invalida",
    "fx_tasa_invalida",
    "identidad_ambigua",
    "impuesto_fee_pendiente",
    "logistica_fbm_pendiente",
    "oferta_ausente",
    "oferta_desactualizada",
    "oferta_futura",
    "politica_ambigua",
    "politica_ausente",
    "politica_invalida",
    "politica_no_vigente",
    "precio_ausente",
    "precio_invalido",
    "universo_no_soportado",
    "us_sin_politica_prospectiva",
    "valoracion_desactualizada",
    # Variantes vivas fuera de los miembros mapeados (un PUT en MeLi las borraria).
    "variantes_sin_mapear",
)


@dataclass(frozen=True)
class PoliticaCalculo:
    politica_version_id: int | None
    label: str
    universo: str
    formula_version: str
    settings: dict[str, Any]
    valid_from: date
    valid_to: date | None
    created_at: datetime | None


@dataclass(frozen=True)
class ReglasPolitica:
    """Parametros fiscales/logisticos de `PoliticaCalculo` validados una sola vez."""

    es_s4: bool
    precio_incluye_iva: bool
    iva_divisor: Decimal
    isr_tasa: Decimal
    ret_iva_tasa: Decimal
    mult_ref: Decimal
    logistica_base: Decimal


@dataclass(frozen=True)
class DetalleFee:
    fee_type: str
    final_fee: Decimal
    tax_amount: Decimal | None = None
    included_fee_details: tuple[DetalleFee, ...] = ()


def _parse_decimal_estricto(raw: Any, *, campo: str) -> Decimal:
    if raw is None:
        raise ValueError(f"{campo} ausente")
    try:
        return Decimal(str(raw))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"{campo} invalido") from exc


def detalle_fee_desde_json(
    raw: Any,
    *,
    estricto: bool = True,
    con_hijos: bool = True,
) -> DetalleFee:
    """Parser canonico de un nodo JSON de `fee_details` a `DetalleFee`."""
    if not isinstance(raw, dict):
        raise ValueError("fee_detalle no es objeto")
    if estricto:
        fee_type = raw.get("fee_type")
        if not isinstance(fee_type, str) or not fee_type.strip():
            raise ValueError("fee_type invalido")
        final_fee = _parse_decimal_estricto(raw.get("final_fee"), campo="final_fee")
        validar_dinero(final_fee, campo="final_fee", positivo=False, permitir_cero=True)
        tax_raw = raw.get("tax_amount") if con_hijos else None
        tax_amount: Decimal | None = None
        if tax_raw is not None:
            tax_amount = _parse_decimal_estricto(tax_raw, campo="tax_amount")
            validar_dinero(tax_amount, campo="tax_amount", positivo=False, permitir_cero=True)
        incluidos_raw = raw.get("included_fee_details") if con_hijos else []
        if incluidos_raw is None:
            incluidos_raw = []
        if not isinstance(incluidos_raw, list):
            raise ValueError("included_fee_details invalido")
        incluidos = tuple(
            detalle_fee_desde_json(inc, estricto=True, con_hijos=True) for inc in incluidos_raw
        )
        return DetalleFee(
            fee_type=fee_type,
            final_fee=final_fee,
            tax_amount=tax_amount,
            included_fee_details=incluidos,
        )
    try:
        tasa_raw = raw.get("tax_amount") if con_hijos else None
        hijos_raw = (raw.get("included_fee_details") or ()) if con_hijos else ()
        return DetalleFee(
            fee_type=raw["fee_type"],
            final_fee=Decimal(str(raw["final_fee"])),
            tax_amount=None if tasa_raw is None else Decimal(str(tasa_raw)),
            included_fee_details=tuple(
                detalle_fee_desde_json(hijo, estricto=False, con_hijos=True) for hijo in hijos_raw
            ),
        )
    except (KeyError, InvalidOperation, ValueError, TypeError) as exc:
        raise ValueError(f"detalle de fee invalido: {raw!r}") from exc


def detalles_fee_desde_json(
    fee_details: Any,
    *,
    estricto: bool = True,
    con_hijos: bool = True,
) -> tuple[DetalleFee, ...]:
    """Convierte una lista JSON `fee_details` en tupla de `DetalleFee`."""
    if fee_details is None:
        return ()
    if not isinstance(fee_details, list):
        raise ValueError("fee_details no es lista")
    return tuple(
        detalle_fee_desde_json(raw, estricto=estricto, con_hijos=con_hijos) for raw in fee_details
    )


def detalle_fee_a_json(detalle: DetalleFee) -> dict[str, Any]:
    """Serializa `DetalleFee` a diccionario JSON deterministico."""
    return {
        "fee_type": detalle.fee_type,
        "final_fee": str(detalle.final_fee),
        "tax_amount": str(detalle.tax_amount) if detalle.tax_amount is not None else None,
        "included_fee_details": [
            detalle_fee_a_json(incluido) for incluido in detalle.included_fee_details
        ],
    }


def partir_fees(
    detalles: Sequence[DetalleFee], fee_total: Decimal, *, tipo: str
) -> tuple[Decimal, Decimal] | str:
    """`(variable, fijo)` desde el arbol; sin un `tipo` positivo unico, `fee_incompatible`.

    Variable es el unico detalle de `tipo` con monto positivo (top-level, igual
    que `derivar_ref_fijo` para `ReferralFee`); fijo es `total - variable`.
    """
    variables = [det for det in detalles if det.fee_type == tipo and det.final_fee > 0]
    if len(variables) != 1:
        return "fee_incompatible"
    return (variables[0].final_fee, fee_total - variables[0].final_fee)


@dataclass(frozen=True)
class ComponenteEconomico:
    nombre: str
    importe_original: Decimal | None = None
    moneda_original: str | None = None
    importe_normalizado: Decimal | None = None
    moneda_normalizada: str | None = None
    tasa: Decimal | None = None
    fecha: date | None = None
    fuente: str | None = None
    pertenece_a_total: bool = True


@dataclass(frozen=True)
class EntradaCalculo:
    precio_bruto: Decimal | None
    precio_moneda: str | None
    costo_original: Decimal | None
    costo_moneda: str | None
    fee_total: Decimal | None
    costo_includes_tax: bool | None = None
    fee_detalles: tuple[DetalleFee, ...] = ()
    fee_estado: str | None = None
    fx_rate: Decimal | None = None
    fx_rate_date: date | None = None
    fx_base: str | None = None
    fx_quote: str | None = None
    fx_source: str | None = None
    moneda_base: str | None = None
    motivos_entrada: tuple[str, ...] = ()
    # REPRICING 02 F.3: logistica YA resuelta por el universo (el importe en
    # moneda_base para la formula). None solo con motivo en motivos_entrada;
    # disponible sin logistica es bug. `envio_cobrado` (B.2) es el envio que
    # paga el cliente; None = el universo no cobra envio (MX y MeLi).
    logistica: Decimal | None = None
    logistica_origen: str | None = None
    envio_cobrado: Decimal | None = None


@dataclass(frozen=True)
class ResultadoCalculo:
    estado: str
    motivos: tuple[str, ...]
    contribucion: Decimal | None
    contribucion_pct: Decimal | None
    moneda: str | None
    componentes: tuple[ComponenteEconomico, ...]
    exclusiones: tuple[str, ...]
    ingreso_normalizado: Decimal | None = None
    logistica: Decimal | None = None
    isr: Decimal | None = None
    retencion_iva: Decimal | None = None


def validar_dinero(
    valor: Decimal,
    *,
    campo: str,
    positivo: bool = True,
    permitir_cero: bool = False,
) -> Decimal:
    """Decimal finito dentro de NUMERIC(14,4); positivo si se exige."""
    if not isinstance(valor, Decimal):
        raise ValueError(f"{campo} debe ser Decimal")
    if not valor.is_finite():
        raise ValueError(f"{campo} no finito")
    if abs(valor) >= _MAX_DINERO:
        raise ValueError(f"{campo} fuera de rango NUMERIC(14,4)")
    try:
        cuantizado = valor.quantize(_MAX_DECIMALES)
    except InvalidOperation as exc:
        raise ValueError(f"{campo} fuera de rango NUMERIC(14,4)") from exc
    if valor != cuantizado:
        raise ValueError(f"{campo} excede 4 decimales")
    if positivo and cuantizado <= 0:
        raise ValueError(f"{campo} no positivo")
    if not positivo and not permitir_cero and cuantizado < 0:
        raise ValueError(f"{campo} negativo")
    if permitir_cero and cuantizado < 0:
        raise ValueError(f"{campo} negativo")
    return cuantizado


def _decimal_setting(settings: dict[str, Any], clave: str) -> Decimal:
    raw = settings.get(clave)
    if raw is None:
        raise ValueError(f"politica sin {clave}")
    return Decimal(str(raw))


def _cuantizar_frontera(valor: Decimal) -> Decimal:
    return valor.quantize(_MAX_DECIMALES)


def _validar_tasa_no_negativa(valor: Decimal, *, campo: str) -> Decimal:
    if not valor.is_finite():
        raise ValueError(f"{campo} no finito")
    if abs(valor) >= _MAX_DINERO:
        raise ValueError(f"{campo} fuera de rango")
    if valor < 0:
        raise ValueError(f"{campo} negativo")
    return valor


def _tiene_tax_amount(detalle: DetalleFee) -> bool:
    if detalle.tax_amount is not None and detalle.tax_amount != Decimal("0"):
        return True
    return any(_tiene_tax_amount(h) for h in detalle.included_fee_details)


def _suma_final_fee_top_level(detalles: tuple[DetalleFee, ...]) -> Decimal:
    return sum((d.final_fee for d in detalles), Decimal("0"))


def _validar_fee_detalles(
    fee_total: Decimal | None,
    detalles: tuple[DetalleFee, ...],
    *,
    fee_estado: str | None,
) -> str | None:
    if fee_total is None:
        return None
    if fee_estado != "success":
        return None
    try:
        total = validar_dinero(fee_total, campo="fee_total", positivo=False, permitir_cero=True)
    except ValueError:
        return "fee_invalido"

    def validar_detalle(det: DetalleFee) -> bool:
        try:
            validar_dinero(det.final_fee, campo="fee_detalle", positivo=False, permitir_cero=True)
            if det.tax_amount is not None:
                validar_dinero(
                    det.tax_amount,
                    campo="fee_tax_amount",
                    positivo=False,
                    permitir_cero=True,
                )
        except ValueError:
            return False
        return all(validar_detalle(inc) for inc in det.included_fee_details)

    if not all(validar_detalle(det) for det in detalles):
        return "fee_incompatible"
    if not detalles:
        return "fee_incompatible"
    suma_top = _suma_final_fee_top_level(detalles)
    if suma_top != total:
        return "fee_incompatible"
    return None


def multiplicador_referral_fee(politica: PoliticaCalculo | None) -> Decimal:
    """Multiplicador fiscal de ReferralFee en la politica (`1` en S3 o sin ajuste)."""
    if politica is None or politica.formula_version != "S4":
        return Decimal("1")
    return _decimal_setting(politica.settings, "referral_fee_iva_multiplicador")


def fee_variable_efectivo(
    fee_variable: Decimal | None,
    politica: PoliticaCalculo | None,
) -> Decimal | None:
    """Escala la parte variable de la comision segun la politica vigente (fail-closed)."""
    if fee_variable is None or politica is None or politica.formula_version != "S4":
        return fee_variable
    try:
        mult = _decimal_setting(politica.settings, "referral_fee_iva_multiplicador")
    except (ValueError, InvalidOperation):
        return None
    if not mult.is_finite() or mult < Decimal("1") or mult >= _MAX_DINERO:
        return None
    if mult == Decimal("1"):
        return fee_variable
    return _cuantizar_frontera(fee_variable * mult)


def parsear_politica(
    politica: PoliticaCalculo,
    fecha: date,
    *,
    universo_esperado: str | None = None,
) -> tuple[ReglasPolitica | None, str | None]:
    """Valida y parsea una sola vez los settings de `PoliticaCalculo`."""
    if politica.valid_from > fecha:
        return None, "politica_no_vigente"
    if politica.valid_to is not None and politica.valid_to <= fecha:
        return None, "politica_no_vigente"
    if universo_esperado is not None and politica.universo != universo_esperado:
        return None, "politica_invalida"
    if politica.formula_version not in ("S3", "S4"):
        return None, "politica_invalida"
    settings = politica.settings
    precio_incluye_iva = settings.get("precio_incluye_iva")
    if precio_incluye_iva not in (True, False):
        return None, "politica_invalida"
    if settings.get("fee_tax_amount_requiere_politica") is not True:
        return None, "politica_invalida"
    es_s4 = politica.formula_version == "S4"
    try:
        divisor = _decimal_setting(settings, "iva_divisor")
        if not divisor.is_finite() or divisor <= 0 or divisor >= _MAX_DINERO:
            return None, "politica_invalida"
        isr_tasa = _validar_tasa_no_negativa(
            _decimal_setting(settings, "isr_tasa"), campo="isr_tasa"
        )
        logistica = _validar_tasa_no_negativa(
            _decimal_setting(settings, "logistica"), campo="logistica"
        )
        validar_dinero(isr_tasa, campo="isr_tasa", positivo=False, permitir_cero=True)
        validar_dinero(logistica, campo="logistica", positivo=False, permitir_cero=True)
        if not es_s4:
            ret_iva = _validar_tasa_no_negativa(
                _decimal_setting(settings, "retencion_iva_reconciliacion"),
                campo="retencion_iva_reconciliacion",
            )
            validar_dinero(
                ret_iva, campo="retencion_iva_reconciliacion", positivo=False, permitir_cero=True
            )
            mult_ref = Decimal("1")
        else:
            ret_iva = _validar_tasa_no_negativa(
                _decimal_setting(settings, "retencion_iva_tasa"),
                campo="retencion_iva_tasa",
            )
            validar_dinero(ret_iva, campo="retencion_iva_tasa", positivo=False, permitir_cero=True)
            mult_ref = _decimal_setting(settings, "referral_fee_iva_multiplicador")
            if not mult_ref.is_finite() or mult_ref < Decimal("1") or mult_ref >= _MAX_DINERO:
                return None, "politica_invalida"
            validar_dinero(
                mult_ref,
                campo="referral_fee_iva_multiplicador",
                positivo=True,
                permitir_cero=False,
            )
        if logistica == Decimal("0"):
            sem = settings.get("logistica_semantica")
            if not isinstance(sem, str) or not sem.strip():
                return None, "politica_invalida"
    except (ValueError, InvalidOperation):
        return None, "politica_invalida"
    return (
        ReglasPolitica(
            es_s4=es_s4,
            precio_incluye_iva=bool(precio_incluye_iva),
            iva_divisor=divisor,
            isr_tasa=isr_tasa,
            ret_iva_tasa=ret_iva,
            mult_ref=mult_ref,
            logistica_base=logistica,
        ),
        None,
    )


def _validar_politica(
    politica: PoliticaCalculo,
    fecha: date,
    *,
    universo_esperado: str | None = None,
) -> str | None:
    return parsear_politica(politica, fecha, universo_esperado=universo_esperado)[1]


def _normalizar_costo(
    entrada: EntradaCalculo,
    moneda_venta: str,
    motivos: list[str],
    componentes: list[ComponenteEconomico],
) -> Decimal | None:
    if entrada.costo_original is None or entrada.costo_moneda is None:
        motivos.append("costo_ausente")
        return None
    try:
        costo_orig = validar_dinero(entrada.costo_original, campo="costo", positivo=True)
    except ValueError:
        motivos.append("costo_invalido")
        return None

    if entrada.costo_includes_tax is not False:
        motivos.append(
            "costo_impuesto_incompatible"
            if entrada.costo_includes_tax is True
            else "costo_base_fiscal_ausente"
        )

    componentes.append(
        ComponenteEconomico(
            nombre="costo_original",
            importe_original=costo_orig,
            moneda_original=entrada.costo_moneda,
        )
    )

    if entrada.costo_moneda == moneda_venta:
        componentes.append(
            ComponenteEconomico(
                nombre="costo_normalizado",
                importe_original=costo_orig,
                moneda_original=entrada.costo_moneda,
                importe_normalizado=costo_orig,
                moneda_normalizada=moneda_venta,
            )
        )
        return costo_orig

    if entrada.fx_rate is None or entrada.fx_base is None or entrada.fx_quote is None:
        if "fx_ausente" not in motivos:
            motivos.append("fx_ausente")
        return None
    if entrada.fx_base != moneda_venta or entrada.fx_quote != entrada.costo_moneda:
        motivos.append("fx_direccion_invalida")
        return None
    tasa = entrada.fx_rate
    if (
        not isinstance(tasa, Decimal)
        or not tasa.is_finite()
        or tasa <= 0
        or tasa >= Decimal(10) ** 10
        or tasa != tasa.quantize(Decimal("0.00000001"))
    ):
        motivos.append("fx_tasa_invalida")
        return None

    costo_norm_exacto = costo_orig / tasa
    costo_norm = _cuantizar_frontera(costo_norm_exacto)
    componentes.append(
        ComponenteEconomico(
            nombre="fx",
            tasa=tasa.quantize(Decimal("0.00000001")),
            fecha=entrada.fx_rate_date,
            fuente=entrada.fx_source,
            moneda_original=entrada.costo_moneda,
            moneda_normalizada=moneda_venta,
        )
    )
    componentes.append(
        ComponenteEconomico(
            nombre="costo_normalizado",
            importe_original=costo_orig,
            moneda_original=entrada.costo_moneda,
            importe_normalizado=costo_norm,
            moneda_normalizada=moneda_venta,
            tasa=tasa.quantize(Decimal("0.00000001")),
            fecha=entrada.fx_rate_date,
            fuente=entrada.fx_source,
        )
    )
    return costo_norm_exacto


def _normalizar_ingreso(
    entrada: EntradaCalculo,
    reglas: ReglasPolitica,
    moneda_venta: str | None,
    motivos: list[str],
    componentes: list[ComponenteEconomico],
) -> tuple[Decimal | None, Decimal | None, Decimal | None, str | None]:
    if entrada.precio_bruto is None or entrada.precio_moneda is None:
        motivos.append("precio_ausente")
        return None, None, None, moneda_venta
    try:
        precio = validar_dinero(entrada.precio_bruto, campo="precio", positivo=True)
    except ValueError:
        motivos.append("precio_invalido")
        return None, None, None, moneda_venta
    componentes.append(
        ComponenteEconomico(
            nombre="precio_bruto",
            importe_original=precio,
            moneda_original=entrada.precio_moneda,
            importe_normalizado=precio,
            moneda_normalizada=entrada.precio_moneda,
        )
    )
    if reglas.precio_incluye_iva:
        base_fiscal_exacta = precio / reglas.iva_divisor
        ingreso_exacto = precio if reglas.es_s4 else base_fiscal_exacta
    else:
        base_fiscal_exacta = precio
        ingreso_exacto = precio
    moneda_out = moneda_venta or entrada.precio_moneda
    envio_cobrado: Decimal | None = None
    if entrada.envio_cobrado is not None:
        envio_cobrado = validar_dinero(
            entrada.envio_cobrado, campo="envio_cobrado", positivo=False, permitir_cero=True
        )
        ingreso_exacto = ingreso_exacto + envio_cobrado
        base_fiscal_exacta = base_fiscal_exacta + envio_cobrado
    ingreso = _cuantizar_frontera(ingreso_exacto)
    componentes.append(
        ComponenteEconomico(
            nombre="ingreso_normalizado",
            importe_normalizado=ingreso,
            moneda_normalizada=moneda_out,
        )
    )
    if envio_cobrado is not None:
        componentes.append(
            ComponenteEconomico(
                nombre="envio_cobrado",
                importe_normalizado=_cuantizar_frontera(envio_cobrado),
                moneda_normalizada=moneda_out,
            )
        )
    return ingreso_exacto, ingreso, base_fiscal_exacta, moneda_out


def _normalizar_fee(
    entrada: EntradaCalculo,
    mult_ref: Decimal,
    moneda_venta: str | None,
    motivos: list[str],
    componentes: list[ComponenteEconomico],
) -> Decimal | None:
    if entrada.fee_total is None or entrada.fee_estado != "success":
        # Con `fee_no_disponible` no se suma `fee_ausente`: el escenario
        # dejaria de ser "sin noticia" y borraria el margen anterior.
        if "fee_no_disponible" not in motivos:
            motivos.append("fee_ausente")
        return None
    for det in entrada.fee_detalles:
        if _tiene_tax_amount(det):
            motivos.append("impuesto_fee_pendiente")
            break
    motivo_fee_det = _validar_fee_detalles(
        entrada.fee_total, entrada.fee_detalles, fee_estado=entrada.fee_estado
    )
    if motivo_fee_det:
        motivos.append(motivo_fee_det)
    try:
        fee_raw = validar_dinero(
            entrada.fee_total, campo="fee_total", positivo=False, permitir_cero=True
        )
    except ValueError:
        motivos.append("fee_invalido")
        return None

    fee_iva_extra: Decimal | None = None
    if mult_ref > Decimal("1"):
        referrals = [
            det
            for det in entrada.fee_detalles
            if det.fee_type == "ReferralFee" and det.final_fee > 0
        ]
        if len(referrals) != 1:
            motivos.append("fee_incompatible")
            return None
        fee_iva_extra_exacto = referrals[0].final_fee * (mult_ref - Decimal("1"))
        fee_exacto = fee_raw + fee_iva_extra_exacto
        fee = _cuantizar_frontera(fee_exacto)
        fee_iva_extra = _cuantizar_frontera(fee_iva_extra_exacto)
    else:
        fee_exacto = fee_raw
        fee = fee_raw

    if fee_iva_extra is not None:
        componentes.append(
            ComponenteEconomico(
                nombre="fee_total",
                importe_original=fee_raw,
                moneda_original=moneda_venta,
                importe_normalizado=fee,
                moneda_normalizada=moneda_venta,
                tasa=mult_ref,
            )
        )
        componentes.append(
            ComponenteEconomico(
                nombre="fee_iva_referral",
                importe_normalizado=fee_iva_extra,
                moneda_normalizada=moneda_venta,
                tasa=mult_ref - Decimal("1"),
                pertenece_a_total=False,
            )
        )
    else:
        componentes.append(
            ComponenteEconomico(
                nombre="fee_total",
                importe_normalizado=fee,
                moneda_normalizada=moneda_venta,
            )
        )
    for det in entrada.fee_detalles:
        componentes.append(
            ComponenteEconomico(
                nombre=f"fee_detalle:{det.fee_type}",
                importe_normalizado=det.final_fee,
                moneda_normalizada=moneda_venta,
                pertenece_a_total=False,
            )
        )
    return fee_exacto


def calcular_contribucion(
    entrada: EntradaCalculo,
    politica: PoliticaCalculo,
    *,
    valoracion_date: date,
    universo_esperado: str | None = None,
) -> ResultadoCalculo:
    """Formula S3 (neto de IVA) o S4 (caja real: P - C - F_eff - L - ISR - RetIVA)."""
    motivos: list[str] = list(entrada.motivos_entrada)
    componentes: list[ComponenteEconomico] = []
    exclusiones = EXCLUSIONES_FIJAS

    reglas, motivo_pol = parsear_politica(
        politica, valoracion_date, universo_esperado=universo_esperado
    )
    if motivo_pol:
        motivos.append(motivo_pol)

    if "identidad_ambigua" in motivos:
        return ResultadoCalculo(
            estado="identidad_ambigua",
            motivos=tuple(dict.fromkeys(motivos)),
            contribucion=None,
            contribucion_pct=None,
            moneda=None,
            componentes=tuple(componentes),
            exclusiones=exclusiones,
        )

    if any(m in ESTADOS_DESACTUALIZADA for m in motivos):
        return ResultadoCalculo(
            estado="desactualizada",
            motivos=tuple(dict.fromkeys(motivos)),
            contribucion=None,
            contribucion_pct=None,
            moneda=None,
            componentes=tuple(componentes),
            exclusiones=exclusiones,
        )

    if motivo_pol or reglas is None:
        return ResultadoCalculo(
            estado="incompleta",
            motivos=tuple(dict.fromkeys(motivos)),
            contribucion=None,
            contribucion_pct=None,
            moneda=None,
            componentes=tuple(componentes),
            exclusiones=exclusiones,
        )

    es_s4 = reglas.es_s4
    moneda_venta = entrada.moneda_base or entrada.precio_moneda
    ingreso_exacto, ingreso, base_fiscal_exacta, moneda_venta = _normalizar_ingreso(
        entrada, reglas, moneda_venta, motivos, componentes
    )
    fee_exacto = _normalizar_fee(entrada, reglas.mult_ref, moneda_venta, motivos, componentes)
    costo_exacto = _normalizar_costo(entrada, moneda_venta or "", motivos, componentes)

    # L resuelta por el universo; None con motivo bloquea abajo.
    logistica = entrada.logistica

    isr_exacto: Decimal | None = None
    isr: Decimal | None = None
    ret_iva_exacto: Decimal | None = None
    ret_iva: Decimal | None = None
    if base_fiscal_exacta is not None:
        isr_exacto = base_fiscal_exacta * reglas.isr_tasa
        isr = _cuantizar_frontera(isr_exacto)
        ret_iva_exacto = base_fiscal_exacta * reglas.ret_iva_tasa
        ret_iva = _cuantizar_frontera(ret_iva_exacto)
        if logistica is not None:
            componentes.append(
                ComponenteEconomico(
                    nombre="logistica",
                    importe_normalizado=_cuantizar_frontera(logistica),
                    moneda_normalizada=moneda_venta,
                    fuente=entrada.logistica_origen,
                )
            )
        componentes.append(
            ComponenteEconomico(
                nombre="isr",
                importe_normalizado=isr,
                moneda_normalizada=moneda_venta,
            )
        )
        componentes.append(
            ComponenteEconomico(
                nombre="retencion_iva" if es_s4 else "retencion_iva_conciliacion",
                importe_normalizado=ret_iva,
                moneda_normalizada=moneda_venta,
                pertenece_a_total=es_s4,
            )
        )

    if motivos:
        return ResultadoCalculo(
            estado="incompleta",
            motivos=tuple(dict.fromkeys(motivos)),
            contribucion=None,
            contribucion_pct=None,
            moneda=None,
            componentes=tuple(componentes),
            exclusiones=exclusiones,
            ingreso_normalizado=ingreso,
            logistica=logistica,
            isr=isr,
            retencion_iva=ret_iva if es_s4 else None,
        )

    if logistica is None:
        raise ValueError("entrada.logistica ausente en escenario disponible")
    logistica = validar_dinero(logistica, campo="logistica", positivo=False, permitir_cero=True)
    assert (
        ingreso_exacto is not None
        and costo_exacto is not None
        and fee_exacto is not None
        and moneda_venta
    )

    ret_iva_resta = (ret_iva_exacto or Decimal("0")) if es_s4 else Decimal("0")
    contrib_exacto = (
        ingreso_exacto
        - costo_exacto
        - fee_exacto
        - logistica
        - (isr_exacto or Decimal("0"))
        - ret_iva_resta
    )
    contrib = _cuantizar_frontera(contrib_exacto)
    pct = _cuantizar_frontera(contrib_exacto * Decimal("100") / ingreso_exacto)

    return ResultadoCalculo(
        estado="disponible",
        motivos=(),
        contribucion=contrib,
        contribucion_pct=pct,
        moneda=moneda_venta,
        componentes=tuple(componentes),
        exclusiones=exclusiones,
        ingreso_normalizado=ingreso,
        logistica=logistica,
        isr=isr,
        retencion_iva=ret_iva if es_s4 else None,
    )
