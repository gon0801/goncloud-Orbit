"""`iniciar_prueba` (anuncio): probar una publicacion sin ventas en 90 dias.

El gasto de referencia, el cupo y el tope por campana viven en
`app.meli_ads.pruebas`; aqui estan la propuesta, su refresco y su cierre.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from app.meli_ads import pruebas
from app.meli_ads.metricas import (
    anuncio_de,
    cuantiza,
    etiqueta_campana,
    nombre_campana,
)
from app.meli_ads.reglas.base import (
    SIN_DATO,
    Pedido,
    Previo,
    Regla,
    Tarjeta,
    margen_hoy,
    nombre_real,
    num,
    ordenes_hoy,
    pct,
    pesos,
    stock_hoy,
    texto,
)
from app.meli_ads.reglas.destino import (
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
)

_SIN_CAMPANA = "Pruébala: no ha vendido y hay presupuesto sin usar"


@dataclass(frozen=True)
class Medida:
    entidad_id: str
    anuncio: Anuncio | None
    pedido: Pedido | None
    margen: Decimal | None
    ordenes: int | None
    stock: int | None
    gasto_referencia: Decimal | None


def mide(entrada: Entrada, entidad_id: str, pedido: Pedido | None, previo: Previo) -> Medida:
    anuncio = anuncio_de(entrada, entidad_id)
    return Medida(
        entidad_id=entidad_id,
        anuncio=anuncio,
        pedido=pedido,
        margen=margen_hoy(entrada, entidad_id),
        ordenes=ordenes_hoy(entrada, entidad_id),
        stock=stock_hoy(entrada, anuncio),
        gasto_referencia=previo.gasto_referencia,
    )


def evalua(entrada: Entrada, m: Medida) -> str | None:
    if m.margen is None:
        return "margen_no_disponible"
    if m.gasto_referencia is None:
        return "gasto_referencia_no_disponible"
    return None


def _titulo(anuncio: Anuncio | None, entidad_id: str) -> str:
    nombre = (anuncio.titulo if anuncio is not None else None) or entidad_id
    return f"Probar publicación sin ventas: {nombre}"


def _accion(campana: str) -> str:
    return f"Activa esta publicación en la campaña {campana} en Mercado Libre Ads"


def abre(entrada: Entrada, m: Medida) -> PropuestaNueva:
    anuncio, pedido, gasto = m.anuncio, m.pedido, m.gasto_referencia
    campana = etiqueta_campana(entrada, pedido.campaign_id)
    return PropuestaNueva(
        tipo="iniciar_prueba",
        nivel="item",
        entidad_id=m.entidad_id,
        titulo=_titulo(anuncio, m.entidad_id),
        accion_humana=_accion(campana),
        resumen=(
            f"No vendió en 90 días, tiene stock {anuncio.stock} y margen {m.margen} %:"
            " hay presupuesto sin usar."
        ),
        dinero_en_juego=cuantiza(gasto),
        snapshot_antes={
            "ad_status": anuncio.ad_status,
            "campaign_id": anuncio.campaign_id,
            "catalogo_estado": anuncio.catalogo_estado,
            "stock": anuncio.stock,
        },
        valores_sugeridos={
            "ad_status": "active",
            "campaign_id": pedido.campaign_id,
            "grupo": pedido.grupo,
        },
        contexto={
            "margen_pct": str(m.margen),
            "stock": anuncio.stock,
            "contribucion_mxn": format(pruebas.contribucion_prueba(entrada, anuncio), "f"),
            "gasto_referencia_dia": format(gasto, "f"),
            "campana_id": pedido.campaign_id,
            "campana": campana,
            "grupo": pedido.grupo,
            "permalink": anuncio.permalink,
        },
    )


def refresca(entrada: Entrada, m: Medida) -> Tarjeta:
    anuncio, pedido, gasto = m.anuncio, m.pedido, m.gasto_referencia
    campana = nombre_campana(entrada, pedido.campaign_id)
    contribucion = None
    if m.margen is not None and anuncio is not None:
        contribucion = pruebas.contribucion_prueba(entrada, anuncio)
    return Tarjeta(
        titulo=_titulo(anuncio, m.entidad_id),
        accion_humana=_accion(campana or SIN_DATO),
        resumen=(
            f"Stock: {num(m.stock)}. Margen: {pct(m.margen)}. Órdenes en 90 días:"
            f" {num(m.ordenes)}. Gasto de referencia por día: {pesos(gasto)}."
            f"{va_a(campana, pedido.campaign_id)}"
        ),
        dinero=gasto,
        contexto={
            "margen_pct": texto(m.margen),
            "stock": m.stock,
            "ordenes_90d": m.ordenes,
            "contribucion_mxn": texto(contribucion),
            "gasto_referencia_dia": texto(gasto),
            "campana_id": pedido.campaign_id,
            "campana": campana,
            "grupo": pedido.grupo,
            "permalink": None if anuncio is None else anuncio.permalink,
        },
    )


def _observa(
    entrada: Entrada, abierta: PropuestaAbierta, anuncio: Anuncio, mapa: Mapa
) -> Observacion | None:
    # Nota P2 del plan: la prueba empieza cuando la publicacion CORRE, en
    # cualquier campana (aunque la campana este pausada). No se cierra por eso.
    if anuncio.ad_status == "active":
        return Observacion(CIERRE_APLICADA, "prueba_iniciada", {"campaign_id": anuncio.campaign_id})
    if destino_cambio(abierta, mapa):
        return Observacion(CIERRE_OBSOLETA, "destino_cambio")
    return cierre_por_destino(entrada, abierta, anuncio, mapa, ("prueba",))


def cierra(entrada: Entrada, abierta: PropuestaAbierta, previo: Previo) -> Observacion | None:
    # Detalle 7: sin historial legible no se cierra nada de prueba.
    if not entrada.historial_disponible:
        return None
    return cierra_con_destino(entrada, abierta, _observa)


def frase(contexto: Mapping[str, Any], accion_humana: str) -> str:
    campana = nombre_real(contexto.get("campana"))
    if campana is None:
        return _SIN_CAMPANA
    return f"Pruébala en {campana}: no ha vendido y hay presupuesto sin usar"


REGLA = Regla(mide, evalua, abre, refresca, cierra, frase)
