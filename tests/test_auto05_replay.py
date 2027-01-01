"""Pruebas de medicion y replay historico read-only de AUTO-05 (AUTO05-01)."""

from __future__ import annotations

import datetime as dt
import json
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from tools.auto05_mide import (
    CampanaMedida,
    GrupoMedido,
    conecta_solo_lectura,
    inspecciona_fuente_pacing,
    mide_grupos,
    selecciona_piloto,
)
from tools.auto05_mide import (
    main as mide_main,
)
from tools.auto05_replay import (
    main as replay_main,
)
from tools.auto05_replay import (
    replay,
)

D = Decimal


def _ts(fecha: dt.date, hora: int = 8) -> dt.datetime:
    return dt.datetime(fecha.year, fecha.month, fecha.day, hora, 0, tzinfo=dt.UTC)


@dataclass
class _Res:
    filas: list[tuple[Any, ...]]

    def fetchall(self) -> list[tuple[Any, ...]]:
        return list(self.filas)

    def fetchone(self) -> tuple[Any, ...] | None:
        return self.filas[0] if self.filas else None


class ConexionBitemporalFalsa:
    """Base en memoria con tablas reales y filtrado bitemporal por `observed_at`."""

    def __init__(
        self,
        *,
        grupos: list[dict[str, Any]],
        campanas: list[dict[str, Any]],
        configs: list[dict[str, Any]],
        metricas: list[dict[str, Any]],
        goals: list[dict[str, Any]] | None = None,
        ciclos: list[dict[str, Any]] | None = None,
        config_versions: list[dict[str, Any]] | None = None,
        ajustes: list[dict[str, Any]] | None = None,
        margenes_plataforma: list[dict[str, Any]] | None = None,
        ingest_runs: list[dict[str, Any]] | None = None,
        tablas_publicas: list[str] | None = None,
        ubicacion_evals: int = 0,
        ahora: dt.datetime | None = None,
    ) -> None:
        self.grupos = list(grupos)
        self.campanas = list(campanas)
        self.configs = list(configs)
        self.metricas = list(metricas)
        self.goals = list(goals or [])
        self.ciclos = list(ciclos or [])
        self.config_versions = list(
            config_versions
            or [
                {
                    "id": 1,
                    "created_at": dt.datetime(2026, 8, 1, 0, 0, tzinfo=dt.UTC),
                    "settings": {
                        "ads_target_acos_pct_amazon_mx": 25,
                        "ads_target_acos_pct_amazon_us": 25,
                    },
                }
            ]
        )
        self.ajustes = list(ajustes or [])
        self.margenes_plataforma = list(margenes_plataforma or [])
        self.ingest_runs = list(ingest_runs or [])
        self.tablas_publicas = list(
            tablas_publicas
            or [
                "ads_metric_observation",
                "ads_campana_config_observation",
                "campana_grupo",
                "campana_grupo_rol",
                "campana_ajuste",
            ]
        )
        self.ubicacion_evals = ubicacion_evals
        self.ahora = ahora or dt.datetime(2026, 12, 14, 1, 0, tzinfo=dt.UTC)
        self.consultas: list[tuple[str, Any]] = []

    def __enter__(self) -> ConexionBitemporalFalsa:
        return self

    def __exit__(self, *_exc: object) -> None:
        return None

    def close(self) -> None:
        return None

    def _campanas_por_id(self) -> dict[int, dict[str, Any]]:
        return {c["campana_id"]: c for c in self.campanas}

    def execute(self, sql: str, params: Any = ()) -> _Res:
        self.consultas.append((sql, params))
        s = " ".join(sql.split())
        low = s.lower()

        if any(
            tok in low for tok in ("insert ", "update ", "delete ", "create ", "drop ", "alter ")
        ):
            raise AssertionError(f"escritura prohibida en herramienta read-only: {s}")

        if "hojas_json as" in low and "ult_ciclos as" in low:
            cids = set(params[0])
            plats = set(params[1])
            ult = max(self.config_versions, key=lambda x: x["id"])
            gls = [
                {
                    "scope": gl["scope"],
                    "platform": gl.get("platform"),
                    "ad_entity_id": gl.get("ad_entity_id"),
                    "target_acos_pct": (
                        None if gl.get("target_acos_pct") is None else str(gl["target_acos_pct"])
                    ),
                    "enabled": gl.get("enabled", True),
                    "mode": gl.get("mode", "live"),
                }
                for gl in self.goals
                if gl["scope"] == "platform" or gl.get("ad_entity_id") in cids
            ]
            ult_por_plat: dict[str, dict[str, Any]] = {}
            for cy in sorted(self.ciclos, key=lambda x: x["id"]):
                if cy["platform"] in plats:
                    ult_por_plat[cy["platform"]] = {
                        "id": cy["id"],
                        "platform": cy["platform"],
                        "notes": cy["notes"],
                    }
            return _Res([(ult["id"], ult["settings"], gls, list(ult_por_plat.values()), [])])

        if "tabs as (" in low and "intr as (" in low:
            ult = max(self.config_versions, key=lambda x: x["id"])
            tabs = [
                t
                for t in sorted(self.tablas_publicas)
                if any(k in t.lower() for k in ("ams", "stream", "intradia", "pacing", "hourly"))
            ]
            por_src: dict[str, list[dict[str, Any]]] = {}
            for ir in self.ingest_runs:
                if any(k in ir["source"] for k in ("amazon_ads", "ams", "stream", "pacing")):
                    por_src.setdefault(ir["source"], []).append(ir)
            runs = [
                {
                    "source": src,
                    "total": len(items),
                    "ok": sum(1 for i in items if i.get("ok", True)),
                    "min_st": min(i["started_at"] for i in items).isoformat(),
                    "max_st": max(i["started_at"] for i in items).isoformat(),
                    "max_fin": max(
                        i.get("finished_at", i["started_at"]) for i in items
                    ).isoformat(),
                }
                for src, items in sorted(por_src.items())
            ]
            por_plat: dict[str, list[dict[str, Any]]] = {}
            camp_idx = self._campanas_por_id()
            for m in self.metricas:
                c = camp_idx.get(m["ad_entity_id"])
                if c is not None and c["plataforma"] in ("amazon_mx", "amazon_us"):
                    por_plat.setdefault(c["plataforma"], []).append(m)
            intr = []
            for plat, items in sorted(por_plat.items()):
                mismo = sum(
                    1
                    for m in items
                    if m["observed_at"].astimezone(dt.UTC).date() == m["metric_date"]
                )
                horas_7d = len(
                    {
                        m["observed_at"]
                        .astimezone(dt.UTC)
                        .replace(minute=0, second=0, microsecond=0)
                        for m in items
                        if m["observed_at"] >= self.ahora - dt.timedelta(days=7)
                    }
                )
                intr.append(
                    {
                        "platform": plat,
                        "mismo_dia_utc": mismo,
                        "max_metric_date": max(m["metric_date"] for m in items).isoformat(),
                        "max_observed_at": max(m["observed_at"] for m in items).isoformat(),
                        "horas_distintas_7d": horas_7d,
                    }
                )
            por_clase: dict[tuple[str, str], list[dict[str, Any]]] = {}
            for aj in self.ajustes:
                por_clase.setdefault((aj["platform"], aj["clase"]), []).append(aj)
            aj_items = [
                {
                    "plataforma": plat,
                    "clase": clase,
                    "total": len(items),
                    "confirmados": sum(1 for i in items if i.get("confirmado_el") is not None),
                }
                for (plat, clase), items in sorted(por_clase.items())
            ]
            return _Res([(ult["settings"], tabs, runs, intr, aj_items, 0, self.ubicacion_evals)])

        if "from config_version" in low and "created_at <=" in low:
            tope = params[0]
            filas = [
                (v["id"], v["created_at"], v["settings"])
                for v in sorted(self.config_versions, key=lambda x: (x["created_at"], x["id"]))
                if v["created_at"] <= tope
            ]
            return _Res(filas)

        if "from config_version" in low:
            ult = max(self.config_versions, key=lambda x: x["id"])
            return _Res([(ult["id"], ult["settings"])])

        if "from campana_grupo g" in low and "join campana_grupo_rol r" in low:
            filtro_gid = params[0] if params else None
            grupos_idx = {g["grupo_id"]: g for g in self.grupos}
            ult_cfg: dict[int, dict[str, Any]] = {}
            for cfg in sorted(self.configs, key=lambda x: (x["observed_at"], x["id"])):
                ult_cfg[cfg["ad_entity_id"]] = cfg
            aj_por_cid: dict[int, tuple[int, int]] = {}
            for aj in self.ajustes:
                if aj["clase"] == "presupuesto":
                    ok_c, pend_c = aj_por_cid.get(aj["campana_id"], (0, 0))
                    if aj.get("confirmado_el") is not None:
                        aj_por_cid[aj["campana_id"]] = (ok_c + 1, pend_c)
                    else:
                        aj_por_cid[aj["campana_id"]] = (ok_c, pend_c + 1)
            filas = []
            for c in sorted(self.campanas, key=lambda x: (x["grupo_id"], x["campana_id"])):
                if filtro_gid is not None and c["grupo_id"] != filtro_gid:
                    continue
                g = grupos_idx[c["grupo_id"]]
                cfg = ult_cfg.get(c["campana_id"])
                aj_ok, aj_pend = aj_por_cid.get(c["campana_id"], (0, 0))
                filas.append(
                    (
                        g["grupo_id"],
                        g["plataforma"],
                        g["tipo_producto"],
                        g["nombre_base"],
                        g["target_acos_pct"],
                        c["rol"],
                        c["campana_id"],
                        c["external_id"],
                        c["nombre"],
                        c["estado"],
                        cfg["id"] if cfg else None,
                        cfg["presupuesto_diario"] if cfg else None,
                        cfg["presupuesto_moneda"] if cfg else None,
                        cfg["observed_at"] if cfg else None,
                        cfg.get("estrategia_puja") if cfg else None,
                        cfg.get("fuera_de_amazon") if cfg else None,
                        aj_ok,
                        aj_pend,
                    )
                )
            return _Res(filas)

        if "from ads_campana_config_observation" in low:
            cids = set(params[0])
            tope = params[1]
            filas = [
                (
                    cfg["ad_entity_id"],
                    cfg["id"],
                    cfg["observed_at"],
                    cfg["presupuesto_diario"],
                    cfg["presupuesto_moneda"],
                )
                for cfg in sorted(
                    self.configs, key=lambda x: (x["ad_entity_id"], x["observed_at"], x["id"])
                )
                if cfg["ad_entity_id"] in cids and cfg["observed_at"] <= tope
            ]
            return _Res(filas)

        if (
            "from ads_metric_observation" in low
            and "observed_at <=" in low
            and "distinct on" not in low
        ):
            cids = set(params[0])
            desde_m, hasta_m, tope_obs = params[1], params[2], params[3]
            filas = [
                (
                    m["ad_entity_id"],
                    m["metric_date"],
                    m["observed_at"],
                    m["metric_currency"],
                    m["cost"],
                    m["ad_revenue"],
                    m["orders"],
                )
                for m in sorted(
                    self.metricas,
                    key=lambda x: (x["ad_entity_id"], x["metric_date"], x["observed_at"]),
                )
                if m["ad_entity_id"] in cids
                and desde_m <= m["metric_date"] <= hasta_m
                and m["observed_at"] <= tope_obs
            ]
            return _Res(filas)

        if "from ads_metric_observation" in low and "distinct on" in low:
            cids = set(params[0])
            desde_m, hasta_m = params[1], params[2]
            tope_obs = params[3] if len(params) > 3 else None
            ult: dict[tuple[int, dt.date], dict[str, Any]] = {}
            for m in sorted(self.metricas, key=lambda x: x["observed_at"]):
                if m["ad_entity_id"] not in cids:
                    continue
                if not (desde_m <= m["metric_date"] <= hasta_m):
                    continue
                if tope_obs is not None and m["observed_at"] > tope_obs:
                    continue
                ult[(m["ad_entity_id"], m["metric_date"])] = m
            filas = [
                (
                    m["ad_entity_id"],
                    m["metric_date"],
                    m["metric_currency"],
                    m["cost"],
                    m["ad_revenue"],
                    m["orders"],
                    m["observed_at"],
                )
                for _k, m in sorted(ult.items())
            ]
            return _Res(filas)

        if "from ads_optimizer_goal" in low:
            cids = set(params[0])
            filas = [
                (
                    gl["scope"],
                    gl.get("platform"),
                    gl.get("ad_entity_id"),
                    gl.get("target_acos_pct"),
                    gl.get("enabled", True),
                    gl.get("mode", "live"),
                )
                for gl in self.goals
                if gl["scope"] == "platform" or gl.get("ad_entity_id") in cids
            ]
            return _Res(filas)

        if "from optimizer_cycle" in low:
            plat = params[0]
            tope = params[1] if len(params) > 1 else None
            filas = [
                (cy["id"], cy["started_at"], cy["notes"])
                for cy in sorted(self.ciclos, key=lambda x: x["id"])
                if cy["platform"] == plat and (tope is None or cy["started_at"] <= tope)
            ]
            return _Res(filas)

        if "from v_target_margen_plataforma" in low:
            filas = [
                {
                    "platform": mp["platform"],
                    "ventana_desde": mp["ventana_desde"],
                    "ventana_hasta": mp["ventana_hasta"],
                    "margen_neto_pct": mp["margen_neto_pct"],
                    "margen_vigente_pct": mp["margen_vigente_pct"],
                    "cobertura_vigente": mp["cobertura_vigente"],
                    "dias_con_venta": mp["dias_con_venta"],
                    "moneda": mp["moneda"],
                    "ledger_fresco_at": mp.get("ledger_fresco_at"),
                    "venta_total": mp.get("venta_total"),
                }
                for mp in self.margenes_plataforma
            ]
            return _Res(filas)

        if "from target_acos_ciclo" in low:
            return _Res([])

        if "from campana_ajuste" in low and "group by" in low:
            if not params:
                por_clase: dict[tuple[str, str], list[dict[str, Any]]] = {}
                for aj in self.ajustes:
                    por_clase.setdefault((aj["platform"], aj["clase"]), []).append(aj)
                return _Res(
                    [
                        (
                            plat,
                            clase,
                            len(items),
                            sum(1 for i in items if i.get("confirmado_el") is not None),
                        )
                        for (plat, clase), items in sorted(por_clase.items())
                    ]
                )
            cids = set(params[0])
            por_cid: dict[int, list[dict[str, Any]]] = {}
            for aj in self.ajustes:
                if aj["campana_id"] in cids and aj["clase"] == "presupuesto":
                    por_cid.setdefault(aj["campana_id"], []).append(aj)
            return _Res(
                [
                    (
                        cid,
                        sum(1 for i in items if i.get("confirmado_el") is not None),
                        sum(1 for i in items if i.get("confirmado_el") is None),
                    )
                    for cid, items in sorted(por_cid.items())
                ]
            )

        if "from information_schema.tables" in low:
            return _Res([(t,) for t in sorted(self.tablas_publicas)])

        if "from ingest_run" in low:
            por_src: dict[str, list[dict[str, Any]]] = {}
            for ir in self.ingest_runs:
                por_src.setdefault(ir["source"], []).append(ir)
            return _Res(
                [
                    (
                        src,
                        len(items),
                        sum(1 for i in items if i.get("ok", True)),
                        min(i["started_at"] for i in items),
                        max(i["started_at"] for i in items),
                        max(i.get("finished_at", i["started_at"]) for i in items),
                    )
                    for src, items in sorted(por_src.items())
                ]
            )

        if "from ads_metric_observation" in low and "mismo_dia_utc" in low:
            por_plat: dict[str, list[dict[str, Any]]] = {}
            camp_idx = self._campanas_por_id()
            for m in self.metricas:
                c = camp_idx.get(m["ad_entity_id"])
                if c is None:
                    continue
                por_plat.setdefault(c["plataforma"], []).append(m)
            filas = []
            for plat, items in sorted(por_plat.items()):
                mismo = sum(
                    1
                    for m in items
                    if m["observed_at"].astimezone(dt.UTC).date() == m["metric_date"]
                )
                max_md = max(m["metric_date"] for m in items)
                max_obs = max(m["observed_at"] for m in items)
                horas_7d = len(
                    {
                        m["observed_at"]
                        .astimezone(dt.UTC)
                        .replace(minute=0, second=0, microsecond=0)
                        for m in items
                        if m["observed_at"] >= self.ahora - dt.timedelta(days=7)
                    }
                )
                filas.append((plat, mismo, max_md, max_obs, horas_7d))
            return _Res(filas)

        if "from decision where kind = 'budget'" in low:
            return _Res([(0,)])

        if "from ubicacion_evaluacion" in low:
            return _Res([(self.ubicacion_evals,)])

        if "select now()" in low:
            return _Res([(self.ahora,)])

        if "from ad_entity c" in low and "campana_grupo_rol" in low and "is null" in low:
            return _Res([])

        raise AssertionError(f"consulta no esperada en stub: {s}")


