"""Aplicacion, reconciliacion y procesamiento de autorizaciones de presupuestos (AUTO-05).

Concentra la ejecucion de lotes `live` (`redistribucion`, `cambio_total`, `reversa`),
validacion conjunta por GET antes del primer PUT, candado compartido
`campana:<id>:presupuesto_diario` retenido durante HTTP y reconciliacion solo lectura.
Re-exporta el orden posterior unificado y `revierte_lote` desde `app/presupuesto_reversa.py`.

No importa `app.ads.write` en runtime: delega el PUT al nucleo comun de `app/apply_ajustes.py`.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from decimal import Decimal
from typing import Any

import httpx
import psycopg
from psycopg import pq
from psycopg.types.json import Jsonb

from app import apply_ajustes, apply_cuota, presupuesto_io
from app.ads.campana_config import (
    ConfigCampana,
    config_vigente,
    cuerpo_put_clase,
    guarda_config,
    mezcla_observacion,
)
from app.ads.client import AdsClientError
from app.apply_estados import (
    TOPE_INTENTOS_CAMBIO,
    AccionCambio,
    EstadoCambio,
    decidir,
    transicion_desde_error,
)
from app.db import connect as db_connect
from app.db import tx_durable
from app.optimizer.bid import PLATAFORMAS_MONEDA
from app.optimizer.presupuesto import (
    ESTADO_ACTIVA,
    Dinero,
    redondea_centavos,
)
from app.presupuesto_reversa import (
    ResultadoDecisionPresupuesto,
    ResumenAplica,
    ResumenReconciliacion,
    autoriza_reversa_lote,
    es_4xx_determinista,
    es_auth_error,
    hay_decision_budget_posterior_a_ajuste,
    hay_orden_posterior_presupuesto,
    json_seguro,
    lee_campanas_amazon,
    procesa_autorizaciones_pendientes,
    revierte_lote,
)

__all__ = [
    "ResultadoDecisionPresupuesto",
    "ResumenAplica",
    "ResumenReconciliacion",
    "aplica_presupuesto_decision",
    "aplica_presupuestos",
    "autoriza_reversa_lote",
    "hay_decision_budget_posterior_a_ajuste",
    "hay_orden_posterior_presupuesto",
    "procesa_autorizaciones_pendientes",
    "reconcilia_presupuestos",
    "revierte_lote",
]

_CAMPO_PRESUPUESTO = "presupuesto_diario"

_SQL_INTENTOS_ABIERTOS = """
SELECT a.id, d.id, d.ad_entity_id, e.external_id, d.old_value, d.new_value, d.cycle_id
  FROM apply_attempt a
  JOIN decision d ON d.id = a.decision_id
  JOIN presupuesto_lote l ON l.id = d.presupuesto_lote_id
  JOIN ad_entity e ON e.id = d.ad_entity_id
 WHERE a.finished_at IS NULL AND d.kind = 'budget'
   AND l.modo_origen = 'live' AND l.platform = %s::platform
 ORDER BY a.id
"""
_SQL_SELLA_CICLO_APP = (
    "UPDATE decision_application SET applied_cycle_id = %s"
    " WHERE decision_id = %s AND applied_cycle_id IS NULL"
)
_SQL_META_DECISION = """
SELECT d.cycle_id, d.decided_at, l.grupo_id, l.platform::text, l.moneda::text,
       l.tipo, l.modo_origen, l.autorizacion_total_id, l.reversa_de_lote_id,
       l.reversa_autorizacion_id,
       COALESCE(da.verify_ok IS TRUE, false),
       EXISTS (SELECT 1 FROM decision_sin_aplicar sa WHERE sa.decision_id = d.id),
       EXISTS (SELECT 1 FROM apply_attempt a WHERE a.decision_id = d.id AND a.finished_at IS NULL),
       EXISTS (SELECT 1 FROM presupuesto_reversa_autorizacion ra WHERE ra.lote_id = l.id)
  FROM decision d
  JOIN presupuesto_lote l ON l.id = d.presupuesto_lote_id
  LEFT JOIN decision_application da ON da.decision_id = d.id
 WHERE d.id = %s AND d.kind = 'budget'
"""
_SQL_VALIDA_CAMPANA_GRUPO = """
SELECT e.kind::text, e.platform::text, s.status, r.grupo_id
  FROM ad_entity e
  LEFT JOIN ad_entity_state s ON s.ad_entity_id = e.id
  LEFT JOIN campana_grupo_rol r ON r.ad_entity_id = e.id
 WHERE e.id = %s
