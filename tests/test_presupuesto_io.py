"""Tests de `app/presupuesto_io.py`: lectura congelada, lotes, cambio_total y modos (AUTO05-03)."""

from __future__ import annotations

import datetime as dt
import json
from decimal import Decimal
from pathlib import Path

import pytest
from test_schema import _postgres_obligatorio_ausente

from app import config_write
from app.optimizer.presupuesto import (
    Dinero,
    LotePresupuesto,
    PoliticaPresupuesto,
    decide_redistribucion,
)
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


def _siembra_grupo_con_metricas(conn, *, platform: str = "amazon_mx", prefijo: str = "io") -> dict:
    moneda = "USD" if platform == "amazon_us" else "MXN"
    run_m = conn.execute(
        "INSERT INTO ingest_run (source, ok, started_at, finished_at)"
        " VALUES ('amazon_ads_reports_v3', true, %s, %s) RETURNING id",
        (_OBS_MET - dt.timedelta(minutes=30), _OBS_MET),
    ).fetchone()[0]
    conn.execute(
        "INSERT INTO fabrica_lote (lote, platform, tipo_producto, nombre_base, go_literal,"
        " huella, plan, modo_goal, estado)"
        " VALUES (%s, %s::platform, 'collar', %s, 'CREAR', %s, '{}'::jsonb, 'shadow', 'applied')",
        (f"lote-{prefijo}", platform, prefijo, f"hf-{prefijo}"),
    )
    grupo_id = conn.execute(
        "INSERT INTO campana_grupo (platform, tipo_producto, nombre_base, lote,"
        " target_acos_pct, target_derivado_pct, fraccion, target_procedencia, go_literal)"
        " VALUES (%s::platform, 'collar', %s, %s, 27.37, 27.37, 0.50,"
        " 'margen_plataforma', 'CREAR') RETURNING id",
        (platform, prefijo, f"lote-{prefijo}"),
    ).fetchone()[0]

    # Receptora topada rentable + Donante subutilizada
    specs = (
        (
            "category_exact",
            f"{prefijo}-rec",
            Decimal("100.05"),
            Decimal("98.00"),
            Decimal("800.00"),
            3,
        ),
        (
            "auto_discovery",
            f"{prefijo}-don",
            Decimal("200.03"),
            Decimal("10.00"),
            Decimal("100.00"),
            1,
        ),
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
        cids.append(cid)
        cfgs.append(cfg_id)

    conn.execute(
        "INSERT INTO ads_optimizer_goal (scope, platform, target_acos_pct, bid_floor,"
        " bid_ceiling, bid_currency, enabled, mode)"
        " VALUES ('platform', %s::platform, 27.37, 1.00, 45.00, %s::currency, true, 'shadow')",
        (platform, moneda),
    )
    return {
        "grupo_id": grupo_id,
        "receptora": cids[0],
        "donante": cids[1],
        "cfg_receptora": cfgs[0],
        "cfg_donante": cfgs[1],
        "moneda": moneda,
        "platform": platform,
    }


def _politica_para(rec_id: int, don_id: int, moneda: str = "MXN") -> PoliticaPresupuesto:
    return PoliticaPresupuesto(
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
            rec_id: (Dinero(Decimal("50.00"), moneda), Dinero(Decimal("300.00"), moneda)),
            don_id: (Dinero(Decimal("100.00"), moneda), Dinero(Decimal("400.00"), moneda)),
        },
        max_movimiento_grupo=Dinero(Decimal("50.00"), moneda),
        max_total_grupo=Dinero(Decimal("500.00"), moneda),
    )


def test_carga_politica_piloto_ids_enteros_y_piso_positivo(tmp_path: Path):
    """piloto.json carga ids enteros canonicos y rechaza piso <= 0."""
    from app.presupuesto_io import carga_politica_piloto

    gid, plat, pol = carga_politica_piloto()
    assert gid == 2
    assert plat == "amazon_mx"
    assert pol is not None
    assert all(type(cid) is int for cid in pol.piso_y_techo_por_campana)
    assert all(piso.valor > 0 for piso, _techo in pol.piso_y_techo_por_campana.values())

    # Un piloto con piso = 0.00 debe rechazarse explicitamente.
    crudo = json.loads(
        (
            Path(__file__).resolve().parents[1] / "docs/evidencia/auto-05/medicion/piloto.json"
        ).read_text(encoding="utf-8")
    )
    primer_cid = next(iter(crudo["limites"]["piso_y_techo_por_campana"]))
    crudo["limites"]["piso_y_techo_por_campana"][primer_cid]["piso"]["valor"] = "0.00"
    malo = tmp_path / "piloto_piso_cero.json"
    malo.write_text(json.dumps(crudo), encoding="utf-8")
    with pytest.raises(ValueError, match="piso"):
        carga_politica_piloto(malo)


