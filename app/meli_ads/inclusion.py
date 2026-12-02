"""Campana donde activar una publicacion de MeLi Ads y el texto de la propuesta.

Puro, sin IO; lo usa `politica._incluir_publicacion`. Cabe la campana activa
cuyo ACoS objetivo no pasa del 85 % del margen de la publicacion (el mismo
colchon que `politica._ajustar_acos_campana`). La publicacion se queda en su
campana si esa corre y cabe; si no, va a la activa con el ACoS objetivo mas
alto que quepa, que es la que le da mas alcance sin comerse el margen. Una
campana activa sin ACoS objetivo no se puede medir: solo vale si ya es la suya.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from app.meli_ads.politica import Anuncio, Campana, PropuestaAbierta, PropuestaNueva


def campana_de(campanas: Sequence[Campana], campaign_id: str | None) -> Campana | None:
    if campaign_id is None:
        return None
    return next((c for c in campanas if c.campaign_id == campaign_id), None)


def anuncia(campanas: Sequence[Campana], anuncio: Anuncio) -> bool:
    """`active` y su campana no consta detenida.

    Solo una campana listada con un estado distinto de `active` lo detiene; una
    campana ausente del listado o sin estado no prueba nada (regla 3).
    """
    campana = campana_de(campanas, anuncio.campaign_id)
    detenida = campana is not None and campana.status not in ("active", None)
    return anuncio.ad_status == "active" and not detenida


def campana_destino(
    campanas: Sequence[Campana], actual: Campana | None, margen: Decimal, paso: Decimal
) -> tuple[Campana | None, str | None]:
    """(destino, None) o (None, motivo). Sin destino porque a una campana activa le
    falta el ACoS objetivo, el motivo es indeterminado: un dato ausente no cierra."""
    tope = margen * paso
    if (
        actual is not None
        and actual.status == "active"
        and (actual.acos_target is None or actual.acos_target <= tope)
    ):
        return actual, None
    activas = [c for c in campanas if c.status == "active"]
    aptas = [c for c in activas if c.acos_target is not None and c.acos_target <= tope]
    if aptas:
        return max(aptas, key=lambda c: (c.acos_target, c.campaign_id)), None
    if any(c.acos_target is None for c in activas):
        return None, "acos_destino_no_disponible"
    return None, "sin_campana_destino"


def misma_instruccion(nueva: PropuestaNueva, abierta: PropuestaAbierta) -> bool:
    """La abierta sigue diciendo lo mismo: mismo destino y misma campana de origen.

    Si ya la movieron al destino (aunque siga pausada) o el destino cambio, el
    texto guardado quedo viejo y la propuesta se reabre con el correcto.
    """
    return all(
        getattr(nueva, campo).get("campaign_id") == getattr(abierta, campo).get("campaign_id")
        for campo in ("valores_sugeridos", "snapshot_antes")
    )


def activada(campanas: Sequence[Campana], anuncio: Anuncio, valores: Mapping[str, Any]) -> bool:
    """El anuncio corre en la campana que pidio la propuesta (cualquiera, si es vieja)."""
    destino = valores.get("campaign_id")
    return anuncia(campanas, anuncio) and destino in (None, anuncio.campaign_id)


def _nombre(campana: Campana) -> str:
    return campana.nombre or campana.campaign_id


def _foto(campana: Campana | None) -> dict[str, Any] | None:
    if campana is None:
        return None
    return {
        "campaign_id": campana.campaign_id,
        "nombre": campana.nombre,
        "status": campana.status,
        "acos_target": None if campana.acos_target is None else str(campana.acos_target),
    }


def _textos(anuncio: Anuncio, destino: Campana, actual: Campana | None) -> tuple[str, str]:
    """(titulo, accion) en palabras del operador, siempre con la campana."""
    publicacion = anuncio.titulo or anuncio.item_id
    nombre = _nombre(destino)
    if actual is not None and actual.campaign_id == destino.campaign_id:
        return (
            f"Activar en {nombre}: {publicacion}",
            f"Activa esta publicación en la campaña {nombre} de Mercado Libre Ads",
        )
    if actual is None:
        origen = ""
    elif actual.status != "active":
        estado = "pausada" if actual.status == "paused" else "apagada"
        origen = f" de la campaña {_nombre(actual)} ({estado})"
    else:
        origen = (
            f" de la campaña {_nombre(actual)}, cuyo ACoS objetivo"
            f" ({actual.acos_target:.1f} %) se come su margen,"
        )
    return (
        f"Mover a {nombre} y activar: {publicacion}",
        f"Mueve esta publicación{origen} a la campaña {nombre} y actívala",
    )


def campos_propuesta(
    anuncio: Anuncio, destino: Campana, actual: Campana | None, margen: Decimal, ordenes: int
) -> dict[str, Any]:
    """Campos de `PropuestaNueva` que dependen de la campana destino."""
    titulo, accion = _textos(anuncio, destino, actual)
    resumen = (
        f"Publicación activa con stock {anuncio.stock} y margen {margen:.1f} %:"
        f" {ordenes} órdenes en 90 días y sin publicidad."
    )
    if destino.acos_target is not None:
        resumen += f" La campaña {_nombre(destino)} busca un ACoS de {destino.acos_target:.1f} %."
    return {
        "titulo": titulo,
        "accion_humana": accion,
        "resumen": resumen,
        "snapshot_antes": {
            "ad_status": anuncio.ad_status,
            "campaign_id": anuncio.campaign_id,
            "catalogo_estado": anuncio.catalogo_estado,
            "stock": anuncio.stock,
        },
        "valores_sugeridos": {"ad_status": "active", "campaign_id": destino.campaign_id},
        "contexto": {
            "margen_pct": str(margen),
            "ordenes_90d": ordenes,
            "stock": anuncio.stock,
            "permalink": anuncio.permalink,
            "campana_destino": _foto(destino),
            "campana_actual": _foto(actual),
        },
    }
