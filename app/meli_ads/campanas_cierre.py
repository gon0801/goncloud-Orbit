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

Sin mapa legible no se cierra nada que dependa del destino; un dato ausente
tampoco caduca una propuesta abierta (regla 3). La decision de a que campana
va cada publicacion vive en `app.meli_ads.campanas`; este modulo solo observa
el efecto.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from app.meli_ads import campanas

if TYPE_CHECKING:
    from app.meli_ads.politica import Entrada, PropuestaAbierta

CIERRE_APLICADA = "aplicada_observada"
OBSOLETA = "obsoleta"
MOTIVOS_INDETERMINADOS = frozenset(
    {
        "margen_no_disponible",
        "margen_publicacion_no_disponible",
        "catalogo_no_disponible",
        "ledger_no_disponible",
        "historial_no_disponible",
        "mapa_no_disponible",
        "gasto_referencia_no_disponible",
        "dato_faltante",
    }
)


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


def _cierre_inclusion(
    entrada: Entrada, propuesta: PropuestaAbierta, anuncio, mapa: campanas.Mapa
) -> Observacion | None:
    pedida = _campana_pedida(propuesta)
    if pedida is None:
        # Abierta antes del mapa (o sin destino): caduca y se reabre con el
        # destino correcto en el mismo ciclo (seccion 7 del diseno).
        return Observacion(OBSOLETA, "destino_cambio")
    if anuncio.ad_status == "active":
        detalle: dict[str, Any] = {"campaign_id": anuncio.campaign_id}
        if pedida is None or anuncio.campaign_id == pedida:
            return Observacion(CIERRE_APLICADA, "anuncio_activado", detalle)
        detalle["pedida"] = pedida
        return Observacion(OBSOLETA, "activada_en_otra_campana", detalle)
    if _destino_cambio(propuesta, mapa):
        return Observacion(OBSOLETA, "destino_cambio")
    destino = campanas.destino_de(entrada, mapa, anuncio)
    if destino.accion in ("activar_aqui", "mover_y_activar"):
        return None
    if destino.motivo in MOTIVOS_INDETERMINADOS:
        return None
    return Observacion(OBSOLETA, "condicion_ya_no_se_cumple")


def _cierre_mover(propuesta: PropuestaAbierta, anuncio, mapa: campanas.Mapa) -> Observacion | None:
    pedida = _campana_pedida(propuesta)
    if anuncio.ad_status == "active" and pedida is not None and anuncio.campaign_id == pedida:
        detalle = {"campaign_id": anuncio.campaign_id}
        return Observacion(CIERRE_APLICADA, "anuncio_en_campana", detalle)
    if _destino_cambio(propuesta, mapa):
        return Observacion(OBSOLETA, "destino_cambio")
    return None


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
    requisitos = campanas.requisitos(entrada, anuncio)
    if requisitos.indeterminado is not None:
        return None
    if requisitos.rechazo is not None or (requisitos.ordenes or 0) >= 1:
        return Observacion(OBSOLETA, "condicion_ya_no_se_cumple")
    return None


def _cierre_terminar(entrada: Entrada, anuncio) -> Observacion | None:
    if anuncio.ad_status == "paused":
        return Observacion(CIERRE_APLICADA, "anuncio_pausado")
    evaluacion = campanas.evalua_terminar(entrada, anuncio)
    if evaluacion.propone is False:
        detalle = {"motivo": evaluacion.motivo}
        return Observacion(OBSOLETA, "condicion_ya_no_se_cumple", detalle)
    return None


def observa_cierre(entrada: Entrada, propuesta: PropuestaAbierta) -> Observacion | None:
    """Cierre de un tipo de campana; `None` conserva la propuesta abierta."""
    if not entrada.mapa_disponible:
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
        return _cierre_mover(propuesta, anuncio, mapa)
    if propuesta.tipo == "iniciar_prueba":
        return _cierre_iniciar(entrada, propuesta, anuncio, mapa)
    if propuesta.tipo == "terminar_prueba":
        return _cierre_terminar(entrada, anuncio)
    return None
