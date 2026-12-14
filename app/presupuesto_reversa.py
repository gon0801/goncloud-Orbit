"""Tipos de resultado, orden posterior unificado y reversa autorizada de presupuestos (AUTO-05).

Modulo auxiliar cohesivo de `app/apply_presupuestos.py`:
- Tipos de salida (`ResumenReconciliacion`, `ResultadoDecisionPresupuesto`, `ResumenAplica`)
  y lectura fail-closed de `/sp/campaigns/list` compartidos entre aplicador y reversa.
- Orden posterior unificado entre `campana_ajuste(clase='presupuesto')` (manual,
  clave `creado_el`, prioridad 1) y `decision(kind='budget')` de lotes `live`
  pendientes o confirmadas (automatica, clave `decided_at`, prioridad 0).
- Autorizacion admin de reversa (`autoriza_reversa_lote`, rol `app_admin`, cero HTTP).
- Ejecucion de reversa (`revierte_lote`, rol `app_decide`, reduce receptoras antes que
  restaurar donantes, verifica total proyectado <= original.total_antes, ejecuta en
  `live` y `off`, nunca en `shadow`).
"""

from __future__ import annotations

import datetime as dt
import hashlib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from functools import partial
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from app import apply_ajustes, apply_cuota, presupuesto_io
from app.ads.campana_config import ConfigCampana, config_de_payload
from app.ads.client import AdsApiError, AdsAuthError
from app.apply_estados import STATUS_IDENTIDAD_RECHAZADA, es_rechazo_de_identidad
from app.apply_reversa import (
    GO_REVERTIR_LOTE,
    ConfirmacionReversaInvalida,
    ReversaLoteInexistente,
    ReversaLoteInvalida,
    ReversaLoteYaAutorizada,
)
from app.db import connect as db_connect
from app.db import tx_durable
from app.optimizer.bid import PLATAFORMAS_MONEDA
from app.optimizer.presupuesto import PoliticaPresupuesto, redondea_centavos

_PRIORIDAD_MANUAL = 1
_PRIORIDAD_AUTOMATICA = 0
_CAMPO_PRESUPUESTO = "presupuesto_diario"


@dataclass(frozen=True)
class ResumenReconciliacion:
    revisados: int = 0
    confirmados: int = 0
    reconciliados: int = 0
    inciertos: int = 0
    externos: int = 0

    def como_dict(self) -> dict[str, int]:
        return {
            "revisados": self.revisados,
            "confirmados": self.confirmados,
            "reconciliados": self.reconciliados,
            "inciertos": self.inciertos,
            "externos": self.externos,
        }


@dataclass(frozen=True)
class ResultadoDecisionPresupuesto:
    decision_id: int
    lote_id: int
    campana_id: int
    estado: str
    motivo: str | None = None
    attempt_id: int | None = None
    put_enviado: bool = False


@dataclass(frozen=True)
class ResumenAplica:
    candidatas: int = 0
    aplicadas: int = 0
    sin_aplicar: tuple[tuple[int, str], ...] = ()
    inciertas: int = 0
    rechazadas: int = 0
    omitidas_modo: int = 0
    en_curso: int = 0
    lotes_procesados: tuple[int, ...] = ()

    def como_dict(self) -> dict[str, Any]:
        return {
            "candidatas": self.candidatas,
            "aplicadas": self.aplicadas,
            "sin_aplicar": [[did, mot] for did, mot in self.sin_aplicar],
            "inciertas": self.inciertas,
            "rechazadas": self.rechazadas,
            "omitidas_modo": self.omitidas_modo,
            "en_curso": self.en_curso,
            "lotes_procesados": list(self.lotes_procesados),
        }


def es_auth_error(exc: BaseException) -> bool:
    return (
        isinstance(exc, AdsAuthError)
        or es_rechazo_de_identidad(exc)
        or getattr(exc, "status", None) in STATUS_IDENTIDAD_RECHAZADA
    )


def es_4xx_determinista(exc: BaseException) -> bool:
    if es_auth_error(exc) or not isinstance(exc, AdsApiError):
        return False
    status = getattr(exc, "status", None)
    return status == 207 or (status is not None and status != 429 and 400 <= status < 500)


def json_seguro(resp: Any) -> dict[str, Any] | None:
    try:
        cuerpo = resp.json()
    except (ValueError, AttributeError):
        return None
    return cuerpo if isinstance(cuerpo, dict) else None


