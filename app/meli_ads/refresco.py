"""Datos de HOY de las propuestas abiertas de MeLi Ads (100 % puro).

MELI FIXES 01, falla 2. `meli_ads_propuesta` es la foto inmutable de la
apertura (trigger de `0106`); aqui se recalcula, sin IO, lo que la tarjeta
muestra de cada abierta vigente. El resultado viaja en la fila append-only de
`meli_ads_evaluacion` y jamas toca `snapshot_antes` ni `valores_sugeridos`.

Regla 3: un dato de una fuente no disponible, o que falta para esa entidad,
queda `None` en el contexto, marca `datos_completos=False` y se escribe
«sin dato actual»; nunca se recicla el numero de la apertura.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from app.meli_ads import campanas, politica, pruebas
from app.meli_ads.politica import (
    Anuncio,
    Campana,
    Entrada,
    PropuestaAbierta,
    RefrescoAbierta,
)

SIN_DATO = "sin dato actual"


def _pesos(valor: Decimal | None) -> str:
    return SIN_DATO if valor is None else f"${politica._q(valor, '0.01')} MXN"


def _pct(valor: Decimal | None) -> str:
    return SIN_DATO if valor is None else f"{politica._q(valor, '0.01')} %"


def _num(valor: int | None) -> str:
    return SIN_DATO if valor is None else str(valor)


def _str(valor: Decimal | None) -> str | None:
    return None if valor is None else str(valor)


def _campana(entrada: Entrada, campaign_id: str | None) -> Campana | None:
    return campanas._campana_de(entrada, campaign_id)


def _nombre(entrada: Entrada, campaign_id: str | None) -> str | None:
    """Nombre vigente de la campana; `None` si no esta en la foto o no tiene."""
    campana = _campana(entrada, campaign_id)
    if campana is None:
        return None
    return (campana.nombre or "").strip() or None


def _titulo_anuncio(anuncio: Anuncio | None, entidad_id: str) -> str:
    return (anuncio.titulo if anuncio is not None else None) or entidad_id


def _margen(entrada: Entrada, item_id: str) -> Decimal | None:
    return entrada.margenes.get(item_id) if entrada.margen_disponible else None


def _stock(entrada: Entrada, anuncio: Anuncio | None) -> int | None:
    if anuncio is None or not entrada.catalogo_disponible:
        return None
    return anuncio.stock


def _ordenes(entrada: Entrada, item_id: str) -> int | None:
    # Con el ledger fresco, la ausencia del item es cero ordenes.
    return entrada.ordenes_90d.get(item_id, 0) if entrada.ledger_disponible else None


def _margen_campana(
    entrada: Entrada, campaign_id: str, ventas: Decimal | None
) -> tuple[Decimal | None, Decimal | None]:
    """Margen ponderado y cobertura de hoy; sin cobertura suficiente no hay margen."""
    if not entrada.margen_disponible or ventas is None or ventas <= 0:
        return None, None
    margen, cobertura = politica.margen_ponderado_ventas(
        campaign_id, entrada.anuncios, entrada.margenes, ventas_campana=ventas
    )
    if margen is None or cobertura < politica.COBERTURA_MARGEN_MIN:
        return None, cobertura
    return margen, cobertura


def _arma(
    propuesta: PropuestaAbierta,
    *,
    titulo: str,
    accion: str,
    resumen: str,
    dinero: Decimal | None,
    contexto: Mapping[str, Any],
    requeridos: Sequence[Any],
    acos_objetivo: Decimal | None = None,
) -> RefrescoAbierta:
    return RefrescoAbierta(
        propuesta_id=propuesta.id,
        titulo=titulo,
        accion_humana=accion,
        resumen=resumen,
        dinero_en_juego=None if dinero is None else politica._q(dinero),
        contexto=contexto,
        datos_completos=all(valor is not None for valor in requeridos),
        acos_objetivo_pct=acos_objetivo,
    )


def _subir_presupuesto(entrada: Entrada, propuesta: PropuestaAbierta) -> RefrescoAbierta:
    campana = _campana(entrada, propuesta.entidad_id)
    observados = [] if campana is None else politica._observados(campana.dias)
    cost = politica._suma(observados, "cost")
    ventas = politica._suma(observados, "total_amount")
    acos = politica._acos(cost, ventas)
    margen, cobertura = _margen_campana(entrada, propuesta.entidad_id, ventas)
    budget = None if campana is None else campana.budget
    topados = None
    if budget is not None and observados:
        topados = sum(
            1
            for dia in observados
            if (tope := budget if dia.budget_dia is None else dia.budget_dia) > 0
            and dia.cost >= politica.TOPADO_PCT * tope
        )
    nuevo = None
    if budget is not None:
        nuevo = (budget * (Decimal(1) + politica.PASO_PRESUPUESTO)).quantize(
            Decimal("1"), rounding=ROUND_HALF_UP
        )
    acos_texto = "sin ventas" if ventas == 0 else _pct(acos)
    nombre = _nombre(entrada, propuesta.entidad_id) or propuesta.entidad_id
    return _arma(
        propuesta,
        titulo=f"Subir presupuesto de {nombre}",
        accion="Sube el presupuesto diario en Mercado Libre Ads",
        resumen=(
            f"Gasto en 30 días: {_pesos(cost)}. Ventas: {_pesos(ventas)}. ACoS: {acos_texto}."
            f" Margen ponderado: {_pct(margen)}. Presupuesto actual: {_pesos(budget)};"
            f" días topados: {_num(topados)} de {len(observados)}."
        ),
        dinero=nuevo,
        contexto={
            "acos_30d": _str(acos),
            "margen_ponderado": _str(margen),
            "cobertura_ventas": _str(cobertura),
            "dias_observados": len(observados),
            "dias_topados": topados,
            "cost_30d": _str(cost),
            "ventas_30d": _str(ventas),
            "budget": _str(budget),
        },
        requeridos=(cost, ventas, margen, budget, topados),
    )


def _pausar_fuga(entrada: Entrada, propuesta: PropuestaAbierta) -> RefrescoAbierta:
    anuncio = campanas.anuncio_de(entrada, propuesta.entidad_id)
    observados = [] if anuncio is None else politica._observados(anuncio.dias)
    cost = politica._suma(observados, "cost")
    ventas = politica._suma(observados, "total_amount")
    clics = politica._suma(observados, "clicks")
    clics_entero = None if clics is None else int(clics)
    dias_60 = () if anuncio is None else anuncio.dias_60
    api = None if anuncio is None else anuncio.total_amount_30d_api
    api_texto = "sin ventas" if api == 0 else _pesos(api)
    return _arma(
        propuesta,
        titulo=f"Pausar anuncio sin ventas: {_titulo_anuncio(anuncio, propuesta.entidad_id)}",
        accion="Pausa este anuncio en Mercado Libre Ads",
        resumen=(
            f"Gasto en 30 días: {_pesos(cost)}. Clics: {_num(clics_entero)}."
            f" Ventas: {_pesos(ventas)}. Confirmación de Mercado Libre: {api_texto}."
        ),
        dinero=cost,
        contexto={
            "cost_30d": _str(cost),
            "ventas_30d": _str(ventas),
            "clics_30d": clics_entero,
            "cost_60d": _str(politica._suma(dias_60, "cost")),
            "ventas_60d": _str(politica._suma(dias_60, "total_amount")),
            "dias_observados": len(observados),
        },
        requeridos=(cost, ventas, clics, api),
    )


def _ajustar_acos_anuncio(entrada: Entrada, propuesta: PropuestaAbierta) -> RefrescoAbierta:
    anuncio = campanas.anuncio_de(entrada, propuesta.entidad_id)
    observados = [] if anuncio is None else politica._observados(anuncio.dias)
    cost = politica._suma(observados, "cost")
    ventas = politica._suma(observados, "total_amount")
    acos = politica._acos(cost, ventas)
    margen = _margen(entrada, propuesta.entidad_id)
    exceso = None
    if cost is not None and ventas is not None and margen is not None:
        exceso = politica._q(cost - ventas * margen / Decimal(100))
    acos_texto = "sin ventas" if ventas == 0 else _pct(acos)
    return _arma(
        propuesta,
        titulo=f"Revisar ACoS sobre margen: {_titulo_anuncio(anuncio, propuesta.entidad_id)}",
        accion="Baja la puja o pausa este anuncio en Mercado Libre Ads",
        resumen=(
            f"Gasto en 30 días: {_pesos(cost)}. ACoS: {acos_texto}. Margen: {_pct(margen)}."
            f" Exceso de gasto: {_pesos(exceso)}."
        ),
        dinero=exceso,
        contexto={
            "cost_30d": _str(cost),
            "ventas_30d": _str(ventas),
            "acos_30d": _str(acos),
            "margen_pct": _str(margen),
            "exceso_mxn": _str(exceso),
            "cost_30d_api": None if anuncio is None else _str(anuncio.cost_30d_api),
            "total_amount_30d_api": (
                None if anuncio is None else _str(anuncio.total_amount_30d_api)
            ),
        },
        requeridos=(cost, ventas, margen),
    )


def _ajustar_acos_campana(entrada: Entrada, propuesta: PropuestaAbierta) -> RefrescoAbierta:
    campana = _campana(entrada, propuesta.entidad_id)
    observados = [] if campana is None else politica._observados(campana.dias)
    cost = politica._suma(observados, "cost")
    ventas = politica._suma(observados, "total_amount")
    acos = politica._acos(cost, ventas)
    margen, cobertura = _margen_campana(entrada, propuesta.entidad_id, ventas)
    objetivo = None
    requeridos: tuple[Any, ...] = (cost, ventas)
    if cost is not None and ventas == 0:
        accion = "Revisa si conviene pausar esta campaña en Mercado Libre Ads"
        resumen = (
            f"La campaña gastó {_pesos(cost)} en 30 días sin una sola venta atribuida:"
            " revisa si conviene pausarla."
        )
    else:
        accion = "Ajusta el ACoS objetivo de esta campaña en Mercado Libre Ads"
        resumen = (
            f"Gasto en 30 días: {_pesos(cost)}. ACoS: {_pct(acos)}."
            f" Margen ponderado: {_pct(margen)}."
        )
        requeridos = (cost, ventas, margen)
        if margen is not None:
            objetivo = politica._q(margen * politica.PASO_ACOS_TARGET, "0.01")
    nombre = _nombre(entrada, propuesta.entidad_id) or propuesta.entidad_id
    return _arma(
        propuesta,
        titulo=f"Revisar ACoS sobre margen: {nombre}",
        accion=accion,
        resumen=resumen,
        dinero=cost,
        contexto={
            "cost_30d": _str(cost),
            "ventas_30d": _str(ventas),
            "acos_30d": _str(acos),
            "margen_ponderado": _str(margen),
            "cobertura_ventas": _str(cobertura),
            "dias_observados": len(observados),
        },
        requeridos=requeridos,
        acos_objetivo=objetivo,
    )


def _ajustar_acos(entrada: Entrada, propuesta: PropuestaAbierta) -> RefrescoAbierta:
    if propuesta.nivel == "item":
        return _ajustar_acos_anuncio(entrada, propuesta)
    return _ajustar_acos_campana(entrada, propuesta)


def _va_a(campana: str | None, campaign_id: str | None) -> str:
    if campaign_id is None:
        return ""
    return f" Va a la campaña {campana or SIN_DATO}."


def _incluir(entrada: Entrada, propuesta: PropuestaAbierta) -> RefrescoAbierta:
    item_id = propuesta.entidad_id
    anuncio = campanas.anuncio_de(entrada, item_id)
    campaign_id = propuesta.valores_sugeridos.get("campaign_id")
    grupo = propuesta.valores_sugeridos.get("grupo")
    campana = _nombre(entrada, campaign_id)
    actual = None
    corre_en_otra = anuncio is not None and anuncio.campaign_id != campaign_id
    if corre_en_otra and campaign_id is not None and anuncio.ad_status != "idle":
        actual = _nombre(entrada, anuncio.campaign_id)
    stock = _stock(entrada, anuncio)
    margen = _margen(entrada, item_id)
    ordenes = _ordenes(entrada, item_id)
    accion = "Activa esta publicación en Mercado Libre Ads"
    if actual is not None and campana is not None:
        accion = f"Muévela a la campaña {campana} y actívala en Mercado Libre Ads"
    requeridos = (stock, margen, ordenes) + (() if campaign_id is None else (campana,))
    return _arma(
        propuesta,
        titulo=f"Activar publicación: {_titulo_anuncio(anuncio, item_id)}",
        accion=accion,
        resumen=(
            f"Stock: {_num(stock)}. Margen: {_pct(margen)}. Órdenes en 90 días: {_num(ordenes)}."
            f"{_va_a(campana, campaign_id)}"
        ),
        dinero=None,
        contexto={
            "margen_pct": _str(margen),
            "ordenes_90d": ordenes,
            "stock": stock,
            "permalink": None if anuncio is None else anuncio.permalink,
            "campana_id": campaign_id,
            "campana": campana,
            "grupo": grupo,
            "campana_actual": actual,
        },
        requeridos=requeridos,
    )


def _mover(entrada: Entrada, propuesta: PropuestaAbierta) -> RefrescoAbierta:
    item_id = propuesta.entidad_id
    anuncio = campanas.anuncio_de(entrada, item_id)
    campaign_id = propuesta.valores_sugeridos.get("campaign_id")
    destino = _nombre(entrada, campaign_id)
    actual = None if anuncio is None else _nombre(entrada, anuncio.campaign_id)
    margen = _margen(entrada, item_id)
    accion = "Mueve esta publicación a la campaña que le toca por su margen"
    if destino is not None:
        accion = f"Mueve esta publicación a la campaña {destino} en Mercado Libre Ads"
    return _arma(
        propuesta,
        titulo=f"Cambiar de campaña: {_titulo_anuncio(anuncio, item_id)}",
        accion=accion,
        resumen=(
            f"Campaña actual: {actual or SIN_DATO}. Margen: {_pct(margen)}."
            f" Campaña destino: {destino or SIN_DATO}."
        ),
        dinero=None,
        contexto={
            "campana_actual": actual,
            "campana_destino": destino,
            "campana_id": campaign_id,
            "grupo": propuesta.valores_sugeridos.get("grupo"),
            "margen_pct": _str(margen),
            "permalink": None if anuncio is None else anuncio.permalink,
        },
        requeridos=(actual, destino, margen),
    )


def _iniciar_prueba(entrada: Entrada, propuesta: PropuestaAbierta) -> RefrescoAbierta:
    item_id = propuesta.entidad_id
    anuncio = campanas.anuncio_de(entrada, item_id)
    campaign_id = propuesta.valores_sugeridos.get("campaign_id")
    campana = _nombre(entrada, campaign_id)
    stock = _stock(entrada, anuncio)
    margen = _margen(entrada, item_id)
    ordenes = _ordenes(entrada, item_id)
    gasto = pruebas.gasto_referencia(entrada)
    contribucion = None
    if margen is not None and anuncio is not None:
        contribucion = pruebas.contribucion_prueba(entrada, anuncio)
    return _arma(
        propuesta,
        titulo=f"Probar publicación sin ventas: {_titulo_anuncio(anuncio, item_id)}",
        accion=(
            f"Activa esta publicación en la campaña {campana or SIN_DATO} en Mercado Libre Ads"
        ),
        resumen=(
            f"Stock: {_num(stock)}. Margen: {_pct(margen)}. Órdenes en 90 días: {_num(ordenes)}."
            f" Gasto de referencia por día: {_pesos(gasto)}.{_va_a(campana, campaign_id)}"
        ),
        dinero=gasto,
        contexto={
            "margen_pct": _str(margen),
            "stock": stock,
            "ordenes_90d": ordenes,
            "contribucion_mxn": _str(contribucion),
            "gasto_referencia_dia": _str(gasto),
            "campana_id": campaign_id,
            "campana": campana,
            "grupo": propuesta.valores_sugeridos.get("grupo"),
            "permalink": None if anuncio is None else anuncio.permalink,
        },
        requeridos=(stock, margen, ordenes, gasto, campana),
    )


def _terminar_prueba(entrada: Entrada, propuesta: PropuestaAbierta) -> RefrescoAbierta:
    item_id = propuesta.entidad_id
    anuncio = campanas.anuncio_de(entrada, item_id)
    filas = ()
    if anuncio is not None and entrada.historial_disponible:
        filas = anuncio.dias_prueba
    legible = bool(filas) and all(f.clicks is not None and f.cost is not None for f in filas)
    clics = sum(fila.clicks for fila in filas) if legible else None
    cost = politica._suma(filas, "cost") if legible else None
    ordenes = _ordenes(entrada, item_id)
    inicio = pruebas.inicios_prueba(entrada.historial_pruebas).get(item_id)
    campaign_id = None if anuncio is None else anuncio.campaign_id
    return _arma(
        propuesta,
        titulo=f"Terminar prueba sin ventas: {_titulo_anuncio(anuncio, item_id)}",
        accion="Pausa este anuncio en Mercado Libre Ads",
        resumen=(
            f"Clics desde el inicio de la prueba: {_num(clics)}. Gasto: {_pesos(cost)}."
            f" Órdenes en 90 días: {_num(ordenes)}."
        ),
        dinero=cost,
        contexto={
            "clics_prueba": clics,
            "cost_prueba": _str(cost),
            "ordenes_90d": ordenes,
            "iniciada_el": None if inicio is None else inicio.isoformat(),
            "campana": _nombre(entrada, campaign_id),
            "campana_id": campaign_id,
            "permalink": None if anuncio is None else anuncio.permalink,
        },
        requeridos=(clics, cost, ordenes),
    )


_REFRESCOS: Mapping[str, Callable[[Entrada, PropuestaAbierta], RefrescoAbierta]] = {
    "subir_presupuesto": _subir_presupuesto,
    "pausar_fuga_30d": _pausar_fuga,
    "ajustar_acos_margen": _ajustar_acos,
    "incluir_publicacion": _incluir,
    "mover_campana": _mover,
    "iniciar_prueba": _iniciar_prueba,
    "terminar_prueba": _terminar_prueba,
}


def refrescar_abiertas(
    entrada: Entrada, vigentes: Sequence[PropuestaAbierta]
) -> tuple[RefrescoAbierta, ...]:
    """Un refresco por cada abierta que sigue abierta al terminar el ciclo."""
    return tuple(_REFRESCOS[propuesta.tipo](entrada, propuesta) for propuesta in vigentes)
