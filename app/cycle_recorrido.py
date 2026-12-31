"""Recorrido TX2 (REPEATABLE READ) de entidades y ad groups del ciclo Ads.

Extraido de `app/cycle.py` (Ola D1): lectura de goals, gates de entidad,
recorrido de decisoras (hojas) y grupos (terminos/harvest), y construccion de
la lista de `_Pendiente` y `_Contadores` dentro de TX2. El pipeline de una hoja
vive en `app/cycle_hoja.py` (fase E2).
"""

from __future__ import annotations

import datetime as dt
from dataclasses import replace

import psycopg

from app import (
    apply_cola,
    apply_cuota,
    apply_negative,
    cycle_presupuesto,
    pausa_economica_io,
    propuestas_campana,
    proteccion_venta,
    temporada_io,
)
from app.cycle_grupos import (
    _SQL_GRUPOS,
    ContextoHoja,
    ReservasHarvest,
    SalidaRecorrido,
    _Contadores,
    _orden_grupos_por_modo_efectivo,
    _procesa_grupo,
    _saltos_previos,
    lee_goals,
)
from app.cycle_hoja import _procesa_decisora
from app.cycle_serializacion import _Pendiente
from app.cycle_sombra import _evalua_productos, _pendientes_pausa_producto
from app.cycle_target import _lee_familias_ciclo, _resuelve_target_ciclo, _TargetCiclo
from app.lecturas_caso import LecturasPlataforma, lee_plataforma
from app.optimizer import goals as g
from app.optimizer import hygiene, productos, temporada, windows
from app.optimizer import pausa_economica as regla_pausa
from app.optimizer.bid import PLATAFORMAS_MONEDA
from app.optimizer.caso import EconomiaPlataforma, InsumosRecuperacion, VersionProteccion
from app.optimizer.pausa_economica import POLITICA_PAUSE_ECONOMICA_V2, TOPE_PAUSA_ECONOMICA_CICLO
from app.optimizer.politica import decide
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