def parsea_item_campana(
    item: object, moneda_perfil: str, *, exige_budget_type: bool
) -> tuple[ConfigCampana | None, str | None, str | None]:
    if not isinstance(item, Mapping):
        return None, None, None
    ext = item.get("campaignId")
    if ext is None or not str(ext).strip():
        return None, None, None
    st_raw = item.get("state")
    estado = str(st_raw).upper() if isinstance(st_raw, str) and st_raw.strip() else None
    mon_raw = item.get("currencyCode") or item.get("currency")
    mon_item = str(mon_raw).upper() if isinstance(mon_raw, str) and mon_raw.strip() else None
    if mon_item is not None and mon_item != moneda_perfil:
        return None, estado, mon_item
    budget = item.get("budget")
    if not isinstance(budget, Mapping):
        return None, estado, mon_item
    btype = budget.get("budgetType")
    if (btype is not None and btype != "DAILY") or (exige_budget_type and btype != "DAILY"):
        return None, estado, mon_item
    crudo = budget.get("budget")
    if crudo is None or isinstance(crudo, bool):
        return None, estado, mon_item
    try:
        dec = Decimal(str(crudo))
    except InvalidOperation:
        return None, estado, mon_item
    if not dec.is_finite() or dec <= 0:
        return None, estado, mon_item
    normalizado = dict(item)
    if btype is None:
        normalizado["budget"] = {**dict(budget), "budgetType": "DAILY"}
    return config_de_payload(normalizado, moneda_perfil), estado, mon_item  # type: ignore[arg-type]


def lee_campanas_amazon(
    cliente: Any, platform: str, externas: Sequence[str], *, exige_budget_type: bool
) -> dict[str, tuple[ConfigCampana | None, str | None, str | None]]:
    unicas = sorted({str(x) for x in externas if x})
    if not unicas:
        return {}
    resp = cliente.list_sellado("/sp/campaigns/list", {"campaignIdFilter": {"include": unicas}})
    cuerpo = json_seguro(resp)
    items = cuerpo.get("campaigns") if cuerpo is not None else None
    if not isinstance(items, list):
        return {}
    moneda, permitidas = PLATAFORMAS_MONEDA[platform], set(unicas)
    por_ext: dict[str, tuple[ConfigCampana | None, str | None, str | None]] = {}
    for it in items:
        if isinstance(it, Mapping) and it.get("campaignId") is not None:
            cid_ext = str(it["campaignId"])
            if cid_ext in permitidas:
                por_ext[cid_ext] = parsea_item_campana(
                    it, moneda, exige_budget_type=exige_budget_type
                )
    return por_ext


_SQL_AUTHS_PENDIENTES = """
SELECT a.id, a.grupo_id FROM presupuesto_autorizacion_total a
 WHERE a.platform = %s::platform AND a.vence_el > %s
   AND (%s::bigint IS NULL OR a.grupo_id = %s::bigint)
   AND NOT EXISTS (
       SELECT 1 FROM presupuesto_lote l
        WHERE l.autorizacion_total_id = a.id AND l.modo_origen = 'live'
   )
 ORDER BY a.id ASC
"""
_SQL_BUDGETS_VIVOS_CAMPANA = """
WITH ult_att AS (
    SELECT DISTINCT ON (a.decision_id) a.decision_id, a.resultado, a.finished_at
      FROM apply_attempt a JOIN decision d ON d.id = a.decision_id
     WHERE d.ad_entity_id = %s AND d.kind = 'budget'
     ORDER BY a.decision_id, a.seq DESC, a.id DESC
)
SELECT d.id, d.decided_at, d.new_value, d.presupuesto_lote_id
  FROM decision d
  JOIN presupuesto_lote l ON l.id = d.presupuesto_lote_id
  LEFT JOIN decision_application da ON da.decision_id = d.id
  LEFT JOIN ult_att ua ON ua.decision_id = d.id
 WHERE d.ad_entity_id = %s AND d.kind = 'budget' AND l.modo_origen = 'live'
   AND (
       COALESCE(da.verify_ok IS TRUE, false)
       OR (
           %s
           AND NOT EXISTS (SELECT 1 FROM decision_sin_aplicar sa WHERE sa.decision_id = d.id)
           AND NOT (
               ua.finished_at IS NOT NULL
               AND ua.resultado LIKE 'fallo:%%'
               AND ua.resultado <> 'fallo:readback_ambiguo'
           )
       )
   )
 ORDER BY d.decided_at, d.id
"""
_SQL_REVERSA_AUTH = """
SELECT ra.id, ra.lote_id, ra.actor, l.grupo_id, l.platform::text, l.moneda::text,
       l.total_antes, l.cycle_id, l.config_version_id
  FROM presupuesto_reversa_autorizacion ra
  JOIN presupuesto_lote l ON l.id = ra.lote_id
 WHERE ra.id = %s
"""
_SQL_CONFIRMADAS_ORIGINAL = """
SELECT d.id, d.ad_entity_id, d.old_value, d.new_value, d.value_currency::text,
       d.data_observed_at, d.window_start, d.window_end
  FROM decision d
  JOIN decision_application da ON da.decision_id = d.id AND da.verify_ok IS TRUE
 WHERE d.presupuesto_lote_id = %s AND d.kind = 'budget'
 ORDER BY d.id ASC
"""
_SQL_CAMPANAS_ACTIVAS_GRUPO = """
SELECT c.id, c.external_id
  FROM campana_grupo_rol r
  JOIN ad_entity c ON c.id = r.ad_entity_id
  JOIN ad_entity_state s ON s.ad_entity_id = c.id
 WHERE r.grupo_id = %s AND c.kind = 'campaign' AND s.status = 'ENABLED'
 ORDER BY c.id ASC
"""