"""
_SQL_SELLA_ATTEMPT = (
    "UPDATE apply_attempt SET ack = COALESCE(ack, %s), resultado = %s, finished_at = now()"
    " WHERE id = %s AND finished_at IS NULL"
)
_SQL_GUARDA_ACK_ABIERTO = (
    "UPDATE apply_attempt SET ack = COALESCE(ack, %s) WHERE id = %s AND finished_at IS NULL"
)
_SQL_CONFIRMA_DECISION = """
INSERT INTO decision_application (
    decision_id, applied_cycle_id, confirmed_at, verify_ok, platform_ack
)
VALUES (%s, %s, now(), true, %s)
ON CONFLICT (decision_id) DO UPDATE
   SET confirmed_at = EXCLUDED.confirmed_at, verify_ok = true,
       platform_ack = EXCLUDED.platform_ack, error = NULL
"""
_SQL_LOTES_APLICABLES = """
SELECT lote_id, grupo_id, tipo, estado, autorizacion_total_id, total_intentos, confirmadas
  FROM v_presupuesto_lote_estado
 WHERE platform = %s::platform AND modo_origen = 'live' AND tipo <> 'reversa'
   AND NOT es_terminal AND (%s::bigint IS NULL OR grupo_id = %s::bigint)
   AND NOT EXISTS (
       SELECT 1 FROM presupuesto_reversa_autorizacion ra
        WHERE ra.lote_id = v_presupuesto_lote_estado.lote_id
   )
 ORDER BY lote_id ASC
"""
_SQL_LOTE_TIENE_RECHAZO = """
WITH ult_att AS (
    SELECT DISTINCT ON (a.decision_id) a.decision_id, a.resultado, a.finished_at
      FROM apply_attempt a JOIN decision d ON d.id = a.decision_id
     WHERE d.presupuesto_lote_id = %s ORDER BY a.decision_id, a.seq DESC, a.id DESC
)
SELECT EXISTS (
    SELECT 1 FROM decision d
      LEFT JOIN decision_application da ON da.decision_id = d.id
      LEFT JOIN ult_att ua ON ua.decision_id = d.id
     WHERE d.presupuesto_lote_id = %s AND NOT COALESCE(da.verify_ok IS TRUE, false)
       AND (
           (ua.finished_at IS NOT NULL AND ua.resultado LIKE 'fallo:%%'
            AND ua.resultado <> 'fallo:readback_ambiguo')
           OR (da.decision_id IS NOT NULL AND da.error IS NOT NULL)
           OR EXISTS (SELECT 1 FROM decision_sin_aplicar sa WHERE sa.decision_id = d.id)
       )
)
"""
_SQL_DECISIONES_PENDIENTES_LOTE = """
WITH ult_att AS (
    SELECT DISTINCT ON (a.decision_id) a.decision_id, a.resultado, a.finished_at
      FROM apply_attempt a JOIN decision d ON d.id = a.decision_id
     WHERE d.presupuesto_lote_id = %s ORDER BY a.decision_id, a.seq DESC, a.id DESC
)
SELECT d.id, d.presupuesto_lote_id, d.ad_entity_id, e.external_id,
       d.old_value, d.new_value, d.value_currency::text, l.tipo, l.modo_origen,
       d.inputs, d.decided_at
  FROM decision d
  JOIN presupuesto_lote l ON l.id = d.presupuesto_lote_id
  JOIN ad_entity e ON e.id = d.ad_entity_id
  LEFT JOIN decision_application da ON da.decision_id = d.id
  LEFT JOIN ult_att ua ON ua.decision_id = d.id
 WHERE d.presupuesto_lote_id = %s AND d.kind = 'budget'
   AND NOT COALESCE(da.verify_ok IS TRUE, false)
   AND NOT EXISTS (SELECT 1 FROM decision_sin_aplicar sa WHERE sa.decision_id = d.id)
   AND NOT (
       ua.finished_at IS NOT NULL AND ua.resultado LIKE 'fallo:%%'
       AND ua.resultado <> 'fallo:readback_ambiguo'
   )
 ORDER BY d.id ASC
