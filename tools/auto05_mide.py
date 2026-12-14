"""Medicion de produccion read-only para AUTO-05 (AUTO05-01).

Mide grupos de campanas Amazon Sponsored Products en `campana_grupo_rol`,
calcula cobertura de configuracion y metricas maduras, elige el grupo piloto y
sus limites propuestos, y audita la disponibilidad de fuente intradia para
pacing. Solo lectura (`default_transaction_read_only=on`), sin secretos propios
ni escrituras en base o Amazon.

    python -m tools.auto05_mide --salida docs/evidencia/auto-05/medicion
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Decimal
from pathlib import Path
from typing import Any

from app.db import OrbitDbError, connect
from app.dia_cerrado import ZONAS, dia_local
from app.optimizer import goals as g
from app.optimizer.bid import PLATAFORMAS_MONEDA
from app.optimizer.settings_lectura import TECHOS_HUMANOS_POR_MONEDA
from app.optimizer.temporada_config import CampanaTopada, campana_topada_desde_settings
from app.optimizer.temporada_presupuesto import cuenta_dias_topados, presupuesto_en_dia

PLATAFORMAS_SP = ("amazon_mx", "amazon_us")
DIAS_MADUREZ = 10
DIAS_VENTANA_MADURA = 30
DIAS_VENTANA_UTILIZACION = 7
DIAS_SUBUTILIZACION_MIN = 5
MAX_UTILIZACION_DONANTE = Decimal("0.70")
MIN_PEDIDOS_MADUROS_PILOTO = 5
MAX_ANTIGUEDAD_EVIDENCIA_HORAS = 48
MAX_CAMBIO_PCT_PILOTO = Decimal("0.10")
MAX_CAMBIO_ABS_POR_MONEDA: dict[str, Decimal] = {
    "MXN": Decimal("50.00"),
    "USD": Decimal("5.00"),
}
PISO_MIN_POR_MONEDA: dict[str, Decimal] = {
    "MXN": Decimal("20.00"),
    "USD": Decimal("2.00"),
}
FACTOR_PISO_CAMPANA = Decimal("0.50")
FACTOR_TECHO_CAMPANA = Decimal("1.50")

CENTAVO = Decimal("0.01")
CUATRO_DEC = Decimal("0.0001")
CIEN = Decimal("100")

_SQL_CONFIG_VIGENTE = "SELECT id, settings FROM config_version ORDER BY id DESC LIMIT 1"

_SQL_GRUPOS_CAMPANAS = """
WITH aj AS (
    SELECT a.campana_id,
           count(*) FILTER (WHERE a.confirmado_el IS NOT NULL) AS confirmados,
           count(*) FILTER (WHERE a.confirmado_el IS NULL) AS pendientes
      FROM campana_ajuste a
     WHERE a.clase = 'presupuesto'
     GROUP BY a.campana_id
)
SELECT g.id, g.platform::text, g.tipo_producto, g.nombre_base, g.target_acos_pct,
       r.rol::text, c.id, c.external_id, c.name, s.status,
       v.id, v.presupuesto_diario, v.presupuesto_moneda::text, v.observed_at,
       v.estrategia_puja, v.fuera_de_amazon,
       COALESCE(aj.confirmados, 0), COALESCE(aj.pendientes, 0)
  FROM campana_grupo g
  JOIN campana_grupo_rol r ON r.grupo_id = g.id
  JOIN ad_entity c ON c.id = r.ad_entity_id
  LEFT JOIN ad_entity_state s ON s.ad_entity_id = c.id
  LEFT JOIN v_campana_config_vigente v ON v.ad_entity_id = c.id
  LEFT JOIN aj ON aj.campana_id = c.id
 ORDER BY g.platform, g.id, c.id
"""

_SQL_CONFIGS_HIST = """
SELECT o.ad_entity_id, o.id, o.observed_at, o.presupuesto_diario, o.presupuesto_moneda::text
  FROM ads_campana_config_observation o
 WHERE o.ad_entity_id = ANY(%s::bigint[])
   AND o.observed_at <= %s
 ORDER BY o.ad_entity_id, o.observed_at ASC, o.id ASC
"""

# LATERAL equivale a v_metric_latest pero recorre ads_metric_observation por el
# indice (ad_entity_id, metric_date DESC, observed_at DESC) solo para las
# campanas agrupadas (mismo patron que app/pantalla_dinero.py).
_SQL_METRICAS_30D = """
SELECT u.cid, m.metric_date, m.metric_currency::text, m.cost, m.ad_revenue, m.orders, m.observed_at
  FROM unnest(%s::bigint[]) AS u(cid)
  JOIN LATERAL (
      SELECT DISTINCT ON (o.metric_date)
             o.metric_date, o.metric_currency, o.cost, o.ad_revenue, o.orders, o.observed_at
        FROM ads_metric_observation o
       WHERE o.ad_entity_id = u.cid
         AND o.metric_date BETWEEN %s AND %s
       ORDER BY o.metric_date, o.observed_at DESC
  ) m ON true
 ORDER BY u.cid, m.metric_date
"""

# Consolida config_version, goals, ultimo ciclo live por plataforma y targets de
# sus hojas en un solo viaje SQL para evitar latencia por round-trip.
_SQL_CONTEXTO_METAS = """
WITH cfg AS (
    SELECT id, settings FROM config_version ORDER BY id DESC LIMIT 1
),
gls AS (
    SELECT COALESCE(
        jsonb_agg(
            jsonb_build_object(
                'scope', scope,
                'platform', platform::text,
                'ad_entity_id', ad_entity_id,
                'target_acos_pct', target_acos_pct::text,
                'enabled', enabled,
                'mode', mode
            )
        ),
        '[]'::jsonb
    ) AS items
      FROM ads_optimizer_goal
     WHERE scope = 'platform' OR ad_entity_id = ANY(%s::bigint[])
),
ult_ciclos AS (
    SELECT DISTINCT ON (platform) id, platform::text AS platform, notes
      FROM optimizer_cycle
     WHERE platform = ANY(%s::platform[])
       AND motor = 'ads_optimizer'
       AND mode = 'live'
       AND status IN ('done', 'degraded')
     ORDER BY platform, id DESC
),
ciclos_json AS (
    SELECT COALESCE(
        jsonb_agg(
            jsonb_build_object('id', id, 'platform', platform, 'notes', notes)
        ),
        '[]'::jsonb
    ) AS items
      FROM ult_ciclos
),
hojas_json AS (
    SELECT COALESCE(
        jsonb_agg(
            jsonb_build_object(
                'campana_id', ag.parent_id,
                'target_acos_pct', t.target_acos_pct::text,
                'procedencia', t.procedencia
            )
        ),
        '[]'::jsonb
    ) AS items
      FROM target_acos_ciclo t
      JOIN ult_ciclos uc ON uc.id = t.cycle_id
      JOIN ad_entity k ON k.id = t.ad_entity_id
      JOIN ad_entity ag ON ag.id = k.parent_id AND ag.kind = 'ad_group'
     WHERE ag.parent_id = ANY(%s::bigint[])
       AND t.procedencia IN ('margen_producto', 'margen_familia')
)
SELECT (SELECT id FROM cfg),
       (SELECT settings FROM cfg),
       (SELECT items FROM gls),
       (SELECT items FROM ciclos_json),
       (SELECT items FROM hojas_json)
"""

_SQL_MARGEN_PLATAFORMA = """
SELECT platform::text, ventana_desde, ventana_hasta, margen_neto_pct,
       margen_vigente_pct, cobertura_vigente, dias_con_venta, moneda,
       ledger_fresco_at, venta_total
  FROM v_target_margen_plataforma
"""

_SQL_CAMPANAS_SIN_GRUPO = """
SELECT c.platform::text, count(*)
  FROM ad_entity c
  JOIN ad_entity_state s ON s.ad_entity_id = c.id AND s.status = 'ENABLED'
  LEFT JOIN campana_grupo_rol r ON r.ad_entity_id = c.id
 WHERE c.kind = 'campaign'
   AND c.platform IN ('amazon_mx', 'amazon_us')
   AND r.ad_entity_id IS NULL
 GROUP BY c.platform
 ORDER BY c.platform
