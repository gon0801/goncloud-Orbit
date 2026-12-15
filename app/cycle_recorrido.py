"""Recorrido TX2 (REPEATABLE READ) de entidades y ad groups del ciclo Ads.

Extraido de `app/cycle.py` (Ola D1): lectura de goals, gates de entidad,
recorrido de decisoras (hojas) y grupos (terminos/harvest), y construccion de
la lista de `_Pendiente` y `_Contadores` dentro de TX2.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import replace
from decimal import Decimal

import psycopg

from app import (
    apply,
    apply_cola,
    cycle_presupuesto,
    pausa_economica_io,
    propuestas_campana,
    proteccion_venta,
    temporada_io,
)
from app.cycle_grupos import (
    _SQL_GRUPOS,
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
    _procesa_grupo,
    _resuelve_target_y_procedencia,
    _saltos_previos,
    lee_goals,
)
from app.cycle_serializacion import (
    _Pendiente,
    _proteccion_activa,
    pendiente_bid,
)
from app.cycle_sombra import (
    MOTIVO_PRODUCTO_SIN_EVIDENCIA,
    _anota_sombra,
    _evalua_productos,
    _insumos_pausa,
    _meta_viva,
    _pendientes_pausa_producto,
    _ProductosCiclo,
)
from app.cycle_target import (
    _FamiliasCiclo,
    _lee_familias_ciclo,
    _margen_familia_de_hoja,
    _resuelve_target_ciclo,
    _TargetCiclo,
)
from app.cycle_temporada import (
    _anota_regreso_retenido,
    _compara_temporada,
    _estampa_temporada,
    _frontera_temporada,
    _pausa_sombra,
)
from app.lecturas_caso import LecturasPlataforma, lee_plataforma
from app.optimizer import cortes, hygiene, productos, temporada, windows
from app.optimizer import goals as g
from app.optimizer import pausa_economica as regla_pausa
from app.optimizer.bid import PLATAFORMAS_MONEDA
from app.optimizer.caso import (
    BidVigente,
    EconomiaPlataforma,
    InsumosRecuperacion,
    VersionProteccion,
)
from app.optimizer.pausa_economica import (
    MOTIVO_PAUSE_ECONOMICA,
    POLITICA_PAUSE_ECONOMICA_V2,
    TOPE_PAUSA_ECONOMICA_CICLO,
    EntradaPausaEconomica,
    evalua_pausa_economica,
)
from app.optimizer.politica import Mantener, Pausar, decide
from app.optimizer.ubicacion import (
    decide_ubicacion,
    modo_efectivo,
    modo_ubicacion_desde_settings,
)
from app.redaction import scrub
from app.ubicacion_io import lee_casos

_SQL_CAMPANAS = """
SELECT c.id, s.acos_target
  FROM ad_entity c
  LEFT JOIN ad_entity_state s ON s.ad_entity_id = c.id
 WHERE c.platform = %s::platform AND c.kind = 'campaign'
"""

_SQL_DECISORAS = """
SELECT k.id, k.parent_id AS ad_group_id, ag.parent_id AS campaign_id,
       s.current_bid, s.bid_currency, s.status, s.acos_target,
       sg.status AS status_grupo, sc.status AS status_campana, s.synced_at
  FROM ad_entity k
  JOIN ad_entity ag ON ag.id = k.parent_id AND ag.kind = 'ad_group'
  LEFT JOIN ad_entity_state s ON s.ad_entity_id = k.id
  LEFT JOIN ad_entity_state sg ON sg.ad_entity_id = ag.id
  LEFT JOIN ad_entity_state sc ON sc.ad_entity_id = ag.parent_id
 WHERE k.platform = %s::platform AND k.kind IN ('keyword', 'product_target')
 ORDER BY k.id