"""


def _res(
    dec: presupuesto_io.DecisionPresupuesto,
    estado: str,
    motivo: str | None = None,
    *,
    attempt_id: int | None = None,
    put_enviado: bool = False,
) -> ResultadoDecisionPresupuesto:
    return ResultadoDecisionPresupuesto(
        dec.decision_id, dec.lote_id, dec.campana_id, estado, motivo, attempt_id, put_enviado
    )


def _guarda_obs_confirmada(
    conn: psycopg.Connection,
    platform: str,
    campana_id: int,
    leida: ConfigCampana,
    ahora: dt.datetime,
) -> None:
    previa = config_vigente(conn, campana_id)
    guarda_config(conn, platform, [mezcla_observacion(previa, leida) if previa else leida], ahora)


def reconcilia_presupuestos(
    conn: psycopg.Connection,
    cliente: Any,
    platform: str,
    *,
    tick: Callable[[], None] | None = None,
    cycle_id_ejecutor: int | None = None,
) -> ResumenReconciliacion:
    """Concilia por lectura (solo /sp/campaigns/list, cero PUT) intentos abiertos live."""
    if not presupuesto_io.esquema_presupuestos_disponible(conn):
        return ResumenReconciliacion()
    filas = conn.execute(_SQL_INTENTOS_ABIERTOS, (platform,)).fetchall()
    if not filas:
        return ResumenReconciliacion()
    if tick is not None:
        tick()
    por_ext = lee_campanas_amazon(
        cliente, platform, [str(f[3]) for f in filas], exige_budget_type=False
    )
    confirmados = reconciliados = inciertos = externos = 0
    ahora = dt.datetime.now(dt.UTC)
    for att_id, dec_id, camp_id, ext_id, old_v, new_v, dec_cid in filas:
        cfg_leida, _st, _mon = por_ext.get(str(ext_id), (None, None, None))
        vivo = None if cfg_leida is None else cfg_leida.presupuesto_diario
        cyc_ef = int(dec_cid) if cycle_id_ejecutor is None else int(cycle_id_ejecutor)
        tr = presupuesto_io.reconcilia_intento_presupuesto(
            conn,
            decision_id=int(dec_id),
            attempt_id=int(att_id),
            presupuesto_vivo=vivo,
            antes=Decimal(old_v),
            destino=Decimal(new_v),
            cycle_id_ejecutor=cyc_ef,
        )
        if tr.accion == AccionCambio.SELLAR_APLICADO:
            confirmados += 1
            conn.execute(_SQL_SELLA_CICLO_APP, (cyc_ef, int(dec_id)))
            if cfg_leida is not None:
                _guarda_obs_confirmada(conn, platform, int(camp_id), cfg_leida, ahora)
        elif tr.accion == AccionCambio.CONTAR_INTENTO:
            reconciliados += 1
        elif tr.accion == AccionCambio.SELLAR_TERMINAL:
            externos += 1
        else:
            inciertos += 1
    return ResumenReconciliacion(len(filas), confirmados, reconciliados, inciertos, externos)


def _libera_candado_sesion(conn: psycopg.Connection, llave: str) -> None:
    try:
        if conn.info.transaction_status == pq.TransactionStatus.INERROR:
            conn.rollback()
        conn.execute("SELECT pg_advisory_unlock(hashtext(%s))", (llave,))
        if not conn.autocommit:
            conn.commit()
    except Exception:
        pass


def _auth_total_vencida(conn: psycopg.Connection, auth_id: int, ahora_utc: dt.datetime) -> bool:
    fila = conn.execute(
        "SELECT vence_el FROM presupuesto_autorizacion_total WHERE id = %s", (auth_id,)
    ).fetchone()
    return fila is None or fila[0].astimezone(dt.UTC) <= ahora_utc


def _registra_auth_rechazada(
    conn: psycopg.Connection,
    dec_id: int,
    grupo_id: int,
    payload: Mapping[str, Any],
    tipo_intento: str,
    exc: BaseException,
) -> int:
    st = getattr(exc, "status", None) or 401
    with tx_durable(conn):
        att_id = presupuesto_io.registra_intento_presupuesto(
            conn, decision_id=dec_id, grupo_id=grupo_id, request_payload=payload, tipo=tipo_intento
        )
        conn.execute(
            _SQL_SELLA_ATTEMPT, (Jsonb({"status": st, "error": "auth"}), f"fallo:auth_{st}", att_id)
        )
    return att_id


def _base_local_ok(
    conn: psycopg.Connection, campana_id: int, platform: str, grupo_id: int, inputs: Mapping
) -> bool:
    if inputs.get("dueno_del_campo") not in (None, "auto05"):
        return False
    f = conn.execute(_SQL_VALIDA_CAMPANA_GRUPO, (campana_id,)).fetchone()
    return bool(
        f and f[0] == "campaign" and f[1] == platform and f[2] == ESTADO_ACTIVA and f[3] == grupo_id
    )


def _ref_orden(
    conn: psycopg.Connection, dec_id: int, dec_at: dt.datetime, es_rev: bool, inp: Mapping, lid: int
) -> tuple[int, dt.datetime, int | None]:
    if es_rev and inp.get("decision_original_id") is not None:
        f = conn.execute(
            "SELECT id, decided_at FROM decision WHERE id = %s", (int(inp["decision_original_id"]),)
        ).fetchone()
        if f is not None:
            return int(f[0]), f[1], int(lid)
    return int(dec_id), dec_at, None


def _descarta(
    conn: psycopg.Connection,
    dec: presupuesto_io.DecisionPresupuesto,
    cyc_ef: int,
    motivo: str,
    detalle: dict[str, Any] | None = None,
) -> ResultadoDecisionPresupuesto:
    with tx_durable(conn):
        apply_cuota.registra_sin_aplicar(conn, dec.decision_id, cyc_ef, motivo, detalle=detalle)
    return _res(dec, "sin_aplicar", motivo)


def _sella_tras_readback(
    conn: psycopg.Connection,
    cliente: Any,
    platform: str,
    dec: presupuesto_io.DecisionPresupuesto,
    attempt_id: int,
    cyc_ef: int,
    ack_put: dict[str, Any] | None,
    tick: Callable[[], None] | None,
) -> ResultadoDecisionPresupuesto:
    if tick is not None:
        tick()
    try:
        por_post = lee_campanas_amazon(
            cliente, platform, [dec.campana_external_id], exige_budget_type=True
        )
    except Exception as exc:
        if ack_put is not None:
            with tx_durable(conn):
                conn.execute(_SQL_GUARDA_ACK_ABIERTO, (Jsonb(ack_put), attempt_id))
        if es_auth_error(exc):
            raise
        return _res(
            dec,
            "incierta",
            apply_cuota.MOTIVO_SIN_RESPUESTA,
            attempt_id=attempt_id,
            put_enviado=True,
        )
    leida_post, _st_p, _mon_p = por_post.get(dec.campana_external_id, (None, None, None))
    vivo_post = None if leida_post is None else leida_post.presupuesto_diario
    ev = presupuesto_io.evento_desde_lectura_presupuesto(
        vivo_post, antes=dec.antes.valor, destino=dec.despues.valor
    )
    tr = decidir(EstadoCambio.INCIERTO, ev)
    if tr.accion == AccionCambio.SELLAR_APLICADO and leida_post is not None:
        ack_fin = ack_put if ack_put is not None else {"presupuesto_vivo": str(vivo_post)}
        with tx_durable(conn):
            conn.execute(_SQL_SELLA_ATTEMPT, (Jsonb(ack_fin), "ok", attempt_id))
            conn.execute(_SQL_CONFIRMA_DECISION, (dec.decision_id, cyc_ef, Jsonb(ack_fin)))
            _guarda_obs_confirmada(
                conn, platform, dec.campana_id, leida_post, dt.datetime.now(dt.UTC)
            )
        return _res(dec, "confirmada", attempt_id=attempt_id, put_enviado=True)
    if tr.accion == AccionCambio.CONTAR_INTENTO:
        with tx_durable(conn):
            conn.execute(
                _SQL_SELLA_ATTEMPT,
                (
                    Jsonb(ack_put or {"presupuesto_vivo": str(vivo_post)}),
                    "ok:no_aplicado",
                    attempt_id,
                ),
            )
        return _res(dec, "incierta", "no_aplicado", attempt_id=attempt_id, put_enviado=True)
    if tr.accion == AccionCambio.SELLAR_TERMINAL:
        with tx_durable(conn):
            conn.execute(
                _SQL_SELLA_ATTEMPT,
                (Jsonb({"presupuesto_vivo": str(vivo_post)}), "fallo:cambio_externo", attempt_id),
            )
            apply_cuota.registra_sin_aplicar(
                conn,
                dec.decision_id,
                cyc_ef,
                apply_cuota.MOTIVO_CAMBIO_EXTERNO,
                detalle={"presupuesto_vivo": str(vivo_post)},
            )
        return _res(
            dec,
            "rechazada",
            apply_cuota.MOTIVO_CAMBIO_EXTERNO,
            attempt_id=attempt_id,
            put_enviado=True,
        )
    if ack_put is not None:
        with tx_durable(conn):
            conn.execute(_SQL_GUARDA_ACK_ABIERTO, (Jsonb(ack_put), attempt_id))
    return _res(
        dec, "incierta", apply_cuota.MOTIVO_SIN_RESPUESTA, attempt_id=attempt_id, put_enviado=True
    )


def _valida_en_candado(
    conn: psycopg.Connection,
    cliente: Any,
    *,
    platform: str,
    dec: presupuesto_io.DecisionPresupuesto,
    meta: tuple[Any, ...],
    cyc_ef: int,
    ahora_utc: dt.datetime,
    es_rev: bool,
    tipo_int: str,
    tick: Callable[[], None] | None,
    verifica_total_reversa: Callable[[], tuple[bool, dict[str, Any]]] | None,
) -> tuple[ConfigCampana | None, ResultadoDecisionPresupuesto | None]:
    _cid, dec_at, gid, _pl, _mn, _tp, _md, auth_id = meta[:8]
    g_int = int(gid)
    modo_eff = presupuesto_io.modo_efectivo_presupuesto(
        presupuesto_io._settings_vigentes_db(conn), platform, g_int
    )
    if (es_rev and modo_eff == "shadow") or (not es_rev and modo_eff != "live"):
        return None, _res(dec, "omitida_modo", "modo_no_live")
    if not es_rev and meta[13]:
        return None, _descarta(
            conn,
            dec,
            cyc_ef,
            apply_cuota.MOTIVO_ORDEN_POSTERIOR,
            {"razon": "reversa_autorizada", "lote_id": dec.lote_id},
        )
    if auth_id is not None and _auth_total_vencida(conn, int(auth_id), ahora_utc):
        return None, _descarta(
            conn,
            dec,
            cyc_ef,
            apply_cuota.MOTIVO_AUTORIZACION_VENCIDA,
            {"autorizacion_total_id": int(auth_id)},
        )
    ref_id, ref_at, exc_lote = _ref_orden(
        conn, dec.decision_id, dec_at, es_rev, dec.inputs, dec.lote_id
    )
    if hay_orden_posterior_presupuesto(
        conn,
        campana_id=dec.campana_id,
        decision_id=ref_id,
        decided_at=ref_at,
        excluir_lote_id=exc_lote,
        incluir_pendientes=True,
    ):
        return None, _descarta(
            conn, dec, cyc_ef, apply_cuota.MOTIVO_ORDEN_POSTERIOR, {"campana_id": dec.campana_id}
        )
    if not _base_local_ok(conn, dec.campana_id, platform, g_int, dec.inputs):
        return None, _descarta(conn, dec, cyc_ef, apply_cuota.MOTIVO_BASE_INVALIDA)
    if verifica_total_reversa is not None:
        ok_tot, det_tot = verifica_total_reversa()
        if not ok_tot:
            if det_tot.get("razon") == "total_proyectado_supera_limite":
                return None, _descarta(conn, dec, cyc_ef, apply_cuota.MOTIVO_BASE_INVALIDA, det_tot)
            return None, _res(dec, "sin_aplicar", apply_cuota.MOTIVO_SIN_RESPUESTA)
    if tick is not None:
        tick()
    try:
        por_ext = lee_campanas_amazon(
            cliente, platform, [dec.campana_external_id], exige_budget_type=True
        )
    except Exception as exc:
        if es_auth_error(exc):
            if not es_rev:
                _registra_auth_rechazada(
                    conn,
                    dec.decision_id,
                    g_int,
                    {"campaignId": dec.campana_external_id},
                    tipo_int,
                    exc,
                )
            raise
        return None, _res(dec, "sin_aplicar", apply_cuota.MOTIVO_SIN_RESPUESTA)
    leida, st_r, mon_r = por_ext.get(dec.campana_external_id, (None, None, None))
    if (
        leida is None
        or leida.presupuesto_diario is None
        or leida.moneda != dec.antes.moneda
        or (st_r is not None and st_r != ESTADO_ACTIVA)
        or (mon_r is not None and mon_r != dec.antes.moneda)
    ):
        return None, _res(dec, "sin_aplicar", apply_cuota.MOTIVO_BASE_INVALIDA)
    vivo = redondea_centavos(leida.presupuesto_diario)
    if vivo != dec.antes.valor:
        return None, _descarta(
            conn,
            dec,
            cyc_ef,
            apply_cuota.MOTIVO_CAMBIO_EXTERNO,
            {"presupuesto_vivo": str(vivo), "esperado": str(dec.antes.valor)},
        )
    return leida, None


def aplica_presupuesto_decision(
    conn: psycopg.Connection,
    cliente: Any,
    *,
    platform: str,
    decision: presupuesto_io.DecisionPresupuesto,
    tick: Callable[[], None] | None = None,
    cycle_id_ejecutor: int | None = None,
    ahora: dt.datetime | None = None,
    verifica_total_reversa: Callable[[], tuple[bool, dict[str, Any]]] | None = None,
) -> ResultadoDecisionPresupuesto:
    """Aplica UNA decision budget con candado campana/presupuesto retenido durante el PUT."""
    if decision.modo_origen != "live":
        return _res(decision, "omitida_modo", "modo_no_live")
    mon_esp = PLATAFORMAS_MONEDA[platform]
    if decision.antes.moneda != mon_esp or decision.despues.moneda != mon_esp:
        raise ValueError(f"moneda de decision incompatible con {platform}")

    ahora_utc = dt.datetime.now(dt.UTC) if ahora is None else ahora.astimezone(dt.UTC)
    meta = conn.execute(_SQL_META_DECISION, (decision.decision_id,)).fetchone()
    if meta is None:
        raise ValueError(f"decision budget {decision.decision_id} no existe")
    if meta[3] != platform or meta[4] != mon_esp or meta[6] != "live":
        return _res(decision, "omitida_modo", "modo_no_live")
    if meta[10]:
        return _res(decision, "confirmada")
    if meta[11]:
        return _res(decision, "sin_aplicar")
    if meta[12]:
        return _res(decision, "incierta")

    cyc_ef = int(meta[0]) if cycle_id_ejecutor is None else int(cycle_id_ejecutor)
    es_rev = meta[5] == "reversa" and meta[9] is not None
    tipo_int = "reversa" if es_rev else "normal"
    llave = apply_ajustes.llave_candado_campana(decision.campana_id, _CAMPO_PRESUPUESTO)
    tomado = conn.execute("SELECT pg_try_advisory_lock(hashtext(%s))", (llave,)).fetchone()[0]
    if not conn.autocommit:
        conn.commit()
    if not tomado:
        return _res(decision, "en_curso", "ajuste_en_curso")

    try:
        meta2 = conn.execute(_SQL_META_DECISION, (decision.decision_id,)).fetchone()
        if meta2 is None or meta2[10]:
            return _res(decision, "confirmada")
        if meta2[12]:
            return _res(decision, "incierta")
        n_int = conn.execute(
            "SELECT count(*) FROM apply_attempt WHERE decision_id = %s AND finished_at IS NOT NULL",
            (decision.decision_id,),
        ).fetchone()[0]
        if int(n_int) >= TOPE_INTENTOS_CAMBIO:
            return _descarta(conn, decision, cyc_ef, apply_cuota.MOTIVO_TOPE_INTENTOS)
        leida, fallo = _valida_en_candado(
            conn,
            cliente,
            platform=platform,
            dec=decision,
            meta=meta2,
            cyc_ef=cyc_ef,
            ahora_utc=ahora_utc,
            es_rev=es_rev,
            tipo_int=tipo_int,
            tick=tick,
            verifica_total_reversa=verifica_total_reversa,
        )
        if fallo is not None or leida is None:
            return fallo or _res(decision, "sin_aplicar", apply_cuota.MOTIVO_BASE_INVALIDA)

        previa = config_vigente(conn, decision.campana_id)
        base_cfg = mezcla_observacion(previa, leida) if previa is not None else leida
        destino_cfg = replace(
            base_cfg, presupuesto_diario=decision.despues.valor, moneda=decision.despues.moneda
        )
        with tx_durable(conn):
            att_id = presupuesto_io.registra_intento_presupuesto(
                conn,
                decision_id=decision.decision_id,
                grupo_id=int(meta2[2]),
                request_payload=cuerpo_put_clase("presupuesto", destino_cfg),
                tipo=tipo_int,
            )
        if tick is not None:
            tick()
        try:
            resp_put = apply_ajustes.envia_put_presupuesto(cliente, destino_cfg)
        except Exception as exc:
            if es_auth_error(exc):
                st = getattr(exc, "status", None) or 401
                with tx_durable(conn):
                    conn.execute(
                        _SQL_SELLA_ATTEMPT,
                        (Jsonb({"status": st, "error": "auth"}), f"fallo:auth_{st}", att_id),
                    )
                raise
            if es_4xx_determinista(exc):
                tr_e = transicion_desde_error(
                    EstadoCambio.PENDIENTE, exc, es_mutacion_determinista=True
                )
                st = getattr(exc, "status", None) or 400
                if tr_e.sella_intento:
                    with tx_durable(conn):
                        conn.execute(
                            _SQL_SELLA_ATTEMPT,
                            (
                                Jsonb({"status": st, "error": str(exc)[:200]}),
                                f"fallo:http_{st}",
                                att_id,
                            ),
                        )
                return _res(
                    decision,
                    "rechazada",
                    apply_cuota.MOTIVO_FALLO_HTTP,
                    attempt_id=att_id,
                    put_enviado=True,
                )
            if isinstance(exc, (AdsClientError, httpx.HTTPError)):
                return _res(
                    decision,
                    "incierta",
                    apply_cuota.MOTIVO_FALLO_HTTP,
                    attempt_id=att_id,
                    put_enviado=True,
                )
            raise
        return _sella_tras_readback(
            conn, cliente, platform, decision, att_id, cyc_ef, json_seguro(resp_put), tick
        )
    finally:
        _libera_candado_sesion(conn, llave)


def _carga_decisiones_pendientes(
    conn: psycopg.Connection, lote_id: int
) -> list[tuple[presupuesto_io.DecisionPresupuesto, dt.datetime]]:
    out = [
        (
            presupuesto_io.DecisionPresupuesto(
                int(did),
                int(lid),
                int(cid),
                str(ext),
                Dinero(redondea_centavos(Decimal(old_v)), mon),  # type: ignore[arg-type]
                Dinero(redondea_centavos(Decimal(new_v)), mon),  # type: ignore[arg-type]
                str(tipo),
                str(modo_o),
                dict(inp) if isinstance(inp, Mapping) else {},
            ),
            dec_at,
        )
        for did, lid, cid, ext, old_v, new_v, mon, tipo, modo_o, inp, dec_at in conn.execute(
            _SQL_DECISIONES_PENDIENTES_LOTE, (lote_id, lote_id)
        ).fetchall()
    ]
    out.sort(
        key=lambda it: (0 if it[0].despues.valor < it[0].antes.valor else 1, it[0].decision_id)
    )
    return out


def _invalida_lote(
    conn: psycopg.Connection,
    decisiones: Sequence[tuple[presupuesto_io.DecisionPresupuesto, dt.datetime]],
    cycle_id: int,
    motivo_causa: str,
    campana_causa: int | None,
    sin_aplicar: list[tuple[int, str]],
) -> None:
    with tx_durable(conn):
        for dec, _dat in decisiones:
            mot = (
                motivo_causa
                if (campana_causa is None or dec.campana_id == campana_causa)
                else apply_cuota.MOTIVO_BASE_INVALIDA
            )
            apply_cuota.registra_sin_aplicar(
                conn, dec.decision_id, cycle_id, mot, detalle={"causa_campana_id": campana_causa}
            )
            sin_aplicar.append((dec.decision_id, mot))


def _valida_conjunta_lote(
    conn: psycopg.Connection,
    cliente: Any,
    platform: str,
    grupo_id: int,
    cycle_id: int,
    decisiones: Sequence[tuple[presupuesto_io.DecisionPresupuesto, dt.datetime]],
    sin_aplicar: list[tuple[int, str]],
    tick: Callable[[], None] | None,
) -> bool:
    for dec, dec_at in decisiones:
        if not _base_local_ok(conn, dec.campana_id, platform, grupo_id, dec.inputs):
            _invalida_lote(
                conn,
                decisiones,
                cycle_id,
                apply_cuota.MOTIVO_BASE_INVALIDA,
                dec.campana_id,
                sin_aplicar,
            )
            return False
        if hay_orden_posterior_presupuesto(
            conn,
            campana_id=dec.campana_id,
            decision_id=dec.decision_id,
            decided_at=dec_at,
            incluir_pendientes=True,
        ):
            _invalida_lote(
                conn,
                decisiones,
                cycle_id,
                apply_cuota.MOTIVO_ORDEN_POSTERIOR,
                dec.campana_id,
                sin_aplicar,
            )
            return False
    if tick is not None:
        tick()
    try:
        por_ext = lee_campanas_amazon(
            cliente,
            platform,
            [d.campana_external_id for d, _ in decisiones],
            exige_budget_type=True,
        )
    except Exception as exc:
        if es_auth_error(exc):
            p = decisiones[0][0]
            _registra_auth_rechazada(
                conn, p.decision_id, grupo_id, {"campaignId": p.campana_external_id}, "normal", exc
            )
            raise
        return False
    for dec, _dat in decisiones:
        leida, st_r, mon_r = por_ext.get(dec.campana_external_id, (None, None, None))
        if leida is None or leida.presupuesto_diario is None:
            return False
        if (
            leida.moneda != dec.antes.moneda
            or (st_r is not None and st_r != ESTADO_ACTIVA)
            or (mon_r is not None and mon_r != dec.antes.moneda)
        ):
            _invalida_lote(
                conn,
                decisiones,
                cycle_id,
                apply_cuota.MOTIVO_BASE_INVALIDA,
                dec.campana_id,
                sin_aplicar,
            )
            return False
        if redondea_centavos(leida.presupuesto_diario) != dec.antes.valor:
            _invalida_lote(
                conn,
                decisiones,
                cycle_id,
                apply_cuota.MOTIVO_CAMBIO_EXTERNO,
                dec.campana_id,
                sin_aplicar,
            )
            return False
    return True


def aplica_presupuestos(
    conn: psycopg.Connection,
    *,
    dsn: str,
    cliente: Any,
    platform: str,
    cycle_id: int,
    settings: Mapping[str, Any],
    tick: Callable[[], None] | None = None,
    ahora: dt.datetime | None = None,
    grupo_id: int | None = None,
    abrir_conexion: Callable[[], psycopg.Connection] | None = None,
) -> ResumenAplica:
    """Aplica o reanuda lotes live de presupuesto con conexion dedicada autocommit=False."""
    if not presupuesto_io.esquema_presupuestos_disponible(conn):
        return ResumenAplica()
    ahora_utc = dt.datetime.now(dt.UTC) if ahora is None else ahora.astimezone(dt.UTC)
    gf = None if grupo_id is None else int(grupo_id)
    lotes = conn.execute(_SQL_LOTES_APLICABLES, (platform, gf, gf)).fetchall()
    if not lotes:
        return ResumenAplica()

    abrir = abrir_conexion or (lambda: db_connect(dsn, autocommit=False))
    cont = {
        "candidatas": 0,
        "aplicadas": 0,
        "inciertas": 0,
        "rechazadas": 0,
        "omitidas_modo": 0,
        "en_curso": 0,
    }
    mapa_est = {
        "incierta": "inciertas",
        "rechazada": "rechazadas",
        "omitida_modo": "omitidas_modo",
        "en_curso": "en_curso",
    }
    sin_aplicar: list[tuple[int, str]] = []
    lotes_procesados: list[int] = []

    for lote_id, gid, _tipo, estado, auth_id, total_intentos, confirmadas in lotes:
        lid, g_int = int(lote_id), int(gid)
        if estado == "incierto":
            cont["inciertas"] += 1
            continue
        if conn.execute(_SQL_LOTE_TIENE_RECHAZO, (lid, lid)).fetchone()[0]:
            continue
        settings_db = presupuesto_io._settings_vigentes_db(conn)
        if (
            presupuesto_io.modo_efectivo_presupuesto(settings, platform, g_int) != "live"
            or presupuesto_io.modo_efectivo_presupuesto(settings_db, platform, g_int) != "live"
        ):
            cont["omitidas_modo"] += 1
            continue
        pendientes = _carga_decisiones_pendientes(conn, lid)
        if not pendientes:
            continue
        cont["candidatas"] += len(pendientes)
        lotes_procesados.append(lid)

        if auth_id is not None and _auth_total_vencida(conn, int(auth_id), ahora_utc):
            _invalida_lote(
                conn,
                pendientes,
                cycle_id,
                apply_cuota.MOTIVO_AUTORIZACION_VENCIDA,
                None,
                sin_aplicar,
            )
            continue
        if (int(total_intentos) == 0 or int(confirmadas) == 0) and not _valida_conjunta_lote(
            conn, cliente, platform, g_int, cycle_id, pendientes, sin_aplicar, tick
        ):
            continue

        for dec, _dat in pendientes:
            c_ded = abrir()
            try:
                res = aplica_presupuesto_decision(
                    c_ded,
                    cliente,
                    platform=platform,
                    decision=dec,
                    tick=tick,
                    cycle_id_ejecutor=cycle_id,
                    ahora=ahora_utc,
                )
            finally:
                c_ded.close()
            if res.estado == "confirmada":
                cont["aplicadas"] += 1
            elif res.estado in mapa_est:
                cont[mapa_est[res.estado]] += 1
                break
            else:
                sin_aplicar.append(
                    (dec.decision_id, res.motivo or apply_cuota.MOTIVO_BASE_INVALIDA)
                )
                break

    return ResumenAplica(
        cont["candidatas"],
        cont["aplicadas"],
        tuple(sin_aplicar),
        cont["inciertas"],
        cont["rechazadas"],
        cont["omitidas_modo"],
        cont["en_curso"],
        tuple(lotes_procesados),
    )
