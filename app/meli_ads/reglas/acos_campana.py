"""`ajustar_acos_margen` de una campana.

`cost_30d >= $2,000` y `ACoS 30d > margen_ponderado` o `$0` ventas. La accion y
el ACoS objetivo los calcula `app.meli_ads.acos`; lo mismo lee el cierre. Sin
dato nuevo la tarjeta conserva lo ultimo que pidio.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from app.meli_ads import acos
from app.meli_ads.metricas import (
    acos_pct,
    campana_de,
    cuantiza,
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
    obsoleta_por_condicion,
    pct,
    pesos,
    texto,
)
from app.meli_ads.tipos import (
    CIERRE_APLICADA,
    ESTADOS_RETIRADOS,
    Campana,
    Entrada,
    Observacion,
    PropuestaAbierta,
    PropuestaNueva,
)

GASTO_MIN_ACOS_CAMPANA = Decimal("2000")


@dataclass(frozen=True)
class Medida:
    entidad_id: str
    campana: Campana | None
    dias_observados: int
    cost: Decimal | None
    ventas: Decimal | None
    acos: Decimal | None
    # Ponderado y crudo (haya margen disponible o no); `None` sin ventas.
    margen: Decimal | None
    cobertura: Decimal | None
    # Lo que la tarjeta abierta pide hoy; `None` al abrir.
    vigente: acos.AccionAcos | None


def _pedido_vigente(entrada: Entrada, abierta: PropuestaAbierta) -> acos.AccionAcos | None:
    antes = abierta.snapshot_antes.get("acos_target")
    ultimo = entrada.ultimo_mostrado.get(abierta.id)
    return acos.mostrado_vigente(ultimo, abierta.valores_sugeridos, antes)


def mide(entrada: Entrada, entidad_id: str, pedido: Pedido | None, previo: Previo) -> Medida:
    campana = campana_de(entrada, entidad_id)
    dias = [] if campana is None else observados(campana.dias)
    cost = suma(dias, "cost")
    ventas = suma(dias, "total_amount")
    margen = cobertura = None
    if ventas is not None and ventas > 0:
        margen, cobertura = margen_ponderado_ventas(
            entidad_id, entrada.anuncios, entrada.margenes, ventas_campana=ventas
        )
    abierta = None if pedido is None else pedido.abierta
    vigente = None if abierta is None else _pedido_vigente(entrada, abierta)
    return Medida(
        entidad_id,
        campana,
        len(dias),
        cost,
        ventas,
        acos_pct(cost, ventas),
        margen,
        cobertura,
        vigente,
    )


def evalua(entrada: Entrada, m: Medida) -> str | None:
    if m.campana is None or m.campana.status != "active":
        return "campana_no_activa"
    if m.cost is None or m.ventas is None:
        return "dato_faltante"
    if m.cost < GASTO_MIN_ACOS_CAMPANA:
        return "gasto_bajo"
    if m.ventas <= 0:
        # Campana con gasto alto y CERO ventas: se propone revisarla sin
        # exigir margen (no hay venta que ponderar) y JAMAS se caduca sola.
        return None
    if m.margen is None:
        return "margen_campana_no_disponible"
    if not entrada.margen_disponible:
        return "margen_no_disponible"
    if m.cobertura < COBERTURA_MARGEN_MIN:
        return "cobertura_margen_baja"
    if m.acos is not None and m.acos <= m.margen:
        return "acos_bajo_margen"
    return None


def _titulo(nombre: str) -> str:
    return f"Revisar ACoS sobre margen: {nombre}"


def _resumen_sin_ventas(gasto: str) -> str:
    return (
        f"La campaña gastó {gasto} en 30 días sin una sola venta atribuida:"
        " revisa si conviene pausarla."
    )


def abre(entrada: Entrada, m: Medida) -> PropuestaNueva:
    campana = m.campana
    sin_ventas = m.ventas <= 0
    if sin_ventas:
        accion_humana = acos.PEDIR_PAUSA
        resumen = _resumen_sin_ventas(f"${m.cost} MXN")
        sugeridos = {"acos_target": None, "pausar": True}
    else:
        pedido = acos.accion_acos(ventas=m.ventas, margen=m.margen, configurado=campana.acos_target)
        resumen = (
            f"La campaña gasta ${m.cost} MXN con ACoS de {m.acos} %"
            f" sobre un margen ponderado de {m.margen} %."
        )
        if pedido.accion == "configurar":
            accion_humana = acos.pedir_roas(pedido.objetivo)
            sugeridos = {"acos_target": str(pedido.objetivo)}
        else:
            accion_humana = acos.PEDIR_PAUSA
            sugeridos = {"acos_target": None, "pausar": True}
            resumen += f" Revisa si conviene pausarla: {acos.motivo_de_pausa(m.margen)}."
    return PropuestaNueva(
        tipo="ajustar_acos_margen",
        nivel="campaign",
        entidad_id=m.entidad_id,
        titulo=_titulo(campana.nombre or m.entidad_id),
        accion_humana=accion_humana,
        resumen=resumen,
        dinero_en_juego=cuantiza(m.cost),
        snapshot_antes={
            "acos_target": texto(campana.acos_target),
            "acos_30d": None if sin_ventas else texto(m.acos),
            "margen_ponderado": None if sin_ventas else str(m.margen),
        },
        valores_sugeridos=sugeridos,
        contexto={
            "cost_30d": str(m.cost),
            "ventas_30d": str(m.ventas),
            "cobertura_ventas": "0" if sin_ventas else str(m.cobertura),
            "dias_observados": m.dias_observados,
        },
    )


def refresca(entrada: Entrada, m: Medida) -> Tarjeta:
    margen, cobertura = margen_de_tarjeta(entrada, m.margen, m.cobertura)
    nuevo = None
    if m.cost is not None and m.ventas is not None:
        configurado = None if m.campana is None else m.campana.acos_target
        nuevo = acos.accion_acos(ventas=m.ventas, margen=margen, configurado=configurado)
    pedido = nuevo or m.vigente
    accion = acos.PEDIR_OBJETIVO
    resumen = (
        f"Gasto en 30 días: {pesos(m.cost)}. ACoS: {pct(m.acos)}. Margen ponderado: {pct(margen)}."
    )
    if pedido is not None and pedido.accion == "configurar":
        accion = acos.pedir_roas(pedido.objetivo)
    elif pedido is not None:
        accion = acos.PEDIR_PAUSA
        if nuevo is not None and m.ventas <= 0:
            resumen = _resumen_sin_ventas(pesos(m.cost))
        elif nuevo is not None:
            resumen += f" Revisa si conviene pausarla: {acos.motivo_de_pausa(margen)}."
    if nuevo is None and pedido is not None:
        resumen += " Sin dato nuevo: se mantiene lo último que se pidió."
    return Tarjeta(
        titulo=_titulo(nombre_campana(entrada, m.entidad_id) or m.entidad_id),
        accion_humana=accion,
        resumen=resumen,
        dinero=m.cost,
        contexto={
            "cost_30d": texto(m.cost),
            "ventas_30d": texto(m.ventas),
            "acos_30d": texto(m.acos),
            "margen_ponderado": texto(margen),
            "cobertura_ventas": texto(cobertura),
            "dias_observados": m.dias_observados,
        },
        pedido=pedido,
    )


def _efecto(entrada: Entrada, abierta: PropuestaAbierta, campana: Campana) -> Observacion | None:
    """Lo que la tarjeta pidio ya esta hecho en el panel."""
    mostrado = _pedido_vigente(entrada, abierta)
    if mostrado is None:
        return None
    if mostrado.accion == "pausar":
        if campana.status in ESTADOS_RETIRADOS:
            return Observacion(CIERRE_APLICADA, "campana_pausada", {"status": campana.status})
    elif campana.acos_target is not None and campana.acos_target <= mostrado.objetivo:
        return Observacion(
            CIERRE_APLICADA,
            "acos_target_configurado",
            {"acos_target": str(campana.acos_target)},
        )
    return None


def cierra(entrada: Entrada, abierta: PropuestaAbierta, previo: Previo) -> Observacion | None:
    campana = campana_de(entrada, abierta.entidad_id)
    if campana is None:
        return obsoleta_por_condicion()
    observacion = _efecto(entrada, abierta, campana)
    if observacion is not None or campana.status is None:
        return observacion
    return cierra_si_no_se_cumple(entrada, mide(entrada, abierta.entidad_id, None, previo), evalua)


REGLA = Regla(mide, evalua, abre, refresca, cierra)
