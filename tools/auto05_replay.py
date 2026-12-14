"""Replay historico bitemporal read-only para AUTO-05 (AUTO05-01).

Lee `piloto.json`, calcula `hasta = D-10` y `desde = D-90` en UTC, reconstruye
dia por dia el estado visible a `fin_utc(dia)` y compara dos reglas de donante
por separado arrastrando el delta simulado acumulado por campana y regla
(`presupuesto_simulado = presupuesto_observado + delta`):
- `subutilizacion` (regla inicial)
- `mal_acos` (comparacion experimental; no pasa a live sin evidencia y revision)

Filtrado bitemporal y limitaciones conocidas del esquema:
- `ads_metric_observation`, `ads_campana_config_observation`, `optimizer_cycle`
  y `config_version` se filtran estrictamente con timestamp `<= fin_utc(dia)`.
- `ad_entity_state.status` (`ENABLED`) y `ads_optimizer_goal` no guardan
  historial en la base, por lo que el replay usa su estado vigente.
- El gasto historico observado corresponde al presupuesto real de Amazon, no al
  presupuesto simulado (que nunca se envio a Amazon).

    python -m tools.auto05_replay
"""

from __future__ import annotations

import argparse
import bisect
import datetime as dt
import hashlib
import json
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from decimal import ROUND_HALF_EVEN, Decimal
from pathlib import Path
from typing import Any, Literal

from app.db import OrbitDbError
from app.optimizer import goals as g
from app.optimizer.bid import PLATAFORMAS_MONEDA
from app.optimizer.settings_lectura import TECHOS_HUMANOS_POR_MONEDA
from app.optimizer.temporada_config import CampanaTopada, campana_topada_desde_settings
from app.optimizer.temporada_presupuesto import cuenta_dias_topados, presupuesto_en_dia
from tools.auto05_mide import (
    CENTAVO,
    CIEN,
    DIAS_MADUREZ,
    DIAS_SUBUTILIZACION_MIN,
    DIAS_VENTANA_MADURA,
    DIAS_VENTANA_UTILIZACION,
    FACTOR_PISO_CAMPANA,
    FACTOR_TECHO_CAMPANA,
    MAX_CAMBIO_ABS_POR_MONEDA,
    MAX_CAMBIO_PCT_PILOTO,
    MAX_UTILIZACION_DONANTE,
    MIN_PEDIDOS_MADUROS_PILOTO,
    PISO_MIN_POR_MONEDA,
    PLATAFORMAS_SP,
    _parse_notas_target,
    conecta_solo_lectura,
    fin_utc,
    q_centavos,
    q_ratio,
)

ReglaDonante = Literal["subutilizacion", "mal_acos"]
REGLAS_REPLAY: tuple[ReglaDonante, ...] = ("subutilizacion", "mal_acos")
DIAS_DESDE_REPLAY = 90
DIAS_VENTANA_INGESTA = 14

_SQL_GRUPO_CAMPANAS = """
SELECT g.id, g.platform::text, g.tipo_producto, g.nombre_base, g.target_acos_pct,
       r.rol::text, c.id, c.external_id, c.name, s.status,
       v.id, v.presupuesto_diario, v.presupuesto_moneda::text, v.observed_at,
       v.estrategia_puja, v.fuera_de_amazon
  FROM campana_grupo g
  JOIN campana_grupo_rol r ON r.grupo_id = g.id
  JOIN ad_entity c ON c.id = r.ad_entity_id
  LEFT JOIN ad_entity_state s ON s.ad_entity_id = c.id
  LEFT JOIN v_campana_config_vigente v ON v.ad_entity_id = c.id
 WHERE g.id = %s
 ORDER BY c.id
"""

_SQL_CONFIGS_AS_OF = """
SELECT o.ad_entity_id, o.id, o.observed_at, o.presupuesto_diario, o.presupuesto_moneda::text
  FROM ads_campana_config_observation o
 WHERE o.ad_entity_id = ANY(%s::bigint[])
   AND o.observed_at <= %s
 ORDER BY o.ad_entity_id, o.observed_at ASC, o.id ASC
"""

# Todas las observaciones bitemporales hasta fin_utc(hasta). Cada dia `dia`
# colapsa estrictamente con `observed_at <= fin_utc(dia)` (identico a
# metrics_as_of(fin_utc(dia)), en una sola lectura sin N+1).
_SQL_METRICAS_BITEMPORAL = """
SELECT o.ad_entity_id, o.metric_date, o.observed_at, o.metric_currency::text,
       o.cost, o.ad_revenue, o.orders
  FROM ads_metric_observation o
 WHERE o.ad_entity_id = ANY(%s::bigint[])
   AND o.metric_date BETWEEN %s AND %s
   AND o.observed_at <= %s
 ORDER BY o.ad_entity_id, o.metric_date, o.observed_at ASC
"""

_SQL_GOALS_GRUPO = """
SELECT scope, platform::text, ad_entity_id, target_acos_pct, enabled, mode
  FROM ads_optimizer_goal
 WHERE scope = 'platform' OR ad_entity_id = ANY(%s::bigint[])
"""

_SQL_CICLOS_AS_OF = """
SELECT id, started_at, notes
  FROM optimizer_cycle
 WHERE platform = %s::platform
   AND motor = 'ads_optimizer'
   AND mode = 'live'
   AND status IN ('done', 'degraded')
   AND started_at <= %s
 ORDER BY started_at ASC, id ASC
"""

_SQL_CONFIG_VERSIONS_AS_OF = """
SELECT id, created_at, settings
  FROM config_version
 WHERE created_at <= %s
 ORDER BY created_at ASC, id ASC
"""

_SQL_NOW = "SELECT now()"


def _dec_str(valor: Decimal | None) -> str | None:
    return None if valor is None else str(valor)


def _dinero_json(valor: Decimal, moneda: str) -> dict[str, str]:
    return {"valor": f"{q_centavos(valor):.2f}", "moneda": moneda}