# Una hoja sin puja propia rige por la de su ad group: el par puja y moneda
# sale completo de uno de los dos, nunca mezclado.
_SQL_DECISORAS = """
SELECT k.id, k.parent_id AS ad_group_id, ag.parent_id AS campaign_id,
       CASE WHEN s.current_bid IS NULL THEN sg.current_bid ELSE s.current_bid END,
       CASE WHEN s.current_bid IS NULL THEN sg.bid_currency ELSE s.bid_currency END,
       s.status, s.acos_target,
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


def _arma_contexto(
    conn: psycopg.Connection,
    *,
    platform: str,
    settings: dict,
    modo: str,
    decided_at: dt.datetime,
    contadores: _Contadores,
    bloqueadas: set[tuple[int, str, str | None]],
    cycle_id: int,
    proteccion_version: VersionProteccion | None,
    decisor,
) -> tuple[ContextoHoja, _TargetCiclo, EconomiaPlataforma]:
    """Lecturas por lote de la plataforma, antes de recorrer hojas y grupos."""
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
    keywords_propias, bloqueos = (
        hygiene.keywords_exactas_por_grupo(conn, platform),
        apply_negative.bloqueos_confirmados(conn, platform),
    )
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
    hojas_bid_en_vuelo = apply_cuota.hojas_con_bid_sin_sello(conn, platform)
    tiene_grupos_fabrica = bool(conn.execute(_SQL_TIENE_GRUPOS_FABRICA).fetchone()[0])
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
    snapshot_margen = {k: v for k, v in target_ciclo.snapshot.items() if k != "familias"}
    contexto = ContextoHoja(
        platform=platform,
        setting_target=setting_target,
        goals=goals,
        modo=modo,
        decided_at=decided_at,
        evidencia_ad_groups=evidencia_ad_groups,
        bloqueadas=bloqueadas,
        inertes=inertes,
        margen_plataforma=target_ciclo.margen,
        snapshot_margen=snapshot_margen,
        familias_ciclo=familias_ciclo,
        modo_economica=modo_economica,
        politica=politica,
        politica_economica=politica_economica,
        economia_live=(modo == "live" and modo_economica == "live"),
        lecturas=lecturas,
        keywords_propias=keywords_propias,
        bloqueos=bloqueos,
        tiene_grupos_fabrica=tiene_grupos_fabrica,
        proteccion_version=proteccion_version,
        grupos_pausa_producto=grupos_pausa_producto,
        hojas_bid_en_vuelo=hojas_bid_en_vuelo,
        proteccion_cache=proteccion_cache,
        claves_released=claves_released,
        reciente_cache=reciente_cache,
        decisor=decisor,
    )
    return contexto, target_ciclo, economia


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
    """Hojas, grupos, productos, ubicaciones y presupuestos, en ese orden: fija
    los ids de decision, la cola y las llamadas."""
    contexto, target_ciclo, economia = _arma_contexto(
        conn,
        platform=platform,
        settings=settings,
        modo=modo,
        decided_at=decided_at,
        contadores=contadores,
        bloqueadas=bloqueadas,
        cycle_id=cycle_id,
        proteccion_version=proteccion_version,
        decisor=decisor,
    )
    goals = contexto.goals
    salida = SalidaRecorrido(
        contadores=contadores,
        pendientes=pendientes,
        reservas_harvest=ReservasHarvest(),
        corte_pause_por_grupo={},
        tick=tick,
    )
    for fila in conn.execute(_SQL_DECISORAS, (platform,)).fetchall():
        contadores.entidades += 1
        _procesa_decisora(conn, fila=fila, contexto=contexto, salida=salida)
    _rejuzga_pausas_economicas(contadores, salida.pausas_diferidas, decisor)
    if contexto.politica is not None and contexto.modo_economica != "off":
        contadores.pausa_economica_resumen = pausa_economica_io.resumen_evals(
            contadores.pausa_economica_evals,
            sin_cortes=contadores.pausa_economica_sin_cortes,
            anomalia_tope=contadores.pausa_economica_anomalia_tope,
        )
        if contadores.pausa_economica_error is not None:
            contadores.pausa_economica_resumen["error"] = contadores.pausa_economica_error
    for fila in _orden_grupos_por_modo_efectivo(
        conn.execute(_SQL_GRUPOS, (platform,)).fetchall(), goals, modo
    ):
        contadores.ad_groups += 1
        _procesa_grupo(conn, fila, contexto, salida)
    if contadores.productos is not None and contadores.productos.modo_pausa != "off":
        for pendiente in _pendientes_pausa_producto(contadores.productos, decided_at=decided_at):
            pendientes.append(pendiente)
            contadores.decisiones["pause"] += 1
    _decide_ubicaciones(conn, contexto, contadores, settings, target_ciclo, economia)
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


def _decide_ubicaciones(
    conn: psycopg.Connection,
    contexto: ContextoHoja,
    contadores: _Contadores,
    settings: dict,
    target_ciclo: _TargetCiclo,
    economia: EconomiaPlataforma,
) -> None:
    modo_ubicacion = modo_ubicacion_desde_settings(settings, contexto.platform)
    if modo_ubicacion == "off":
        return
    overlay_t = target_ciclo.overlay
    fase_temporada = (
        overlay_t.estacion.fase
        if overlay_t is not None and overlay_t.modo == "live" and overlay_t.estacion is not None
        else None
    )
    goal_plataforma, por_campana = contexto.goals
    casos = lee_casos(
        conn,
        contexto.platform,
        contexto.decided_at,
        settings=settings,
        goals=por_campana,
        metas_hoja=contadores.targets,
        goal_plataforma=goal_plataforma,
        economia=economia,
        fase_temporada=fase_temporada,
    )
    for caso in casos:
        objetivo = g.resuelve_goal(por_campana.get(caso.campana_id), goal_plataforma)
        modo_caso = modo_efectivo(
            contexto.modo, modo_ubicacion, objetivo.mode if objetivo is not None else "off"
        )
        if modo_caso != "off":
            contadores.ubicaciones.append((caso, modo_caso, decide_ubicacion(caso)))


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
