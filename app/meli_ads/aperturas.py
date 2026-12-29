"""Orden de apertura de las propuestas de campana y sus cupos (100 % puro).

Recorre la foto en el orden que define los `id` de las propuestas: movimientos
por publicacion, inclusiones por impacto, pruebas por contribucion y fin de
prueba. Las guardas del ciclo (abierta, cooldown, movido hace poco, cupos) viven
aqui; la decision de cada tipo vive en su regla.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping, Sequence
from decimal import Decimal

from app.meli_ads import campanas, pruebas
from app.meli_ads.metricas import anuncio_de
from app.meli_ads.reglas import REGLAS
from app.meli_ads.reglas.base import Pedido, Previo, intenta
from app.meli_ads.tipos import (
    CIERRE_APLICADA,
    Anuncio,
    Destino,
    Entrada,
    Mapa,
    PropuestaNueva,
)


def impacto_inclusion(entrada: Entrada, anuncio: Anuncio) -> Decimal:
    ordenes = entrada.ordenes_90d.get(anuncio.item_id) or 0
    contribucion = entrada.contribuciones_mxn.get(anuncio.item_id)
    if contribucion is not None:
        return contribucion * Decimal(ordenes)
    margen = entrada.margenes.get(anuncio.item_id) or Decimal(0)
    return margen * Decimal(ordenes)


def aplica_cupo_inclusion(
    candidatas: Sequence[tuple[Decimal, str, PropuestaNueva]], cupos: int
) -> tuple[list[PropuestaNueva], dict[str, str]]:
    """Ordena por impacto (pesos) y aplica el cupo de cinco abiertas."""
    ordenadas = sorted(candidatas, key=lambda fila: (-fila[0], fila[1]))
    limite = max(0, cupos)
    elegidas = [propuesta for _impacto, _item, propuesta in ordenadas[:limite]]
    fuera = {item_id: "tope_abiertas" for _impacto, item_id, _propuesta in ordenadas[limite:]}
    return elegidas, fuera


def movido_reciente(entrada: Entrada, item_id: str) -> bool:
    for cierre in entrada.cierres_recientes:
        if (cierre.tipo, cierre.nivel, cierre.entidad_id) != ("mover_campana", "item", item_id):
            continue
        if (
            cierre.estado == CIERRE_APLICADA
            and (entrada.fecha_corte - cierre.cerrada_el).days < campanas.DIAS_ENTRE_MOVIMIENTOS
        ):
            return True
    return False


def _sin_mapa(
    entrada: Entrada,
    abiertas: set[tuple[str, str, str]],
    incluir_abiertas: int,
    previo: Previo,
) -> tuple[list[PropuestaNueva], dict[str, str]]:
    motivos: dict[str, str] = {}
    regla_incluir = REGLAS[("incluir_publicacion", "item")]
    candidatas: list[tuple[Decimal, str, PropuestaNueva]] = []
    for anuncio in entrada.anuncios:
        item_id = anuncio.item_id
        clave = ("incluir_publicacion", "item", item_id)
        if clave not in abiertas and not campanas.en_cooldown(entrada, *clave):
            propuesta, motivo = intenta(regla_incluir, entrada, item_id, None, previo)
            if propuesta is not None:
                candidatas.append((impacto_inclusion(entrada, anuncio), item_id, propuesta))
            else:
                motivos[f"incluir_publicacion:{item_id}"] = motivo or "sin_propuesta"
        for tipo in campanas.TIPOS_CAMPANA:
            motivos[f"{tipo}:{item_id}"] = "mapa_no_configurado"
    elegidas, fuera = aplica_cupo_inclusion(
        candidatas, max(0, campanas.TOPE_INCLUIR_ABIERTAS - incluir_abiertas)
    )
    for _impacto, item_id, _propuesta in candidatas:
        motivos.pop(f"incluir_publicacion:{item_id}", None)
    for item_id, motivo in fuera.items():
        motivos[f"incluir_publicacion:{item_id}"] = motivo
    return elegidas, motivos


def _mapa_ilegible(entrada: Entrada) -> dict[str, str]:
    motivos: dict[str, str] = {}
    for anuncio in entrada.anuncios:
        for tipo in campanas.TIPOS_CAMPANA + ("incluir_publicacion",):
            motivos[f"{tipo}:{anuncio.item_id}"] = "mapa_no_disponible"
    return motivos


def _reglas_anuncio(
    entrada: Entrada,
    previo: Previo,
    anuncio: Anuncio,
    destino: Destino,
    abiertas: set[tuple[str, str, str]],
    fechas_prueba: Mapping[str, dt.date],
    margen: Decimal | None,
    propuestas: list[PropuestaNueva],
    candidatas_incluir: list[tuple[Decimal, str, PropuestaNueva]],
    candidatas_prueba: list[tuple[Decimal, str, PropuestaNueva, str]],
    motivos: dict[str, str],
) -> None:
    """Inclusion, movimiento y prueba de UNA publicacion (motivos incluidos)."""
    item_id = anuncio.item_id
    regla_incluir = REGLAS[("incluir_publicacion", "item")]
    clave = ("incluir_publicacion", "item", item_id)
    if destino.accion in ("activar_aqui", "mover_y_activar"):
        if clave in abiertas:
            motivos[f"incluir_publicacion:{item_id}"] = "abierta"
        elif campanas.en_cooldown(entrada, *clave):
            motivos[f"incluir_publicacion:{item_id}"] = "cooldown"
        else:
            pedido = Pedido(destino.campaign_id, destino.grupo)
            propuesta, motivo = intenta(regla_incluir, entrada, item_id, pedido, previo)
            if propuesta is not None:
                candidatas_incluir.append((impacto_inclusion(entrada, anuncio), item_id, propuesta))
            else:
                motivos[f"incluir_publicacion:{item_id}"] = motivo or "sin_propuesta"
    else:
        motivo = "anuncio_no_detenido" if anuncio.ad_status == "active" else destino.motivo
        motivos[f"incluir_publicacion:{item_id}"] = motivo
    clave_mover = ("mover_campana", "item", item_id)
    if destino.accion != "mover":
        motivos[f"mover_campana:{item_id}"] = destino.motivo
    elif clave_mover in abiertas:
        motivos[f"mover_campana:{item_id}"] = "abierta"
    elif movido_reciente(entrada, item_id):
        motivos[f"mover_campana:{item_id}"] = "movido_recientemente"
    elif campanas.en_cooldown(entrada, *clave_mover):
        motivos[f"mover_campana:{item_id}"] = "cooldown"
    else:
        pedido = Pedido(destino.campaign_id, destino.grupo)
        regla_mover = REGLAS[("mover_campana", "item")]
        propuesta, motivo = intenta(regla_mover, entrada, item_id, pedido, previo)
        if propuesta is not None:
            propuestas.append(propuesta)
        else:
            motivos[f"mover_campana:{item_id}"] = motivo or "sin_propuesta"
    clave_prueba = ("iniciar_prueba", "item", item_id)
    if not entrada.historial_disponible:
        # Detalle 7: sin historial legible la regla se abstiene y ninguna
        # abierta de prueba se cierra.
        motivos[f"iniciar_prueba:{item_id}"] = "historial_no_disponible"
    elif destino.accion != "prueba":
        motivo = "prueba_ya_hecha" if item_id in fechas_prueba else destino.motivo
        motivos[f"iniciar_prueba:{item_id}"] = motivo
    elif clave_prueba in abiertas:
        motivos[f"iniciar_prueba:{item_id}"] = "abierta"
    elif item_id in fechas_prueba:
        motivos[f"iniciar_prueba:{item_id}"] = "prueba_ya_hecha"
    elif campanas.en_anti_ping_pong(
        entrada, item_id
    ):  # las "demas condiciones" incluyen los 90 dias
        motivos[f"iniciar_prueba:{item_id}"] = "anti_ping_pong"
    elif campanas.en_cooldown(entrada, *clave_prueba):
        motivos[f"iniciar_prueba:{item_id}"] = "cooldown"
    elif margen is None:
        motivos[f"iniciar_prueba:{item_id}"] = "margen_no_disponible"
    else:
        gasto = pruebas.gasto_referencia(entrada)
        if gasto is None:
            motivos[f"iniciar_prueba:{item_id}"] = "gasto_referencia_no_disponible"
        else:
            candidatas_prueba.append(
                (
                    pruebas.contribucion_prueba(entrada, anuncio),
                    item_id,
                    pruebas.propuesta_prueba(entrada, anuncio, destino, margen, gasto),
                    destino.campaign_id or "",
                )
            )


def _con_mapa(
    entrada: Entrada,
    mapa: Mapa,
    abiertas: set[tuple[str, str, str]],
    incluir_abiertas: int,
    pruebas_abiertas: int,
    en_prueba: frozenset[str],
    fechas_prueba: Mapping[str, dt.date],
    previo: Previo,
) -> tuple[list[PropuestaNueva], dict[str, str]]:
    """Reglas con el mapa vigente: inclusion, movimiento y pruebas."""
    propuestas: list[PropuestaNueva] = []
    motivos: dict[str, str] = {}
    candidatas_incluir: list[tuple[Decimal, str, PropuestaNueva]] = []
    candidatas_prueba: list[tuple[Decimal, str, PropuestaNueva, str]] = []
    # MELI CAMPANAS 02 (detalle 5, diseno 6.5): si el grupo alto pasa de 30
    # anuncios activos se anota la senal de estructura, sin abrir propuesta ni
    # aviso. `/cortes` y `evaluacion_como_json` la aceptan como una clave mas.
    if campanas.activos_en_campana(entrada, mapa.alto) > campanas.TOPE_ANUNCIOS_CAMPANA:
        motivos[f"senal_estructura:{mapa.alto}"] = "grupo_alto_mas_de_30"
    destinos = {destino.item_id: destino for destino in campanas.asignar(entrada, mapa)}
    for anuncio in entrada.anuncios:
        _reglas_anuncio(
            entrada,
            previo,
            anuncio,
            destinos[anuncio.item_id],
            abiertas,
            fechas_prueba,
            entrada.margenes.get(anuncio.item_id),
            propuestas,
            candidatas_incluir,
            candidatas_prueba,
            motivos,
        )
    elegidas, fuera = aplica_cupo_inclusion(
        candidatas_incluir, max(0, campanas.TOPE_INCLUIR_ABIERTAS - incluir_abiertas)
    )
    propuestas.extend(elegidas)
    for _impacto, item_id, _propuesta in candidatas_incluir:
        motivos.pop(f"incluir_publicacion:{item_id}", None)
    for item_id, motivo in fuera.items():
        motivos[f"incluir_publicacion:{item_id}"] = motivo
    pruebas_elegidas, motivos_prueba = pruebas.selecciona_pruebas(
        entrada, candidatas_prueba, pruebas_abiertas
    )
    propuestas.extend(pruebas_elegidas)
    motivos.update(motivos_prueba)
    for item_id in sorted(en_prueba):
        clave = ("terminar_prueba", "item", item_id)
        anuncio = anuncio_de(entrada, item_id)
        if clave in abiertas:
            motivos[f"terminar_prueba:{item_id}"] = "abierta"
        elif campanas.en_cooldown(entrada, *clave):
            motivos[f"terminar_prueba:{item_id}"] = "cooldown"
        elif anuncio is None or anuncio.ad_status != "active":
            motivos[f"terminar_prueba:{item_id}"] = "anuncio_no_activo"
        else:
            evaluacion = pruebas.evalua_terminar(entrada, anuncio)
            if evaluacion.propone:
                propuestas.append(pruebas.propuesta_terminar(entrada, anuncio, evaluacion))
            else:
                motivos[f"terminar_prueba:{item_id}"] = evaluacion.motivo
    return propuestas, motivos


def de_campana(
    entrada: Entrada,
    abiertas: set[tuple[str, str, str]],
    incluir_abiertas: int,
    pruebas_abiertas: int,
    previo: Previo,
) -> tuple[list[PropuestaNueva], dict[str, str]]:
    """Propuestas de campana y motivos, segun el mapa vigente."""
    if not entrada.mapa_disponible:
        return [], _mapa_ilegible(entrada)
    if entrada.mapa is None:
        return _sin_mapa(entrada, abiertas, incluir_abiertas, previo)
    return _con_mapa(
        entrada,
        entrada.mapa,
        abiertas,
        incluir_abiertas,
        pruebas_abiertas,
        pruebas.items_en_prueba(entrada),
        pruebas.inicios_prueba(entrada.historial_pruebas),
        previo,
    )
