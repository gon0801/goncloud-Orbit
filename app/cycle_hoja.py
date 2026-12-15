"""Pipeline de una hoja (decisora) dentro del recorrido TX2 del ciclo Ads.

Extraido de `app/cycle_recorrido.py` (fase E2): `ContextoHoja` agrupa los
snapshots y opciones resueltas una vez por plataforma y `SalidaRecorrido` es la
unica salida mutable compartida entre hojas. La fase E3 separa las etapas
reales de una hoja: `_prepara_hoja` (datos y gates previos), `_evalua_hoja`
(decisor real, sombra y proteccion) y `_concreta_hoja` (gates posteriores,
cooldown, freeze y anexo del unico pendiente). El orden, la serializacion y las
filas procesadas no cambian.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from decimal import Decimal
from functools import partial

import psycopg

from app import pausa_economica_io, proteccion_venta
from app.cycle_grupos import (
    MOTIVO_BID_EN_VUELO,
    MOTIVO_CAMPANA_NO_ENABLED,
    MOTIVO_COOLDOWN_7D,
    MOTIVO_ENTIDAD_INERTE,
    MOTIVO_GRUPO_NO_ENABLED,
    MOTIVO_PAUSA_PRODUCTO_PENDIENTE,
    MOTIVO_POLITICA_APAGADA,
    MOTIVO_SIN_TARGET,
    MOTIVO_VETO_PENDIENTE,
    ReservasHarvest,
    _Contadores,
    _gates_entidad,
    _resuelve_target_y_procedencia,
)
from app.cycle_serializacion import _Pendiente, _proteccion_activa, pendiente_bid
from app.cycle_sombra import (
    MOTIVO_PRODUCTO_SIN_EVIDENCIA,
    _anota_sombra,
    _insumos_pausa,
    _meta_viva,
    _MetaHoja,
)
from app.cycle_target import _FamiliasCiclo, _margen_familia_de_hoja
from app.cycle_temporada import (
    _anota_regreso_retenido,
    _compara_temporada,
    _estampa_temporada,
    _frontera_temporada,
    _pausa_sombra,
)
from app.lecturas_caso import LecturasPlataforma
from app.optimizer import cortes, productos, temporada, windows
from app.optimizer import goals as g
from app.optimizer import pausa_economica as regla_pausa
from app.optimizer.bid import PLATAFORMAS_MONEDA
from app.optimizer.caso import BidVigente, CasoHoja, InsumosPausa
from app.optimizer.pausa_economica import (
    MOTIVO_PAUSE_ECONOMICA,
    EntradaPausaEconomica,
    evalua_pausa_economica,
)
from app.optimizer.politica import Mantener, Pausar, Veredicto, decide

_MOTIVOS_EXCLUIDAS_TEMPORADA = frozenset({"dueno_decidio", "bid_heredado", "sin_centavo_factible"})


@dataclass(frozen=True)
class ContextoHoja:
    """Snapshots y opciones de plataforma resueltos una vez para cada hoja.

    Es inmutable por contrato: la mutacion del recorrido vive solo en
    `SalidaRecorrido` (regla 1: una salida con un dueno)."""

    platform: str
    setting_target: Decimal | None
    goals: tuple[g.Goal | None, dict[int, g.Goal]]
    modo: str
    decided_at: dt.datetime
    evidencia_ad_groups: dict[int, windows.EvidenciaAdGroup]
    bloqueadas: set[tuple[int, str, str | None]]
    inertes: set[int]
    margen_plataforma: Decimal | None
    snapshot_margen: dict
    familias_ciclo: _FamiliasCiclo
    modo_economica: str
    politica: str | None
    politica_economica: str | None
    economia_live: bool
    lecturas: LecturasPlataforma | None
    grupos_pausa_producto: frozenset[int] = frozenset()
    hojas_bid_en_vuelo: frozenset[int] = frozenset()
    proteccion_cache: proteccion_venta.CacheProteccion | None = None
    claves_released: frozenset[tuple[int, str, str | None]] = frozenset()
    reciente_cache: pausa_economica_io.CacheRecienteEconomica | None = None
    decisor: Callable = decide


@dataclass
class SalidaRecorrido:
    """Unica salida mutable del recorrido de hojas y grupos en TX2."""

    contadores: _Contadores
    pendientes: list[_Pendiente]
    reservas_harvest: ReservasHarvest
    corte_pause_por_grupo: dict[int, windows.EvidenciaAdGroup | None]
    tick: Callable[[], None]
    pausas_diferidas: list = field(default_factory=list)


@dataclass(frozen=True)
class PreparacionHoja:
    """Transicion de preparacion de una hoja con todo lo resuelto antes de decidir.

    Solo lleva los valores ya calculados y los casos congelados que evaluar y
    concretar necesitan; no duplica contadores ni estado mutable."""

    entidad_id: int
    ad_group_id: int
    current_bid: Decimal | None
    goal: g.Goal
    floor: Decimal
    ceiling: Decimal
    pendiente_t: temporada.Pendiente | None
    frontera_h: temporada.FronteraHoja | None
    bloqueada: bool
    evidencia: windows.EvidenciaAdGroup | None
    corte_pause: cortes.UmbralResuelto
    target: Decimal
    procedencia: str
    meta_viva: _MetaHoja | None
    snapshot: dict | None
    evaluacion_producto: int | None
    costo_piso: Decimal
    cortes_hoja: windows.AgregadoMetricas | None
    pausa: InsumosPausa
    caso: CasoHoja
    caso_sombra: CasoHoja | None


@dataclass(frozen=True)
class EvaluacionHoja:
    """Transicion de evaluacion de una preparacion ya congelada."""

    preparacion: PreparacionHoja
    veredicto: Veredicto
    veredicto_sombra: Veredicto | None
    protegida: bool


def _cuenta_excluidas_temporada(
    contadores: _Contadores,
    lecturas,
    entidad_id: int,
    current_bid,
    *,
    floor,
    ceiling,
    pendiente_t: temporada.Pendiente | None = None,
) -> None:
    """TEMPORADA 01 F: cuenta para el aviso del dia las hojas que la entrada no
    toco (mano del dueno, bid heredado, sin centavo factible). Solo en una baja
    viva; es una lectura en memoria, sin HTTP ni escrituras."""
    plat_t = contadores.temporada_plat
    if (
        (pendiente_t is None and lecturas is None)
        or plat_t is None
        or not plat_t.en_vivo
        or plat_t.estacion.fase != "baja"
    ):
        return
    if pendiente_t is None:
        pendiente_t = lecturas.pendiente(entidad_id, current_bid, piso=floor, techo=ceiling)
    if isinstance(pendiente_t, temporada.SinPendiente) and (
        pendiente_t.motivo in _MOTIVOS_EXCLUIDAS_TEMPORADA
    ):
        contadores.excluidas_temporada[entidad_id] = pendiente_t.motivo


def _prepara_hoja(  # noqa: PLR0915 - preparacion unica de una hoja
    conn: psycopg.Connection,
    fila,
    contexto: ContextoHoja,
    salida: SalidaRecorrido,
) -> PreparacionHoja | None:
    """Gates previos, temporada, inertes, target, sombra, pausa y caso."""
    (
        entidad_id,
        ad_group_id,
        campaign_id,
        current_bid,
        bid_currency,
        status,
        _acos_cache,
        status_grupo,
        status_campana,
        synced_at,
    ) = fila
    platform = contexto.platform
    setting_target = contexto.setting_target
    goals = contexto.goals
    decided_at = contexto.decided_at
    evidencia_ad_groups = contexto.evidencia_ad_groups
    bloqueadas = contexto.bloqueadas
    inertes = contexto.inertes
    margen_plataforma = contexto.margen_plataforma
    snapshot_margen = contexto.snapshot_margen
    familias_ciclo = contexto.familias_ciclo
    politica = contexto.politica
    politica_economica = contexto.politica_economica
    lecturas = contexto.lecturas
    proteccion_cache = contexto.proteccion_cache
    claves_released = contexto.claves_released
    reciente_cache = contexto.reciente_cache
    contadores = salida.contadores
    tick = salida.tick
    corte_pause_por_grupo = salida.corte_pause_por_grupo
    productos_ciclo = contadores.productos
    goal, motivo = _gates_entidad(
        conn,
        goals,
        campaign_id=campaign_id,
        entidad_id=entidad_id,
        status=status,
        ancestros=(
            (MOTIVO_CAMPANA_NO_ENABLED, status_campana),
            (MOTIVO_GRUPO_NO_ENABLED, status_grupo),
        ),
        decided_at=decided_at,
        comprobar_cooldown=False,
    )
    if motivo is not None:
        contadores.skips_entidad[motivo] += 1
        tick()
        return None
    assert goal is not None
    floor, ceiling = g.resuelve_floor_ceiling(goal, PLATAFORMAS_MONEDA[platform])
    pendiente_t, frontera_h, efecto_en_vuelo = _frontera_temporada(
        lecturas, contadores, entidad_id, current_bid, floor=floor, ceiling=ceiling
    )
    clave_pausa = (entidad_id, "entity_cut", None)
    bloqueada = clave_pausa in bloqueadas
    espera_released = clave_pausa in claves_released
    reevaluable = proteccion_cache is not None and proteccion_cache.permite_reevaluacion_released(
        entidad_id
    )
    if bloqueada and not (espera_released and reevaluable):
        contadores.skips_entidad[MOTIVO_VETO_PENDIENTE] += 1
        tick()
        return None
    # TEMPORADA 01 F: las exclusiones de la entrada se cuentan ANTES del
    # retorno de inertes: una inerte con bid heredado, mano del dueno o sin
    # centavo factible tambien es «no toco» para el aviso.
    _cuenta_excluidas_temporada(
        contadores,
        lecturas,
        entidad_id,
        current_bid,
        floor=floor,
        ceiling=ceiling,
        pendiente_t=pendiente_t,
    )
    plat_t = contadores.temporada_plat
    temporada_viva = plat_t is not None and plat_t.en_vivo
    tiene_pendiente_t = (
        isinstance(
            pendiente_t,
            (
                temporada.EntradaPendiente,
                temporada.AjustePendiente,
                temporada.RestauracionPendiente,
            ),
        )
        if pendiente_t is not None
        else (
            lecturas is not None
            and lecturas.tiene_pendiente(entidad_id, current_bid, piso=floor, techo=ceiling)
        )
    )
    entran_inertes = temporada_viva and not efecto_en_vuelo and tiene_pendiente_t
    if entidad_id in inertes and not entran_inertes:
        contadores.skips_entidad[MOTIVO_ENTIDAD_INERTE] += 1
        tick()
        return None
    if ad_group_id not in corte_pause_por_grupo:
        corte_pause_por_grupo[ad_group_id] = evidencia_ad_groups.get(ad_group_id)
    evidencia = corte_pause_por_grupo[ad_group_id]
    mult_baja_hoja = (
        frontera_h.mult_cortes
        if (frontera_h is not None and frontera_h.fase_hoja == "baja" and temporada_viva)
        else None
    )
    corte_pause = cortes.umbral_corte(evidencia, "pause", mult_baja=mult_baja_hoja)
    target_margen_familia, snapshot_fam = _margen_familia_de_hoja(
        familias_ciclo, campaign_id, entidad_id
    )
    previo = familias_ciclo.previos.get(entidad_id)
    target_base = g.cascada_target_acos(
        goal.target_acos_pct,
        setting_target,
        margen_plataforma,
        goal.scope,
        target_margen_familia,
    )
    meta_viva = _meta_viva(
        productos_ciclo, goal=goal, ad_group_id=ad_group_id, previo=previo, destino=target_base
    )
    if meta_viva == MOTIVO_PRODUCTO_SIN_EVIDENCIA:
        if productos_ciclo is not None:
            productos_ciclo.hojas_sin_evidencia.add(entidad_id)
        contadores.skips_entidad[MOTIVO_PRODUCTO_SIN_EVIDENCIA] += 1
        tick()
        return None
    assert not isinstance(meta_viva, str)
    target_margen_producto = meta_viva.resolucion.aplicado if meta_viva is not None else None
    if meta_viva is not None:
        assert productos_ciclo is not None
        productos_ciclo.hojas_aptas[entidad_id] = meta_viva.product_id
    target, procedencia = _resuelve_target_y_procedencia(
        goal,
        setting_target,
        margen_plataforma,
        target_margen_familia,
        target_margen_producto=target_margen_producto,
    )
    if target is None:
        _anota_sombra(
            productos_ciclo,
            entidad_id=entidad_id,
            ad_group_id=ad_group_id,
            meta_viva=meta_viva,
            target=None,
            procedencia=None,
            actual=Mantener(MOTIVO_SIN_TARGET),
        )
        contadores.skips_entidad[MOTIVO_SIN_TARGET] += 1
        tick()
        return None
    assert procedencia is not None
    snapshot = {
        "margen_plataforma": snapshot_margen,
        "margen_familia": snapshot_fam,
        "margen_producto": meta_viva.snapshot() if meta_viva is not None else None,
    }.get(procedencia)
    evaluacion_producto = meta_viva.product_id if meta_viva is not None else None
    contadores.targets[entidad_id] = (target, procedencia)
    # ARREGLOS 05 J: apagar el motor de bids no congela el ancla que usa la
    # cosecha. La meta ya se resolvio y se guardo; solo no hay decision de hoja.
    if politica is None:
        _anota_sombra(
            productos_ciclo,
            entidad_id=entidad_id,
            ad_group_id=ad_group_id,
            meta_viva=meta_viva,
            target=target,
            procedencia=procedencia,
            actual=Mantener(MOTIVO_POLITICA_APAGADA),
        )
        contadores.skips_entidad[MOTIVO_POLITICA_APAGADA] += 1
        tick()
        return None
    mult_live = cerca_live = None
    if temporada_viva and frontera_h is not None:
        cerca_live = frontera_h.cerca_hoja
        if frontera_h.fase_hoja == "baja":
            mult_live = frontera_h.mult_cortes
    costo_piso, cortes_hoja, pausa = _insumos_pausa(
        conn,
        platform=platform,
        entidad_id=entidad_id,
        decided_at=decided_at,
        corte_pause=corte_pause,
        politica_economica=politica_economica,
        proteccion_cache=proteccion_cache,
        reciente_cache=reciente_cache,
        mult_baja=mult_live,
        cerca=cerca_live,
    )
    assert lecturas is not None
    equilibrio_hoja = (
        meta_viva.equilibrio_pct
        if meta_viva is not None
        and meta_viva.version == productos.POLITICA_ECONOMIA
        and procedencia == "margen_producto"
        else None
    )
    pausa_sombra = _pausa_sombra(
        conn,
        contadores=contadores,
        platform=platform,
        entidad_id=entidad_id,
        decided_at=decided_at,
        frontera_h=frontera_h,
        en_vuelo=efecto_en_vuelo,
        evidencia=evidencia,
        politica_economica=politica_economica,
        proteccion_cache=proteccion_cache,
        reciente_cache=reciente_cache,
    )
    caso, caso_sombra = lecturas.casos(
        conn,
        hoja_id=entidad_id,
        ad_group_id=ad_group_id,
        bid=BidVigente(valor=current_bid, moneda=bid_currency, piso=floor, techo=ceiling),
        target_acos_pct=target,
        pausa=pausa,
        pausa_sombra=pausa_sombra,
        equilibrio_acos_pct=equilibrio_hoja,
        procedencia=procedencia,
        con_temporada=not efecto_en_vuelo,
        frontera_h=frontera_h,
        synced_at=synced_at,
    )
    return PreparacionHoja(
        entidad_id=entidad_id,
        ad_group_id=ad_group_id,
        current_bid=current_bid,
        goal=goal,
        floor=floor,
        ceiling=ceiling,
        pendiente_t=pendiente_t,
        frontera_h=frontera_h,
        bloqueada=bloqueada,
        evidencia=evidencia,
        corte_pause=corte_pause,
        target=target,
        procedencia=procedencia,
        meta_viva=meta_viva,
        snapshot=snapshot,
        evaluacion_producto=evaluacion_producto,
        costo_piso=costo_piso,
        cortes_hoja=cortes_hoja,
        pausa=pausa,
        caso=caso,
        caso_sombra=caso_sombra,
    )


def _evalua_hoja(
    conn: psycopg.Connection,
    preparacion: PreparacionHoja,
    contexto: ContextoHoja,
    salida: SalidaRecorrido,
) -> EvaluacionHoja:
    """Decisor real, comparacion de sombra y proteccion; sin serializar ni Amazon."""
    contadores = salida.contadores
    veredicto = contexto.decisor(preparacion.caso)
    salida.tick()
    _anota_evaluacion_economica(
        contadores,
        entidad_id=preparacion.entidad_id,
        platform=contexto.platform,
        modo_economica=contexto.modo_economica,
        economia_live=contexto.economia_live,
        cortes_hoja=preparacion.cortes_hoja,
        reciente=preparacion.caso.pausa.reciente_economica,
        target=preparacion.target,
        exceso_minimo=preparacion.pausa.exceso_minimo,
        decided_at=contexto.decided_at,
    )
    veredicto_sombra = (
        contexto.decisor(preparacion.caso_sombra) if preparacion.caso_sombra is not None else None
    )
    protegida = _proteccion_activa(
        platform=contexto.platform,
        entidad_id=preparacion.entidad_id,
        target=preparacion.target,
        corte_pause=preparacion.corte_pause,
        cortes_hoja=preparacion.cortes_hoja,
        costo_piso=preparacion.costo_piso,
        pausa=preparacion.pausa,
        proteccion_cache=contexto.proteccion_cache,
        contadores=contadores,
        decided_at=contexto.decided_at,
    )
    return EvaluacionHoja(
        preparacion=preparacion,
        veredicto=veredicto,
        veredicto_sombra=veredicto_sombra,
        protegida=protegida,
    )


def _concreta_hoja(
    conn: psycopg.Connection,
    evaluacion: EvaluacionHoja,
    contexto: ContextoHoja,
    salida: SalidaRecorrido,
) -> None:
    """Gates posteriores, cooldown, freeze y anexo del unico pendiente."""
    preparacion = evaluacion.preparacion
    entidad_id = preparacion.entidad_id
    ad_group_id = preparacion.ad_group_id
    current_bid = preparacion.current_bid
    goal = preparacion.goal
    floor = preparacion.floor
    ceiling = preparacion.ceiling
    pendiente_t = preparacion.pendiente_t
    frontera_h = preparacion.frontera_h
    bloqueada = preparacion.bloqueada
    evidencia = preparacion.evidencia
    corte_pause = preparacion.corte_pause
    target = preparacion.target
    procedencia = preparacion.procedencia
    meta_viva = preparacion.meta_viva
    snapshot = preparacion.snapshot
    evaluacion_producto = preparacion.evaluacion_producto
    costo_piso = preparacion.costo_piso
    caso = preparacion.caso
    caso_sombra = preparacion.caso_sombra
    veredicto = evaluacion.veredicto
    veredicto_sombra = evaluacion.veredicto_sombra
    protegida = evaluacion.protegida
    modo = contexto.modo
    decided_at = contexto.decided_at
    lecturas = contexto.lecturas
    grupos_pausa_producto = contexto.grupos_pausa_producto
    hojas_bid_en_vuelo = contexto.hojas_bid_en_vuelo
    contadores = salida.contadores
    pendientes = salida.pendientes
    productos_ciclo = contadores.productos
    _anota_regreso_retenido(
        contadores,
        lecturas,
        caso,
        veredicto,
        frontera_h,
        entidad_id,
        current_bid,
        floor=floor,
        techo=ceiling,
        pendiente_t=pendiente_t,
    )
    if caso_sombra is not None:
        _compara_temporada(contadores, entidad_id, caso, veredicto, veredicto_sombra, caso_sombra)
    _anota_sombra(
        productos_ciclo,
        entidad_id=entidad_id,
        ad_group_id=ad_group_id,
        meta_viva=meta_viva,
        target=target,
        procedencia=procedencia,
        actual=veredicto,
    )
    if isinstance(veredicto, Pausar) and (bloqueada or protegida):
        contadores.skips_entidad[MOTIVO_VETO_PENDIENTE] += 1
        return
    if isinstance(veredicto, Mantener):
        contadores.skips_entidad[veredicto.motivo] += 1
        return
    if entidad_id in hojas_bid_en_vuelo and not isinstance(veredicto, Pausar):
        contadores.skips_entidad[MOTIVO_BID_EN_VUELO] += 1
        return
    if (
        ad_group_id in grupos_pausa_producto
        and not isinstance(veredicto, Pausar)
        and current_bid is not None
        and veredicto.bid_nuevo > current_bid
    ):
        contadores.skips_entidad[MOTIVO_PAUSA_PRODUCTO_PENDIENTE] += 1
        return
    if isinstance(veredicto, Pausar) and g.en_cooldown(
        conn, entidad_id, ahora=decided_at, kind="pause"
    ):
        contadores.skips_entidad[MOTIVO_COOLDOWN_7D] += 1
        return
    pendiente = _estampa_temporada(
        pendiente_bid(
            caso,
            veredicto,
            modo=modo,
            goal=goal,
            decidido_el=decided_at,
            procedencia=procedencia,
            snapshot=snapshot,
            corte=corte_pause,
            evidencia=evidencia,
            cost_min=costo_piso,
        ),
        frontera_h,
    )
    pendientes.append(replace(pendiente, evaluacion_producto=evaluacion_producto))
    contadores.decisiones["pause" if isinstance(veredicto, Pausar) else "bid"] += 1


def _emite_diferida(
    conn: psycopg.Connection,
    preparacion: PreparacionHoja,
    contexto: ContextoHoja,
    salida: SalidaRecorrido,
    caso_e,
    veredicto_e,
    sombra_e,
) -> None:
    """Concreta una pausa economica diferida cuando el mercado ya se conoce."""
    preparacion_e = replace(preparacion, caso=caso_e, caso_sombra=sombra_e)
    veredicto_sombra = contexto.decisor(sombra_e) if sombra_e is not None else None
    protegida = _proteccion_activa(
        platform=contexto.platform,
        entidad_id=preparacion_e.entidad_id,
        target=preparacion_e.target,
        corte_pause=preparacion_e.corte_pause,
        cortes_hoja=preparacion_e.cortes_hoja,
        costo_piso=preparacion_e.costo_piso,
        pausa=preparacion_e.pausa,
        proteccion_cache=contexto.proteccion_cache,
        contadores=salida.contadores,
        decided_at=contexto.decided_at,
    )
    evaluacion = EvaluacionHoja(
        preparacion=preparacion_e,
        veredicto=veredicto_e,
        veredicto_sombra=veredicto_sombra,
        protegida=protegida,
    )
    _concreta_hoja(conn, evaluacion, contexto, salida)


def _procesa_decisora(
    conn: psycopg.Connection,
    *,
    fila,
    contexto: ContextoHoja,
    salida: SalidaRecorrido,
) -> None:
    """Orquesta las etapas reales de una hoja y conserva la emision diferida."""
    preparacion = _prepara_hoja(conn, fila, contexto, salida)
    if preparacion is None:
        return
    evaluacion = _evalua_hoja(conn, preparacion, contexto, salida)
    pausas_diferidas = salida.pausas_diferidas
    veredicto = evaluacion.veredicto
    # P03: en `live` las pausas economicas se difieren hasta conocer el total
    # del mercado; con 6 o mas el cortacircuito las retira y re-juzga la puja.
    # Solo se difieren las EMITIBLES: una hoja bloqueada por veto o por el
    # cooldown de pausa no llegaria a la cola, asi que no debe inflar el tope
    # (si lo hiciera, 5 pausas validas + 1 en cooldown retirarian las 5).
    # `_proteccion_activa` no puede frenar un `pausar` de v2: la misma funcion
    # pura con el mismo caso devuelve `pause_economica`, nunca protegida.
    if (
        contexto.economia_live
        and pausas_diferidas is not None
        and isinstance(veredicto, Pausar)
        and veredicto.motivo == MOTIVO_PAUSE_ECONOMICA
        and not preparacion.bloqueada
        and not g.en_cooldown(conn, preparacion.entidad_id, ahora=contexto.decided_at, kind="pause")
    ):
        pausas_diferidas.append(
            (
                preparacion.caso,
                veredicto,
                preparacion.caso_sombra,
                partial(_emite_diferida, conn, preparacion, contexto, salida),
            )
        )
        return
    _concreta_hoja(conn, evaluacion, contexto, salida)


def _anota_evaluacion_economica(
    contadores: _Contadores,
    *,
    entidad_id: int,
    platform: str,
    modo_economica: str,
    economia_live: bool,
    cortes_hoja: windows.AgregadoMetricas | None,
    reciente,
    target: Decimal,
    exceso_minimo: Decimal | None,
    decided_at: dt.datetime,
) -> None:
    """Registra UNA fila por hoja elegible (seccion 3.9 del plan).

    Sin ventana de cortes no hay columnas ciertas: la hoja se cuenta en
    `sin_cortes` y no se escribe. En `live` la regla la vuelve a correr
    `_decide_pause` (misma funcion pura, misma entrada congelada)."""
    if modo_economica == "off":
        return
    if cortes_hoja is None:
        contadores.pausa_economica_sin_cortes += 1
        return
    moneda = PLATAFORMAS_MONEDA[platform]
    entrada = EntradaPausaEconomica(
        cortes=cortes_hoja,
        reciente=reciente,
        moneda=moneda,
        target_acos_pct=target,
        exceso_minimo=(
            exceso_minimo if exceso_minimo is not None else regla_pausa.EXCESO_MINIMO[moneda]
        ),
    )
    contadores.pausa_economica_evals.append(
        pausa_economica_io.EvaluacionPausa(
            ad_entity_id=entidad_id,
            platform=platform,
            modo="live" if economia_live else "shadow",
            decided_at=decided_at,
            ventana_desde=cortes_hoja.window_end + dt.timedelta(days=1),
            ventana_hasta=decided_at.astimezone(dt.UTC).date() - dt.timedelta(days=1),
            moneda=moneda,
            target_acos_pct=target,
            entrada=entrada,
            veredicto=evalua_pausa_economica(entrada),
        )
    )
