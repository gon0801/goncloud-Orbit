"""Datos de HOY de las propuestas abiertas de MeLi Ads (100 % puro).

MELI FIXES 01, falla 2. `meli_ads_propuesta` es la foto inmutable de la
apertura (trigger de `0106`); aqui se recalcula, sin IO, lo que la tarjeta
muestra de cada abierta vigente. El resultado viaja en la fila append-only de
`meli_ads_evaluacion` y jamas toca `snapshot_antes` ni `valores_sugeridos`.

Regla 3: un dato de una fuente no disponible, o que falta para esa entidad,
queda `None` en el contexto y se escribe «sin dato actual»; nunca se recicla
el numero de la apertura.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from decimal import Decimal
from typing import Any

from app.meli_ads import acos as acos_campana
from app.meli_ads import pruebas
from app.meli_ads.metricas import (
    anuncio_de,
    cuantiza,
    nombre_campana,
    suma,
)
from app.meli_ads.reglas import REGLAS
from app.meli_ads.reglas.base import previo_de, refresco_de
from app.meli_ads.tipos import Anuncio, Entrada, PropuestaAbierta, RefrescoAbierta

SIN_DATO = "sin dato actual"


def _pesos(valor: Decimal | None) -> str:
    return SIN_DATO if valor is None else f"${cuantiza(valor, '0.01')} MXN"


def _pct(valor: Decimal | None) -> str:
    return SIN_DATO if valor is None else f"{cuantiza(valor, '0.01')} %"


def _num(valor: int | None) -> str:
    return SIN_DATO if valor is None else str(valor)


def _str(valor: Decimal | None) -> str | None:
    return None if valor is None else str(valor)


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


def _arma(
    propuesta: PropuestaAbierta,
    *,
    titulo: str,
    accion: str,
    resumen: str,
    dinero: Decimal | None,
    contexto: Mapping[str, Any],
    pedido: acos_campana.AccionAcos | None = None,
) -> RefrescoAbierta:
    return RefrescoAbierta(
        propuesta_id=propuesta.id,
        titulo=titulo,
        accion_humana=accion,
        resumen=resumen,
        dinero_en_juego=None if dinero is None else cuantiza(dinero),
        contexto=contexto,
        acos_objetivo_pct=None if pedido is None else pedido.objetivo,
        accion=None if pedido is None else pedido.accion,
    )


def _va_a(campana: str | None, campaign_id: str | None) -> str:
    if campaign_id is None:
        return ""
    return f" Va a la campaña {campana or SIN_DATO}."


def _incluir(entrada: Entrada, propuesta: PropuestaAbierta) -> RefrescoAbierta:
    item_id = propuesta.entidad_id
    anuncio = anuncio_de(entrada, item_id)
    campaign_id = propuesta.valores_sugeridos.get("campaign_id")
    grupo = propuesta.valores_sugeridos.get("grupo")
    campana = nombre_campana(entrada, campaign_id)
    actual = None
    corre_en_otra = anuncio is not None and anuncio.campaign_id != campaign_id
    if corre_en_otra and campaign_id is not None and anuncio.ad_status != "idle":
        actual = nombre_campana(entrada, anuncio.campaign_id)
    stock = _stock(entrada, anuncio)
    margen = _margen(entrada, item_id)
    ordenes = _ordenes(entrada, item_id)
    accion = "Activa esta publicación en Mercado Libre Ads"
    if actual is not None and campana is not None:
        accion = f"Muévela a la campaña {campana} y actívala en Mercado Libre Ads"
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
    )


def _mover(entrada: Entrada, propuesta: PropuestaAbierta) -> RefrescoAbierta:
    item_id = propuesta.entidad_id
    anuncio = anuncio_de(entrada, item_id)
    campaign_id = propuesta.valores_sugeridos.get("campaign_id")
    destino = nombre_campana(entrada, campaign_id)
    actual = None if anuncio is None else nombre_campana(entrada, anuncio.campaign_id)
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
    )


def _iniciar_prueba(entrada: Entrada, propuesta: PropuestaAbierta) -> RefrescoAbierta:
    item_id = propuesta.entidad_id
    anuncio = anuncio_de(entrada, item_id)
    campaign_id = propuesta.valores_sugeridos.get("campaign_id")
    campana = nombre_campana(entrada, campaign_id)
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
    )


def _terminar_prueba(entrada: Entrada, propuesta: PropuestaAbierta) -> RefrescoAbierta:
    item_id = propuesta.entidad_id
    anuncio = anuncio_de(entrada, item_id)
    filas = ()
    if anuncio is not None and entrada.historial_disponible:
        filas = anuncio.dias_prueba
    legible = bool(filas) and all(f.clicks is not None and f.cost is not None for f in filas)
    clics = sum(fila.clicks for fila in filas) if legible else None
    cost = suma(filas, "cost") if legible else None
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
            "campana": nombre_campana(entrada, campaign_id),
            "campana_id": campaign_id,
            "permalink": None if anuncio is None else anuncio.permalink,
        },
    )


_REFRESCOS: Mapping[str, Callable[[Entrada, PropuestaAbierta], RefrescoAbierta]] = {
    "incluir_publicacion": _incluir,
    "mover_campana": _mover,
    "iniciar_prueba": _iniciar_prueba,
    "terminar_prueba": _terminar_prueba,
}


def refrescar_abiertas(
    entrada: Entrada, vigentes: Sequence[PropuestaAbierta]
) -> tuple[RefrescoAbierta, ...]:
    """Un refresco por cada abierta que sigue abierta al terminar el ciclo."""
    previo = previo_de(entrada)
    return tuple(
        refresco_de(regla, entrada, propuesta, previo)
        if (regla := REGLAS.get((propuesta.tipo, propuesta.nivel))) is not None
        else _REFRESCOS[propuesta.tipo](entrada, propuesta)
        for propuesta in vigentes
    )
