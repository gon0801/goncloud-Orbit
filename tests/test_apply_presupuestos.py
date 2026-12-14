"""Tests de aplicacion, reconciliacion, reversa y concurrencia de presupuestos (AUTO05-05).

Cubre la matriz completa de fallos sobre PostgreSQL real (puerto exclusivo) y
transporte HTTP simulado, sin tocar Amazon real:
- Donante primero, replay sin doble PUT y cota <= 1 PUT / <= 1 readback por intento.
- Timeout en donante/receptora, reconciliacion solo lectura (0 PUT) y reanudacion.
- Lote abierto bloquea evidencia nueva hasta estado terminal.
- 401/403 sin efectos (rechazado terminal + evidencia consumida) y con efecto previo
  (compensacion_pendiente, nunca reanuda el original al recuperar acceso).
- cambio_total: autorizacion vigente, un solo uso, vencimiento frena PUT (no
  reconciliacion ni reversa), precedencia frente a redistribucion, apertura tras cierre.
- Orden posterior unificado manual/automatico (desempate timestamp, prioridad, id).
- Lectura viva conjunta (cero PUT si receptora alterada), individual (cambio_externo),
  ausente/ilegal (cero PUT) y candado campana/presupuesto retenido durante HTTP.
- Cambio a off/shadow entre donante y receptora impide siguiente intento y PUT.
- Reversa completa y parcial: reduce receptora primero, no supera total_antes,
  respeta cambio posterior, ejecuta en off sin abrir politica y nunca en shadow.
- Endpoint admin POST /api/ads-optimizer/presupuesto-lote/{lote_id}/revertir con
  roles reales app_admin (solo autoriza) y app_decide (crea y aplica reversa 1:1).
- CLI presupuesto-recupera y presupuesto-ciclo con cliente_presupuesto y bids off.
- Migracion 0112 y reversa preservan grants y triggers de AUTO-04.
"""

from __future__ import annotations

import datetime as dt
import json
import threading
import uuid
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql as pgsql
from psycopg.conninfo import make_conninfo
from test_schema import _postgres_obligatorio_ausente

from app import apply_presupuestos, cli, cycle
from app.ads.campana_config import ConfigCampana
from app.ads.client import AdsApiError, AdsAuthError
from app.apply import Aplicador
from app.main import app as fastapi_app
from app.optimizer.presupuesto import Dinero, PoliticaPresupuesto
from app.optimizer.temporada_config import CampanaTopada
from app.presupuesto_io import (
    DecisionPresupuesto,
    estado_lotes,
    revision_config_campana,
)
from tests.helpers.pg import db_desde_template

_ANCLA = dt.datetime(2026, 12, 13, 12, 0, tzinfo=dt.UTC)
_OBS_CFG = dt.datetime(2026, 11, 1, 8, 0, tzinfo=dt.UTC)
_OBS_MET = dt.datetime(2026, 12, 13, 6, 0, tzinfo=dt.UTC)
_W_INI = dt.date(2026, 11, 4)
_W_FIN = dt.date(2026, 12, 3)

_RAIZ = Path(__file__).resolve().parents[1]
_MIG_0112 = _RAIZ / "migrations" / "0112_auto05_presupuesto.sql"
_REV_0112 = _RAIZ / "migrations" / "0112_reversa_auto05_presupuesto.sql"

_skip_db = pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN",
)


