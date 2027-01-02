"""Tests de integracion del ciclo de presupuestos y CLI (AUTO05-03 Step 4)."""

from __future__ import annotations

import datetime as dt
import json
from decimal import Decimal
from pathlib import Path

import httpx
import psycopg
import pytest
from test_schema import _postgres_obligatorio_ausente

from app import cli, cycle
from app.apply import Aplicador
from app.optimizer.presupuesto import Dinero, PoliticaPresupuesto
from app.optimizer.temporada_config import CampanaTopada
from tests.helpers.pg import db_desde_template

_ANCLA = dt.datetime(2026, 12, 13, 12, 0, tzinfo=dt.UTC)
_OBS_CFG = dt.datetime(2026, 11, 1, 8, 0, tzinfo=dt.UTC)
_OBS_MET = dt.datetime(2026, 12, 13, 6, 0, tzinfo=dt.UTC)
_W_FIN = dt.date(2026, 12, 3)  # D-10
_W_INI = dt.date(2026, 11, 4)  # 30d

_skip_db = pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN",
)


def _siembra_entorno_ciclo(
    conn: psycopg.Connection,
    *,
    platform: str = "amazon_mx",
    bids_mode: str = "shadow",
    presup_plat_mode: str = "shadow",
    presup_grupo_mode: str = "shadow",
    con_metricas_ayer: bool = True,
) -> dict:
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
        " VALUES ('lote-cy-1', %s::platform, 'collar', 'AC', 'CREAR', 'h-cy-1',"
        " '{}'::jsonb, 'shadow', 'applied')",
        (platform,),
    )
    grupo_id = conn.execute(
        "INSERT INTO campana_grupo (platform, tipo_producto, nombre_base, lote,"
        " target_acos_pct, target_derivado_pct, fraccion, target_procedencia, go_literal)"
        " VALUES (%s::platform, 'collar', 'AC', 'lote-cy-1', 27.37, 27.37, 0.50,"
        " 'margen_plataforma', 'CREAR') RETURNING id",
        (platform,),
    ).fetchone()[0]

    specs = (
        ("category_exact", "cy-rec", Decimal("100.05"), Decimal("98.00"), Decimal("800.00"), 3),
        ("auto_discovery", "cy-don", Decimal("200.03"), Decimal("10.00"), Decimal("100.00"), 1),
    )
    cids = []
    cfgs = []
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
        # Keyword con metricas frescas para que guarda_plataforma pase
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
            for d_off in (1, 2, 3, 4, 5, 6, 7, 8, 9, 10):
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

    conn.execute(
        "INSERT INTO ads_optimizer_goal (scope, platform, target_acos_pct, bid_floor,"
        " bid_ceiling, bid_currency, enabled, mode)"
        " VALUES ('platform', %s::platform, 27.37, 1.00, 45.00, %s::currency, true, %s)",
        (platform, moneda, bids_mode if bids_mode != "off" else "shadow"),
    )
    settings = {
        "ads_optimizer_mode": bids_mode,
        f"ads_target_acos_{platform}": "27.37",
        f"ads_bid_politica_{platform}": "niveles_v3",
    }
    if presup_plat_mode != "off":
        settings[f"ads_presupuesto_{platform}"] = presup_plat_mode
    if presup_grupo_mode != "off":
        settings[f"ads_presupuesto_grupo_{grupo_id}"] = presup_grupo_mode
    cv = conn.execute(
        "INSERT INTO config_version (label, settings) VALUES ('cy-init', %s::jsonb) RETURNING id",
        (json.dumps(settings),),
    ).fetchone()[0]
    conn.commit()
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
        piso_y_techo_por_campana={
            cids[0]: (Dinero(Decimal("50.00"), moneda), Dinero(Decimal("300.00"), moneda)),
            cids[1]: (Dinero(Decimal("100.00"), moneda), Dinero(Decimal("400.00"), moneda)),
        },
        max_movimiento_grupo=Dinero(Decimal("50.00"), moneda),
        max_total_grupo=Dinero(Decimal("500.00"), moneda),
    )
    return {
        "grupo_id": grupo_id,
        "receptora": cids[0],
        "donante": cids[1],
        "cfg_receptora": cfgs[0],
        "cfg_donante": cfgs[1],
        "cv": cv,
        "moneda": moneda,
        "platform": platform,
        "politica": pol,
    }


def _parcha_politica(monkeypatch, env: dict) -> None:
    from app import cycle_presupuesto

    monkeypatch.setattr(
        cycle_presupuesto,
        "carga_politica_para_grupo",
        lambda grupo_id, settings=None: env["politica"] if grupo_id == env["grupo_id"] else None,
    )


def _fabrica_espiada(
    llamadas: list[dict], presupuestos_vivos: dict[str, Decimal | None] | None = None
):
    """Fabrica de Aplicador falsa que registra llamadas y responde GET/list sin red real."""
    vivos = presupuestos_vivos or {}

    def _handler(request: httpx.Request) -> httpx.Response:
        llamadas.append({"method": request.method, "url": str(request.url)})
        if request.method == "PUT":
            return httpx.Response(500, json={"error": "put no esperado"})
        return httpx.Response(200, json={"campaigns": []})

    class _ClienteFalso:
        def __init__(self) -> None:
            self.llamadas = llamadas

        def list_sellado(self, path: str, payload: dict) -> httpx.Response:
            llamadas.append({"method": "POST_LIST", "path": path, "payload": payload})
            ids = (payload.get("campaignIdFilter") or {}).get("include") or []
            campanas = []
            for ext in ids:
                if ext in vivos and vivos[ext] is not None:
                    campanas.append({"campaignId": ext, "budget": {"budget": float(vivos[ext])}})
            return httpx.Response(200, json={"campaigns": campanas})

        def close(self) -> None:
            pass

    def _factory(conn, *, platform, cycle_id_ejecutor, owner, job_key, tick):
        llamadas.append({"event": "factory", "platform": platform, "cycle_id": cycle_id_ejecutor})
        ap = Aplicador(
            conn,
            platform=platform,
            cycle_id_ejecutor=cycle_id_ejecutor,
            owner=owner,
            job_key=job_key,
            tick=tick,
            transport=httpx.MockTransport(_handler),
        )
        cliente = _ClienteFalso()
        ap._cliente = lambda: cliente  # type: ignore[method-assign]
        return ap

    return _factory


@_skip_db
def test_ciclo_shadow_guarda_lote_y_no_hace_put(monkeypatch):
    """atender_plataforma con ads_presupuesto_amazon_mx='shadow' crea lote y cero PUT."""
    with db_desde_template("orbit_cy_sh") as (conn, _dsn):
        env = _siembra_entorno_ciclo(
            conn, bids_mode="shadow", presup_plat_mode="shadow", presup_grupo_mode="shadow"
        )
        _parcha_politica(monkeypatch, env)
        llamadas: list[dict] = []

        at = cycle.atender_plataforma(
            conn,
            "amazon_mx",
            owner="test:sh",
            ahora=_ANCLA,
            aplicador_factory=_fabrica_espiada(llamadas),
        )
        assert at.ciclo is not None
        assert at.ciclo.status == "done"

        lotes = conn.execute(
            "SELECT id, modo_origen, tipo, total_antes, total_despues"
            " FROM presupuesto_lote WHERE grupo_id = %s",
            (env["grupo_id"],),
        ).fetchall()
        assert len(lotes) == 1
        assert lotes[0][1] == "shadow"
        assert lotes[0][2] == "redistribucion"
        assert lotes[0][3] == lotes[0][4] == Decimal("300.0800")

        decs = conn.execute(
            "SELECT ad_entity_id, old_value, new_value, value_currency"
            " FROM decision WHERE presupuesto_lote_id = %s AND kind = 'budget' ORDER BY id",
            (lotes[0][0],),
        ).fetchall()
        assert len(decs) == 2
        assert all(d[3] == "MXN" for d in decs)
        assert not any(c.get("method") == "PUT" for c in llamadas)
        assert not any(c.get("event") == "factory" for c in llamadas)


