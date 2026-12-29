"""`mover_campana` (anuncio).

Histeresis 40/36 entre las dos campanas del mapa; una publicacion que no corre
se mueve en cuanto es elegible y una que corre como maximo cada 30 dias. Que
campana le toca lo decide `app.meli_ads.campanas`.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from app.meli_ads.metricas import anuncio_de, etiqueta_campana, nombre_campana
from app.meli_ads.reglas.base import (
    SIN_DATO,
    Pedido,
    Previo,
    Regla,
    Tarjeta,
    margen_hoy,
    nombre_real,
    pct,
    texto,
)
from app.meli_ads.reglas.destino import (
    campana_pedida,
    cierra_con_destino,
    cierre_por_destino,
    destino_cambio,
)
from app.meli_ads.tipos import (
    CIERRE_APLICADA,
    CIERRE_OBSOLETA,
    Anuncio,
    Entrada,
    Mapa,
    Observacion,
    PropuestaAbierta,
    PropuestaNueva,
)

_SIN_DESTINO = "Mueve esta publicación a la campaña que le toca por su margen"


@dataclass(frozen=True)
class Medida:
    entidad_id: str
    anuncio: Anuncio | None
    pedido: Pedido | None
    margen: Decimal | None


def mide(entrada: Entrada, entidad_id: str, pedido: Pedido | None, previo: Previo) -> Medida:
    return Medida(
        entidad_id, anuncio_de(entrada, entidad_id), pedido, margen_hoy(entrada, entidad_id)
    )


def evalua(entrada: Entrada, m: Medida) -> str | None:
    if m.margen is None:
        return "margen_no_disponible"
    return None


def _titulo(anuncio: Anuncio | None, entidad_id: str) -> str:
    nombre = (anuncio.titulo if anuncio is not None else None) or entidad_id
    return f"Cambiar de campaña: {nombre}"


def _accion(campana: str) -> str:
    return f"Mueve esta publicación a la campaña {campana} en Mercado Libre Ads"


def abre(entrada: Entrada, m: Medida) -> PropuestaNueva:
    anuncio, pedido = m.anuncio, m.pedido
    campana = etiqueta_campana(entrada, pedido.campaign_id)
    actual = etiqueta_campana(entrada, anuncio.campaign_id)
    return PropuestaNueva(
        tipo="mover_campana",
        nivel="item",
        entidad_id=m.entidad_id,
        titulo=_titulo(anuncio, m.entidad_id),
        accion_humana=_accion(campana),
        resumen=f"Corre en {actual} y su margen de {m.margen} % la pone en {campana}.",
        dinero_en_juego=None,
        snapshot_antes={
            "ad_status": anuncio.ad_status,
            "campaign_id": anuncio.campaign_id,
            "margen_pct": str(m.margen),
        },
        valores_sugeridos={"campaign_id": pedido.campaign_id, "grupo": pedido.grupo},
        contexto={
            "campana_actual": actual,
            "campana_destino": campana,
            "campana_id": pedido.campaign_id,
            "grupo": pedido.grupo,
            "margen_pct": str(m.margen),
        },
    )


def refresca(entrada: Entrada, m: Medida) -> Tarjeta:
    anuncio, pedido = m.anuncio, m.pedido
    destino = nombre_campana(entrada, pedido.campaign_id)
    actual = None if anuncio is None else nombre_campana(entrada, anuncio.campaign_id)
    return Tarjeta(
        titulo=_titulo(anuncio, m.entidad_id),
        accion_humana=_SIN_DESTINO if destino is None else _accion(destino),
        resumen=(
            f"Campaña actual: {actual or SIN_DATO}. Margen: {pct(m.margen)}."
            f" Campaña destino: {destino or SIN_DATO}."
        ),
        dinero=None,
        contexto={
            "campana_actual": actual,
            "campana_destino": destino,
            "campana_id": pedido.campaign_id,
            "grupo": pedido.grupo,
            "margen_pct": texto(m.margen),
            "permalink": None if anuncio is None else anuncio.permalink,
        },
    )


def _observa(
    entrada: Entrada, abierta: PropuestaAbierta, anuncio: Anuncio, mapa: Mapa
) -> Observacion | None:
    pedida = campana_pedida(abierta)
    if anuncio.ad_status == "active" and pedida is not None and anuncio.campaign_id == pedida:
        return Observacion(
            CIERRE_APLICADA, "anuncio_en_campana", {"campaign_id": anuncio.campaign_id}
        )
    if destino_cambio(abierta, mapa):
        return Observacion(CIERRE_OBSOLETA, "destino_cambio")
    return cierre_por_destino(entrada, abierta, anuncio, mapa, ("mover",))


def cierra(entrada: Entrada, abierta: PropuestaAbierta, previo: Previo) -> Observacion | None:
    return cierra_con_destino(entrada, abierta, _observa)


def frase(contexto: Mapping[str, Any], accion_humana: str) -> str:
    actual = nombre_real(contexto.get("campana_actual"))
    destino = nombre_real(contexto.get("campana_destino")) or nombre_real(contexto.get("campana"))
    if actual is not None and destino is not None:
        return f"Pásala de {actual} a {destino}"
    if destino is not None:
        return f"Mueve esta publicación a la campaña {destino}"
    return _SIN_DESTINO


REGLA = Regla(mide, evalua, abre, refresca, cierra, frase)
