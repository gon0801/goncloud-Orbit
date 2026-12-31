"""Compuertas, cliente dedicado, fases TX2/TX3/apply y CLI de presupuestos (AUTO-05).

Concentra la integracion presupuestaria fuera de `app/cycle.py` (<= 1,148 lineas)
y fuera de `app/cli.py` (<= 900 lineas). `ads_optimizer_mode` nunca acota
presupuestos; `cliente_presupuesto` es independiente del `aplicador` de bids;
`solo_presupuestos=True` no hereda `plan_del_dia = not forzar` ni escribe
`decision_committed_at`.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import os
import socket
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import psycopg
from psycopg.conninfo import make_conninfo

from app import apply_presupuestos, config_write, cycle_notifica, presupuesto_io
from app.ads.client import AdsClientError
from app.ads.config import AdsConfigError
from app.apply_reversa import SinPerfilAjuste
from app.cycle_target import _resuelve_target_ciclo
from app.db import connect, tx_durable
from app.optimizer import goals as g
from app.optimizer.bid import PLATAFORMAS_MONEDA
from app.optimizer.presupuesto import (
    Abstencion,
    LotePresupuesto,
    ModoPresupuesto,
    PoliticaPresupuesto,
    decide_redistribucion,
)
from app.redaction import scrub

COMANDOS_CLI = ("presupuesto-modo", "presupuesto-ciclo", "presupuesto-recupera")


@dataclass(frozen=True)
class TrabajoPresupuestoPendiente:
    lotes_abiertos: tuple[int, ...] = ()
    autorizaciones_total_pendientes: tuple[int, ...] = ()
    reversas_autorizadas_pendientes: tuple[int, ...] = ()
    grupos_activos: tuple[tuple[int, ModoPresupuesto], ...] = ()

    @property
    def grupos_live(self) -> tuple[int, ...]:
        return tuple(gid for gid, m in self.grupos_activos if m == "live")

    @property
    def tiene_recuperacion(self) -> bool:
        return bool(
            self.lotes_abiertos
            or self.autorizaciones_total_pendientes
            or self.reversas_autorizadas_pendientes
        )

    @property
    def requiere_cliente(self) -> bool:
        return self.tiene_recuperacion or bool(self.grupos_live)

    @property
    def tiene_trabajo(self) -> bool:
        return self.tiene_recuperacion or bool(self.grupos_activos)


_SQL_TRABAJO = (
    "SELECT"
    " COALESCE((SELECT array_agg(lote_id ORDER BY lote_id) FROM v_presupuesto_lote_estado"
    "  WHERE platform = %s::platform AND NOT es_terminal"
    "  AND (%s::bigint IS NULL OR grupo_id = %s::bigint)), ARRAY[]::bigint[]),"
    " COALESCE((SELECT array_agg(a.id ORDER BY a.id) FROM presupuesto_autorizacion_total a"
    "  WHERE a.platform = %s::platform AND a.vence_el > %s"
    "  AND (%s::bigint IS NULL OR a.grupo_id = %s::bigint)"
    "  AND NOT EXISTS (SELECT 1 FROM presupuesto_lote l"
    "   WHERE l.autorizacion_total_id = a.id AND l.modo_origen = 'live')), ARRAY[]::bigint[]),"
    " COALESCE((SELECT array_agg(ra.id ORDER BY ra.id) FROM presupuesto_reversa_autorizacion ra"
    "  JOIN presupuesto_lote l ON l.id = ra.lote_id WHERE l.platform = %s::platform"
    "  AND (%s::bigint IS NULL OR l.grupo_id = %s::bigint)"
    "  AND NOT EXISTS (SELECT 1 FROM presupuesto_lote rl"
    "   WHERE rl.reversa_autorizacion_id = ra.id)), ARRAY[]::bigint[]),"
    " COALESCE((SELECT array_agg(id ORDER BY id) FROM campana_grupo"
    "  WHERE platform = %s::platform"
    "  AND (%s::bigint IS NULL OR id = %s::bigint)), ARRAY[]::bigint[])"
)


def trabajo_pendiente_presupuesto(
    conn: psycopg.Connection,
    platform: str,
    settings: Mapping[str, Any],
    *,
    ahora: dt.datetime,
    grupo_id: int | None = None,
) -> TrabajoPresupuestoPendiente:
    if platform not in PLATAFORMAS_MONEDA or not presupuesto_io.esquema_presupuestos_disponible(
        conn
    ):
        return TrabajoPresupuestoPendiente()
    au, gf = ahora.astimezone(dt.UTC), (None if grupo_id is None else int(grupo_id))
    params = (platform, gf, gf, platform, au, gf, gf, platform, gf, gf, platform, gf, gf)
    lotes, auths, revs, gids = conn.execute(_SQL_TRABAJO, params).fetchone()
    activos = tuple(
        (int(g_i), m)
        for g_i in gids
        if (m := presupuesto_io.modo_efectivo_presupuesto(settings, platform, int(g_i)))
        in ("shadow", "live")
    )
    return TrabajoPresupuestoPendiente(
        tuple(int(x) for x in lotes),
        tuple(int(x) for x in auths),
        tuple(int(x) for x in revs),
        activos,
    )


@dataclass(frozen=True)
class PlanPresupuesto:
    abrir_envelope: bool
    solo_recuperacion: bool
    omitir_bids: bool
    motivo_sin_trabajo: str | None
    trabajo: TrabajoPresupuestoPendiente


@dataclass(frozen=True)
class ResultadoGrupoTX2:
    grupo_id: int
    platform: str
    moneda: str
    modo: ModoPresupuesto
    resultado: LotePresupuesto | Abstencion


def carga_politica_para_grupo(
    grupo_id: int, settings: Mapping[str, Any] | None = None
) -> PoliticaPresupuesto | None:
    """Carga la politica aprobada para `grupo_id` desde `piloto.json` (sin defaults live)."""
    _ = settings
    gid_piloto, _plat, politica = presupuesto_io.carga_politica_piloto()
    if gid_piloto is None or politica is None or int(grupo_id) != int(gid_piloto):
        return None
    return politica


def resuelve_plan_presupuesto(
    conn: psycopg.Connection,
    *,
    platform: str,
    settings: Mapping[str, Any],
    modo_bids: str,
    ahora: dt.datetime,
    solo_presupuestos: bool,
    forzar: bool,
    grupo_id: int | None = None,
    plan_bids_origen: int | None = None,
    plan_bids_motivo: str | None = None,
) -> PlanPresupuesto:
    trabajo = trabajo_pendiente_presupuesto(
        conn, platform, settings, ahora=ahora, grupo_id=grupo_id
    )
    if solo_presupuestos:
        if forzar:
            if not trabajo.tiene_recuperacion:
                return PlanPresupuesto(False, True, True, "sin_trabajo", trabajo)
            return PlanPresupuesto(True, True, True, None, trabajo)
        if not trabajo.tiene_trabajo:
            return PlanPresupuesto(False, False, True, "sin_trabajo", trabajo)
        return PlanPresupuesto(True, False, True, None, trabajo)

    if plan_bids_motivo is not None:
        if trabajo.tiene_recuperacion:
            return PlanPresupuesto(True, True, True, None, trabajo)
        return PlanPresupuesto(False, False, False, plan_bids_motivo, trabajo)
    if plan_bids_origen is not None:
        return PlanPresupuesto(True, False, False, None, trabajo)
    if modo_bids == "off" and trabajo.tiene_trabajo:
        return PlanPresupuesto(True, not bool(trabajo.grupos_activos), True, None, trabajo)
    return PlanPresupuesto(True, False, False, None, trabajo)


def modo_envelope_presupuesto(trabajo: TrabajoPresupuestoPendiente) -> str:
    return "live" if trabajo.requiere_cliente else "shadow"


def _dsn_de_conn(conn: psycopg.Connection) -> str:
    dsn = conn.info.dsn
    if conn.info.password:
        dsn = make_conninfo(dsn, password=conn.info.password)
    return dsn


def reconcilia_lotes_presupuesto(
    conn: psycopg.Connection, cliente: Any, platform: str, *, cycle_id_ejecutor: int, tick=None
) -> dict[str, int]:
    """Concilia por lectura (solo GET/list, cero PUT) intentos abiertos de presupuestos live."""
    return apply_presupuestos.reconcilia_presupuestos(
        conn, cliente, platform, tick=tick, cycle_id_ejecutor=cycle_id_ejecutor
    ).como_dict()


def construye_cliente_presupuesto(
    conn: psycopg.Connection,
    *,
    platform: str,
    cycle_id_ejecutor: int,
    owner: str,
    job_key: str,
    tick: Callable[[], None],
    aplicador_factory: Callable[..., Any] | None,
    fabrica_defecto: Callable[..., Any],
    trabajo: TrabajoPresupuestoPendiente,
    forzar_construccion: bool = False,
) -> tuple[Any | None, Any | None, str | None]:
    """Construye `cliente_presupuesto` separado del `aplicador` de bids cuando hace falta."""
    if not forzar_construccion and not trabajo.requiere_cliente:
        return None, None, None
    from app.cycle_apply import SinPerfilAplicar

    fabrica = aplicador_factory if aplicador_factory is not None else fabrica_defecto
    ap = None
    try:
        ap = fabrica(
            conn,
            platform=platform,
            cycle_id_ejecutor=cycle_id_ejecutor,
            owner=owner,
            job_key=job_key,
            tick=tick,
        )
        cliente = ap._cliente()
    except (AdsClientError, SinPerfilAplicar, SinPerfilAjuste, AdsConfigError) as exc:
        conn.rollback()
        if ap is not None and callable(getattr(ap, "close", None)):
            with contextlib.suppress(Exception):
                ap.close()
        return None, None, scrub(str(exc)) or type(exc).__name__
    return cliente, ap, None


def fase_reconcilia_presupuestos(
    conn: psycopg.Connection,
    *,
    platform: str,
    cycle_id_ejecutor: int,
    owner: str,
    job_key: str,
    guard: Callable[[], None],
    aplicador_factory: Callable[..., Any] | None,
    fabrica_defecto: Callable[..., Any],
    settings: Mapping[str, Any],
    ahora: dt.datetime,
    grupo_id: int | None = None,
) -> tuple[Any | None, Any | None, dict[str, Any]]:
    trabajo = trabajo_pendiente_presupuesto(
        conn, platform, settings, ahora=ahora, grupo_id=grupo_id
    )
    cliente, dueno, error = construye_cliente_presupuesto(
        conn,
        platform=platform,
        cycle_id_ejecutor=cycle_id_ejecutor,
        owner=owner,
        job_key=job_key,
        tick=guard,
        aplicador_factory=aplicador_factory,
        fabrica_defecto=fabrica_defecto,
        trabajo=trabajo,
    )
    if error is not None:
        return None, None, {"presupuesto_reconcilia_error": error}
    notas: dict[str, Any] = {}
    if cliente is not None and trabajo.lotes_abiertos:
        try:
            res = reconcilia_lotes_presupuesto(
                conn, cliente, platform, cycle_id_ejecutor=cycle_id_ejecutor, tick=guard
            )
            conn.commit()
            notas["presupuesto_reconciliado"] = res
        except (AdsClientError, AdsConfigError) as exc:
            conn.rollback()
            notas["presupuesto_reconcilia_error"] = scrub(str(exc)) or type(exc).__name__
            if apply_presupuestos.es_auth_error(exc):
                notas["presupuesto_auth_bloqueado"] = True
                if dueno is not None and callable(getattr(dueno, "close", None)):
                    with contextlib.suppress(Exception):
                        dueno.close()
                return None, None, notas
    else:
        conn.commit()
    return cliente, dueno, notas


def tx2_presupuestos(
    conn: psycopg.Connection,
    *,
    platform: str,
    settings: Mapping[str, Any],
    decided_at: dt.datetime,
    contadores: Any,
    goals: tuple[g.Goal | None, Mapping[int, g.Goal]] | None = None,
    target_margen_plataforma: Decimal | None = None,
    grupo_id: int | None = None,
    solo_autorizaciones: bool = False,
) -> None:
    """Evalua los grupos presupuestarios activos en la misma conexion TX2 (cero N+1)."""
    if not presupuesto_io.esquema_presupuestos_disponible(conn):
        return
    trabajo = trabajo_pendiente_presupuesto(
        conn, platform, settings, ahora=decided_at, grupo_id=grupo_id
    )
    if not trabajo.grupos_activos and not trabajo.autorizaciones_total_pendientes:
        return

    auths_por_grupo: dict[int, list[int]] = {}
    if trabajo.autorizaciones_total_pendientes:
        for aid, gid in conn.execute(
            "SELECT id, grupo_id FROM presupuesto_autorizacion_total"
            " WHERE id = ANY(%s::bigint[]) ORDER BY id",
            (list(trabajo.autorizaciones_total_pendientes),),
        ).fetchall():
            auths_por_grupo.setdefault(int(gid), []).append(int(aid))
            contadores.presupuestos_auth_pendientes.append((int(aid), int(gid)))
    if solo_autorizaciones:
        return

    moneda = PLATAFORMAS_MONEDA[platform]
    for gid, modo_grp in trabajo.grupos_activos:
        if gid in auths_por_grupo:
            continue
        politica = carga_politica_para_grupo(gid, settings)
        if politica is None:
            abst = Abstencion("sin_limites_politica", gid, moneda)  # type: ignore[arg-type]
            contadores.presupuestos.append(ResultadoGrupoTX2(gid, platform, moneda, modo_grp, abst))
            continue
        casos = presupuesto_io.lee_casos(
            conn,
            grupo_id=gid,
            decided_at=decided_at,
            politica=politica,
            settings=settings,
            goals=goals,
            target_margen_plataforma=target_margen_plataforma,
        )
        abierto = presupuesto_io.lote_abierto(conn, gid, moneda)
        dec = decide_redistribucion(
            casos, politica, modo=modo_grp, evidencia_consumida=False, lote_abierto=abierto
        )
        if isinstance(dec, LotePresupuesto) and presupuesto_io.evidencia_consumida(
            conn, gid, moneda, dec.evidencia_sha256
        ):
            dec = decide_redistribucion(
                casos, politica, modo=modo_grp, evidencia_consumida=True, lote_abierto=abierto
            )
        contadores.presupuestos.append(ResultadoGrupoTX2(gid, platform, moneda, modo_grp, dec))


def fase_lecturas_solo_presupuestos(
    conn: psycopg.Connection,
    *,
    platform: str,
    settings: Mapping[str, Any],
    decided_at: dt.datetime,
    contadores: Any,
    cycle_id: int = 2_147_483_647,
    grupo_id: int | None = None,
    solo_autorizaciones: bool = False,
) -> None:
    with conn.transaction():
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        target_margen: Decimal | None = None
        if not solo_autorizaciones:
            cfg_dict = dict(settings)
            target_ciclo = _resuelve_target_ciclo(
                conn,
                platform=platform,
                settings=cfg_dict,
                setting_target=g.target_desde_settings(cfg_dict, platform),
                cycle_id=cycle_id,
                decided_at=decided_at,
            )
            target_margen = target_ciclo.margen
        tx2_presupuestos(
            conn,
            platform=platform,
            settings=settings,
            decided_at=decided_at,
            contadores=contadores,
            target_margen_plataforma=target_margen,
            grupo_id=grupo_id,
            solo_autorizaciones=solo_autorizaciones,
        )


def tx3_presupuestos(
    conn: psycopg.Connection,
    *,
    cycle_id: int,
    config_version_id: int,
    platform: str,
    settings: Mapping[str, Any],
    decided_at: dt.datetime,
    contadores: Any,
    cuerpo: dict[str, Any],
) -> tuple[int, ...]:
    if not (contadores.presupuestos or contadores.presupuestos_auth_pendientes):
        return ()
    if not presupuesto_io.esquema_presupuestos_disponible(conn):
        return ()

    moneda = PLATAFORMAS_MONEDA[platform]
    evals: list[presupuesto_io.EvaluacionPresupuesto] = []
    lotes_live: list[int] = []
    lotes_shadow: list[int] = []
    abstenciones = 0

    def _ev(gid: int, modo: str, motivo: str, *, cid=None, src=None, lid=None, det=None) -> None:
        evals.append(
            presupuesto_io.EvaluacionPresupuesto(
                grupo_id=gid,
                campana_id=cid,
                platform=platform,
                moneda=moneda,
                modo=modo,
                motivo=motivo,
                evidencia_sha256=None if src is None else src.evidencia_sha256,
                data_observed_at=None if src is None else src.data_observed_at,
                window_start=None if src is None else src.window_start,
                window_end=None if src is None else src.window_end,
                lote_id=lid,
                detalle=det,
            )
        )

    grupos_auth: set[int] = set()
    if contadores.presupuestos_auth_pendientes:
        ev_auth: list[presupuesto_io.EvaluacionPresupuesto] = []
        creados_ct = apply_presupuestos.procesa_autorizaciones_pendientes(
            conn,
            cycle_id=cycle_id,
            config_version_id=config_version_id,
            politica=None,
            decided_at=decided_at,
            platform=platform,
            settings=settings,
            politica_por_grupo=lambda g_id: carga_politica_para_grupo(g_id, settings),
            grupos_bloqueados=grupos_auth,
            evaluaciones_out=ev_auth,
        )
        lotes_live.extend(creados_ct)
        evals.extend(ev_auth)
        abstenciones += sum(1 for e in ev_auth if e.motivo != "cambio_total_creado")

    for item in contadores.presupuestos:
        if item.grupo_id in grupos_auth:
            continue
        res = item.resultado
        if isinstance(res, LotePresupuesto):
            try:
                lid = presupuesto_io.guarda_lote(
                    conn,
                    cycle_id=cycle_id,
                    config_version_id=config_version_id,
                    lote=res,
                    decided_at=decided_at,
                )
            except presupuesto_io.LoteBloqueadoError as exc:
                abstenciones += 1
                _ev(item.grupo_id, item.modo, exc.motivo, src=res, det={"error": str(exc)})
            else:
                (lotes_live if res.modo_origen == "live" else lotes_shadow).append(lid)
                det = {"tipo": res.tipo, "modo_origen": res.modo_origen}
                _ev(item.grupo_id, item.modo, "lote_creado", src=res, lid=lid, det=det)
        else:
            abstenciones += 1
            det = {"motivos_por_campana": {str(k): v for k, v in res.motivos_por_campana.items()}}
            _ev(item.grupo_id, item.modo, res.motivo, src=res, det=det)
            for cid, mot_c in res.motivos_por_campana.items():
                if type(cid) is int:
                    _ev(item.grupo_id, item.modo, mot_c, cid=cid, src=res)

    presupuesto_io.guarda_evaluaciones(
        conn, cycle_id=cycle_id, config_version_id=config_version_id, evaluaciones=evals
    )
    kw = dict(cycle_id=cycle_id, evals=evals, abstenciones=abstenciones)
    cuerpo["presupuesto"] = presupuesto_io.resumen_notas_presupuesto(
        conn, platform, lotes_live=lotes_live, lotes_shadow=lotes_shadow, **kw
    )
    return tuple(lotes_live)


def tx3_presupuestos_y_conteo(
    conn: psycopg.Connection,
    *,
    cycle_id: int,
    config_version_id: int | None,
    platform: str,
    settings: Mapping[str, Any],
    decided_at: dt.datetime,
    contadores: Any,
    cuerpo: dict[str, Any],
) -> tuple[tuple[int, ...], int]:
    if config_version_id is None:
        return (), 0
    lotes_live = tx3_presupuestos(
        conn,
        cycle_id=cycle_id,
        config_version_id=config_version_id,
        platform=platform,
        settings=settings,
        decided_at=decided_at,
        contadores=contadores,
        cuerpo=cuerpo,
    )
    if not (contadores.presupuestos or contadores.presupuestos_auth_pendientes):
        return lotes_live, 0
    n_dec = conn.execute(
        "SELECT count(*) FROM decision WHERE cycle_id = %s AND kind = 'budget'", (cycle_id,)
    ).fetchone()[0]
    return lotes_live, int(n_dec)


def fase_apply_presupuestos(
    conn: psycopg.Connection,
    *,
    platform: str,
    cycle_id: int,
    owner: str,
    job_key: str,
    guard: Callable[[], None],
    cliente_presupuesto: Any | None,
    aplicador_factory: Callable[..., Any] | None,
    fabrica_defecto: Callable[..., Any],
    lotes_live_nuevos: tuple[int, ...],
    ahora: dt.datetime,
    grupo_id: int | None = None,
    dsn: str | None = None,
    auth_bloqueado: bool = False,
) -> tuple[dict[str, Any], bool]:
    """Compuerta de apply presupuestario gobernada solo por `ads_presupuesto_*`."""
    from app import presupuesto_reversa as p_rev

    if not presupuesto_io.esquema_presupuestos_disponible(conn):
        return {}, False
    if auth_bloqueado:
        return {"presupuesto_auth_bloqueado": True}, True
    settings_actual = presupuesto_io._settings_vigentes_db(conn)
    trabajo = trabajo_pendiente_presupuesto(
        conn, platform, settings_actual, ahora=ahora, grupo_id=grupo_id
    )
    if not (lotes_live_nuevos or trabajo.tiene_recuperacion):
        return {}, False

    cliente, dueno_local = cliente_presupuesto, None
    if cliente is None:
        cliente, dueno_local, error = construye_cliente_presupuesto(
            conn,
            platform=platform,
            cycle_id_ejecutor=cycle_id,
            owner=owner,
            job_key=job_key,
            tick=guard,
            aplicador_factory=aplicador_factory,
            fabrica_defecto=fabrica_defecto,
            trabajo=trabajo,
            forzar_construccion=True,
        )
        if error is not None:
            return {"presupuesto_error": error}, True
    dsn_ef = dsn if dsn is not None else _dsn_de_conn(conn)
    try:
        reversas_ids = p_rev.reversas_pendientes_o_en_curso(
            conn, platform, trabajo.reversas_autorizadas_pendientes, grupo_id=grupo_id
        )
        notas: dict[str, Any] = {
            "cliente_disponible": cliente is not None,
            "lotes_live_nuevos": list(lotes_live_nuevos),
            "lotes_abiertos": list(trabajo.lotes_abiertos),
            "reversas_pendientes": list(reversas_ids),
        }
        if cliente is None:
            return notas, False
        if trabajo.lotes_abiertos:
            try:
                with conn.transaction():
                    notas["reconciliacion"] = reconcilia_lotes_presupuesto(
                        conn, cliente, platform, cycle_id_ejecutor=cycle_id, tick=guard
                    )
                conn.commit()
            except (AdsClientError, AdsConfigError) as exc:
                notas["presupuesto_reconcilia_error"] = scrub(str(exc)) or type(exc).__name__
                if apply_presupuestos.es_auth_error(exc):
                    notas["presupuesto_auth_bloqueado"] = True
                    return notas, True
                return notas, False
        if dsn_ef and reversas_ids:
            res_revs, err_rev, auth_err = p_rev.ejecuta_reversas_pendientes(
                conn,
                reversa_ids=reversas_ids,
                dsn=dsn_ef,
                cliente=cliente,
                tick=guard,
                cycle_id=cycle_id,
                ahora=ahora,
            )
            if res_revs:
                notas["reversas"] = res_revs
            if err_rev is not None:
                notas["presupuesto_reversa_error"] = err_rev
                if auth_err:
                    notas["presupuesto_auth_bloqueado"] = True
                    return notas, True
        if dsn_ef:
            try:
                res_ap = apply_presupuestos.aplica_presupuestos(
                    conn,
                    dsn=dsn_ef,
                    cliente=cliente,
                    platform=platform,
                    cycle_id=cycle_id,
                    settings=settings_actual,
                    tick=guard,
                    ahora=ahora,
                    grupo_id=grupo_id,
                )
                if res_ap.lotes_procesados or res_ap.candidatas or res_ap.aplicadas:
                    notas["aplicacion"] = res_ap.como_dict()
            except (AdsClientError, AdsConfigError) as exc:
                notas["presupuesto_error"] = scrub(str(exc)) or type(exc).__name__
                if apply_presupuestos.es_auth_error(exc):
                    notas["presupuesto_auth_bloqueado"] = True
                    return notas, True
        return notas, False
    finally:
        if dueno_local is not None and callable(getattr(dueno_local, "close", None)):
            with contextlib.suppress(Exception):
                dueno_local.close()


def corre_solo_presupuestos(
    conn: psycopg.Connection,
    *,
    cycle_id: int,
    config_id: int | None,
    settings: dict,
    modo: g.ModoEfectivo,
    platform: str,
    decided_at: dt.datetime,
    contadores: Any,
    job_key: str,
    owner: str,
    reconciliacion: Any,
    guard: Callable[[], None],
    aplicador_factory: Callable[..., Any] | None,
    solo_recup: bool,
    grupo_presupuesto_id: int | None,
    cierra_envelope: Callable[..., bool],
    sella_post_apply: Callable[..., str],
    fase_apply_fn: Callable[..., Any],
) -> tuple[str, int, str]:
    """Ejecuta un envelope `solo_presupuestos` sin escribir `decision_committed_at`."""
    cuerpo: dict[str, Any] = {"solo_presupuestos": True, "solo_recuperacion": solo_recup}
    status = "done"
    lotes_live: tuple[int, ...] = ()
    if config_id is not None:
        fase_lecturas_solo_presupuestos(
            conn,
            platform=platform,
            settings=settings,
            decided_at=decided_at,
            contadores=contadores,
            cycle_id=cycle_id,
            grupo_id=grupo_presupuesto_id,
            solo_autorizaciones=solo_recup,
        )
        if not solo_recup or contadores.presupuestos_auth_pendientes:
            with conn.transaction():
                lotes_live = tx3_presupuestos(
                    conn,
                    cycle_id=cycle_id,
                    config_version_id=config_id,
                    platform=platform,
                    settings=settings,
                    decided_at=decided_at,
                    contadores=contadores,
                    cuerpo=cuerpo,
                )
                if not solo_recup:
                    n_dec = conn.execute(
                        "SELECT count(*) FROM decision WHERE cycle_id = %s", (cycle_id,)
                    ).fetchone()[0]
                    cierra_envelope(
                        conn,
                        cycle_id,
                        status,
                        int(n_dec),
                        json.dumps(cuerpo, ensure_ascii=False, default=str),
                    )
    fase = fase_apply_fn(
        conn,
        cycle_id=cycle_id,
        origen=None,
        modo=modo,
        platform=platform,
        decided_at=decided_at,
        job_key=job_key,
        owner=owner,
        guard=guard,
        aplicador_factory=aplicador_factory,
        reconciliacion=reconciliacion,
        settings=settings,
        lotes_live_presupuesto=lotes_live,
        solo_presupuestos=True,
        grupo_presupuesto_id=grupo_presupuesto_id,
    )
    if fase.notas:
        cuerpo["apply"] = fase.notas
        if fase.fallo:
            status = "degraded"
    n_fin = int(
        conn.execute("SELECT count(*) FROM decision WHERE cycle_id = %s", (cycle_id,)).fetchone()[0]
    )
    cycle_notifica.notifica_solo_presupuestos(
        conn, cycle_id, platform, modo.modo, status, n_fin, cuerpo, fase.notas or {}, guard
    )
    notas = json.dumps(cuerpo, ensure_ascii=False, default=str)
    if solo_recup:
        with tx_durable(conn):
            cierra_envelope(conn, cycle_id, status, n_fin, notas)
        return status, n_fin, notas
    if fase.notas or cuerpo.get("telegram"):
        notas = sella_post_apply(conn, cycle_id, cuerpo, degradar=fase.fallo)
    return status, n_fin, notas


def registra_cli(sub) -> None:
    """Registra `presupuesto-modo`, `presupuesto-ciclo` y `presupuesto-recupera` en `app.cli`."""
    plats = sorted(PLATAFORMAS_MONEDA)
    p_modo = sub.add_parser(
        "presupuesto-modo",
        help="lee o cambia atomicamente ads_presupuesto_<plataforma> y ads_presupuesto_grupo_<id>",
        allow_abbrev=False,
    )
    p_modo.add_argument("--platform", required=True, choices=plats)
    p_modo.add_argument("--grupo-id", required=True, type=int)
    p_modo.add_argument("--modo", choices=("off", "shadow", "live"), default=None)
    p_modo.add_argument("--base-config-version-id", default=None)
    p_modo.add_argument("--mostrar", action="store_true")
    p_modo.add_argument("--actor", default=None)
    for nombre, ayuda in (
        ("presupuesto-ciclo", "origen presupuestario nuevo (conserva metricas_listas, sin bids)"),
        ("presupuesto-recupera", "recupera lotes/autorizaciones (omite metricas_listas, sin bids)"),
    ):
        p = sub.add_parser(nombre, help=ayuda, allow_abbrev=False)
        p.add_argument("--platform", required=True, choices=plats)
        p.add_argument("--grupo-id", required=True, type=int)
        p.add_argument("--owner", default=None)
        p.add_argument("--decided-at", default=None)


def _corre_presupuesto_modo(args) -> int:
    if args.grupo_id <= 0:
        print("--grupo-id debe ser > 0", file=sys.stderr)
        return 2
    if args.mostrar:
        claves = ("ORBIT_DSN_ADMIN", "ORBIT_DSN_READ", "ORBIT_DSN_DECIDE")
        dsn = next((os.environ[k] for k in claves if os.environ.get(k)), None)
        if not dsn:
            print("sin DSN configurado para leer presupuesto-modo (fail-closed)", file=sys.stderr)
            return 2
        with connect(dsn) as conn:
            settings = presupuesto_io._settings_vigentes_db(conn)
        mp = presupuesto_io.modo_plataforma_desde_settings(settings, args.platform)
        mg = presupuesto_io.modo_grupo_desde_settings(settings, args.grupo_id)
        ef = presupuesto_io.modo_efectivo_presupuesto(settings, args.platform, args.grupo_id)
        print(
            f"platform={args.platform} grupo_id={args.grupo_id}"
            f" modo_plataforma={mp} modo_grupo={mg} efectivo={ef}"
        )
        return 0

    if args.modo is None or args.base_config_version_id is None:
        print("presupuesto-modo exige --modo y --base-config-version-id current", file=sys.stderr)
        return 2
    dsn = os.environ.get("ORBIT_DSN_ADMIN")
    if not dsn:
        print("ORBIT_DSN_ADMIN no esta definido (fail-closed)", file=sys.stderr)
        return 2
    with connect(dsn) as conn:
        try:
            if args.base_config_version_id == "current":
                base_id = config_write.config_vigente_id(conn)
                if base_id is None:
                    print("no hay config_version vigente", file=sys.stderr)
                    return 2
            else:
                base_id = int(args.base_config_version_id)
            res = config_write.guarda_config(
                conn,
                platform=args.platform,
                base_config_version_id=base_id,
                ahora=dt.datetime.now(dt.UTC),
                actor=args.actor or "presupuesto-modo",
                presupuesto_modo=args.modo,
                presupuesto_grupo_id=args.grupo_id,
                presupuesto_grupo_modo=args.modo,
            )
        except config_write.EdicionVacia:
            print(
                f"platform={args.platform} grupo_id={args.grupo_id}"
                f" sin cambios (efectivo={args.modo})"
            )
            return 0
        except config_write.ConfigObsoleta as exc:
            print(f"config obsoleta: {scrub(str(exc))}", file=sys.stderr)
            return 1
        except (ValueError, config_write.SettingsInvalido) as exc:
            print(f"settings invalido: {scrub(str(exc))}", file=sys.stderr)
            return 2
        except Exception as exc:
            print(f"presupuesto-modo fallo: {scrub(str(exc))}", file=sys.stderr)
            return 1
    print(
        f"platform={args.platform} grupo_id={args.grupo_id}"
        f" efectivo={args.modo} config_version_id={res['config_version_id']}"
    )
    return 0


def _corre_presupuesto_operacion(args, *, forzar: bool) -> int:
    from app import cycle as ciclo
    from app import metricas_listas
    from app.cli import _parse_decided_at

    dsn = os.environ.get("ORBIT_DSN_DECIDE")
    if not dsn:
        print("ORBIT_DSN_DECIDE no esta definido (fail-closed)", file=sys.stderr)
        return 2
    try:
        decided_at = _parse_decided_at(args.decided_at)
    except ValueError as exc:
        print(f"{exc}", file=sys.stderr)
        return 2
    owner = args.owner or f"{socket.gethostname()}:{os.getpid()}"
    try:
        with connect(dsn) as conn:
            if not forzar and not metricas_listas.guarda(conn, (args.platform,), forzar=False):
                return metricas_listas.salida_sin_metricas(f"presupuesto-ciclo {args.platform}")
            at = ciclo.atender_plataforma(
                conn,
                args.platform,
                owner=owner,
                ahora=decided_at,
                forzar=forzar,
                solo_presupuestos=True,
                grupo_presupuesto_id=args.grupo_id,
            )
    except ciclo.CicloOcupado as exc:
        print(f"ciclo ya en curso (exit 0): {scrub(str(exc))}", file=sys.stderr)
        return 0
    except Exception as exc:
        print(f"operacion de presupuesto fallo: {scrub(str(exc))}", file=sys.stderr)
        return 1
    if at.ciclo is None:
        print(at.motivo or "sin_trabajo")
        return 0
    print(
        f"cycle_id={at.ciclo.cycle_id} status={at.ciclo.status}"
        f" decisions_count={at.ciclo.decisions_count}"
    )
    return 0


def _corre_presupuesto_ciclo(args) -> int:
    return _corre_presupuesto_operacion(args, forzar=False)


def _corre_presupuesto_recupera(args) -> int:
    return _corre_presupuesto_operacion(args, forzar=True)


DESPACHO_CLI = {
    "presupuesto-modo": _corre_presupuesto_modo,
    "presupuesto-ciclo": _corre_presupuesto_ciclo,
    "presupuesto-recupera": _corre_presupuesto_recupera,
}


def despacha_cli(comando: str, args) -> int:
    if comando in DESPACHO_CLI:
        return DESPACHO_CLI[comando](args)
    raise AssertionError(f"comando presupuesto inalcanzable: {comando!r}")