@_skip_db
def test_presupuesto_modo_escribe_plataforma_y_grupo_atomicamente(monkeypatch, capsys):
    """presupuesto-modo crea una sola config_version, valida current y --mostrar no escribe."""
    with db_desde_template("orbit_cy_modo") as (conn, dsn):
        env = _siembra_entorno_ciclo(
            conn, bids_mode="off", presup_plat_mode="off", presup_grupo_mode="off"
        )
        monkeypatch.setenv("ORBIT_DSN_ADMIN", dsn)

        n_antes = conn.execute("SELECT count(*) FROM config_version").fetchone()[0]
        # --mostrar no escribe y reporta modo efectivo off.
        rc = cli.main(
            [
                "presupuesto-modo",
                "--platform",
                "amazon_mx",
                "--grupo-id",
                str(env["grupo_id"]),
                "--mostrar",
            ]
        )
        assert rc == 0
        salida = capsys.readouterr().out
        assert "efectivo=off" in salida
        assert conn.execute("SELECT count(*) FROM config_version").fetchone()[0] == n_antes

        # Escribir plataforma y grupo atomicamente en una sola config_version.
        rc = cli.main(
            [
                "presupuesto-modo",
                "--platform",
                "amazon_mx",
                "--grupo-id",
                str(env["grupo_id"]),
                "--modo",
                "shadow",
                "--base-config-version-id",
                "current",
            ]
        )
        assert rc == 0
        assert conn.execute("SELECT count(*) FROM config_version").fetchone()[0] == n_antes + 1
        settings = conn.execute(
            "SELECT settings FROM config_version ORDER BY id DESC LIMIT 1"
        ).fetchone()[0]
        assert settings["ads_presupuesto_amazon_mx"] == "shadow"
        assert settings[f"ads_presupuesto_grupo_{env['grupo_id']}"] == "shadow"

        # --mostrar refleja el modo efectivo shadow sin escribir.
        rc = cli.main(
            [
                "presupuesto-modo",
                "--platform",
                "amazon_mx",
                "--grupo-id",
                str(env["grupo_id"]),
                "--mostrar",
            ]
        )
        assert rc == 0
        assert "efectivo=shadow" in capsys.readouterr().out
        assert conn.execute("SELECT count(*) FROM config_version").fetchone()[0] == n_antes + 1

        # Si current cambia antes del commit, aborta (exit != 0) sin escribir.
        from app import config_write

        orig_vig = config_write.config_vigente_id

        def _vig_viejo(c):
            actual = orig_vig(c)
            # Otro proceso inserta una config nueva antes del guarda_config.
            with psycopg.connect(dsn, autocommit=True) as otra:
                otra.execute(
                    "INSERT INTO config_version (label, settings) VALUES ('carrera', '{}'::jsonb)"
                )
            return actual

        monkeypatch.setattr(config_write, "config_vigente_id", _vig_viejo)
        rc_fail = cli.main(
            [
                "presupuesto-modo",
                "--platform",
                "amazon_mx",
                "--grupo-id",
                str(env["grupo_id"]),
                "--modo",
                "live",
                "--base-config-version-id",
                "current",
            ]
        )
        assert rc_fail != 0


@_skip_db
def test_shadow_a_live_no_aplica_el_lote_shadow(monkeypatch):
    """Cambiar de shadow a live crea otra liberacion live; el lote shadow queda sin intentos."""
    with db_desde_template("orbit_cy_s2l") as (conn, _dsn):
        env = _siembra_entorno_ciclo(
            conn, bids_mode="off", presup_plat_mode="shadow", presup_grupo_mode="shadow"
        )
        _parcha_politica(monkeypatch, env)
        llamadas: list[dict] = []

        at1 = cycle.atender_plataforma(
            conn,
            "amazon_mx",
            owner="test:s1",
            ahora=_ANCLA,
            solo_presupuestos=True,
            aplicador_factory=_fabrica_espiada(llamadas),
        )
        assert at1.ciclo is not None
        lote_sh = conn.execute(
            "SELECT id FROM presupuesto_lote WHERE modo_origen = 'shadow'"
        ).fetchone()[0]

        # Cambiamos a live en config_version.
        conn.execute(
            "INSERT INTO config_version (label, settings) VALUES ('a-live', %s::jsonb)",
            (
                json.dumps(
                    {
                        "ads_optimizer_mode": "off",
                        "ads_target_acos_amazon_mx": "27.37",
                        "ads_presupuesto_amazon_mx": "live",
                        f"ads_presupuesto_grupo_{env['grupo_id']}": "live",
                    }
                ),
            ),
        )
        conn.commit()

        at2 = cycle.atender_plataforma(
            conn,
            "amazon_mx",
            owner="test:s2",
            ahora=_ANCLA,
            solo_presupuestos=True,
            aplicador_factory=_fabrica_espiada(llamadas),
        )
        assert at2.ciclo is not None
        lotes = conn.execute("SELECT id, modo_origen FROM presupuesto_lote ORDER BY id").fetchall()
        assert len(lotes) == 2
        assert lotes[0] == (lote_sh, "shadow")
        assert lotes[1][1] == "live"
        intentos_shadow = conn.execute(
            "SELECT count(*) FROM apply_attempt a"
            " JOIN decision d ON d.id = a.decision_id"
            " WHERE d.presupuesto_lote_id = %s",
            (lote_sh,),
        ).fetchone()[0]
        assert intentos_shadow == 0


