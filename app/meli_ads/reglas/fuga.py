"""`pausar_fuga_30d` (anuncio).

`active` en campana `active`, >= 150 clics, >= $300 MXN de gasto 30d, `$0`
ventas 30d CONFIRMADO contra el agregado 30d del API y cobertura >= 25 dias.
Muestra 60d como contexto.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from app.meli_ads.metricas import anuncio_de, campana_activa, observados, suma
from app.meli_ads.reglas.base import (
    Pedido,
    Previo,
    Regla,
    Tarjeta,
    cierra_si_no_se_cumple,
    num,
    pesos,
    retirado,
    texto,
)
from app.meli_ads.tipos import (
    Anuncio,
    Entrada,
    MetricaDia,
    Observacion,
    PropuestaAbierta,
    PropuestaNueva,
)

DIAS_OBSERVADOS_FUGA = 25
CLICS_MIN_FUGA = 150
GASTO_MIN_FUGA = Decimal("300")

_ACCION = "Pausa este anuncio en Mercado Libre Ads"


@dataclass(frozen=True)
class Medida:
    entidad_id: str
    anuncio: Anuncio | None
    dias: tuple[MetricaDia, ...]
    cost: Decimal | None
    ventas: Decimal | None
    clics: int | None
    cost_60: Decimal | None
    ventas_60: Decimal | None
    en_prueba: frozenset[str] | None
    campana_activa: bool


def mide(entrada: Entrada, entidad_id: str, pedido: Pedido | None, previo: Previo) -> Medida:
    anuncio = anuncio_de(entrada, entidad_id)
    dias = () if anuncio is None else tuple(observados(anuncio.dias))
    dias_60 = () if anuncio is None else anuncio.dias_60
    clics = suma(dias, "clicks")
    return Medida(
        entidad_id=entidad_id,
        anuncio=anuncio,
        dias=dias,
        cost=suma(dias, "cost"),
        ventas=suma(dias, "total_amount"),
        clics=None if clics is None else int(clics),
        cost_60=suma(dias_60, "cost"),
        ventas_60=suma(dias_60, "total_amount"),
        en_prueba=previo.en_prueba,
        campana_activa=anuncio is not None and campana_activa(entrada, anuncio.campaign_id),
    )


def evalua(entrada: Entrada, m: Medida) -> str | None:
    if m.en_prueba is None:
        # Detalle 7: sin historial legible la fuga se abstiene y sus abiertas
        # no se cierran.
        return "historial_no_disponible"
    if m.entidad_id in m.en_prueba:
        # La fuga no aplica a una publicacion en prueba: su salida es
        # `terminar_prueba` (seccion 6 del diseno).
        return "en_prueba"
    anuncio = m.anuncio
    if anuncio is None or anuncio.ad_status != "active":
        return "anuncio_no_activo"
    if not m.campana_activa:
        return "campana_no_activa"
    if len(m.dias) < DIAS_OBSERVADOS_FUGA:
        return "cobertura_insuficiente"
    if m.cost is None or m.ventas is None or m.clics is None:
        return "dato_faltante"
    if m.clics < CLICS_MIN_FUGA:
        return "pocos_clics"
    if m.cost < GASTO_MIN_FUGA:
        return "gasto_bajo"
    if m.ventas > 0:
        return "vendio"
    # Confirmacion contra la fuente externa: el $0 local puede ser atribucion
    # tardia (> 7 dias). Sin el agregado del API, no se propone.
    if anuncio.total_amount_30d_api is None:
        return "sin_confirmacion_api"
    if anuncio.total_amount_30d_api > 0:
        return "venta_api"
    return None


def _titulo(anuncio: Anuncio | None, entidad_id: str) -> str:
    nombre = (anuncio.titulo if anuncio is not None else None) or entidad_id
    return f"Pausar anuncio sin ventas: {nombre}"


def abre(entrada: Entrada, m: Medida) -> PropuestaNueva:
    anuncio = m.anuncio
    return PropuestaNueva(
        tipo="pausar_fuga_30d",
        nivel="item",
        entidad_id=m.entidad_id,
        titulo=_titulo(anuncio, m.entidad_id),
        accion_humana=_ACCION,
        resumen=(
            f"Gasto de ${m.cost} MXN y {m.clics} clics en 30 días con $0 ventas"
            " confirmado contra el API."
        ),
        dinero_en_juego=m.cost,
        snapshot_antes={
            "ad_status": anuncio.ad_status,
            "campaign_id": anuncio.campaign_id,
            "total_amount_30d_api": str(anuncio.total_amount_30d_api),
        },
        valores_sugeridos={"ad_status": "paused"},
        contexto={
            "cost_30d": str(m.cost),
            "ventas_30d": str(m.ventas),
            "clics_30d": m.clics,
            "cost_60d": texto(m.cost_60),
            "ventas_60d": texto(m.ventas_60),
            "dias_observados": len(m.dias),
        },
    )


def refresca(entrada: Entrada, m: Medida) -> Tarjeta:
    api = None if m.anuncio is None else m.anuncio.total_amount_30d_api
    api_texto = "sin ventas" if api == 0 else pesos(api)
    return Tarjeta(
        titulo=_titulo(m.anuncio, m.entidad_id),
        accion_humana=_ACCION,
        resumen=(
            f"Gasto en 30 días: {pesos(m.cost)}. Clics: {num(m.clics)}."
            f" Ventas: {pesos(m.ventas)}. Confirmación de Mercado Libre: {api_texto}."
        ),
        dinero=m.cost,
        contexto={
            "cost_30d": texto(m.cost),
            "ventas_30d": texto(m.ventas),
            "clics_30d": m.clics,
            "cost_60d": texto(m.cost_60),
            "ventas_60d": texto(m.ventas_60),
            "dias_observados": len(m.dias),
        },
    )


def cierra(entrada: Entrada, abierta: PropuestaAbierta, previo: Previo) -> Observacion | None:
    medida = mide(entrada, abierta.entidad_id, None, previo)
    observacion = retirado(medida.anuncio)
    if observacion is not None:
        return observacion
    # MELI CAMPANAS 02 (detalle 6): la misma regla que impide ABRIR la fuga
    # sobre una publicacion en prueba impide CERRAR su abierta. La fuga no
    # aplica, pero la condicion no "dejo de cumplirse": se conserva.
    if previo.en_prueba is None or abierta.entidad_id in previo.en_prueba:
        return None
    return cierra_si_no_se_cumple(entrada, medida, evalua)


REGLA = Regla(mide, evalua, abre, refresca, cierra)
