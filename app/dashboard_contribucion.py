"""Lectura de contribucion antes de comisiones por campana (ORBIT 06 · 1.4).

Rollup en la capa de lectura (D2): SUM de hijas keyword|product_target desde
v_contribucion_entidad; motivo dominante desde v_contribucion_cobertura.
Consumido por app/api_dashboard.py y app/ui.py (un camino, regla 2).
"""

from __future__ import annotations

import copy
import threading
import time
from decimal import ROUND_FLOOR, Decimal

from app.api import ConexionLectura
from app.api_common import _dec_str
from app.etiquetas import ETIQUETA_CONTRIBUCION, etiqueta
from app.optimizer.bid import PLATAFORMAS_MONEDA

# Una sola pasada, ambas plataformas. Filtrar por plataforma aqui re-evaluaba
# las vistas 4 veces (ent + cob, que JOINea entidad, x MX + US). Medido
# 2026-09-01: ~87s la pagina en fixture tipo-prod; una pasada ~43s.
# Las vistas se materializan UNA vez (0007 las dejo en ~2.5s CON Hash Join).
# Sin MATERIALIZED el planner las inlinea, misestima rows=1 y cae en Nested
# Loop: >240s medido en prod (2026-09-01).
# hijos sale de ent U cob (grano entidad). JOIN a v_metric_mature dejaba
# grano (leaf, dia) y el rollup SUMaba x dias (~x65-90 en prod).
_SQL_CONTRIBUCION_CAMPANAS = """
WITH ventana AS (
    SELECT ((now() AT TIME ZONE 'UTC')::date - 15 - 89) AS d_from,
           ((now() AT TIME ZONE 'UTC')::date - 15)      AS d_to
),
ent AS MATERIALIZED (
    SELECT v.ad_entity_id,
           v.contrib_sin_halo,
           v.contrib_con_halo,
           v.metric_currency::text AS metric_currency,
           v.metric_date_from,
           v.metric_date_to,
           v.fx_source::text AS fx_source,
           v.precio_min_multilisting,
           v.platform::text AS platform,
           v.cost_sum
      FROM v_contribucion_entidad v
),
cob AS MATERIALIZED (
    SELECT v.ad_entity_id, v.motivo::text AS motivo, v.platform::text AS platform
      FROM v_contribucion_cobertura v
),
hojas AS (
    SELECT ad_entity_id FROM ent
    UNION
    SELECT ad_entity_id FROM cob
),
hijos AS (
    SELECT cam.id   AS campaign_id,
           cam.name AS campaign_name,
           cam.platform,
           leaf.id  AS ad_entity_id
      FROM hojas h
      JOIN ad_entity leaf ON leaf.id = h.ad_entity_id
       AND leaf.kind IN ('keyword', 'product_target')
      JOIN ad_entity ag ON ag.id = leaf.parent_id AND ag.kind = 'ad_group'
      JOIN ad_entity cam ON cam.id = ag.parent_id AND cam.kind = 'campaign'
),
rollup AS (
    SELECT h.campaign_id,
           SUM(v.contrib_sin_halo) AS contrib_sin,
           SUM(v.contrib_con_halo) AS contrib_con,
           MAX(v.metric_currency) AS metric_currency,
           MIN(v.metric_date_from)    AS metric_date_from,
           MAX(v.metric_date_to)      AS metric_date_to,
           MAX(v.fx_source) FILTER (WHERE v.fx_source IS NOT NULL) AS fx_source,
           BOOL_OR(v.precio_min_multilisting) AS multilisting
      FROM hijos h
      LEFT JOIN ent v ON v.ad_entity_id = h.ad_entity_id
     GROUP BY h.campaign_id
),
cobertura_cnt AS (
    SELECT h.campaign_id, cob.motivo, COUNT(*) AS n
      FROM hijos h
      JOIN cob ON cob.ad_entity_id = h.ad_entity_id
     GROUP BY h.campaign_id, cob.motivo
),
motivo_dom AS (
    SELECT DISTINCT ON (campaign_id) campaign_id, motivo
      FROM cobertura_cnt
     ORDER BY campaign_id, n DESC, motivo
),
campanas AS (
    SELECT DISTINCT ON (h.campaign_id)
           h.campaign_id,
           h.campaign_name,
           h.platform::text AS platform,
           r.contrib_sin,
           r.contrib_con,
           r.metric_currency,
           r.metric_date_from,
           r.metric_date_to,
           r.fx_source,
           m.motivo,
           r.multilisting
      FROM hijos h
      LEFT JOIN rollup r ON r.campaign_id = h.campaign_id
      LEFT JOIN motivo_dom m ON m.campaign_id = h.campaign_id
     ORDER BY h.campaign_id
),
gastos AS (
    SELECT e.platform::text AS platform, SUM(m.cost) AS gasto_total
      FROM v_metric_mature m
      JOIN ad_entity e ON e.id = m.ad_entity_id
      CROSS JOIN ventana v
     WHERE e.kind IN ('keyword', 'product_target')
       AND e.platform IN ('amazon_mx'::platform, 'amazon_us'::platform)
       AND m.metric_date BETWEEN v.d_from AND v.d_to
     GROUP BY 1
),
gasto_cubierto AS (
    SELECT platform, SUM(cost_sum) AS gasto_cubierto
      FROM ent
     GROUP BY platform
),
plataformas AS (
    SELECT * FROM (VALUES ('amazon_mx'), ('amazon_us')) p(platform)
)
SELECT p.platform,
       c.campaign_id,
       c.campaign_name,
       c.contrib_sin,
       c.contrib_con,
       c.metric_currency,
       c.metric_date_from,
       c.metric_date_to,
       c.fx_source,
       c.motivo,
       v.d_from,
       v.d_to,
       c.multilisting,
       g.gasto_total,
       COALESCE(gc.gasto_cubierto, 0) AS gasto_cubierto
  FROM plataformas p
  CROSS JOIN ventana v
  LEFT JOIN campanas c ON c.platform = p.platform
  LEFT JOIN gastos g ON g.platform = p.platform
  LEFT JOIN gasto_cubierto gc ON gc.platform = p.platform
 ORDER BY p.platform, c.campaign_id
"""