@_skip_db
def test_recuperacion_presupuesto_no_depende_de_bids(monkeypatch):
    """Bids off + lote live incierto abre recuperacion, construye cliente y respeta modos."""
    with db_desde_template("orbit_cy_rec") as (conn, _dsn):
        env = _siembra_entorno_ciclo(
            conn, bids_mode="off", presup_plat_mode="live", presup_grupo_mode="live"
        )
        _parcha_politica(monkeypatch, env)

        # Sembramos un lote shadow y un lote live incierto (con intento abierto).
        c_prev = conn.execute(
            "INSERT INTO optimizer_cycle (mode, platform, status, finished_at)"
            " VALUES ('live', 'amazon_mx', 'done', now()) RETURNING id"
        ).fetchone()[0]
        l_sh = conn.execute(
            "INSERT INTO presupuesto_lote (huella, cycle_id, config_version_id, grupo_id,"
            " platform, moneda, tipo, modo_origen, evidencia_sha256, total_antes, total_despues)"
            " VALUES ('rec-sh', %s, %s, %s, 'amazon_mx', 'MXN', 'redistribucion', 'shadow',"
            " 'ev-sh', 300.08, 300.08) RETURNING id",
            (c_prev, env["cv"], env["grupo_id"]),
        ).fetchone()[0]
        l_live = conn.execute(
            "INSERT INTO presupuesto_lote (huella, cycle_id, config_version_id, grupo_id,"
            " platform, moneda, tipo, modo_origen, evidencia_sha256, total_antes, total_despues)"
            " VALUES ('rec-lv', %s, %s, %s, 'amazon_mx', 'MXN', 'redistribucion', 'live',"
            " 'ev-lv', 300.08, 300.08) RETURNING id",
            (c_prev, env["cv"], env["grupo_id"]),
        ).fetchone()[0]
        d_don = conn.execute(
            "INSERT INTO decision (cycle_id, ad_entity_id, kind, decided_at, config_version_id,"
            " data_observed_at, window_start, window_end, old_value, new_value, value_currency,"
            " inputs, presupuesto_lote_id)"
            " VALUES (%s, %s, 'budget', %s, %s, %s, %s, %s, 200.03, 190.02, 'MXN', '{}'::jsonb, %s)"
            " RETURNING id",
            (c_prev, env["donante"], _ANCLA, env["cv"], _OBS_MET, _W_INI, _W_FIN, l_live),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO decision (cycle_id, ad_entity_id, kind, decided_at, config_version_id,"
            " data_observed_at, window_start, window_end, old_value, new_value, value_currency,"
            " inputs, presupuesto_lote_id)"
            " VALUES (%s, %s, 'budget', %s, %s, %s, %s, %s, 100.05, 110.06, 'MXN',"
            " '{}'::jsonb, %s)",
            (c_prev, env["receptora"], _ANCLA, env["cv"], _OBS_MET, _W_INI, _W_FIN, l_live),
        )
        conn.execute(
            "INSERT INTO apply_attempt (decision_id, seq, tipo, request_payload, quota_cobrada)"
            " VALUES (%s, 1, 'normal', '{}'::jsonb, false)",
            (d_don,),
        )
        conn.commit()

        # 1) live -> off: impide nuevos lotes/PUT, pero permite GET de conciliacion con cliente.
        conn.execute(
            "INSERT INTO config_version (label, settings) VALUES ('a-off', %s::jsonb)",
            (json.dumps({"ads_optimizer_mode": "off"}),),
        )
        conn.commit()
        llamadas_off: list[dict] = []
        at_off = cycle.atender_plataforma(
            conn,
            "amazon_mx",
            owner="test:off",
            ahora=_ANCLA,
            aplicador_factory=_fabrica_espiada(llamadas_off, {"cy-don": Decimal("190.02")}),
        )
        assert at_off.ciclo is not None
        assert any(c.get("event") == "factory" for c in llamadas_off)
        assert any(c.get("method") == "POST_LIST" for c in llamadas_off)
        assert not any(c.get("method") == "PUT" for c in llamadas_off)
        # El intento de donante se reconcilio como confirmado por lectura (190.02)!
        assert (
            conn.execute(
                "SELECT verify_ok FROM decision_application WHERE decision_id = %s", (d_don,)
            ).fetchone()[0]
            is True
        )
        # El lote shadow sigue intacto y no se crearon lotes nuevos.
        assert conn.execute("SELECT count(*) FROM presupuesto_lote").fetchone()[0] == 2
        assert (
            conn.execute(
                "SELECT estado FROM v_presupuesto_lote_estado WHERE lote_id = %s", (l_sh,)
            ).fetchone()[0]
            == "shadow"
        )

        # 2) Al volver a live, solo continua el mismo lote live (no crea otro lote ni toca shadow).
        conn.execute(
            "INSERT INTO config_version (label, settings) VALUES ('vuelve-live', %s::jsonb)",
            (
                json.dumps(
                    {
                        "ads_optimizer_mode": "off",
                        "ads_presupuesto_amazon_mx": "live",
                        f"ads_presupuesto_grupo_{env['grupo_id']}": "live",
                    }
                ),
            ),
        )
        conn.commit()
        llamadas_live: list[dict] = []
        at_live = cycle.atender_plataforma(
            conn,
            "amazon_mx",
            owner="test:vuelve-live",
            ahora=_ANCLA,
            aplicador_factory=_fabrica_espiada(llamadas_live),
        )
        assert at_live.ciclo is not None
        assert any(c.get("event") == "factory" for c in llamadas_live)
        assert conn.execute("SELECT count(*) FROM presupuesto_lote").fetchone()[0] == 2


@_skip_db
def test_recupera_abre_tras_ciclo_cerrado_sin_metricas_ni_origen_nuevo(monkeypatch, capsys):
    """presupuesto-recupera omite metricas_listas, no abre origen ni bids y sin trabajo para."""
    from app import metricas_listas

    with db_desde_template("orbit_cy_rec_cli") as (conn, dsn):
        env = _siembra_entorno_ciclo(
            conn,
            bids_mode="shadow",
            presup_plat_mode="shadow",
            presup_grupo_mode="shadow",
            con_metricas_ayer=False,
        )
        _parcha_politica(monkeypatch, env)
        monkeypatch.setenv("ORBIT_DSN_DECIDE", dsn)

        # Ciclo shadow cerrado hoy con decision_committed_at.
        c_cerrado = conn.execute(
            "INSERT INTO optimizer_cycle (mode, platform, status, finished_at)"
            " VALUES ('shadow', 'amazon_mx', 'done', now()) RETURNING id"
        ).fetchone()[0]
        conn.execute(
            "UPDATE optimizer_cycle SET decision_committed_at = %s WHERE id = %s",
            (_ANCLA - dt.timedelta(hours=1), c_cerrado),
        )
        conn.commit()

        guarda_llamada = {"n": 0}

        def _guarda_prohibida(*args, **kwargs):
            guarda_llamada["n"] += 1
            raise AssertionError("presupuesto-recupera no debe llamar metricas_listas.guarda")

        monkeypatch.setattr(metricas_listas, "guarda", _guarda_prohibida)

        # 1) Sin lote live ni autorizacion pendiente -> sin_trabajo y cero llamadas externas.
        llamadas_vacio: list[dict] = []
        monkeypatch.setattr("app.cycle_apply._aplicador_real", _fabrica_espiada(llamadas_vacio))
        rc0 = cli.main(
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
        assert rc0 == 0
        assert "sin_trabajo" in capsys.readouterr().out
        assert guarda_llamada["n"] == 0
        assert llamadas_vacio == []

        # 2) Sonda live + reversa pendiente -> abre ejecutor sin origen nuevo ni bids.
        l_live = conn.execute(
            "INSERT INTO presupuesto_lote (huella, cycle_id, config_version_id, grupo_id,"
            " platform, moneda, tipo, modo_origen, evidencia_sha256, total_antes, total_despues)"
            " VALUES ('rec-cli-lv', %s, %s, %s, 'amazon_mx', 'MXN', 'redistribucion', 'live',"
            " 'ev-cli', 300.08, 300.08) RETURNING id",
            (c_cerrado, env["cv"], env["grupo_id"]),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO presupuesto_reversa_autorizacion (lote_id, actor, go_literal)"
            " VALUES (%s, 'david', 'REVERTIR LOTE')",
            (l_live,),
        )
        conn.commit()

        llamadas_rev: list[dict] = []
        monkeypatch.setattr("app.cycle_apply._aplicador_real", _fabrica_espiada(llamadas_rev))
        rc1 = cli.main(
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
        assert rc1 == 0
        assert guarda_llamada["n"] == 0
        assert any(c.get("event") == "factory" for c in llamadas_rev)
        # Cero decisiones de bids abiertas y cero lotes nuevos de politica.
        assert conn.execute("SELECT count(*) FROM decision WHERE kind = 'bid'").fetchone()[0] == 0
        assert (
            conn.execute(
                "SELECT count(*) FROM presupuesto_lote WHERE tipo = 'redistribucion'"
            ).fetchone()[0]
            == 1
        )

    # Techo de lineas de app/cycle.py <= 1148.
    cycle_lines = len(
        (Path(__file__).resolve().parents[1] / "app" / "cycle.py")
        .read_text(encoding="utf-8")
        .splitlines()
    )
    assert cycle_lines <= 1148, f"app/cycle.py tiene {cycle_lines} lineas (> 1148)"


@_skip_db
def test_cliente_presupuesto_existe_para_lote_nuevo_live_con_bids_apagado(monkeypatch):
    """ads_optimizer_mode='off' + grupo live omite bids pero pasa cliente_presupuesto != None."""
    from app import cycle_presupuesto, cycle_recorrido

    with db_desde_template("orbit_cy_cli_live") as (conn, _dsn):
        env = _siembra_entorno_ciclo(
            conn, bids_mode="off", presup_plat_mode="live", presup_grupo_mode="live"
        )
        _parcha_politica(monkeypatch, env)

        # Verificamos que _fase_lecturas de bids NO se llama cuando bids esta off.
        bids_lecturas_llamado = {"n": 0}
        orig_lect = cycle_recorrido._fase_lecturas

        def _spy_lecturas(*args, **kwargs):
            bids_lecturas_llamado["n"] += 1
            return orig_lect(*args, **kwargs)

        monkeypatch.setattr(cycle, "_fase_lecturas", _spy_lecturas)

        clientes_recibidos: list[object] = []
        orig_aplica = cycle_presupuesto.fase_apply_presupuestos

        def _spy_aplica(c, **kwargs):
            clientes_recibidos.append(kwargs.get("cliente_presupuesto"))
            return orig_aplica(c, **kwargs)

        monkeypatch.setattr(cycle_presupuesto, "fase_apply_presupuestos", _spy_aplica)

        llamadas: list[dict] = []
        at = cycle.atender_plataforma(
            conn,
            "amazon_mx",
            owner="test:live-bids-off",
            ahora=_ANCLA,
            aplicador_factory=_fabrica_espiada(llamadas),
        )
        assert at.ciclo is not None
        assert bids_lecturas_llamado["n"] == 0
        assert len(clientes_recibidos) == 1
        assert clientes_recibidos[0] is not None
        assert (
            conn.execute(
                "SELECT count(*) FROM presupuesto_lote WHERE modo_origen = 'live'"
            ).fetchone()[0]
            == 1
        )

    # En grupo shadow con bids off: cero escrituras externas ni construccion de cliente.
    with db_desde_template("orbit_cy_cli_sh") as (conn, _dsn):
        env_sh = _siembra_entorno_ciclo(
            conn, bids_mode="off", presup_plat_mode="shadow", presup_grupo_mode="shadow"
        )
        _parcha_politica(monkeypatch, env_sh)
        llamadas_sh: list[dict] = []
        at_sh = cycle.atender_plataforma(
            conn,
            "amazon_mx",
            owner="test:sh-bids-off",
            ahora=_ANCLA,
            aplicador_factory=_fabrica_espiada(llamadas_sh),
        )
        assert at_sh.ciclo is not None
        assert llamadas_sh == []


@_skip_db
def test_presupuesto_ciclo_crea_sonda_tras_ciclo_cerrado(monkeypatch):
    """presupuesto-ciclo conserva metricas_listas, crea live tras shadow y no suprime bids."""
    from app import metricas_listas

    with db_desde_template("orbit_cy_sonda") as (conn, dsn):
        env = _siembra_entorno_ciclo(
            conn, bids_mode="shadow", presup_plat_mode="shadow", presup_grupo_mode="shadow"
        )
        _parcha_politica(monkeypatch, env)
        monkeypatch.setenv("ORBIT_DSN_DECIDE", dsn)

        guarda_calls = {"n": 0}
        monkeypatch.setattr(
            metricas_listas,
            "guarda",
            lambda *a, **kw: guarda_calls.__setitem__("n", guarda_calls["n"] + 1) or True,
        )

        # 1) presupuesto-ciclo en shadow antes del ciclo diario de bids:
        #    NO debe escribir decision_committed_at ni suprimir el ciclo diario de bids.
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
        assert (
            conn.execute(
                "SELECT count(*) FROM optimizer_cycle WHERE decision_committed_at IS NOT NULL"
            ).fetchone()[0]
            == 0
        )
        assert conn.execute("SELECT count(*) FROM decision WHERE kind = 'bid'").fetchone()[0] == 0
        # El plan diario de bids sigue disponible (no suprimido)!
        assert cycle.motivo_de_salto(conn, "amazon_mx", ahora=_ANCLA) is None

        # 2) Ahora corre y cierra el ciclo diario normal (sella decision_committed_at).
        at_diario = cycle.atender_plataforma(conn, "amazon_mx", owner="test:diario", ahora=_ANCLA)
        assert at_diario.ciclo is not None
        assert cycle.motivo_de_salto(conn, "amazon_mx", ahora=_ANCLA) is not None

        # 3) Cambiamos presupuesto a live y corremos presupuesto-ciclo tras ciclo diario cerrado:
        #    crea liberacion live nueva sin abrir bids ni pisar el ciclo diario.
        conn.execute(
            "INSERT INTO config_version (label, settings) VALUES ('sonda-live', %s::jsonb)",
            (
                json.dumps(
                    {
                        "ads_optimizer_mode": "shadow",
                        "ads_target_acos_amazon_mx": "27.37",
                        "ads_presupuesto_amazon_mx": "live",
                        f"ads_presupuesto_grupo_{env['grupo_id']}": "live",
                    }
                ),
            ),
        )
        conn.commit()
        llamadas: list[dict] = []
        monkeypatch.setattr("app.cycle_apply._aplicador_real", _fabrica_espiada(llamadas))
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
        assert (
            conn.execute(
                "SELECT count(*) FROM presupuesto_lote WHERE modo_origen = 'live'"
            ).fetchone()[0]
            == 1
        )
        # Ningun envelope solo_presupuestos escribio decision_committed_at.
        comprometidos = conn.execute(
            "SELECT count(*) FROM optimizer_cycle WHERE decision_committed_at IS NOT NULL"
        ).fetchone()[0]
        assert comprometidos == 1  # solo el ciclo diario normal


@_skip_db
def test_estados_de_lectura_y_crash_tienen_desenlace():
    """Lectura confirma destino/anterior/ambigua/rechazo tras donante y crash sin duplicar."""
    from app.presupuesto_io import (
        estado_lotes,
        reconcilia_intento_presupuesto,
        registra_intento_presupuesto,
    )

    with db_desde_template("orbit_cy_crash") as (conn, _dsn):
        env = _siembra_entorno_ciclo(
            conn, bids_mode="off", presup_plat_mode="live", presup_grupo_mode="live"
        )
        c_id = conn.execute(
            "INSERT INTO optimizer_cycle (mode, platform) VALUES ('live', 'amazon_mx') RETURNING id"
        ).fetchone()[0]

        def _nuevo_lote(tag: str) -> tuple[int, int, int]:
            lid = conn.execute(
                "INSERT INTO presupuesto_lote (huella, cycle_id, config_version_id, grupo_id,"
                " platform, moneda, tipo, modo_origen, evidencia_sha256, total_antes,"
                " total_despues) VALUES (%s, %s, %s, %s, 'amazon_mx', 'MXN', 'redistribucion',"
                " 'live', %s, 300.08, 300.08) RETURNING id",
                (f"h-{tag}", c_id, env["cv"], env["grupo_id"], f"ev-{tag}"),
            ).fetchone()[0]
            d_don = conn.execute(
                "INSERT INTO decision (cycle_id, ad_entity_id, kind, decided_at,"
                " config_version_id, data_observed_at, window_start, window_end, old_value,"
                " new_value, value_currency, inputs, presupuesto_lote_id)"
                " VALUES (%s, %s, 'budget', %s, %s, %s, %s, %s, 200.03, 190.02, 'MXN',"
                " '{}'::jsonb, %s) RETURNING id",
                (c_id, env["donante"], _ANCLA, env["cv"], _OBS_MET, _W_INI, _W_FIN, lid),
            ).fetchone()[0]
            d_rec = conn.execute(
                "INSERT INTO decision (cycle_id, ad_entity_id, kind, decided_at,"
                " config_version_id, data_observed_at, window_start, window_end, old_value,"
                " new_value, value_currency, inputs, presupuesto_lote_id)"
                " VALUES (%s, %s, 'budget', %s, %s, %s, %s, %s, 100.05, 110.06, 'MXN',"
                " '{}'::jsonb, %s) RETURNING id",
                (c_id, env["receptora"], _ANCLA, env["cv"], _OBS_MET, _W_INI, _W_FIN, lid),
            ).fetchone()[0]
            conn.commit()
            return lid, d_don, d_rec

        # 1) Crash antes del ledger -> sin_intentos (recuperable sin duplicar lote).
        lid1, d1_don, d1_rec = _nuevo_lote("c1")
        assert {e.lote_id: e.estado for e in estado_lotes(conn, plataforma="amazon_mx")}[
            lid1
        ] == "sin_intentos"

        # 2) Crash despues del ledger / antes del PUT: lectura de anterior -> reconciliado.
        with conn.transaction():
            att1 = registra_intento_presupuesto(
                conn,
                decision_id=d1_don,
                grupo_id=env["grupo_id"],
                request_payload={"budget": "190.02"},
                tipo="normal",
            )
        assert {e.lote_id: e.estado for e in estado_lotes(conn, plataforma="amazon_mx")}[
            lid1
        ] == "incierto"

        # Lectura ambigua (None) mantiene incierto.
        with conn.transaction():
            reconcilia_intento_presupuesto(
                conn,
                decision_id=d1_don,
                attempt_id=att1,
                presupuesto_vivo=None,
                antes=Decimal("200.03"),
                destino=Decimal("190.02"),
                cycle_id_ejecutor=c_id,
            )
        assert {e.lote_id: e.estado for e in estado_lotes(conn, plataforma="amazon_mx")}[
            lid1
        ] == "incierto"

        # Lectura confirma valor anterior (200.03) -> reconciliado (permite seq=2 del mismo lote).
        with conn.transaction():
            reconcilia_intento_presupuesto(
                conn,
                decision_id=d1_don,
                attempt_id=att1,
                presupuesto_vivo=Decimal("200.03"),
                antes=Decimal("200.03"),
                destino=Decimal("190.02"),
                cycle_id_ejecutor=c_id,
            )
        assert {e.lote_id: e.estado for e in estado_lotes(conn, plataforma="amazon_mx")}[
            lid1
        ] == "reconciliado"

        # 3) Crash despues del PUT: lectura confirma destino (190.02) en donante; luego receptora
        #    encuentra cambio externo (125.00) -> compensacion_pendiente (sin doble PUT).
        with conn.transaction():
            att2 = registra_intento_presupuesto(
                conn,
                decision_id=d1_don,
                grupo_id=env["grupo_id"],
                request_payload={"budget": "190.02"},
                tipo="normal",
            )
            reconcilia_intento_presupuesto(
                conn,
                decision_id=d1_don,
                attempt_id=att2,
                presupuesto_vivo=Decimal("190.02"),
                antes=Decimal("200.03"),
                destino=Decimal("190.02"),
                cycle_id_ejecutor=c_id,
            )
            att_r = registra_intento_presupuesto(
                conn,
                decision_id=d1_rec,
                grupo_id=env["grupo_id"],
                request_payload={"budget": "110.06"},
                tipo="normal",
            )
            reconcilia_intento_presupuesto(
                conn,
                decision_id=d1_rec,
                attempt_id=att_r,
                presupuesto_vivo=Decimal("125.00"),
                antes=Decimal("100.05"),
                destino=Decimal("110.06"),
                cycle_id_ejecutor=c_id,
            )
        assert {e.lote_id: e.estado for e in estado_lotes(conn, plataforma="amazon_mx")}[
            lid1
        ] == "compensacion_pendiente"
        # Numero exacto de intentos registrados sin duplicacion: 2 en donante + 1 en receptora.
        assert (
            conn.execute(
                "SELECT count(*) FROM apply_attempt WHERE decision_id IN (%s, %s)",
                (d1_don, d1_rec),
            ).fetchone()[0]
            == 3
        )


@_skip_db
def test_reconcilia_presupuesto_parsea_httpx_response_y_aisla_errores_5xx():
    """list_sellado devuelve httpx.Response; JSON invalido = incierto y 5xx en apply se aisla."""
    from app import cycle_presupuesto
    from app.ads.client import AdsApiError
    from app.presupuesto_io import estado_lotes, registra_intento_presupuesto

    class _ClienteResp:
        def __init__(self, resultado):
            self._resultado = resultado

        def list_sellado(self, path: str, payload: dict) -> httpx.Response:
            if isinstance(self._resultado, Exception):
                raise self._resultado
            return self._resultado

    with db_desde_template("orbit_cy_resp") as (conn, _dsn):
        env = _siembra_entorno_ciclo(
            conn, bids_mode="live", presup_plat_mode="live", presup_grupo_mode="live"
        )
        c_id = conn.execute(
            "INSERT INTO optimizer_cycle (mode, platform) VALUES ('live', 'amazon_mx') RETURNING id"
        ).fetchone()[0]
        lid = conn.execute(
            "INSERT INTO presupuesto_lote (huella, cycle_id, config_version_id, grupo_id,"
            " platform, moneda, tipo, modo_origen, evidencia_sha256, total_antes, total_despues)"
            " VALUES ('h-resp', %s, %s, %s, 'amazon_mx', 'MXN', 'redistribucion', 'live',"
            " 'ev-resp', 300.08, 300.08) RETURNING id",
            (c_id, env["cv"], env["grupo_id"]),
        ).fetchone()[0]
        d_don = conn.execute(
            "INSERT INTO decision (cycle_id, ad_entity_id, kind, decided_at, config_version_id,"
            " data_observed_at, window_start, window_end, old_value, new_value, value_currency,"
            " inputs, presupuesto_lote_id)"
            " VALUES (%s, %s, 'budget', %s, %s, %s, %s, %s, 200.03, 190.03, 'MXN',"
            " '{}'::jsonb, %s) RETURNING id",
            (c_id, env["donante"], _ANCLA, env["cv"], _OBS_MET, _W_INI, _W_FIN, lid),
        ).fetchone()[0]
        with conn.transaction():
            registra_intento_presupuesto(
                conn,
                decision_id=d_don,
                grupo_id=env["grupo_id"],
                request_payload={"budget": "190.03"},
            )
        conn.commit()

        # 1) JSON ilegible, lista o campaigns no-lista -> lectura ambigua (incierto).
        for resp_mala in (
            httpx.Response(200, content=b"<html>502</html>"),
            httpx.Response(200, json=["no-objeto"]),
            httpx.Response(200, json={"campaigns": "invalido"}),
        ):
            with conn.transaction():
                res = cycle_presupuesto.reconcilia_lotes_presupuesto(
                    conn, _ClienteResp(resp_mala), "amazon_mx", cycle_id_ejecutor=c_id
                )
            assert res == {
                "revisados": 1,
                "confirmados": 0,
                "reconciliados": 0,
                "inciertos": 1,
                "externos": 0,
            }
            assert {e.lote_id: e.estado for e in estado_lotes(conn, plataforma="amazon_mx")}[
                lid
            ] == "incierto"

        # 2) En fase_apply_presupuestos, un 5xx de list_sellado se atrapa sin degradar bids.
        err_503 = AdsApiError("POST /sp/campaigns/list 503")
        err_503.status = 503
        notas, fallo = cycle_presupuesto.fase_apply_presupuestos(
            conn,
            platform="amazon_mx",
            cycle_id=c_id,
            owner="test:5xx",
            job_key="ads_optimizer:amazon_mx",
            guard=lambda: None,
            cliente_presupuesto=_ClienteResp(err_503),
            aplicador_factory=None,
            fabrica_defecto=lambda *a, **kw: None,
            lotes_live_nuevos=(),
            ahora=_ANCLA,
            dsn=conn.info.dsn,
        )
        assert fallo is False
        assert "presupuesto_reconcilia_error" in notas
        assert {e.lote_id: e.estado for e in estado_lotes(conn, plataforma="amazon_mx")}[
            lid
        ] == "incierto"

        # 3) httpx.Response valido con el destino confirma verify_ok=True.
        resp_ok = httpx.Response(
            200, json={"campaigns": [{"campaignId": "cy-don", "budget": {"budget": 190.03}}]}
        )
        with conn.transaction():
            res_ok = cycle_presupuesto.reconcilia_lotes_presupuesto(
                conn, _ClienteResp(resp_ok), "amazon_mx", cycle_id_ejecutor=c_id
            )
        assert res_ok["confirmados"] == 1
        assert (
            conn.execute(
                "SELECT verify_ok FROM decision_application WHERE decision_id = %s", (d_don,)
            ).fetchone()[0]
            is True
        )


@_skip_db
def test_cron_bids_off_con_presupuesto_shadow_sigue_conciliando_ubicaciones(monkeypatch):
    """En cron (solo_presupuestos=False), omitir_bids no salta la conciliacion no-live."""
    from app import cycle_apply
    from app.apply_ubicacion import ResumenReconcilia

    with db_desde_template("orbit_cy_conc_ub") as (conn, _dsn):
        env = _siembra_entorno_ciclo(
            conn, bids_mode="off", presup_plat_mode="shadow", presup_grupo_mode="shadow"
        )
        _parcha_politica(monkeypatch, env)

        reconcilio_ubic = {"n": 0}
        monkeypatch.setattr(cycle_apply, "hay_pendientes_automaticos", lambda c, p: True)
        monkeypatch.setattr(
            cycle_apply,
            "reconcilia_automaticos",
            lambda c, cli, p, tick=None: (
                reconcilio_ubic.__setitem__("n", reconcilio_ubic["n"] + 1)
                or ResumenReconcilia(1, 1, 0)
            ),
        )

        # 1) Cron normal (solo_presupuestos=False): bids off + presupuesto shadow SI concilia
        #    ubicaciones AUTO-04 en rama no-live y ademas crea el lote shadow.
        llamadas: list[dict] = []
        at = cycle.atender_plataforma(
            conn,
            "amazon_mx",
            owner="test:cron-ub",
            ahora=_ANCLA,
            aplicador_factory=_fabrica_espiada(llamadas),
        )
        assert at.ciclo is not None
        assert reconcilio_ubic["n"] == 1
        assert (
            conn.execute(
                "SELECT count(*) FROM presupuesto_lote WHERE modo_origen = 'shadow'"
            ).fetchone()[0]
            == 1
        )

        # 2) CLI solo_presupuestos=True SI corta temprano y NO corre reconcilia_automaticos.
        at_cli = cycle.atender_plataforma(
            conn,
            "amazon_mx",
            owner="test:cli-ub",
            ahora=_ANCLA,
            solo_presupuestos=True,
            aplicador_factory=_fabrica_espiada(llamadas),
        )
        assert at_cli.ciclo is not None
        assert reconcilio_ubic["n"] == 1


@_skip_db
def test_recupera_y_cron_tras_ciclo_cerrado_consumen_autorizacion_cambio_total(monkeypatch):
    """presupuesto-recupera y cron tras ciclo cerrado procesan autorizaciones cambio_total."""
    from app import cycle_presupuesto
    from app.presupuesto_io import revision_config_campana

    with db_desde_template("orbit_cy_ct_rec") as (conn, dsn):
        env = _siembra_entorno_ciclo(
            conn, bids_mode="shadow", presup_plat_mode="live", presup_grupo_mode="live"
        )
        _parcha_politica(monkeypatch, env)
        monkeypatch.setenv("ORBIT_DSN_DECIDE", dsn)

        c_cerr = conn.execute(
            "INSERT INTO optimizer_cycle (mode, platform, status, finished_at)"
            " VALUES ('shadow', 'amazon_mx', 'done', now()) RETURNING id"
        ).fetchone()[0]
        conn.execute(
            "UPDATE optimizer_cycle SET decision_committed_at = %s WHERE id = %s",
            (_ANCLA - dt.timedelta(hours=1), c_cerr),
        )
        rev_rec = revision_config_campana(env["cfg_receptora"], Decimal("100.05"), "MXN")
        rev_don = revision_config_campana(env["cfg_donante"], Decimal("200.03"), "MXN")
        destinos = {str(env["receptora"]): "150.05", str(env["donante"]): "190.03"}
        revisiones = {str(env["receptora"]): rev_rec, str(env["donante"]): rev_don}
        auth_id = conn.execute(
            "INSERT INTO presupuesto_autorizacion_total (grupo_id, platform, moneda,"
            " total_nuevo, destinos, revisiones, vence_el, actor, go_literal)"
            " VALUES (%s, 'amazon_mx', 'MXN', 340.08, %s::jsonb, %s::jsonb, %s,"
            " 'david', 'AUTORIZAR TOTAL') RETURNING id",
            (
                env["grupo_id"],
                json.dumps(destinos),
                json.dumps(revisiones),
                _ANCLA + dt.timedelta(hours=4),
            ),
        ).fetchone()[0]
        conn.commit()

        lotes_recibidos: list[tuple[int, ...]] = []
        orig_aplica = cycle_presupuesto.fase_apply_presupuestos

        def _spy_aplica(c, **kw):
            lotes_recibidos.append(tuple(kw.get("lotes_live_nuevos") or ()))
            return orig_aplica(c, **kw)

        monkeypatch.setattr(cycle_presupuesto, "fase_apply_presupuestos", _spy_aplica)
        llamadas: list[dict] = []
        monkeypatch.setattr("app.cycle_apply._aplicador_real", _fabrica_espiada(llamadas))

        # 1) presupuesto-recupera procesa cambio_total sin abrir redistribucion ni bids.
        rc = cli.main(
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
        assert rc == 0
        lote_ct = conn.execute(
            "SELECT id, tipo, modo_origen, autorizacion_total_id FROM presupuesto_lote"
            " WHERE autorizacion_total_id = %s",
            (auth_id,),
        ).fetchone()
        assert lote_ct is not None
        assert lote_ct[1:] == ("cambio_total", "live", auth_id)
        assert lotes_recibidos == [(lote_ct[0],)]
        assert conn.execute("SELECT count(*) FROM decision WHERE kind = 'bid'").fetchone()[0] == 0
        assert (
            conn.execute(
                "SELECT count(*) FROM presupuesto_lote WHERE tipo = 'redistribucion'"
            ).fetchone()[0]
            == 0
        )

        # 2) Cron tras ciclo cerrado (solo_presupuestos=False) tambien consume cambio_total.
        for (dec_id,) in conn.execute(
            "SELECT id FROM decision WHERE presupuesto_lote_id = %s", (lote_ct[0],)
        ).fetchall():
            conn.execute(
                "INSERT INTO apply_attempt (decision_id, seq, tipo, request_payload,"
                " quota_cobrada, resultado, finished_at)"
                " VALUES (%s, 1, 'normal', '{}'::jsonb, false, 'ok', now())",
                (dec_id,),
            )
            conn.execute(
                "INSERT INTO decision_application (decision_id, confirmed_at, verify_ok,"
                " platform_ack) VALUES (%s, now(), true, '{\"ok\": true}'::jsonb)",
                (dec_id,),
            )
        destinos2 = {str(env["receptora"]): "160.05", str(env["donante"]): "190.03"}
        auth_id2 = conn.execute(
            "INSERT INTO presupuesto_autorizacion_total (grupo_id, platform, moneda,"
            " total_nuevo, destinos, revisiones, vence_el, actor, go_literal)"
            " VALUES (%s, 'amazon_mx', 'MXN', 350.08, %s::jsonb, %s::jsonb, %s,"
            " 'david', 'AUTORIZAR TOTAL') RETURNING id",
            (
                env["grupo_id"],
                json.dumps(destinos2),
                json.dumps(revisiones),
                _ANCLA + dt.timedelta(hours=4),
            ),
        ).fetchone()[0]
        conn.commit()

        at_cron = cycle.atender_plataforma(
            conn,
            "amazon_mx",
            owner="test:cron-ct",
            ahora=_ANCLA,
            aplicador_factory=_fabrica_espiada(llamadas),
        )
        assert at_cron.ciclo is not None
        assert (
            conn.execute(
                "SELECT count(*) FROM presupuesto_lote WHERE autorizacion_total_id = %s",
                (auth_id2,),
            ).fetchone()[0]
            == 1
        )
        assert (
            conn.execute(
                "SELECT count(*) FROM optimizer_cycle WHERE decision_committed_at IS NOT NULL"
            ).fetchone()[0]
            == 1
        )


@_skip_db
def test_presupuesto_ciclo_y_bids_resuelven_mismo_target_margen_plataforma(monkeypatch):
    """presupuesto-ciclo, cron bids-off y ciclo de bids resuelven el mismo target por margen."""
    from app import cycle_presupuesto, metricas_listas

    with db_desde_template("orbit_cy_margen") as (conn, dsn):
        env = _siembra_entorno_ciclo(
            conn, bids_mode="shadow", presup_plat_mode="shadow", presup_grupo_mode="shadow"
        )
        _parcha_politica(monkeypatch, env)
        monkeypatch.setenv("ORBIT_DSN_DECIDE", dsn)
        monkeypatch.setattr(metricas_listas, "guarda", lambda *a, **kw: True)

        # Quitamos target del goal de plataforma para que gane el peldano margen_plataforma.
        conn.execute(
            "UPDATE ads_optimizer_goal SET target_acos_pct = NULL"
            " WHERE scope = 'platform' AND platform = 'amazon_mx'"
        )
        # Sembramos ledger feliz en amazon_mx (margen 40% * fraccion 0.5 = 20% -> target_acos 0.20).
        from tests.helpers.ventas_a2 import completa_desglose, marca_ledger_fresco

        run_l = marca_ledger_fresco(conn)
        prod = conn.execute(
            "INSERT INTO product (odoo_sku, name) VALUES ('PM-A05', 'PM-A05') RETURNING id"
        ).fetchone()[0]
        hoy_bd = conn.execute("SELECT (now() AT TIME ZONE 'UTC')::date").fetchone()[0]
        conn.execute(
            "INSERT INTO sku_cost (product_id, cost_amount, cost_currency, includes_tax,"
            " valid_from) VALUES (%s, 50, 'MXN', true, %s)",
            (prod, hoy_bd - dt.timedelta(days=200)),
        )
        for i in range(70):
            evento = conn.execute(
                "INSERT INTO ledger_event (platform, kind, event_date, product_id, quantity,"
                " amount, amount_currency, ingest_run_id)"
                " VALUES ('amazon_mx', 'sale', %s, %s, 1, 100, 'MXN', %s) RETURNING id",
                (hoy_bd - dt.timedelta(days=100 - i), prod, run_l),
            ).fetchone()[0]
            completa_desglose(conn, evento)
        for i in range(7):
            conn.execute(
                "INSERT INTO ledger_event (platform, kind, event_date, amount,"
                " amount_currency, fee_type, ingest_run_id)"
                " VALUES ('amazon_mx', 'fee', %s, -100, 'MXN', 'closing', %s)",
                (hoy_bd - dt.timedelta(days=90 - i), run_l),
            )
        # Config con margen encendido (0.5) y respaldo manual bajo (10.00%, inferior al ACoS 12.25%
        # de la receptora) + ciclo previo live en 20.00% para converger en 20.00%.
        ayer_ancla = _ANCLA - dt.timedelta(days=1)
        prev_id = conn.execute(
            "INSERT INTO optimizer_cycle (mode, platform, status, finished_at, notes)"
            " VALUES ('live', 'amazon_mx', 'done', %s, %s) RETURNING id",
            (
                ayer_ancla,
                json.dumps(
                    {
                        "target": {
                            "target_aplicado": "20.00",
                            "procedencia": "margen_plataforma",
                        }
                    }
                ),
            ),
        ).fetchone()[0]
        conn.execute(
            "UPDATE optimizer_cycle SET decision_committed_at = %s WHERE id = %s",
            (ayer_ancla, prev_id),
        )
        cfg_margen = {
            "ads_optimizer_mode": "shadow",
            "ads_target_acos_pct_amazon_mx": "10.00",
            "ads_target_fraccion_margen_amazon_mx": "0.5",
            "ads_bid_politica_amazon_mx": "niveles_v3",
            "ads_presupuesto_amazon_mx": "shadow",
            f"ads_presupuesto_grupo_{env['grupo_id']}": "shadow",
        }
        conn.execute(
            "INSERT INTO config_version (label, settings) VALUES ('margen-on', %s::jsonb)",
            (json.dumps(cfg_margen),),
        )
        conn.commit()

        targets_capturados: list[Decimal | None] = []
        orig_decide = cycle_presupuesto.decide_redistribucion

        def _spy_decide(casos, *args, **kwargs):
            rec = next(c for c in casos if c.base.campana_id == env["receptora"])
            targets_capturados.append(None if rec.evidencia is None else rec.evidencia.target_acos)
            return orig_decide(casos, *args, **kwargs)

        monkeypatch.setattr(cycle_presupuesto, "decide_redistribucion", _spy_decide)

        # 1) Ciclo normal de bids (usa _recorre_plataforma -> _resuelve_target_ciclo).
        at_bids = cycle.atender_plataforma(conn, "amazon_mx", owner="test:bids-m", ahora=_ANCLA)
        assert at_bids.ciclo is not None

        # 2) presupuesto-ciclo (ruta solo_presupuestos=True del CLI).
        rc = cli.main(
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
        assert rc == 0

        # 3) Cron con ads_optimizer_mode=off y grupo en shadow (omitir_bids=True).
        cfg_off = {**cfg_margen, "ads_optimizer_mode": "off"}
        conn.execute(
            "INSERT INTO config_version (label, settings) VALUES ('margen-off', %s::jsonb)",
            (json.dumps(cfg_off),),
        )
        conn.commit()
        at_off = cycle.atender_plataforma(
            conn, "amazon_mx", owner="test:off-m", ahora=_ANCLA, forzar=True
        )
        assert at_off.ciclo is not None

        assert len(targets_capturados) == 3
        assert targets_capturados[0] == Decimal("0.2000")
        assert targets_capturados[1] == targets_capturados[0]
        assert targets_capturados[2] == targets_capturados[0]


@_skip_db
def test_atender_plataforma_live_simulado_extremo_a_extremo_y_perf(monkeypatch):
    """AUTO05-05: atender_plataforma real con transporte simulado live completo + cota perf."""
    from app.presupuesto_io import estado_lotes

    with db_desde_template("orbit_cy_e2e_live") as (conn, _dsn):
        env = _siembra_entorno_ciclo(
            conn, bids_mode="off", presup_plat_mode="shadow", presup_grupo_mode="shadow"
        )
        _parcha_politica(monkeypatch, env)

        remoto = {"cy-don": Decimal("200.03"), "cy-rec": Decimal("100.05")}
        puts_log: list[tuple[str, Decimal]] = []
        lists_log: list[list[str]] = []

        class _ClienteE2E:
            def list_sellado(self, path: str, payload: dict) -> httpx.Response:
                ids = [str(x) for x in (payload.get("campaignIdFilter") or {}).get("include") or []]
                lists_log.append(ids)
                campanas = [
                    {
                        "campaignId": ext,
                        "state": "ENABLED",
                        "budget": {"budget": float(remoto[ext]), "budgetType": "DAILY"},
                        "dynamicBidding": {"strategy": "LEGACY_FOR_SALES"},
                    }
                    for ext in ids
                    if ext in remoto
                ]
                return httpx.Response(200, json={"campaigns": campanas})

            def ajustar_campana(self, externa: str, cuerpo: dict) -> httpx.Response:
                nuevo = Decimal(str(cuerpo["budget"]["budget"])).quantize(Decimal("0.01"))
                puts_log.append((str(externa), nuevo))
                remoto[str(externa)] = nuevo
                return httpx.Response(207, json={"campaigns": [{"code": "200"}]})

            def close(self) -> None:
                pass

        cliente_e2e = _ClienteE2E()

        def _factory_e2e(c, *, platform, cycle_id_ejecutor, owner, job_key, tick):
            ap = Aplicador(
                c,
                platform=platform,
                cycle_id_ejecutor=cycle_id_ejecutor,
                owner=owner,
                job_key=job_key,
                tick=tick,
                transport=httpx.MockTransport(lambda req: httpx.Response(200, json={})),
            )
            ap._cliente = lambda: cliente_e2e  # type: ignore[method-assign]
            return ap

        # 1) Shadow: cero PUT, cero llamadas HTTP.
        at_sh = cycle.atender_plataforma(
            conn,
            "amazon_mx",
            owner="test:e2e-sh",
            ahora=_ANCLA,
            solo_presupuestos=True,
            aplicador_factory=_factory_e2e,
        )
        assert at_sh.ciclo is not None
        assert puts_log == []
        assert lists_log == []

        # 2) Shadow -> Live: crea lote live, aplica donante primero y luego receptora (2 PUT).
        conn.execute(
            "INSERT INTO config_version (label, settings) VALUES ('e2e-live', %s::jsonb)",
            (
                json.dumps(
                    {
                        "ads_optimizer_mode": "off",
                        "ads_target_acos_amazon_mx": "27.37",
                        "ads_presupuesto_amazon_mx": "live",
                        f"ads_presupuesto_grupo_{env['grupo_id']}": "live",
                    }
                ),
            ),
        )
        conn.commit()
        at_lv = cycle.atender_plataforma(
            conn,
            "amazon_mx",
            owner="test:e2e-lv",
            ahora=_ANCLA + dt.timedelta(minutes=5),
            solo_presupuestos=True,
            aplicador_factory=_factory_e2e,
        )
        assert at_lv.ciclo is not None
        assert [ext for ext, _ in puts_log] == ["cy-don", "cy-rec"]
        assert remoto["cy-don"] + remoto["cy-rec"] == Decimal("300.08")
        # Perf: <= 1 PUT por campana modificada y readback acotado (1 conjunta + 2*(pre+post) = 5).
        assert len(puts_log) == 2
        assert len(lists_log) <= 5
        lote_live = next(
            e for e in estado_lotes(conn, plataforma="amazon_mx") if e.modo_origen == "live"
        )
        assert lote_live.estado == "confirmado"

        # 3) Re-ejecutar con misma evidencia -> 0 PUT, 0 list.
        puts_prev, lists_prev = len(puts_log), len(lists_log)
        at_rep = cycle.atender_plataforma(
            conn,
            "amazon_mx",
            owner="test:e2e-rep",
            ahora=_ANCLA + dt.timedelta(minutes=10),
            solo_presupuestos=True,
            aplicador_factory=_factory_e2e,
        )
        assert at_rep.ciclo is not None
        assert len(puts_log) == puts_prev
        assert len(lists_log) == lists_prev

        # 4) Autorizacion de reversa + modo off -> revierte (receptora -> donante), 0 politica.
        conn.execute(
            "INSERT INTO config_version (label, settings) VALUES ('e2e-off', %s::jsonb)",
            (json.dumps({"ads_optimizer_mode": "off"}),),
        )
        conn.execute(
            "INSERT INTO presupuesto_reversa_autorizacion (lote_id, actor, go_literal)"
            " VALUES (%s, 'david', 'REVERTIR LOTE')",
            (lote_live.lote_id,),
        )
        conn.commit()
        at_rev = cycle.atender_plataforma(
            conn,
            "amazon_mx",
            owner="test:e2e-rev",
            ahora=_ANCLA + dt.timedelta(minutes=15),
            forzar=True,
            solo_presupuestos=True,
            grupo_presupuesto_id=env["grupo_id"],
            aplicador_factory=_factory_e2e,
        )
        assert at_rev.ciclo is not None
        assert [ext for ext, _ in puts_log[2:]] == ["cy-rec", "cy-don"]
        assert remoto == {"cy-don": Decimal("200.03"), "cy-rec": Decimal("100.05")}
        assert {e.lote_id: e.estado for e in estado_lotes(conn, plataforma="amazon_mx")}[
            lote_live.lote_id
        ] == "revertido"

        # 5) Ruta real GET /donde-poner-el-dinero entrega lotes_presupuesto y form CSP-safe.
        from fastapi.testclient import TestClient

        from app.main import app as fastapi_app

        monkeypatch.setenv("ORBIT_DSN_READ", _dsn)
        resp_ui = TestClient(fastapi_app).get("/donde-poner-el-dinero?plataforma=amazon_mx")
        assert resp_ui.status_code == 200
        assert "Cambios de presupuesto" in resp_ui.text
        assert f"#{lote_live.lote_id}" in resp_ui.text
        assert "onclick=" not in resp_ui.text

        # Lote live confirmado sin reversa autorizada muestra Revertir lote en la ruta real.
        c_ui = conn.execute(
            "INSERT INTO optimizer_cycle (mode, platform) VALUES ('live', 'amazon_mx') RETURNING id"
        ).fetchone()[0]
        l_btn = conn.execute(
            "INSERT INTO presupuesto_lote (huella, cycle_id, config_version_id, grupo_id,"
            " platform, moneda, tipo, modo_origen, evidencia_sha256, total_antes, total_despues)"
            " VALUES ('e2e-ui-btn', %s, %s, %s, 'amazon_mx', 'MXN', 'redistribucion', 'live',"
            " 'ev-ui-btn', 300.08, 300.08) RETURNING id",
            (c_ui, env["cv"], env["grupo_id"]),
        ).fetchone()[0]
        d_ui = conn.execute(
            "INSERT INTO decision (cycle_id, ad_entity_id, kind, decided_at, config_version_id,"
            " data_observed_at, window_start, window_end, old_value, new_value, value_currency,"
            " inputs, presupuesto_lote_id)"
            " VALUES (%s, %s, 'budget', %s, %s, %s, %s, %s, 200.03, 190.03, 'MXN', '{}'::jsonb, %s)"
            " RETURNING id",
            (c_ui, env["donante"], _ANCLA, env["cv"], _OBS_MET, _W_INI, _W_FIN, l_btn),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO decision_application (decision_id, confirmed_at, verify_ok, platform_ack)"
            " VALUES (%s, now(), true, '{\"ok\": true}'::jsonb)",
            (d_ui,),
        )
        conn.commit()
        resp_btn = TestClient(fastapi_app).get("/donde-poner-el-dinero?plataforma=amazon_mx")
        assert resp_btn.status_code == 200
        assert f'data-revertir-lote="{l_btn}"' in resp_btn.text
        assert "REVERTIR LOTE" in resp_btn.text

        # La API de dashboard tambien entrega lotes_presupuesto y funciona sin esquema 0112.
        resp_api = TestClient(fastapi_app).get(
            "/api/dashboard/donde-poner-el-dinero?plataforma=amazon_mx"
        )
        assert resp_api.status_code == 200
        lotes_api = resp_api.json()["lotes_presupuesto"]
        assert any(it["lote_id"] == l_btn and it["reversa_autorizada"] is False for it in lotes_api)
