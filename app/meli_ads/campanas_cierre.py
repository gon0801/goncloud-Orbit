"""Observacion de cierres de las campanas de MeLi Ads 01 (100 % puro).

MELI CAMPANAS 01, bloque B. Una propuesta de campana se cierra cuando la
persona ya hizo en el panel lo que pedia: `incluir_publicacion` y
`mover_campana` solo quedan `aplicada_observada` si la publicacion corre en la
campana pedida (`iniciar_prueba` en cualquier campana, porque ahi empieza la
prueba); `terminar_prueba` cuando la publicacion aparece `paused`.

Si la publicacion se activo en OTRA campana, la inclusion abierta pasa a
`obsoleta` con motivo `activada_en_otra_campana` y el mismo ciclo abre un
`mover_campana` hacia la pedida (`campanas.reglas`). Una abierta cuyo destino
ya no coincide con el mapa vigente pasa a `obsoleta` (`destino_cambio`) y se
reabre en el mismo ciclo con el destino correcto.

Los tipos sin destino (presupuesto, fuga, ajuste de ACoS e inclusion sin mapa)
se observan en `aplicada`.

Sin mapa legible no se cierra nada que dependa del destino; un dato ausente
tampoco caduca una propuesta abierta (regla 3). La decision de a que campana
va cada publicacion vive en `app.meli_ads.campanas`; este modulo solo observa
el efecto.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from app.meli_ads import campanas, pruebas

if TYPE_CHECKING:
    from app.meli_ads.politica import Entrada, PropuestaAbierta

CIERRE_APLICADA = "aplicada_observada"
OBSOLETA = "obsoleta"
ACCIONES_INCLUSION = ("activar_aqui", "mover_y_activar")
# Estados de la foto vigente que significan "ya no corre": el diseno cierra la
# fuga de un anuncio retirado como `aplicada_observada` con
# None/idle/paused/deleted (el None es el `ad_status` ausente de la foto).
ESTADOS_RETIRADOS = ("paused", "hold", "idle", "deleted")
_SIN_EFECTO: tuple[bool, str, dict] = (False, "", {})


@dataclass(frozen=True)
class Observacion:
    """Cierre observado de una propuesta abierta (`None` = se conserva)."""

    estado: str
    motivo: str
    detalle: Mapping[str, Any] = field(default_factory=dict)


def _campana_pedida(propuesta: PropuestaAbierta) -> str | None:
    valor = propuesta.valores_sugeridos.get("campaign_id")
    return valor if isinstance(valor, str) and valor else None


def _destino_cambio(propuesta: PropuestaAbierta, mapa: campanas.Mapa) -> bool:
    """El mapa vigente ya no pide la campana que la propuesta abrio."""
    pedida = _campana_pedida(propuesta)
    if pedida is None:
        return False
    grupo = propuesta.valores_sugeridos.get("grupo")
    if grupo == "alto":
        return pedida != mapa.alto
    if grupo == "medio":
        return pedida != mapa.medio
    return pedida != mapa.alto and pedida != mapa.medio


def _cierre_destino(
    entrada: Entrada,
    propuesta: PropuestaAbierta,
    anuncio,
    mapa: campanas.Mapa,
    acciones: tuple[str, ...],
) -> Observacion | None:
    """Cierra una abierta si el destino de HOY ya no es el que pidio (detalle 8).

    Se calcula con la foto de hoy, despues de las revisiones de "ya corre" y de
    `_destino_cambio`. Un motivo indeterminado conserva la propuesta (regla 3).
    Si la accion sigue siendo la misma pero la campana es otra, caduca por
    `destino_cambio`; si la accion ya no es esa, por `condicion_ya_no_se_cumple`.
    """
    destino = campanas.destino_de(entrada, mapa, anuncio)
    if destino.motivo in campanas.MOTIVOS_INDETERMINADOS:
        return None
    if destino.accion not in acciones:
        return Observacion(OBSOLETA, "condicion_ya_no_se_cumple")
    pedida = _campana_pedida(propuesta)
    if pedida is not None and destino.campaign_id is not None and destino.campaign_id != pedida:
        return Observacion(OBSOLETA, "destino_cambio")
    return None


def _cierre_inclusion(
    entrada: Entrada, propuesta: PropuestaAbierta, anuncio, mapa: campanas.Mapa
) -> Observacion | None:
    # MELI CAMPANAS 02 (detalle 3): si el anuncio YA corre, se cierra aplicada
    # ANTES de mirar si la propuesta tiene campana pedida. Asi una inclusion
    # vieja sin `campaign_id` conserva su medicion de 14 dias. Solo si no corre
    # caduca por `destino_cambio`.
    if anuncio.ad_status == "active":
        pedida = _campana_pedida(propuesta)
        detalle: dict[str, Any] = {"campaign_id": anuncio.campaign_id}
        if pedida is None or anuncio.campaign_id == pedida:
            return Observacion(CIERRE_APLICADA, "anuncio_activado", detalle)
        detalle["pedida"] = pedida
        return Observacion(OBSOLETA, "activada_en_otra_campana", detalle)
    if _campana_pedida(propuesta) is None:
        return Observacion(OBSOLETA, "destino_cambio")
    if _destino_cambio(propuesta, mapa):
        return Observacion(OBSOLETA, "destino_cambio")
    return _cierre_destino(entrada, propuesta, anuncio, mapa, ACCIONES_INCLUSION)


def _cierre_mover(
    entrada: Entrada, propuesta: PropuestaAbierta, anuncio, mapa: campanas.Mapa
) -> Observacion | None:
    pedida = _campana_pedida(propuesta)
    if anuncio.ad_status == "active" and pedida is not None and anuncio.campaign_id == pedida:
        detalle = {"campaign_id": anuncio.campaign_id}
        return Observacion(CIERRE_APLICADA, "anuncio_en_campana", detalle)
    if _destino_cambio(propuesta, mapa):
        return Observacion(OBSOLETA, "destino_cambio")
    return _cierre_destino(entrada, propuesta, anuncio, mapa, ("mover",))


def _cierre_iniciar(
    entrada: Entrada, propuesta: PropuestaAbierta, anuncio, mapa: campanas.Mapa
) -> Observacion | None:
    # Nota P2 del plan: la prueba empieza cuando la publicacion CORRE, en
    # cualquier campana (aunque la campana este pausada). No se cierra por eso.
    if anuncio.ad_status == "active":
        detalle = {"campaign_id": anuncio.campaign_id}
        return Observacion(CIERRE_APLICADA, "prueba_iniciada", detalle)
    if _destino_cambio(propuesta, mapa):
        return Observacion(OBSOLETA, "destino_cambio")
    return _cierre_destino(entrada, propuesta, anuncio, mapa, ("prueba",))


def _cierre_terminar(entrada: Entrada, anuncio) -> Observacion | None:
    if anuncio.ad_status == "paused":
        return Observacion(CIERRE_APLICADA, "anuncio_pausado")
    evaluacion = pruebas.evalua_terminar(entrada, anuncio)
    if evaluacion.propone is False:
        detalle = {"motivo": evaluacion.motivo}
        return Observacion(OBSOLETA, "condicion_ya_no_se_cumple", detalle)
    return None


def observa_cierre(entrada: Entrada, propuesta: PropuestaAbierta) -> Observacion | None:
    """Cierre de un tipo de campana; `None` conserva la propuesta abierta."""
    if not entrada.mapa_disponible:
        return None
    # Detalle 7: sin historial legible no se cierra nada de prueba; el resto
    # de los tipos sigue su camino normal.
    if not entrada.historial_disponible and propuesta.tipo in (
        "iniciar_prueba",
        "terminar_prueba",
    ):
        return None
    mapa = entrada.mapa
    if propuesta.tipo == "incluir_publicacion" and mapa is None:
        return None
    if mapa is None and propuesta.tipo not in campanas.TIPOS_CAMPANA:
        return None
    anuncio = campanas.anuncio_de(entrada, propuesta.entidad_id)
    if anuncio is None:
        return Observacion(OBSOLETA, "anuncio_ausente")
    if anuncio.ad_status is None:
        return None
    if propuesta.tipo == "incluir_publicacion":
        return _cierre_inclusion(entrada, propuesta, anuncio, mapa) if mapa else None
    if mapa is None:
        return None
    if propuesta.tipo == "mover_campana":
        return _cierre_mover(entrada, propuesta, anuncio, mapa)
    if propuesta.tipo == "iniciar_prueba":
        return _cierre_iniciar(entrada, propuesta, anuncio, mapa)
    if propuesta.tipo == "terminar_prueba":
        return _cierre_terminar(entrada, anuncio)
    return None


def _aplicada_ajuste_campana(entrada: Entrada, propuesta: PropuestaAbierta) -> tuple:
    campana = next((c for c in entrada.campanas if c.campaign_id == propuesta.entidad_id), None)
    if campana is None:
        return _SIN_EFECTO
    mostrado = entrada.ultimo_acos_mostrado
    if propuesta.valores_sugeridos.get("pausar") is True:
        if campana.status in ESTADOS_RETIRADOS:
            return True, "campana_pausada", {"status": campana.status}
        # Volvio a vender y la tarjeta mostro un objetivo: tambien vale configurarlo.
        objetivo = mostrado.get(propuesta.id)
    elif propuesta.id in mostrado:
        objetivo = mostrado[propuesta.id]
    else:
        objetivo = propuesta.valores_sugeridos.get("acos_target")
    if campana.acos_target is None:
        return _SIN_EFECTO
    detalle = {"acos_target": str(campana.acos_target)}
    antes = propuesta.snapshot_antes.get("acos_target")
    if antes is not None:
        if campana.acos_target <= Decimal(str(antes)) - Decimal(1):
            return True, "acos_target_reducido", detalle
    elif objetivo is not None and campana.acos_target <= Decimal(str(objetivo)):
        return True, "acos_target_configurado", detalle
    return _SIN_EFECTO


def aplicada(entrada: Entrada, propuesta: PropuestaAbierta) -> tuple[bool, str, dict]:
    """Observa el EFECTO en la foto vigente de los tipos sin destino de campana."""
    if propuesta.tipo == "subir_presupuesto":
        campana = next((c for c in entrada.campanas if c.campaign_id == propuesta.entidad_id), None)
        antes = propuesta.snapshot_antes.get("budget")
        if campana is None or campana.budget is None or antes is None:
            return _SIN_EFECTO
        if campana.budget >= Decimal(str(antes)) * Decimal("1.10"):
            return True, "presupuesto_subido", {"budget": str(campana.budget), "antes": str(antes)}
        return _SIN_EFECTO
    if propuesta.tipo == "ajustar_acos_margen" and propuesta.nivel == "campaign":
        return _aplicada_ajuste_campana(entrada, propuesta)
    anuncio = campanas.anuncio_de(entrada, propuesta.entidad_id)
    if propuesta.tipo in ("pausar_fuga_30d", "ajustar_acos_margen"):
        if anuncio is None:
            return True, "anuncio_ausente", {}
        if anuncio.ad_status in ESTADOS_RETIRADOS or anuncio.ad_status is None:
            return True, "anuncio_retirado", {"ad_status": anuncio.ad_status}
        return _SIN_EFECTO
    if propuesta.tipo == "incluir_publicacion" and anuncio and anuncio.ad_status == "active":
        return True, "anuncio_activado", {}
    return _SIN_EFECTO