_SQL_VENTANA = (
    "SELECT ((now() AT TIME ZONE 'UTC')::date - 15 - 89),"
    "       ((now() AT TIME ZONE 'UTC')::date - 15)"
)


# HTTP no-store obliga un GET nuevo al volver al tab. Sin snapshot cada
# reopen reevalua las vistas (~10s en prod). Si el primer GET sigue vivo
# (el browser aborta, el SQL no) dos Hash Join se pisan. Un calculo a la
# vez + TTL corto: el segundo GET es el mismo payload, no otra query.
_CACHE_TTL_S = 60.0
_cache_lock = threading.Lock()
_cache: tuple[str, float, dict] | None = None


def _dbname(conn: ConexionLectura | None) -> str:
    info = getattr(conn, "info", None)
    if info is None:
        return ""
    return getattr(info, "dbname", "") or ""


def invalidar_cache_contribucion() -> None:
    """Tira el snapshot. Los tests lo llaman para no heredar estado."""
    global _cache
    with _cache_lock:
        _cache = None


def _motivo_contribucion_es(motivo: str | None) -> str | None:
    if motivo is None:
        return None
    return etiqueta(motivo, "motivo_contribucion")


def _fila_contribucion_campana(fila) -> dict:
    contrib_sin = fila[3]
    contrib_con = fila[4]
    return {
        "ad_entity_id": fila[1],
        "nombre": fila[2],
        "plataforma": fila[0],
        "contrib_sin_halo": _dec_str(contrib_sin) if contrib_sin is not None else None,
        "contrib_con_halo": _dec_str(contrib_con) if contrib_con is not None else None,
        "moneda": fila[5] or PLATAFORMAS_MONEDA.get(fila[0]),
        "metric_date_from": fila[6].isoformat() if fila[6] is not None else None,
        "metric_date_to": fila[7].isoformat() if fila[7] is not None else None,
        "fx_source": fila[8],
        "motivo_ausencia": _motivo_contribucion_es(fila[9]),
        # 0008: la campana uso el precio MENOR de algun producto multilisting
        # (bool_or de sus hojas). None (campana sin rango) -> False.
        "precio_min_multilisting": bool(fila[12]),
        "etiqueta": ETIQUETA_CONTRIBUCION,
    }


def _gasto_cubierto(total, cubierto) -> dict:
    t = Decimal(str(total)) if total is not None else None
    c = Decimal(str(cubierto)) if cubierto is not None else Decimal(0)
    if t is None or t <= 0:
        pct, texto = None, "Sin dato"
    elif c >= t:
        pct, texto = 100, "Esta ganancia cubre todo el gasto"
    else:
        pct = int((Decimal(100) * c / t).to_integral_value(rounding=ROUND_FLOOR))
        pct = max(0, min(99, pct))
        texto = f"Esta ganancia cubre {pct} % del gasto"
    return {
        "gasto_total": _dec_str(total),
        "gasto_cubierto": _dec_str(cubierto),
        "gasto_cubierto_pct": pct,
        "gasto_cubierto_texto": texto,
    }


def _ventana_de(conn: ConexionLectura, filas) -> dict:
    if filas:
        return {
            "desde": filas[0][10].isoformat(),
            "hasta": filas[0][11].isoformat(),
        }
    vent = conn.execute(_SQL_VENTANA).fetchone()
    return {"desde": vent[0].isoformat(), "hasta": vent[1].isoformat()}


def _contribucion_todas(conn: ConexionLectura) -> dict:
    """Una consulta: ambas plataformas, vistas evaluadas una vez cada una."""
    with conn.transaction():
        filas = conn.execute(_SQL_CONTRIBUCION_CAMPANAS).fetchall()
    ventana = _ventana_de(conn, filas)
    por_plat: dict[str, list] = {p: [] for p in PLATAFORMAS_MONEDA}
    gastos: dict[str, tuple] = {}
    for fila in filas:
        plataforma = fila[0]
        gastos.setdefault(plataforma, (fila[13], fila[14]))
        if fila[1] is not None:
            por_plat.setdefault(plataforma, []).append(_fila_contribucion_campana(fila))
    return {
        "plataformas": {
            plataforma: {
                "ventana": ventana,
                "filas": por_plat.get(plataforma, []),
                **_gasto_cubierto(*gastos.get(plataforma, (None, None))),
            }
            for plataforma in PLATAFORMAS_MONEDA
        }
    }


def _contribucion_plataforma(conn: ConexionLectura, plataforma: str) -> dict:
    return _contribucion_todas(conn)["plataformas"][plataforma]


def contribucion_campanas(conn: ConexionLectura) -> dict:
    """Payload de /api/dashboard/contribucion y /contribucion (UI).

    Snapshot de proceso + un solo calculo a la vez. El HTML sigue
    no-store (el browser no cachea); el reopen no vuelve a pagar la vista.
    """
    global _cache
    db = _dbname(conn)
    with _cache_lock:
        now = time.monotonic()
        if _cache is not None and _cache[0] == db and now - _cache[1] < _CACHE_TTL_S:
            return copy.deepcopy(_cache[2])
        data = _contribucion_todas(conn)
        _cache = (db, time.monotonic(), data)
        return copy.deepcopy(data)