def test_modos_presupuesto_por_defecto_off_y_mas_restrictivo():
    """Ausencia es off; modo efectivo es el nivel mas restrictivo entre plataforma y grupo."""
    from app.presupuesto_io import (
        clave_presupuesto_grupo,
        clave_presupuesto_plataforma,
        modo_efectivo_presupuesto,
    )

    assert modo_efectivo_presupuesto({}, "amazon_mx", 2) == "off"
    assert (
        modo_efectivo_presupuesto(
            {clave_presupuesto_plataforma("amazon_mx"): "live"}, "amazon_mx", 2
        )
        == "off"
    )
    assert modo_efectivo_presupuesto({clave_presupuesto_grupo(2): "live"}, "amazon_mx", 2) == "off"
    assert (
        modo_efectivo_presupuesto(
            {
                clave_presupuesto_plataforma("amazon_mx"): "live",
                clave_presupuesto_grupo(2): "shadow",
            },
            "amazon_mx",
            2,
        )
        == "shadow"
    )
    assert (
        modo_efectivo_presupuesto(
            {
                clave_presupuesto_plataforma("amazon_mx"): "shadow",
                clave_presupuesto_grupo(2): "live",
            },
            "amazon_mx",
            2,
        )
        == "shadow"
    )
    assert (
        modo_efectivo_presupuesto(
            {
                clave_presupuesto_plataforma("amazon_mx"): "live",
                clave_presupuesto_grupo(2): "live",
            },
            "amazon_mx",
            2,
        )
        == "live"
    )

    # proxima_config escribe plataforma y grupo en una sola edicion y rechaza modos invalidos.
    nuevo, cambios = config_write.proxima_config(
        {},
        "amazon_mx",
        presupuesto_modo="shadow",
        presupuesto_grupo_id=2,
        presupuesto_grupo_modo="shadow",
    )
    assert nuevo[clave_presupuesto_plataforma("amazon_mx")] == "shadow"
    assert nuevo[clave_presupuesto_grupo(2)] == "shadow"
    assert len(cambios) == 2

    # Apagar quita las claves (ausencia = off).
    apagado, _ = config_write.proxima_config(
        nuevo,
        "amazon_mx",
        presupuesto_modo="off",
        presupuesto_grupo_id=2,
        presupuesto_grupo_modo="off",
    )
    assert clave_presupuesto_plataforma("amazon_mx") not in apagado
    assert clave_presupuesto_grupo(2) not in apagado

    with pytest.raises(config_write.SettingsInvalido):
        config_write.proxima_config({}, "amazon_mx", presupuesto_modo="auto")