"""

# Consolida la auditoria de fuente intradia y escritores en un solo viaje SQL.
_SQL_AUDITORIA_PACING = """
WITH cfg AS (
    SELECT settings FROM config_version ORDER BY id DESC LIMIT 1
),
tabs AS (
    SELECT COALESCE(jsonb_agg(table_name ORDER BY table_name), '[]'::jsonb) AS items
      FROM information_schema.tables
     WHERE table_schema = 'public'
       AND (
           lower(table_name) LIKE '%%ams%%'
           OR lower(table_name) LIKE '%%stream%%'
           OR lower(table_name) LIKE '%%intradia%%'
           OR lower(table_name) LIKE '%%pacing%%'
           OR lower(table_name) LIKE '%%hourly%%'
       )
),
runs AS (
    SELECT COALESCE(
        jsonb_agg(
            jsonb_build_object(
                'source', source,
                'total', total,
                'ok', ok_cnt,
                'min_st', min_st,
                'max_st', max_st,
                'max_fin', max_fin
            ) ORDER BY source
        ),
        '[]'::jsonb
    ) AS items
      FROM (
          SELECT source, count(*) AS total, count(*) FILTER (WHERE ok) AS ok_cnt,
                 min(started_at) AS min_st, max(started_at) AS max_st, max(finished_at) AS max_fin
            FROM ingest_run
           WHERE started_at >= %s
             AND (
                 source LIKE '%%amazon_ads%%'
                 OR source LIKE '%%ams%%'
                 OR source LIKE '%%stream%%'
                 OR source LIKE '%%pacing%%'
             )
           GROUP BY source
      ) r
),
intr AS (
    SELECT COALESCE(
        jsonb_agg(
            jsonb_build_object(
                'platform', plat,
                'mismo_dia_utc', mismo_dia,
                'max_metric_date', max_md,
                'max_observed_at', max_obs,
                'horas_distintas_7d', horas_7d
            ) ORDER BY plat
        ),
        '[]'::jsonb
    ) AS items
      FROM (
          SELECT c.platform::text AS plat,
                 count(*) FILTER (
                     WHERE (m.observed_at AT TIME ZONE 'UTC')::date = m.metric_date
                 ) AS mismo_dia,
                 max(m.metric_date) AS max_md,
                 max(m.observed_at) AS max_obs,
                 count(DISTINCT date_trunc('hour', m.observed_at))
                     FILTER (WHERE m.observed_at >= %s) AS horas_7d
            FROM ads_metric_observation m
            JOIN ad_entity c ON c.id = m.ad_entity_id
           WHERE c.kind = 'campaign'
             AND c.platform IN ('amazon_mx', 'amazon_us')
             AND m.metric_date >= %s
           GROUP BY c.platform
      ) i
),
aj AS (
    SELECT COALESCE(
        jsonb_agg(
            jsonb_build_object(
                'plataforma', platform::text,
                'clase', clase,
                'total', total,
                'confirmados', conf
            ) ORDER BY platform, clase
        ),
        '[]'::jsonb
    ) AS items
      FROM (
          SELECT platform, clase, count(*) AS total,
                 count(*) FILTER (WHERE confirmado_el IS NOT NULL) AS conf
            FROM campana_ajuste
           GROUP BY platform, clase
      ) a
)
SELECT (SELECT settings FROM cfg),
       (SELECT items FROM tabs),
       (SELECT items FROM runs),
       (SELECT items FROM intr),
       (SELECT items FROM aj),
       (SELECT count(*) FROM decision WHERE kind = 'budget'),
       (SELECT count(*) FROM ubicacion_evaluacion)