def _clave_orden(ts: dt.datetime, prioridad: int, registro_id: int) -> tuple[dt.datetime, int, int]:
    return (ts.astimezone(dt.UTC), prioridad, int(registro_id))


def hay_decision_budget_posterior_a_ajuste(
    conn: psycopg.Connection,
    *,
    ajuste_id: int,
    campana_id: int,
    incluir_pendientes: bool,
    valor_excluido: Decimal | None = None,
) -> bool:
    """True si existe una decision budget live (pendiente o confirmada) posterior al ajuste."""
    if not presupuesto_io.esquema_presupuestos_disponible(conn):
        return False
    fila = conn.execute(
        "SELECT creado_el FROM campana_ajuste WHERE id = %s", (ajuste_id,)
    ).fetchone()
    if fila is None:
        return False
    clave_manual = _clave_orden(fila[0], _PRIORIDAD_MANUAL, ajuste_id)
    val_exc = None if valor_excluido is None else redondea_centavos(Decimal(valor_excluido))
    for dec_id, dec_at, new_v, _lid in conn.execute(
        _SQL_BUDGETS_VIVOS_CAMPANA, (campana_id, campana_id, incluir_pendientes)
    ).fetchall():
        if (
            val_exc is not None
            and new_v is not None
            and redondea_centavos(Decimal(new_v)) == val_exc
        ):
            continue
        if _clave_orden(dec_at, _PRIORIDAD_AUTOMATICA, dec_id) > clave_manual:
            return True
    return False


def hay_orden_posterior_presupuesto(
    conn: psycopg.Connection,
    *,
    campana_id: int,
    decision_id: int,
    decided_at: dt.datetime,
    excluir_lote_id: int | None = None,
    incluir_pendientes: bool = True,
) -> bool:
    """True si una orden posterior manual o budget live invalida esta decision de presupuesto."""
    clave_propia = _clave_orden(decided_at, _PRIORIDAD_AUTOMATICA, decision_id)
    filtro_conf = "" if incluir_pendientes else " AND confirmado_el IS NOT NULL"
    sql_man = (
        "SELECT id, antes_config_id, despues, regresa_a, creado_el FROM campana_ajuste"
        f" WHERE campana_id = %s AND clase = 'presupuesto'{filtro_conf}"
        f"{apply_ajustes._excluye_abortadas(conn)} ORDER BY creado_el, id"
    )
    for aid, antes_id, despues, regresa_a, creado_el in conn.execute(
        sql_man, (campana_id,)
    ).fetchall():
        if not apply_ajustes._toca_campo(
            conn, antes_id, despues, _CAMPO_PRESUPUESTO, regresa_a=regresa_a
        ):
            continue
        if _clave_orden(creado_el, _PRIORIDAD_MANUAL, aid) > clave_propia:
            return True

    for otra_id, otra_at, _new_v, otro_lid in conn.execute(
        _SQL_BUDGETS_VIVOS_CAMPANA, (campana_id, campana_id, incluir_pendientes)
    ).fetchall():
        if int(otra_id) == int(decision_id):
            continue
        if excluir_lote_id is not None and int(otro_lid) == int(excluir_lote_id):
            continue
        if _clave_orden(otra_at, _PRIORIDAD_AUTOMATICA, otra_id) > clave_propia:
            return True
    return False


