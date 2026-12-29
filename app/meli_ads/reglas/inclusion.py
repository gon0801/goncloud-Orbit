"""`incluir_publicacion` (anuncio).

`ad_status` en (`paused`, `idle`, `None`), catalogo `active`, stock >= 10,
margen >= 25 %, >= 1 orden en 90d y fuera del anti-ping-pong de 90 dias. El
cupo de 5 abiertas lo aplica `aperturas`. Con mapa, ademas pide la campana
destino.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from app.meli_ads import campanas
from app.meli_ads.metricas import anuncio_de, campana_activa, etiqueta_campana, nombre_campana
from app.meli_ads.reglas.base import (
    Pedido,
    Previo,
    Regla,
    Tarjeta,
    cierra_si_no_se_cumple,
    margen_hoy,
    nombre_real,
    num,
    ordenes_hoy,
    pct,
    stock_hoy,
    texto,
)
from app.meli_ads.reglas.destino import (
    campana_pedida,
    cierra_con_destino,
    cierre_por_destino,
    destino_cambio,
    va_a,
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
    Requisitos,
)

ACCIONES_INCLUSION = ("activar_aqui", "mover_y_activar")

_ACCION = "Activa esta publicación en Mercado Libre Ads"


@dataclass(frozen=True)
class Medida:
    entidad_id: str
    anuncio: Anuncio | None
    requisitos: Requisitos | None
    pedido: Pedido | None
    margen: Decimal | None
    ordenes: int | None
    stock: int | None
    # Campana real donde corre, si hay que moverlo para activarlo.
    campana_actual: str | None


def _campana_actual(entrada: Entrada, anuncio: Anuncio | None, pedida: str | None) -> str | None:
    """Nombre real de la campana donde corre el anuncio, si hay que moverlo.

    MELI CAMPANAS 02 (detalle 10): solo se guarda cuando las cuatro condiciones
    se cumplen: no es `idle`, su `campaign_id` existe y es distinto del destino,
    la campana esta en la foto y tiene nombre no vacio. Asi nunca se muestra el
    numero de una campana fantasma (`301621274`).
    """
    if pedida is None or anuncio is None or anuncio.ad_status == "idle":
        return None
    if anuncio.campaign_id == pedida:
        return None
    return nombre_campana(entrada, anuncio.campaign_id)


def mide(entrada: Entrada, entidad_id: str, pedido: Pedido | None, previo: Previo) -> Medida:
    anuncio = anuncio_de(entrada, entidad_id)
    return Medida(
        entidad_id=entidad_id,
        anuncio=anuncio,
        requisitos=None if anuncio is None else campanas.requisitos(entrada, anuncio),
        pedido=pedido,
        margen=margen_hoy(entrada, entidad_id),
        ordenes=ordenes_hoy(entrada, entidad_id),
        stock=stock_hoy(entrada, anuncio),
        campana_actual=_campana_actual(
            entrada, anuncio, None if pedido is None else pedido.campaign_id
        ),
    )


def evalua(entrada: Entrada, m: Medida) -> str | None:
    req = m.requisitos
    if req is None:
        return "dato_faltante"
    if req.rechazo is not None:
        return req.rechazo
    if req.ordenes is not None and req.ordenes < 1:
        return "sin_ventas_90d"
    if campanas.en_anti_ping_pong(entrada, m.entidad_id):
        return "anti_ping_pong"
    if req.indeterminado is not None:
        return req.indeterminado
    if req.margen is None or req.ordenes is None:
        return "dato_faltante"
    if m.pedido is not None and not campana_activa(entrada, m.pedido.campaign_id):
        return "campana_destino_no_activa"
    return None


def _titulo(anuncio: Anuncio | None, entidad_id: str) -> str:
    nombre = (anuncio.titulo if anuncio is not None else None) or entidad_id
    return f"Activar publicación: {nombre}"


def _accion_de_mover(campana: str) -> str:
    return f"Muévela a la campaña {campana} y actívala en Mercado Libre Ads"


def abre(entrada: Entrada, m: Medida) -> PropuestaNueva:
    anuncio, req, pedido = m.anuncio, m.requisitos, m.pedido
    campana = None if pedido is None else etiqueta_campana(entrada, pedido.campaign_id)
    accion = _ACCION if m.campana_actual is None else _accion_de_mover(campana)
    contexto: dict[str, Any] = {
        "margen_pct": str(req.margen),
        "ordenes_90d": req.ordenes,
        "stock": anuncio.stock,
        "permalink": anuncio.permalink,
    }
    if m.campana_actual is not None:
        contexto["campana_actual"] = m.campana_actual
    valores: dict[str, Any] = {"ad_status": "active"}
    if pedido is not None:
        contexto.update(
            {"campana_id": pedido.campaign_id, "campana": campana, "grupo": pedido.grupo}
        )
        valores["campaign_id"] = pedido.campaign_id
        valores["grupo"] = pedido.grupo
    resumen = (
        f"Publicación activa con stock {anuncio.stock} y margen {req.margen} %:"
        f" {req.ordenes} órdenes en 90 días y sin publicidad."
    )
    if campana is not None:
        resumen += f" Va a la campaña {campana}."
    return PropuestaNueva(
        tipo="incluir_publicacion",
        nivel="item",
        entidad_id=m.entidad_id,
        titulo=_titulo(anuncio, m.entidad_id),
        accion_humana=accion,
        resumen=resumen,
        dinero_en_juego=None,
        snapshot_antes={
            "ad_status": anuncio.ad_status,
            "catalogo_estado": anuncio.catalogo_estado,
            "stock": anuncio.stock,
        },
        valores_sugeridos=valores,
        contexto=contexto,
    )


def refresca(entrada: Entrada, m: Medida) -> Tarjeta:
    campaign_id = m.pedido.campaign_id
    campana = nombre_campana(entrada, campaign_id)
    accion = _ACCION
    if m.campana_actual is not None and campana is not None:
        accion = _accion_de_mover(campana)
    return Tarjeta(
        titulo=_titulo(m.anuncio, m.entidad_id),
        accion_humana=accion,
        resumen=(
            f"Stock: {num(m.stock)}. Margen: {pct(m.margen)}. Órdenes en 90 días:"
            f" {num(m.ordenes)}.{va_a(campana, campaign_id)}"
        ),
        dinero=None,
        contexto={
            "margen_pct": texto(m.margen),
            "ordenes_90d": m.ordenes,
            "stock": m.stock,
            "permalink": None if m.anuncio is None else m.anuncio.permalink,
            "campana_id": campaign_id,
            "campana": campana,
            "grupo": m.pedido.grupo,
            "campana_actual": m.campana_actual,
        },
    )


def _observa(
    entrada: Entrada, abierta: PropuestaAbierta, anuncio: Anuncio, mapa: Mapa
) -> Observacion | None:
    # MELI CAMPANAS 02 (detalle 3): si el anuncio YA corre, se cierra aplicada
    # ANTES de mirar si la propuesta tiene campana pedida. Asi una inclusion
    # vieja sin `campaign_id` conserva su medicion de 14 dias. Solo si no corre
    # caduca por `destino_cambio`.
    pedida = campana_pedida(abierta)
    if anuncio.ad_status == "active":
        detalle: dict[str, Any] = {"campaign_id": anuncio.campaign_id}
        if pedida is None or anuncio.campaign_id == pedida:
            return Observacion(CIERRE_APLICADA, "anuncio_activado", detalle)
        detalle["pedida"] = pedida
        return Observacion(CIERRE_OBSOLETA, "activada_en_otra_campana", detalle)
    if pedida is None or destino_cambio(abierta, mapa):
        return Observacion(CIERRE_OBSOLETA, "destino_cambio")
    return cierre_por_destino(entrada, abierta, anuncio, mapa, ACCIONES_INCLUSION)


def cierra(entrada: Entrada, abierta: PropuestaAbierta, previo: Previo) -> Observacion | None:
    if entrada.mapa is not None or not entrada.mapa_disponible:
        return cierra_con_destino(entrada, abierta, _observa)
    anuncio = anuncio_de(entrada, abierta.entidad_id)
    if anuncio is not None and anuncio.ad_status == "active":
        return Observacion(CIERRE_APLICADA, "anuncio_activado")
    if anuncio is None or anuncio.catalogo_estado is None:
        return None
    # El tope de cinco no se cuenta contra si misma: una abierta solo caduca
    # por elegibilidad, no por ocupar el cupo.
    return cierra_si_no_se_cumple(entrada, mide(entrada, abierta.entidad_id, None, previo), evalua)


def frase(contexto: Mapping[str, Any], accion_humana: str) -> str:
    campana = nombre_real(contexto.get("campana"))
    actual = nombre_real(contexto.get("campana_actual"))
    if campana is None:
        return _ACCION
    if actual is not None:
        # MELI CAMPANAS 02 (detalle 10): primero hay que moverla; el aviso
        # nombra las dos campanas reales.
        return f"Pásala de {actual} a {campana} y actívala"
    return f"Activa esta publicación en la campaña {campana}"


REGLA = Regla(mide, evalua, abre, refresca, cierra, frase)