"""

_SQL_NOW = "SELECT now()"


def q_centavos(valor: Decimal) -> Decimal:
    return valor.quantize(CENTAVO, rounding=ROUND_HALF_EVEN)


def q_ratio(valor: Decimal) -> Decimal:
    return valor.quantize(CUATRO_DEC, rounding=ROUND_HALF_EVEN)


def fin_utc(dia: dt.date) -> dt.datetime:
    return dt.datetime.combine(dia, dt.time.max, tzinfo=dt.UTC)


def _dec_str(valor: Decimal | None) -> str | None:
    return None if valor is None else str(valor)


def _ts_iso(valor: dt.datetime | None) -> str | None:
    return None if valor is None else valor.astimezone(dt.UTC).isoformat()


def _fecha_iso(valor: dt.date | None) -> str | None:
    return None if valor is None else valor.isoformat()


def _dinero_json(valor: Decimal | None, moneda: str | None) -> dict[str, str] | None:
    if valor is None or moneda is None:
        return None
    return {"valor": f"{q_centavos(valor):.2f}", "moneda": moneda}


def conecta_solo_lectura(dsn: str | None = None):
    """Abre conexion PostgreSQL estrictamente READ ONLY usando ORBIT_DSN_READ."""
    dsn_efectivo = os.environ.get("ORBIT_DSN_READ") if dsn is None else dsn
    if not dsn_efectivo:
        raise SystemExit("ORBIT_DSN_READ no esta definido en el entorno")
    conn = connect(dsn_efectivo, options="-c default_transaction_read_only=on")
    conn.autocommit = True
    conn.execute("SET TIME ZONE 'UTC'")
    conn.autocommit = False
    conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
    return conn


@dataclass(frozen=True)
class CampanaMedida:
    campana_id: int
    external_id: str
    nombre: str
    rol: str
    plataforma: str
    estado: str | None
    config_observation_id: int | None
    config_observed_at: dt.datetime | None
    presupuesto_diario: Decimal | None
    moneda: str | None
    estrategia_puja: str | None
    fuera_de_amazon: str | None
    cambios_config_presupuesto: int
    cambios_manuales_presupuesto: int
    cambios_manuales_pendientes: int
    dias_metrica_30d: int
    dias_esperados_30d: int
    dias_con_gasto_valido_30d: int
    dias_medidos_7d: int
    dias_topados_7d: int | None
    dias_topados_30d: int | None
    ventanas_topadas_30d: int | None
    max_dias_topados_7d_30d: int | None
    ultima_ventana_topada_30d: dt.date | None
    dias_subutilizacion_7d: int | None
    dias_subutilizacion_30d: int | None
    utilizacion_7d: Decimal | None
    utilizacion_30d: Decimal | None
    gasto_30d: Decimal | None
    venta_30d: Decimal | None
    pedidos_30d: int | None
    acos_maduro_pct: Decimal | None
    target_vigente_pct: Decimal | None
    target_procedencia: str | None
    target_grupo_congelado_pct: Decimal
    ultima_observacion_metrica: dt.datetime | None

    def como_dict(self) -> dict[str, Any]:
        return {
            "campana_id": self.campana_id,
            "external_id": self.external_id,
            "nombre": self.nombre,
            "rol": self.rol,
            "plataforma": self.plataforma,
            "estado": self.estado,
            "config_observation_id": self.config_observation_id,
            "config_observed_at": _ts_iso(self.config_observed_at),
            "presupuesto_diario": _dinero_json(self.presupuesto_diario, self.moneda),
            "moneda": self.moneda,
            "estrategia_puja": self.estrategia_puja,
            "fuera_de_amazon": self.fuera_de_amazon,
            "cambios_config_presupuesto": self.cambios_config_presupuesto,
            "cambios_manuales_presupuesto": self.cambios_manuales_presupuesto,
            "cambios_manuales_pendientes": self.cambios_manuales_pendientes,
            "dias_metrica_30d": self.dias_metrica_30d,
            "dias_esperados_30d": self.dias_esperados_30d,
            "dias_con_gasto_valido_30d": self.dias_con_gasto_valido_30d,
            "dias_medidos_7d": self.dias_medidos_7d,
            "dias_topados_7d": self.dias_topados_7d,
            "dias_topados_30d": self.dias_topados_30d,
            "ventanas_topadas_30d": self.ventanas_topadas_30d,
            "max_dias_topados_7d_30d": self.max_dias_topados_7d_30d,
            "ultima_ventana_topada_30d": _fecha_iso(self.ultima_ventana_topada_30d),
            "dias_subutilizacion_7d": self.dias_subutilizacion_7d,
            "dias_subutilizacion_30d": self.dias_subutilizacion_30d,
            "utilizacion_7d": _dec_str(self.utilizacion_7d),
            "utilizacion_30d": _dec_str(self.utilizacion_30d),
            "gasto_30d": _dinero_json(self.gasto_30d, self.moneda),
            "venta_30d": _dinero_json(self.venta_30d, self.moneda),
            "pedidos_30d": self.pedidos_30d,
            "acos_maduro_pct": _dec_str(self.acos_maduro_pct),
            "target_vigente_pct": _dec_str(self.target_vigente_pct),
            "target_procedencia": self.target_procedencia,
            "target_grupo_congelado_pct": str(self.target_grupo_congelado_pct),
            "ultima_observacion_metrica": _ts_iso(self.ultima_observacion_metrica),
        }


@dataclass(frozen=True)
class GrupoMedido:
    grupo_id: int
    plataforma: str
    tipo_producto: str
    nombre_base: str
    moneda: str | None
    monedas_observadas: tuple[str, ...]
    total_campanas: int
    campanas_activas: int
    activas_con_config: int
    cobertura_config: Decimal | None
    total_conocido: bool
    presupuesto_total: Decimal | None
    target_grupo_congelado_pct: Decimal
    target_vigente_min_pct: Decimal | None
    target_vigente_max_pct: Decimal | None
    target_procedencias: tuple[str, ...]
    gasto_30d: Decimal | None
    venta_30d: Decimal | None
    pedidos_30d: int | None
    acos_maduro_pct: Decimal | None
    utilizacion_30d_ponderada: Decimal | None
    cambios_manuales_presupuesto: int
    cambios_manuales_pendientes: int
    hasta: dt.date
    ventana_madura_desde: dt.date
    ventana_madura_hasta: dt.date
    topada_pct: Decimal
    topada_dias: int
    campanas: tuple[CampanaMedida, ...]

    def como_dict(self) -> dict[str, Any]:
        return {
            "grupo_id": self.grupo_id,
            "plataforma": self.plataforma,
            "tipo_producto": self.tipo_producto,
            "nombre_base": self.nombre_base,
            "moneda": self.moneda,
            "monedas_observadas": list(self.monedas_observadas),
            "total_campanas": self.total_campanas,
            "campanas_activas": self.campanas_activas,
            "activas_con_config": self.activas_con_config,
            "cobertura_config": _dec_str(self.cobertura_config),
            "total_conocido": self.total_conocido,
            "presupuesto_total": _dinero_json(self.presupuesto_total, self.moneda),
            "target_grupo_congelado_pct": str(self.target_grupo_congelado_pct),
            "target_vigente_min_pct": _dec_str(self.target_vigente_min_pct),
            "target_vigente_max_pct": _dec_str(self.target_vigente_max_pct),
            "target_procedencias": list(self.target_procedencias),
            "gasto_30d": _dinero_json(self.gasto_30d, self.moneda),
            "venta_30d": _dinero_json(self.venta_30d, self.moneda),
            "pedidos_30d": self.pedidos_30d,
            "acos_maduro_pct": _dec_str(self.acos_maduro_pct),
            "utilizacion_30d_ponderada": _dec_str(self.utilizacion_30d_ponderada),
            "cambios_manuales_presupuesto": self.cambios_manuales_presupuesto,
            "cambios_manuales_pendientes": self.cambios_manuales_pendientes,
            "hasta": self.hasta.isoformat(),
            "ventana_madura": {
                "desde": self.ventana_madura_desde.isoformat(),
                "hasta": self.ventana_madura_hasta.isoformat(),
            },
            "topada": {"pct": str(self.topada_pct), "dias": self.topada_dias},
            "campanas": [c.como_dict() for c in self.campanas],
        }


@dataclass(frozen=True)
class PilotoElegido:
    grupo_id: int | None
    plataforma: str | None
    moneda: str | None
    nombre_base: str | None
    estado_seleccion: str
    motivo: str
    hasta: dt.date | None
    ventana_madura_desde: dt.date | None
    ventana_madura_hasta: dt.date | None
    presupuesto_total: Decimal | None
    receptora_candidata: dict[str, Any] | None
    donante_candidata: dict[str, Any] | None
    limites: dict[str, Any] | None
    razones_seleccion: tuple[str, ...]
    descartados: tuple[dict[str, Any], ...]

    def como_dict(self) -> dict[str, Any]:
        return {
            "grupo_id": self.grupo_id,
            "plataforma": self.plataforma,
            "moneda": self.moneda,
            "nombre_base": self.nombre_base,
            "estado_seleccion": self.estado_seleccion,
            "motivo": self.motivo,
            "hasta": _fecha_iso(self.hasta),
            "ventana_madura": (
                None
                if self.ventana_madura_desde is None or self.ventana_madura_hasta is None
                else {
                    "desde": self.ventana_madura_desde.isoformat(),
                    "hasta": self.ventana_madura_hasta.isoformat(),
                }
            ),
            "presupuesto_total": _dinero_json(self.presupuesto_total, self.moneda),
            "receptora_candidata": self.receptora_candidata,
            "donante_candidata": self.donante_candidata,
            "limites": self.limites,
            "razones_seleccion": list(self.razones_seleccion),
            "descartados": list(self.descartados),
            "requiere_aprobacion_david": True,
        }


def _parse_notas_target(notes: Any) -> tuple[Decimal | None, str | None]:
    if not isinstance(notes, str):
        return None, None
    try:
        doc = json.loads(notes)
    except (json.JSONDecodeError, ValueError):
        return None, None
    if not isinstance(doc, dict):
        return None, None
    tgt = doc.get("target")
    if not isinstance(tgt, dict):
        return None, None
    valor = tgt.get("target_aplicado")
    if valor is None:
        return None, None
    return Decimal(str(valor)), tgt.get("procedencia")


def _lee_targets_cascada(
    conn: Any,
    *,
    campanas_por_plat: Mapping[str, list[int]],
    hasta: dt.date,
) -> tuple[dict[str, Any], dict[int, tuple[Decimal | None, str | None]]]:
    """Resuelve settings y target vigente por campana siguiendo la cascada canonica."""
    todos_cids = [cid for cids in campanas_por_plat.values() for cid in cids]
    if not todos_cids:
        return {}, {}
    plats = sorted(campanas_por_plat)
    fila_ctx = conn.execute(_SQL_CONTEXTO_METAS, (todos_cids, plats, todos_cids)).fetchone()
    if fila_ctx is None:
        settings: dict[str, Any] = {}
        goals_raw: list[Mapping[str, Any]] = []
        ciclos_raw: list[Mapping[str, Any]] = []
        hojas_raw: list[Mapping[str, Any]] = []
    else:
        settings = dict(fila_ctx[1]) if isinstance(fila_ctx[1], Mapping) else {}
        goals_raw = list(fila_ctx[2] or ())
        ciclos_raw = list(fila_ctx[3] or ())
        hojas_raw = list(fila_ctx[4] or ())

    goals_plat: dict[str, g.Goal] = {}
    goals_camp: dict[int, g.Goal] = {}
    for item in goals_raw:
        scope = str(item["scope"])
        plat = item.get("platform")
        eid = item.get("ad_entity_id")
        t_raw = item.get("target_acos_pct")
        goal = g.Goal(
            scope=scope,
            ad_entity_id=None if eid is None else int(eid),
            platform=None if plat is None else str(plat),
            target_acos_pct=None if t_raw is None else Decimal(str(t_raw)),
            bid_floor=None,
            bid_ceiling=None,
            bid_currency=None,
            harvest_campaign_id=None,
            harvest_ad_group_id=None,
            harvest_default_bid=None,
            enabled=bool(item.get("enabled", True)),
            mode=str(item.get("mode") or "live"),
        )
        if scope == "platform" and goal.platform is not None:
            goals_plat[goal.platform] = goal
        elif goal.ad_entity_id is not None:
            goals_camp[goal.ad_entity_id] = goal

    ciclo_por_plat = {str(c["platform"]): c for c in ciclos_raw}
    margen_ciclo_plat: dict[str, Decimal | None] = {}
    plataformas_sin_ciclo: set[str] = set()
    for plat in plats:
        c_item = ciclo_por_plat.get(plat)
        if c_item is None:
            plataformas_sin_ciclo.add(plat)
            continue
        tgt_ciclo, proc_ciclo = _parse_notas_target(c_item.get("notes"))
        if proc_ciclo == "margen_plataforma" and tgt_ciclo is not None:
            margen_ciclo_plat[plat] = tgt_ciclo
        else:
            plataformas_sin_ciclo.add(plat)

    por_camp: dict[int, list[tuple[Decimal, str]]] = {}
    for h_item in hojas_raw:
        t_raw = h_item.get("target_acos_pct")
        proc = h_item.get("procedencia")
        if t_raw is not None and proc in ("margen_producto", "margen_familia"):
            por_camp.setdefault(int(h_item["campana_id"]), []).append(
                (Decimal(str(t_raw)), str(proc))
            )
    hoja_por_campana: dict[int, tuple[Decimal | None, str | None]] = {}
    for cid, pares in por_camp.items():
        valores = {v for v, _ in pares}
        procs = {p for _, p in pares}
        if len(valores) == 1 and len(procs) == 1:
            hoja_por_campana[cid] = (next(iter(valores)), next(iter(procs)))

    if plataformas_sin_ciclo:
        for row in conn.execute(_SQL_MARGEN_PLATAFORMA).fetchall():
            plat = str(row[0])
            if plat not in plataformas_sin_ciclo:
                continue
            fraccion = g.fraccion_desde_settings(settings, plat)
            setting_tgt = g.target_desde_settings(settings, plat)
            med = g.MedicionMargen(
                margen_neto_pct=row[4],
                cobertura=row[5],
                dias_con_venta=row[6],
                venta_cubierta=g.importe_cubierto_vigente(row[9], row[5]),
                ledger_fresco_at=row[8],
                moneda=str(row[7]) if row[7] is not None else None,
                ventana_desde=row[1],
                ventana_hasta=row[2],
                margen_historico_pct=row[3],
            )
            res = g.resuelve_target_margen(med, fraccion, hasta, None, setting_tgt)
            if res.motivo is None and res.aplicado is not None:
                margen_ciclo_plat[plat] = res.aplicado

    resultado: dict[int, tuple[Decimal | None, str | None]] = {}
    for plat, cids in campanas_por_plat.items():
        g_plat = goals_plat.get(plat)
        t_margen_plat = margen_ciclo_plat.get(plat)
        for cid in cids:
            hoja_val, hoja_proc = hoja_por_campana.get(cid, (None, None))
            t_prod = hoja_val if hoja_proc == "margen_producto" else None
            t_fam = hoja_val if hoja_proc == "margen_familia" else None
            valor, proc = g.cascada_target_acos_con_procedencia(
                goals_camp.get(cid),
                g_plat,
                settings,
                None,
                plat,
                target_margen=t_margen_plat,
                target_margen_familia=t_fam,
                target_margen_producto=t_prod,
            )
            if valor is not None:
                valor = valor.quantize(CENTAVO, rounding=ROUND_HALF_EVEN)
            resultado[cid] = (valor, proc)
    return settings, resultado


def _cuenta_transiciones_presupuesto(
    historial: Sequence[tuple[dt.date, Decimal | None]],
) -> int:
    valores: list[Decimal] = []
    for _dia, monto in historial:
        if monto is None:
            continue
        if not valores or valores[-1] != monto:
            valores.append(monto)
    return max(0, len(valores) - 1)


def _utilizacion_y_subutilizacion(
    dias: Sequence[dt.date],
    gasto_por_dia: Mapping[dt.date, Decimal | None],
    historial: Sequence[tuple[dt.date, Decimal | None]],
    *,
    max_util_donante: Decimal,
) -> tuple[Decimal | None, int | None]:
    """Calcula utilizacion promedio y dias <= max_util_donante en `dias`.

    Un dia con gasto NULL contamina a None (regla 3). Si ningun dia de `dias`
    tiene fila de metrica observada devuelve (None, None).
    """
    presentes = [d for d in dias if d in gasto_por_dia]
    if not presentes:
        return None, None
    if any(gasto_por_dia[d] is None for d in presentes):
        return None, None
    ratios: list[Decimal] = []
    dias_sub = 0
    for d in presentes:
        presup = presupuesto_en_dia(historial, d)
        if presup is None or presup <= 0:
            return None, None
        gasto = gasto_por_dia[d]
        assert gasto is not None
        ratio = gasto / presup
        ratios.append(ratio)
        if ratio <= max_util_donante:
            dias_sub += 1
    promedio = q_ratio(sum(ratios, Decimal("0")) / Decimal(len(ratios)))
    return promedio, dias_sub


def _ventanas_topadas_en_rango(
    dias_ingesta: Sequence[dt.date],
    gasto_por_dia: Mapping[dt.date, Decimal | None],
    historial: Sequence[tuple[dt.date, Decimal | None]],
    topada: CampanaTopada,
) -> tuple[int | None, int | None, int | None, dt.date | None]:
    """Devuelve (dias_topados_30d, ventanas_7d_topadas, max_topados_7d, ultima_fecha)."""
    presentes = [d for d in dias_ingesta if d in gasto_por_dia]
    if not presentes:
        return None, None, None, None
    if any(gasto_por_dia[d] is None for d in presentes):
        return None, None, None, None
    topados_30d = 0
    for d in presentes:
        presup = presupuesto_en_dia(historial, d)
        if presup is None or presup <= 0:
            return None, None, None, None
        gasto = gasto_por_dia[d]
        assert gasto is not None
        if gasto >= topada.pct * presup:
            topados_30d += 1
    if len(dias_ingesta) < topada.dias:
        return topados_30d, 0, None, None
    if len(dias_ingesta) < DIAS_VENTANA_UTILIZACION:
        ventanas = [dias_ingesta]
    else:
        ventanas = [
            dias_ingesta[i - DIAS_VENTANA_UTILIZACION + 1 : i + 1]
            for i in range(DIAS_VENTANA_UTILIZACION - 1, len(dias_ingesta))
        ]
    conteo_ventanas = 0
    max_top = 0
    ultima: dt.date | None = None
    for w in ventanas:
        c = cuenta_dias_topados(w, gasto_por_dia, historial, topada)
        if c is None:
            return None, None, None, None
        if c > max_top:
            max_top = c
        if c >= topada.dias:
            conteo_ventanas += 1
            ultima = w[-1]
    return topados_30d, conteo_ventanas, max_top, ultima


def _agrega_metricas_campana(
    filas_m: Sequence[tuple[dt.date, str, Any, Any, Any, dt.datetime]],
) -> tuple[Decimal | None, Decimal | None, int | None, Decimal | None]:
    """Agrega gasto, venta, pedidos y ACoS aislando NULL estrictamente por campo."""
    if not filas_m:
        return None, None, None, None
    gasto_30d = (
        q_centavos(sum((m[2] for m in filas_m), Decimal("0")))
        if all(m[2] is not None for m in filas_m)
        else None
    )
    venta_30d = (
        q_centavos(sum((m[3] for m in filas_m), Decimal("0")))
        if all(m[3] is not None for m in filas_m)
        else None
    )
    pedidos_30d = (
        int(sum(m[4] for m in filas_m)) if all(m[4] is not None for m in filas_m) else None
    )
    acos_pct = (
        q_centavos((gasto_30d / venta_30d) * CIEN)
        if gasto_30d is not None and venta_30d is not None and venta_30d > 0
        else None
    )
    return gasto_30d, venta_30d, pedidos_30d, acos_pct


def _mide_campana(
    fila: tuple[Any, ...],
    *,
    plat: str,
    target_congelado: Decimal,
    dias_plat: Sequence[dt.date],
    ultimos_7: Sequence[dt.date],
    topada: CampanaTopada,
    hist_configs: Mapping[int, list[tuple[dt.date, Decimal | None]]],
    ultima_cfg_as_of: Mapping[int, tuple[int, dt.datetime, Decimal | None, str | None]],
    metricas_por_cid: Mapping[int, list[tuple[dt.date, str, Any, Any, Any, dt.datetime]]],
    ajustes_por_cid: Mapping[int, tuple[int, int]],
    targets: Mapping[int, tuple[Decimal | None, str | None]],
) -> CampanaMedida:
    rol = str(fila[5])
    cid = int(fila[6])
    ext_id = str(fila[7])
    nombre = str(fila[8] or "")
    estado = None if fila[9] is None else str(fila[9])
    estrategia = None if fila[14] is None else str(fila[14])
    fuera = None if fila[15] is None else str(fila[15])

    cfg_id = None if fila[10] is None else int(fila[10])
    presup = fila[11]
    mon = None if fila[12] is None else str(fila[12])
    cfg_obs_at = None if fila[13] is None else fila[13].astimezone(dt.UTC)
    if presup is None and cid in ultima_cfg_as_of:
        cfg_id, cfg_obs_at, presup, mon = ultima_cfg_as_of[cid]
    hist_c = hist_configs.get(cid, [])
    if not hist_c and presup is not None and cfg_obs_at is not None:
        hist_c = [(cfg_obs_at.date(), presup)]
    cambios_cfg = _cuenta_transiciones_presupuesto(hist_c)
    manual_ok, manual_pend = ajustes_por_cid.get(cid, (0, 0))

    filas_m = metricas_por_cid.get(cid, [])
    dias_m = len(filas_m)
    gasto_por_dia = {m[0]: m[2] for m in filas_m}
    dias_gasto_valido = sum(1 for m in filas_m if m[2] is not None)
    ultima_obs_m = max((m[5] for m in filas_m), default=None)
    gasto_30d, venta_30d, pedidos_30d, acos_pct = _agrega_metricas_campana(filas_m)

    dias_medidos_7d = len(ultimos_7)
    if presup is not None and presup > 0 and dias_m > 0:
        dias_top_7d = (
            cuenta_dias_topados(ultimos_7, gasto_por_dia, hist_c, topada)
            if dias_medidos_7d >= topada.dias and any(d in gasto_por_dia for d in ultimos_7)
            else None
        )
        dias_top_30d, ventanas_top_30d, max_top_7d_30d, ultima_vent_top = (
            _ventanas_topadas_en_rango(dias_plat, gasto_por_dia, hist_c, topada)
        )
        util_7d, sub_7d = _utilizacion_y_subutilizacion(
            ultimos_7, gasto_por_dia, hist_c, max_util_donante=MAX_UTILIZACION_DONANTE
        )
        util_30d, sub_30d = _utilizacion_y_subutilizacion(
            dias_plat, gasto_por_dia, hist_c, max_util_donante=MAX_UTILIZACION_DONANTE
        )
    else:
        dias_top_7d = dias_top_30d = ventanas_top_30d = max_top_7d_30d = None
        ultima_vent_top = None
        util_7d = util_30d = None
        sub_7d = sub_30d = None

    tgt_pct, tgt_proc = targets.get(cid, (None, None))
    return CampanaMedida(
        campana_id=cid,
        external_id=ext_id,
        nombre=nombre,
        rol=rol,
        plataforma=plat,
        estado=estado,
        config_observation_id=cfg_id,
        config_observed_at=cfg_obs_at,
        presupuesto_diario=None if presup is None else q_centavos(presup),
        moneda=mon,
        estrategia_puja=estrategia,
        fuera_de_amazon=fuera,
        cambios_config_presupuesto=cambios_cfg,
        cambios_manuales_presupuesto=manual_ok,
        cambios_manuales_pendientes=manual_pend,
        dias_metrica_30d=dias_m,
        dias_esperados_30d=DIAS_VENTANA_MADURA,
        dias_con_gasto_valido_30d=dias_gasto_valido,
        dias_medidos_7d=dias_medidos_7d,
        dias_topados_7d=dias_top_7d,
        dias_topados_30d=dias_top_30d,
        ventanas_topadas_30d=ventanas_top_30d,
        max_dias_topados_7d_30d=max_top_7d_30d,
        ultima_ventana_topada_30d=ultima_vent_top,
        dias_subutilizacion_7d=sub_7d,
        dias_subutilizacion_30d=sub_30d,
        utilizacion_7d=util_7d,
        utilizacion_30d=util_30d,
        gasto_30d=gasto_30d,
        venta_30d=venta_30d,
        pedidos_30d=pedidos_30d,
        acos_maduro_pct=acos_pct,
        target_vigente_pct=tgt_pct,
        target_procedencia=tgt_proc,
        target_grupo_congelado_pct=target_congelado,
        ultima_observacion_metrica=ultima_obs_m,
    )


def _agrega_grupo(
    gid: int,
    filas_g: Sequence[tuple[Any, ...]],
    campanas_medidas: Sequence[CampanaMedida],
    *,
    hasta: dt.date,
    desde_30: dt.date,
    topada: CampanaTopada,
) -> GrupoMedido:
    plat = str(filas_g[0][1])
    tipo_producto = str(filas_g[0][2])
    nombre_base = str(filas_g[0][3])
    target_congelado = Decimal(str(filas_g[0][4]))

    activas = [c for c in campanas_medidas if c.estado == "ENABLED"]
    activas_con_cfg = [
        c for c in activas if c.presupuesto_diario is not None and c.presupuesto_diario > 0
    ]
    monedas_obs = tuple(sorted({c.moneda for c in activas_con_cfg if c.moneda is not None}))
    moneda_esperada = PLATAFORMAS_MONEDA.get(plat)
    moneda_unica = (
        monedas_obs[0]
        if len(monedas_obs) == 1 and (moneda_esperada is None or monedas_obs[0] == moneda_esperada)
        else None
    )
    cobertura_cfg = (
        q_ratio(Decimal(len(activas_con_cfg)) / Decimal(len(activas))) if activas else None
    )
    total_conocido = (
        len(activas) > 0
        and len(activas_con_cfg) == len(activas)
        and moneda_unica is not None
        and len(monedas_obs) == 1
    )
    presupuesto_total = (
        q_centavos(
            sum(
                (c.presupuesto_diario for c in activas_con_cfg if c.presupuesto_diario),
                Decimal("0"),
            )
        )
        if total_conocido
        else None
    )

    tgts = [c.target_vigente_pct for c in activas if c.target_vigente_pct is not None]
    procs = tuple(sorted({c.target_procedencia for c in activas if c.target_procedencia}))
    gasto_grp = (
        q_centavos(sum((c.gasto_30d for c in activas if c.gasto_30d is not None), Decimal("0")))
        if activas and all(c.gasto_30d is not None for c in activas)
        else None
    )
    venta_grp = (
        q_centavos(sum((c.venta_30d for c in activas if c.venta_30d is not None), Decimal("0")))
        if activas and all(c.venta_30d is not None for c in activas)
        else None
    )
    pedidos_grp = (
        sum(c.pedidos_30d for c in activas if c.pedidos_30d is not None)
        if activas and all(c.pedidos_30d is not None for c in activas)
        else None
    )
    acos_grp = (
        q_centavos((gasto_grp / venta_grp) * CIEN)
        if gasto_grp is not None and venta_grp is not None and venta_grp > 0
        else None
    )
    util_grp = (
        q_ratio(gasto_grp / (Decimal(DIAS_VENTANA_MADURA) * presupuesto_total))
        if gasto_grp is not None and presupuesto_total is not None and presupuesto_total > 0
        else None
    )
    return GrupoMedido(
        grupo_id=gid,
        plataforma=plat,
        tipo_producto=tipo_producto,
        nombre_base=nombre_base,
        moneda=moneda_unica,
        monedas_observadas=monedas_obs,
        total_campanas=len(campanas_medidas),
        campanas_activas=len(activas),
        activas_con_config=len(activas_con_cfg),
        cobertura_config=cobertura_cfg,
        total_conocido=total_conocido,
        presupuesto_total=presupuesto_total,
        target_grupo_congelado_pct=target_congelado,
        target_vigente_min_pct=min(tgts) if tgts else None,
        target_vigente_max_pct=max(tgts) if tgts else None,
        target_procedencias=procs,
        gasto_30d=gasto_grp,
        venta_30d=venta_grp,
        pedidos_30d=pedidos_grp,
        acos_maduro_pct=acos_grp,
        utilizacion_30d_ponderada=util_grp,
        cambios_manuales_presupuesto=sum(c.cambios_manuales_presupuesto for c in campanas_medidas),
        cambios_manuales_pendientes=sum(c.cambios_manuales_pendientes for c in campanas_medidas),
        hasta=hasta,
        ventana_madura_desde=desde_30,
        ventana_madura_hasta=hasta,
        topada_pct=topada.pct,
        topada_dias=topada.dias,
        campanas=tuple(campanas_medidas),
    )


def mide_grupos(conn: Any, *, hasta: dt.date) -> tuple[GrupoMedido, ...]:
    """Mide todos los grupos de `campana_grupo_rol` en la ventana madura hasta `hasta`."""
    filas_grupos = conn.execute(_SQL_GRUPOS_CAMPANAS).fetchall()
    if not filas_grupos:
        return ()

    desde_30 = hasta - dt.timedelta(days=DIAS_VENTANA_MADURA - 1)
    tope_obs = fin_utc(hasta)

    cids_todos = [int(f[6]) for f in filas_grupos]
    campanas_por_plat: dict[str, list[int]] = {}
    ajustes_por_cid: dict[int, tuple[int, int]] = {}
    for f in filas_grupos:
        cid = int(f[6])
        campanas_por_plat.setdefault(str(f[1]), []).append(cid)
        ajustes_por_cid[cid] = (int(f[16]), int(f[17])) if len(f) >= 18 else (0, 0)

    settings, targets = _lee_targets_cascada(conn, campanas_por_plat=campanas_por_plat, hasta=hasta)
    topada = campana_topada_desde_settings(settings)

    hist_configs: dict[int, list[tuple[dt.date, Decimal | None]]] = {}
    ultima_cfg_as_of: dict[int, tuple[int, dt.datetime, Decimal | None, str | None]] = {}
    for cid, obs_id, obs_at, presup, mon in conn.execute(
        _SQL_CONFIGS_HIST, (cids_todos, tope_obs)
    ).fetchall():
        cid_i = int(cid)
        obs_dt = obs_at.astimezone(dt.UTC)
        hist_configs.setdefault(cid_i, []).append((obs_dt.date(), presup))
        ultima_cfg_as_of[cid_i] = (int(obs_id), obs_dt, presup, mon)

    metricas_por_cid: dict[int, list[tuple[dt.date, str, Any, Any, Any, dt.datetime]]] = {}
    dias_ingesta_por_plat: dict[str, set[dt.date]] = {}
    plat_por_cid = {int(f[6]): str(f[1]) for f in filas_grupos}
    for cid, mdate, mon, cost, rev, orders, obs_at in conn.execute(
        _SQL_METRICAS_30D, (cids_todos, desde_30, hasta)
    ).fetchall():
        cid_i = int(cid)
        metricas_por_cid.setdefault(cid_i, []).append(
            (mdate, str(mon), cost, rev, orders, obs_at.astimezone(dt.UTC))
        )
        dias_ingesta_por_plat.setdefault(plat_por_cid[cid_i], set()).add(mdate)

    agrupado: dict[int, list[tuple[Any, ...]]] = {}
    for f in filas_grupos:
        agrupado.setdefault(int(f[0]), []).append(f)

    salida: list[GrupoMedido] = []
    for gid in sorted(agrupado):
        filas_g = agrupado[gid]
        plat = str(filas_g[0][1])
        target_congelado = Decimal(str(filas_g[0][4]))
        dias_plat = sorted(dias_ingesta_por_plat.get(plat, set()))
        ultimos_7 = dias_plat[-DIAS_VENTANA_UTILIZACION:]
        campanas_medidas = [
            _mide_campana(
                f,
                plat=plat,
                target_congelado=target_congelado,
                dias_plat=dias_plat,
                ultimos_7=ultimos_7,
                topada=topada,
                hist_configs=hist_configs,
                ultima_cfg_as_of=ultima_cfg_as_of,
                metricas_por_cid=metricas_por_cid,
                ajustes_por_cid=ajustes_por_cid,
                targets=targets,
            )
            for f in filas_g
        ]
        salida.append(
            _agrega_grupo(
                gid,
                filas_g,
                campanas_medidas,
                hasta=hasta,
                desde_30=desde_30,
                topada=topada,
            )
        )

    return tuple(sorted(salida, key=lambda g_item: (g_item.plataforma, g_item.grupo_id)))


def _limites_para_grupo(grupo: GrupoMedido) -> dict[str, Any]:
    """Deriva limites concretos y conservadores de PoliticaPresupuesto para un grupo."""
    assert grupo.moneda is not None and grupo.presupuesto_total is not None
    moneda = grupo.moneda
    techo_humano = TECHOS_HUMANOS_POR_MONEDA[moneda].presupuesto_diario
    piso_min = PISO_MIN_POR_MONEDA[moneda]
    max_abs = MAX_CAMBIO_ABS_POR_MONEDA[moneda]
    max_mov_grupo = min(max_abs, q_centavos(grupo.presupuesto_total * MAX_CAMBIO_PCT_PILOTO))
    if max_mov_grupo <= 0:
        max_mov_grupo = max_abs

    piso_y_techo: dict[str, dict[str, Any]] = {}
    for c in grupo.campanas:
        if c.estado != "ENABLED" or c.presupuesto_diario is None:
            continue
        piso = min(
            c.presupuesto_diario,
            max(piso_min, q_centavos(c.presupuesto_diario * FACTOR_PISO_CAMPANA)),
        )
        techo = min(
            techo_humano,
            max(c.presupuesto_diario, q_centavos(c.presupuesto_diario * FACTOR_TECHO_CAMPANA)),
        )
        piso_y_techo[str(c.campana_id)] = {
            "piso": _dinero_json(piso, moneda),
            "techo": _dinero_json(techo, moneda),
        }

    return {
        "topada": {"pct": str(grupo.topada_pct), "dias": grupo.topada_dias},
        "min_pedidos_maduros": MIN_PEDIDOS_MADUROS_PILOTO,
        "max_antiguedad_evidencia_horas": MAX_ANTIGUEDAD_EVIDENCIA_HORAS,
        "ventana_utilizacion_dias": DIAS_VENTANA_UTILIZACION,
        "dias_subutilizacion_min": DIAS_SUBUTILIZACION_MIN,
        "max_utilizacion_donante": str(MAX_UTILIZACION_DONANTE),
        "max_cambio_pct": str(MAX_CAMBIO_PCT_PILOTO),
        "max_cambio_abs_por_moneda": {
            m: _dinero_json(v, m) for m, v in sorted(MAX_CAMBIO_ABS_POR_MONEDA.items())
        },
        "piso_y_techo_por_campana": piso_y_techo,
        "max_movimiento_grupo": _dinero_json(max_mov_grupo, moneda),
        "max_total_grupo": _dinero_json(grupo.presupuesto_total, moneda),
    }


def _capacidad_transferencia(
    receptora: CampanaMedida,
    donante: CampanaMedida,
    limites: Mapping[str, Any],
) -> Decimal:
    assert receptora.presupuesto_diario is not None and donante.presupuesto_diario is not None
    assert receptora.moneda is not None
    pct = Decimal(str(limites["max_cambio_pct"]))
    max_abs = Decimal(str(limites["max_cambio_abs_por_moneda"][receptora.moneda]["valor"]))
    max_grp = Decimal(str(limites["max_movimiento_grupo"]["valor"]))
    lim_rec = limites["piso_y_techo_por_campana"][str(receptora.campana_id)]
    lim_don = limites["piso_y_techo_por_campana"][str(donante.campana_id)]
    techo_rec = Decimal(str(lim_rec["techo"]["valor"]))
    piso_don = Decimal(str(lim_don["piso"]["valor"]))

    subida = min(
        q_centavos(receptora.presupuesto_diario * pct),
        q_centavos(techo_rec - receptora.presupuesto_diario),
        max_abs,
        max_grp,
    )
    bajada = min(
        q_centavos(donante.presupuesto_diario * pct),
        q_centavos(donante.presupuesto_diario - piso_don),
        max_abs,
        max_grp,
    )
    return max(Decimal("0.00"), min(subida, bajada))


def selecciona_piloto(
    grupos: Sequence[GrupoMedido],
    *,
    min_pedidos_maduros: int = MIN_PEDIDOS_MADUROS_PILOTO,
    dias_subutilizacion_min: int = DIAS_SUBUTILIZACION_MIN,
    max_utilizacion_donante: Decimal = MAX_UTILIZACION_DONANTE,
) -> PilotoElegido:
    """Elige un unico grupo piloto medido o devuelve grupo_id=None sin excepcion."""
    candidatos: list[
        tuple[tuple[Any, ...], GrupoMedido, CampanaMedida, CampanaMedida, dict[str, Any], Decimal]
    ] = []
    descartados: list[dict[str, Any]] = []
    hasta_ref = grupos[0].hasta if grupos else None
    desde_ref = grupos[0].ventana_madura_desde if grupos else None

    for grp in grupos:
        if grp.plataforma not in PLATAFORMAS_SP:
            descartados.append(
                {
                    "grupo_id": grp.grupo_id,
                    "plataforma": grp.plataforma,
                    "nombre_base": grp.nombre_base,
                    "motivo": "plataforma_fuera_de_alcance",
                }
            )
            continue
        if not grp.total_conocido or grp.presupuesto_total is None or grp.moneda is None:
            descartados.append(
                {
                    "grupo_id": grp.grupo_id,
                    "plataforma": grp.plataforma,
                    "nombre_base": grp.nombre_base,
                    "motivo": "total_desconocido_o_moneda_inconsistente",
                    "cobertura_config": _dec_str(grp.cobertura_config),
                    "monedas_observadas": list(grp.monedas_observadas),
                }
            )
            continue
        if grp.campanas_activas < 2:
            descartados.append(
                {
                    "grupo_id": grp.grupo_id,
                    "plataforma": grp.plataforma,
                    "nombre_base": grp.nombre_base,
                    "motivo": "menos_de_dos_campanas_activas",
                }
            )
            continue
        if grp.cambios_manuales_pendientes > 0:
            descartados.append(
                {
                    "grupo_id": grp.grupo_id,
                    "plataforma": grp.plataforma,
                    "nombre_base": grp.nombre_base,
                    "motivo": "ajuste_manual_pendiente",
                }
            )
            continue

        activas = [c for c in grp.campanas if c.estado == "ENABLED"]
        receptoras = sorted(
            (
                c
                for c in activas
                if c.ventanas_topadas_30d is not None
                and c.ventanas_topadas_30d >= 1
                and c.pedidos_30d is not None
                and c.pedidos_30d >= min_pedidos_maduros
                and c.acos_maduro_pct is not None
                and c.target_vigente_pct is not None
                and c.acos_maduro_pct <= c.target_vigente_pct
            ),
            key=lambda c: (
                -(c.ventanas_topadas_30d or 0),
                c.acos_maduro_pct,
                -(c.pedidos_30d or 0),
                c.campana_id,
            ),
        )
        if not receptoras:
            max_vent = max((c.ventanas_topadas_30d or 0) for c in activas)
            descartados.append(
                {
                    "grupo_id": grp.grupo_id,
                    "plataforma": grp.plataforma,
                    "nombre_base": grp.nombre_base,
                    "motivo": (
                        "sin_receptora_rentable_con_volumen"
                        if max_vent >= 1
                        else "sin_receptora_topada"
                    ),
                    "max_ventanas_topadas_30d": max_vent,
                }
            )
            continue

        ids_rec = {c.campana_id for c in receptoras}
        donantes = sorted(
            (
                c
                for c in activas
                if c.campana_id not in ids_rec
                and c.dias_subutilizacion_7d is not None
                and c.dias_subutilizacion_7d >= dias_subutilizacion_min
                and c.dias_subutilizacion_30d is not None
                and c.dias_subutilizacion_30d >= dias_subutilizacion_min
                and c.utilizacion_30d is not None
                and c.utilizacion_30d <= max_utilizacion_donante
                and (c.ventanas_topadas_30d is None or c.ventanas_topadas_30d == 0)
            ),
            key=lambda c: (c.utilizacion_30d, c.campana_id),
        )
        if not donantes:
            descartados.append(
                {
                    "grupo_id": grp.grupo_id,
                    "plataforma": grp.plataforma,
                    "nombre_base": grp.nombre_base,
                    "motivo": "sin_donante_subutilizada",
                }
            )
            continue

        limites = _limites_para_grupo(grp)
        receptora = receptoras[0]
        donante = donantes[0]
        capacidad = _capacidad_transferencia(receptora, donante, limites)
        if capacidad <= 0:
            descartados.append(
                {
                    "grupo_id": grp.grupo_id,
                    "plataforma": grp.plataforma,
                    "nombre_base": grp.nombre_base,
                    "motivo": "limites_sin_capacidad",
                }
            )
            continue

        assert receptora.target_vigente_pct is not None and receptora.acos_maduro_pct is not None
        holgura_acos = receptora.target_vigente_pct - receptora.acos_maduro_pct
        clave_orden = (
            -(receptora.ventanas_topadas_30d or 0),
            -(receptora.pedidos_30d or 0),
            -holgura_acos,
            grp.grupo_id,
        )
        candidatos.append((clave_orden, grp, receptora, donante, limites, capacidad))

    if not candidatos:
        return PilotoElegido(
            grupo_id=None,
            plataforma=None,
            moneda=None,
            nombre_base=None,
            estado_seleccion="sin_piloto",
            motivo="ningun_grupo_cumple_total_conocido_y_par_elegible",
            hasta=hasta_ref,
            ventana_madura_desde=desde_ref,
            ventana_madura_hasta=hasta_ref,
            presupuesto_total=None,
            receptora_candidata=None,
            donante_candidata=None,
            limites=None,
            razones_seleccion=(
                "Ningun grupo cumple simultaneamente total conocido, receptora topada rentable "
                "con volumen maduro y donante subutilizada.",
            ),
            descartados=tuple(descartados),
        )

    candidatos.sort(key=lambda item: item[0])
    _, elegido, rec, don, limites, capacidad = candidatos[0]
    for _, otro, _, _, _, _ in candidatos[1:]:
        descartados.append(
            {
                "grupo_id": otro.grupo_id,
                "plataforma": otro.plataforma,
                "nombre_base": otro.nombre_base,
                "motivo": "elegible_pero_menor_prioridad_que_piloto",
            }
        )

    assert elegido.presupuesto_total is not None and elegido.moneda is not None
    rec_info = {
        "campana_id": rec.campana_id,
        "rol": rec.rol,
        "nombre": rec.nombre,
        "presupuesto_diario": _dinero_json(rec.presupuesto_diario, rec.moneda),
        "dias_topados_7d_corte": rec.dias_topados_7d,
        "dias_topados_30d": rec.dias_topados_30d,
        "ventanas_topadas_30d": rec.ventanas_topadas_30d,
        "max_dias_topados_7d_30d": rec.max_dias_topados_7d_30d,
        "ultima_ventana_topada_30d": _fecha_iso(rec.ultima_ventana_topada_30d),
        "utilizacion_30d": _dec_str(rec.utilizacion_30d),
        "pedidos_30d": rec.pedidos_30d,
        "acos_maduro_pct": _dec_str(rec.acos_maduro_pct),
        "target_vigente_pct": _dec_str(rec.target_vigente_pct),
        "target_procedencia": rec.target_procedencia,
    }
    don_info = {
        "campana_id": don.campana_id,
        "rol": don.rol,
        "nombre": don.nombre,
        "presupuesto_diario": _dinero_json(don.presupuesto_diario, don.moneda),
        "utilizacion_7d": _dec_str(don.utilizacion_7d),
        "utilizacion_30d": _dec_str(don.utilizacion_30d),
        "dias_subutilizacion_7d": don.dias_subutilizacion_7d,
        "dias_subutilizacion_30d": don.dias_subutilizacion_30d,
        "acos_maduro_pct": _dec_str(don.acos_maduro_pct),
        "target_vigente_pct": _dec_str(don.target_vigente_pct),
    }

    razones = [
        (
            f"Total conocido 100% ({elegido.activas_con_config}/{elegido.campanas_activas} "
            f"activas con presupuesto): {q_centavos(elegido.presupuesto_total):.2f} "
            f"{elegido.moneda} en {elegido.plataforma}."
        ),
        (
            f"Receptora campana {rec.campana_id} ({rec.rol}): cumplio CampanaTopada "
            f"(>={elegido.topada_pct} en >={elegido.topada_dias}/7d) en "
            f"{rec.ventanas_topadas_30d} ventanas de la ventana madura 30d "
            f"(pico {rec.max_dias_topados_7d_30d}/7, ultima {rec.ultima_ventana_topada_30d}, "
            f"{rec.dias_topados_30d}/30 dias topados), con {rec.pedidos_30d} pedidos y "
            f"ACoS maduro {rec.acos_maduro_pct}% <= target {rec.target_vigente_pct}% "
            f"({rec.target_procedencia})."
        ),
        (
            f"Donante campana {don.campana_id} ({don.rol}): utilizacion 30d "
            f"{don.utilizacion_30d} ({don.dias_subutilizacion_30d}/30 dias <= "
            f"{max_utilizacion_donante}) y 7d {don.utilizacion_7d} "
            f"({don.dias_subutilizacion_7d}/7 dias subutilizada)."
        ),
        (
            f"Capacidad medida por movimiento: {capacidad:.2f} {elegido.moneda} "
            f"(acotada por 10%, tope absoluto {limites['max_movimiento_grupo']['valor']} "
            f"{elegido.moneda} y pisos/techos por campana) conservando el total "
            f"{q_centavos(elegido.presupuesto_total):.2f} {elegido.moneda}."
        ),
    ]
    if rec.dias_topados_7d is not None and rec.dias_topados_7d < elegido.topada_dias:
        razones.append(
            f"Nota estacional al corte {elegido.hasta}: en los ultimos 7 dias maduros "
            f"la receptora {rec.campana_id} marco {rec.dias_topados_7d}/{elegido.topada_dias} "
            f"dias topados (<{elegido.topada_dias}); la politica diaria se abstendra en "
            f"shadow/live hasta volver a >={elegido.topada_dias}/7."
        )

    return PilotoElegido(
        grupo_id=elegido.grupo_id,
        plataforma=elegido.plataforma,
        moneda=elegido.moneda,
        nombre_base=elegido.nombre_base,
        estado_seleccion="seleccionado",
        motivo="elegido_par_valido_en_ventana_madura",
        hasta=elegido.hasta,
        ventana_madura_desde=elegido.ventana_madura_desde,
        ventana_madura_hasta=elegido.ventana_madura_hasta,
        presupuesto_total=elegido.presupuesto_total,
        receptora_candidata=rec_info,
        donante_candidata=don_info,
        limites=limites,
        razones_seleccion=tuple(razones),
        descartados=tuple(sorted(descartados, key=lambda d: d["grupo_id"])),
    )


def _parse_ts_utc(valor: Any) -> dt.datetime | None:
    if valor is None:
        return None
    if isinstance(valor, dt.datetime):
        return valor.astimezone(dt.UTC)
    return dt.datetime.fromisoformat(str(valor)).astimezone(dt.UTC)


def inspecciona_fuente_pacing(
    conn: Any,
    *,
    ahora_utc: dt.datetime | None = None,
) -> dict[str, Any]:
    """Audita si existe una fuente real y fresca de gasto intradia para pacing."""
    if ahora_utc is None:
        ahora_utc = conn.execute(_SQL_NOW).fetchone()[0].astimezone(dt.UTC)
    else:
        ahora_utc = ahora_utc.astimezone(dt.UTC)

    desde_30d = ahora_utc - dt.timedelta(days=30)
    desde_7d = ahora_utc - dt.timedelta(days=7)
    desde_m = ahora_utc.date() - dt.timedelta(days=30)
    fila = conn.execute(_SQL_AUDITORIA_PACING, (desde_30d, desde_7d, desde_m)).fetchone()
    settings: dict[str, Any] = dict(fila[0]) if isinstance(fila[0], Mapping) else {}
    tablas_intradia = [str(t) for t in (fila[1] or ())]
    runs_raw = list(fila[2] or ())
    intr_raw = list(fila[3] or ())
    ajustes_glob = [
        {
            "plataforma": str(a["plataforma"]),
            "clase": str(a["clase"]),
            "total": int(a["total"]),
            "confirmados": int(a["confirmados"]),
        }
        for a in (fila[4] or ())
    ]
    decisiones_budget = int(fila[5] or 0)
    ubicacion_evals = int(fila[6] or 0)

    runs_ads: dict[str, dict[str, Any]] = {}
    for r in runs_raw:
        min_st = _parse_ts_utc(r.get("min_st"))
        max_st = _parse_ts_utc(r.get("max_st"))
        max_fin = _parse_ts_utc(r.get("max_fin"))
        antig_s = int((ahora_utc - max_fin).total_seconds()) if max_fin is not None else None
        runs_ads[str(r["source"])] = {
            "corridas_30d": int(r["total"]),
            "corridas_ok_30d": int(r["ok"]),
            "primera_en_30d_utc": _ts_iso(min_st),
            "ultima_inicio_utc": _ts_iso(max_st),
            "ultima_fin_utc": _ts_iso(max_fin),
            "antiguedad_segundos": antig_s,
        }

    intradia_por_plat: dict[str, dict[str, Any]] = {}
    for item in intr_raw:
        max_obs = _parse_ts_utc(item.get("max_observed_at"))
        max_md_raw = item.get("max_metric_date")
        max_md = (
            max_md_raw.isoformat()
            if isinstance(max_md_raw, dt.date)
            else (None if max_md_raw is None else str(max_md_raw))
        )
        antig_s = int((ahora_utc - max_obs).total_seconds()) if max_obs is not None else None
        intradia_por_plat[str(item["platform"])] = {
            "observaciones_mismo_dia_utc": int(item["mismo_dia_utc"]),
            "max_metric_date": max_md,
            "max_observed_at_utc": _ts_iso(max_obs),
            "horas_distintas_ultimos_7d": int(item["horas_distintas_7d"]),
            "antiguedad_segundos": antig_s,
        }

    perfiles = {
        plat: {
            "zona_iana": ZONAS[plat],
            "dia_perfil": dia_local(plat, ahora_utc).isoformat(),
            "moneda": PLATAFORMAS_MONEDA[plat],
        }
        for plat in PLATAFORMAS_SP
    }

    hay_intradia_sp = any(
        info["observaciones_mismo_dia_utc"] > 0 and info["horas_distintas_ultimos_7d"] >= 14
        for info in intradia_por_plat.values()
    )
    pacing_estado = "fuente_disponible" if (tablas_intradia and hay_intradia_sp) else "sin_fuente"

    otros_escritores = {
        "campana_ajuste_registrados": ajustes_glob,
        "decision_kind_budget_total": decisiones_budget,
        "ubicacion_modo": {
            plat: settings.get(f"ads_ubicacion_{plat}", "off") for plat in PLATAFORMAS_SP
        },
        "ubicacion_evaluaciones_total": ubicacion_evals,
        "temporada_modo": {
            plat: settings.get(f"ads_temporada_{plat}", "off") for plat in PLATAFORMAS_SP
        },
        "temporada_escribe_presupuesto": False,
        "dayparting_externo_verificable_en_bd": False,
        "nota_escritores": (
            "Ningun modulo interno escribe presupuestos automaticamente (TEMPORADA solo "
            "emite propuestas humanas; AUTO-04 escribe dynamicBidding y opera en shadow). "
            "Reglas externas de consola/dayparting no son visibles desde Postgres."
        ),
    }

    return {
        "pacing_estado": pacing_estado,
        "fuente": tablas_intradia[0] if pacing_estado == "fuente_disponible" else None,
        "frecuencia": None if pacing_estado == "sin_fuente" else "intradia",
        "moneda": {plat: PLATAFORMAS_MONEDA[plat] for plat in PLATAFORMAS_SP},
        "dia_perfil_y_zona_iana": perfiles,
        "medido_el_utc": ahora_utc.isoformat(),
        "frescura_medida": {
            "ingestas_amazon_ads_30d": runs_ads,
            "metricas_campana_sp": intradia_por_plat,
        },
        "tablas_intradia_detectadas": tablas_intradia,
        "otros_escritores": otros_escritores,
        "motivo": (
            "No existe integracion AMS/Stream ni tabla de gasto intradia en Orbit; "
            "amazon_ads_reports_v3 corre 1 vez al dia sobre dias cerrados "
            "(observaciones_mismo_dia_utc=0 en amazon_mx y amazon_us). AUTO05-06 "
            "permanece bloqueado sin fabricar gasto desde metricas diarias."
            if pacing_estado == "sin_fuente"
            else "Fuente intradia detectada."
        ),
    }


def construye_cobertura(
    conn: Any,
    grupos: Sequence[GrupoMedido],
    *,
    config_version_id: int | None,
    hasta: dt.date,
) -> dict[str, Any]:
    """Arma el reporte reproducible de cobertura por plataforma y grupo."""
    sin_grupo: dict[str, int] = {plat: 0 for plat in PLATAFORMAS_SP}
    for plat, cnt in conn.execute(_SQL_CAMPANAS_SIN_GRUPO).fetchall():
        sin_grupo[str(plat)] = int(cnt)

    por_plataforma: dict[str, dict[str, Any]] = {}
    for plat in PLATAFORMAS_SP:
        gs = [g_item for g_item in grupos if g_item.plataforma == plat]
        activas = [c for g_item in gs for c in g_item.campanas if c.estado == "ENABLED"]
        con_cfg = [
            c for c in activas if c.presupuesto_diario is not None and c.presupuesto_diario > 0
        ]
        con_m30 = [c for c in activas if c.dias_metrica_30d == DIAS_VENTANA_MADURA]
        sin_m = [c for c in activas if c.dias_metrica_30d == 0]
        grupos_ok = [
            g_item
            for g_item in gs
            if g_item.total_conocido and g_item.presupuesto_total is not None
        ]
        moneda = PLATAFORMAS_MONEDA[plat]
        suma_ok = (
            q_centavos(
                sum(
                    (
                        g_item.presupuesto_total
                        for g_item in grupos_ok
                        if g_item.presupuesto_total is not None
                    ),
                    Decimal("0"),
                )
            )
            if grupos_ok
            else Decimal("0.00")
        )
        max_cfg_obs = max(
            (c.config_observed_at for c in activas if c.config_observed_at is not None),
            default=None,
        )
        max_met_obs = max(
            (
                c.ultima_observacion_metrica
                for c in activas
                if c.ultima_observacion_metrica is not None
            ),
            default=None,
        )
        tgts = sorted({c.target_vigente_pct for c in activas if c.target_vigente_pct is not None})
        por_plataforma[plat] = {
            "moneda": moneda,
            "grupos": len(gs),
            "grupos_con_total_conocido": len(grupos_ok),
            "campanas_activas_en_grupos": len(activas),
            "activas_con_config": len(con_cfg),
            "cobertura_config": (
                str(q_ratio(Decimal(len(con_cfg)) / Decimal(len(activas)))) if activas else None
            ),
            "presupuesto_total_grupos_conocidos": _dinero_json(suma_ok, moneda),
            "activas_con_metrica_30d_completa": len(con_m30),
            "activas_sin_metricas_30d": len(sin_m),
            "campanas_enabled_sin_grupo": sin_grupo.get(plat, 0),
            "cambios_manuales_presupuesto": sum(
                g_item.cambios_manuales_presupuesto for g_item in gs
            ),
            "ultima_observacion_config_utc": _ts_iso(max_cfg_obs),
            "ultima_observacion_metrica_utc": _ts_iso(max_met_obs),
            "targets_vigentes_cascada_pct": [str(t) for t in tgts],
        }

    total_activas = sum(g_item.campanas_activas for g_item in grupos)
    total_con_cfg = sum(g_item.activas_con_config for g_item in grupos)
    return {
        "config_version_id": config_version_id,
        "hasta": hasta.isoformat(),
        "ventana_madura": {
            "desde": (hasta - dt.timedelta(days=DIAS_VENTANA_MADURA - 1)).isoformat(),
            "hasta": hasta.isoformat(),
        },
        "resumen_global": {
            "total_grupos": len(grupos),
            "grupos_con_total_conocido": sum(1 for g_item in grupos if g_item.total_conocido),
            "total_campanas_en_grupos": sum(g_item.total_campanas for g_item in grupos),
            "campanas_activas_en_grupos": total_activas,
            "activas_con_config": total_con_cfg,
            "cobertura_config_global": (
                str(q_ratio(Decimal(total_con_cfg) / Decimal(total_activas)))
                if total_activas
                else None
            ),
            "campanas_enabled_sin_grupo_por_plataforma": sin_grupo,
        },
        "por_plataforma": por_plataforma,
        "por_grupo": [
            {
                "grupo_id": g_item.grupo_id,
                "plataforma": g_item.plataforma,
                "nombre_base": g_item.nombre_base,
                "moneda": g_item.moneda,
                "total_conocido": g_item.total_conocido,
                "cobertura_config": _dec_str(g_item.cobertura_config),
                "presupuesto_total": _dinero_json(g_item.presupuesto_total, g_item.moneda),
                "target_grupo_congelado_pct": str(g_item.target_grupo_congelado_pct),
                "target_vigente_min_pct": _dec_str(g_item.target_vigente_min_pct),
                "target_vigente_max_pct": _dec_str(g_item.target_vigente_max_pct),
                "target_procedencias": list(g_item.target_procedencias),
                "diferencia_target_pp": (
                    str(
                        q_centavos(
                            g_item.target_vigente_min_pct - g_item.target_grupo_congelado_pct
                        )
                    )
                    if g_item.target_vigente_min_pct is not None
                    else None
                ),
                "campanas_sin_metricas_30d": [
                    c.campana_id for c in g_item.campanas if c.dias_metrica_30d == 0
                ],
                "dias_metrica_por_campana": {
                    str(c.campana_id): c.dias_metrica_30d for c in g_item.campanas
                },
            }
            for g_item in grupos
        ],
    }


def _escribe_json(ruta: Path, contenido: Mapping[str, Any]) -> None:
    ruta.parent.mkdir(parents=True, exist_ok=True)
    ruta.write_text(
        json.dumps(contenido, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
        newline="\n",
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tools.auto05_mide", description=__doc__)
    parser.add_argument(
        "--salida",
        type=Path,
        default=Path("docs/evidencia/auto-05/medicion"),
        help="directorio destino para los JSON de medicion",
    )
    parser.add_argument(
        "--hasta",
        type=dt.date.fromisoformat,
        default=None,
        help="fecha fin de ventana madura YYYY-MM-DD (default: D-10 UTC)",
    )
    args = parser.parse_args(argv)

    try:
        conn = conecta_solo_lectura()
    except OrbitDbError as exc:
        print(f"error de base: {exc}", file=sys.stderr)
        return 1

    try:
        ahora_utc = conn.execute(_SQL_NOW).fetchone()[0].astimezone(dt.UTC)
        hasta = args.hasta or (ahora_utc.date() - dt.timedelta(days=DIAS_MADUREZ))
        fila_cfg = conn.execute(_SQL_CONFIG_VIGENTE).fetchone()
        config_version_id = int(fila_cfg[0]) if fila_cfg is not None else None
        settings = fila_cfg[1] if fila_cfg is not None and isinstance(fila_cfg[1], Mapping) else {}
        topada = campana_topada_desde_settings(settings)

        grupos = mide_grupos(conn, hasta=hasta)
        cobertura = construye_cobertura(
            conn, grupos, config_version_id=config_version_id, hasta=hasta
        )
        piloto = selecciona_piloto(grupos)
        pacing = inspecciona_fuente_pacing(conn, ahora_utc=ahora_utc)
    finally:
        conn.close()

    doc_grupos = {
        "config_version_id": config_version_id,
        "hasta": hasta.isoformat(),
        "ventana_madura": {
            "desde": (hasta - dt.timedelta(days=DIAS_VENTANA_MADURA - 1)).isoformat(),
            "hasta": hasta.isoformat(),
        },
        "topada": {"pct": str(topada.pct), "dias": topada.dias},
        "grupos": [g_item.como_dict() for g_item in grupos],
    }

    _escribe_json(args.salida / "grupos.json", doc_grupos)
    _escribe_json(args.salida / "cobertura.json", cobertura)
    _escribe_json(args.salida / "piloto.json", piloto.como_dict())
    _escribe_json(args.salida / "pacing_fuente.json", pacing)
    print(
        json.dumps(
            {
                "hasta": hasta.isoformat(),
                "grupos": len(grupos),
                "piloto_grupo_id": piloto.grupo_id,
                "piloto_plataforma": piloto.plataforma,
                "pacing_estado": pacing["pacing_estado"],
            },
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