def procesa_autorizaciones_pendientes(
    conn: psycopg.Connection,
    *,
    cycle_id: int,
    config_version_id: int,
    politica: PoliticaPresupuesto | None,
    decided_at: dt.datetime,
    platform: str | None = None,
    grupo_id: int | None = None,
    settings: Mapping[str, Any] | None = None,
    politica_por_grupo: Callable[[int], PoliticaPresupuesto | None] | None = None,
    grupos_bloqueados: set[int] | None = None,
    evaluaciones_out: list[presupuesto_io.EvaluacionPresupuesto] | None = None,
) -> tuple[int, ...]:
    """Lee autorizaciones vigentes sin lote live ordenadas por id y crea lotes cambio_total."""
    if not presupuesto_io.esquema_presupuestos_disponible(conn):
        return ()
    if decided_at.tzinfo is None or decided_at.utcoffset() is None:
        raise ValueError("decided_at debe ser tz-aware (UTC)")
    dec_utc = decided_at.astimezone(dt.UTC)
    if platform is None:
        fila_c = conn.execute(
            "SELECT platform::text FROM optimizer_cycle WHERE id = %s", (cycle_id,)
        ).fetchone()
        if fila_c is None:
            raise ValueError(f"cycle_id {cycle_id} no existe")
        platform = str(fila_c[0])
    moneda = PLATAFORMAS_MONEDA[platform]
    cfg = settings if settings is not None else presupuesto_io._settings_vigentes_db(conn)
    gf = None if grupo_id is None else int(grupo_id)

    def _ev(gid: int, modo: str, mot: str, lid: int | None, det: dict[str, Any]) -> None:
        if evaluaciones_out is not None:
            evaluaciones_out.append(
                presupuesto_io.EvaluacionPresupuesto(
                    gid, None, platform, moneda, modo, mot, lote_id=lid, detalle=det
                )
            )

    creados: list[int] = []
    for auth_r, gid_r in conn.execute(
        _SQL_AUTHS_PENDIENTES, (platform, dec_utc, gf, gf)
    ).fetchall():
        auth_id, gid = int(auth_r), int(gid_r)
        if grupos_bloqueados is not None:
            grupos_bloqueados.add(gid)
        modo_g = presupuesto_io.modo_efectivo_presupuesto(cfg, platform, gid)
        pol_g = politica_por_grupo(gid) if politica_por_grupo is not None else politica
        if pol_g is None:
            _ev(gid, modo_g, "sin_limites_politica", None, {"autorizacion_total_id": auth_id})
            continue
        try:
            with conn.transaction():
                lid = presupuesto_io.crea_lote_cambio_total(
                    conn,
                    autorizacion_total_id=auth_id,
                    cycle_id=cycle_id,
                    config_version_id=config_version_id,
                    politica=pol_g,
                    decided_at=dec_utc,
                )
            creados.append(lid)
            _ev(gid, "live", "cambio_total_creado", lid, {"autorizacion_total_id": auth_id})
        except presupuesto_io.AutorizacionTotalError as exc:
            _ev(
                gid, modo_g, exc.motivo, None, {"autorizacion_total_id": auth_id, "error": str(exc)}
            )
    return tuple(creados)


def reversas_pendientes_o_en_curso(
    conn: psycopg.Connection,
    platform: str,
    pendientes_sin_lote: Sequence[int],
    *,
    grupo_id: int | None = None,
) -> tuple[int, ...]:
    gf = None if grupo_id is None else int(grupo_id)
    filas = conn.execute(
        "SELECT DISTINCT reversa_autorizacion_id FROM v_presupuesto_lote_estado"
        " WHERE platform = %s::platform AND tipo = 'reversa' AND NOT es_terminal"
        "   AND reversa_autorizacion_id IS NOT NULL"
        "   AND (%s::bigint IS NULL OR grupo_id = %s::bigint)"
        " ORDER BY reversa_autorizacion_id",
        (platform, gf, gf),
    ).fetchall()
    return tuple(sorted(set(int(x) for x in pendientes_sin_lote) | {int(f[0]) for f in filas}))


