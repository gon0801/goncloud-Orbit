"""`terminar_prueba` (anuncio): pausar una publicacion probada que no vendio.

Cuando cuenta como venta, los clics minimos y la maduracion los decide
`app.meli_ads.pruebas.evalua_terminar`; aqui estan la propuesta, su refresco y
su cierre.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from app.meli_ads import pruebas
from app.meli_ads.metricas import anuncio_de, etiqueta_campana, nombre_campana, suma
from app.meli_ads.reglas.base import (
    Pedido,
    Previo,
    Regla,
    Tarjeta,
    num,
    ordenes_hoy,
    pesos,
    texto,
    titulo_o_id,
)
from app.meli_ads.reglas.destino import cierra_con_destino
from app.meli_ads.tipos import (
    CIERRE_APLICADA,
    CIERRE_OBSOLETA,
    ESTADOS_RETIRADOS,
    Anuncio,
    Entrada,
    EvaluacionTerminar,
    Mapa,
    Observacion,
    PropuestaAbierta,
    PropuestaNueva,
)

_ACCION = "Pausa este anuncio en Mercado Libre Ads"
_SIN_CLICS = "Pausa este anuncio: no vendió durante la prueba"


@dataclass(frozen=True)
class Medida:
    entidad_id: str
    anuncio: Anuncio | None
    evaluacion: EvaluacionTerminar | None
    # Clics y gasto desde el inicio para la tarjeta: `None` sin historial
    # legible o sin filas.
    clics: int | None
    cost: Decimal | None
    ordenes: int | None
    inicio: dt.date | None


def mide(entrada: Entrada, entidad_id: str, pedido: Pedido | None, previo: Previo) -> Medida:
    anuncio = anuncio_de(entrada, entidad_id)
    filas = ()
    if anuncio is not None and entrada.historial_disponible:
        filas = anuncio.dias_prueba
    legible = bool(filas) and all(f.clicks is not None and f.cost is not None for f in filas)
    return Medida(
        entidad_id=entidad_id,
        anuncio=anuncio,
        evaluacion=None if anuncio is None else pruebas.evalua_terminar(entrada, anuncio),
        clics=sum(fila.clicks for fila in filas) if legible else None,
        cost=suma(filas, "cost") if legible else None,
        ordenes=ordenes_hoy(entrada, entidad_id),
        inicio=pruebas.inicios_prueba(entrada.historial_pruebas).get(entidad_id),
    )


def evalua(entrada: Entrada, m: Medida) -> str | None:
    if m.anuncio is None or m.anuncio.ad_status != "active":
        return "anuncio_no_activo"
    return None if m.evaluacion.propone else m.evaluacion.motivo


def _titulo(anuncio: Anuncio | None, entidad_id: str) -> str:
    return f"Terminar prueba sin ventas: {titulo_o_id(anuncio, entidad_id)}"


def abre(entrada: Entrada, m: Medida) -> PropuestaNueva:
    anuncio, evaluacion = m.anuncio, m.evaluacion
    return PropuestaNueva(
        tipo="terminar_prueba",
        nivel="item",
        entidad_id=m.entidad_id,
        titulo=_titulo(anuncio, m.entidad_id),
        accion_humana=_ACCION,
        resumen=f"Recibió {evaluacion.clics} clics desde el inicio de la prueba y no vendió.",
        dinero_en_juego=evaluacion.cost,
        snapshot_antes={"ad_status": anuncio.ad_status, "campaign_id": anuncio.campaign_id},
        valores_sugeridos={"ad_status": "paused"},
        contexto={
            "clics_prueba": evaluacion.clics,
            "cost_prueba": texto(evaluacion.cost),
            "iniciada_el": None if m.inicio is None else m.inicio.isoformat(),
            "campana": etiqueta_campana(entrada, anuncio.campaign_id),
            "campana_id": anuncio.campaign_id,
        },
    )


def refresca(entrada: Entrada, m: Medida) -> Tarjeta:
    anuncio = m.anuncio
    campaign_id = None if anuncio is None else anuncio.campaign_id
    return Tarjeta(
        titulo=_titulo(anuncio, m.entidad_id),
        accion_humana=_ACCION,
        resumen=(
            f"Clics desde el inicio de la prueba: {num(m.clics)}. Gasto: {pesos(m.cost)}."
            f" Órdenes en 90 días: {num(m.ordenes)}."
        ),
        dinero=m.cost,
        contexto={
            "clics_prueba": m.clics,
            "cost_prueba": texto(m.cost),
            "ordenes_90d": m.ordenes,
            "iniciada_el": None if m.inicio is None else m.inicio.isoformat(),
            "campana": nombre_campana(entrada, campaign_id),
            "campana_id": campaign_id,
            "permalink": None if anuncio is None else anuncio.permalink,
        },
    )


def _observa(
    entrada: Entrada, abierta: PropuestaAbierta, anuncio: Anuncio, mapa: Mapa
) -> Observacion | None:
    if anuncio.ad_status in ESTADOS_RETIRADOS:
        return Observacion(CIERRE_APLICADA, "anuncio_pausado")
    evaluacion = pruebas.evalua_terminar(entrada, anuncio)
    if evaluacion.propone is False:
        return Observacion(
            CIERRE_OBSOLETA, "condicion_ya_no_se_cumple", {"motivo": evaluacion.motivo}
        )
    return None


def cierra(entrada: Entrada, abierta: PropuestaAbierta, previo: Previo) -> Observacion | None:
    # Detalle 7: sin historial legible no se cierra nada de prueba.
    if not entrada.historial_disponible:
        return None
    return cierra_con_destino(entrada, abierta, _observa)


def frase(contexto: Mapping[str, Any], accion_humana: str) -> str:
    clics = contexto.get("clics_prueba")
    if isinstance(clics, int) and not isinstance(clics, bool):
        return f"Pausa este anuncio: recibió {clics} clics y no vendió"
    return _SIN_CLICS


REGLA = Regla(mide, evalua, abre, refresca, cierra, frase)
