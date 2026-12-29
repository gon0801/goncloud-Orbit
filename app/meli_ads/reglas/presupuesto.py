"""`subir_presupuesto` (campana).

`active`, `budget > 0`, >= 25 dias con observacion en los ultimos 30, topo >=
90 % del presupuesto del dia en >= 70 % de los dias observados (con el `budget`
historico de cada dia cuando existe) y en >= 5 de los ultimos 7 dias, `ACoS 30d`
<= `acos_target` (si existe) y `ACoS 30d < margen_ponderado_ventas_30d` con
cobertura >= 80 %. Sugiere `+20 %` redondeado a entero MXN.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from app.meli_ads.metricas import (
    acos_pct,
    campana_de,
    margen_ponderado_ventas,
    nombre_campana,
    observados,
    suma,
)
from app.meli_ads.reglas.base import (
    COBERTURA_MARGEN_MIN,
    Pedido,
    Previo,
    Regla,
    Tarjeta,
    cierra_si_no_se_cumple,
    margen_de_tarjeta,
    num,
    obsoleta_por_condicion,
    pct,
    pesos,
    texto,
)
from app.meli_ads.tipos import (
    CIERRE_APLICADA,
    Campana,
    Entrada,
    MetricaDia,
    Observacion,
    PropuestaAbierta,
    PropuestaNueva,
)

PASO_PRESUPUESTO = Decimal("0.20")
TOPADO_PCT = Decimal("0.90")
TOPADO_DIAS_RATIO = Decimal("0.70")
TOPADO_DIAS_ULTIMA_SEMANA = 5
DIAS_OBSERVADOS_PRESUPUESTO = 25
SUBIDA_OBSERVADA = Decimal("1.10")

_ACCION = "Sube el presupuesto diario en Mercado Libre Ads"


@dataclass(frozen=True)
class Medida:
    entidad_id: str
    campana: Campana | None
    dias: tuple[MetricaDia, ...]
    cost: Decimal | None
    ventas: Decimal | None
    acos: Decimal | None
    # Ponderado y crudo; `None` sin margen disponible o sin ventas.
    margen: Decimal | None
    cobertura: Decimal | None
    # `None` sin presupuesto o sin dias observados.
    topados: int | None
    topados_semana: int
    dias_semana: int
    nuevo: Decimal | None


def _topados(dias: tuple[MetricaDia, ...], budget: Decimal) -> int:
    return sum(
        1
        for dia in dias
        if (tope := budget if dia.budget_dia is None else dia.budget_dia) > 0
        and dia.cost >= TOPADO_PCT * tope
    )


def mide(entrada: Entrada, entidad_id: str, pedido: Pedido | None, previo: Previo) -> Medida:
    campana = campana_de(entrada, entidad_id)
    dias = () if campana is None else tuple(observados(campana.dias))
    cost = suma(dias, "cost")
    ventas = suma(dias, "total_amount")
    margen = cobertura = None
    if entrada.margen_disponible and ventas is not None and ventas > 0:
        margen, cobertura = margen_ponderado_ventas(
            entidad_id, entrada.anuncios, entrada.margenes, ventas_campana=ventas
        )
    budget = None if campana is None else campana.budget
    # Los cinco de siete son DIAS CALENDARIO: un hueco reciente no deja que un
    # tope viejo justifique el aumento.
    inicio_semana = entrada.fecha_corte - dt.timedelta(days=6)
    semana = tuple(dia for dia in dias if inicio_semana <= dia.fecha <= entrada.fecha_corte)
    nuevo = None
    if budget is not None:
        nuevo = (budget * (Decimal(1) + PASO_PRESUPUESTO)).quantize(
            Decimal("1"), rounding=ROUND_HALF_UP
        )
    return Medida(
        entidad_id=entidad_id,
        campana=campana,
        dias=dias,
        cost=cost,
        ventas=ventas,
        acos=acos_pct(cost, ventas),
        margen=margen,
        cobertura=cobertura,
        topados=None if budget is None or not dias else _topados(dias, budget),
        topados_semana=0 if budget is None else _topados(semana, budget),
        dias_semana=len(semana),
        nuevo=nuevo,
    )


def evalua(entrada: Entrada, m: Medida) -> str | None:
    # Igual que en la inclusion: un rechazo COMPROBADO (ACoS sobre el objetivo
    # o sobre el margen) gana sobre un motivo indeterminado (semana incompleta,
    # margen no disponible). El indeterminado se guarda y solo se devuelve si
    # no hay nada definitivo.
    indeterminado = None if entrada.margen_disponible else "margen_no_disponible"
    campana = m.campana
    if campana is None or campana.status != "active":
        return "campana_no_activa"
    if campana.budget is None or campana.budget <= 0:
        return "sin_presupuesto"
    if len(m.dias) < DIAS_OBSERVADOS_PRESUPUESTO:
        return "cobertura_insuficiente"
    if m.cost is None or m.ventas is None:
        return "dato_faltante"
    if Decimal(m.topados) / Decimal(len(m.dias)) < TOPADO_DIAS_RATIO:
        return "no_topa_presupuesto"
    # ACoS y margen primero: son rechazos definitivos cuando se pueden medir.
    if m.acos is None:
        return "sin_ventas"
    if campana.acos_target is not None and m.acos > campana.acos_target:
        return "acos_sobre_target"
    if entrada.margen_disponible:
        if m.margen is None:
            indeterminado = indeterminado or "margen_campana_no_disponible"
        elif m.cobertura < COBERTURA_MARGEN_MIN:
            indeterminado = indeterminado or "cobertura_margen_baja"
        elif m.acos >= m.margen:
            return "acos_sobre_margen"
    if m.topados_semana < TOPADO_DIAS_ULTIMA_SEMANA:
        # Un dia sin observacion no prueba un tope, pero tampoco lo descarta:
        # si el maximo posible aun alcanza el umbral, la semana esta
        # INCOMPLETA (no se abre nada, pero tampoco se caduca).
        sin_observar = max(0, 7 - m.dias_semana)
        if m.topados_semana + sin_observar >= TOPADO_DIAS_ULTIMA_SEMANA:
            return indeterminado or "semana_incompleta"
        return "no_topa_ultima_semana"
    if indeterminado is not None or m.margen is None:
        return indeterminado or "margen_campana_no_disponible"
    return None


def abre(entrada: Entrada, m: Medida) -> PropuestaNueva:
    campana = m.campana
    return PropuestaNueva(
        tipo="subir_presupuesto",
        nivel="campaign",
        entidad_id=m.entidad_id,
        titulo=f"Subir presupuesto de {campana.nombre or m.entidad_id}",
        accion_humana=_ACCION,
        resumen=(
            f"La campaña topa su presupuesto y su ACoS ({m.acos} %) queda bajo el"
            f" margen ponderado por ventas ({m.margen} %)."
        ),
        dinero_en_juego=m.nuevo,
        snapshot_antes={
            "budget": str(campana.budget),
            "acos_target": texto(campana.acos_target),
            "status": campana.status,
        },
        valores_sugeridos={"budget": str(m.nuevo), "paso_pct": str(PASO_PRESUPUESTO * 100)},
        contexto={
            "acos_30d": str(m.acos),
            "margen_ponderado": str(m.margen),
            "cobertura_ventas": str(m.cobertura),
            "dias_observados": len(m.dias),
            "dias_topados": m.topados,
            "cost_30d": str(m.cost),
            "ventas_30d": str(m.ventas),
        },
    )


def refresca(entrada: Entrada, m: Medida) -> Tarjeta:
    margen, cobertura = margen_de_tarjeta(entrada, m.margen, m.cobertura)
    budget = None if m.campana is None else m.campana.budget
    acos_texto = "sin ventas" if m.ventas == 0 else pct(m.acos)
    nombre = nombre_campana(entrada, m.entidad_id) or m.entidad_id
    return Tarjeta(
        titulo=f"Subir presupuesto de {nombre}",
        accion_humana=_ACCION,
        resumen=(
            f"Gasto en 30 días: {pesos(m.cost)}. Ventas: {pesos(m.ventas)}. ACoS: {acos_texto}."
            f" Margen ponderado: {pct(margen)}. Presupuesto actual: {pesos(budget)};"
            f" días topados: {num(m.topados)} de {len(m.dias)}."
        ),
        dinero=m.nuevo,
        contexto={
            "acos_30d": texto(m.acos),
            "margen_ponderado": texto(margen),
            "cobertura_ventas": texto(cobertura),
            "dias_observados": len(m.dias),
            "dias_topados": m.topados,
            "cost_30d": texto(m.cost),
            "ventas_30d": texto(m.ventas),
            "budget": texto(budget),
        },
    )


def cierra(entrada: Entrada, abierta: PropuestaAbierta, previo: Previo) -> Observacion | None:
    campana = campana_de(entrada, abierta.entidad_id)
    antes = abierta.snapshot_antes.get("budget")
    if (
        campana is not None
        and campana.budget is not None
        and antes is not None
        and campana.budget >= Decimal(str(antes)) * SUBIDA_OBSERVADA
    ):
        return Observacion(
            CIERRE_APLICADA,
            "presupuesto_subido",
            {"budget": str(campana.budget), "antes": str(antes)},
        )
    if campana is None:
        return obsoleta_por_condicion()
    if campana.status is None:
        return None
    return cierra_si_no_se_cumple(entrada, mide(entrada, abierta.entidad_id, None, previo), evalua)


REGLA = Regla(mide, evalua, abre, refresca, cierra)