def ejecuta_reversas_pendientes(
    conn: psycopg.Connection,
    *,
    reversa_ids: Sequence[int],
    dsn: str,
    cliente: Any,
    tick: Callable[[], None] | None,
    cycle_id: int,
    ahora: dt.datetime,
) -> tuple[list[dict[str, Any]], str | None, bool]:
    """Ejecuta en orden las reversas autorizadas; devuelve (resultados, error, auth_bloqueado)."""
    from app.ads.client import AdsClientError
    from app.ads.config import AdsConfigError
    from app.redaction import scrub

    resultados: list[dict[str, Any]] = []
    for ra_id in reversa_ids:
        try:
            rr = revierte_lote(
                conn,
                reversa_autorizacion_id=int(ra_id),
                dsn=dsn,
                cliente=cliente,
                tick=tick,
                cycle_id_ejecutor=cycle_id,
                ahora=ahora,
            )
            resultados.append({"reversa_autorizacion_id": int(ra_id), **rr.como_dict()})
        except (AdsClientError, AdsConfigError) as exc:
            msg = scrub(str(exc)) or type(exc).__name__
            if es_auth_error(exc):
                return resultados, msg, True
            return resultados, msg, False
    return resultados, None, False


def autoriza_reversa_lote(
    conn: psycopg.Connection, *, lote_id: int, actor: str, confirmacion: str
) -> dict[str, Any]:
    """Inserta unicamente `presupuesto_reversa_autorizacion` como app_admin (cero HTTP)."""
    if not actor or not actor.strip():
        raise ValueError("actor vacio")
    if confirmacion != GO_REVERTIR_LOTE:
        raise ConfirmacionReversaInvalida(f"confirmacion invalida: esperaba {GO_REVERTIR_LOTE!r}")
    fila = conn.execute(
        "SELECT id, modo_origen, tipo FROM presupuesto_lote WHERE id = %s", (int(lote_id),)
    ).fetchone()
    if fila is None:
        raise ReversaLoteInexistente(f"lote de presupuesto {lote_id} no existe")
    if fila[1] != "live" or fila[2] == "reversa":
        raise ReversaLoteInvalida(
            f"lote {lote_id} no es revertible (modo_origen={fila[1]}, tipo={fila[2]})"
        )
    ya = conn.execute(
        "SELECT id FROM presupuesto_reversa_autorizacion WHERE lote_id = %s", (int(lote_id),)
    ).fetchone()
    if ya is not None:
        raise ReversaLoteYaAutorizada(
            f"el lote {lote_id} ya tiene autorizacion de reversa ({ya[0]})"
        )
    try:
        insertada = conn.execute(
            "INSERT INTO presupuesto_reversa_autorizacion (lote_id, actor, go_literal)"
            " VALUES (%s, %s, %s) RETURNING id, creado_el",
            (int(lote_id), actor.strip(), GO_REVERTIR_LOTE),
        ).fetchone()
        conn.commit()
    except psycopg.errors.UniqueViolation as exc:
        conn.rollback()
        raise ReversaLoteYaAutorizada(
            f"el lote {lote_id} ya tiene autorizacion de reversa"
        ) from exc
    return {
        "reversa_autorizacion_id": int(insertada[0]),
        "lote_id": int(lote_id),
        "actor": actor.strip(),
        "creado_el": insertada[1].astimezone(dt.UTC).isoformat(),
    }