@_skip_db
def test_lee_casos_sin_falso_ventana_no_comun_y_cero_n_mas_1():
    """lee_casos devuelve ids int, evita falso ventana_no_comun y corre en queries constantes."""
    from app.presupuesto_io import lee_casos

    with db_desde_template("orbit_pio_casos") as (conn, _dsn):
        g = _siembra_grupo_con_metricas(conn, prefijo="lc")
        # Config observada exactamente igual o ligeramente antes de decided_at (nota PR #895).
        conn.execute(
            "INSERT INTO ads_campana_config_observation (ad_entity_id, observed_at,"
            " presupuesto_diario, presupuesto_moneda, estrategia_puja)"
            " VALUES (%s, %s, 100.05, 'MXN', 'LEGACY_FOR_SALES')",
            (g["receptora"], _ANCLA),
        )
        conn.commit()
        pol = _politica_para(g["receptora"], g["donante"])

        consultas = 0
        orig_execute = conn.execute

        class _ContandoConn:
            def execute(self, *args, **kwargs):
                nonlocal consultas
                consultas += 1
                return orig_execute(*args, **kwargs)

        with conn.transaction():
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            casos = lee_casos(
                _ContandoConn(),
                grupo_id=g["grupo_id"],
                decided_at=_ANCLA,
                politica=pol,
                settings={"ads_target_acos_amazon_mx": "27.37"},
            )

        assert len(casos) == 2
        assert all(type(c.base.campana_id) is int for c in casos)
        assert all(type(c.base.grupo_id) is int for c in casos)
        # Cero N+1: el numero de consultas es acotado y constante respecto de N campanas.
        assert consultas <= 4

        decision = decide_redistribucion(
            casos, pol, modo="shadow", evidencia_consumida=False, lote_abierto=False
        )
        assert isinstance(decision, LotePresupuesto), f"abstencion inesperada: {decision}"
        assert decision.total_antes == Dinero(Decimal("300.08"), "MXN")
        assert decision.total_despues == Dinero(Decimal("300.08"), "MXN")
        assert decision.cambios[0].rol == "donante"
        assert decision.cambios[1].rol == "receptora"
        assert decision.cambios[0].despues == Dinero(Decimal("190.03"), "MXN")
        assert decision.cambios[1].despues == Dinero(Decimal("110.05"), "MXN")


@_skip_db
def test_guarda_lote_idempotente_lote_abierto_y_evidencia_consumida():
    """guarda_lote es idempotente por huella, deriva estado_lotes y detecta evidencia consumida."""
    from app.presupuesto_io import (
        estado_lotes,
        evidencia_consumida,
        guarda_lote,
        lee_casos,
        lote_abierto,
    )

    with db_desde_template("orbit_pio_guarda") as (conn, _dsn):
        g = _siembra_grupo_con_metricas(conn, prefijo="gl")
        settings = {
            "ads_target_acos_amazon_mx": "27.37",
            "ads_presupuesto_amazon_mx": "live",
            f"ads_presupuesto_grupo_{g['grupo_id']}": "live",
        }
        cv = conn.execute(
            "INSERT INTO config_version (label, settings) VALUES ('gl', %s::jsonb) RETURNING id",
            (json.dumps(settings),),
        ).fetchone()[0]
        ciclo = conn.execute(
            "INSERT INTO optimizer_cycle (mode, platform) VALUES ('live', 'amazon_mx') RETURNING id"
        ).fetchone()[0]
        conn.commit()
        pol = _politica_para(g["receptora"], g["donante"])

        casos = lee_casos(
            conn, grupo_id=g["grupo_id"], decided_at=_ANCLA, politica=pol, settings=settings
        )
        lote_sh = decide_redistribucion(
            casos, pol, modo="shadow", evidencia_consumida=False, lote_abierto=False
        )
        assert isinstance(lote_sh, LotePresupuesto)

        with conn.transaction():
            lid_sh = guarda_lote(
                conn, cycle_id=ciclo, config_version_id=cv, lote=lote_sh, decided_at=_ANCLA
            )
            # Repeticion devuelve el mismo id.
            lid_sh2 = guarda_lote(
                conn, cycle_id=ciclo, config_version_id=cv, lote=lote_sh, decided_at=_ANCLA
            )
            assert lid_sh == lid_sh2

        # Lote shadow no bloquea grupo ni consume evidencia.
        assert lote_abierto(conn, g["grupo_id"], "MXN") is False
        assert evidencia_consumida(conn, g["grupo_id"], "MXN", lote_sh.evidencia_sha256) is False

        # Lote live si bloquea el grupo (sin_intentos) y consume evidencia al primer apply_attempt.
        lote_lv = decide_redistribucion(
            casos, pol, modo="live", evidencia_consumida=False, lote_abierto=False
        )
        assert isinstance(lote_lv, LotePresupuesto)
        with conn.transaction():
            lid_lv = guarda_lote(
                conn, cycle_id=ciclo, config_version_id=cv, lote=lote_lv, decided_at=_ANCLA
            )
        assert lid_lv != lid_sh
        assert lote_abierto(conn, g["grupo_id"], "MXN") is True
        assert evidencia_consumida(conn, g["grupo_id"], "MXN", lote_lv.evidencia_sha256) is False

        d_id = conn.execute(
            "SELECT id FROM decision WHERE presupuesto_lote_id = %s ORDER BY id LIMIT 1", (lid_lv,)
        ).fetchone()[0]
        with conn.transaction():
            conn.execute(
                "INSERT INTO apply_attempt (decision_id, seq, tipo, request_payload, quota_cobrada)"
                " VALUES (%s, 1, 'normal', '{}'::jsonb, false)",
                (d_id,),
            )
        assert evidencia_consumida(conn, g["grupo_id"], "MXN", lote_lv.evidencia_sha256) is True

        estados = estado_lotes(conn, plataforma="amazon_mx")
        por_id = {e.lote_id: e for e in estados}
        assert por_id[lid_sh].estado == "shadow"
        assert por_id[lid_lv].estado == "incierto"
        assert por_id[lid_lv].evidencia_consumida is True


