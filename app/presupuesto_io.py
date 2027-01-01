"""Persistencia append-only, lectura congelada y estados de presupuestos (AUTO-05).

Solo PostgreSQL y tipos de dominio: no llama a Amazon ni usa DSN de admin.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import astuple, dataclass
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from app import apply_cuota
from app.apply_estados import AccionCambio, EstadoCambio, EventoCambio, Transicion, decidir
from app.optimizer import goals as g
from app.optimizer import presupuesto as p_mod
from app.optimizer.bid import PLATAFORMAS_MONEDA
from app.optimizer.centavos import CENTAVO
from app.optimizer.presupuesto import (
    CampanaBase,
    CasoPresupuesto,
    Dinero,
    EvidenciaMadura,
    LotePresupuesto,
    ModoPresupuesto,
    PoliticaPresupuesto,
    redondea_centavos,
)
from app.optimizer.temporada_config import CampanaTopada
from app.optimizer.temporada_presupuesto import cuenta_dias_topados, presupuesto_en_dia

DIAS_VENTANA_MADURA = 30
_CIEN, _CUATRO_DEC = Decimal("100"), Decimal("0.0001")
_ORDEN_MODO: Mapping[str, int] = {"off": 0, "shadow": 1, "live": 2}
_RUTA_PILOTO_DEFECTO = (
    Path(__file__).resolve().parents[1] / "docs/evidencia/auto-05/medicion/piloto.json"
)


class LoteBloqueadoError(Exception):
    def __init__(self, motivo: str, detalle: str = "") -> None:
        super().__init__(detalle or motivo)
        self.motivo = motivo


class AutorizacionTotalError(Exception):
    def __init__(self, motivo: str, detalle: str = "") -> None:
        super().__init__(detalle or motivo)
        self.motivo = motivo


@dataclass(frozen=True)
class DecisionPresupuesto:
    decision_id: int
    lote_id: int
    campana_id: int
    campana_external_id: str
    antes: Dinero
    despues: Dinero
    tipo_lote: str
    modo_origen: str
    inputs: dict[str, Any]


@dataclass(frozen=True)
class EvaluacionPresupuesto:
    grupo_id: int
    campana_id: int | None
    platform: str
    moneda: str
    modo: str
    motivo: str
    evidencia_sha256: str | None = None
    data_observed_at: dt.datetime | None = None
    window_start: dt.date | None = None
    window_end: dt.date | None = None
    lote_id: int | None = None
    detalle: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class LoteEstado:
    lote_id: int
    huella: str
    cycle_id: int
    config_version_id: int
    grupo_id: int
    platform: str
    moneda: str
    tipo: str
    modo_origen: str
    evidencia_sha256: str
    total_antes: Dinero
    total_despues: Dinero
    autorizacion_total_id: int | None
    reversa_de_lote_id: int | None
    reversa_autorizacion_id: int | None
    creado_el: dt.datetime
    estado: str
    es_terminal: bool
    bloquea_grupo: bool
    evidencia_consumida: bool
    total_decisiones: int
    confirmadas: int
    con_sin_aplicar: int
    total_intentos: int
    intentos_abiertos: int


def clave_presupuesto_plataforma(platform: str) -> str:
    if platform not in PLATAFORMAS_MONEDA:
        raise ValueError(f"plataforma fuera de alcance de presupuestos: {platform!r}")
    return f"ads_presupuesto_{platform}"


def clave_presupuesto_grupo(grupo_id: int) -> str:
    if type(grupo_id) is not int or grupo_id <= 0:
        raise ValueError(f"grupo_id debe ser entero positivo, llego {grupo_id!r}")
    return f"ads_presupuesto_grupo_{grupo_id}"


def _valida_modo(clave: str, valor: object) -> ModoPresupuesto:
    if valor is None:
        return "off"
    if type(valor) is not str or valor not in p_mod.MODOS_PRESUPUESTO:
        raise ValueError(f"{clave} debe ser off, shadow o live, llego {valor!r}")
    return valor  # type: ignore[return-value]


def modo_plataforma_desde_settings(settings: Mapping | None, platform: str) -> ModoPresupuesto:
    k = clave_presupuesto_plataforma(platform)
    return _valida_modo(k, settings.get(k)) if isinstance(settings, Mapping) else "off"


def modo_grupo_desde_settings(settings: Mapping | None, grupo_id: int) -> ModoPresupuesto:
    k = clave_presupuesto_grupo(grupo_id)
    return _valida_modo(k, settings.get(k)) if isinstance(settings, Mapping) else "off"


def modo_efectivo_presupuesto(
    settings: Mapping | None, platform: str, grupo_id: int
) -> ModoPresupuesto:
    mp = modo_plataforma_desde_settings(settings, platform)
    mg = modo_grupo_desde_settings(settings, grupo_id)
    return mp if _ORDEN_MODO[mp] <= _ORDEN_MODO[mg] else mg


def _edita_clave(
    nuevo: dict[str, Any], cambios: list[str], clave: str, etq: str, modo: str
) -> None:
    val = _valida_modo(clave, modo)
    if val == "off":
        if clave in nuevo:
            cambios.append(f"{etq} {nuevo.pop(clave)} -> ausente")
    elif nuevo.get(clave) != val:
        prev = "ausente" if nuevo.get(clave) is None else nuevo.get(clave)
        cambios.append(f"{etq} {prev} -> {val}")
        nuevo[clave] = val


def aplica_presupuesto_modo_en_config(
    nuevo: dict[str, Any],
    cambios: list[str],
    platform: str,
    *,
    modo_plataforma: str | None = None,
    grupo_id: int | None = None,
    modo_grupo: str | None = None,
) -> None:
    if modo_grupo is not None and grupo_id is None:
        raise ValueError("presupuesto_grupo_modo exige presupuesto_grupo_id")
    if modo_plataforma is not None:
        k = clave_presupuesto_plataforma(platform)
        _edita_clave(nuevo, cambios, k, f"presupuesto {platform}", modo_plataforma)
    if grupo_id is not None and modo_grupo is not None:
        k_g = clave_presupuesto_grupo(grupo_id)
        _edita_clave(nuevo, cambios, k_g, f"presupuesto grupo {grupo_id}", modo_grupo)


def valida_presupuesto_settings(settings: Mapping, platform: str) -> None:
    if platform in PLATAFORMAS_MONEDA:
        modo_plataforma_desde_settings(settings, platform)
    for k, v in settings.items():
        if isinstance(k, str) and k.startswith("ads_presupuesto_grupo_"):
            suf = k.removeprefix("ads_presupuesto_grupo_")
            if not suf.isascii() or not suf.isdigit() or int(suf) <= 0:
                raise ValueError(f"clave de grupo de presupuesto invalida: {k!r}")
            _valida_modo(k, v)


def revision_config_campana(config_observation_id: int, presupuesto: Decimal, moneda: str) -> str:
    return f"cfg:{int(config_observation_id)}:{redondea_centavos(presupuesto):.2f}:{moneda}"


def _parse_dinero(obj: Mapping[str, Any], nombre: str) -> Dinero:
    if not isinstance(obj, Mapping) or "valor" not in obj or "moneda" not in obj:
        raise ValueError(f"{nombre}: esperaba objeto dinero con valor y moneda")
    try:
        dec = Decimal(str(obj["valor"]))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"{nombre}: valor decimal invalido") from exc
    din = Dinero(redondea_centavos(dec), str(obj["moneda"]))  # type: ignore[arg-type]
    if din.valor <= Decimal("0.00"):
        raise ValueError(f"{nombre}: debe ser > 0, llego {din.valor}")
    return din


def carga_politica_piloto(
    ruta: Path | None = None,
) -> tuple[int | None, str | None, PoliticaPresupuesto | None]:
    """Carga grupo, plataforma y `PoliticaPresupuesto` desde `piloto.json` (ids int, piso > 0)."""
    camino = _RUTA_PILOTO_DEFECTO if ruta is None else Path(ruta)
    if not camino.is_file():
        return None, None, None
    doc = json.loads(camino.read_text(encoding="utf-8"))
    gid, plat, lim = doc.get("grupo_id"), doc.get("plataforma"), doc.get("limites")
    if gid is None or not plat or not isinstance(lim, Mapping):
        return None, None, None
    max_abs = {
        str(m): _parse_dinero(v, f"abs[{m}]") for m, v in lim["max_cambio_abs_por_moneda"].items()
    }
    pisos = {
        int(c): (_parse_dinero(p["piso"], f"piso[{c}]"), _parse_dinero(p["techo"], f"techo[{c}]"))
        for c, p in lim["piso_y_techo_por_campana"].items()
    }
    top = lim["topada"]
    pol = PoliticaPresupuesto(
        CampanaTopada(Decimal(str(top["pct"])), int(top["dias"])),
        int(lim["min_pedidos_maduros"]),
        dt.timedelta(hours=int(lim["max_antiguedad_evidencia_horas"])),
        int(lim["ventana_utilizacion_dias"]),
        int(lim["dias_subutilizacion_min"]),
        Decimal(str(lim["max_utilizacion_donante"])),
        Decimal(str(lim["max_cambio_pct"])),
        max_abs,  # type: ignore[arg-type]
        pisos,  # type: ignore[arg-type]
        _parse_dinero(lim["max_movimiento_grupo"], "max_movimiento_grupo"),
        _parse_dinero(lim["max_total_grupo"], "max_total_grupo"),
    )
    return int(gid), str(plat), pol


def esquema_presupuestos_disponible(conn: psycopg.Connection) -> bool:
    f = conn.execute(
        "SELECT to_regclass('public.presupuesto_lote') IS NOT NULL"
        " AND to_regclass('public.v_presupuesto_lote_estado') IS NOT NULL"
    ).fetchone()
    return bool(f and f[0])


def lock_grupo_presupuesto(conn: psycopg.Connection, grupo_id: int) -> None:
    q = "SELECT pg_advisory_xact_lock(hashtextextended('presupuesto:' || %s::text, 0))"
    conn.execute(q, (int(grupo_id),))


def lock_autorizacion_total(conn: psycopg.Connection, autorizacion_total_id: int) -> None:
    q = "SELECT pg_advisory_xact_lock(hashtextextended('presupuesto_auth:' || %s::text, 0))"
    conn.execute(q, (int(autorizacion_total_id),))


_SQL_GRUPO_AS_OF = (
    "SELECT g.id, g.platform::text, c.id, s.status,"
    " cfg.id, cfg.observed_at, cfg.presupuesto_diario, cfg.presupuesto_moneda::text"
    " FROM campana_grupo g JOIN campana_grupo_rol r ON r.grupo_id = g.id"
    " JOIN ad_entity c ON c.id = r.ad_entity_id"
    " LEFT JOIN ad_entity_state s ON s.ad_entity_id = c.id"
    " LEFT JOIN LATERAL ("
    "   SELECT o.id, o.observed_at, o.presupuesto_diario, o.presupuesto_moneda"
    "   FROM ads_campana_config_observation o"
    "   WHERE o.ad_entity_id = c.id AND o.observed_at <= %s"
    "   ORDER BY o.observed_at DESC, o.id DESC LIMIT 1"
    " ) cfg ON true WHERE g.id = %s ORDER BY c.id"
)
_SQL_HIST_Y_MET = (
    "WITH hist AS ("
    "  SELECT o.ad_entity_id, jsonb_agg(jsonb_build_array("
    "    to_char((o.observed_at AT TIME ZONE 'UTC')::date, 'YYYY-MM-DD'),"
    "    o.presupuesto_diario::text) ORDER BY o.observed_at ASC, o.id ASC) AS items"
    "  FROM ads_campana_config_observation o"
    "  WHERE o.ad_entity_id = ANY(%s::bigint[]) AND o.observed_at <= %s GROUP BY o.ad_entity_id"
    "), met_ult AS ("
    "  SELECT u.cid AS ad_entity_id, m.metric_date, m.metric_currency::text AS mon,"
    "         m.cost, m.ad_revenue, m.orders, m.observed_at"
    "  FROM unnest(%s::bigint[]) AS u(cid) JOIN LATERAL ("
    "    SELECT DISTINCT ON (o.metric_date)"
    "      o.metric_date, o.metric_currency, o.cost, o.ad_revenue, o.orders, o.observed_at"
    "    FROM ads_metric_observation o"
    "    WHERE o.ad_entity_id = u.cid AND o.metric_date BETWEEN %s AND %s AND o.observed_at <= %s"
    "    ORDER BY o.metric_date, o.observed_at DESC"
    "  ) m ON true"
    "), met_agg AS ("
    "  SELECT ad_entity_id, jsonb_agg(jsonb_build_object("
    "    'd', to_char(metric_date, 'YYYY-MM-DD'), 'm', mon, 'c', cost::text,"
    "    'r', ad_revenue::text, 'o', orders,"
    "    't', to_char(observed_at AT TIME ZONE 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS.US\"+00:00\"')"
    "  ) ORDER BY metric_date ASC) AS items FROM met_ult GROUP BY ad_entity_id"
    ") SELECT u.cid, COALESCE(h.items, '[]'::jsonb), COALESCE(m.items, '[]'::jsonb)"
    " FROM unnest(%s::bigint[]) AS u(cid)"
    " LEFT JOIN hist h ON h.ad_entity_id = u.cid"
    " LEFT JOIN met_agg m ON m.ad_entity_id = u.cid ORDER BY u.cid"
)
_SQL_GOALS = (
    "SELECT scope, ad_entity_id, platform::text, target_acos_pct, enabled, mode"
    " FROM ads_optimizer_goal"
    " WHERE (scope = 'platform' AND platform = %s::platform) OR ad_entity_id = ANY(%s::bigint[])"
)
_SQL_INS_LOTE = (
    "INSERT INTO presupuesto_lote (huella, cycle_id, config_version_id, grupo_id, platform,"
    " moneda, tipo, modo_origen, evidencia_sha256, total_antes, total_despues,"
    " autorizacion_total_id)"
    " VALUES (%s, %s, %s, %s, %s::platform, %s::currency, %s, %s, %s, %s, %s, %s) RETURNING id"
)
_SQL_INS_DEC = (
    "INSERT INTO decision (cycle_id, ad_entity_id, kind, decided_at, config_version_id,"
    " data_observed_at, window_start, window_end, old_value, new_value, value_currency,"
    " inputs, presupuesto_lote_id)"
    " VALUES (%s, %s, 'budget', %s, %s, %s, %s, %s, %s, %s, %s::currency, %s, %s)"
)
_SQL_ESTADO_LOTES = (
    "SELECT lote_id, huella, cycle_id, config_version_id, grupo_id, platform::text AS platform,"
    " moneda::text AS moneda, tipo, modo_origen, evidencia_sha256, total_antes, total_despues,"
    " autorizacion_total_id, reversa_de_lote_id, reversa_autorizacion_id, creado_el, estado,"
    " es_terminal, bloquea_grupo, evidencia_consumida, total_decisiones, confirmadas,"
    " con_sin_aplicar, total_intentos, intentos_abiertos"
    " FROM v_presupuesto_lote_estado WHERE platform = %s::platform ORDER BY lote_id DESC"
)


def _util_y_sub(
    dias: Sequence[dt.date],
    gasto_dia: Mapping[dt.date, Decimal | None],
    hist: Sequence[tuple[dt.date, Decimal | None]],
    max_util: Decimal,
) -> tuple[Decimal | None, int | None, int | None]:
    pres = [d for d in dias if d in gasto_dia]
    if not pres or any(gasto_dia[d] is None for d in pres):
        return None, None, None
    ratios, sub = [], 0
    for d in pres:
        p = presupuesto_en_dia(hist, d)
        if p is None or p <= 0:
            return None, None, None
        r = gasto_dia[d] / p  # type: ignore[operator]
        ratios.append(r)
        sub += int(r <= max_util)
    prom = (sum(ratios, Decimal("0")) / Decimal(len(ratios))).quantize(_CUATRO_DEC, ROUND_HALF_EVEN)
    return prom, len(pres), sub


def _resuelve_goals(
    conn: Any, plat: str, cids: list[int], iny: tuple[g.Goal | None, Mapping[int, g.Goal]] | None
) -> tuple[g.Goal | None, Mapping[int, g.Goal]]:
    if iny is not None:
        return iny
    gp: g.Goal | None = None
    pc: dict[int, g.Goal] = {}
    for sc, eid, pr, tgt, en, md in conn.execute(_SQL_GOALS, (plat, cids)).fetchall():
        e_i = None if eid is None else int(eid)
        p_s = None if pr is None else str(pr)
        goal = g.Goal(str(sc), e_i, p_s, tgt, None, None, None, None, None, None, bool(en), str(md))
        if goal.scope == "platform":
            gp = goal
        elif e_i is not None:
            pc[e_i] = goal
    return gp, pc


def _suma_dinero(vals: list[Decimal | None], mon: str) -> Dinero | None:
    if any(x is None for x in vals):
        return None
    return Dinero(redondea_centavos(sum(vals, Decimal("0"))), mon)  # type: ignore[arg-type,misc]


def lee_casos(
    conn: Any,
    *,
    grupo_id: int,
    decided_at: dt.datetime,
    politica: PoliticaPresupuesto,
    settings: Mapping[str, Any] | None = None,
    goals: tuple[g.Goal | None, Mapping[int, g.Goal]] | None = None,
    target_margen_plataforma: Decimal | None = None,
) -> tuple[CasoPresupuesto, ...]:
    """Lee un grupo sobre TX2 en batch (cero N+1, sin lookahead, evaluado_el >= max_cfg_at)."""
    if decided_at.tzinfo is None or decided_at.utcoffset() is None:
        raise ValueError("decided_at debe ser tz-aware (UTC)")
    dec_utc, gid = decided_at.astimezone(dt.UTC), int(grupo_id)
    filas = conn.execute(_SQL_GRUPO_AS_OF, (dec_utc, gid)).fetchall()
    if not filas or str(filas[0][1]) not in PLATAFORMAS_MONEDA:
        return ()

    plat = str(filas[0][1])
    mon_esp = PLATAFORMAS_MONEDA[plat]
    cids = [int(f[2]) for f in filas]
    hasta = dec_utc.date() - dt.timedelta(days=p_mod.DIAS_MADUREZ)
    desde = hasta - dt.timedelta(days=DIAS_VENTANA_MADURA - 1)
    hist_cid: dict[int, list[tuple[dt.date, Decimal | None]]] = {}
    met_cid: dict[int, list[dict[str, Any]]] = {}
    dias_ing: set[dt.date] = set()
    params_hm = (cids, dec_utc, cids, desde, hasta, dec_utc, cids)
    for cid_r, h_it, m_it in conn.execute(_SQL_HIST_Y_MET, params_hm).fetchall():
        ci = int(cid_r)
        hist_cid[ci] = [
            (dt.date.fromisoformat(d), None if p is None else Decimal(p)) for d, p in (h_it or ())
        ]
        lm = list(m_it or ())
        met_cid[ci] = lm
        dias_ing.update(dt.date.fromisoformat(it["d"]) for it in lm)

    cfg_s = dict(settings) if settings is not None else {}
    g_plat, g_camp = _resuelve_goals(conn, plat, cids, goals)
    dias_ord = sorted(dias_ing)
    ult_n, ult_top = dias_ord[-politica.ventana_utilizacion_dias :], dias_ord[-7:]
    max_cfg = max((f[5].astimezone(dt.UTC) for f in filas if f[5] is not None), default=None)
    eval_el = dec_utc if max_cfg is None or max_cfg <= dec_utc else max_cfg

    casos: list[CasoPresupuesto] = []
    for _g, _p, cid_r, est_r, cfg_r, cfg_obs, pres_r, mon_r in filas:
        cid = int(cid_r)
        cfg_id = None if cfg_r is None else int(cfg_r)
        cfg_at = None if cfg_obs is None else cfg_obs.astimezone(dt.UTC)
        mon_c = None if mon_r is None else str(mon_r)
        pres = Dinero(redondea_centavos(pres_r), mon_c) if pres_r and pres_r > 0 and mon_c else None  # type: ignore[arg-type]
        rev = revision_config_campana(cfg_id, pres.valor, pres.moneda) if cfg_id and pres else None
        est = str(est_r) if est_r is not None else "DESCONOCIDO"
        base = CampanaBase(cid, gid, plat, pres, cfg_id, cfg_at, rev, est, p_mod.DUENO_AUTO05)  # type: ignore[arg-type]
        lm = met_cid.get(cid, [])
        if not lm:
            casos.append(CasoPresupuesto(base, None))
            continue
        mons = {str(it["m"]) for it in lm if it.get("m") is not None}
        mon_ev = next(iter(mons)) if len(mons) == 1 else mon_esp
        obs_max = max(dt.datetime.fromisoformat(it["t"]).astimezone(dt.UTC) for it in lm)
        g_tot = _suma_dinero([None if it["c"] is None else Decimal(it["c"]) for it in lm], mon_ev)
        v_tot = _suma_dinero([None if it["r"] is None else Decimal(it["r"]) for it in lm], mon_ev)
        ps = [None if it["o"] is None else int(it["o"]) for it in lm]
        p_tot = sum(ps) if all(x is not None for x in ps) else None
        acos_ok = g_tot is not None and v_tot is not None and v_tot.valor > 0
        acos_p = (
            (g_tot.valor / v_tot.valor).quantize(_CUATRO_DEC, ROUND_HALF_EVEN) if acos_ok else None
        )
        tgt_pct, _ = g.meta_acos(
            g.resuelve_goal(g_camp.get(cid), g_plat),
            g.target_desde_settings(cfg_s, plat),
            margen=target_margen_plataforma,
        )
        tgt_p = (
            (tgt_pct / _CIEN).quantize(_CUATRO_DEC, ROUND_HALF_EVEN)
            if tgt_pct and tgt_pct > 0
            else None
        )
        g_dia = {
            dt.date.fromisoformat(it["d"]): (None if it["c"] is None else Decimal(it["c"]))
            for it in lm
        }
        hist = hist_cid.get(cid, [])
        hay_t = bool(ult_top and any(d in g_dia for d in ult_top))
        d_top = cuenta_dias_topados(ult_top, g_dia, hist, politica.topada) if hay_t else None
        util, v_u, d_sub = _util_y_sub(ult_n, g_dia, hist, politica.max_utilizacion_donante)
        canon = f"g{gid}:c{cid}:{desde.isoformat()}:{hasta.isoformat()}"
        ev_a = (cid, mon_ev, desde, hasta, obs_max, eval_el, d_top, util)
        ev_b = (g_tot, v_tot, p_tot, acos_p, tgt_p, v_u, d_sub, canon)
        casos.append(CasoPresupuesto(base, EvidenciaMadura(*(ev_a + ev_b))))  # type: ignore[arg-type]
    return tuple(casos)


def lote_abierto(conn: psycopg.Connection, grupo_id: int, moneda: str) -> bool:
    q = (
        "SELECT 1 FROM v_presupuesto_lote_estado"
        " WHERE grupo_id = %s AND moneda = %s::currency AND bloquea_grupo IS TRUE LIMIT 1"
    )
    return conn.execute(q, (int(grupo_id), moneda)).fetchone() is not None


def evidencia_consumida(
    conn: psycopg.Connection, grupo_id: int, moneda: str, evidencia_sha256: str
) -> bool:
    q = (
        "SELECT 1 FROM presupuesto_lote l JOIN decision d ON d.presupuesto_lote_id = l.id"
        " JOIN apply_attempt a ON a.decision_id = d.id"
        " WHERE l.grupo_id = %s AND l.moneda = %s::currency"
        " AND l.evidencia_sha256 = %s AND l.modo_origen = 'live' LIMIT 1"
    )
    return conn.execute(q, (int(grupo_id), moneda, evidencia_sha256)).fetchone() is not None


def estado_lotes(conn: psycopg.Connection, *, plataforma: str) -> tuple[LoteEstado, ...]:
    if not esquema_presupuestos_disponible(conn):
        return ()
    with conn.cursor(row_factory=dict_row) as cur:
        rows = cur.execute(_SQL_ESTADO_LOTES, (plataforma,)).fetchall()
    res: list[LoteEstado] = []
    for r in rows:
        mon = r["moneda"]
        r["total_antes"] = Dinero(redondea_centavos(r["total_antes"]), mon)
        r["total_despues"] = Dinero(redondea_centavos(r["total_despues"]), mon)
        res.append(LoteEstado(**r))
    return tuple(res)


def _settings_vigentes_db(conn: psycopg.Connection) -> dict[str, Any]:
    f = conn.execute("SELECT settings FROM config_version ORDER BY id DESC LIMIT 1").fetchone()
    return dict(f[0]) if f is not None and isinstance(f[0], Mapping) else {}


def _exige_lote(cond: bool, motivo: str) -> None:
    if not cond:
        raise LoteBloqueadoError(motivo)


def _exige_auth(cond: bool, motivo: str) -> None:
    if not cond:
        raise AutorizacionTotalError(motivo)


def _inputs_budget(
    tipo: str, modo: str, gid: int, rol: str, cfg_id: int, rev: str, ev: str, hue: str, **ex: Any
) -> Jsonb:
    return Jsonb(
        {
            "motor": "presupuesto",
            "politica": p_mod.VERSION_POLITICA,
            "tipo_lote": tipo,
            "modo_origen": modo,
            "grupo_id": gid,
            "rol": rol,
            "config_observation_id": cfg_id,
            "revision_base": rev,
            "evidencia_sha256": ev,
            "lote_huella": hue,
            **ex,
        }
    )


def _inserta_lote(
    conn: psycopg.Connection,
    meta: tuple[Any, ...],
    tipo: str,
    t_a: Decimal,
    t_d: Decimal,
    filas_dec: Sequence[tuple[Any, ...]],
) -> int:
    lid = int(conn.execute(_SQL_INS_LOTE, meta).fetchone()[0])
    conn.cursor().executemany(_SQL_INS_DEC, [(*f, lid) for f in filas_dec])
    q = (
        "SELECT COALESCE(SUM(new_value - old_value), 0), count(*)"
        " FROM decision WHERE presupuesto_lote_id = %s AND kind = 'budget'"
    )
    suma, cnt = conn.execute(q, (lid,)).fetchone()
    if int(cnt) != len(filas_dec) or Decimal(suma) != (t_d - t_a):
        raise ValueError(f"lote {lid}: inconsistencia SQL deltas={suma} n={cnt}")
    if tipo == "redistribucion" and Decimal(suma) != Decimal("0"):
        raise ValueError(f"lote {lid}: suma deltas redistribucion != 0 ({suma})")
    return lid


def guarda_lote(
    conn: psycopg.Connection,
    *,
    cycle_id: int,
    config_version_id: int,
    lote: LotePresupuesto,
    decided_at: dt.datetime | None = None,
) -> int:
    """Persiste un lote y sus decisiones bajo `presupuesto:<grupo_id>` (idempotente por huella)."""
    gid = int(lote.grupo_id)
    lock_grupo_presupuesto(conn, gid)
    ex = conn.execute(
        "SELECT id FROM presupuesto_lote WHERE huella = %s", (lote.huella,)
    ).fetchone()
    if ex is not None:
        return int(ex[0])

    mv = modo_efectivo_presupuesto(_settings_vigentes_db(conn), lote.plataforma, gid)
    _exige_lote(lote.modo_origen != "live" or mv == "live", "modo_no_live")
    _exige_lote(lote.modo_origen != "shadow" or mv != "off", "off_sin_lote")
    _exige_lote(not lote_abierto(conn, gid, lote.moneda), "lote_abierto_requiere_reconciliacion")
    _exige_lote(
        not evidencia_consumida(conn, gid, lote.moneda, lote.evidencia_sha256),
        "evidencia_ya_consumida",
    )

    marca = (
        decided_at.astimezone(dt.UTC)
        if decided_at
        else max(lote.data_observed_at, dt.datetime.now(dt.UTC))
    )
    decs = []
    for c in lote.cambios:
        inp = _inputs_budget(
            lote.tipo,
            lote.modo_origen,
            gid,
            c.rol,
            c.config_observation_id,
            c.revision_base,
            lote.evidencia_sha256,
            lote.huella,
        )
        t1 = (cycle_id, int(c.campana_id), marca, config_version_id, c.data_observed_at)
        t2 = (c.window_start, c.window_end, c.antes.valor, c.despues.valor, c.antes.moneda, inp)
        decs.append(t1 + t2)
    ta, td = lote.total_antes.valor, lote.total_despues.valor
    p1 = (lote.huella, cycle_id, config_version_id, gid, lote.plataforma, lote.moneda)
    p2 = (lote.tipo, lote.modo_origen, lote.evidencia_sha256, ta, td, lote.autorizacion_total_id)
    return _inserta_lote(conn, p1 + p2, lote.tipo, ta, td, decs)


def _parse_destinos_rev(d_raw: object, r_raw: object) -> tuple[dict[int, Decimal], dict[int, str]]:
    _exige_auth(
        isinstance(d_raw, Mapping) and isinstance(r_raw, Mapping), "destinos_o_revisiones_invalidos"
    )
    assert isinstance(d_raw, Mapping) and isinstance(r_raw, Mapping)
    dest: dict[int, Decimal] = {}
    for k, v in d_raw.items():
        _exige_auth(type(v) is str, "destino_no_string")
        try:
            dec = Decimal(v)
        except InvalidOperation as exc:
            raise AutorizacionTotalError("destino_invalido") from exc
        ok = dec.is_finite() and dec > 0 and dec == dec.quantize(CENTAVO, ROUND_HALF_EVEN)
        _exige_auth(ok, "destino_invalido")
        dest[int(k)] = dec
    return dest, {int(k): str(v) for k, v in r_raw.items()}


def _valida_cambios_auth(
    act: list[tuple[Any, ...]],
    dest_i: dict[int, Decimal],
    rev_i: dict[int, str],
    mon: str,
    politica: PoliticaPresupuesto,
) -> tuple[list[tuple[int, Decimal, Decimal, int, str]], Decimal, dt.datetime]:
    cambios: list[tuple[int, Decimal, Decimal, int, str]] = []
    tot_a, obs_min = Decimal("0.00"), None
    for _g, _p, cid_r, _s, cfg_r, cfg_obs, pres_r, mon_r in act:
        cid = int(cid_r)
        ok_b = cfg_r is not None and cfg_obs is not None and pres_r is not None and mon_r == mon
        _exige_auth(ok_b, "base_invalida")
        antes = redondea_centavos(Decimal(pres_r))
        rev_act = revision_config_campana(int(cfg_r), antes, mon)
        _exige_auth(rev_i[cid] == rev_act, "revision_desactualizada")
        dest, lim = dest_i[cid], politica.piso_y_techo_por_campana.get(cid)
        _exige_auth(
            lim is not None and lim[0].moneda == mon and lim[0].valor <= dest <= lim[1].valor,
            "destino_fuera_de_limites",
        )
        tot_a += antes
        ou = cfg_obs.astimezone(dt.UTC)
        obs_min = ou if obs_min is None or ou < obs_min else obs_min
        if dest != antes:
            cambios.append((cid, antes, dest, int(cfg_r), rev_act))
    _exige_auth(bool(cambios), "sin_cambios")
    assert obs_min is not None
    cambios.sort(key=lambda it: (0 if it[2] < it[1] else 1, it[0]))
    return cambios, tot_a, obs_min


def crea_lote_cambio_total(
    conn: psycopg.Connection,
    *,
    autorizacion_total_id: int,
    cycle_id: int,
    config_version_id: int,
    politica: PoliticaPresupuesto,
    decided_at: dt.datetime,
) -> int:
    """Crea un unico lote `cambio_total` live; orden fijo de locks (grupo -> autorizacion)."""
    if decided_at.tzinfo is None or decided_at.utcoffset() is None:
        raise ValueError("decided_at debe ser tz-aware (UTC)")
    dec_utc, auth_id = decided_at.astimezone(dt.UTC), int(autorizacion_total_id)
    q_auth = (
        "SELECT grupo_id, platform::text, moneda::text, total_nuevo, destinos, revisiones,"
        " vence_el, actor FROM presupuesto_autorizacion_total WHERE id = %s"
    )
    fila = conn.execute(q_auth, (auth_id,)).fetchone()
    _exige_auth(fila is not None, "autorizacion_inexistente")
    assert fila is not None
    gid, plat, mon = int(fila[0]), str(fila[1]), str(fila[2])
    tot_n = redondea_centavos(Decimal(fila[3]))
    dest_r, rev_r, vence_el, actor = fila[4], fila[5], fila[6], str(fila[7])

    lock_grupo_presupuesto(conn, gid)
    lock_autorizacion_total(conn, auth_id)

    q_uso = (
        "SELECT 1 FROM presupuesto_lote"
        " WHERE autorizacion_total_id = %s AND modo_origen = 'live' LIMIT 1"
    )
    _exige_auth(conn.execute(q_uso, (auth_id,)).fetchone() is None, "autorizacion_ya_usada")
    _exige_auth(
        modo_efectivo_presupuesto(_settings_vigentes_db(conn), plat, gid) == "live", "modo_no_live"
    )
    _exige_auth(not lote_abierto(conn, gid, mon), "lote_abierto_requiere_reconciliacion")
    _exige_auth(vence_el.astimezone(dt.UTC) > dec_utc, "autorizacion_vencida")
    mon_ok = mon == PLATAFORMAS_MONEDA.get(plat) and politica.max_total_grupo.moneda == mon
    _exige_auth(mon_ok, "moneda_inconsistente")
    _exige_auth(tot_n <= politica.max_total_grupo.valor, "total_sobre_limite")

    act = [
        f
        for f in conn.execute(_SQL_GRUPO_AS_OF, (dec_utc, gid)).fetchall()
        if f[3] == p_mod.ESTADO_ACTIVA
    ]
    _exige_auth(bool(act), "grupo_vacio")
    dest_i, rev_i = _parse_destinos_rev(dest_r, rev_r)
    cubre = set(dest_i) == {int(f[2]) for f in act} and set(rev_i) == set(dest_i)
    _exige_auth(cubre, "destinos_o_revisiones_no_cubren_activas")
    _exige_auth(sum(dest_i.values(), Decimal("0.00")) == tot_n, "suma_destinos_distinta_al_total")

    cambios, tot_a, obs_min = _valida_cambios_auth(act, dest_i, rev_i, mon, politica)
    ev_txt = f"cambio_total|{auth_id}|{gid}|{plat}|{mon}|{tot_n:.2f}\n" + "".join(
        f"{c}|{a:.2f}|{d:.2f}|{r}\n" for c, a, d, _o, r in cambios
    )
    ev_sha = hashlib.sha256(ev_txt.encode()).hexdigest()
    _exige_auth(not evidencia_consumida(conn, gid, mon, ev_sha), "evidencia_ya_consumida")
    huella = hashlib.sha256(f"live|{ev_txt}".encode()).hexdigest()
    wd = dec_utc.date()
    decs = []
    for cid, antes, dest, cfg_i, rev_act in cambios:
        rol = "donante" if dest < antes else "receptora"
        inp = _inputs_budget(
            "cambio_total",
            "live",
            gid,
            rol,
            cfg_i,
            rev_act,
            ev_sha,
            huella,
            autorizacion_total_id=auth_id,
            actor_autorizacion=actor,
        )
        decs.append(
            (cycle_id, cid, dec_utc, config_version_id, obs_min, wd, wd, antes, dest, mon, inp)
        )
    p1 = (huella, cycle_id, config_version_id, gid, plat, mon)
    p2 = ("cambio_total", "live", ev_sha, tot_a, tot_n, auth_id)
    return _inserta_lote(conn, p1 + p2, "cambio_total", tot_a, tot_n, decs)


def guarda_evaluaciones(
    conn: psycopg.Connection,
    *,
    cycle_id: int,
    config_version_id: int,
    evaluaciones: Sequence[EvaluacionPresupuesto],
) -> None:
    if not evaluaciones:
        return
    sql = (
        "INSERT INTO presupuesto_evaluacion (cycle_id, config_version_id, grupo_id, campana_id,"
        " platform, moneda, modo, motivo, evidencia_sha256, data_observed_at, window_start,"
        " window_end, lote_id, detalle)"
        " VALUES (%s, %s, %s, %s, %s::platform, %s::currency, %s, %s, %s, %s, %s, %s, %s, %s)"
        " ON CONFLICT (cycle_id, grupo_id, COALESCE(campana_id, 0)) DO NOTHING"
    )
    filas = [
        (cycle_id, config_version_id, *astuple(e)[:-1], Jsonb(dict(e.detalle) if e.detalle else {}))
        for e in evaluaciones
    ]
    conn.cursor().executemany(sql, filas)


def lee_evaluaciones_ciclo(
    conn: psycopg.Connection, *, grupo_id: int, cycle_id: int | None = None
) -> tuple[EvaluacionPresupuesto, ...]:
    base = (
        "SELECT grupo_id, campana_id, platform::text AS platform, moneda::text AS moneda, modo,"
        " motivo, evidencia_sha256, data_observed_at, window_start, window_end, lote_id, detalle"
        " FROM presupuesto_evaluacion WHERE grupo_id = %s"
    )
    sql = base + (
        " AND cycle_id = %s ORDER BY id" if cycle_id is not None else " ORDER BY id DESC LIMIT 100"
    )
    params = (int(grupo_id), int(cycle_id)) if cycle_id is not None else (int(grupo_id),)
    with conn.cursor(row_factory=dict_row) as cur:
        rows = cur.execute(sql, params).fetchall()
    return tuple(EvaluacionPresupuesto(**r) for r in rows)


def registra_intento_presupuesto(
    conn: psycopg.Connection,
    *,
    decision_id: int,
    grupo_id: int,
    request_payload: Mapping[str, Any],
    tipo: str = "normal",
) -> int:
    lock_grupo_presupuesto(conn, grupo_id)
    sig = conn.execute(
        "SELECT COALESCE(MAX(seq), 0) + 1 FROM apply_attempt WHERE decision_id = %s",
        (int(decision_id),),
    ).fetchone()[0]
    q = (
        "INSERT INTO apply_attempt (decision_id, seq, tipo, request_payload, quota_cobrada)"
        " VALUES (%s, %s, %s, %s, false) RETURNING id"
    )
    return int(
        conn.execute(
            q, (int(decision_id), int(sig), tipo, Jsonb(dict(request_payload)))
        ).fetchone()[0]
    )


_RES_MAP = {
    AccionCambio.SELLAR_APLICADO: "ok",
    AccionCambio.CONTAR_INTENTO: "ok:no_aplicado",
    AccionCambio.SELLAR_TERMINAL: "fallo:cambio_externo",
}
_SQL_UPD_ATT = (
    "UPDATE apply_attempt SET ack = COALESCE(ack, %s), resultado = %s,"
    " finished_at = now() WHERE id = %s AND finished_at IS NULL"
)
_SQL_INS_APP = (
    "INSERT INTO decision_application (decision_id, confirmed_at, verify_ok, platform_ack)"
    " VALUES (%s, now(), true, %s) ON CONFLICT (decision_id) DO UPDATE SET"
    " confirmed_at = EXCLUDED.confirmed_at, verify_ok = true,"
    " platform_ack = EXCLUDED.platform_ack, error = NULL"
)


def evento_desde_lectura_presupuesto(
    presupuesto_vivo: Decimal | None, *, antes: Decimal, destino: Decimal
) -> EventoCambio:
    if presupuesto_vivo is None:
        return EventoCambio.ERROR_5XX_O_RED
    vivo = redondea_centavos(presupuesto_vivo)
    if vivo == redondea_centavos(destino):
        return EventoCambio.OK_CONFIRMADO
    if vivo == redondea_centavos(antes):
        return EventoCambio.NO_APLICADO_EN_AMAZON
    return EventoCambio.CAMBIO_MANUAL_DUENO


def reconcilia_intento_presupuesto(
    conn: psycopg.Connection,
    *,
    decision_id: int,
    attempt_id: int,
    presupuesto_vivo: Decimal | None,
    antes: Decimal,
    destino: Decimal,
    cycle_id_ejecutor: int,
    ack: Mapping[str, Any] | None = None,
) -> Transicion:
    """Aplica la transicion de `apply_estados.decidir` sobre un intento abierto."""
    ev = evento_desde_lectura_presupuesto(presupuesto_vivo, antes=antes, destino=destino)
    tr = decidir(EstadoCambio.INCIERTO, ev)
    vivo_s = None if presupuesto_vivo is None else str(presupuesto_vivo)
    ev_ack = dict(ack) if ack is not None else {"presupuesto_vivo": vivo_s}
    if tr.accion in _RES_MAP:
        conn.execute(_SQL_UPD_ATT, (Jsonb(ev_ack), _RES_MAP[tr.accion], int(attempt_id)))
    if tr.accion == AccionCambio.SELLAR_APLICADO:
        conn.execute(_SQL_INS_APP, (int(decision_id), Jsonb(ev_ack)))
    elif tr.accion == AccionCambio.SELLAR_TERMINAL:
        mot = apply_cuota.MOTIVO_CAMBIO_EXTERNO
        apply_cuota.registra_sin_aplicar(
            conn, int(decision_id), int(cycle_id_ejecutor), mot, detalle=ev_ack
        )
    return tr


def __getattr__(nombre: str) -> Any:
    if nombre in {
        "lee_propuestas_presupuesto",
        "plan_presupuesto_lote",
        "registra_autorizacion_total",
        "resumen_notas_presupuesto",
    }:
        from app import presupuesto_ui

        return getattr(presupuesto_ui, nombre)
    raise AttributeError(f"module {__name__!r} has no attribute {nombre!r}")