def _crea_o_reutiliza_lote_reversa(
    conn: psycopg.Connection,
    *,
    ra_id: int,
    orig_lote_id: int,
    grupo_id: int,
    platform: str,
    moneda: str,
    total_orig_antes: Decimal,
    cycle_id: int,
    config_version_id: int,
    actor: str,
    ahora_utc: dt.datetime,
) -> int | None:
    presupuesto_io.lock_grupo_presupuesto(conn, grupo_id)
    ex = conn.execute(
        "SELECT id FROM presupuesto_lote WHERE reversa_autorizacion_id = %s"
        " OR reversa_de_lote_id = %s LIMIT 1",
        (ra_id, orig_lote_id),
    ).fetchone()
    if ex is not None:
        return int(ex[0])
    confirmadas = conn.execute(_SQL_CONFIRMADAS_ORIGINAL, (orig_lote_id,)).fetchall()
    if not confirmadas:
        return None
    delta_conf = sum((Decimal(f[3]) - Decimal(f[2]) for f in confirmadas), Decimal("0.00"))
    tot_antes_rev = redondea_centavos(total_orig_antes + delta_conf)
    tot_despues_rev = redondea_centavos(total_orig_antes)
    huella = hashlib.sha256(f"reversa|{orig_lote_id}|{ra_id}".encode()).hexdigest()
    lid = int(
        conn.execute(
            "INSERT INTO presupuesto_lote (huella, cycle_id, config_version_id, grupo_id,"
            " platform, moneda, tipo, modo_origen, evidencia_sha256, total_antes, total_despues,"
            " reversa_de_lote_id, reversa_autorizacion_id)"
            " VALUES (%s, %s, %s, %s, %s::platform, %s::currency, 'reversa', 'live', %s, %s, %s,"
            " %s, %s) RETURNING id",
            (
                huella,
                cycle_id,
                config_version_id,
                grupo_id,
                platform,
                moneda,
                huella,
                tot_antes_rev,
                tot_despues_rev,
                orig_lote_id,
                ra_id,
            ),
        ).fetchone()[0]
    )
    decs = []
    for orig_did, cid, orig_old, orig_new, mon, d_obs, w_ini, w_fin in confirmadas:
        rev_old, rev_new = (
            redondea_centavos(Decimal(orig_new)),
            redondea_centavos(Decimal(orig_old)),
        )
        inp = Jsonb(
            {
                "motor": "presupuesto",
                "tipo_lote": "reversa",
                "modo_origen": "live",
                "grupo_id": grupo_id,
                "rol": "receptora" if rev_new < rev_old else "donante",
                "decision_original_id": int(orig_did),
                "reversa_de_lote_id": orig_lote_id,
                "reversa_autorizacion_id": ra_id,
                "actor_reversa": actor,
                "total_original_antes": f"{tot_despues_rev:.2f}",
            }
        )
        decs.append(
            (
                cycle_id,
                int(cid),
                ahora_utc,
                config_version_id,
                d_obs,
                w_ini,
                w_fin,
                rev_old,
                rev_new,
                mon,
                inp,
                lid,
            )
        )
    conn.cursor().executemany(
        "INSERT INTO decision (cycle_id, ad_entity_id, kind, decided_at, config_version_id,"
        " data_observed_at, window_start, window_end, old_value, new_value, value_currency,"
        " inputs, presupuesto_lote_id)"
        " VALUES (%s, %s, 'budget', %s, %s, %s, %s, %s, %s, %s, %s::currency, %s, %s)",
        decs,
    )
    return lid


def _techo_total_reversa(
    grupo_id: int, total_orig_antes: Decimal, moneda: str, politica: PoliticaPresupuesto | None
) -> Decimal:
    techo = redondea_centavos(total_orig_antes)
    pol = politica
    if pol is None:
        gid_p, _plat_p, pol_p = presupuesto_io.carga_politica_piloto()
        if gid_p is not None and int(gid_p) == int(grupo_id):
            pol = pol_p
    if pol is not None and pol.max_total_grupo.moneda == moneda:
        techo = min(techo, pol.max_total_grupo.valor)
    return techo


def _comprueba_total_proyectado_reversa(
    conn: psycopg.Connection,
    cliente: Any,
    *,
    platform: str,
    grupo_id: int,
    decision: presupuesto_io.DecisionPresupuesto,
    techo_total: Decimal,
) -> tuple[bool, dict[str, Any]]:
    activas = conn.execute(_SQL_CAMPANAS_ACTIVAS_GRUPO, (grupo_id,)).fetchall()
    if not activas:
        return False, {"razon": "grupo_sin_campanas_activas"}
    try:
        por_ext = lee_campanas_amazon(
            cliente, platform, [str(f[1]) for f in activas], exige_budget_type=True
        )
    except Exception as exc:
        if es_auth_error(exc):
            raise
        return False, {"razon": "sin_lectura_total_grupo"}
    suma_actual = Decimal("0.00")
    for _cid, ext in activas:
        cfg, _st, _mon = por_ext.get(str(ext), (None, None, None))
        if cfg is None or cfg.presupuesto_diario is None or cfg.moneda != decision.antes.moneda:
            return False, {"razon": "presupuesto_activo_desconocido", "campana_externa": str(ext)}
        suma_actual += redondea_centavos(cfg.presupuesto_diario)
    proyectado = suma_actual - decision.antes.valor + decision.despues.valor
    if proyectado > techo_total:
        return False, {
            "razon": "total_proyectado_supera_limite",
            "total_actual": f"{suma_actual:.2f}",
            "total_proyectado": f"{proyectado:.2f}",
            "techo": f"{techo_total:.2f}",
        }
    return True, {"total_proyectado": f"{proyectado:.2f}", "techo": f"{techo_total:.2f}"}