@_skip_db
def test_crea_lote_cambio_total_ordena_reducciones_antes_que_aumentos():
    """cambio_total valida suma, limites y ordena reducciones antes que aumentos."""
    from app.presupuesto_io import (
        AutorizacionTotalError,
        crea_lote_cambio_total,
        revision_config_campana,
    )

    with db_desde_template("orbit_pio_ct") as (conn, _dsn):
        g = _siembra_grupo_con_metricas(conn, prefijo="ct")
        settings = {
            "ads_presupuesto_amazon_mx": "live",
            f"ads_presupuesto_grupo_{g['grupo_id']}": "live",
        }
        cv = conn.execute(
            "INSERT INTO config_version (label, settings) VALUES ('ct', %s::jsonb) RETURNING id",
            (json.dumps(settings),),
        ).fetchone()[0]
        ciclo = conn.execute(
            "INSERT INTO optimizer_cycle (mode, platform) VALUES ('live', 'amazon_mx') RETURNING id"
        ).fetchone()[0]

        rev_rec = revision_config_campana(g["cfg_receptora"], Decimal("100.05"), "MXN")
        rev_don = revision_config_campana(g["cfg_donante"], Decimal("200.03"), "MXN")
        # Receptora sube 100.05 -> 160.05 (+60), Donante baja 200.03 -> 180.03 (-20). Total 340.08.
        destinos = {str(g["receptora"]): "160.05", str(g["donante"]): "180.03"}
        revisiones = {str(g["receptora"]): rev_rec, str(g["donante"]): rev_don}

        auth_id = conn.execute(
            "INSERT INTO presupuesto_autorizacion_total (grupo_id, platform, moneda,"
            " total_nuevo, destinos, revisiones, vence_el, actor, go_literal)"
            " VALUES (%s, 'amazon_mx', 'MXN', 340.08, %s::jsonb, %s::jsonb, %s,"
            " 'david', 'AUTORIZAR TOTAL') RETURNING id",
            (
                g["grupo_id"],
                json.dumps(destinos),
                json.dumps(revisiones),
                _ANCLA + dt.timedelta(hours=4),
            ),
        ).fetchone()[0]
        conn.commit()
        pol = _politica_para(g["receptora"], g["donante"])

        with conn.transaction():
            lote_id = crea_lote_cambio_total(
                conn,
                autorizacion_total_id=auth_id,
                cycle_id=ciclo,
                config_version_id=cv,
                politica=pol,
                decided_at=_ANCLA,
            )

        decs = conn.execute(
            "SELECT ad_entity_id, old_value, new_value FROM decision"
            " WHERE presupuesto_lote_id = %s ORDER BY id",
            (lote_id,),
        ).fetchall()
        assert len(decs) == 2
        # Primera decision debe ser la reduccion (donante: 200.03 -> 180.03), segunda el aumento.
        assert decs[0][0] == g["donante"]
        assert decs[0][2] < decs[0][1]
        assert decs[1][0] == g["receptora"]
        assert decs[1][2] > decs[1][1]

        # Reutilizar la misma autorizacion falla.
        with pytest.raises(AutorizacionTotalError), conn.transaction():
            crea_lote_cambio_total(
                conn,
                autorizacion_total_id=auth_id,
                cycle_id=ciclo,
                config_version_id=cv,
                politica=pol,
                decided_at=_ANCLA,
            )
