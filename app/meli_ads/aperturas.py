"""Apertura de las propuestas de campana: una guarda, sus fases y sus cupos (puro).

Cada tipo ofrece una `Oportunidad` por sujeto y `evalua_oportunidad` decide:
propuesta, motivo de abstencion o silencio. `FASES` fija el orden que define los
`id` de las propuestas y `CUPOS` los topes que se aplican al cerrar su fase. La
decision de cada tipo vive en su regla. Un tipo nuevo es su modulo de regla, su
fila en `REGLAS`, su oferta en `FASES` y, si tiene tope, su entrada en `CUPOS`.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal

from app.meli_ads import campanas, pruebas
from app.meli_ads.metricas import anuncio_de
from app.meli_ads.reglas import REGLAS, inclusion
from app.meli_ads.reglas.base import Pedido, Previo, intenta
from app.meli_ads.tipos import (
    CIERRE_APLICADA,
    Anuncio,
    Campana,
    Destino,
    Entrada,
    PropuestaAbierta,
    PropuestaNueva,
)

PRESUPUESTO = ("subir_presupuesto", "campaign")
FUGA = ("pausar_fuga_30d", "item")
ACOS_ANUNCIO = ("ajustar_acos_margen", "item")
ACOS_CAMPANA = ("ajustar_acos_margen", "campaign")
INCLUIR = ("incluir_publicacion", "item")
MOVER = ("mover_campana", "item")
INICIAR = ("iniciar_prueba", "item")
TERMINAR = ("terminar_prueba", "item")


@dataclass(frozen=True)
class Ciclo:
    """Lo que las ofertas y los cupos leen de la corrida."""

    entrada: Entrada
    previo: Previo
    abiertas: frozenset[tuple[str, str, str]]
    # Vacio sin mapa legible.
    destinos: Mapping[str, Destino]
    fechas_prueba: Mapping[str, dt.date]
    incluir_abiertas: int
    pruebas_abiertas: int


@dataclass(frozen=True)
class Oportunidad:
    clave: tuple[str, str]
    entidad_id: str
    pedido: Pedido | None = None
    # Requisito previo: gana sobre `abierta`.
    no_aplica: str | None = None
    # Veto propio del tipo: gana sobre `cooldown`, no sobre `abierta`.
    veda: str | None = None
    # `abierta` y `cooldown` no dejan motivo.
    callada: bool = False


def evalua_oportunidad(ciclo: Ciclo, o: Oportunidad) -> PropuestaNueva | str | None:
    """La propuesta, el motivo de abstencion, o `None` si calla."""
    if o.no_aplica is not None:
        return o.no_aplica
    clave = (*o.clave, o.entidad_id)
    if clave in ciclo.abiertas:
        return None if o.callada else "abierta"
    if o.veda is not None:
        return o.veda
    if campanas.en_cooldown(ciclo.entrada, *clave):
        return None if o.callada else "cooldown"
    propuesta, motivo = intenta(
        REGLAS[o.clave], ciclo.entrada, o.entidad_id, o.pedido, ciclo.previo
    )
    return motivo if propuesta is None else propuesta


def _clave_de_motivo(o: Oportunidad) -> str:
    tipo = "ajustar_acos_margen_campana" if o.clave == ACOS_CAMPANA else o.clave[0]
    return f"{tipo}:{o.entidad_id}"


def _sin_destino(ciclo: Ciclo) -> str | None:
    if not ciclo.entrada.mapa_disponible:
        return "mapa_no_disponible"
    return "mapa_no_configurado" if ciclo.entrada.mapa is None else None


def _pedido_de(destino: Destino) -> Pedido:
    return Pedido(destino.campaign_id, destino.grupo)


def movido_reciente(entrada: Entrada, item_id: str) -> bool:
    for cierre in entrada.cierres_recientes:
        if (cierre.tipo, cierre.nivel, cierre.entidad_id) != (*MOVER, item_id):
            continue
        if (
            cierre.estado == CIERRE_APLICADA
            and (entrada.fecha_corte - cierre.cerrada_el).days < campanas.DIAS_ENTRE_MOVIMIENTOS
        ):
            return True
    return False


# ---------------------------------------------------------------------------
# Ofertas: la oportunidad de un tipo para un sujeto
# ---------------------------------------------------------------------------


def ofrece_presupuesto(ciclo: Ciclo, campana: Campana) -> Oportunidad:
    return Oportunidad(PRESUPUESTO, campana.campaign_id, callada=True)


def ofrece_fuga(ciclo: Ciclo, anuncio: Anuncio) -> Oportunidad:
    return Oportunidad(FUGA, anuncio.item_id, callada=True)


def ofrece_acos_anuncio(ciclo: Ciclo, anuncio: Anuncio) -> Oportunidad:
    return Oportunidad(ACOS_ANUNCIO, anuncio.item_id, callada=True)


def ofrece_inclusion(ciclo: Ciclo, anuncio: Anuncio) -> Oportunidad:
    item_id = anuncio.item_id
    sin_destino = _sin_destino(ciclo)
    if sin_destino == "mapa_no_disponible":
        return Oportunidad(INCLUIR, item_id, no_aplica=sin_destino)
    if sin_destino is not None:
        # Sin mapa la inclusion sigue como MELI ADS 01: sin destino y callada.
        return Oportunidad(INCLUIR, item_id, callada=True)
    destino = ciclo.destinos[item_id]
    if destino.accion not in inclusion.ACCIONES_INCLUSION:
        motivo = "anuncio_no_detenido" if anuncio.ad_status == "active" else destino.motivo
        return Oportunidad(INCLUIR, item_id, no_aplica=motivo)
    return Oportunidad(INCLUIR, item_id, _pedido_de(destino))


def ofrece_movimiento(ciclo: Ciclo, anuncio: Anuncio) -> Oportunidad:
    item_id = anuncio.item_id
    sin_destino = _sin_destino(ciclo)
    if sin_destino is not None:
        return Oportunidad(MOVER, item_id, no_aplica=sin_destino)
    destino = ciclo.destinos[item_id]
    if destino.accion != "mover":
        return Oportunidad(MOVER, item_id, no_aplica=destino.motivo)
    veda = "movido_recientemente" if movido_reciente(ciclo.entrada, item_id) else None
    return Oportunidad(MOVER, item_id, _pedido_de(destino), veda=veda)


def ofrece_prueba(ciclo: Ciclo, anuncio: Anuncio) -> Oportunidad:
    item_id = anuncio.item_id
    sin_destino = _sin_destino(ciclo)
    if sin_destino is not None:
        return Oportunidad(INICIAR, item_id, no_aplica=sin_destino)
    if not ciclo.entrada.historial_disponible:
        # Detalle 7: sin historial legible la regla se abstiene y ninguna
        # abierta de prueba se cierra.
        return Oportunidad(INICIAR, item_id, no_aplica="historial_no_disponible")
    destino = ciclo.destinos[item_id]
    hecha = item_id in ciclo.fechas_prueba
    if destino.accion != "prueba":
        motivo = "prueba_ya_hecha" if hecha else destino.motivo
        return Oportunidad(INICIAR, item_id, no_aplica=motivo)
    veda = "prueba_ya_hecha" if hecha else None
    # Las "demas condiciones" incluyen los 90 dias.
    if veda is None and campanas.en_anti_ping_pong(ciclo.entrada, item_id):
        veda = "anti_ping_pong"
    return Oportunidad(INICIAR, item_id, _pedido_de(destino), veda=veda)


def ofrece_fin_sin_mapa(ciclo: Ciclo, anuncio: Anuncio) -> Oportunidad | None:
    """Con mapa el fin de prueba se ofrece por publicacion en prueba."""
    sin_destino = _sin_destino(ciclo)
    if sin_destino is None:
        return None
    return Oportunidad(TERMINAR, anuncio.item_id, no_aplica=sin_destino)


def ofrece_fin_prueba(ciclo: Ciclo, item_id: str) -> Oportunidad:
    return Oportunidad(TERMINAR, item_id)


def ofrece_acos_campana(ciclo: Ciclo, campana: Campana) -> Oportunidad:
    return Oportunidad(ACOS_CAMPANA, campana.campaign_id, callada=True)


def _campanas(ciclo: Ciclo) -> Sequence[Campana]:
    return ciclo.entrada.campanas


def _anuncios(ciclo: Ciclo) -> Sequence[Anuncio]:
    return ciclo.entrada.anuncios


def _en_prueba(ciclo: Ciclo) -> Sequence[str]:
    if _sin_destino(ciclo) is not None:
        return ()
    return sorted(pruebas.items_en_prueba(ciclo.entrada))


# (sujetos, ofertas por sujeto), en el orden de las propuestas.
FASES: tuple[tuple[Callable, tuple[Callable, ...]], ...] = (
    (_campanas, (ofrece_presupuesto,)),
    (_anuncios, (ofrece_fuga, ofrece_acos_anuncio)),
    (_anuncios, (ofrece_inclusion, ofrece_movimiento, ofrece_prueba, ofrece_fin_sin_mapa)),
    (_en_prueba, (ofrece_fin_prueba,)),
    (_campanas, (ofrece_acos_campana,)),
)


# ---------------------------------------------------------------------------
# Cupos: se aplican al cerrar la fase de sus candidatas
# ---------------------------------------------------------------------------


def impacto_inclusion(entrada: Entrada, anuncio: Anuncio) -> Decimal:
    ordenes = entrada.ordenes_90d.get(anuncio.item_id) or 0
    contribucion = entrada.contribuciones_mxn.get(anuncio.item_id)
    if contribucion is not None:
        return contribucion * Decimal(ordenes)
    margen = entrada.margenes.get(anuncio.item_id) or Decimal(0)
    return margen * Decimal(ordenes)


def _cupo_inclusion(
    ciclo: Ciclo, candidatas: Sequence[PropuestaNueva]
) -> tuple[list[PropuestaNueva], dict[str, str]]:
    """Ordena por impacto (pesos) y aplica el cupo de cinco abiertas."""
    ordenadas = sorted(
        candidatas,
        key=lambda p: (
            -impacto_inclusion(ciclo.entrada, anuncio_de(ciclo.entrada, p.entidad_id)),
            p.entidad_id,
        ),
    )
    limite = max(0, campanas.TOPE_INCLUIR_ABIERTAS - ciclo.incluir_abiertas)
    fuera = {f"{p.tipo}:{p.entidad_id}": "tope_abiertas" for p in ordenadas[limite:]}
    return ordenadas[:limite], fuera


def _cupo_pruebas(
    ciclo: Ciclo, candidatas: Sequence[PropuestaNueva]
) -> tuple[list[PropuestaNueva], dict[str, str]]:
    return pruebas.selecciona_pruebas(
        ciclo.entrada,
        [
            (
                pruebas.contribucion_prueba(ciclo.entrada, anuncio_de(ciclo.entrada, p.entidad_id)),
                p.entidad_id,
                p,
                p.valores_sugeridos["campaign_id"] or "",
            )
            for p in candidatas
        ],
        ciclo.pruebas_abiertas,
    )


CUPOS = {INCLUIR: _cupo_inclusion, INICIAR: _cupo_pruebas}


def abre_oportunidades(
    entrada: Entrada, vigentes: Sequence[PropuestaAbierta], previo: Previo
) -> tuple[list[PropuestaNueva], dict[str, str]]:
    """Propuestas nuevas y motivos de abstencion de la foto."""
    propuestas: list[PropuestaNueva] = []
    motivos: dict[str, str] = {}
    mapa = entrada.mapa if entrada.mapa_disponible else None
    destinos: dict[str, Destino] = {}
    if mapa is not None:
        # MELI CAMPANAS 02 (detalle 5, diseno 6.5): si el grupo alto pasa de 30
        # anuncios activos se anota la senal de estructura, sin abrir propuesta
        # ni aviso. `/cortes` y `evaluacion_como_json` la aceptan como una clave
        # mas.
        if campanas.activos_en_campana(entrada, mapa.alto) > campanas.TOPE_ANUNCIOS_CAMPANA:
            motivos[f"senal_estructura:{mapa.alto}"] = "grupo_alto_mas_de_30"
        destinos = {destino.item_id: destino for destino in campanas.asignar(entrada, mapa)}
    ciclo = Ciclo(
        entrada=entrada,
        previo=previo,
        abiertas=frozenset((p.tipo, p.nivel, p.entidad_id) for p in vigentes),
        destinos=destinos,
        fechas_prueba=pruebas.inicios_prueba(entrada.historial_pruebas),
        incluir_abiertas=sum(1 for p in vigentes if p.tipo == INCLUIR[0]),
        pruebas_abiertas=sum(1 for p in vigentes if p.tipo == INICIAR[0]),
    )
    for sujetos, ofertas in FASES:
        candidatas: dict[tuple[str, str], list[PropuestaNueva]] = {}
        for sujeto in sujetos(ciclo):
            for ofrece in ofertas:
                oportunidad = ofrece(ciclo, sujeto)
                if oportunidad is None:
                    continue
                salida = evalua_oportunidad(ciclo, oportunidad)
                if isinstance(salida, str):
                    motivos[_clave_de_motivo(oportunidad)] = salida
                elif salida is not None:
                    destino = (
                        candidatas.setdefault(oportunidad.clave, [])
                        if oportunidad.clave in CUPOS
                        else propuestas
                    )
                    destino.append(salida)
        for clave, cupo in CUPOS.items():
            if clave in candidatas:
                elegidas, fuera = cupo(ciclo, candidatas[clave])
                propuestas.extend(elegidas)
                motivos.update(fuera)
    return propuestas, motivos