def revierte_lote(
    conn: psycopg.Connection,
    *,
    reversa_autorizacion_id: int,
    dsn: str,
    cliente: Any,
    tick: Callable[[], None] | None = None,
    cycle_id_ejecutor: int | None = None,
    ahora: dt.datetime | None = None,
    politica: PoliticaPresupuesto | None = None,
    abrir_conexion: Callable[[], psycopg.Connection] | None = None,
) -> ResumenAplica:
    """Ejecuta una reversa autorizada: reduce receptoras primero y luego restaura donantes."""
    from app import apply_presupuestos as ap

    fila = conn.execute(_SQL_REVERSA_AUTH, (int(reversa_autorizacion_id),)).fetchone()
    if fila is None:
        raise ReversaLoteInexistente(f"reversa_autorizacion_id {reversa_autorizacion_id} no existe")
    ra_id, orig_lid, actor, gid, platform, moneda, tot_orig_a, orig_cid, orig_cv = fila
    g_int, orig_lid_i = int(gid), int(orig_lid)
    ahora_utc = dt.datetime.now(dt.UTC) if ahora is None else ahora.astimezone(dt.UTC)

    settings_db = presupuesto_io._settings_vigentes_db(conn)
    if presupuesto_io.modo_efectivo_presupuesto(settings_db, platform, g_int) == "shadow":
        return ResumenAplica(omitidas_modo=1)

    q_abierto = (
        "SELECT 1 FROM apply_attempt a JOIN decision d ON d.id = a.decision_id"
        " WHERE d.presupuesto_lote_id = %s AND a.finished_at IS NULL LIMIT 1"
    )
    if conn.execute(q_abierto, (orig_lid_i,)).fetchone() is not None:
        ap.reconcilia_presupuestos(
            conn, cliente, platform, tick=tick, cycle_id_ejecutor=cycle_id_ejecutor
        )
        conn.commit()
        if conn.execute(q_abierto, (orig_lid_i,)).fetchone() is not None:
            return ResumenAplica(inciertas=1)

    cyc_ef = int(orig_cid) if cycle_id_ejecutor is None else int(cycle_id_ejecutor)
    cv_row = conn.execute("SELECT id FROM config_version ORDER BY id DESC LIMIT 1").fetchone()
    cv_ef = int(cv_row[0]) if cv_row is not None else int(orig_cv)

    with tx_durable(conn):
        lote_rev_id = _crea_o_reutiliza_lote_reversa(
            conn,
            ra_id=int(ra_id),
            orig_lote_id=orig_lid_i,
            grupo_id=g_int,
            platform=platform,
            moneda=moneda,
            total_orig_antes=Decimal(tot_orig_a),
            cycle_id=cyc_ef,
            config_version_id=cv_ef,
            actor=str(actor),
            ahora_utc=ahora_utc,
        )
    if lote_rev_id is None:
        pend_orig = ap._carga_decisiones_pendientes(conn, orig_lid_i)
        if pend_orig:
            sin_ap: list[tuple[int, str]] = []
            with tx_durable(conn):
                for dec_p, _dat_p in pend_orig:
                    apply_cuota.registra_sin_aplicar(
                        conn,
                        dec_p.decision_id,
                        cyc_ef,
                        apply_cuota.MOTIVO_ORDEN_POSTERIOR,
                        detalle={"reversa_autorizacion_id": int(ra_id), "lote_id": orig_lid_i},
                    )
                    sin_ap.append((dec_p.decision_id, apply_cuota.MOTIVO_ORDEN_POSTERIOR))
            return ResumenAplica(candidatas=len(pend_orig), sin_aplicar=tuple(sin_ap))
        return ResumenAplica()

    ap.reconcilia_presupuestos(conn, cliente, platform, tick=tick, cycle_id_ejecutor=cyc_ef)
    conn.commit()

    pendientes = ap._carga_decisiones_pendientes(conn, lote_rev_id)
    if not pendientes:
        return ResumenAplica(lotes_procesados=(lote_rev_id,))

    abrir = abrir_conexion or (lambda: db_connect(dsn, autocommit=False))
    techo = _techo_total_reversa(g_int, Decimal(tot_orig_a), moneda, politica)
    reducciones = [(d, t) for d, t in pendientes if d.despues.valor < d.antes.valor]
    restauraciones = [(d, t) for d, t in pendientes if d.despues.valor > d.antes.valor]

    cont = {"aplicadas": 0, "inciertas": 0, "rechazadas": 0, "omitidas_modo": 0, "en_curso": 0}
    sin_aplicar: list[tuple[int, str]] = []
    mapa = {
        "incierta": "inciertas",
        "rechazada": "rechazadas",
        "omitida_modo": "omitidas_modo",
        "en_curso": "en_curso",
    }

    for dec, _dat in reducciones:
        c_ded = abrir()
        try:
            res = ap.aplica_presupuesto_decision(
                c_ded,
                cliente,
                platform=platform,
                decision=dec,
                tick=tick,
                cycle_id_ejecutor=cyc_ef,
                ahora=ahora_utc,
            )
        finally:
            c_ded.close()
        if res.estado == "confirmada":
            cont["aplicadas"] += 1
        elif res.estado in mapa:
            cont[mapa[res.estado]] += 1
            break
        else:
            sin_aplicar.append((dec.decision_id, res.motivo or apply_cuota.MOTIVO_BASE_INVALIDA))
            break

    falta_receptora = conn.execute(
        "SELECT 1 FROM decision d LEFT JOIN decision_application da ON da.decision_id = d.id"
        " WHERE d.presupuesto_lote_id = %s AND d.new_value < d.old_value"
        "   AND NOT COALESCE(da.verify_ok IS TRUE, false) LIMIT 1",
        (lote_rev_id,),
    ).fetchone()
    if falta_receptora is not None:
        rec_definitiva = conn.execute(
            "WITH ult_att AS ("
            "  SELECT DISTINCT ON (a.decision_id) a.decision_id, a.resultado, a.finished_at"
            "    FROM apply_attempt a JOIN decision d ON d.id = a.decision_id"
            "   WHERE d.presupuesto_lote_id = %s ORDER BY a.decision_id, a.seq DESC, a.id DESC"
            ")"
            " SELECT 1 FROM decision d"
            " LEFT JOIN decision_application da ON da.decision_id = d.id"
            " LEFT JOIN ult_att ua ON ua.decision_id = d.id"
            " WHERE d.presupuesto_lote_id = %s AND d.new_value < d.old_value"
            "   AND NOT COALESCE(da.verify_ok IS TRUE, false)"
            "   AND ("
            "       EXISTS (SELECT 1 FROM decision_sin_aplicar sa WHERE sa.decision_id = d.id)"
            "       OR (ua.finished_at IS NOT NULL AND ua.resultado LIKE 'fallo:%%'"
            "           AND ua.resultado <> 'fallo:readback_ambiguo')"
            "   ) LIMIT 1",
            (lote_rev_id, lote_rev_id),
        ).fetchone()
        hay_abierto_rev = conn.execute(q_abierto, (lote_rev_id,)).fetchone()
        if rec_definitiva is not None and hay_abierto_rev is None:
            restantes = ap._carga_decisiones_pendientes(conn, lote_rev_id)
            if restantes:
                with tx_durable(conn):
                    for dec_r, _dat_r in restantes:
                        apply_cuota.registra_sin_aplicar(
                            conn,
                            dec_r.decision_id,
                            cyc_ef,
                            apply_cuota.MOTIVO_BASE_INVALIDA,
                            detalle={"razon": "receptora_no_reducida", "lote_id": lote_rev_id},
                        )
                        sin_aplicar.append((dec_r.decision_id, apply_cuota.MOTIVO_BASE_INVALIDA))
    else:
        for dec, _dat in restauraciones:
            c_ded = abrir()
            try:
                verifica_tot = partial(
                    _comprueba_total_proyectado_reversa,
                    c_ded,
                    cliente,
                    platform=platform,
                    grupo_id=g_int,
                    decision=dec,
                    techo_total=techo,
                )
                res = ap.aplica_presupuesto_decision(
                    c_ded,
                    cliente,
                    platform=platform,
                    decision=dec,
                    tick=tick,
                    cycle_id_ejecutor=cyc_ef,
                    ahora=ahora_utc,
                    verifica_total_reversa=verifica_tot,
                )
            finally:
                c_ded.close()
            if res.estado == "confirmada":
                cont["aplicadas"] += 1
            elif res.estado in mapa:
                cont[mapa[res.estado]] += 1
                break
            else:
                sin_aplicar.append(
                    (dec.decision_id, res.motivo or apply_cuota.MOTIVO_BASE_INVALIDA)
                )
                if res.motivo == apply_cuota.MOTIVO_SIN_RESPUESTA:
                    break

    return ResumenAplica(
        candidatas=len(pendientes),
        aplicadas=cont["aplicadas"],
        sin_aplicar=tuple(sin_aplicar),
        inciertas=cont["inciertas"],
        rechazadas=cont["rechazadas"],
        omitidas_modo=cont["omitidas_modo"],
        en_curso=cont["en_curso"],
        lotes_procesados=(lote_rev_id,),
    )