def _siembra_par(
    *,
    grupo_id: int,
    plataforma: str,
    moneda: str,
    rec_id: int,
    don_id: int,
    rec_presup: Decimal,
    don_presup: Decimal,
    desde: dt.date,
    hasta: dt.date,
    rec_gasto_dia: Decimal,
    rec_venta_dia: Decimal,
    rec_pedidos_dia: int,
    don_gasto_dia: Decimal,
    don_venta_dia: Decimal,
    don_pedidos_dia: int,
    config_el: dt.datetime,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    grupo = {
        "grupo_id": grupo_id,
        "plataforma": plataforma,
        "tipo_producto": "kit_arras",
        "nombre_base": f"G{grupo_id}",
        "target_acos_pct": D("20.00"),
    }
    campanas = [
        {
            "grupo_id": grupo_id,
            "plataforma": plataforma,
            "rol": "category_exact",
            "campana_id": rec_id,
            "external_id": f"ext-{rec_id}",
            "nombre": f"G{grupo_id}-REC",
            "estado": "ENABLED",
        },
        {
            "grupo_id": grupo_id,
            "plataforma": plataforma,
            "rol": "auto_discovery",
            "campana_id": don_id,
            "external_id": f"ext-{don_id}",
            "nombre": f"G{grupo_id}-DON",
            "estado": "ENABLED",
        },
    ]
    configs = [
        {
            "id": rec_id * 10,
            "ad_entity_id": rec_id,
            "observed_at": config_el,
            "presupuesto_diario": rec_presup,
            "presupuesto_moneda": moneda,
            "estrategia_puja": "LEGACY_FOR_SALES",
            "fuera_de_amazon": None,
        },
        {
            "id": don_id * 10,
            "ad_entity_id": don_id,
            "observed_at": config_el,
            "presupuesto_diario": don_presup,
            "presupuesto_moneda": moneda,
            "estrategia_puja": "LEGACY_FOR_SALES",
            "fuera_de_amazon": None,
        },
    ]
    metricas: list[dict[str, Any]] = []
    dia = desde
    while dia <= hasta:
        obs = _ts(dia + dt.timedelta(days=1), 8)
        metricas.append(
            {
                "ad_entity_id": rec_id,
                "metric_date": dia,
                "observed_at": obs,
                "metric_currency": moneda,
                "cost": rec_gasto_dia,
                "ad_revenue": rec_venta_dia,
                "orders": rec_pedidos_dia,
            }
        )
        metricas.append(
            {
                "ad_entity_id": don_id,
                "metric_date": dia,
                "observed_at": obs,
                "metric_currency": moneda,
                "cost": don_gasto_dia,
                "ad_revenue": don_venta_dia,
                "orders": don_pedidos_dia,
            }
        )
        dia += dt.timedelta(days=1)
    return grupo, campanas, configs, metricas


def test_replay_no_lectura_futura_y_conserva_moneda():
    """La observacion corregida despues del corte no cambia el replay.
    Un grupo MXN nunca compensa uno USD."""
    inicio_datos = dt.date(2026, 9, 20)
    corte_desde = dt.date(2026, 11, 5)
    corte_hasta = dt.date(2026, 11, 10)
    cfg_el = dt.datetime(2026, 10, 1, 6, 0, tzinfo=dt.UTC)

    g_mx, c_mx, cfg_mx, m_mx = _siembra_par(
        grupo_id=1,
        plataforma="amazon_mx",
        moneda="MXN",
        rec_id=101,
        don_id=102,
        rec_presup=D("100.05"),
        don_presup=D("200.03"),
        desde=inicio_datos,
        hasta=corte_hasta,
        rec_gasto_dia=D("96.00"),
        rec_venta_dia=D("600.00"),
        rec_pedidos_dia=1,
        don_gasto_dia=D("40.00"),
        don_venta_dia=D("300.00"),
        don_pedidos_dia=1,
        config_el=cfg_el,
    )
    g_us, c_us, cfg_us, m_us = _siembra_par(
        grupo_id=2,
        plataforma="amazon_us",
        moneda="USD",
        rec_id=201,
        don_id=202,
        rec_presup=D("10.01"),
        don_presup=D("20.01"),
        desde=inicio_datos,
        hasta=corte_hasta,
        rec_gasto_dia=D("9.50"),
        rec_venta_dia=D("80.00"),
        rec_pedidos_dia=1,
        don_gasto_dia=D("4.00"),
        don_venta_dia=D("30.00"),
        don_pedidos_dia=1,
        config_el=cfg_el,
    )
    conn = ConexionBitemporalFalsa(
        grupos=[g_mx, g_us],
        campanas=c_mx + c_us,
        configs=cfg_mx + cfg_us,
        metricas=m_mx + m_us,
    )

    antes_mx = replay(conn, grupo_id=1, desde=corte_desde, hasta=corte_hasta)
    antes_us = replay(conn, grupo_id=2, desde=corte_desde, hasta=corte_hasta)

    assert antes_mx.moneda == "MXN"
    assert antes_us.moneda == "USD"
    movs_mx = antes_mx.por_regla["subutilizacion"].movimientos
    movs_us = antes_us.por_regla["subutilizacion"].movimientos
    assert len(movs_mx) >= 1
    assert len(movs_us) >= 1
    for mov in movs_mx:
        assert mov.moneda == "MXN"
        assert mov.donante_id == 102
        assert mov.receptora_id == 101
        assert isinstance(mov.monto, Decimal)
        assert mov.total_antes == D("300.08")
        assert mov.total_despues == D("300.08")
        assert mov.donante_despues + mov.receptora_despues == D("300.08")
    for mov in movs_us:
        assert mov.moneda == "USD"
        assert mov.donante_id == 202
        assert mov.receptora_id == 201
        assert mov.total_antes == D("30.02")
        assert mov.total_despues == D("30.02")

    # Inserta correcciones tardias (despues de corte_hasta) en metricas y presupuesto.
    despues_del_corte = _ts(corte_hasta + dt.timedelta(days=1), 9)
    for d_corr in (dt.date(2026, 10, 20), dt.date(2026, 11, 4), dt.date(2026, 11, 9)):
        conn.metricas.append(
            {
                "ad_entity_id": 101,
                "metric_date": d_corr,
                "observed_at": despues_del_corte,
                "metric_currency": "MXN",
                "cost": D("1.00"),
                "ad_revenue": D("0.00"),
                "orders": 0,
            }
        )
    conn.configs.append(
        {
            "id": 9999,
            "ad_entity_id": 101,
            "observed_at": despues_del_corte,
            "presupuesto_diario": D("999.00"),
            "presupuesto_moneda": "MXN",
            "estrategia_puja": "LEGACY_FOR_SALES",
            "fuera_de_amazon": None,
        }
    )

    despues_mx = replay(conn, grupo_id=1, desde=corte_desde, hasta=corte_hasta)
    assert despues_mx == antes_mx

    # Tambien una correccion posterior al dia intermedio (d+1) no altera ese dia intermedio.
    dia_objetivo = corte_desde
    corr_dia_siguiente = _ts(dia_objetivo + dt.timedelta(days=1), 9)
    conn.metricas.append(
        {
            "ad_entity_id": 101,
            "metric_date": dia_objetivo - dt.timedelta(days=12),
            "observed_at": corr_dia_siguiente,
            "metric_currency": "MXN",
            "cost": D("9999.00"),
            "ad_revenue": D("1.00"),
            "orders": 0,
        }
    )
    solo_dia_antes = replay(conn, grupo_id=1, desde=dia_objetivo, hasta=dia_objetivo)
    assert solo_dia_antes.por_regla["subutilizacion"].movimientos[0] == movs_mx[0]


def test_seleccion_exige_total_conocido_y_un_par_elegible():
    """Sin presupuesto de una campana activa el grupo queda fuera.
    Sin receptora topada o donante subutilizada no hay piloto."""
    hasta = dt.date(2026, 12, 4)
    desde = hasta - dt.timedelta(days=29)
    cfg_el = dt.datetime(2026, 10, 1, 6, 0, tzinfo=dt.UTC)

    # Caso 1: falta presupuesto en una campana activa -> total desconocido -> sin piloto.
    g1, c1, cfg1, m1 = _siembra_par(
        grupo_id=10,
        plataforma="amazon_mx",
        moneda="MXN",
        rec_id=1001,
        don_id=1002,
        rec_presup=D("300.00"),
        don_presup=D("200.00"),
        desde=desde,
        hasta=hasta,
        rec_gasto_dia=D("290.00"),
        rec_venta_dia=D("2000.00"),
        rec_pedidos_dia=2,
        don_gasto_dia=D("30.00"),
        don_venta_dia=D("200.00"),
        don_pedidos_dia=1,
        config_el=cfg_el,
    )
    cfg1_incompleta = [cfg for cfg in cfg1 if cfg["ad_entity_id"] != 1002]
    conn_sin_total = ConexionBitemporalFalsa(
        grupos=[g1], campanas=c1, configs=cfg1_incompleta, metricas=m1
    )
    med_sin_total = mide_grupos(conn_sin_total, hasta=hasta)
    assert len(med_sin_total) == 1
    assert med_sin_total[0].total_conocido is False
    assert med_sin_total[0].presupuesto_total is None
    assert med_sin_total[0].cobertura_config == D("0.5000")
    piloto_sin_total = selecciona_piloto(med_sin_total)
    assert piloto_sin_total.grupo_id is None
    assert piloto_sin_total.estado_seleccion == "sin_piloto"

    # Caso 2: presupuestos completos pero sin receptora topada -> sin piloto.
    g2, c2, cfg2, m2 = _siembra_par(
        grupo_id=20,
        plataforma="amazon_mx",
        moneda="MXN",
        rec_id=2001,
        don_id=2002,
        rec_presup=D("300.00"),
        don_presup=D("200.00"),
        desde=desde,
        hasta=hasta,
        rec_gasto_dia=D("120.00"),
        rec_venta_dia=D("1200.00"),
        rec_pedidos_dia=2,
        don_gasto_dia=D("20.00"),
        don_venta_dia=D("200.00"),
        don_pedidos_dia=1,
        config_el=cfg_el,
    )
    conn_sin_rec = ConexionBitemporalFalsa(grupos=[g2], campanas=c2, configs=cfg2, metricas=m2)
    piloto_sin_rec = selecciona_piloto(mide_grupos(conn_sin_rec, hasta=hasta))
    assert piloto_sin_rec.grupo_id is None

    # Caso 3: receptora topada rentable pero sin donante subutilizada -> sin piloto.
    g3, c3, cfg3, m3 = _siembra_par(
        grupo_id=30,
        plataforma="amazon_mx",
        moneda="MXN",
        rec_id=3001,
        don_id=3002,
        rec_presup=D("300.00"),
        don_presup=D("200.00"),
        desde=desde,
        hasta=hasta,
        rec_gasto_dia=D("290.00"),
        rec_venta_dia=D("2000.00"),
        rec_pedidos_dia=2,
        don_gasto_dia=D("170.00"),
        don_venta_dia=D("1000.00"),
        don_pedidos_dia=1,
        config_el=cfg_el,
    )
    conn_sin_don = ConexionBitemporalFalsa(grupos=[g3], campanas=c3, configs=cfg3, metricas=m3)
    piloto_sin_don = selecciona_piloto(mide_grupos(conn_sin_don, hasta=hasta))
    assert piloto_sin_don.grupo_id is None

    # Caso 4: receptora topada pero con mal ACoS (40% > 25%) -> sin piloto.
    g4, c4, cfg4, m4 = _siembra_par(
        grupo_id=40,
        plataforma="amazon_mx",
        moneda="MXN",
        rec_id=4001,
        don_id=4002,
        rec_presup=D("300.00"),
        don_presup=D("200.00"),
        desde=desde,
        hasta=hasta,
        rec_gasto_dia=D("290.00"),
        rec_venta_dia=D("725.00"),
        rec_pedidos_dia=2,
        don_gasto_dia=D("20.00"),
        don_venta_dia=D("200.00"),
        don_pedidos_dia=1,
        config_el=cfg_el,
    )
    conn_mal_acos = ConexionBitemporalFalsa(grupos=[g4], campanas=c4, configs=cfg4, metricas=m4)
    piloto_mal_acos = selecciona_piloto(mide_grupos(conn_mal_acos, hasta=hasta))
    assert piloto_mal_acos.grupo_id is None

    # Caso 5: grupo completo con receptora topada rentable y donante subutilizada -> elegido.
    g5, c5, cfg5, m5 = _siembra_par(
        grupo_id=50,
        plataforma="amazon_mx",
        moneda="MXN",
        rec_id=5001,
        don_id=5002,
        rec_presup=D("300.00"),
        don_presup=D("200.00"),
        desde=desde,
        hasta=hasta,
        rec_gasto_dia=D("290.00"),
        rec_venta_dia=D("2000.00"),
        rec_pedidos_dia=2,
        don_gasto_dia=D("20.00"),
        don_venta_dia=D("200.00"),
        don_pedidos_dia=1,
        config_el=cfg_el,
    )
    conn_ok = ConexionBitemporalFalsa(
        grupos=[g1, g2, g3, g4, g5],
        campanas=c1 + c2 + c3 + c4 + c5,
        configs=cfg1_incompleta + cfg2 + cfg3 + cfg4 + cfg5,
        metricas=m1 + m2 + m3 + m4 + m5,
    )
    grupos_medidos = mide_grupos(conn_ok, hasta=hasta)
    assert all(isinstance(g, GrupoMedido) for g in grupos_medidos)
    piloto = selecciona_piloto(grupos_medidos)
    assert piloto.grupo_id == 50
    assert piloto.plataforma == "amazon_mx"
    assert piloto.moneda == "MXN"
    assert piloto.estado_seleccion == "seleccionado"
    assert piloto.presupuesto_total == D("500.00")
    assert piloto.limites is not None
    assert piloto.limites["max_total_grupo"] == {"valor": "500.00", "moneda": "MXN"}
    assert set(piloto.limites["piso_y_techo_por_campana"]) == {"5001", "5002"}


def test_null_en_metrica_contamina_solo_su_campo():
    """Un NULL en orders no contamina gasto/venta/ACoS; un NULL en ad_revenue
    no contamina gasto/pedidos/dias_topados; un NULL en cost no contamina venta/pedidos."""
    hasta = dt.date(2026, 12, 4)
    desde = hasta - dt.timedelta(days=29)
    cfg_el = dt.datetime(2026, 10, 1, 6, 0, tzinfo=dt.UTC)
    grupo = {
        "grupo_id": 7,
        "plataforma": "amazon_mx",
        "tipo_producto": "kit_arras",
        "nombre_base": "Nulls",
        "target_acos_pct": D("20.00"),
    }
    campanas = [
        {
            "grupo_id": 7,
            "plataforma": "amazon_mx",
            "rol": "category_exact",
            "campana_id": 701,
            "external_id": "e-701",
            "nombre": "NullOrders",
            "estado": "ENABLED",
        },
        {
            "grupo_id": 7,
            "plataforma": "amazon_mx",
            "rol": "category_phrase",
            "campana_id": 702,
            "external_id": "e-702",
            "nombre": "NullRev",
            "estado": "ENABLED",
        },
        {
            "grupo_id": 7,
            "plataforma": "amazon_mx",
            "rol": "auto_discovery",
            "campana_id": 703,
            "external_id": "e-703",
            "nombre": "NullCost",
            "estado": "ENABLED",
        },
    ]
    configs = [
        {
            "id": cid,
            "ad_entity_id": cid,
            "observed_at": cfg_el,
            "presupuesto_diario": D("100.00"),
            "presupuesto_moneda": "MXN",
        }
        for cid in (701, 702, 703)
    ]
    metricas: list[dict[str, Any]] = []
    dia = desde
    while dia <= hasta:
        obs = _ts(dia + dt.timedelta(days=1), 8)
        metricas.append(
            {
                "ad_entity_id": 701,
                "metric_date": dia,
                "observed_at": obs,
                "metric_currency": "MXN",
                "cost": D("95.00"),
                "ad_revenue": D("500.00"),
                "orders": None if dia == hasta else 1,
            }
        )
        metricas.append(
            {
                "ad_entity_id": 702,
                "metric_date": dia,
                "observed_at": obs,
                "metric_currency": "MXN",
                "cost": D("50.00"),
                "ad_revenue": None if dia == hasta else D("250.00"),
                "orders": 1,
            }
        )
        metricas.append(
            {
                "ad_entity_id": 703,
                "metric_date": dia,
                "observed_at": obs,
                "metric_currency": "MXN",
                "cost": None if dia == hasta else D("40.00"),
                "ad_revenue": D("200.00"),
                "orders": 2,
            }
        )
        dia += dt.timedelta(days=1)

    conn = ConexionBitemporalFalsa(
        grupos=[grupo], campanas=campanas, configs=configs, metricas=metricas
    )
    med = mide_grupos(conn, hasta=hasta)[0]
    por_id: dict[int, CampanaMedida] = {c.campana_id: c for c in med.campanas}

    # 701: orders NULL solo contamina pedidos_30d.
    c701 = por_id[701]
    assert c701.pedidos_30d is None
    assert c701.gasto_30d == D("2850.00")
    assert c701.venta_30d == D("15000.00")
    assert c701.acos_maduro_pct == D("19.00")
    assert c701.dias_topados_7d == 7

    # 702: ad_revenue NULL solo contamina venta_30d y acos_maduro_pct.
    c702 = por_id[702]
    assert c702.venta_30d is None
    assert c702.acos_maduro_pct is None
    assert c702.gasto_30d == D("1500.00")
    assert c702.pedidos_30d == 30
    assert c702.utilizacion_30d == D("0.5000")

    # 703: cost NULL contamina gasto/acos/utilizacion/topados, pero conserva venta y pedidos.
    c703 = por_id[703]
    assert c703.gasto_30d is None
    assert c703.acos_maduro_pct is None
    assert c703.utilizacion_30d is None
    assert c703.dias_topados_7d is None
    assert c703.venta_30d == D("6000.00")
    assert c703.pedidos_30d == 60


def test_replay_sin_piloto_devuelve_movimientos_vacios():
    """Con grupo_id=None escribe movimientos vacios y motivo sin_piloto."""
    conn = ConexionBitemporalFalsa(grupos=[], campanas=[], configs=[], metricas=[])
    res = replay(conn, grupo_id=None, desde=dt.date(2026, 9, 15), hasta=dt.date(2026, 12, 4))
    assert res.grupo_id is None
    assert res.motivo == "sin_piloto"
    assert res.movimientos == ()
    assert res.por_regla["subutilizacion"].movimientos == ()
    assert res.por_regla["mal_acos"].movimientos == ()
    assert conn.consultas == []


def test_replay_separa_subutilizacion_y_mal_acos_y_no_duplica_evidencia():
    """subutilizacion elige la donante subutilizada; mal_acos elige solo la de
    ACoS sobre target; evidencia identica consecutiva no duplica movimientos."""
    inicio = dt.date(2026, 9, 20)
    desde = dt.date(2026, 11, 5)
    hasta = dt.date(2026, 11, 7)
    cfg_el = dt.datetime(2026, 10, 1, 6, 0, tzinfo=dt.UTC)
    grupo = {
        "grupo_id": 2,
        "plataforma": "amazon_mx",
        "tipo_producto": "kit_arras",
        "nombre_base": "AC",
        "target_acos_pct": D("20.00"),
    }
    campanas = [
        {
            "grupo_id": 2,
            "plataforma": "amazon_mx",
            "rol": "category_exact",
            "campana_id": 145,
            "external_id": "e-145",
            "nombre": "REC",
            "estado": "ENABLED",
        },
        {
            "grupo_id": 2,
            "plataforma": "amazon_mx",
            "rol": "auto_discovery",
            "campana_id": 150,
            "external_id": "e-150",
            "nombre": "DON-SUB",
            "estado": "ENABLED",
        },
        {
            "grupo_id": 2,
            "plataforma": "amazon_mx",
            "rol": "category_phrase",
            "campana_id": 147,
            "external_id": "e-147",
            "nombre": "DON-ACOS",
            "estado": "ENABLED",
        },
    ]
    configs = [
        {
            "id": cid,
            "ad_entity_id": cid,
            "observed_at": cfg_el,
            "presupuesto_diario": D("300.00"),
            "presupuesto_moneda": "MXN",
        }
        for cid in (145, 150, 147)
    ]
    metricas: list[dict[str, Any]] = []
    dia = inicio
    while dia <= hasta:
        obs = _ts(dia + dt.timedelta(days=1), 8)
        # Receptora: topada (290/300), ACoS 10% <= 25%.
        metricas.append(
            {
                "ad_entity_id": 145,
                "metric_date": dia,
                "observed_at": obs,
                "metric_currency": "MXN",
                "cost": D("290.00"),
                "ad_revenue": D("2900.00"),
                "orders": 2,
            }
        )
        # Donante subutilizada rentable: util 10% (30/300), ACoS 10% <= 25%.
        metricas.append(
            {
                "ad_entity_id": 150,
                "metric_date": dia,
                "observed_at": obs,
                "metric_currency": "MXN",
                "cost": D("30.00"),
                "ad_revenue": D("300.00"),
                "orders": 1,
            }
        )
        # Donante solo mal ACoS: util 80% (240/300, NO subutilizada), ACoS 48% > 25%.
        metricas.append(
            {
                "ad_entity_id": 147,
                "metric_date": dia,
                "observed_at": obs,
                "metric_currency": "MXN",
                "cost": D("240.00"),
                "ad_revenue": D("500.00"),
                "orders": 1,
            }
        )
        dia += dt.timedelta(days=1)

    conn = ConexionBitemporalFalsa(
        grupos=[grupo], campanas=campanas, configs=configs, metricas=metricas
    )
    res = replay(conn, grupo_id=2, desde=desde, hasta=hasta)

    assert res.regla_inicial == "subutilizacion"
    movs_sub = res.por_regla["subutilizacion"].movimientos
    movs_acos = res.por_regla["mal_acos"].movimientos
    assert len(movs_sub) == 3
    assert len(movs_acos) == 3
    assert {m.donante_id for m in movs_sub} == {150}
    assert {m.donante_id for m in movs_acos} == {147}
    assert all(m.total_antes == D("900.00") and m.total_despues == D("900.00") for m in movs_sub)
    assert all(m.total_antes == D("900.00") and m.total_despues == D("900.00") for m in movs_acos)

    # Si se vuelve a evaluar la misma evidencia ya consumida, abstiene sin duplicar.
    from tools.auto05_replay import (
        AbstencionReplay,
        MovimientoReplay,
        PoliticaReplay,
        _EstadoCampanaDia,
        _evalua_regla_dia,
    )

    consumidas: set[str] = set()
    estados_rep = [
        _EstadoCampanaDia(
            campana_id=145,
            presupuesto=D("300.00"),
            moneda="MXN",
            dias_topados_7d=7,
            dias_subutilizacion_7d=0,
            utilizacion_7d=D("0.9600"),
            gasto_30d=D("8700.00"),
            venta_30d=D("87000.00"),
            pedidos_30d=60,
            acos_30d_pct=D("10.00"),
            target_pct=D("25.00"),
        ),
        _EstadoCampanaDia(
            campana_id=150,
            presupuesto=D("300.00"),
            moneda="MXN",
            dias_topados_7d=0,
            dias_subutilizacion_7d=7,
            utilizacion_7d=D("0.1000"),
            gasto_30d=D("900.00"),
            venta_30d=D("9000.00"),
            pedidos_30d=30,
            acos_30d_pct=D("10.00"),
            target_pct=D("25.00"),
        ),
    ]
    primero = _evalua_regla_dia(
        dia=desde,
        regla="subutilizacion",
        moneda="MXN",
        ventana_madura_desde=dt.date(2026, 9, 27),
        ventana_madura_hasta=dt.date(2026, 10, 26),
        ultimos_7=[dt.date(2026, 10, 29) + dt.timedelta(days=i) for i in range(7)],
        estados=estados_rep,
        politica=PoliticaReplay(),
        evidencia_consumida=consumidas,
    )
    segundo = _evalua_regla_dia(
        dia=desde + dt.timedelta(days=1),
        regla="subutilizacion",
        moneda="MXN",
        ventana_madura_desde=dt.date(2026, 9, 27),
        ventana_madura_hasta=dt.date(2026, 10, 26),
        ultimos_7=[dt.date(2026, 10, 29) + dt.timedelta(days=i) for i in range(7)],
        estados=estados_rep,
        politica=PoliticaReplay(),
        evidencia_consumida=consumidas,
    )
    assert isinstance(primero, MovimientoReplay)
    assert isinstance(segundo, AbstencionReplay)
    assert segundo.motivo == "evidencia_ya_consumida"


def test_conexion_solo_lectura_usa_read_only_y_no_lee_secretos(monkeypatch):
    """La herramienta exige ORBIT_DSN_READ del entorno y abre transaccion READ ONLY."""
    monkeypatch.delenv("ORBIT_DSN_READ", raising=False)
    with pytest.raises(SystemExit, match="ORBIT_DSN_READ"):
        conecta_solo_lectura()

    monkeypatch.setenv("ORBIT_DSN_READ", "postgresql://orbit_read:clave@127.0.0.1:5432/orbit")
    captura: dict[str, Any] = {"sql": []}

    class _ConnFalsa:
        autocommit = True

        def execute(self, sql: str, params: Any = ()):
            captura["sql"].append(sql)
            return _Res([])

        def close(self) -> None:
            return None

    def _fake_connect(dsn: str, **kwargs: Any):
        captura["dsn"] = dsn
        captura["kwargs"] = kwargs
        return _ConnFalsa()

    monkeypatch.setattr("tools.auto05_mide.connect", _fake_connect)
    conn = conecta_solo_lectura()
    assert conn.autocommit is False
    assert "default_transaction_read_only=on" in captura["kwargs"].get("options", "")
    assert any("SET TIME ZONE 'UTC'" in q for q in captura["sql"])
    assert any("READ ONLY" in q.upper() for q in captura["sql"])


def test_pacing_sin_fuente_cuando_solo_hay_ingesta_diaria():
    """Sin tablas AMS/Stream ni filas intradia en Amazon, pacing_estado=sin_fuente."""
    ahora = dt.datetime(2026, 12, 14, 1, 30, tzinfo=dt.UTC)
    conn = ConexionBitemporalFalsa(
        grupos=[],
        campanas=[
            {
                "grupo_id": 1,
                "plataforma": "amazon_mx",
                "rol": "category_exact",
                "campana_id": 145,
                "external_id": "e-145",
                "nombre": "AC",
                "estado": "ENABLED",
            }
        ],
        configs=[],
        metricas=[
            {
                "ad_entity_id": 145,
                "metric_date": dt.date(2026, 12, 12),
                "observed_at": dt.datetime(2026, 12, 13, 8, 15, tzinfo=dt.UTC),
                "metric_currency": "MXN",
                "cost": D("291.63"),
                "ad_revenue": D("0.00"),
                "orders": 0,
            }
        ],
        ingest_runs=[
            {
                "source": "amazon_ads_reports_v3",
                "ok": True,
                "started_at": dt.datetime(2026, 12, 13, 8, 10, tzinfo=dt.UTC),
                "finished_at": dt.datetime(2026, 12, 13, 8, 15, tzinfo=dt.UTC),
            }
        ],
        ahora=ahora,
    )
    fuente = inspecciona_fuente_pacing(conn, ahora_utc=ahora)
    assert fuente["pacing_estado"] == "sin_fuente"
    assert fuente["fuente"] is None
    assert fuente["dia_perfil_y_zona_iana"]["amazon_mx"]["zona_iana"] == "America/Mexico_City"
    assert fuente["dia_perfil_y_zona_iana"]["amazon_us"]["zona_iana"] == "America/Los_Angeles"
    assert fuente["moneda"] == {"amazon_mx": "MXN", "amazon_us": "USD"}


def test_cli_auto05_mide_y_replay_escriben_artefactos_json(monkeypatch, tmp_path: Path):
    """Las dos herramientas escriben los 5 JSON esperados de forma reproducible."""
    hasta = dt.date(2026, 12, 4)
    desde_datos = dt.date(2026, 9, 10)
    cfg_el = dt.datetime(2026, 10, 11, 6, 46, tzinfo=dt.UTC)
    g, c, cfg, m = _siembra_par(
        grupo_id=2,
        plataforma="amazon_mx",
        moneda="MXN",
        rec_id=145,
        don_id=150,
        rec_presup=D("300.00"),
        don_presup=D("317.26"),
        desde=desde_datos,
        hasta=hasta,
        rec_gasto_dia=D("290.00"),
        rec_venta_dia=D("2500.00"),
        rec_pedidos_dia=2,
        don_gasto_dia=D("15.00"),
        don_venta_dia=D("150.00"),
        don_pedidos_dia=1,
        config_el=cfg_el,
    )
    conn = ConexionBitemporalFalsa(
        grupos=[g],
        campanas=c,
        configs=cfg,
        metricas=m,
        ahora=dt.datetime(2026, 12, 14, 1, 0, tzinfo=dt.UTC),
    )

    monkeypatch.setattr("tools.auto05_mide.conecta_solo_lectura", lambda *_a, **_k: conn)
    monkeypatch.setattr("tools.auto05_replay.conecta_solo_lectura", lambda *_a, **_k: conn)

    assert mide_main(["--salida", str(tmp_path), "--hasta", "2026-12-04"]) == 0
    for nombre in ("grupos.json", "cobertura.json", "piloto.json", "pacing_fuente.json"):
        assert (tmp_path / nombre).is_file()

    piloto_doc = json.loads((tmp_path / "piloto.json").read_text(encoding="utf-8"))
    assert piloto_doc["grupo_id"] == 2
    assert piloto_doc["plataforma"] == "amazon_mx"

    assert (
        replay_main(
            [
                "--piloto",
                str(tmp_path / "piloto.json"),
                "--salida",
                str(tmp_path / "replay.json"),
                "--hoy",
                "2026-12-14",
            ]
        )
        == 0
    )
    replay_doc = json.loads((tmp_path / "replay.json").read_text(encoding="utf-8"))
    assert replay_doc["grupo_id"] == 2
    assert replay_doc["desde"] == "2026-09-15"
    assert replay_doc["hasta"] == "2026-12-04"
    assert replay_doc["regla_inicial"] == "subutilizacion"
    assert len(replay_doc["por_regla"]["subutilizacion"]["movimientos"]) > 0


def test_replay_arrastra_presupuesto_simulado_y_ejercita_piso_y_techo():
    """El dia 2 parte del presupuesto simulado del dia 1 y respeta techo, piso y aislamiento."""
    from tools.auto05_replay import LimiteCampana, PoliticaReplay

    inicio = dt.date(2026, 9, 20)
    desde = dt.date(2026, 11, 5)
    hasta = dt.date(2026, 11, 7)
    cfg_el = dt.datetime(2026, 10, 1, 6, 0, tzinfo=dt.UTC)

    # Caso A: techo de receptora (300 -> 330 -> 340 y dia 3 limites_sin_capacidad).
    g_a, c_a, cfg_a, m_a = _siembra_par(
        grupo_id=11,
        plataforma="amazon_mx",
        moneda="MXN",
        rec_id=145,
        don_id=150,
        rec_presup=D("300.00"),
        don_presup=D("317.26"),
        desde=inicio,
        hasta=hasta,
        rec_gasto_dia=D("290.00"),
        rec_venta_dia=D("2500.00"),
        rec_pedidos_dia=2,
        don_gasto_dia=D("15.00"),
        don_venta_dia=D("150.00"),
        don_pedidos_dia=1,
        config_el=cfg_el,
    )
    conn_a = ConexionBitemporalFalsa(grupos=[g_a], campanas=c_a, configs=cfg_a, metricas=m_a)
    pol_techo = PoliticaReplay(
        max_cambio_pct=D("0.10"),
        max_cambio_abs_por_moneda={"MXN": D("50.00")},
        max_movimiento_grupo=D("50.00"),
        max_total_grupo=D("617.26"),
        piso_y_techo_por_campana={
            145: LimiteCampana(piso=D("150.00"), techo=D("340.00")),
            150: LimiteCampana(piso=D("158.63"), techo=D("475.89")),
        },
    )
    res_a = replay(conn_a, grupo_id=11, desde=desde, hasta=hasta, politica=pol_techo)
    sub_a = res_a.por_regla["subutilizacion"]
    assert len(sub_a.movimientos) == 2
    assert sub_a.movimientos[0].donante_antes == D("317.26")
    assert sub_a.movimientos[0].donante_despues == D("287.26")
    assert sub_a.movimientos[0].receptora_antes == D("300.00")
    assert sub_a.movimientos[0].receptora_despues == D("330.00")
    assert sub_a.movimientos[0].monto == D("30.00")
    # Dia 2 parte de 287.26 / 330.00 y queda acotado por el techo 340.00 (solo 10.00).
    assert sub_a.movimientos[1].donante_antes == D("287.26")
    assert sub_a.movimientos[1].donante_despues == D("277.26")
    assert sub_a.movimientos[1].receptora_antes == D("330.00")
    assert sub_a.movimientos[1].receptora_despues == D("340.00")
    assert sub_a.movimientos[1].monto == D("10.00")
    assert all(
        m.total_antes == D("617.26") and m.total_despues == D("617.26") for m in sub_a.movimientos
    )
    # Dia 3 con receptora en techo 340.00 abstiene por limites_sin_capacidad.
    assert len(sub_a.abstenciones) == 1
    assert sub_a.abstenciones[0].dia == hasta
    assert sub_a.abstenciones[0].motivo == "limites_sin_capacidad"

    # Caso B: piso de donante e independencia de deltas entre subutilizacion y mal_acos.
    grupo_b = {
        "grupo_id": 12,
        "plataforma": "amazon_mx",
        "tipo_producto": "kit_arras",
        "nombre_base": "Pisos",
        "target_acos_pct": D("20.00"),
    }
    campanas_b = [
        {
            "grupo_id": 12,
            "plataforma": "amazon_mx",
            "rol": "category_exact",
            "campana_id": 501,
            "external_id": "e-501",
            "nombre": "REC",
            "estado": "ENABLED",
        },
        {
            "grupo_id": 12,
            "plataforma": "amazon_mx",
            "rol": "auto_discovery",
            "campana_id": 502,
            "external_id": "e-502",
            "nombre": "DON-SUB",
            "estado": "ENABLED",
        },
        {
            "grupo_id": 12,
            "plataforma": "amazon_mx",
            "rol": "category_phrase",
            "campana_id": 503,
            "external_id": "e-503",
            "nombre": "DON-ACOS",
            "estado": "ENABLED",
        },
    ]
    configs_b = [
        {
            "id": cid,
            "ad_entity_id": cid,
            "observed_at": cfg_el,
            "presupuesto_diario": D("300.00") if cid == 501 else D("200.00"),
            "presupuesto_moneda": "MXN",
        }
        for cid in (501, 502, 503)
    ]
    metricas_b: list[dict[str, Any]] = []
    dia = inicio
    while dia <= hasta:
        obs = _ts(dia + dt.timedelta(days=1), 8)
        metricas_b.extend(
            [
                {
                    "ad_entity_id": 501,
                    "metric_date": dia,
                    "observed_at": obs,
                    "metric_currency": "MXN",
                    "cost": D("290.00"),
                    "ad_revenue": D("2900.00"),
                    "orders": 2,
                },
                {
                    "ad_entity_id": 502,
                    "metric_date": dia,
                    "observed_at": obs,
                    "metric_currency": "MXN",
                    "cost": D("20.00"),
                    "ad_revenue": D("200.00"),
                    "orders": 1,
                },
                {
                    "ad_entity_id": 503,
                    "metric_date": dia,
                    "observed_at": obs,
                    "metric_currency": "MXN",
                    "cost": D("160.00"),
                    "ad_revenue": D("320.00"),
                    "orders": 1,
                },
            ]
        )
        dia += dt.timedelta(days=1)

    conn_b = ConexionBitemporalFalsa(
        grupos=[grupo_b], campanas=campanas_b, configs=configs_b, metricas=metricas_b
    )
    pol_piso = PoliticaReplay(
        max_cambio_pct=D("0.10"),
        max_cambio_abs_por_moneda={"MXN": D("50.00")},
        max_movimiento_grupo=D("50.00"),
        max_total_grupo=D("700.00"),
        piso_y_techo_por_campana={
            501: LimiteCampana(piso=D("150.00"), techo=D("450.00")),
            502: LimiteCampana(piso=D("170.00"), techo=D("300.00")),
            503: LimiteCampana(piso=D("165.00"), techo=D("300.00")),
        },
    )
    res_b = replay(conn_b, grupo_id=12, desde=desde, hasta=hasta, politica=pol_piso)
    sub_b = res_b.por_regla["subutilizacion"]
    mal_b = res_b.por_regla["mal_acos"]

    assert [m.monto for m in sub_b.movimientos] == [D("20.00"), D("10.00")]
    assert sub_b.movimientos[1].donante_antes == D("180.00")
    assert sub_b.movimientos[1].donante_despues == D("170.00")
    assert sub_b.abstenciones[0].motivo == "limites_sin_capacidad"

    assert [m.monto for m in mal_b.movimientos] == [D("20.00"), D("15.00")]
    assert mal_b.movimientos[1].donante_antes == D("180.00")
    assert mal_b.movimientos[1].donante_despues == D("165.00")
    assert mal_b.movimientos[1].receptora_antes == D("320.00")
    assert mal_b.movimientos[1].receptora_despues == D("335.00")
    assert mal_b.abstenciones[0].motivo == "limites_sin_capacidad"


def test_parse_target_ciclo_solo_acepta_procedencia_margen_plataforma():
    """Una nota de ciclo sin procedencia margen_plataforma no entra como target_margen."""
    from tools.auto05_replay import _parse_target_ciclo

    nota_valida = json.dumps(
        {"target": {"target_aplicado": "24.50", "procedencia": "margen_plataforma"}}
    )
    nota_sin_proc = json.dumps({"target": {"target_aplicado": "18.00", "procedencia": None}})
    nota_otra_proc = json.dumps(
        {"target": {"target_aplicado": "18.00", "procedencia": "setting_plataforma"}}
    )
    assert _parse_target_ciclo(nota_valida) == D("24.50")
    assert _parse_target_ciclo(nota_sin_proc) is None
    assert _parse_target_ciclo(nota_otra_proc) is None