"""

_SQL_INERTES = "SELECT id FROM v_entidad_inerte WHERE platform = %s::platform"

_SQL_GRUPOS_PAUSA_PRODUCTO = apply_cola.SQL_GRUPOS_PAUSA_PRODUCTO


_SQL_TIENE_GRUPOS_FABRICA = "SELECT to_regclass('public.campana_grupo_rol') IS NOT NULL"


_MOTIVOS_EXCLUIDAS_TEMPORADA = frozenset({"dueno_decidio", "bid_heredado", "sin_centavo_factible"})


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


def _procesa_decisora(  # noqa: PLR0915 - recorrido unico de una hoja
    conn: psycopg.Connection,
    *,
    fila,
    platform: str,
    setting_target: Decimal | None,
    goals: tuple[g.Goal | None, dict[int, g.Goal]],
    modo: str,
    decided_at: dt.datetime,
    contadores: _Contadores,
    pendientes: list[_Pendiente],
    tick,
    evidencia_ad_groups: dict[int, windows.EvidenciaAdGroup],
    corte_pause_por_grupo: dict[int, windows.EvidenciaAdGroup | None],
    bloqueadas: set[tuple[int, str, str | None]],
    inertes: set[int],
    margen_plataforma: Decimal | None,
    snapshot_margen: dict,
    familias_ciclo: _FamiliasCiclo,
    modo_economica: str,
    politica: str | None,
    politica_economica: str | None,
    economia_live: bool,
    lecturas: LecturasPlataforma | None,
    productos_ciclo: _ProductosCiclo | None = None,
    grupos_pausa_producto: frozenset[int] = frozenset(),
    hojas_bid_en_vuelo: frozenset[int] = frozenset(),
    proteccion_cache: proteccion_venta.CacheProteccion | None = None,
    claves_released: frozenset[tuple[int, str, str | None]] = frozenset(),
    reciente_cache: pausa_economica_io.CacheRecienteEconomica | None = None,
    pausas_diferidas: list | None = None,
    decisor=decide,
) -> None:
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
        return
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
        return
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
        return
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
        return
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
        return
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
        return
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
    veredicto = decisor(caso)
    tick()
    _anota_evaluacion_economica(
        contadores,
        entidad_id=entidad_id,
        platform=platform,
        modo_economica=modo_economica,
        economia_live=economia_live,
        cortes_hoja=cortes_hoja,
        reciente=caso.pausa.reciente_economica,
        target=target,
        exceso_minimo=pausa.exceso_minimo,
        decided_at=decided_at,
    )

    def _emite(caso_e, veredicto_e, sombra_e) -> None:
        _anota_regreso_retenido(
            contadores,
            lecturas,
            caso_e,
            veredicto_e,
            frontera_h,
            entidad_id,
            current_bid,
            floor=floor,
            techo=ceiling,
            pendiente_t=pendiente_t,
        )
        if sombra_e is not None:
            _compara_temporada(
                contadores, entidad_id, caso_e, veredicto_e, decisor(sombra_e), sombra_e
            )
        _anota_sombra(
            productos_ciclo,
            entidad_id=entidad_id,
            ad_group_id=ad_group_id,
            meta_viva=meta_viva,
            target=target,
            procedencia=procedencia,
            actual=veredicto_e,
        )
        protegida = _proteccion_activa(
            platform=platform,
            entidad_id=entidad_id,
            target=target,
            corte_pause=corte_pause,
            cortes_hoja=cortes_hoja,
            costo_piso=costo_piso,
            pausa=pausa,
            proteccion_cache=proteccion_cache,
            contadores=contadores,
            decided_at=decided_at,
        )
        if isinstance(veredicto_e, Pausar) and (bloqueada or protegida):
            contadores.skips_entidad[MOTIVO_VETO_PENDIENTE] += 1
            return
        if isinstance(veredicto_e, Mantener):
            contadores.skips_entidad[veredicto_e.motivo] += 1
            return
        if entidad_id in hojas_bid_en_vuelo and not isinstance(veredicto_e, Pausar):
            contadores.skips_entidad[MOTIVO_BID_EN_VUELO] += 1
            return
        if (
            ad_group_id in grupos_pausa_producto
            and not isinstance(veredicto_e, Pausar)
            and current_bid is not None
            and veredicto_e.bid_nuevo > current_bid
        ):
            contadores.skips_entidad[MOTIVO_PAUSA_PRODUCTO_PENDIENTE] += 1
            return
        if isinstance(veredicto_e, Pausar) and g.en_cooldown(
            conn, entidad_id, ahora=decided_at, kind="pause"
        ):
            contadores.skips_entidad[MOTIVO_COOLDOWN_7D] += 1
            return
        pendiente = _estampa_temporada(
            pendiente_bid(
                caso_e,
                veredicto_e,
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
        contadores.decisiones["pause" if isinstance(veredicto_e, Pausar) else "bid"] += 1

    # P03: en `live` las pausas economicas se difieren hasta conocer el total
    # del mercado; con 6 o mas el cortacircuito las retira y re-juzga la puja.
    # Solo se difieren las EMITIBLES: una hoja bloqueada por veto o por el
    # cooldown de pausa no llegaria a la cola, asi que no debe inflar el tope
    # (si lo hiciera, 5 pausas validas + 1 en cooldown retirarian las 5).
    # `_proteccion_activa` no puede frenar un `pausar` de v2: la misma funcion
    # pura con el mismo caso devuelve `pause_economica`, nunca protegida.
    if (
        economia_live
        and pausas_diferidas is not None
        and isinstance(veredicto, Pausar)
        and veredicto.motivo == MOTIVO_PAUSE_ECONOMICA
        and not bloqueada
        and not g.en_cooldown(conn, entidad_id, ahora=decided_at, kind="pause")
    ):
        pausas_diferidas.append((caso, veredicto, caso_sombra, _emite))
        return
    _emite(caso, veredicto, caso_sombra)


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


def _rejuzga_pausas_economicas(contadores: _Contadores, pausas_diferidas: list, decisor) -> None:
    """Cortacircuito `TOPE_PAUSA_ECONOMICA_CICLO`: con mas de 5 pausas
    economicas EMITIBLES en el mercado se retiran todas, se re-juzga la puja
    con el caso CONGELADO sin politica economica (replay exacto) y se avisa por
    Telegram. `pausas_diferidas` solo trae candidatas que pasaron las guardas de
    emision (veto y cooldown de pausa), asi que el tope mide lo que de verdad
    habria llegado a la cola.

    Las filas de evaluacion se insertan igual en TX3 (`veredicto='pausar'`,
    `decision_id NULL`): la auditoria no se pierde."""
    if len(pausas_diferidas) > TOPE_PAUSA_ECONOMICA_CICLO:
        contadores.pausa_economica_anomalia_tope = True
        contadores.skips_entidad["pausa_economica_anomalia_tope"] += len(pausas_diferidas)
        for caso, _veredicto, sombra, emite in pausas_diferidas:
            caso_sin = replace(
                caso, pausa=replace(caso.pausa, politica_economica=None, reciente_economica=None)
            )
            sombra_sin = (
                None
                if sombra is None
                else replace(
                    sombra,
                    pausa=replace(sombra.pausa, politica_economica=None, reciente_economica=None),
                )
            )
            emite(caso_sin, decisor(caso_sin), sombra_sin)
        return
    for caso, veredicto, sombra, emite in pausas_diferidas:
        emite(caso, veredicto, sombra)


def _carga_reciente_cache(
    conn, platform: str, decided_at: dt.datetime, contadores
) -> object | None:
    """Carga el cache reciente en su propio SAVEPOINT (P03, TX2).

    Un error SQL del lector no aborta TX2: se anota en
    `notes.pausa_economica.error` y se devuelve None. En `live` eso entrega
    `reciente_economica=None` a la regla pura (cero pausas economicas ese
    ciclo) y las pujas `live` siguen intactas."""
    try:
        with conn.transaction():
            return pausa_economica_io.lee_cache_reciente(conn, platform, ahora=decided_at)
    except Exception as exc:
        contadores.pausa_economica_error = scrub(str(exc)) or type(exc).__name__
        return None


def _recorre_plataforma(
    conn: psycopg.Connection,
    *,
    platform: str,
    settings: dict,
    modo: str,
    decided_at: dt.datetime,
    contadores: _Contadores,
    pendientes: list[_Pendiente],
    tick,
    bloqueadas: set[tuple[int, str, str | None]],
    cycle_id: int,
    proteccion_version: VersionProteccion | None,
    decisor=decide,
) -> _TargetCiclo:
    reservas_harvest = ReservasHarvest()
    setting_target = g.target_desde_settings(settings, platform)
    target_ciclo = _resuelve_target_ciclo(
        conn,
        platform=platform,
        settings=settings,
        setting_target=setting_target,
        cycle_id=cycle_id,
        decided_at=decided_at,
    )
    modo_economia = (
        productos.economia_desde_settings(settings, platform)
        if platform in productos.PLATAFORMAS
        else productos.ECONOMIA_AUTO03
    )
    destino_familia = target_ciclo.margen if target_ciclo.margen is not None else setting_target
    familias_ciclo = _lee_familias_ciclo(
        conn,
        platform=platform,
        cycle_id=cycle_id,
        hoy=decided_at.date(),
        fraccion=g.fraccion_desde_settings(settings, platform),
        destino=destino_familia,
        economia=modo_economia,
    )
    target_ciclo = replace(
        target_ciclo, snapshot={**target_ciclo.snapshot, "familias": familias_ciclo.notas}
    )
    ids_campanas = [fila[0] for fila in conn.execute(_SQL_CAMPANAS, (platform,)).fetchall()]
    goals = lee_goals(conn, platform, ids_campanas)
    if platform in productos.PLATAFORMAS:
        modos = productos.modos_desde_settings(settings, platform)
        if modos != productos.ModosProducto("off", "off"):
            contadores.productos = _evalua_productos(
                conn,
                platform=platform,
                settings=settings,
                decided_at=decided_at,
                goals=goals,
                modos=modos,
                economia=modo_economia,
            )
    if g.propuestas_campana_desde_settings(settings):
        contadores.propuestas_campana = propuestas_campana.lee_evaluaciones(
            conn,
            platform=platform,
            decidido=decided_at,
            settings=settings,
            target_margen=target_ciclo.margen,
        )
    evidencia_ad_groups = windows.ventanas_evidencia_ad_group(conn, platform, decided_at)
    keywords_propias = hygiene.keywords_exactas_por_grupo(conn, platform)
    if proteccion_version is not None:
        proteccion_cache = proteccion_venta.lee_cache(
            conn, platform, decided_at, version=proteccion_version
        )
        claves_released = apply_cola.claves_released(conn, platform)
    else:
        proteccion_cache = None
        claves_released = frozenset()
    inertes = {f[0] for f in conn.execute(_SQL_INERTES, (platform,)).fetchall()}
    grupos_pausa_producto = apply_cola.grupos_con_pausa_producto(conn, platform)
    hojas_bid_en_vuelo = apply.hojas_con_bid_sin_sello(conn, platform)
    tiene_grupos_fabrica = bool(conn.execute(_SQL_TIENE_GRUPOS_FABRICA).fetchone()[0])
    corte_pause_por_grupo: dict[int, windows.EvidenciaAdGroup | None] = {}
    politica = g.politica_bid_desde_settings(settings, platform)
    modo_economica = regla_pausa.modo_pausa_economica_desde_settings(settings, platform)
    economia_activa = politica is not None and modo_economica != "off"
    politica_economica = POLITICA_PAUSE_ECONOMICA_V2 if modo_economica == "live" else None
    reciente_cache = (
        _carga_reciente_cache(conn, platform, decided_at, contadores) if economia_activa else None
    )
    version_economia = g.version_economia_cambio_desde_settings(settings, platform)
    plat_t = None
    rec_r = None
    topada_r = None
    if politica is not None:
        overlay = target_ciclo.overlay
        modo_t = overlay.modo if overlay is not None else None
        if overlay is not None and modo_t is not None:
            # ARREGLOS 05 F: la configuracion estacional se resolvio UNA vez en
            # `_resuelve_target_ciclo` y viaja congelada en el snapshot; aqui se
            # reutiliza para el estado del dia (regla 2: un numero, una fuente).
            assert overlay.config is not None and overlay.estacion is not None
            estado_t = temporada_io.lee_estado(conn, platform, overlay.estacion.dia)
            estado_t = replace(
                estado_t,
                episodio=temporada_io.episodio_vigente_en_estacion(
                    estado_t.episodio, overlay.estacion
                ),
            )
            plat_t = temporada_io.TemporadaPlataforma(
                estacion=overlay.estacion,
                modo=overlay.modo,
                config=overlay.config,
                meta_alta_pct=overlay.meta_alta_pct,
                estado=estado_t,
            )
            contadores.temporada_plat = plat_t
        modo_r = temporada.modo_recuperacion_desde_settings(settings, platform)
        if modo_r is not None:
            # Tambien en practica: el segundo caso (sombra) lleva el marcador y
            # el caso que decide no (diseno, decision 12). Sin esto la practica
            # nunca compara R6r y el encendido llega sin sus numeros.
            rec_r = InsumosRecuperacion(
                version="recuperacion_v1",
                memoria_dias=temporada.memoria_recuperacion_desde_settings(settings, platform),
            )
        if modo_r is not None or modo_t is not None:
            topada_r = temporada.campana_topada_desde_settings(settings)
    economia = EconomiaPlataforma(
        moneda=PLATAFORMAS_MONEDA[platform],
        equilibrio_acos_pct=target_ciclo.margen_neto_pct,
        gasto_para_concluir=g.gasto_para_concluir_desde_settings(settings, platform),
        confianza_recorte=g.confianza_recorte_desde_settings(settings, platform),
        confianza_subida=g.confianza_subida_desde_settings(settings, platform),
    )
    lecturas: LecturasPlataforma | None = None
    if politica is not None:
        lecturas = lee_plataforma(
            conn,
            platform,
            decided_at,
            economia=economia,
            version_economia=version_economia,
            temporada_plat=plat_t,
            recuperacion=rec_r,
            recuperacion_live=(modo_r == "live"),
            campana_topada=topada_r,
            presupuesto_live=(modo_r == "live" or modo_t == "live"),
        )
    comunes = dict(
        platform=platform,
        setting_target=setting_target,
        goals=goals,
        modo=modo,
        decided_at=decided_at,
        contadores=contadores,
        pendientes=pendientes,
        tick=tick,
        evidencia_ad_groups=evidencia_ad_groups,
        bloqueadas=bloqueadas,
        margen_plataforma=target_ciclo.margen,
        snapshot_margen={k: v for k, v in target_ciclo.snapshot.items() if k != "familias"},
        familias_ciclo=familias_ciclo,
    )
    pausas_diferidas: list = []
    for fila in conn.execute(_SQL_DECISORAS, (platform,)).fetchall():
        contadores.entidades += 1
        _procesa_decisora(
            conn,
            fila=fila,
            corte_pause_por_grupo=corte_pause_por_grupo,
            inertes=inertes,
            modo_economica=modo_economica,
            politica=politica,
            politica_economica=politica_economica,
            economia_live=(modo == "live" and modo_economica == "live"),
            lecturas=lecturas,
            productos_ciclo=contadores.productos,
            grupos_pausa_producto=grupos_pausa_producto,
            hojas_bid_en_vuelo=hojas_bid_en_vuelo,
            proteccion_cache=proteccion_cache,
            claves_released=claves_released,
            reciente_cache=reciente_cache,
            pausas_diferidas=pausas_diferidas,
            decisor=decisor,
            **comunes,
        )
    _rejuzga_pausas_economicas(contadores, pausas_diferidas, decisor)
    if economia_activa:
        contadores.pausa_economica_resumen = pausa_economica_io.resumen_evals(
            contadores.pausa_economica_evals,
            sin_cortes=contadores.pausa_economica_sin_cortes,
            anomalia_tope=contadores.pausa_economica_anomalia_tope,
        )
        if contadores.pausa_economica_error is not None:
            contadores.pausa_economica_resumen["error"] = contadores.pausa_economica_error
    for fila in conn.execute(_SQL_GRUPOS, (platform,)).fetchall():
        contadores.ad_groups += 1
        _procesa_grupo(
            conn,
            fila=fila,
            keywords_propias=keywords_propias,
            tiene_grupos_fabrica=tiene_grupos_fabrica,
            reservas_harvest=reservas_harvest,
            **comunes,
        )
    if contadores.productos is not None and contadores.productos.modo_pausa != "off":
        for pendiente in _pendientes_pausa_producto(contadores.productos, decided_at=decided_at):
            pendientes.append(pendiente)
            contadores.decisiones["pause"] += 1
    modo_ubicacion = modo_ubicacion_desde_settings(settings, platform)
    if modo_ubicacion != "off":
        overlay_t = target_ciclo.overlay
        fase_temporada = (
            overlay_t.estacion.fase
            if overlay_t is not None and overlay_t.modo == "live" and overlay_t.estacion is not None
            else None
        )
        casos = lee_casos(
            conn,
            platform,
            decided_at,
            settings=settings,
            goals=goals[1],
            metas_hoja=contadores.targets,
            goal_plataforma=goals[0],
            economia=economia,
            fase_temporada=fase_temporada,
        )
        for caso in casos:
            objetivo = g.resuelve_goal(goals[1].get(caso.campana_id), goals[0])
            modo_caso = modo_efectivo(
                modo, modo_ubicacion, objetivo.mode if objetivo is not None else "off"
            )
            if modo_caso != "off":
                contadores.ubicaciones.append((caso, modo_caso, decide_ubicacion(caso)))
    cycle_presupuesto.tx2_presupuestos(
        conn,
        platform=platform,
        settings=settings,
        decided_at=decided_at,
        contadores=contadores,
        goals=goals,
        target_margen_plataforma=target_ciclo.margen,
    )
    return target_ciclo


def _fase_lecturas(
    conn: psycopg.Connection,
    *,
    platform: str,
    settings: dict,
    modo: str,
    decided_at: dt.datetime,
    contadores: _Contadores,
    pendientes: list[_Pendiente],
    tick,
    cycle_id: int,
    proteccion_version: VersionProteccion | None,
    decisor=decide,
) -> tuple[windows.MotivoSkip | None, _TargetCiclo | None, dict[str, str] | None]:
    """TX2: guarda de plataforma + claves bloqueadas + recorrido en REPEATABLE READ."""
    with conn.transaction():
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        guarda = windows.guarda_plataforma(conn, platform, ahora=decided_at)
        if guarda is not None:
            return (guarda, None, None)
        bloqueadas = apply_cola.claves_bloqueadas(conn, platform, decided_at)
        target_ciclo = _recorre_plataforma(
            conn,
            platform=platform,
            settings=settings,
            modo=modo,
            decided_at=decided_at,
            contadores=contadores,
            pendientes=pendientes,
            tick=tick,
            bloqueadas=bloqueadas,
            cycle_id=cycle_id,
            proteccion_version=proteccion_version,
            decisor=decisor,
        )
        return (None, target_ciclo, _saltos_previos(conn, platform, cycle_id))
