"""Cierre por destino que comparten inclusion, movimiento e inicio de prueba.

Una propuesta de campana se cierra cuando la persona ya hizo en el panel lo que
pedia, o cuando el destino de HOY ya no es el que pidio. Una abierta cuyo
destino ya no coincide con el mapa vigente pasa a `obsoleta` (`destino_cambio`)
y se reabre en el mismo ciclo con el destino correcto.

Sin mapa legible no se cierra nada que dependa del destino; un dato ausente
tampoco caduca una propuesta abierta (regla 3). La decision de a que campana va
cada publicacion vive en `app.meli_ads.campanas`; aqui solo se observa el
efecto.
"""

from __future__ import annotations

from collections.abc import Callable

from app.meli_ads import campanas
from app.meli_ads.metricas import anuncio_de
from app.meli_ads.reglas.base import SIN_DATO
from app.meli_ads.tipos import (
    CIERRE_OBSOLETA,
    Anuncio,
    Entrada,
    Mapa,
    Observacion,
    PropuestaAbierta,
)


def campana_pedida(abierta: PropuestaAbierta) -> str | None:
    valor = abierta.valores_sugeridos.get("campaign_id")
    return valor if isinstance(valor, str) and valor else None


def destino_cambio(abierta: PropuestaAbierta, mapa: Mapa) -> bool:
    """El mapa vigente ya no pide la campana que la propuesta abrio."""
    pedida = campana_pedida(abierta)
    if pedida is None:
        return False
    grupo = abierta.valores_sugeridos.get("grupo")
    if grupo == "alto":
        return pedida != mapa.alto
    if grupo == "medio":
        return pedida != mapa.medio
    return pedida != mapa.alto and pedida != mapa.medio


def cierre_por_destino(
    entrada: Entrada,
    abierta: PropuestaAbierta,
    anuncio: Anuncio,
    mapa: Mapa,
    acciones: tuple[str, ...],
) -> Observacion | None:
    """Cierra una abierta si el destino de HOY ya no es el que pidio (detalle 8).

    Se calcula con la foto de hoy, despues de las revisiones de "ya corre" y de
    `destino_cambio`. Un motivo indeterminado conserva la propuesta (regla 3).
    Si la accion sigue siendo la misma pero la campana es otra, caduca por
    `destino_cambio`; si la accion ya no es esa, por `condicion_ya_no_se_cumple`.
    """
    destino = campanas.destino_de(entrada, mapa, anuncio)
    if destino.motivo in campanas.MOTIVOS_INDETERMINADOS:
        return None
    if destino.accion not in acciones:
        return Observacion(CIERRE_OBSOLETA, "condicion_ya_no_se_cumple")
    pedida = campana_pedida(abierta)
    if pedida is not None and destino.campaign_id is not None and destino.campaign_id != pedida:
        return Observacion(CIERRE_OBSOLETA, "destino_cambio")
    return None


def cierra_con_destino(
    entrada: Entrada,
    abierta: PropuestaAbierta,
    observa: Callable[[Entrada, PropuestaAbierta, Anuncio, Mapa], Observacion | None],
) -> Observacion | None:
    """Las guardas comunes antes de observar: mapa legible, anuncio presente y
    con estado. Sin mapa configurado solo cierra el anuncio ausente."""
    if not entrada.mapa_disponible:
        return None
    anuncio = anuncio_de(entrada, abierta.entidad_id)
    if anuncio is None:
        return Observacion(CIERRE_OBSOLETA, "anuncio_ausente")
    if anuncio.ad_status is None or entrada.mapa is None:
        return None
    return observa(entrada, abierta, anuncio, entrada.mapa)


def va_a(campana: str | None, campaign_id: str | None) -> str:
    if campaign_id is None:
        return ""
    return f" Va a la campaña {campana or SIN_DATO}."