def _huella_evidencia(carga: Mapping[str, Any]) -> str:
    crudo = json.dumps(carga, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(crudo.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class LimiteCampana:
    piso: Decimal
    techo: Decimal


@dataclass(frozen=True)
class PoliticaReplay:
    topada: CampanaTopada = CampanaTopada(Decimal("0.90"), 5)
    min_pedidos_maduros: int = MIN_PEDIDOS_MADUROS_PILOTO
    ventana_utilizacion_dias: int = DIAS_VENTANA_UTILIZACION
    dias_subutilizacion_min: int = DIAS_SUBUTILIZACION_MIN
    max_utilizacion_donante: Decimal = MAX_UTILIZACION_DONANTE
    max_cambio_pct: Decimal = MAX_CAMBIO_PCT_PILOTO
    max_cambio_abs_por_moneda: Mapping[str, Decimal] | None = None
    max_movimiento_grupo: Decimal | None = None
    max_total_grupo: Decimal | None = None
    piso_y_techo_por_campana: Mapping[int, LimiteCampana] | None = None

    def max_abs(self, moneda: str) -> Decimal:
        mapa = (
            self.max_cambio_abs_por_moneda
            if self.max_cambio_abs_por_moneda is not None
            else MAX_CAMBIO_ABS_POR_MONEDA
        )
        return mapa[moneda]

    def limites_campana(self, campana_id: int, presupuesto: Decimal, moneda: str) -> LimiteCampana:
        if self.piso_y_techo_por_campana and campana_id in self.piso_y_techo_por_campana:
            return self.piso_y_techo_por_campana[campana_id]
        techo_humano = TECHOS_HUMANOS_POR_MONEDA[moneda].presupuesto_diario
        piso_min = PISO_MIN_POR_MONEDA[moneda]
        piso = min(presupuesto, max(piso_min, q_centavos(presupuesto * FACTOR_PISO_CAMPANA)))
        techo = min(techo_humano, max(presupuesto, q_centavos(presupuesto * FACTOR_TECHO_CAMPANA)))
        return LimiteCampana(piso=piso, techo=techo)

    def como_dict(self, moneda: str | None) -> dict[str, Any]:
        max_abs_map = (
            self.max_cambio_abs_por_moneda
            if self.max_cambio_abs_por_moneda is not None
            else MAX_CAMBIO_ABS_POR_MONEDA
        )
        return {
            "topada": {"pct": str(self.topada.pct), "dias": self.topada.dias},
            "min_pedidos_maduros": self.min_pedidos_maduros,
            "ventana_utilizacion_dias": self.ventana_utilizacion_dias,
            "dias_subutilizacion_min": self.dias_subutilizacion_min,
            "max_utilizacion_donante": str(self.max_utilizacion_donante),
            "max_cambio_pct": str(self.max_cambio_pct),
            "max_cambio_abs_por_moneda": {
                m: _dinero_json(v, m) for m, v in sorted(max_abs_map.items())
            },
            "max_movimiento_grupo": (
                None
                if self.max_movimiento_grupo is None or moneda is None
                else _dinero_json(self.max_movimiento_grupo, moneda)
            ),
            "max_total_grupo": (
                None
                if self.max_total_grupo is None or moneda is None
                else _dinero_json(self.max_total_grupo, moneda)
            ),
        }


def politica_desde_piloto(doc_piloto: Mapping[str, Any]) -> PoliticaReplay | None:
    """Construye PoliticaReplay desde `piloto.json` cuando trae limites."""
    lim = doc_piloto.get("limites")
    if not isinstance(lim, Mapping):
        return None
    top_raw = lim["topada"]
    topada = CampanaTopada(pct=Decimal(str(top_raw["pct"])), dias=int(top_raw["dias"]))
    max_abs = {
        str(m): Decimal(str(v["valor"])) for m, v in lim["max_cambio_abs_por_moneda"].items()
    }
    piso_y_techo = {
        int(cid): LimiteCampana(
            piso=Decimal(str(par["piso"]["valor"])),
            techo=Decimal(str(par["techo"]["valor"])),
        )
        for cid, par in lim["piso_y_techo_por_campana"].items()
    }
    return PoliticaReplay(
        topada=topada,
        min_pedidos_maduros=int(lim["min_pedidos_maduros"]),
        ventana_utilizacion_dias=int(lim["ventana_utilizacion_dias"]),
        dias_subutilizacion_min=int(lim["dias_subutilizacion_min"]),
        max_utilizacion_donante=Decimal(str(lim["max_utilizacion_donante"])),
        max_cambio_pct=Decimal(str(lim["max_cambio_pct"])),
        max_cambio_abs_por_moneda=max_abs,
        max_movimiento_grupo=Decimal(str(lim["max_movimiento_grupo"]["valor"])),
        max_total_grupo=Decimal(str(lim["max_total_grupo"]["valor"])),
        piso_y_techo_por_campana=piso_y_techo,
    )


@dataclass(frozen=True)
class MovimientoReplay:
    dia: dt.date
    regla: ReglaDonante
    moneda: str
    donante_id: int
    receptora_id: int
    donante_antes: Decimal
    donante_despues: Decimal
    receptora_antes: Decimal
    receptora_despues: Decimal
    monto: Decimal
    total_antes: Decimal
    total_despues: Decimal
    evidencia_sha256: str
    receptora_dias_topados_7d: int
    receptora_acos_pct: Decimal
    receptora_target_pct: Decimal
    donante_utilizacion_7d: Decimal | None
    donante_acos_pct: Decimal | None

    def como_dict(self) -> dict[str, Any]:
        return {
            "dia": self.dia.isoformat(),
            "regla": self.regla,
            "moneda": self.moneda,
            "donante_id": self.donante_id,
            "receptora_id": self.receptora_id,
            "donante_antes": _dinero_json(self.donante_antes, self.moneda),
            "donante_despues": _dinero_json(self.donante_despues, self.moneda),
            "receptora_antes": _dinero_json(self.receptora_antes, self.moneda),
            "receptora_despues": _dinero_json(self.receptora_despues, self.moneda),
            "monto": _dinero_json(self.monto, self.moneda),
            "total_antes": _dinero_json(self.total_antes, self.moneda),
            "total_despues": _dinero_json(self.total_despues, self.moneda),
            "evidencia_sha256": self.evidencia_sha256,
            "receptora_dias_topados_7d": self.receptora_dias_topados_7d,
            "receptora_acos_pct": str(self.receptora_acos_pct),
            "receptora_target_pct": str(self.receptora_target_pct),
            "donante_utilizacion_7d": _dec_str(self.donante_utilizacion_7d),
            "donante_acos_pct": _dec_str(self.donante_acos_pct),
        }


@dataclass(frozen=True)
class AbstencionReplay:
    dia: dt.date
    regla: ReglaDonante
    motivo: str
    detalle: str

    def como_dict(self) -> dict[str, Any]:
        return {
            "dia": self.dia.isoformat(),
            "regla": self.regla,
            "motivo": self.motivo,
            "detalle": self.detalle,
        }


@dataclass(frozen=True)
class ResultadoRegla:
    regla: ReglaDonante
    movimientos: tuple[MovimientoReplay, ...]
    abstenciones: tuple[AbstencionReplay, ...]
    presupuestos_finales: Mapping[int, Decimal] | None = None

    def conteo_motivos(self) -> dict[str, int]:
        return dict(sorted(Counter(a.motivo for a in self.abstenciones).items()))

    def monto_acumulado(self) -> Decimal:
        return q_centavos(sum((m.monto for m in self.movimientos), Decimal("0")))

    def _presupuestos_finales_json(self, moneda: str | None) -> dict[str, dict[str, str]]:
        if not self.presupuestos_finales or moneda is None:
            return {}
        return {
            str(cid): _dinero_json(val, moneda)
            for cid, val in sorted(self.presupuestos_finales.items())
        }

    def como_dict(self, moneda: str | None) -> dict[str, Any]:
        return {
            "regla": self.regla,
            "dias_con_movimiento": len(self.movimientos),
            "dias_abstenidos": len(self.abstenciones),
            "monto_acumulado_simulado": (
                None if moneda is None else _dinero_json(self.monto_acumulado(), moneda)
            ),
            "presupuestos_finales_simulados": self._presupuestos_finales_json(moneda),
            "pares_elegidos": dict(
                sorted(
                    Counter(f"{m.donante_id}->{m.receptora_id}" for m in self.movimientos).items()
                )
            ),
            "conteo_motivos_abstencion": self.conteo_motivos(),
            "movimientos": [m.como_dict() for m in self.movimientos],
            "abstenciones": [a.como_dict() for a in self.abstenciones],
        }


@dataclass(frozen=True)
class ResumenReplay:
    grupo_id: int | None
    plataforma: str | None
    moneda: str | None
    nombre_base: str | None
    desde: dt.date
    hasta: dt.date
    motivo: str
    regla_inicial: ReglaDonante
    politica: PoliticaReplay
    por_regla: Mapping[ReglaDonante, ResultadoRegla]

    @property
    def movimientos(self) -> tuple[MovimientoReplay, ...]:
        return self.por_regla[self.regla_inicial].movimientos

    @property
    def abstenciones(self) -> tuple[AbstencionReplay, ...]:
        return self.por_regla[self.regla_inicial].abstenciones

    def como_dict(self) -> dict[str, Any]:
        dias_eval = 0 if self.grupo_id is None else (self.hasta - self.desde).days + 1
        sub = self.por_regla["subutilizacion"]
        mal = self.por_regla["mal_acos"]
        return {
            "grupo_id": self.grupo_id,
            "plataforma": self.plataforma,
            "moneda": self.moneda,
            "nombre_base": self.nombre_base,
            "desde": self.desde.isoformat(),
            "hasta": self.hasta.isoformat(),
            "dias_evaluados": dias_eval,
            "motivo": self.motivo,
            "regla_inicial": self.regla_inicial,
            "nota_regla_mal_acos": (
                "La regla inicial para AUTO-05 es subutilizacion. mal_acos se "
                "reporta solo como comparacion historica y no pasa a live sin "
                "evidencia favorable y revision explicita."
            ),
            "limitaciones_conocidas": [
                (
                    "ad_entity_state.status (ENABLED) y ads_optimizer_goal no guardan "
                    "historial en la base; el replay usa su estado vigente."
                ),
                (
                    "ads_metric_observation, ads_campana_config_observation, "
                    "optimizer_cycle y config_version se filtran bitemporalmente con "
                    "timestamp <= fin_utc(dia)."
                ),
                (
                    "Cada regla arrastra su delta simulado acumulado sobre el presupuesto "
                    "observado para ejercitar pisos, techos y total, pero el gasto diario "
                    "observado en Amazon corresponde al presupuesto real historico."
                ),
            ],
            "politica": self.politica.como_dict(self.moneda),
            "movimientos": [m.como_dict() for m in self.movimientos],
            "abstenciones": [a.como_dict() for a in self.abstenciones],
            "resumen_comparativo": {
                "subutilizacion": {
                    "dias_con_movimiento": len(sub.movimientos),
                    "dias_abstenidos": len(sub.abstenciones),
                    "monto_acumulado_simulado": (
                        None
                        if self.moneda is None
                        else _dinero_json(sub.monto_acumulado(), self.moneda)
                    ),
                    "presupuestos_finales_simulados": sub._presupuestos_finales_json(self.moneda),
                    "pares_elegidos": dict(
                        sorted(
                            Counter(
                                f"{m.donante_id}->{m.receptora_id}" for m in sub.movimientos
                            ).items()
                        )
                    ),
                    "conteo_motivos_abstencion": sub.conteo_motivos(),
                },
                "mal_acos": {
                    "dias_con_movimiento": len(mal.movimientos),
                    "dias_abstenidos": len(mal.abstenciones),
                    "monto_acumulado_simulado": (
                        None
                        if self.moneda is None
                        else _dinero_json(mal.monto_acumulado(), self.moneda)
                    ),
                    "presupuestos_finales_simulados": mal._presupuestos_finales_json(self.moneda),
                    "pares_elegidos": dict(
                        sorted(
                            Counter(
                                f"{m.donante_id}->{m.receptora_id}" for m in mal.movimientos
                            ).items()
                        )
                    ),
                    "conteo_motivos_abstencion": mal.conteo_motivos(),
                },
            },
            "por_regla": {
                regla: res.como_dict(self.moneda) for regla, res in self.por_regla.items()
            },
        }


@dataclass(frozen=True)
class _ObsMetrica:
    observed_at: dt.datetime
    moneda: str
    cost: Decimal | None
    ad_revenue: Decimal | None
    orders: int | None


@dataclass(frozen=True)
class _EstadoCampanaDia:
    campana_id: int
    presupuesto: Decimal
    moneda: str
    dias_topados_7d: int | None
    dias_subutilizacion_7d: int | None
    utilizacion_7d: Decimal | None
    gasto_30d: Decimal | None
    venta_30d: Decimal | None
    pedidos_30d: int | None
    acos_30d_pct: Decimal | None
    target_pct: Decimal | None
    presupuesto_base: Decimal | None = None


def _parse_target_ciclo(notes: Any) -> Decimal | None:
    """Extrae target_aplicado solo cuando la procedencia es margen_plataforma."""
    valor, procedencia = _parse_notas_target(notes)
    if procedencia != "margen_plataforma":
        return None
    return valor


def _ultimo_obs_as_of(
    serie: Sequence[_ObsMetrica],
    timestamps: Sequence[dt.datetime],
    visto_el: dt.datetime,
) -> _ObsMetrica | None:
    idx = bisect.bisect_right(timestamps, visto_el) - 1
    if idx < 0:
        return None
    return serie[idx]


def _resuelve_target_en_dia(
    *,
    cid: int,
    plataforma: str,
    visto_el: dt.datetime,
    goals_camp: Mapping[int, g.Goal],
    goal_plat: g.Goal | None,
    ciclos_ts: Sequence[dt.datetime],
    ciclos_tgt: Sequence[Decimal | None],
    cfgs_ts: Sequence[dt.datetime],
    cfgs_settings: Sequence[Mapping[str, Any]],
) -> Decimal | None:
    idx_c = bisect.bisect_right(ciclos_ts, visto_el) - 1
    target_margen: Decimal | None = None
    while idx_c >= 0:
        if ciclos_tgt[idx_c] is not None:
            target_margen = ciclos_tgt[idx_c]
            break
        idx_c -= 1
    idx_s = bisect.bisect_right(cfgs_ts, visto_el) - 1
    settings: Mapping[str, Any] = cfgs_settings[idx_s] if idx_s >= 0 else {}
    valor, _proc = g.cascada_target_acos_con_procedencia(
        goals_camp.get(cid),
        goal_plat,
        settings,
        None,
        plataforma,
        target_margen=target_margen,
    )
    return None if valor is None else valor.quantize(CENTAVO, rounding=ROUND_HALF_EVEN)


def _evalua_regla_dia(
    *,
    dia: dt.date,
    regla: ReglaDonante,
    moneda: str,
    ventana_madura_desde: dt.date,
    ventana_madura_hasta: dt.date,
    ultimos_7: Sequence[dt.date],
    estados: Sequence[_EstadoCampanaDia],
    politica: PoliticaReplay,
    evidencia_consumida: set[str],
) -> MovimientoReplay | AbstencionReplay:
    total_antes = q_centavos(sum((e.presupuesto for e in estados), Decimal("0")))
    if politica.max_total_grupo is not None and total_antes > politica.max_total_grupo:
        return AbstencionReplay(
            dia=dia,
            regla=regla,
            motivo="total_actual_sobre_limite",
            detalle=f"total {total_antes:.2f} supera maximo {politica.max_total_grupo:.2f}",
        )

    clave_payload = {
        "regla": regla,
        "moneda": moneda,
        "ventana_madura": [ventana_madura_desde.isoformat(), ventana_madura_hasta.isoformat()],
        "ultimos_7": [d.isoformat() for d in ultimos_7],
        "campanas": [
            {
                "id": e.campana_id,
                "dias_topados_7d": e.dias_topados_7d,
                "dias_subutilizacion_7d": e.dias_subutilizacion_7d,
                "utilizacion_7d": _dec_str(e.utilizacion_7d),
                "gasto_30d": _dec_str(e.gasto_30d),
                "venta_30d": _dec_str(e.venta_30d),
                "pedidos_30d": e.pedidos_30d,
                "acos_30d_pct": _dec_str(e.acos_30d_pct),
                "target_pct": _dec_str(e.target_pct),
            }
            for e in estados
        ],
    }
    ev_sha = _huella_evidencia(clave_payload)
    if ev_sha in evidencia_consumida:
        return AbstencionReplay(
            dia=dia,
            regla=regla,
            motivo="evidencia_ya_consumida",
            detalle=f"evidencia {ev_sha[:12]} ya consumida en un dia previo",
        )

    receptoras = sorted(
        (
            e
            for e in estados
            if e.dias_topados_7d is not None
            and e.dias_topados_7d >= politica.topada.dias
            and e.pedidos_30d is not None
            and e.pedidos_30d >= politica.min_pedidos_maduros
            and e.acos_30d_pct is not None
            and e.target_pct is not None
            and e.acos_30d_pct <= e.target_pct
        ),
        key=lambda e: (e.acos_30d_pct, -(e.dias_topados_7d or 0), e.campana_id),
    )
    if not receptoras:
        return AbstencionReplay(
            dia=dia,
            regla=regla,
            motivo="sin_receptora",
            detalle="ninguna campana cumple topada + volumen maduro + ACoS <= target",
        )

    ids_rec = {e.campana_id for e in receptoras}
    if regla == "subutilizacion":
        donantes = sorted(
            (
                e
                for e in estados
                if e.campana_id not in ids_rec
                and e.dias_subutilizacion_7d is not None
                and e.dias_subutilizacion_7d >= politica.dias_subutilizacion_min
                and e.utilizacion_7d is not None
                and e.utilizacion_7d <= politica.max_utilizacion_donante
            ),
            key=lambda e: (e.utilizacion_7d, e.campana_id),
        )
    else:
        donantes = sorted(
            (
                e
                for e in estados
                if e.campana_id not in ids_rec
                and e.pedidos_30d is not None
                and e.pedidos_30d >= politica.min_pedidos_maduros
                and e.acos_30d_pct is not None
                and e.target_pct is not None
                and e.acos_30d_pct > e.target_pct
            ),
            key=lambda e: (-(e.acos_30d_pct or Decimal("0")), e.campana_id),
        )

    if not donantes:
        return AbstencionReplay(
            dia=dia,
            regla=regla,
            motivo="sin_donante",
            detalle=f"ninguna donante elegible bajo regla {regla}",
        )

    rec = receptoras[0]
    don = donantes[0]
    rec_base = rec.presupuesto_base if rec.presupuesto_base is not None else rec.presupuesto
    don_base = don.presupuesto_base if don.presupuesto_base is not None else don.presupuesto
    lim_rec = politica.limites_campana(rec.campana_id, rec_base, moneda)
    lim_don = politica.limites_campana(don.campana_id, don_base, moneda)
    max_abs = politica.max_abs(moneda)
    max_grp = (
        politica.max_movimiento_grupo if politica.max_movimiento_grupo is not None else max_abs
    )

    subida = min(
        q_centavos(rec.presupuesto * politica.max_cambio_pct),
        q_centavos(lim_rec.techo - rec.presupuesto),
        max_abs,
        max_grp,
    )
    bajada = min(
        q_centavos(don.presupuesto * politica.max_cambio_pct),
        q_centavos(don.presupuesto - lim_don.piso),
        max_abs,
        max_grp,
    )
    movimiento = max(Decimal("0.00"), q_centavos(min(subida, bajada)))
    if movimiento <= 0:
        return AbstencionReplay(
            dia=dia,
            regla=regla,
            motivo="limites_sin_capacidad",
            detalle="piso/techo o tope por movimiento impiden transferir",
        )

    don_despues = q_centavos(don.presupuesto - movimiento)
    rec_despues = q_centavos(rec.presupuesto + movimiento)
    total_despues = q_centavos(
        sum(
            (
                don_despues
                if e.campana_id == don.campana_id
                else (rec_despues if e.campana_id == rec.campana_id else e.presupuesto)
            )
            for e in estados
        )
    )
    if total_despues != total_antes:
        raise AssertionError(
            f"invariante violado: total_antes={total_antes} != total_despues={total_despues}"
        )

    evidencia_consumida.add(ev_sha)
    assert (
        rec.dias_topados_7d is not None
        and rec.acos_30d_pct is not None
        and rec.target_pct is not None
    )
    return MovimientoReplay(
        dia=dia,
        regla=regla,
        moneda=moneda,
        donante_id=don.campana_id,
        receptora_id=rec.campana_id,
        donante_antes=don.presupuesto,
        donante_despues=don_despues,
        receptora_antes=rec.presupuesto,
        receptora_despues=rec_despues,
        monto=movimiento,
        total_antes=total_antes,
        total_despues=total_despues,
        evidencia_sha256=ev_sha,
        receptora_dias_topados_7d=rec.dias_topados_7d,
        receptora_acos_pct=rec.acos_30d_pct,
        receptora_target_pct=rec.target_pct,
        donante_utilizacion_7d=don.utilizacion_7d,
        donante_acos_pct=don.acos_30d_pct,
    )


@dataclass(frozen=True)
class _InsumosReplay:
    plataforma: str
    moneda_esperada: str
    activas: tuple[int, ...]
    cfgs_por_cid: Mapping[int, list[tuple[dt.datetime, Decimal | None, str | None]]]
    obs_por_cid_dia: Mapping[tuple[int, dt.date], list[_ObsMetrica]]
    ts_por_cid_dia: Mapping[tuple[int, dt.date], list[dt.datetime]]
    dias_por_cid: Mapping[int, set[dt.date]]
    goal_plat: g.Goal | None
    goals_camp: Mapping[int, g.Goal]
    ciclos_ts: tuple[dt.datetime, ...]
    ciclos_tgt: tuple[Decimal | None, ...]
    cfgs_ts: tuple[dt.datetime, ...]
    cfgs_settings: tuple[Mapping[str, Any], ...]


def _carga_insumos_replay(
    conn: Any,
    *,
    plataforma: str,
    moneda_esperada: str,
    activas: Sequence[int],
    desde: dt.date,
    hasta: dt.date,
) -> _InsumosReplay:
    tope_hasta = fin_utc(hasta)
    desde_metricas = desde - dt.timedelta(days=DIAS_MADUREZ + DIAS_VENTANA_MADURA - 1)
    activas_list = list(activas)

    cfgs_por_cid: dict[int, list[tuple[dt.datetime, Decimal | None, str | None]]] = {}
    for cid, _obs_id, obs_at, presup, mon in conn.execute(
        _SQL_CONFIGS_AS_OF, (activas_list, tope_hasta)
    ).fetchall():
        cfgs_por_cid.setdefault(int(cid), []).append(
            (obs_at.astimezone(dt.UTC), presup, None if mon is None else str(mon))
        )

    obs_por_cid_dia: dict[tuple[int, dt.date], list[_ObsMetrica]] = {}
    ts_por_cid_dia: dict[tuple[int, dt.date], list[dt.datetime]] = {}
    dias_por_cid: dict[int, set[dt.date]] = {}
    for cid, mdate, obs_at, mon, cost, rev, orders in conn.execute(
        _SQL_METRICAS_BITEMPORAL, (activas_list, desde_metricas, hasta, tope_hasta)
    ).fetchall():
        cid_i = int(cid)
        obs_dt = obs_at.astimezone(dt.UTC)
        clave = (cid_i, mdate)
        obs_por_cid_dia.setdefault(clave, []).append(
            _ObsMetrica(
                observed_at=obs_dt,
                moneda=str(mon),
                cost=cost,
                ad_revenue=rev,
                orders=None if orders is None else int(orders),
            )
        )
        ts_por_cid_dia.setdefault(clave, []).append(obs_dt)
        dias_por_cid.setdefault(cid_i, set()).add(mdate)

    goal_plat: g.Goal | None = None
    goals_camp: dict[int, g.Goal] = {}
    for scope, plat_g, eid, t_acos, enabled, mode in conn.execute(
        _SQL_GOALS_GRUPO, (activas_list,)
    ).fetchall():
        goal = g.Goal(
            scope=scope,
            ad_entity_id=eid,
            platform=plat_g,
            target_acos_pct=t_acos,
            bid_floor=None,
            bid_ceiling=None,
            bid_currency=None,
            harvest_campaign_id=None,
            harvest_ad_group_id=None,
            harvest_default_bid=None,
            enabled=bool(enabled),
            mode=mode or "live",
        )
        if scope == "platform" and plat_g == plataforma:
            goal_plat = goal
        elif eid is not None:
            goals_camp[int(eid)] = goal

    ciclos_ts: list[dt.datetime] = []
    ciclos_tgt: list[Decimal | None] = []
    for _cid, st_at, notes in conn.execute(_SQL_CICLOS_AS_OF, (plataforma, tope_hasta)).fetchall():
        ciclos_ts.append(st_at.astimezone(dt.UTC))
        ciclos_tgt.append(_parse_target_ciclo(notes))

    cfgs_ts: list[dt.datetime] = []
    cfgs_settings: list[Mapping[str, Any]] = []
    for _vid, cr_at, st in conn.execute(_SQL_CONFIG_VERSIONS_AS_OF, (tope_hasta,)).fetchall():
        cfgs_ts.append(cr_at.astimezone(dt.UTC))
        cfgs_settings.append(st if isinstance(st, Mapping) else {})

    return _InsumosReplay(
        plataforma=plataforma,
        moneda_esperada=moneda_esperada,
        activas=tuple(activas_list),
        cfgs_por_cid=cfgs_por_cid,
        obs_por_cid_dia=obs_por_cid_dia,
        ts_por_cid_dia=ts_por_cid_dia,
        dias_por_cid=dias_por_cid,
        goal_plat=goal_plat,
        goals_camp=goals_camp,
        ciclos_ts=tuple(ciclos_ts),
        ciclos_tgt=tuple(ciclos_tgt),
        cfgs_ts=tuple(cfgs_ts),
        cfgs_settings=tuple(cfgs_settings),
    )


def _agrega_ultimos_7_campana(
    ultimos_7: Sequence[dt.date],
    gasto_7: Mapping[dt.date, Decimal | None],
    hist_c: Sequence[tuple[dt.date, Decimal | None]],
    politica: PoliticaReplay,
) -> tuple[int | None, int | None, Decimal | None]:
    dias_top_7 = (
        cuenta_dias_topados(ultimos_7, gasto_7, hist_c, politica.topada)
        if len(ultimos_7) >= politica.topada.dias and gasto_7
        else None
    )
    if not gasto_7 or any(v is None for v in gasto_7.values()):
        return dias_top_7, None, None
    ratios: list[Decimal] = []
    dias_sub = 0
    for d7, costo in gasto_7.items():
        assert costo is not None
        p_d = presupuesto_en_dia(hist_c, d7)
        if p_d is None or p_d <= 0:
            return dias_top_7, None, None
        ratio = costo / p_d
        ratios.append(ratio)
        if ratio <= politica.max_utilizacion_donante:
            dias_sub += 1
    util_7 = q_ratio(sum(ratios, Decimal("0")) / Decimal(len(ratios)))
    return dias_top_7, dias_sub, util_7


def _agrega_maduras_campana(
    obs_mad: Sequence[_ObsMetrica],
) -> tuple[Decimal | None, Decimal | None, int | None, Decimal | None]:
    if not obs_mad:
        return None, None, None, None
    gasto_30 = (
        q_centavos(sum((o.cost for o in obs_mad if o.cost is not None), Decimal("0")))
        if all(o.cost is not None for o in obs_mad)
        else None
    )
    venta_30 = (
        q_centavos(sum((o.ad_revenue for o in obs_mad if o.ad_revenue is not None), Decimal("0")))
        if all(o.ad_revenue is not None for o in obs_mad)
        else None
    )
    pedidos_30 = (
        sum(o.orders for o in obs_mad if o.orders is not None)
        if all(o.orders is not None for o in obs_mad)
        else None
    )
    acos_30 = (
        q_centavos((gasto_30 / venta_30) * CIEN)
        if gasto_30 is not None and venta_30 is not None and venta_30 > 0
        else None
    )
    return gasto_30, venta_30, pedidos_30, acos_30


def _construye_estados_dia(
    insumos: _InsumosReplay,
    *,
    dia: dt.date,
    politica: PoliticaReplay,
) -> tuple[list[_EstadoCampanaDia] | None, list[dt.date], str | None, str | None]:
    visto_el = fin_utc(dia)
    ayer = dia - dt.timedelta(days=1)
    desde_ing = ayer - dt.timedelta(days=DIAS_VENTANA_INGESTA - 1)
    mad_hasta = dia - dt.timedelta(days=DIAS_MADUREZ)
    mad_desde = mad_hasta - dt.timedelta(days=DIAS_VENTANA_MADURA - 1)

    presup_dia: dict[int, Decimal] = {}
    hist_dia: dict[int, list[tuple[dt.date, Decimal | None]]] = {}
    monedas_dia: set[str] = set()
    for cid in insumos.activas:
        visibles = [item for item in insumos.cfgs_por_cid.get(cid, ()) if item[0] <= visto_el]
        if (
            not visibles
            or visibles[-1][1] is None
            or visibles[-1][1] <= 0
            or visibles[-1][2] is None
        ):
            return (
                None,
                [],
                "total_desconocido",
                "al menos una campana activa carece de presupuesto observado a este corte",
            )
        presup_dia[cid] = q_centavos(visibles[-1][1])
        monedas_dia.add(visibles[-1][2])
        hist_dia[cid] = [(obs_dt.date(), val) for obs_dt, val, _m in visibles]

    if monedas_dia != {insumos.moneda_esperada}:
        return (
            None,
            [],
            "moneda_inconsistente",
            f"monedas observadas {sorted(monedas_dia)} != {insumos.moneda_esperada}",
        )

    dias_ing_visibles: set[dt.date] = set()
    for cid in insumos.activas:
        for d_cand in insumos.dias_por_cid.get(cid, ()):
            if desde_ing <= d_cand <= ayer:
                clave = (cid, d_cand)
                obs = _ultimo_obs_as_of(
                    insumos.obs_por_cid_dia[clave], insumos.ts_por_cid_dia[clave], visto_el
                )
                if obs is not None:
                    dias_ing_visibles.add(d_cand)
    ultimos_7 = sorted(dias_ing_visibles)[-politica.ventana_utilizacion_dias :]

    estados: list[_EstadoCampanaDia] = []
    for cid in insumos.activas:
        gasto_7: dict[dt.date, Decimal | None] = {}
        for d7 in ultimos_7:
            clave = (cid, d7)
            if clave not in insumos.obs_por_cid_dia:
                continue
            obs = _ultimo_obs_as_of(
                insumos.obs_por_cid_dia[clave], insumos.ts_por_cid_dia[clave], visto_el
            )
            if obs is None:
                continue
            if obs.moneda != insumos.moneda_esperada:
                return (
                    None,
                    ultimos_7,
                    "moneda_inconsistente",
                    f"metrica observada con moneda distinta de {insumos.moneda_esperada}",
                )
            gasto_7[d7] = obs.cost

        dias_top_7, dias_sub_7, util_7 = _agrega_ultimos_7_campana(
            ultimos_7, gasto_7, hist_dia[cid], politica
        )

        obs_mad: list[_ObsMetrica] = []
        d_m = mad_desde
        while d_m <= mad_hasta:
            clave = (cid, d_m)
            if clave in insumos.obs_por_cid_dia:
                obs = _ultimo_obs_as_of(
                    insumos.obs_por_cid_dia[clave], insumos.ts_por_cid_dia[clave], visto_el
                )
                if obs is not None:
                    if obs.moneda != insumos.moneda_esperada:
                        return (
                            None,
                            ultimos_7,
                            "moneda_inconsistente",
                            f"metrica observada con moneda distinta de {insumos.moneda_esperada}",
                        )
                    obs_mad.append(obs)
            d_m += dt.timedelta(days=1)

        gasto_30, venta_30, pedidos_30, acos_30 = _agrega_maduras_campana(obs_mad)
        tgt = _resuelve_target_en_dia(
            cid=cid,
            plataforma=insumos.plataforma,
            visto_el=visto_el,
            goals_camp=insumos.goals_camp,
            goal_plat=insumos.goal_plat,
            ciclos_ts=insumos.ciclos_ts,
            ciclos_tgt=insumos.ciclos_tgt,
            cfgs_ts=insumos.cfgs_ts,
            cfgs_settings=insumos.cfgs_settings,
        )
        estados.append(
            _EstadoCampanaDia(
                campana_id=cid,
                presupuesto=presup_dia[cid],
                moneda=insumos.moneda_esperada,
                dias_topados_7d=dias_top_7,
                dias_subutilizacion_7d=dias_sub_7,
                utilizacion_7d=util_7,
                gasto_30d=gasto_30,
                venta_30d=venta_30,
                pedidos_30d=pedidos_30,
                acos_30d_pct=acos_30,
                target_pct=tgt,
            )
        )

    return estados, ultimos_7, None, None


def _aplica_deltas_simulados(
    estados: Sequence[_EstadoCampanaDia],
    deltas: Mapping[int, Decimal],
) -> tuple[list[_EstadoCampanaDia] | None, dict[int, Decimal]]:
    """Aplica el delta simulado acumulado de la regla al presupuesto observado."""
    ajustados: list[_EstadoCampanaDia] = []
    mapa_actual: dict[int, Decimal] = {}
    for e in estados:
        presup_sim = q_centavos(e.presupuesto + deltas.get(e.campana_id, Decimal("0.00")))
        if presup_sim <= 0:
            return None, mapa_actual
        mapa_actual[e.campana_id] = presup_sim
        ajustados.append(replace(e, presupuesto=presup_sim, presupuesto_base=e.presupuesto))
    return ajustados, mapa_actual


def replay(
    conn: Any,
    *,
    grupo_id: int | None,
    desde: dt.date,
    hasta: dt.date,
    politica: PoliticaReplay | None = None,
) -> ResumenReplay:
    """Replay historico bitemporal dia por dia sobre `[desde, hasta]` (UTC)."""
    pol = politica or PoliticaReplay()
    vacio_por_regla: dict[ReglaDonante, ResultadoRegla] = {
        r: ResultadoRegla(regla=r, movimientos=(), abstenciones=()) for r in REGLAS_REPLAY
    }
    if grupo_id is None:
        return ResumenReplay(
            grupo_id=None,
            plataforma=None,
            moneda=None,
            nombre_base=None,
            desde=desde,
            hasta=hasta,
            motivo="sin_piloto",
            regla_inicial="subutilizacion",
            politica=pol,
            por_regla=vacio_por_regla,
        )
    if desde > hasta:
        raise ValueError(f"rango invalido: desde={desde} > hasta={hasta}")

    filas_g = conn.execute(_SQL_GRUPO_CAMPANAS, (grupo_id,)).fetchall()
    if not filas_g:
        return ResumenReplay(
            grupo_id=grupo_id,
            plataforma=None,
            moneda=None,
            nombre_base=None,
            desde=desde,
            hasta=hasta,
            motivo="grupo_no_encontrado",
            regla_inicial="subutilizacion",
            politica=pol,
            por_regla=vacio_por_regla,
        )

    plataforma = str(filas_g[0][1])
    nombre_base = str(filas_g[0][3])
    if plataforma not in PLATAFORMAS_SP:
        return ResumenReplay(
            grupo_id=grupo_id,
            plataforma=plataforma,
            moneda=None,
            nombre_base=nombre_base,
            desde=desde,
            hasta=hasta,
            motivo="plataforma_fuera_de_alcance",
            regla_inicial="subutilizacion",
            politica=pol,
            por_regla=vacio_por_regla,
        )

    moneda_esperada = PLATAFORMAS_MONEDA[plataforma]
    activas = [int(f[6]) for f in filas_g if f[9] == "ENABLED"]
    if not activas:
        return ResumenReplay(
            grupo_id=grupo_id,
            plataforma=plataforma,
            moneda=moneda_esperada,
            nombre_base=nombre_base,
            desde=desde,
            hasta=hasta,
            motivo="sin_campanas_activas",
            regla_inicial="subutilizacion",
            politica=pol,
            por_regla=vacio_por_regla,
        )

    insumos = _carga_insumos_replay(
        conn,
        plataforma=plataforma,
        moneda_esperada=moneda_esperada,
        activas=activas,
        desde=desde,
        hasta=hasta,
    )
    if politica is None and insumos.cfgs_settings:
        pol = PoliticaReplay(topada=campana_topada_desde_settings(insumos.cfgs_settings[-1]))

    movs_por_regla: dict[ReglaDonante, list[MovimientoReplay]] = {r: [] for r in REGLAS_REPLAY}
    absts_por_regla: dict[ReglaDonante, list[AbstencionReplay]] = {r: [] for r in REGLAS_REPLAY}
    ev_consumida: dict[ReglaDonante, set[str]] = {r: set() for r in REGLAS_REPLAY}
    deltas_por_regla: dict[ReglaDonante, dict[int, Decimal]] = {r: {} for r in REGLAS_REPLAY}
    finales_por_regla: dict[ReglaDonante, dict[int, Decimal]] = {r: {} for r in REGLAS_REPLAY}

    dia = desde
    while dia <= hasta:
        estados, ultimos_7, motivo_abst, detalle_abst = _construye_estados_dia(
            insumos, dia=dia, politica=pol
        )
        if estados is None:
            assert motivo_abst is not None and detalle_abst is not None
            for r in REGLAS_REPLAY:
                absts_por_regla[r].append(
                    AbstencionReplay(dia=dia, regla=r, motivo=motivo_abst, detalle=detalle_abst)
                )
        else:
            mad_hasta = dia - dt.timedelta(days=DIAS_MADUREZ)
            mad_desde = mad_hasta - dt.timedelta(days=DIAS_VENTANA_MADURA - 1)
            for r in REGLAS_REPLAY:
                estados_sim, mapa_sim = _aplica_deltas_simulados(estados, deltas_por_regla[r])
                if estados_sim is None:
                    absts_por_regla[r].append(
                        AbstencionReplay(
                            dia=dia,
                            regla=r,
                            motivo="limites_sin_capacidad",
                            detalle="presupuesto simulado no positivo tras delta acumulado",
                        )
                    )
                    continue
                res_dia = _evalua_regla_dia(
                    dia=dia,
                    regla=r,
                    moneda=moneda_esperada,
                    ventana_madura_desde=mad_desde,
                    ventana_madura_hasta=mad_hasta,
                    ultimos_7=ultimos_7,
                    estados=estados_sim,
                    politica=pol,
                    evidencia_consumida=ev_consumida[r],
                )
                if isinstance(res_dia, MovimientoReplay):
                    movs_por_regla[r].append(res_dia)
                    deltas = deltas_por_regla[r]
                    deltas[res_dia.donante_id] = q_centavos(
                        deltas.get(res_dia.donante_id, Decimal("0.00")) - res_dia.monto
                    )
                    deltas[res_dia.receptora_id] = q_centavos(
                        deltas.get(res_dia.receptora_id, Decimal("0.00")) + res_dia.monto
                    )
                    mapa_sim[res_dia.donante_id] = res_dia.donante_despues
                    mapa_sim[res_dia.receptora_id] = res_dia.receptora_despues
                else:
                    absts_por_regla[r].append(res_dia)
                finales_por_regla[r] = mapa_sim
        dia += dt.timedelta(days=1)

    return ResumenReplay(
        grupo_id=grupo_id,
        plataforma=plataforma,
        moneda=moneda_esperada,
        nombre_base=nombre_base,
        desde=desde,
        hasta=hasta,
        motivo="ok",
        regla_inicial="subutilizacion",
        politica=pol,
        por_regla={
            r: ResultadoRegla(
                regla=r,
                movimientos=tuple(movs_por_regla[r]),
                abstenciones=tuple(absts_por_regla[r]),
                presupuestos_finales=finales_por_regla[r] or None,
            )
            for r in REGLAS_REPLAY
        },
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tools.auto05_replay", description=__doc__)
    parser.add_argument(
        "--piloto",
        type=Path,
        default=Path("docs/evidencia/auto-05/medicion/piloto.json"),
        help="ruta de piloto.json generado por tools.auto05_mide",
    )
    parser.add_argument(
        "--salida",
        type=Path,
        default=Path("docs/evidencia/auto-05/medicion/replay.json"),
        help="archivo de salida replay.json",
    )
    parser.add_argument(
        "--hoy",
        type=dt.date.fromisoformat,
        default=None,
        help="fecha base D en UTC YYYY-MM-DD (default: fecha UTC de Postgres)",
    )
    args = parser.parse_args(argv)

    doc_piloto = json.loads(args.piloto.read_text(encoding="utf-8"))
    grupo_id = doc_piloto.get("grupo_id")
    politica = politica_desde_piloto(doc_piloto)

    try:
        conn = conecta_solo_lectura()
    except OrbitDbError as exc:
        print(f"error de base: {exc}", file=sys.stderr)
        return 1

    try:
        hoy = args.hoy or conn.execute(_SQL_NOW).fetchone()[0].astimezone(dt.UTC).date()
        hasta = hoy - dt.timedelta(days=DIAS_MADUREZ)
        desde = hoy - dt.timedelta(days=DIAS_DESDE_REPLAY)
        resumen = replay(conn, grupo_id=grupo_id, desde=desde, hasta=hasta, politica=politica)
    finally:
        conn.close()

    args.salida.parent.mkdir(parents=True, exist_ok=True)
    args.salida.write_text(
        json.dumps(resumen.como_dict(), ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    print(
        json.dumps(
            {
                "grupo_id": resumen.grupo_id,
                "desde": resumen.desde.isoformat(),
                "hasta": resumen.hasta.isoformat(),
                "motivo": resumen.motivo,
                "movimientos_subutilizacion": len(resumen.por_regla["subutilizacion"].movimientos),
                "movimientos_mal_acos": len(resumen.por_regla["mal_acos"].movimientos),
            },
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
