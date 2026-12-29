"""Politica de propuestas de MeLi Ads 01: 100 % pura (MELI ADS 01, M3).

Sin IO, sin reloj y sin base: la lectura de la base vive en `app.meli_ads.
ciclo` y aqui solo entran valores ya leidos. Todo monto es `Decimal` (regla 4,
jamas `float`), todo dato faltante es `None` (regla 3) y cada decision deja su
motivo cuando se abstiene.

Cada tipo de propuesta (diseno aprobado, seccion 3.3; decisiones del dueno del
2026-11-28/29) vive en su regla, registrada en `app.meli_ads.reglas.REGLAS`.
Aqui quedan el ciclo completo y sus guardas:

- `evaluar_meli_ads`: cierres, aperturas en su orden y refresco de abiertas.
- `ganadoras_sin_stock`: bloque informativo de anuncios detenidos en MeLi con
  ventas 30d >= $1,000; JAMAS abre propuesta de Ads.
- Cierres: `aplicada_observada` cuando el efecto se observa y `obsoleta`
  cuando la condicion dejo de cumplirse con las dependencias frescas. Nunca
  caduca por un dato ausente.
- Cooldown: 30 dias tras `descartada`; 14 dias tras `aplicada_observada`.
- Medicion 14d: 14 dias cerrados antes contra 14 despues, >= 10 por lado.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace
from decimal import Decimal
from typing import Any

from app.meli_ads import aperturas, campanas
from app.meli_ads.metricas import (
    acos_pct,
    cuantiza,
    margen_ponderado_ventas,
    observados,
    suma,
    ventas_30d,
)
from app.meli_ads.reglas import REGLAS
from app.meli_ads.reglas.base import intenta, previo_de, refresco_de
from app.meli_ads.tipos import (
    POLITICA,
    Anuncio,
    Bloqueo,
    Campana,
    Cierre,
    CierreReciente,
    Entrada,
    Evaluacion,
    MetricaDia,
    PropuestaAbierta,
    PropuestaNueva,
    RefrescoAbierta,
)

__all__ = [
    "DIAS_MEDICION",
    "POLITICA",
    "Anuncio",
    "Bloqueo",
    "Campana",
    "Cierre",
    "CierreReciente",
    "Entrada",
    "Evaluacion",
    "MetricaDia",
    "PropuestaAbierta",
    "PropuestaNueva",
    "RefrescoAbierta",
    "detectar_cierres",
    "entrada_como_json",
    "evaluacion_como_json",
    "evaluar_meli_ads",
    "margen_ponderado_ventas",
    "medir_resultado_14d",
    "ventas_30d",
]

# Pasos y umbrales (una sola fuente por numero).
VENTAS_GANADORA = Decimal("1000")
DIAS_MEDICION = 14
DIAS_MEDICION_MIN = 10
MODOS = ("shadow", "live")

CAUSAS_HOLD = {
    "sin_stock": "sin_stock",
    "paused": "publicacion_pausada",
    "closed": "publicacion_cerrada",
    "under_review": "moderacion",
}


def _causa_detenida(anuncio: Anuncio) -> str:
    if anuncio.stock is not None and anuncio.stock <= 0:
        return "sin_stock"
    causa = CAUSAS_HOLD.get(anuncio.catalogo_estado or "")
    return causa or "hold_revisar_stock"


def _ganadoras_detenidas(entrada: Entrada) -> tuple[Bloqueo, ...]:
    bloqueos: list[Bloqueo] = []
    for anuncio in entrada.anuncios:
        if anuncio.ad_status != "hold":
            continue
        ventas = ventas_30d(anuncio)
        if ventas < VENTAS_GANADORA:
            continue
        bloqueos.append(
            Bloqueo(
                item_id=anuncio.item_id,
                titulo=anuncio.titulo,
                permalink=anuncio.permalink,
                causa=_causa_detenida(anuncio),
                ventas_30d=cuantiza(ventas),
                stock=anuncio.stock,
                catalogo_estado=anuncio.catalogo_estado,
            )
        )
    return tuple(bloqueos)


# ---------------------------------------------------------------------------
# Cierres y medicion
# ---------------------------------------------------------------------------


def detectar_cierres(entrada: Entrada) -> tuple[Cierre, ...]:
    """Cierra lo aplicado y lo que dejo de cumplirse; jamas por dato ausente."""
    previo = previo_de(entrada)
    cierres: list[Cierre] = []
    for propuesta in entrada.abiertas:
        regla = REGLAS.get((propuesta.tipo, propuesta.nivel))
        observacion = None if regla is None else regla.cierra(entrada, propuesta, previo)
        if observacion is None:
            continue
        cierres.append(
            Cierre(
                propuesta_id=propuesta.id,
                estado=observacion.estado,
                cierre_motivo=observacion.motivo,
                detalle=observacion.detalle,
                tipo=propuesta.tipo,
                nivel=propuesta.nivel,
                entidad_id=propuesta.entidad_id,
            )
        )
    return tuple(cierres)


def medir_resultado_14d(
    dias: Iterable[MetricaDia],
    cerrada_el: dt.date,
    *,
    fecha_corte: dt.date | None = None,
    dias_por_lado: int = DIAS_MEDICION,
    minimo: int = DIAS_MEDICION_MIN,
) -> dict[str, Any] | None:
    """14 dias cerrados antes vs despues del cierre; `None` si falta madurez.

    El dia del cierre queda FUERA de la ventana posterior (todavia trae el
    efecto de antes del cambio). Con `fecha_corte` no se guarda nada hasta que
    la ventana posterior haya cerrado completa: la medicion se escribe una
    sola vez y no se corrige despues, asi que guardarla a medias congelaria
    para siempre un resultado incompleto.
    """
    if fecha_corte is not None and fecha_corte < cerrada_el + dt.timedelta(days=dias_por_lado):
        return None
    ordenados = sorted(dias, key=lambda d: d.fecha)
    antes = [d for d in ordenados if d.fecha < cerrada_el][-dias_por_lado:]
    despues = [d for d in ordenados if d.fecha > cerrada_el][:dias_por_lado]
    if len(observados(antes)) < minimo or len(observados(despues)) < minimo:
        return None

    def _lado(ventana: Sequence[MetricaDia]) -> dict[str, Any]:
        cost = suma(ventana, "cost")
        ventas = suma(ventana, "total_amount")
        clics = suma(ventana, "clicks")
        return {
            "dias": len(ventana),
            "cost": None if cost is None else str(cuantiza(cost)),
            "ventas": None if ventas is None else str(cuantiza(ventas)),
            "clics": None if clics is None else int(clics),
            "acos": None if acos_pct(cost, ventas) is None else str(acos_pct(cost, ventas)),
        }

    return {"cerrada_el": cerrada_el.isoformat(), "antes": _lado(antes), "despues": _lado(despues)}


# ---------------------------------------------------------------------------
# Evaluacion completa
# ---------------------------------------------------------------------------


def evaluar_meli_ads(entrada: Entrada) -> Evaluacion:
    """Corre las cuatro reglas sobre la foto y devuelve propuestas y cierres."""
    if entrada.modo not in MODOS:
        raise ValueError(f"modo invalido: {entrada.modo!r}")
    # Los cierres de ESTA corrida valen para las aperturas del mismo ciclo: un
    # anuncio que acaba de pausarse (aplicada_observada) no puede recibir una
    # propuesta de reactivacion que esquive el bloqueo de 90 dias.
    cierres_previos = detectar_cierres(entrada)
    cierres_del_ciclo = tuple(
        CierreReciente(
            tipo=cierre.tipo,
            nivel=cierre.nivel,
            entidad_id=cierre.entidad_id,
            estado=cierre.estado,
            cerrada_el=entrada.fecha_corte,
        )
        for cierre in cierres_previos
    )
    # Una prueba que se inicia o termina en este ciclo ya protege en este ciclo.
    pruebas_del_ciclo = tuple(
        campanas.PruebaHistorial(c.tipo, c.entidad_id, c.estado, entrada.fecha_corte)
        for c in cierres_previos
        if c.tipo in ("iniciar_prueba", "terminar_prueba")
    )
    efectiva = replace(
        entrada,
        cierres_recientes=entrada.cierres_recientes + cierres_del_ciclo,
        historial_pruebas=entrada.historial_pruebas + pruebas_del_ciclo,
    )
    cierres = detectar_cierres(efectiva) if cierres_del_ciclo else cierres_previos
    cerradas = {cierre.propuesta_id for cierre in cierres}
    vigentes = [propuesta for propuesta in efectiva.abiertas if propuesta.id not in cerradas]
    propuestas: list[PropuestaNueva] = []
    motivos: dict[str, str] = {}
    abiertas = {(p.tipo, p.nivel, p.entidad_id) for p in vigentes}
    incluir_abiertas = sum(1 for p in vigentes if p.tipo == "incluir_publicacion")
    pruebas_abiertas = sum(1 for p in vigentes if p.tipo == "iniciar_prueba")
    previo = previo_de(efectiva)
    presupuesto = REGLAS[("subir_presupuesto", "campaign")]
    for campana in efectiva.campanas:
        clave = ("subir_presupuesto", "campaign", campana.campaign_id)
        if clave in abiertas or campanas.en_cooldown(efectiva, *clave):
            continue
        propuesta, motivo = intenta(presupuesto, efectiva, campana.campaign_id, None, previo)
        if propuesta is not None:
            propuestas.append(propuesta)
        else:
            motivos[f"subir_presupuesto:{campana.campaign_id}"] = motivo or "sin_propuesta"

    fuga = REGLAS[("pausar_fuga_30d", "item")]
    acos_de_anuncio = REGLAS[("ajustar_acos_margen", "item")]
    for anuncio in efectiva.anuncios:
        clave = ("pausar_fuga_30d", "item", anuncio.item_id)
        if clave not in abiertas and not campanas.en_cooldown(efectiva, *clave):
            propuesta, motivo = intenta(fuga, efectiva, anuncio.item_id, None, previo)
            if propuesta is not None:
                propuestas.append(propuesta)
            else:
                motivos[f"pausar_fuga_30d:{anuncio.item_id}"] = motivo or "sin_propuesta"

        # Ajuste de ACoS: primero el anuncio; si no aplica, la campana (su
        # propuesta es por campana y se evalua en su propio lazo abajo).
        clave = ("ajustar_acos_margen", "item", anuncio.item_id)
        if clave not in abiertas and not campanas.en_cooldown(efectiva, *clave):
            propuesta, motivo = intenta(acos_de_anuncio, efectiva, anuncio.item_id, None, previo)
            if propuesta is not None:
                propuestas.append(propuesta)
            else:
                motivos[f"ajustar_acos_margen:{anuncio.item_id}"] = motivo or "sin_propuesta"

    de_campanas, motivos_campanas = aperturas.de_campana(
        efectiva, abiertas, incluir_abiertas, pruebas_abiertas, previo
    )
    propuestas.extend(de_campanas)
    motivos.update(motivos_campanas)

    acos_de_campana = REGLAS[("ajustar_acos_margen", "campaign")]
    for campana in efectiva.campanas:
        clave = ("ajustar_acos_margen", "campaign", campana.campaign_id)
        if clave in abiertas or campanas.en_cooldown(efectiva, *clave):
            continue
        propuesta, motivo = intenta(acos_de_campana, efectiva, campana.campaign_id, None, previo)
        if propuesta is not None:
            propuestas.append(propuesta)
        else:
            motivos[f"ajustar_acos_margen_campana:{campana.campaign_id}"] = (
                motivo or "sin_propuesta"
            )

    return Evaluacion(
        refrescos=tuple(
            refresco_de(REGLAS[(p.tipo, p.nivel)], efectiva, p, previo) for p in vigentes
        ),
        propuestas=tuple(propuestas),
        cierres=cierres,
        bloqueos=_ganadoras_detenidas(efectiva),
        motivos=motivos,
        fecha_corte=entrada.fecha_corte,
        modo=entrada.modo,
    )


# ---------------------------------------------------------------------------
# Freeze para replay y persistencia
# ---------------------------------------------------------------------------


def _plano(valor: Any) -> Any:
    """Decimal -> string, fechas ISO, dataclass -> dict (freeze inequivoco)."""
    if isinstance(valor, Decimal):
        return str(valor)
    if isinstance(valor, (dt.datetime, dt.date)):
        return valor.isoformat()
    if hasattr(valor, "__dataclass_fields__"):
        return {campo: _plano(getattr(valor, campo)) for campo in valor.__dataclass_fields__}
    if isinstance(valor, Mapping):
        return {str(clave): _plano(contenido) for clave, contenido in valor.items()}
    if isinstance(valor, (list, tuple)):
        return [_plano(contenido) for contenido in valor]
    return valor


def entrada_como_json(entrada: Entrada) -> dict[str, Any]:
    return _plano(entrada)


def evaluacion_como_json(evaluacion: Evaluacion) -> dict[str, Any]:
    salida = _plano(evaluacion)
    salida["refrescos"] = {str(r["propuesta_id"]): r for r in salida["refrescos"]}
    return salida