def _siembra_escenario(
    conn: psycopg.Connection,
    *,
    platform: str = "amazon_mx",
    bids_mode: str = "off",
    presup_plat_mode: str = "live",
    presup_grupo_mode: str = "live",
    con_metricas_ayer: bool = True,
    tercera_campana: Decimal | None = None,
) -> dict[str, Any]:
    moneda = "USD" if platform == "amazon_us" else "MXN"
    run_s = conn.execute(
        "INSERT INTO ingest_run (source, ok, started_at, finished_at)"
        " VALUES ('amazon_ads_structure_v2', true, %s, %s) RETURNING id",
        (_ANCLA - dt.timedelta(hours=2), _ANCLA - dt.timedelta(hours=1)),
    ).fetchone()[0]
    conn.execute(
        "INSERT INTO ads_listado_plataforma (ingest_run_id, platform,"
        " ad_groups_recibidos, product_ads_recibidos, product_ads_sin_grupo)"
        " VALUES (%s, %s::platform, 2, 2, 0)",
        (run_s, platform),
    )
    run_m = conn.execute(
        "INSERT INTO ingest_run (source, ok, started_at, finished_at)"
        " VALUES ('amazon_ads_reports_v3', true, %s, %s) RETURNING id",
        (_ANCLA - dt.timedelta(hours=3), _ANCLA - dt.timedelta(hours=2)),
    ).fetchone()[0]
    conn.execute(
        "INSERT INTO fabrica_lote (lote, platform, tipo_producto, nombre_base, go_literal,"
        " huella, plan, modo_goal, estado)"
        " VALUES ('lote-ap-1', %s::platform, 'collar', 'AP', 'CREAR', 'h-ap-1',"
        " '{}'::jsonb, 'shadow', 'applied')",
        (platform,),
    )
    grupo_id = conn.execute(
        "INSERT INTO campana_grupo (platform, tipo_producto, nombre_base, lote,"
        " target_acos_pct, target_derivado_pct, fraccion, target_procedencia, go_literal)"
        " VALUES (%s::platform, 'collar', 'AP', 'lote-ap-1', 27.37, 27.37, 0.50,"
        " 'margen_plataforma', 'CREAR') RETURNING id",
        (platform,),
    ).fetchone()[0]

    specs: list[tuple[str, str, Decimal, Decimal, Decimal, int]] = [
        ("category_exact", "ap-rec", Decimal("100.05"), Decimal("98.00"), Decimal("800.00"), 3),
        ("auto_discovery", "ap-don", Decimal("200.03"), Decimal("10.00"), Decimal("100.00"), 1),
    ]
    if tercera_campana is not None:
        specs.append(
            ("category_broad", "ap-ter", tercera_campana, Decimal("40.00"), Decimal("200.00"), 1)
        )

    cids: list[int] = []
    cfgs: list[int] = []
    exts: list[str] = []
    for rol, ext, presup, gasto_d, venta_d, ped_d in specs:
        cid = conn.execute(
            "INSERT INTO ad_entity (platform, kind, external_id, name)"
            " VALUES (%s::platform, 'campaign', %s, %s) RETURNING id",
            (platform, ext, ext),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO ad_entity_state (ad_entity_id, status, synced_at)"
            " VALUES (%s, 'ENABLED', %s)",
            (cid, _OBS_CFG),
        )
        cfg_id = conn.execute(
            "INSERT INTO ads_campana_config_observation (ad_entity_id, observed_at,"
            " presupuesto_diario, presupuesto_moneda, estrategia_puja)"
            " VALUES (%s, %s, %s, %s::currency, 'LEGACY_FOR_SALES') RETURNING id",
            (cid, _OBS_CFG, presup, moneda),
        ).fetchone()[0]
        ag_id = conn.execute(
            "INSERT INTO ad_entity (platform, kind, external_id, parent_id)"
            " VALUES (%s::platform, 'ad_group', %s, %s) RETURNING id",
            (platform, f"{ext}-ag", cid),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO ad_entity_state (ad_entity_id, status, synced_at)"
            " VALUES (%s, 'ENABLED', %s)",
            (ag_id, _OBS_CFG),
        )
        conn.execute(
            "INSERT INTO campana_grupo_rol (grupo_id, rol, ad_entity_id, ad_group_ad_entity_id)"
            " VALUES (%s, %s::campana_rol, %s, %s)",
            (grupo_id, rol, cid, ag_id),
        )
        for off in range(30):
            dia = _W_INI + dt.timedelta(days=off)
            conn.execute(
                "INSERT INTO ads_metric_observation (ad_entity_id, metric_date, observed_at,"
                " metric_currency, cost, ad_revenue, orders, clicks, impressions, ingest_run_id)"
                " VALUES (%s, %s, %s, %s::currency, %s, %s, %s, 10, 200, %s)",
                (cid, dia, _OBS_MET, moneda, gasto_d, venta_d, ped_d, run_m),
            )
        kw_id = conn.execute(
            "INSERT INTO ad_entity (platform, kind, external_id, parent_id,"
            " match_type, keyword_text)"
            " VALUES (%s::platform, 'keyword', %s, %s, 'EXACT', %s) RETURNING id",
            (platform, f"{ext}-kw", ag_id, f"kw {ext}"),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO ad_entity_state (ad_entity_id, status, current_bid, bid_currency,"
            " synced_at) VALUES (%s, 'ENABLED', 5.00, %s::currency, %s)",
            (kw_id, moneda, _OBS_CFG),
        )
        if con_metricas_ayer:
            for d_off in range(1, 11):
                dia = _ANCLA.date() - dt.timedelta(days=d_off)
                conn.execute(
                    "INSERT INTO ads_metric_observation (ad_entity_id, metric_date, observed_at,"
                    " metric_currency, cost, ad_revenue, orders, clicks, impressions,"
                    " ingest_run_id)"
                    " VALUES (%s, %s, %s, %s::currency, 5.00, 50.00, 1, 5, 100, %s)",
                    (kw_id, dia, _OBS_MET, moneda, run_m),
                )
        cids.append(cid)
        cfgs.append(cfg_id)
        exts.append(ext)

    conn.execute(
        "INSERT INTO ads_optimizer_goal (scope, platform, target_acos_pct, bid_floor,"
        " bid_ceiling, bid_currency, enabled, mode)"
        " VALUES ('platform', %s::platform, 27.37, 1.00, 45.00, %s::currency, true, %s)",
        (platform, moneda, bids_mode if bids_mode != "off" else "shadow"),
    )
    settings: dict[str, Any] = {
        "ads_optimizer_mode": bids_mode,
        f"ads_target_acos_{platform}": "27.37",
        f"ads_bid_politica_{platform}": "niveles_v3",
    }
    if presup_plat_mode != "off":
        settings[f"ads_presupuesto_{platform}"] = presup_plat_mode
    if presup_grupo_mode != "off":
        settings[f"ads_presupuesto_grupo_{grupo_id}"] = presup_grupo_mode
    cv = conn.execute(
        "INSERT INTO config_version (label, settings) VALUES ('ap-init', %s::jsonb) RETURNING id",
        (json.dumps(settings),),
    ).fetchone()[0]
    conn.commit()

    pisos = {
        cids[0]: (Dinero(Decimal("50.00"), moneda), Dinero(Decimal("300.00"), moneda)),
        cids[1]: (Dinero(Decimal("100.00"), moneda), Dinero(Decimal("400.00"), moneda)),
    }
    if len(cids) > 2:
        pisos[cids[2]] = (Dinero(Decimal("20.00"), moneda), Dinero(Decimal("300.00"), moneda))

    pol = PoliticaPresupuesto(
        topada=CampanaTopada(pct=Decimal("0.90"), dias=5),
        min_pedidos_maduros=5,
        max_antiguedad_evidencia=dt.timedelta(hours=48),
        ventana_utilizacion_dias=7,
        dias_subutilizacion_min=5,
        max_utilizacion_donante=Decimal("0.70"),
        max_cambio_pct=Decimal("0.10"),
        max_cambio_abs_por_moneda={
            "MXN": Dinero(Decimal("50.00"), "MXN"),
            "USD": Dinero(Decimal("5.00"), "USD"),
        },
        piso_y_techo_por_campana=pisos,
        max_movimiento_grupo=Dinero(Decimal("50.00"), moneda),
        max_total_grupo=Dinero(Decimal("500.00"), moneda),
    )
    return {
        "grupo_id": grupo_id,
        "receptora": cids[0],
        "donante": cids[1],
        "tercera": cids[2] if len(cids) > 2 else None,
        "ext_receptora": exts[0],
        "ext_donante": exts[1],
        "ext_tercera": exts[2] if len(exts) > 2 else None,
        "cfg_receptora": cfgs[0],
        "cfg_donante": cfgs[1],
        "cfg_tercera": cfgs[2] if len(cfgs) > 2 else None,
        "cv": cv,
        "moneda": moneda,
        "platform": platform,
        "politica": pol,
        "run_m": run_m,
    }


def _parcha_politica(monkeypatch, env: dict[str, Any]) -> None:
    from app import cycle_presupuesto

    monkeypatch.setattr(
        cycle_presupuesto,
        "carga_politica_para_grupo",
        lambda grupo_id, settings=None: env["politica"] if grupo_id == env["grupo_id"] else None,
    )


def _cambia_modo(
    conn: psycopg.Connection,
    *,
    platform: str,
    grupo_id: int,
    modo_plat: str,
    modo_grupo: str,
    bids_mode: str = "off",
    label: str = "cambio-modo",
) -> int:
    settings: dict[str, Any] = {
        "ads_optimizer_mode": bids_mode,
        f"ads_target_acos_{platform}": "27.37",
        f"ads_bid_politica_{platform}": "niveles_v3",
    }
    if modo_plat != "off":
        settings[f"ads_presupuesto_{platform}"] = modo_plat
    if modo_grupo != "off":
        settings[f"ads_presupuesto_grupo_{grupo_id}"] = modo_grupo
    cv = conn.execute(
        "INSERT INTO config_version (label, settings) VALUES (%s, %s::jsonb) RETURNING id",
        (label, json.dumps(settings)),
    ).fetchone()[0]
    conn.commit()
    return int(cv)


class ClienteSimuladoAmazon:
    """Simulador de cliente Amazon SP (/sp/campaigns/list + PUT /sp/campaigns)."""

    def __init__(
        self,
        remoto: dict[str, Decimal | dict[str, Any] | None],
        *,
        on_list=None,
        on_put=None,
    ) -> None:
        self.remoto: dict[str, Any] = dict(remoto)
        self.on_list = on_list
        self.on_put = on_put
        self.puts: list[tuple[str, dict[str, Any]]] = []
        self.lists: list[list[str]] = []

    def _item_de(self, ext: str) -> dict[str, Any] | None:
        val = self.remoto.get(ext)
        if val is None:
            return None
        if isinstance(val, dict):
            return {"campaignId": ext, **val}
        return {
            "campaignId": ext,
            "state": "ENABLED",
            "budget": {"budget": float(val), "budgetType": "DAILY"},
            "dynamicBidding": {"strategy": "LEGACY_FOR_SALES"},
        }

    def list_sellado(self, path: str, payload: dict[str, Any]) -> httpx.Response:
        ids = [str(x) for x in (payload.get("campaignIdFilter") or {}).get("include") or []]
        self.lists.append(ids)
        if self.on_list is not None:
            override = self.on_list(ids, self)
            if override is not None:
                return override
        campanas = [it for ext in ids if (it := self._item_de(ext)) is not None]
        return httpx.Response(200, json={"campaigns": campanas})

    def ajustar_campana(self, externa: str, cuerpo: dict[str, Any]) -> httpx.Response:
        ext = str(externa)
        self.puts.append((ext, dict(cuerpo)))
        if self.on_put is not None:
            override = self.on_put(ext, cuerpo, self)
            if override is not None:
                return override
        nuevo = Decimal(str(cuerpo["budget"]["budget"])).quantize(Decimal("0.01"))
        actual = self.remoto.get(ext)
        if isinstance(actual, dict):
            actual = dict(actual)
            actual["budget"] = {"budget": float(nuevo), "budgetType": "DAILY"}
            self.remoto[ext] = actual
        else:
            self.remoto[ext] = nuevo
        return httpx.Response(207, json={"campaigns": [{"code": "200", "campaignId": ext}]})

    def close(self) -> None:
        pass


def _api_error(mensaje: str, status: int) -> AdsApiError:
    err = AdsApiError(mensaje)
    err.status = status
    return err


def _ciclo_cerrado_hoy(conn: psycopg.Connection, cuando: dt.datetime) -> int:
    cid = conn.execute(
        "INSERT INTO optimizer_cycle (mode, platform, status, finished_at)"
        " VALUES ('shadow', 'amazon_mx', 'done', %s) RETURNING id",
        (cuando,),
    ).fetchone()[0]
    conn.execute(
        "UPDATE optimizer_cycle SET decision_committed_at = %s WHERE id = %s", (cuando, cid)
    )
    conn.commit()
    return int(cid)


def _fabrica_simulada(cliente: ClienteSimuladoAmazon, llamadas: list[dict[str, Any]] | None = None):
    def _factory(conn, *, platform, cycle_id_ejecutor, owner, job_key, tick):
        if llamadas is not None:
            llamadas.append(
                {"event": "factory", "platform": platform, "cycle_id": cycle_id_ejecutor}
            )
        ap = Aplicador(
            conn,
            platform=platform,
            cycle_id_ejecutor=cycle_id_ejecutor,
            owner=owner,
            job_key=job_key,
            tick=tick,
            transport=httpx.MockTransport(lambda req: httpx.Response(200, json={})),
        )
        ap._cliente = lambda: cliente  # type: ignore[method-assign]
        return ap

    return _factory


def _crea_lote_live_manual(
    conn: psycopg.Connection,
    env: dict[str, Any],
    *,
    huella: str = "lote-live-1",
    tipo: str = "redistribucion",
    don_nuevo: Decimal = Decimal("190.03"),
    rec_nuevo: Decimal = Decimal("110.05"),
    decided_at: dt.datetime = _ANCLA,
    autorizacion_total_id: int | None = None,
    evidencia: str = "ev-1",
) -> tuple[int, int, int, int]:
    cycle_id = conn.execute(
        "INSERT INTO optimizer_cycle (mode, platform) VALUES ('live', %s::platform) RETURNING id",
        (env["platform"],),
    ).fetchone()[0]
    total_antes = Decimal("300.08")
    total_despues = don_nuevo + rec_nuevo
    lote_id = conn.execute(
        "INSERT INTO presupuesto_lote (huella, cycle_id, config_version_id, grupo_id,"
        " platform, moneda, tipo, modo_origen, evidencia_sha256, total_antes, total_despues,"
        " autorizacion_total_id)"
        " VALUES (%s, %s, %s, %s, %s::platform, %s::currency, %s, 'live', %s, %s, %s, %s)"
        " RETURNING id",
        (
            huella,
            cycle_id,
            env["cv"],
            env["grupo_id"],
            env["platform"],
            env["moneda"],
            tipo,
            evidencia,
            total_antes,
            total_despues,
            autorizacion_total_id,
        ),
    ).fetchone()[0]
    d_rec = conn.execute(
        "INSERT INTO decision (cycle_id, ad_entity_id, kind, decided_at, config_version_id,"
        " data_observed_at, window_start, window_end, old_value, new_value, value_currency,"
        " inputs, presupuesto_lote_id)"
        " VALUES (%s, %s, 'budget', %s, %s, %s, %s, %s, 100.05, %s, %s::currency, %s::jsonb, %s)"
        " RETURNING id",
        (
            cycle_id,
            env["receptora"],
            decided_at,
            env["cv"],
            _OBS_MET,
            _W_INI,
            _W_FIN,
            rec_nuevo,
            env["moneda"],
            json.dumps(
                {
                    "motor": "presupuesto",
                    "rol": "receptora",
                    "config_observation_id": env["cfg_receptora"],
                }
            ),
            lote_id,
        ),
    ).fetchone()[0]
    d_don = conn.execute(
        "INSERT INTO decision (cycle_id, ad_entity_id, kind, decided_at, config_version_id,"
        " data_observed_at, window_start, window_end, old_value, new_value, value_currency,"
        " inputs, presupuesto_lote_id)"
        " VALUES (%s, %s, 'budget', %s, %s, %s, %s, %s, 200.03, %s, %s::currency, %s::jsonb, %s)"
        " RETURNING id",
        (
            cycle_id,
            env["donante"],
            decided_at,
            env["cv"],
            _OBS_MET,
            _W_INI,
            _W_FIN,
            don_nuevo,
            env["moneda"],
            json.dumps(
                {
                    "motor": "presupuesto",
                    "rol": "donante",
                    "config_observation_id": env["cfg_donante"],
                }
            ),
            lote_id,
        ),
    ).fetchone()[0]
    conn.commit()
    return int(cycle_id), int(lote_id), int(d_don), int(d_rec)


@contextmanager
def _rol_login_temporal(conn_super: psycopg.Connection, dsn_base: str, grupo_rol: str):
    nombre = f"t_{grupo_rol}_{uuid.uuid4().hex[:8]}"
    clave = f"pw_{uuid.uuid4().hex[:12]}"
    conn_super.execute(
        pgsql.SQL("CREATE ROLE {} LOGIN PASSWORD {} IN ROLE {}").format(
            pgsql.Identifier(nombre),
            pgsql.Literal(clave),
            pgsql.Identifier(grupo_rol),
        )
    )
    conn_super.commit()
    dsn_rol = make_conninfo(dsn_base, user=nombre, password=clave)
    try:
        yield dsn_rol, nombre
    finally:
        try:
            conn_super.rollback()
            conn_super.execute(pgsql.SQL("DROP OWNED BY {}").format(pgsql.Identifier(nombre)))
            conn_super.execute(pgsql.SQL("DROP ROLE IF EXISTS {}").format(pgsql.Identifier(nombre)))
            conn_super.commit()
        except psycopg.Error:
            conn_super.rollback()


@_skip_db
def test_donante_primero_y_replay_sin_doble_put():
    """Lote 200.03 -> 190.03 y 100.05 -> 110.05 acumula exactamente dos PUT, donante primero."""
    with db_desde_template("orbit_ap_don") as (conn, dsn):
        env = _siembra_escenario(conn)
        # Aunque receptora se inserte antes que donante (id menor), donante DEBE ejecutarse primero.
        cycle_id, lote_id, _d_don, _d_rec = _crea_lote_live_manual(conn, env)
        cliente = ClienteSimuladoAmazon(
            {env["ext_donante"]: Decimal("200.03"), env["ext_receptora"]: Decimal("100.05")}
        )
        settings = conn.execute(
            "SELECT settings FROM config_version ORDER BY id DESC LIMIT 1"
        ).fetchone()[0]

        res = apply_presupuestos.aplica_presupuestos(
            conn,
            dsn=dsn,
            cliente=cliente,
            platform="amazon_mx",
            cycle_id=cycle_id,
            settings=settings,
        )
        assert res.aplicadas == 2
        assert len(cliente.puts) == 2
        assert cliente.puts[0][0] == env["ext_donante"]
        assert Decimal(str(cliente.puts[0][1]["budget"]["budget"])) == Decimal("190.03")
        assert cliente.puts[1][0] == env["ext_receptora"]
        assert Decimal(str(cliente.puts[1][1]["budget"]["budget"])) == Decimal("110.05")
        # Solo llave budget viaja en el PUT (nunca state ni dynamicBidding).
        assert all(set(body) == {"budget"} for _ext, body in cliente.puts)
        assert cliente.remoto[env["ext_donante"]] + cliente.remoto[env["ext_receptora"]] == Decimal(
            "300.08"
        )
        est = {e.lote_id: e for e in estado_lotes(conn, plataforma="amazon_mx")}[lote_id]
        assert est.estado == "confirmado"
        assert est.es_terminal is True

        # Replay: segunda llamada no manda ningun PUT adicional ni lectura innecesaria.
        puts_antes = len(cliente.puts)
        lists_antes = len(cliente.lists)
        res2 = apply_presupuestos.aplica_presupuestos(
            conn,
            dsn=dsn,
            cliente=cliente,
            platform="amazon_mx",
            cycle_id=cycle_id,
            settings=settings,
        )
        assert res2.aplicadas == 0
        assert len(cliente.puts) == puts_antes == 2
        assert len(cliente.lists) == lists_antes


@_skip_db
def test_timeout_reconcilia_y_reanuda_sin_reenvio():
    """Timeout en donante/receptora: GET confirma sin PUT y solo lo pendiente recibe PUT."""
    with db_desde_template("orbit_ap_to") as (conn, dsn):
        env = _siembra_escenario(conn)
        cycle_id, lote_id, d_don, d_rec = _crea_lote_live_manual(conn, env)
        settings = conn.execute(
            "SELECT settings FROM config_version ORDER BY id DESC LIMIT 1"
        ).fetchone()[0]

        # 1) Timeout en donante despues de que Amazon si aplico 190.03.
        def _timeout_donante(ext, cuerpo, cli):
            if ext == env["ext_donante"]:
                cli.remoto[ext] = Decimal("190.03")
                raise httpx.ReadTimeout("timeout simulado tras PUT donante")
            return None

        cliente = ClienteSimuladoAmazon(
            {env["ext_donante"]: Decimal("200.03"), env["ext_receptora"]: Decimal("100.05")},
            on_put=_timeout_donante,
        )
        apply_presupuestos.aplica_presupuestos(
            conn,
            dsn=dsn,
            cliente=cliente,
            platform="amazon_mx",
            cycle_id=cycle_id,
            settings=settings,
        )
        # Solo salio 1 PUT (donante); receptora no se intento y lote queda incierto.
        assert [ext for ext, _ in cliente.puts] == [env["ext_donante"]]
        assert {e.lote_id: e.estado for e in estado_lotes(conn, plataforma="amazon_mx")}[
            lote_id
        ] == "incierto"

        # 2) Reconciliacion (0 PUT): confirma donante por GET.
        cliente.on_put = None
        puts_prev = len(cliente.puts)
        rec1 = apply_presupuestos.reconcilia_presupuestos(conn, cliente, "amazon_mx")
        conn.commit()
        assert rec1.confirmados == 1
        assert len(cliente.puts) == puts_prev  # cero PUT en reconciliacion

        # 3) Reanudacion con timeout en receptora (Amazon si aplica 110.05).
        def _timeout_receptora(ext, cuerpo, cli):
            if ext == env["ext_receptora"]:
                cli.remoto[ext] = Decimal("110.05")
                raise httpx.ReadTimeout("timeout simulado tras PUT receptora")
            return None

        cliente.on_put = _timeout_receptora
        apply_presupuestos.aplica_presupuestos(
            conn,
            dsn=dsn,
            cliente=cliente,
            platform="amazon_mx",
            cycle_id=cycle_id,
            settings=settings,
        )
        # Solo receptora recibio el siguiente PUT (donante nunca se reenvia).
        assert [ext for ext, _ in cliente.puts] == [env["ext_donante"], env["ext_receptora"]]
        assert {e.lote_id: e.estado for e in estado_lotes(conn, plataforma="amazon_mx")}[
            lote_id
        ] == "incierto"

        # 4) Segunda reconciliacion confirma receptora -> lote confirmado y 0 PUT al reanudar.
        cliente.on_put = None
        rec2 = apply_presupuestos.reconcilia_presupuestos(conn, cliente, "amazon_mx")
        conn.commit()
        assert rec2.confirmados == 1
        assert {e.lote_id: e.estado for e in estado_lotes(conn, plataforma="amazon_mx")}[
            lote_id
        ] == "confirmado"
        apply_presupuestos.aplica_presupuestos(
            conn,
            dsn=dsn,
            cliente=cliente,
            platform="amazon_mx",
            cycle_id=cycle_id,
            settings=settings,
        )
        assert len(cliente.puts) == 2
        assert (
            conn.execute(
                "SELECT count(*) FROM decision_application"
                " WHERE decision_id IN (%s, %s) AND verify_ok IS TRUE",
                (d_don, d_rec),
            ).fetchone()[0]
            == 2
        )


@_skip_db
def test_lote_abierto_bloquea_evidencia_nueva(monkeypatch):
    """Tras una reduccion abierta, cambia la evidencia: cero lotes nuevos hasta estado terminal."""
    with db_desde_template("orbit_ap_bloq") as (conn, dsn):
        env = _siembra_escenario(conn)
        _parcha_politica(monkeypatch, env)

        # Primera corrida: donante confirma, receptora rechaza con 400 -> compensacion_pendiente.
        def _rechaza_rec(ext, cuerpo, cli):
            if ext == env["ext_receptora"]:
                raise _api_error("400 receptora", 400)
            return None

        cliente = ClienteSimuladoAmazon(
            {env["ext_donante"]: Decimal("200.03"), env["ext_receptora"]: Decimal("100.05")},
            on_put=_rechaza_rec,
        )
        at1 = cycle.atender_plataforma(
            conn,
            "amazon_mx",
            owner="test:bloq1",
            ahora=_ANCLA,
            solo_presupuestos=True,
            aplicador_factory=_fabrica_simulada(cliente),
        )
        assert at1.ciclo is not None
        lotes1 = estado_lotes(conn, plataforma="amazon_mx")
        assert len(lotes1) == 1
        assert lotes1[0].estado == "compensacion_pendiente"
        assert lotes1[0].bloquea_grupo is True

        # Llega evidencia nueva (metrica corregida mas reciente).
        conn.execute(
            "INSERT INTO ads_metric_observation (ad_entity_id, metric_date, observed_at,"
            " metric_currency, cost, ad_revenue, orders, clicks, impressions, ingest_run_id)"
            " VALUES (%s, %s, %s, 'MXN', 99.00, 950.00, 4, 12, 240, %s)",
            (env["receptora"], _W_FIN, _OBS_MET + dt.timedelta(hours=1), env["run_m"]),
        )
        conn.commit()

        cliente.on_put = None
        puts_antes = len(cliente.puts)
        at2 = cycle.atender_plataforma(
            conn,
            "amazon_mx",
            owner="test:bloq2",
            ahora=_ANCLA + dt.timedelta(hours=2),
            solo_presupuestos=True,
            aplicador_factory=_fabrica_simulada(cliente),
        )
        assert at2.ciclo is not None
        # Cero lotes nuevos y cero PUTs (el lote en compensacion_pendiente con rechazo no reanuda).
        assert conn.execute("SELECT count(*) FROM presupuesto_lote").fetchone()[0] == 1
        assert len(cliente.puts) == puts_antes


@_skip_db
def test_401_403_no_reanima_lote_al_recuperar_acceso(monkeypatch):
    """401/403 sin efectos -> rechazado terminal; con efecto previo -> compensacion_pendiente."""
    # Caso A: sin efectos previos -> rechazado terminal, exige evidencia nueva al recuperar acceso.
    with db_desde_template("orbit_ap_401a") as (conn, dsn):
        env = _siembra_escenario(conn)
        _parcha_politica(monkeypatch, env)

        def _auth_fail(ext, cuerpo, cli):
            raise AdsAuthError("401 token revocado")

        cliente = ClienteSimuladoAmazon(
            {env["ext_donante"]: Decimal("200.03"), env["ext_receptora"]: Decimal("100.05")},
            on_put=_auth_fail,
        )
        cycle.atender_plataforma(
            conn,
            "amazon_mx",
            owner="test:401a",
            ahora=_ANCLA,
            solo_presupuestos=True,
            aplicador_factory=_fabrica_simulada(cliente),
        )
        lotes = estado_lotes(conn, plataforma="amazon_mx")
        assert len(lotes) == 1
        assert lotes[0].estado == "rechazado"
        assert lotes[0].es_terminal is True
        assert lotes[0].evidencia_consumida is True
        assert len(cliente.puts) == 1

        # Recuperamos credenciales: misma evidencia no crea lote ni reanima el rechazado.
        cliente.on_put = None
        cycle.atender_plataforma(
            conn,
            "amazon_mx",
            owner="test:401a-ok",
            ahora=_ANCLA + dt.timedelta(minutes=10),
            solo_presupuestos=True,
            aplicador_factory=_fabrica_simulada(cliente),
        )
        assert len(cliente.puts) == 1
        assert conn.execute("SELECT count(*) FROM presupuesto_lote").fetchone()[0] == 1

    # Caso B: con efecto previo (donante confirmada, receptora 403) -> compensacion_pendiente.
    with db_desde_template("orbit_ap_403b") as (conn, dsn):
        env = _siembra_escenario(conn)
        _parcha_politica(monkeypatch, env)

        def _forbid_rec(ext, cuerpo, cli):
            if ext == env["ext_receptora"]:
                raise _api_error("403 sin permiso", 403)
            return None

        cliente = ClienteSimuladoAmazon(
            {env["ext_donante"]: Decimal("200.03"), env["ext_receptora"]: Decimal("100.05")},
            on_put=_forbid_rec,
        )
        cycle.atender_plataforma(
            conn,
            "amazon_mx",
            owner="test:403b",
            ahora=_ANCLA,
            solo_presupuestos=True,
            aplicador_factory=_fabrica_simulada(cliente),
        )
        lotes = estado_lotes(conn, plataforma="amazon_mx")
        assert len(lotes) == 1
        lote_orig = lotes[0].lote_id
        assert lotes[0].estado == "compensacion_pendiente"
        assert len(cliente.puts) == 2  # 1 donante OK + 1 intento receptora 403

        # Al recuperar credenciales, nunca reanuda el lote original.
        cliente.on_put = None
        cycle.atender_plataforma(
            conn,
            "amazon_mx",
            owner="test:403b-rec",
            ahora=_ANCLA + dt.timedelta(minutes=15),
            solo_presupuestos=True,
            aplicador_factory=_fabrica_simulada(cliente),
        )
        assert len(cliente.puts) == 2
        assert estado_lotes(conn, plataforma="amazon_mx")[0].estado == "compensacion_pendiente"

        # Solo reversa explicita autorizada puede restaurar la donante.
        ra_id = conn.execute(
            "INSERT INTO presupuesto_reversa_autorizacion (lote_id, actor, go_literal)"
            " VALUES (%s, 'david', 'REVERTIR LOTE') RETURNING id",
            (lote_orig,),
        ).fetchone()[0]
        conn.commit()
        res_rev = apply_presupuestos.revierte_lote(
            conn, reversa_autorizacion_id=ra_id, dsn=dsn, cliente=cliente
        )
        assert res_rev.aplicadas == 1
        assert cliente.remoto[env["ext_donante"]] == Decimal("200.03")
        estados = {e.lote_id: e.estado for e in estado_lotes(conn, plataforma="amazon_mx")}
        assert estados[lote_orig] == "revertido"


@_skip_db
def test_cambio_total_exige_autorizacion_vigente_y_un_solo_uso(monkeypatch):
    """cambio_total exige autorizacion vigente, 1 uso, frena PUT al vencer y precede."""
    with db_desde_template("orbit_ap_ct") as (conn, dsn):
        env = _siembra_escenario(conn, bids_mode="shadow")
        _parcha_politica(monkeypatch, env)

        # Ciclo diario cerrado hoy con decision_committed_at.
        c_cerr = _ciclo_cerrado_hoy(conn, _ANCLA - dt.timedelta(hours=1))

        # 1) Autorizacion con revision invalida bloquea redistribucion en esa fase (0 lotes nuevos).
        rev_rec = revision_config_campana(env["cfg_receptora"], Decimal("100.05"), "MXN")
        rev_don = revision_config_campana(env["cfg_donante"], Decimal("200.03"), "MXN")
        destinos = {str(env["receptora"]): "150.05", str(env["donante"]): "190.03"}
        conn.execute(
            "INSERT INTO presupuesto_autorizacion_total (grupo_id, platform, moneda,"
            " total_nuevo, destinos, revisiones, vence_el, actor, go_literal)"
            " VALUES (%s, 'amazon_mx', 'MXN', 340.08, %s::jsonb, %s::jsonb, %s,"
            " 'david', 'AUTORIZAR TOTAL')",
            (
                env["grupo_id"],
                json.dumps(destinos),
                json.dumps({str(env["receptora"]): "rev-vieja", str(env["donante"]): rev_don}),
                _ANCLA + dt.timedelta(hours=2),
            ),
        )
        conn.commit()
        cli_sim = ClienteSimuladoAmazon(
            {env["ext_donante"]: Decimal("200.03"), env["ext_receptora"]: Decimal("100.05")}
        )
        cycle.atender_plataforma(
            conn,
            "amazon_mx",
            owner="test:ct-bad",
            ahora=_ANCLA,
            solo_presupuestos=True,
            aplicador_factory=_fabrica_simulada(cli_sim),
        )
        assert conn.execute("SELECT count(*) FROM presupuesto_lote").fetchone()[0] == 0
        assert cli_sim.puts == []

        # 2) Autorizacion valida abre ejecutor tras ciclo cerrado y procesa_autorizaciones
        #    crea exactamente un lote cambio_total sin abrir redistribucion.
        conn.execute(
            "INSERT INTO presupuesto_autorizacion_total (grupo_id, platform, moneda,"
            " total_nuevo, destinos, revisiones, vence_el, actor, go_literal)"
            " VALUES (%s, 'amazon_mx', 'MXN', 340.08, %s::jsonb, %s::jsonb, %s,"
            " 'david', 'AUTORIZAR TOTAL')",
            (
                env["grupo_id"],
                json.dumps(destinos),
                json.dumps({str(env["receptora"]): rev_rec, str(env["donante"]): rev_don}),
                _ANCLA + dt.timedelta(hours=1),
            ),
        )
        conn.commit()

        # Llamada directa a procesa_autorizaciones_pendientes crea 1 lote; repetir devuelve ().
        creados = apply_presupuestos.procesa_autorizaciones_pendientes(
            conn,
            cycle_id=c_cerr,
            config_version_id=env["cv"],
            politica=env["politica"],
            decided_at=_ANCLA,
        )
        conn.commit()
        assert len(creados) == 1
        lote_ct = creados[0]
        assert (
            apply_presupuestos.procesa_autorizaciones_pendientes(
                conn,
                cycle_id=c_cerr,
                config_version_id=env["cv"],
                politica=env["politica"],
                decided_at=_ANCLA,
            )
            == ()
        )

        # 3) Si vence ANTES del PUT, aplica_presupuestos frena escrituras (0 PUT).
        settings = conn.execute(
            "SELECT settings FROM config_version ORDER BY id DESC LIMIT 1"
        ).fetchone()[0]
        res_venc = apply_presupuestos.aplica_presupuestos(
            conn,
            dsn=dsn,
            cliente=cli_sim,
            platform="amazon_mx",
            cycle_id=c_cerr,
            settings=settings,
            ahora=_ANCLA + dt.timedelta(hours=2),
        )
        assert res_venc.aplicadas == 0
        assert cli_sim.puts == []
        motivos = [
            r[0]
            for r in conn.execute(
                "SELECT motivo FROM decision_sin_aplicar sa"
                " JOIN decision d ON d.id = sa.decision_id WHERE d.presupuesto_lote_id = %s",
                (lote_ct,),
            ).fetchall()
        ]
        assert "autorizacion_vencida" in motivos

        # 4) Nuevo cambio_total que vence tras aplicar: reconciliacion y reversa siguen ok.
        auth_ok2 = conn.execute(
            "INSERT INTO presupuesto_autorizacion_total (grupo_id, platform, moneda,"
            " total_nuevo, destinos, revisiones, vence_el, actor, go_literal)"
            " VALUES (%s, 'amazon_mx', 'MXN', 340.08, %s::jsonb, %s::jsonb, %s,"
            " 'david', 'AUTORIZAR TOTAL') RETURNING id",
            (
                env["grupo_id"],
                json.dumps(destinos),
                json.dumps({str(env["receptora"]): rev_rec, str(env["donante"]): rev_don}),
                _ANCLA + dt.timedelta(hours=3),
            ),
        ).fetchone()[0]
        conn.commit()

        # Timeout en receptora para probar reconciliacion despues del vencimiento.
        def _to_rec(ext, cuerpo, cli):
            if ext == env["ext_receptora"]:
                cli.remoto[ext] = Decimal("150.05")
                raise httpx.ReadTimeout("timeout")
            return None

        cli_sim.on_put = _to_rec
        # El cron (sin solo_presupuestos) abre ejecutor tras ciclo cerrado por auth pendiente!
        at_ct = cycle.atender_plataforma(
            conn,
            "amazon_mx",
            owner="test:ct-exec",
            ahora=_ANCLA + dt.timedelta(minutes=5),
            aplicador_factory=_fabrica_simulada(cli_sim),
        )
        assert at_ct.ciclo is not None
        lote_ct2 = conn.execute(
            "SELECT id FROM presupuesto_lote WHERE autorizacion_total_id = %s", (auth_ok2,)
        ).fetchone()[0]
        assert {e.lote_id: e.estado for e in estado_lotes(conn, plataforma="amazon_mx")}[
            lote_ct2
        ] == "incierto"

        # Ya paso vence_el (+5h): reconciliacion y reversa siguen permitidas!
        cli_sim.on_put = None
        rec = apply_presupuestos.reconcilia_presupuestos(conn, cli_sim, "amazon_mx")
        conn.commit()
        assert rec.confirmados == 1
        assert {e.lote_id: e.estado for e in estado_lotes(conn, plataforma="amazon_mx")}[
            lote_ct2
        ] == "confirmado"
        ra_id = conn.execute(
            "INSERT INTO presupuesto_reversa_autorizacion (lote_id, actor, go_literal)"
            " VALUES (%s, 'david', 'REVERTIR LOTE') RETURNING id",
            (lote_ct2,),
        ).fetchone()[0]
        conn.commit()
        res_rev = apply_presupuestos.revierte_lote(
            conn,
            reversa_autorizacion_id=ra_id,
            dsn=dsn,
            cliente=cli_sim,
            ahora=_ANCLA + dt.timedelta(hours=5),
        )
        assert res_rev.aplicadas == 2
        assert cli_sim.remoto[env["ext_receptora"]] == Decimal("100.05")
        assert cli_sim.remoto[env["ext_donante"]] == Decimal("200.03")


@_skip_db
def test_orden_posterior_manual_o_automatica_invalida():
    """Orden posterior en campana_ajuste o decision budget impide PUT viejo; ubicacion/shadow no."""
    with db_desde_template("orbit_ap_ord") as (conn, dsn):
        env = _siembra_escenario(conn)
        settings = conn.execute(
            "SELECT settings FROM config_version ORDER BY id DESC LIMIT 1"
        ).fetchone()[0]

        # 1) Ubicacion, shadow y otra campana NO invalidan un lote live.
        c1, l1, _d1_don, _d1_rec = _crea_lote_live_manual(
            conn, env, huella="ord-ok", decided_at=_ANCLA - dt.timedelta(minutes=10)
        )
        # Ajuste de ubicacion posterior en la misma donante -> NO invalida.
        cfg_ubi = ConfigCampana(
            campana_externa=env["ext_donante"],
            presupuesto_diario=Decimal("200.03"),
            moneda="MXN",
            estrategia_puja="LEGACY_FOR_SALES",
            ajuste_top_pct=25,
            ajuste_resto_pct=0,
            ajuste_producto_pct=0,
        )
        conn.execute(
            "INSERT INTO campana_ajuste (campana_id, platform, clase, antes_config_id, despues,"
            " huella, actor, go_literal, creado_el)"
            " VALUES (%s, 'amazon_mx', 'ajuste_ubicacion', %s, %s::jsonb, 'h-ubi', 'david',"
            " 'APLICAR AJUSTE', %s)",
            (env["donante"], env["cfg_donante"], json.dumps(cfg_ubi.como_json()), _ANCLA),
        )
        # Lote shadow posterior en la misma donante -> NO invalida.
        l_sh = conn.execute(
            "INSERT INTO presupuesto_lote (huella, cycle_id, config_version_id, grupo_id,"
            " platform, moneda, tipo, modo_origen, evidencia_sha256, total_antes, total_despues)"
            " VALUES ('ord-sh', %s, %s, %s, 'amazon_mx', 'MXN', 'redistribucion', 'shadow',"
            " 'ev-sh', 300.08, 300.08) RETURNING id",
            (c1, env["cv"], env["grupo_id"]),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO decision (cycle_id, ad_entity_id, kind, decided_at, config_version_id,"
            " data_observed_at, window_start, window_end, old_value, new_value, value_currency,"
            " inputs, presupuesto_lote_id)"
            " VALUES (%s, %s, 'budget', %s, %s, %s, %s, %s, 200.03, 180.03, 'MXN',"
            " '{}'::jsonb, %s)",
            (c1, env["donante"], _ANCLA, env["cv"], _OBS_MET, _W_INI, _W_FIN, l_sh),
        )
        conn.commit()

        cli_ok = ClienteSimuladoAmazon(
            {env["ext_donante"]: Decimal("200.03"), env["ext_receptora"]: Decimal("100.05")}
        )
        res1 = apply_presupuestos.aplica_presupuestos(
            conn, dsn=dsn, cliente=cli_ok, platform="amazon_mx", cycle_id=c1, settings=settings
        )
        assert res1.aplicadas == 2

        # 2) Orden posterior manual con mismo timestamp -> manual gana!
        conn.execute(
            "INSERT INTO ads_campana_config_observation (ad_entity_id, observed_at,"
            " presupuesto_diario, presupuesto_moneda, estrategia_puja)"
            " VALUES (%s, %s, 200.03, 'MXN', 'LEGACY_FOR_SALES'),"
            " (%s, %s, 100.05, 'MXN', 'LEGACY_FOR_SALES')",
            (env["donante"], _ANCLA, env["receptora"], _ANCLA),
        )
        c2, l2, d2_don, _d2_rec = _crea_lote_live_manual(
            conn,
            env,
            huella="ord-man",
            decided_at=_ANCLA + dt.timedelta(minutes=5),
            evidencia="ev-2",
        )
        cfg_man = ConfigCampana(
            campana_externa=env["ext_donante"],
            presupuesto_diario=Decimal("250.00"),
            moneda="MXN",
            estrategia_puja="LEGACY_FOR_SALES",
            ajuste_top_pct=0,
            ajuste_resto_pct=0,
            ajuste_producto_pct=0,
        )
        conn.execute(
            "INSERT INTO campana_ajuste (campana_id, platform, clase, antes_config_id, despues,"
            " huella, actor, go_literal, creado_el)"
            " VALUES (%s, 'amazon_mx', 'presupuesto', %s, %s::jsonb, 'h-man-presup', 'david',"
            " 'APLICAR AJUSTE', %s)",
            (
                env["donante"],
                env["cfg_donante"],
                json.dumps(cfg_man.como_json()),
                _ANCLA + dt.timedelta(minutes=5),  # empate exacto: manual gana
            ),
        )
        conn.commit()
        cli_man = ClienteSimuladoAmazon(
            {env["ext_donante"]: Decimal("200.03"), env["ext_receptora"]: Decimal("100.05")}
        )
        res2 = apply_presupuestos.aplica_presupuestos(
            conn, dsn=dsn, cliente=cli_man, platform="amazon_mx", cycle_id=c2, settings=settings
        )
        assert res2.aplicadas == 0
        assert cli_man.puts == []
        mot_man = conn.execute(
            "SELECT motivo FROM decision_sin_aplicar WHERE decision_id = %s", (d2_don,)
        ).fetchone()
        assert mot_man is not None and mot_man[0] == "orden_posterior"

        # 3) Orden posterior automatica (otro lote live posterior) invalida decision vieja.
        c3, l3_viejo, d3_don, _d3_rec = _crea_lote_live_manual(
            conn,
            env,
            huella="ord-auto-viejo",
            decided_at=_ANCLA + dt.timedelta(minutes=10),
            evidencia="ev-3",
        )
        _c4, _l4_nuevo, _d4_don, _d4_rec = _crea_lote_live_manual(
            conn,
            env,
            huella="ord-auto-nuevo",
            decided_at=_ANCLA + dt.timedelta(minutes=20),
            evidencia="ev-4",
        )
        dec_obj = DecisionPresupuesto(
            decision_id=d3_don,
            lote_id=l3_viejo,
            campana_id=env["donante"],
            campana_external_id=env["ext_donante"],
            antes=Dinero(Decimal("200.03"), "MXN"),
            despues=Dinero(Decimal("190.03"), "MXN"),
            tipo_lote="redistribucion",
            modo_origen="live",
            inputs={"motor": "presupuesto", "rol": "donante"},
        )
        cli_auto = ClienteSimuladoAmazon(
            {env["ext_donante"]: Decimal("200.03"), env["ext_receptora"]: Decimal("100.05")}
        )
        r_auto = apply_presupuestos.aplica_presupuesto_decision(
            conn, cli_auto, platform="amazon_mx", decision=dec_obj
        )
        assert r_auto.put_enviado is False
        assert r_auto.motivo == "orden_posterior"
        assert cli_auto.puts == []


@_skip_db
def test_lectura_viva_y_candado_durante_http():
    """Validacion conjunta (cero PUT si receptora alterada), individual, ilegal y candado vivo."""
    with db_desde_template("orbit_ap_vivo") as (conn, dsn):
        env = _siembra_escenario(conn)
        settings = conn.execute(
            "SELECT settings FROM config_version ORDER BY id DESC LIMIT 1"
        ).fetchone()[0]

        # 1) Receptora alterada antes de empezar -> validacion conjunta produce CERO PUT.
        c1, l1, _d1_don, _d1_rec = _crea_lote_live_manual(
            conn, env, huella="vivo-1", evidencia="e1"
        )
        cli_alt = ClienteSimuladoAmazon(
            {env["ext_donante"]: Decimal("200.03"), env["ext_receptora"]: Decimal("133.00")}
        )
        res1 = apply_presupuestos.aplica_presupuestos(
            conn, dsn=dsn, cliente=cli_alt, platform="amazon_mx", cycle_id=c1, settings=settings
        )
        assert res1.aplicadas == 0
        assert cli_alt.puts == []
        assert {e.lote_id: e.estado for e in estado_lotes(conn, plataforma="amazon_mx")}[
            l1
        ] == "invalidado"

        # 2) Lectura individual distinta de base -> cero PUT y cambio_externo.
        c2, l2, d2_don, _d2_rec = _crea_lote_live_manual(conn, env, huella="vivo-2", evidencia="e2")
        dec2 = DecisionPresupuesto(
            decision_id=d2_don,
            lote_id=l2,
            campana_id=env["donante"],
            campana_external_id=env["ext_donante"],
            antes=Dinero(Decimal("200.03"), "MXN"),
            despues=Dinero(Decimal("190.03"), "MXN"),
            tipo_lote="redistribucion",
            modo_origen="live",
            inputs={"motor": "presupuesto", "rol": "donante"},
        )
        cli_ind = ClienteSimuladoAmazon({env["ext_donante"]: Decimal("222.00")})
        r2 = apply_presupuestos.aplica_presupuesto_decision(
            conn, cli_ind, platform="amazon_mx", decision=dec2
        )
        assert r2.put_enviado is False
        assert r2.motivo == "cambio_externo"
        assert cli_ind.puts == []

        # 3) Lectura ausente o ilegal -> cero PUT.
        c3, l3, d3_don, _d3_rec = _crea_lote_live_manual(conn, env, huella="vivo-3", evidencia="e3")
        dec3 = DecisionPresupuesto(
            decision_id=d3_don,
            lote_id=l3,
            campana_id=env["donante"],
            campana_external_id=env["ext_donante"],
            antes=Dinero(Decimal("200.03"), "MXN"),
            despues=Dinero(Decimal("190.03"), "MXN"),
            tipo_lote="redistribucion",
            modo_origen="live",
            inputs={"motor": "presupuesto", "rol": "donante"},
        )
        for remoto_malo in (
            {},
            {env["ext_donante"]: {"state": "ENABLED", "budget": {"budget": "no-num"}}},
            {
                env["ext_donante"]: {
                    "state": "ENABLED",
                    "budget": {"budget": 200.03, "budgetType": "LIFETIME"},
                }
            },
        ):
            cli_mal = ClienteSimuladoAmazon(remoto_malo)
            r_mal = apply_presupuestos.aplica_presupuesto_decision(
                conn, cli_mal, platform="amazon_mx", decision=dec3
            )
            assert r_mal.put_enviado is False
            assert cli_mal.puts == []

        # 4) Durante PUT otra conexion NO puede tomar el candado campana:<id>:presupuesto_diario.
        llave_lock = f"campana:{env['donante']}:presupuesto_diario"
        en_put = threading.Event()
        seguir_put = threading.Event()
        resultado_otro: dict[str, bool] = {}

        def _put_con_barrera(ext, cuerpo, cli):
            en_put.set()
            assert seguir_put.wait(timeout=10), "el hilo verificador nunca libero el PUT"
            return None

        def _hilo_competidor():
            assert en_put.wait(timeout=10), "nunca entro al PUT"
            try:
                with psycopg.connect(dsn, autocommit=False) as otra:
                    tomado = otra.execute(
                        "SELECT pg_try_advisory_xact_lock(hashtext(%s))", (llave_lock,)
                    ).fetchone()[0]
                    resultado_otro["durante_put"] = bool(tomado)
                    otra.rollback()
            finally:
                seguir_put.set()

        cli_lock = ClienteSimuladoAmazon(
            {env["ext_donante"]: Decimal("200.03")}, on_put=_put_con_barrera
        )
        hilo = threading.Thread(target=_hilo_competidor)
        hilo.start()
        try:
            with psycopg.connect(dsn, autocommit=False) as conn_ded:
                r_lock = apply_presupuestos.aplica_presupuesto_decision(
                    conn_ded, cli_lock, platform="amazon_mx", decision=dec3
                )
        finally:
            seguir_put.set()
            hilo.join(timeout=10)
        assert r_lock.estado == "confirmada"
        assert resultado_otro["durante_put"] is False
        # Tras el sello final y commit, el candado ya quedo liberado.
        with psycopg.connect(dsn, autocommit=False) as otra2:
            libre = otra2.execute(
                "SELECT pg_try_advisory_xact_lock(hashtext(%s))", (llave_lock,)
            ).fetchone()[0]
            assert libre is True
            otra2.rollback()


@_skip_db
@pytest.mark.parametrize("nuevo_modo", ["off", "shadow"])
def test_off_entre_donante_y_receptora_impide_siguiente_put(nuevo_modo: str):
    """Si modo pasa a off o shadow tras donante, no nace intento ni PUT para receptora."""
    with db_desde_template(f"orbit_ap_mid_{nuevo_modo}") as (conn, dsn):
        env = _siembra_escenario(conn)
        cycle_id, lote_id, d_don, d_rec = _crea_lote_live_manual(conn, env)
        settings = conn.execute(
            "SELECT settings FROM config_version ORDER BY id DESC LIMIT 1"
        ).fetchone()[0]

        def _cambia_tras_donante(ext, cuerpo, cli):
            if ext == env["ext_donante"]:
                cli.remoto[ext] = Decimal("190.03")
                with psycopg.connect(dsn, autocommit=False) as c_admin:
                    _cambia_modo(
                        c_admin,
                        platform="amazon_mx",
                        grupo_id=env["grupo_id"],
                        modo_plat=nuevo_modo,
                        modo_grupo=nuevo_modo,
                        label=f"a-{nuevo_modo}",
                    )
                return httpx.Response(207, json={"campaigns": [{"code": "200"}]})
            raise AssertionError("receptora jamas debe recibir PUT tras cambiar a off/shadow")

        cli = ClienteSimuladoAmazon(
            {env["ext_donante"]: Decimal("200.03"), env["ext_receptora"]: Decimal("100.05")},
            on_put=_cambia_tras_donante,
        )
        res = apply_presupuestos.aplica_presupuestos(
            conn, dsn=dsn, cliente=cli, platform="amazon_mx", cycle_id=cycle_id, settings=settings
        )
        assert res.aplicadas == 1
        assert [ext for ext, _ in cli.puts] == [env["ext_donante"]]
        assert (
            conn.execute(
                "SELECT count(*) FROM apply_attempt WHERE decision_id = %s", (d_rec,)
            ).fetchone()[0]
            == 0
        )
        assert (
            conn.execute(
                "SELECT verify_ok FROM decision_application WHERE decision_id = %s", (d_don,)
            ).fetchone()[0]
            is True
        )
        assert {e.lote_id: e.estado for e in estado_lotes(conn, plataforma="amazon_mx")}[
            lote_id
        ] == "compensacion_pendiente"


@_skip_db
def test_reversa_parcial_y_completa_respeta_cambio_posterior():
    """Reversa reduce receptora primero; si falla no restaura donante; nunca supera total_antes."""
    # Caso A: reversa completa -> receptora primero, donante despues; reintento no duplica.
    with db_desde_template("orbit_ap_rev_ok") as (conn, dsn):
        env = _siembra_escenario(conn)
        cycle_id, lote_id, _d_don, _d_rec = _crea_lote_live_manual(conn, env)
        settings = conn.execute(
            "SELECT settings FROM config_version ORDER BY id DESC LIMIT 1"
        ).fetchone()[0]
        cli = ClienteSimuladoAmazon(
            {env["ext_donante"]: Decimal("200.03"), env["ext_receptora"]: Decimal("100.05")}
        )
        apply_presupuestos.aplica_presupuestos(
            conn, dsn=dsn, cliente=cli, platform="amazon_mx", cycle_id=cycle_id, settings=settings
        )
        cli.puts.clear()

        ra_id = conn.execute(
            "INSERT INTO presupuesto_reversa_autorizacion (lote_id, actor, go_literal)"
            " VALUES (%s, 'david', 'REVERTIR LOTE') RETURNING id",
            (lote_id,),
        ).fetchone()[0]
        conn.commit()

        res_rev = apply_presupuestos.revierte_lote(
            conn, reversa_autorizacion_id=ra_id, dsn=dsn, cliente=cli
        )
        assert res_rev.aplicadas == 2
        assert [ext for ext, _ in cli.puts] == [env["ext_receptora"], env["ext_donante"]]
        assert cli.remoto[env["ext_receptora"]] == Decimal("100.05")
        assert cli.remoto[env["ext_donante"]] == Decimal("200.03")
        assert {e.lote_id: e.estado for e in estado_lotes(conn, plataforma="amazon_mx")}[
            lote_id
        ] == "revertido"

        # Reintento con la misma autorizacion: no duplica lote ni manda mas PUTs.
        res_rev2 = apply_presupuestos.revierte_lote(
            conn, reversa_autorizacion_id=ra_id, dsn=dsn, cliente=cli
        )
        assert res_rev2.aplicadas == 0
        assert len(cli.puts) == 2
        assert (
            conn.execute("SELECT count(*) FROM presupuesto_lote WHERE tipo = 'reversa'").fetchone()[
                0
            ]
            == 1
        )

    # Caso B: receptora modificada despues -> aborta ANTES de restaurar donante (total no sube).
    with db_desde_template("orbit_ap_rev_blk") as (conn, dsn):
        env = _siembra_escenario(conn)
        cycle_id, lote_id, _d_don, _d_rec = _crea_lote_live_manual(conn, env)
        settings = conn.execute(
            "SELECT settings FROM config_version ORDER BY id DESC LIMIT 1"
        ).fetchone()[0]
        cli = ClienteSimuladoAmazon(
            {env["ext_donante"]: Decimal("200.03"), env["ext_receptora"]: Decimal("100.05")}
        )
        apply_presupuestos.aplica_presupuestos(
            conn, dsn=dsn, cliente=cli, platform="amazon_mx", cycle_id=cycle_id, settings=settings
        )
        cli.puts.clear()
        # Alguien subio receptora en consola a 150.00.
        cli.remoto[env["ext_receptora"]] = Decimal("150.00")

        ra_id = conn.execute(
            "INSERT INTO presupuesto_reversa_autorizacion (lote_id, actor, go_literal)"
            " VALUES (%s, 'david', 'REVERTIR LOTE') RETURNING id",
            (lote_id,),
        ).fetchone()[0]
        conn.commit()

        res_blk = apply_presupuestos.revierte_lote(
            conn, reversa_autorizacion_id=ra_id, dsn=dsn, cliente=cli
        )
        assert res_blk.aplicadas == 0
        assert cli.puts == []
        assert cli.remoto[env["ext_donante"]] == Decimal("190.03")

    # Caso C: donante con orden posterior manual -> receptora si reduce, donante queda fuera.
    with db_desde_template("orbit_ap_rev_par") as (conn, dsn):
        env = _siembra_escenario(conn)
        cycle_id, lote_id, _d_don, _d_rec = _crea_lote_live_manual(
            conn, env, decided_at=_ANCLA - dt.timedelta(minutes=10)
        )
        settings = conn.execute(
            "SELECT settings FROM config_version ORDER BY id DESC LIMIT 1"
        ).fetchone()[0]
        cli = ClienteSimuladoAmazon(
            {env["ext_donante"]: Decimal("200.03"), env["ext_receptora"]: Decimal("100.05")}
        )
        apply_presupuestos.aplica_presupuestos(
            conn, dsn=dsn, cliente=cli, platform="amazon_mx", cycle_id=cycle_id, settings=settings
        )
        cli.puts.clear()
        # Orden posterior manual sobre donante.
        cfg_m = ConfigCampana(
            campana_externa=env["ext_donante"],
            presupuesto_diario=Decimal("215.00"),
            moneda="MXN",
            estrategia_puja="LEGACY_FOR_SALES",
            ajuste_top_pct=0,
            ajuste_resto_pct=0,
            ajuste_producto_pct=0,
        )
        conn.execute(
            "INSERT INTO campana_ajuste (campana_id, platform, clase, antes_config_id, despues,"
            " huella, actor, go_literal, creado_el, confirmado_el)"
            " VALUES (%s, 'amazon_mx', 'presupuesto', %s, %s::jsonb, 'h-post-don', 'david',"
            " 'APLICAR AJUSTE', %s, %s)",
            (env["donante"], env["cfg_donante"], json.dumps(cfg_m.como_json()), _ANCLA, _ANCLA),
        )
        ra_id = conn.execute(
            "INSERT INTO presupuesto_reversa_autorizacion (lote_id, actor, go_literal)"
            " VALUES (%s, 'david', 'REVERTIR LOTE') RETURNING id",
            (lote_id,),
        ).fetchone()[0]
        conn.commit()

        res_par = apply_presupuestos.revierte_lote(
            conn, reversa_autorizacion_id=ra_id, dsn=dsn, cliente=cli
        )
        assert res_par.aplicadas == 1
        assert [ext for ext, _ in cli.puts] == [env["ext_receptora"]]
        assert cli.remoto[env["ext_receptora"]] == Decimal("100.05")
        assert any(mot == "orden_posterior" for _did, mot in res_par.sin_aplicar)

    # Caso D: tercera campana subio -> restaurar donante superaria total_antes -> 0 PUT.
    with db_desde_template("orbit_ap_rev_tot") as (conn, dsn):
        env = _siembra_escenario(conn, tercera_campana=Decimal("50.00"))
        # total_antes del grupo = 100.05 + 200.03 + 50.00 = 350.08.
        cycle_id = conn.execute(
            "INSERT INTO optimizer_cycle (mode, platform) VALUES ('live', 'amazon_mx') RETURNING id"
        ).fetchone()[0]
        lote_id = conn.execute(
            "INSERT INTO presupuesto_lote (huella, cycle_id, config_version_id, grupo_id,"
            " platform, moneda, tipo, modo_origen, evidencia_sha256, total_antes, total_despues)"
            " VALUES ('h-tot', %s, %s, %s, 'amazon_mx', 'MXN', 'redistribucion', 'live',"
            " 'ev-tot', 350.08, 350.08) RETURNING id",
            (cycle_id, env["cv"], env["grupo_id"]),
        ).fetchone()[0]
        d_don = conn.execute(
            "INSERT INTO decision (cycle_id, ad_entity_id, kind, decided_at, config_version_id,"
            " data_observed_at, window_start, window_end, old_value, new_value, value_currency,"
            " inputs, presupuesto_lote_id)"
            " VALUES (%s, %s, 'budget', %s, %s, %s, %s, %s, 200.03, 190.03, 'MXN', '{}'::jsonb, %s)"
            " RETURNING id",
            (cycle_id, env["donante"], _ANCLA, env["cv"], _OBS_MET, _W_INI, _W_FIN, lote_id),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO apply_attempt (decision_id, seq, tipo, request_payload, quota_cobrada,"
            " resultado, finished_at) VALUES (%s, 1, 'normal', '{}'::jsonb, false, 'ok', now())",
            (d_don,),
        )
        conn.execute(
            "INSERT INTO decision_application (decision_id, confirmed_at, verify_ok, platform_ack)"
            " VALUES (%s, now(), true, '{\"ok\": true}'::jsonb)",
            (d_don,),
        )
        ra_id = conn.execute(
            "INSERT INTO presupuesto_reversa_autorizacion (lote_id, actor, go_literal)"
            " VALUES (%s, 'david', 'REVERTIR LOTE') RETURNING id",
            (lote_id,),
        ).fetchone()[0]
        conn.commit()

        # Tercera campana subio de 50 a 80 -> total actual 370.08; restaurar daria 380.08 > 350.08.
        cli = ClienteSimuladoAmazon(
            {
                env["ext_donante"]: Decimal("190.03"),
                env["ext_receptora"]: Decimal("100.05"),
                env["ext_tercera"]: Decimal("80.00"),
            }
        )
        res_tot = apply_presupuestos.revierte_lote(
            conn, reversa_autorizacion_id=ra_id, dsn=dsn, cliente=cli
        )
        assert res_tot.aplicadas == 0
        assert cli.puts == []


@_skip_db
def test_reversa_autorizada_si_ejecuta_en_off_sin_abrir_politica(monkeypatch):
    """En off, la reversa autorizada ejecuta sin abrir lotes de politica; en shadow, cero PUT."""
    with db_desde_template("orbit_ap_rev_off") as (conn, dsn):
        env = _siembra_escenario(conn)
        _parcha_politica(monkeypatch, env)

        # Donante confirma, receptora falla 400 -> compensacion_pendiente.
        def _fail_rec(ext, cuerpo, cli):
            if ext == env["ext_receptora"]:
                raise _api_error("400 receptora", 400)
            return None

        cli = ClienteSimuladoAmazon(
            {env["ext_donante"]: Decimal("200.03"), env["ext_receptora"]: Decimal("100.05")},
            on_put=_fail_rec,
        )
        cycle.atender_plataforma(
            conn,
            "amazon_mx",
            owner="test:rev-off-1",
            ahora=_ANCLA,
            solo_presupuestos=True,
            aplicador_factory=_fabrica_simulada(cli),
        )
        lote_orig = estado_lotes(conn, plataforma="amazon_mx")[0].lote_id
        assert estado_lotes(conn, plataforma="amazon_mx")[0].estado == "compensacion_pendiente"

        ra_id = conn.execute(
            "INSERT INTO presupuesto_reversa_autorizacion (lote_id, actor, go_literal)"
            " VALUES (%s, 'david', 'REVERTIR LOTE') RETURNING id",
            (lote_orig,),
        ).fetchone()[0]
        conn.commit()
        cli.on_put = None
        cli.puts.clear()

        # 1) En shadow: la autorizacion NO produce escrituras externas.
        _cambia_modo(
            conn,
            platform="amazon_mx",
            grupo_id=env["grupo_id"],
            modo_plat="shadow",
            modo_grupo="shadow",
            label="a-shadow",
        )
        cycle.atender_plataforma(
            conn,
            "amazon_mx",
            owner="test:rev-shadow",
            ahora=_ANCLA + dt.timedelta(minutes=5),
            forzar=True,
            solo_presupuestos=True,
            grupo_presupuesto_id=env["grupo_id"],
            aplicador_factory=_fabrica_simulada(cli),
        )
        assert cli.puts == []
        assert (
            conn.execute("SELECT count(*) FROM presupuesto_lote WHERE tipo = 'reversa'").fetchone()[
                0
            ]
            == 0
        )

        # 2) En off: la reversa autorizada SI ejecuta y restaura donante sin abrir politica nueva.
        _cambia_modo(
            conn,
            platform="amazon_mx",
            grupo_id=env["grupo_id"],
            modo_plat="off",
            modo_grupo="off",
            label="a-off",
        )
        cycle.atender_plataforma(
            conn,
            "amazon_mx",
            owner="test:rev-off",
            ahora=_ANCLA + dt.timedelta(minutes=10),
            forzar=True,
            solo_presupuestos=True,
            grupo_presupuesto_id=env["grupo_id"],
            aplicador_factory=_fabrica_simulada(cli),
        )
        assert [ext for ext, _ in cli.puts] == [env["ext_donante"]]
        assert cli.remoto[env["ext_donante"]] == Decimal("200.03")
        assert (
            conn.execute(
                "SELECT count(*) FROM presupuesto_lote WHERE tipo = 'redistribucion'"
            ).fetchone()[0]
            == 1
        )
        assert (
            conn.execute(
                "SELECT count(*) FROM presupuesto_lote WHERE reversa_autorizacion_id = %s", (ra_id,)
            ).fetchone()[0]
            == 1
        )
        assert {e.lote_id: e.estado for e in estado_lotes(conn, plataforma="amazon_mx")}[
            lote_orig
        ] == "revertido"


@_skip_db
def test_reversa_admin_autoriza_y_motor_ejecuta_con_roles_reales(monkeypatch, tmp_path):
    """Admin solo autoriza (401/422/200/409); motor app_decide crea y aplica reversa 1:1."""
    token = "tok-auto05-reversa-secreto"
    (tmp_path / "api_write_token").write_text(token, encoding="utf-8")
    monkeypatch.setenv("ORBIT_SECRETS_DIR", str(tmp_path))

    with db_desde_template("orbit_ap_roles") as (conn, dsn):
        env = _siembra_escenario(conn)
        _parcha_politica(monkeypatch, env)
        cycle_id, lote_live, _d_don, _d_rec = _crea_lote_live_manual(conn, env)
        lote_shadow = conn.execute(
            "INSERT INTO presupuesto_lote (huella, cycle_id, config_version_id, grupo_id,"
            " platform, moneda, tipo, modo_origen, evidencia_sha256, total_antes, total_despues)"
            " VALUES ('sh-no-rev', %s, %s, %s, 'amazon_mx', 'MXN', 'redistribucion', 'shadow',"
            " 'ev-sh-nr', 300.08, 300.08) RETURNING id",
            (cycle_id, env["cv"], env["grupo_id"]),
        ).fetchone()[0]
        conn.commit()

        # Aplicamos el lote live con el rol real app_decide.
        cli = ClienteSimuladoAmazon(
            {env["ext_donante"]: Decimal("200.03"), env["ext_receptora"]: Decimal("100.05")}
        )
        with (
            _rol_login_temporal(conn, dsn, "app_admin") as (dsn_admin, _u_admin),
            _rol_login_temporal(conn, dsn, "app_decide") as (dsn_decide, _u_decide),
        ):
            monkeypatch.setenv("ORBIT_DSN_ADMIN", dsn_admin)
            monkeypatch.setenv("ORBIT_DSN_DECIDE", dsn_decide)

            with psycopg.connect(dsn_decide, autocommit=False) as c_dec:
                settings = c_dec.execute(
                    "SELECT settings FROM config_version ORDER BY id DESC LIMIT 1"
                ).fetchone()[0]
                res_ap = apply_presupuestos.aplica_presupuestos(
                    c_dec,
                    dsn=dsn_decide,
                    cliente=cli,
                    platform="amazon_mx",
                    cycle_id=cycle_id,
                    settings=settings,
                )
                assert res_ap.aplicadas == 2
            cli.puts.clear()

            client = TestClient(fastapi_app)
            url = f"/api/ads-optimizer/presupuesto-lote/{lote_live}/revertir"

            # Sin token -> 401; token invalido -> 401.
            assert (
                client.post(
                    url, json={"actor": "david", "confirmacion": "REVERTIR LOTE"}
                ).status_code
                == 401
            )
            assert (
                client.post(
                    url,
                    headers={"x-orbit-token": "malo"},
                    json={"actor": "david", "confirmacion": "REVERTIR LOTE"},
                ).status_code
                == 401
            )
            # Actor vacio o literal invalido -> 422.
            assert (
                client.post(
                    url,
                    headers={"x-orbit-token": token},
                    json={"actor": "   ", "confirmacion": "REVERTIR LOTE"},
                ).status_code
                == 422
            )
            assert (
                client.post(
                    url,
                    headers={"x-orbit-token": token},
                    json={"actor": "david", "confirmacion": "REVERTIR"},
                ).status_code
                == 422
            )
            # Lote inexistente -> 404; lote shadow -> 409.
            assert (
                client.post(
                    "/api/ads-optimizer/presupuesto-lote/999999/revertir",
                    headers={"x-orbit-token": token},
                    json={"actor": "david", "confirmacion": "REVERTIR LOTE"},
                ).status_code
                == 404
            )
            assert (
                client.post(
                    f"/api/ads-optimizer/presupuesto-lote/{lote_shadow}/revertir",
                    headers={"x-orbit-token": token},
                    json={"actor": "david", "confirmacion": "REVERTIR LOTE"},
                ).status_code
                == 409
            )

            # POST valido: SOLO crea autorizacion admin (0 lotes reversa, 0 decision, 0 PUT).
            resp = client.post(
                url,
                headers={"x-orbit-token": token},
                json={"actor": "david", "confirmacion": "REVERTIR LOTE"},
            )
            assert resp.status_code == 200, resp.text
            body = resp.json()
            ra_id = body["reversa_autorizacion_id"]
            assert isinstance(ra_id, int) and ra_id > 0
            assert cli.puts == []
            assert (
                conn.execute(
                    "SELECT count(*) FROM presupuesto_lote WHERE tipo = 'reversa'"
                ).fetchone()[0]
                == 0
            )
            # Segunda autorizacion sobre el mismo lote -> 409.
            assert (
                client.post(
                    url,
                    headers={"x-orbit-token": token},
                    json={"actor": "david", "confirmacion": "REVERTIR LOTE"},
                ).status_code
                == 409
            )

            # Ahora el ciclo corriendo como app_decide real crea la unica reversa enlazada y aplica.
            with psycopg.connect(dsn_decide, autocommit=False) as c_dec:
                at_rev = cycle.atender_plataforma(
                    c_dec,
                    "amazon_mx",
                    owner="test:role-decide",
                    ahora=_ANCLA + dt.timedelta(minutes=5),
                    forzar=True,
                    solo_presupuestos=True,
                    grupo_presupuesto_id=env["grupo_id"],
                    aplicador_factory=_fabrica_simulada(cli),
                )
                assert at_rev.ciclo is not None
            assert [ext for ext, _ in cli.puts] == [env["ext_receptora"], env["ext_donante"]]
            assert cli.remoto[env["ext_receptora"]] == Decimal("100.05")
            assert cli.remoto[env["ext_donante"]] == Decimal("200.03")
            assert (
                conn.execute(
                    "SELECT count(*) FROM presupuesto_lote WHERE reversa_autorizacion_id = %s",
                    (ra_id,),
                ).fetchone()[0]
                == 1
            )
            assert {e.lote_id: e.estado for e in estado_lotes(conn, plataforma="amazon_mx")}[
                lote_live
            ] == "revertido"


@_skip_db
def test_presupuesto_recupera_no_espera_ingesta_ni_ciclo_nuevo(monkeypatch):
    """Tras shadow cerrado, live y autorizacion de reversa en off, presupuesto-recupera ejecuta."""
    from app import metricas_listas

    with db_desde_template("orbit_ap_rec_cli") as (conn, dsn):
        env = _siembra_escenario(conn, bids_mode="shadow", con_metricas_ayer=False)
        _parcha_politica(monkeypatch, env)
        monkeypatch.setenv("ORBIT_DSN_DECIDE", dsn)

        # Ciclo shadow cerrado hoy.
        c_sh = _ciclo_cerrado_hoy(conn, _ANCLA - dt.timedelta(hours=1))
        assert c_sh > 0

        # Lote live aplicado y confirmado, luego grupo pasa a off y admin autoriza reversa.
        cycle_id, lote_live, _d_don, _d_rec = _crea_lote_live_manual(conn, env)
        cli_sim = ClienteSimuladoAmazon(
            {env["ext_donante"]: Decimal("200.03"), env["ext_receptora"]: Decimal("100.05")}
        )
        settings = conn.execute(
            "SELECT settings FROM config_version ORDER BY id DESC LIMIT 1"
        ).fetchone()[0]
        apply_presupuestos.aplica_presupuestos(
            conn,
            dsn=dsn,
            cliente=cli_sim,
            platform="amazon_mx",
            cycle_id=cycle_id,
            settings=settings,
        )
        cli_sim.puts.clear()

        _cambia_modo(
            conn,
            platform="amazon_mx",
            grupo_id=env["grupo_id"],
            modo_plat="off",
            modo_grupo="off",
            bids_mode="shadow",
        )
        conn.execute(
            "INSERT INTO presupuesto_reversa_autorizacion (lote_id, actor, go_literal)"
            " VALUES (%s, 'david', 'REVERTIR LOTE')",
            (lote_live,),
        )
        conn.commit()

        monkeypatch.setattr(
            metricas_listas,
            "guarda",
            lambda *a, **kw: (_ for _ in ()).throw(
                AssertionError("no debe llamar metricas_listas")
            ),
        )
        monkeypatch.setattr("app.cycle_apply._aplicador_real", _fabrica_simulada(cli_sim))

        exit_code = cli.main(
            [
                "presupuesto-recupera",
                "--platform",
                "amazon_mx",
                "--grupo-id",
                str(env["grupo_id"]),
                "--decided-at",
                _ANCLA.isoformat(),
            ]
        )
        assert exit_code == 0
        assert [ext for ext, _ in cli_sim.puts] == [env["ext_receptora"], env["ext_donante"]]
        assert cli_sim.remoto[env["ext_receptora"]] == Decimal("100.05")
        assert cli_sim.remoto[env["ext_donante"]] == Decimal("200.03")
        assert conn.execute("SELECT count(*) FROM decision WHERE kind = 'bid'").fetchone()[0] == 0
        assert (
            conn.execute(
                "SELECT count(*) FROM optimizer_cycle WHERE decision_committed_at IS NOT NULL"
            ).fetchone()[0]
            == 1
        )


@_skip_db
def test_presupuesto_ciclo_y_cliente_nuevo_live_no_quedan_sin_trabajo(monkeypatch):
    """Tras shadow cerrado, presupuesto-ciclo con bids off crea y aplica lote live completo."""
    from app import metricas_listas

    with db_desde_template("orbit_ap_ciclo_cli") as (conn, dsn):
        env = _siembra_escenario(
            conn, bids_mode="off", presup_plat_mode="shadow", presup_grupo_mode="shadow"
        )
        _parcha_politica(monkeypatch, env)
        monkeypatch.setenv("ORBIT_DSN_DECIDE", dsn)

        guarda_calls = {"n": 0}
        monkeypatch.setattr(
            metricas_listas,
            "guarda",
            lambda *a, **kw: guarda_calls.__setitem__("n", guarda_calls["n"] + 1) or True,
        )

        # 1) Ciclo shadow cerrado hoy.
        _ciclo_cerrado_hoy(conn, _ANCLA - dt.timedelta(hours=1))
        rc_sh = cli.main(
            [
                "presupuesto-ciclo",
                "--platform",
                "amazon_mx",
                "--grupo-id",
                str(env["grupo_id"]),
                "--decided-at",
                _ANCLA.isoformat(),
            ]
        )
        assert rc_sh == 0
        assert guarda_calls["n"] == 1

        # 2) Paso a live con bids off -> presupuesto-ciclo crea y aplica lote live.
        _cambia_modo(
            conn,
            platform="amazon_mx",
            grupo_id=env["grupo_id"],
            modo_plat="live",
            modo_grupo="live",
            bids_mode="off",
        )
        cli_sim = ClienteSimuladoAmazon(
            {env["ext_donante"]: Decimal("200.03"), env["ext_receptora"]: Decimal("100.05")}
        )
        monkeypatch.setattr("app.cycle_apply._aplicador_real", _fabrica_simulada(cli_sim))
        rc_lv = cli.main(
            [
                "presupuesto-ciclo",
                "--platform",
                "amazon_mx",
                "--grupo-id",
                str(env["grupo_id"]),
                "--decided-at",
                _ANCLA.isoformat(),
            ]
        )
        assert rc_lv == 0
        assert guarda_calls["n"] == 2
        assert [ext for ext, _ in cli_sim.puts] == [env["ext_donante"], env["ext_receptora"]]
        assert cli_sim.remoto[env["ext_donante"]] + cli_sim.remoto[env["ext_receptora"]] == Decimal(
            "300.08"
        )
        lotes_live = [
            e for e in estado_lotes(conn, plataforma="amazon_mx") if e.modo_origen == "live"
        ]
        assert len(lotes_live) == 1
        assert lotes_live[0].estado == "confirmado"
        assert conn.execute("SELECT count(*) FROM decision WHERE kind = 'bid'").fetchone()[0] == 0


@_skip_db
def test_migracion_0112_y_reversa_conservan_grants_y_triggers_auto04_en_copia():
    """Aplicar 0112 y su reversa en copia desechable preserva grants y triggers de AUTO-04."""
    with db_desde_template("orbit_ap_rev0112", autocommit=True) as (conn, _dsn):
        # Revertimos 0112 y re-aplicamos 0112 y volvemos a revertir para validar ida y vuelta.
        conn.execute(_REV_0112.read_text(encoding="utf-8"))
        conn.execute(_MIG_0112.read_text(encoding="utf-8"))
        conn.execute(_REV_0112.read_text(encoding="utf-8"))

        # Tablas de AUTO-04 siguen presentes.
        for obj in ("public.ubicacion_evaluacion", "public.ubicacion_sin_aplicar"):
            assert conn.execute("SELECT to_regclass(%s)", (obj,)).fetchone()[0] is not None
        # Trigger de frontera de roles de AUTO-04 intacto.
        assert (
            conn.execute(
                "SELECT count(*) FROM pg_trigger"
                " WHERE tgname = 'campana_ajuste_0104_frontera_roles'"
            ).fetchone()[0]
            == 1
        )
        # Grants de app_decide requeridos por AUTO-04 intactos.
        q_obs = (
            "SELECT has_table_privilege('app_decide', 'ads_campana_config_observation', 'INSERT')"
        )
        assert conn.execute(q_obs).fetchone()[0] is True
        assert (
            conn.execute(
                "SELECT has_sequence_privilege("
                " 'app_decide', 'ads_campana_config_observation_id_seq', 'USAGE')"
            ).fetchone()[0]
            is True
        )
        assert (
            conn.execute(
                "SELECT has_table_privilege('app_decide', 'campana_ajuste', 'INSERT')"
            ).fetchone()[0]
            is True
        )
        assert (
            conn.execute(
                "SELECT has_table_privilege('app_decide', 'ubicacion_evaluacion', 'INSERT')"
            ).fetchone()[0]
            is True
        )


@_skip_db
def test_reversa_autorizada_bloquea_aplicar_lote_original_con_receptora_pendiente(monkeypatch):
    """PR #898: reversa autorizada impide aplicar receptora pendiente (o lote sin efectos)."""
    # Escenario 1: donante A confirmada, receptora B pendiente (modo paso a off en medio).
    # Admin autoriza reversa; al volver a live el PUT de restauracion de A da timeout (incierto).
    # En ese mismo ciclo, aplica_presupuestos NO debe aplicar B ni subir el total > total_antes.
    with db_desde_template("orbit_ap_rev_pend") as (conn, dsn):
        env = _siembra_escenario(conn)
        _parcha_politica(monkeypatch, env)
        cycle_id, lote_id, _d_don, d_rec = _crea_lote_live_manual(conn, env)
        settings = conn.execute(
            "SELECT settings FROM config_version ORDER BY id DESC LIMIT 1"
        ).fetchone()[0]

        def _off_tras_donante(ext, cuerpo, cli):
            if ext == env["ext_donante"]:
                cli.remoto[ext] = Decimal("190.03")
                with psycopg.connect(dsn, autocommit=False) as c_m:
                    _cambia_modo(
                        c_m,
                        platform="amazon_mx",
                        grupo_id=env["grupo_id"],
                        modo_plat="off",
                        modo_grupo="off",
                        label="off-mid",
                    )
                return httpx.Response(207, json={"campaigns": [{"code": "200"}]})
            raise AssertionError("B no debe aplicarse tras cambiar a off")

        cli_sim = ClienteSimuladoAmazon(
            {env["ext_donante"]: Decimal("200.03"), env["ext_receptora"]: Decimal("100.05")},
            on_put=_off_tras_donante,
        )
        apply_presupuestos.aplica_presupuestos(
            conn,
            dsn=dsn,
            cliente=cli_sim,
            platform="amazon_mx",
            cycle_id=cycle_id,
            settings=settings,
        )
        assert [ext for ext, _ in cli_sim.puts] == [env["ext_donante"]]

        # Admin autoriza la reversa del lote L y el grupo vuelve a live.
        conn.execute(
            "INSERT INTO presupuesto_reversa_autorizacion (lote_id, actor, go_literal)"
            " VALUES (%s, 'david', 'REVERTIR LOTE')",
            (lote_id,),
        )
        conn.commit()
        _cambia_modo(
            conn,
            platform="amazon_mx",
            grupo_id=env["grupo_id"],
            modo_plat="live",
            modo_grupo="live",
            label="vuelve-live",
        )
        cli_sim.puts.clear()

        # En el ciclo live, la restauracion de A aplica en Amazon pero responde timeout (incierto).
        def _timeout_restaura_a(ext, cuerpo, cli):
            if ext == env["ext_donante"]:
                cli.remoto[ext] = Decimal("200.03")
                raise httpx.ReadTimeout("timeout al restaurar donante")
            raise AssertionError("receptora B nunca debe recibir PUT tras autorizar reversa")

        cli_sim.on_put = _timeout_restaura_a
        cycle.atender_plataforma(
            conn,
            "amazon_mx",
            owner="test:rev-to",
            ahora=_ANCLA + dt.timedelta(minutes=5),
            forzar=True,
            solo_presupuestos=True,
            grupo_presupuesto_id=env["grupo_id"],
            aplicador_factory=_fabrica_simulada(cli_sim),
        )
        # Solo salio el PUT de reversa de A; B recibio 0 PUT y 0 intentos.
        assert [ext for ext, _ in cli_sim.puts] == [env["ext_donante"]]
        assert (
            conn.execute(
                "SELECT count(*) FROM apply_attempt WHERE decision_id = %s", (d_rec,)
            ).fetchone()[0]
            == 0
        )

        # Tambien llamada directa a aplica_presupuesto_decision sobre B debe frenar con 0 PUT.
        dec_b = DecisionPresupuesto(
            decision_id=d_rec,
            lote_id=lote_id,
            campana_id=env["receptora"],
            campana_external_id=env["ext_receptora"],
            antes=Dinero(Decimal("100.05"), "MXN"),
            despues=Dinero(Decimal("110.05"), "MXN"),
            tipo_lote="redistribucion",
            modo_origen="live",
            inputs={"motor": "presupuesto", "rol": "receptora"},
        )
        cli_sim.on_put = None
        res_b = apply_presupuestos.aplica_presupuesto_decision(
            conn, cli_sim, platform="amazon_mx", decision=dec_b
        )
        assert res_b.put_enviado is False
        assert res_b.motivo == "orden_posterior"
        assert [ext for ext, _ in cli_sim.puts] == [env["ext_donante"]]

        # Reconciliacion confirma la restauracion de A: total == 300.08 (nunca supera total_antes).
        rec = apply_presupuestos.reconcilia_presupuestos(conn, cli_sim, "amazon_mx")
        conn.commit()
        assert rec.confirmados == 1
        assert cli_sim.remoto[env["ext_donante"]] == Decimal("200.03")
        assert cli_sim.remoto[env["ext_receptora"]] == Decimal("100.05")
        assert cli_sim.remoto[env["ext_donante"]] + cli_sim.remoto[env["ext_receptora"]] == Decimal(
            "300.08"
        )
        assert {e.lote_id: e.estado for e in estado_lotes(conn, plataforma="amazon_mx")}[
            lote_id
        ] == "revertido"

    # Escenario 2: lote sin efectos confirmados (sin_intentos) con reversa autorizada -> 0 PUT.
    with db_desde_template("orbit_ap_rev_sin_ef") as (conn, dsn):
        env = _siembra_escenario(conn)
        _parcha_politica(monkeypatch, env)
        _c_id, lote_sin, _d_don, _d_rec = _crea_lote_live_manual(conn, env, huella="sin-ef-1")
        conn.execute(
            "INSERT INTO presupuesto_reversa_autorizacion (lote_id, actor, go_literal)"
            " VALUES (%s, 'david', 'REVERTIR LOTE')",
            (lote_sin,),
        )
        conn.commit()
        cli_cero = ClienteSimuladoAmazon(
            {env["ext_donante"]: Decimal("200.03"), env["ext_receptora"]: Decimal("100.05")}
        )
        cycle.atender_plataforma(
            conn,
            "amazon_mx",
            owner="test:rev-sin-ef",
            ahora=_ANCLA + dt.timedelta(minutes=5),
            forzar=True,
            solo_presupuestos=True,
            grupo_presupuesto_id=env["grupo_id"],
            aplicador_factory=_fabrica_simulada(cli_cero),
        )
        assert cli_cero.puts == []
        est_sin = {e.lote_id: e for e in estado_lotes(conn, plataforma="amazon_mx")}[lote_sin]
        assert est_sin.es_terminal is True
        assert est_sin.estado == "invalidado"


@_skip_db
def test_reversa_con_dos_receptoras_y_una_superada_cierra_terminal_sin_restaurar_donante():
    """PR #898: con dos receptoras (B1 ok, B2 superada), donante se descarta y reversa cierra."""
    from app import presupuesto_io, presupuesto_reversa

    with db_desde_template("orbit_ap_rev_2rec") as (conn, dsn):
        env = _siembra_escenario(conn, tercera_campana=Decimal("50.00"))
        # Lote original: donante A (200.03 -> 180.03), receptora B1 (100.05 -> 110.05),
        # receptora B2 (50.00 -> 60.00). Todas confirmadas (total 350.08).
        cycle_id = conn.execute(
            "INSERT INTO optimizer_cycle (mode, platform) VALUES ('live', 'amazon_mx') RETURNING id"
        ).fetchone()[0]
        lote_orig = conn.execute(
            "INSERT INTO presupuesto_lote (huella, cycle_id, config_version_id, grupo_id,"
            " platform, moneda, tipo, modo_origen, evidencia_sha256, total_antes, total_despues)"
            " VALUES ('h-2rec', %s, %s, %s, 'amazon_mx', 'MXN', 'redistribucion', 'live',"
            " 'ev-2rec', 350.08, 350.08) RETURNING id",
            (cycle_id, env["cv"], env["grupo_id"]),
        ).fetchone()[0]
        decs_spec = (
            (env["donante"], Decimal("200.03"), Decimal("180.03"), "donante"),
            (env["receptora"], Decimal("100.05"), Decimal("110.05"), "receptora"),
            (env["tercera"], Decimal("50.00"), Decimal("60.00"), "receptora"),
        )
        t_orig = _ANCLA - dt.timedelta(minutes=20)
        for cid, old_v, new_v, rol in decs_spec:
            did = conn.execute(
                "INSERT INTO decision (cycle_id, ad_entity_id, kind, decided_at,"
                " config_version_id, data_observed_at, window_start, window_end, old_value,"
                " new_value, value_currency, inputs, presupuesto_lote_id)"
                " VALUES (%s, %s, 'budget', %s, %s, %s, %s, %s, %s, %s, 'MXN', %s::jsonb, %s)"
                " RETURNING id",
                (
                    cycle_id,
                    cid,
                    t_orig,
                    env["cv"],
                    _OBS_MET,
                    _W_INI,
                    _W_FIN,
                    old_v,
                    new_v,
                    json.dumps({"motor": "presupuesto", "rol": rol}),
                    lote_orig,
                ),
            ).fetchone()[0]
            conn.execute(
                "INSERT INTO apply_attempt (decision_id, seq, tipo, request_payload,"
                " quota_cobrada, resultado, finished_at)"
                " VALUES (%s, 1, 'normal', '{}'::jsonb, false, 'ok', now())",
                (did,),
            )
            conn.execute(
                "INSERT INTO decision_application (decision_id, confirmed_at, verify_ok,"
                " platform_ack) VALUES (%s, now(), true, '{\"ok\": true}'::jsonb)",
                (did,),
            )

        # Ajuste manual posterior sobre la segunda receptora B2 (tercera).
        cfg_b2 = ConfigCampana(
            campana_externa=env["ext_tercera"],
            presupuesto_diario=Decimal("75.00"),
            moneda="MXN",
            estrategia_puja="LEGACY_FOR_SALES",
            ajuste_top_pct=0,
            ajuste_resto_pct=0,
            ajuste_producto_pct=0,
        )
        conn.execute(
            "INSERT INTO campana_ajuste (campana_id, platform, clase, antes_config_id, despues,"
            " huella, actor, go_literal, creado_el, confirmado_el)"
            " VALUES (%s, 'amazon_mx', 'presupuesto', %s, %s::jsonb, 'h-man-b2', 'david',"
            " 'APLICAR AJUSTE', %s, %s)",
            (env["tercera"], env["cfg_tercera"], json.dumps(cfg_b2.como_json()), _ANCLA, _ANCLA),
        )
        ra_id = conn.execute(
            "INSERT INTO presupuesto_reversa_autorizacion (lote_id, actor, go_literal)"
            " VALUES (%s, 'david', 'REVERTIR LOTE') RETURNING id",
            (lote_orig,),
        ).fetchone()[0]
        conn.commit()

        cli = ClienteSimuladoAmazon(
            {
                env["ext_donante"]: Decimal("180.03"),
                env["ext_receptora"]: Decimal("110.05"),
                env["ext_tercera"]: Decimal("75.00"),
            }
        )
        res = apply_presupuestos.revierte_lote(
            conn, reversa_autorizacion_id=ra_id, dsn=dsn, cliente=cli
        )
        # B1 se reduce y confirma; B2 queda orden_posterior; donante A queda base_invalida (0 PUT).
        assert res.aplicadas == 1
        assert [ext for ext, _ in cli.puts] == [env["ext_receptora"]]
        assert cli.remoto[env["ext_receptora"]] == Decimal("100.05")
        assert cli.remoto[env["ext_donante"]] == Decimal("180.03")
        motivos_sa = {mot for _did, mot in res.sin_aplicar}
        assert "orden_posterior" in motivos_sa
        assert "base_invalida" in motivos_sa

        # La reversa llega a estado terminal y NO deja el grupo bloqueado ni reabre el ejecutor.
        lote_rev_id = res.lotes_procesados[0]
        estados = {e.lote_id: e for e in estado_lotes(conn, plataforma="amazon_mx")}
        assert estados[lote_rev_id].es_terminal is True
        assert estados[lote_rev_id].bloquea_grupo is False
        assert presupuesto_io.lote_abierto(conn, env["grupo_id"], "MXN") is False
        assert presupuesto_reversa.reversas_pendientes_o_en_curso(conn, "amazon_mx", ()) == ()


@_skip_db
def test_reversa_timeout_y_vacio_en_lectura_total_grupo_son_transitorios_y_reintentan():
    """PR #898 P1: timeout o lectura vacia del total del grupo no descarta restauracion."""
    # Caso 1: solo donante confirmada + receptora 400 (compensacion_pendiente).
    # Timeout y luego respuesta vacia en lectura del grupo NO deben persistir decision_sin_aplicar
    # ni invalidar la reversa; el siguiente intento debe restaurar al donante.
    with db_desde_template("orbit_ap_rev_trans1") as (conn, dsn):
        env = _siembra_escenario(conn)
        cycle_id, lote_orig, _d_don, _d_rec = _crea_lote_live_manual(conn, env)
        settings = conn.execute(
            "SELECT settings FROM config_version ORDER BY id DESC LIMIT 1"
        ).fetchone()[0]

        def _rec_400(ext, cuerpo, cli):
            if ext == env["ext_receptora"]:
                raise _api_error("400 receptora", 400)
            return None

        cli = ClienteSimuladoAmazon(
            {env["ext_donante"]: Decimal("200.03"), env["ext_receptora"]: Decimal("100.05")},
            on_put=_rec_400,
        )
        apply_presupuestos.aplica_presupuestos(
            conn, dsn=dsn, cliente=cli, platform="amazon_mx", cycle_id=cycle_id, settings=settings
        )
        assert {e.lote_id: e.estado for e in estado_lotes(conn, plataforma="amazon_mx")}[
            lote_orig
        ] == "compensacion_pendiente"
        ra_id = conn.execute(
            "INSERT INTO presupuesto_reversa_autorizacion (lote_id, actor, go_literal)"
            " VALUES (%s, 'david', 'REVERTIR LOTE') RETURNING id",
            (lote_orig,),
        ).fetchone()[0]
        conn.commit()
        cli.on_put = None
        cli.puts.clear()

        # 1) Timeout al leer las campanas activas del grupo para calcular el total proyectado.
        cli.on_list = lambda ids, _c: (
            (_ for _ in ()).throw(httpx.ReadTimeout("timeout lectura grupo"))
            if len(ids) > 1
            else None
        )
        res_to = apply_presupuestos.revierte_lote(
            conn, reversa_autorizacion_id=ra_id, dsn=dsn, cliente=cli
        )
        lote_rev = res_to.lotes_procesados[0]
        assert res_to.aplicadas == 0
        assert cli.puts == []
        assert (
            conn.execute(
                "SELECT count(*) FROM decision_sin_aplicar sa"
                " JOIN decision d ON d.id = sa.decision_id WHERE d.presupuesto_lote_id = %s",
                (lote_rev,),
            ).fetchone()[0]
            == 0
        )
        est1 = {e.lote_id: e for e in estado_lotes(conn, plataforma="amazon_mx")}
        assert est1[lote_rev].estado == "sin_intentos"
        assert est1[lote_rev].es_terminal is False

        # 2) Respuesta vacia/incompleta en lectura del grupo (presupuesto_activo_desconocido).
        cli.on_list = lambda ids, _c: (
            httpx.Response(200, json={"campaigns": []}) if len(ids) > 1 else None
        )
        res_vac = apply_presupuestos.revierte_lote(
            conn, reversa_autorizacion_id=ra_id, dsn=dsn, cliente=cli
        )
        assert res_vac.aplicadas == 0
        assert cli.puts == []
        assert (
            conn.execute(
                "SELECT count(*) FROM decision_sin_aplicar sa"
                " JOIN decision d ON d.id = sa.decision_id WHERE d.presupuesto_lote_id = %s",
                (lote_rev,),
            ).fetchone()[0]
            == 0
        )

        # 3) Amazon responde normal -> el reintento restaura al donante y cierra revertido.
        cli.on_list = None
        res_ok = apply_presupuestos.revierte_lote(
            conn, reversa_autorizacion_id=ra_id, dsn=dsn, cliente=cli
        )
        assert res_ok.aplicadas == 1
        assert [ext for ext, _ in cli.puts] == [env["ext_donante"]]
        assert cli.remoto[env["ext_donante"]] == Decimal("200.03")
        est_fin = {e.lote_id: e.estado for e in estado_lotes(conn, plataforma="amazon_mx")}
        assert est_fin[lote_orig] == "revertido"
        assert est_fin[lote_rev] == "confirmado"

    # Caso 2: lote completo (donante + receptora confirmadas); receptora reduce OK pero lectura
    # del total del grupo da timeout al restaurar donante -> NO marca revertido sin restaurar.
    with db_desde_template("orbit_ap_rev_trans2") as (conn, dsn):
        env = _siembra_escenario(conn)
        cycle_id, lote_orig, _d_don, _d_rec = _crea_lote_live_manual(conn, env)
        settings = conn.execute(
            "SELECT settings FROM config_version ORDER BY id DESC LIMIT 1"
        ).fetchone()[0]
        cli = ClienteSimuladoAmazon(
            {env["ext_donante"]: Decimal("200.03"), env["ext_receptora"]: Decimal("100.05")}
        )
        apply_presupuestos.aplica_presupuestos(
            conn, dsn=dsn, cliente=cli, platform="amazon_mx", cycle_id=cycle_id, settings=settings
        )
        ra_id = conn.execute(
            "INSERT INTO presupuesto_reversa_autorizacion (lote_id, actor, go_literal)"
            " VALUES (%s, 'david', 'REVERTIR LOTE') RETURNING id",
            (lote_orig,),
        ).fetchone()[0]
        conn.commit()
        cli.puts.clear()

        cli.on_list = lambda ids, _c: (
            (_ for _ in ()).throw(httpx.ReadTimeout("timeout grupo")) if len(ids) > 1 else None
        )
        res_p1 = apply_presupuestos.revierte_lote(
            conn, reversa_autorizacion_id=ra_id, dsn=dsn, cliente=cli
        )
        lote_rev = res_p1.lotes_procesados[0]
        assert res_p1.aplicadas == 1
        assert [ext for ext, _ in cli.puts] == [env["ext_receptora"]]
        est_mid = {e.lote_id: e.estado for e in estado_lotes(conn, plataforma="amazon_mx")}
        assert est_mid[lote_orig] != "revertido"
        assert est_mid[lote_rev] == "compensacion_pendiente"
        assert (
            conn.execute(
                "SELECT count(*) FROM decision_sin_aplicar sa"
                " JOIN decision d ON d.id = sa.decision_id WHERE d.presupuesto_lote_id = %s",
                (lote_rev,),
            ).fetchone()[0]
            == 0
        )

        # Siguiente ciclo: restaura donante sin repetir PUT a receptora.
        cli.on_list = None
        res_p2 = apply_presupuestos.revierte_lote(
            conn, reversa_autorizacion_id=ra_id, dsn=dsn, cliente=cli
        )
        assert res_p2.aplicadas == 1
        assert [ext for ext, _ in cli.puts] == [env["ext_receptora"], env["ext_donante"]]
        assert cli.remoto[env["ext_donante"]] == Decimal("200.03")
        assert cli.remoto[env["ext_receptora"]] == Decimal("100.05")
        est_fin2 = {e.lote_id: e.estado for e in estado_lotes(conn, plataforma="amazon_mx")}
        assert est_fin2[lote_orig] == "revertido"
        assert est_fin2[lote_rev] == "confirmado"

    # Caso 3: dos donantes en restauracion; timeout en la primera hace break (solo 1 sin_aplicar).
    with db_desde_template("orbit_ap_rev_trans3") as (conn, dsn):
        env = _siembra_escenario(conn, tercera_campana=Decimal("50.00"))
        cycle_id = conn.execute(
            "INSERT INTO optimizer_cycle (mode, platform) VALUES ('live', 'amazon_mx') RETURNING id"
        ).fetchone()[0]
        lote_orig = conn.execute(
            "INSERT INTO presupuesto_lote (huella, cycle_id, config_version_id, grupo_id,"
            " platform, moneda, tipo, modo_origen, evidencia_sha256, total_antes, total_despues)"
            " VALUES ('h-2don', %s, %s, %s, 'amazon_mx', 'MXN', 'redistribucion', 'live',"
            " 'ev-2don', 350.08, 350.08) RETURNING id",
            (cycle_id, env["cv"], env["grupo_id"]),
        ).fetchone()[0]
        for cid, old_v, new_v in (
            (env["donante"], Decimal("200.03"), Decimal("190.03")),
            (env["tercera"], Decimal("50.00"), Decimal("40.00")),
        ):
            did = conn.execute(
                "INSERT INTO decision (cycle_id, ad_entity_id, kind, decided_at,"
                " config_version_id, data_observed_at, window_start, window_end, old_value,"
                " new_value, value_currency, inputs, presupuesto_lote_id)"
                " VALUES (%s, %s, 'budget', %s, %s, %s, %s, %s, %s, %s, 'MXN', '{}'::jsonb, %s)"
                " RETURNING id",
                (
                    cycle_id,
                    cid,
                    _ANCLA,
                    env["cv"],
                    _OBS_MET,
                    _W_INI,
                    _W_FIN,
                    old_v,
                    new_v,
                    lote_orig,
                ),
            ).fetchone()[0]
            conn.execute(
                "INSERT INTO apply_attempt (decision_id, seq, tipo, request_payload,"
                " quota_cobrada, resultado, finished_at)"
                " VALUES (%s, 1, 'normal', '{}'::jsonb, false, 'ok', now())",
                (did,),
            )
            conn.execute(
                "INSERT INTO decision_application (decision_id, confirmed_at, verify_ok,"
                " platform_ack) VALUES (%s, now(), true, '{\"ok\": true}'::jsonb)",
                (did,),
            )
        ra_id = conn.execute(
            "INSERT INTO presupuesto_reversa_autorizacion (lote_id, actor, go_literal)"
            " VALUES (%s, 'david', 'REVERTIR LOTE') RETURNING id",
            (lote_orig,),
        ).fetchone()[0]
        conn.commit()
        cli3 = ClienteSimuladoAmazon(
            {
                env["ext_donante"]: Decimal("190.03"),
                env["ext_receptora"]: Decimal("100.05"),
                env["ext_tercera"]: Decimal("40.00"),
            },
            on_list=lambda ids, _c: (
                (_ for _ in ()).throw(httpx.ReadTimeout("timeout 2don")) if len(ids) > 1 else None
            ),
        )
        res3 = apply_presupuestos.revierte_lote(
            conn, reversa_autorizacion_id=ra_id, dsn=dsn, cliente=cli3
        )
        # El break detiene tras la primera donante sin intentar la segunda (exactamente 1 list).
        assert len(res3.sin_aplicar) == 1
        assert res3.sin_aplicar[0][1] == "sin_respuesta"
        assert len(cli3.lists) == 1
        assert cli3.puts == []
