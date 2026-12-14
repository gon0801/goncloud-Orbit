"""Tests de la migracion `migrations/0112_auto05_presupuesto.sql` y su reversa (AUTO05-03).

Cubre esquema append-only, coherencia entre `presupuesto_lote` y `decision(kind='budget')`,
unicidad por lote, guard sobre `apply_attempt` (bloquea shadow y separa tipo reversa),
vista derivada `v_presupuesto_lote_estado`, permisos por rol (`app_admin`, `app_decide`,
`app_read`, `app_ingest`), concurrencia con advisory locks (sin SELECT FOR UPDATE),
ampliacion de `decision_sin_aplicar_motivo_check`, y reversa limpia sin romper AUTO-04.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import threading
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path

import psycopg
import pytest
from test_schema import _postgres_obligatorio_ausente

from tests.helpers.pg import db_desde_template

RAIZ = Path(__file__).resolve().parents[1]
MIGRACION = RAIZ / "migrations" / "0112_auto05_presupuesto.sql"
REVERSA = RAIZ / "migrations" / "0112_reversa_auto05_presupuesto.sql"
REVERSA_0104 = RAIZ / "migrations" / "0104_reversa_auto04_ubicacion.sql"

_ANCLA = dt.datetime(2026, 12, 13, 12, 0, tzinfo=dt.UTC)
_OBS_CFG = dt.datetime(2026, 12, 1, 8, 0, tzinfo=dt.UTC)
_OBS_EV = dt.datetime(2026, 12, 13, 6, 0, tzinfo=dt.UTC)
_W_INI = dt.date(2026, 11, 4)
_W_FIN = dt.date(2026, 12, 3)

_skip_db = pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN",
)


def _lee_sonda(ruta: Path) -> str:
    for linea in ruta.read_text(encoding="utf-8").splitlines()[:10]:
        if linea.startswith("-- sonda-aplicada:"):
            return linea.split(":", 1)[1].strip()
    raise AssertionError(f"{ruta.name} no declara '-- sonda-aplicada:' en las primeras 10 lineas")


@contextmanager
def db_0112():
    """DB aislada desde template canonico (incluye 0112); yields (conn, dsn)."""
    with db_desde_template("orbit_0112", autocommit=True) as (conn, dsn):
        yield conn, dsn


def _sembrar_grupo(
    conn: psycopg.Connection, *, platform: str = "amazon_mx", prefijo: str = "g1"
) -> dict:
    """Siembra config, ciclo, fabrica_lote, campana_grupo y 2 campanas con configuracion."""
    moneda = "USD" if platform == "amazon_us" else "MXN"
    cv = conn.execute(
        "INSERT INTO config_version (label, settings) VALUES (%s, '{}'::jsonb) RETURNING id",
        (f"cv-{prefijo}",),
    ).fetchone()[0]
    ciclo = conn.execute(
        "INSERT INTO optimizer_cycle (mode, platform) VALUES ('live', %s::platform) RETURNING id",
        (platform,),
    ).fetchone()[0]
    lote_f = f"lote-{prefijo}"
    conn.execute(
        "INSERT INTO fabrica_lote (lote, platform, tipo_producto, nombre_base, go_literal,"
        " huella, plan, modo_goal, estado)"
        " VALUES (%s, %s::platform, 'collar', %s, 'CREAR', %s, '{}'::jsonb, 'shadow', 'applied')",
        (lote_f, platform, prefijo, f"hf-{prefijo}"),
    )
    grupo_id = conn.execute(
        "INSERT INTO campana_grupo (platform, tipo_producto, nombre_base, lote,"
        " target_acos_pct, target_derivado_pct, fraccion, target_procedencia, go_literal)"
        " VALUES (%s::platform, 'collar', %s, %s, 25.00, 25.00, 0.50,"
        " 'margen_plataforma', 'CREAR') RETURNING id",
        (platform, prefijo, lote_f),
    ).fetchone()[0]

    campanas = []
    configs = []
    for rol, ext, presup in (
        ("auto_discovery", f"{prefijo}-don", Decimal("200.03")),
        ("category_exact", f"{prefijo}-rec", Decimal("100.05")),
    ):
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
            " VALUES (%s, %s, %s, %s::currency, 'MANUAL') RETURNING id",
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
        campanas.append(cid)
        configs.append(cfg_id)

    return {
        "cv": cv,
        "ciclo": ciclo,
        "grupo_id": grupo_id,
        "donante": campanas[0],
        "receptora": campanas[1],
        "cfg_donante": configs[0],
        "cfg_receptora": configs[1],
        "moneda": moneda,
        "platform": platform,
    }


def _crea_lote_sql(
    conn: psycopg.Connection,
    *,
    huella: str,
    ciclo: int,
    cv: int,
    grupo_id: int,
    platform: str = "amazon_mx",
    moneda: str = "MXN",
    tipo: str = "redistribucion",
    modo_origen: str = "live",
    evidencia: str = "ev-sha-1",
    total_antes: Decimal = Decimal("300.08"),
    total_despues: Decimal = Decimal("300.08"),
    autorizacion_total_id: int | None = None,
    reversa_de_lote_id: int | None = None,
    reversa_autorizacion_id: int | None = None,
) -> int:
    return conn.execute(
        "INSERT INTO presupuesto_lote (huella, cycle_id, config_version_id, grupo_id,"
        " platform, moneda, tipo, modo_origen, evidencia_sha256, total_antes, total_despues,"
        " autorizacion_total_id, reversa_de_lote_id, reversa_autorizacion_id)"
        " VALUES (%s, %s, %s, %s, %s::platform, %s::currency, %s, %s, %s, %s, %s, %s, %s, %s)"
        " RETURNING id",
        (
            huella,
            ciclo,
            cv,
            grupo_id,
            platform,
            moneda,
            tipo,
            modo_origen,
            evidencia,
            total_antes,
            total_despues,
            autorizacion_total_id,
            reversa_de_lote_id,
            reversa_autorizacion_id,
        ),
    ).fetchone()[0]


def _crea_decision_budget(
    conn: psycopg.Connection,
    *,
    ciclo: int,
    cv: int,
    lote_id: int,
    campana_id: int,
    old_val: Decimal,
    new_val: Decimal,
    moneda: str = "MXN",
    decided_at: dt.datetime = _ANCLA,
) -> int:
    return conn.execute(
        "INSERT INTO decision (cycle_id, ad_entity_id, kind, decided_at, config_version_id,"
        " data_observed_at, window_start, window_end, old_value, new_value, value_currency,"
        " inputs, presupuesto_lote_id)"
        " VALUES (%s, %s, 'budget', %s, %s, %s, %s, %s, %s, %s, %s::currency,"
        " '{}'::jsonb, %s) RETURNING id",
        (
            ciclo,
            campana_id,
            decided_at,
            cv,
            _OBS_EV,
            _W_INI,
            _W_FIN,
            old_val,
            new_val,
            moneda,
            lote_id,
        ),
    ).fetchone()[0]


def test_0112_archivos_migracion_y_reversa_existen_sin_begin_commit():
    assert MIGRACION.is_file(), "falta migrations/0112_auto05_presupuesto.sql"
    assert REVERSA.is_file(), "falta migrations/0112_reversa_auto05_presupuesto.sql"
    sonda = _lee_sonda(MIGRACION)
    assert sonda.upper().startswith("SELECT ")
    patron_tx = re.compile(
        r"^\s*(BEGIN|START\s+TRANSACTION|COMMIT|ROLLBACK)\s*(TRANSACTION|WORK)?\s*;",
        re.IGNORECASE | re.MULTILINE,
    )
    assert not patron_tx.search(MIGRACION.read_text(encoding="utf-8"))
    assert not patron_tx.search(REVERSA.read_text(encoding="utf-8"))


@_skip_db
def test_0112_lote_append_only_y_decision_coherente():
    """Invariantes de presupuesto_lote, decision(kind='budget'), apply_attempt y concurrencia."""
    from app.optimizer.presupuesto import (
        CampanaBase,
        CasoPresupuesto,
        Dinero,
        EvidenciaMadura,
        PoliticaPresupuesto,
        decide_redistribucion,
    )
    from app.optimizer.temporada_config import CampanaTopada
    from app.presupuesto_io import LoteBloqueadoError, guarda_lote

    with db_0112() as (conn, dsn):
        g1 = _sembrar_grupo(conn, platform="amazon_mx", prefijo="g1")
        g2 = _sembrar_grupo(conn, platform="amazon_mx", prefijo="g2")
        gus = _sembrar_grupo(conn, platform="amazon_us", prefijo="gus")
        cv2 = conn.execute(
            "INSERT INTO config_version (label, settings) VALUES ('cv-extra', '{}'::jsonb)"
            " RETURNING id"
        ).fetchone()[0]
        ciclo2 = conn.execute(
            "INSERT INTO optimizer_cycle (mode, platform) VALUES ('live', 'amazon_mx') RETURNING id"
        ).fetchone()[0]

        conn.execute("SET ROLE app_decide")
        try:
            lote_live = _crea_lote_sql(
                conn, huella="h-live-1", ciclo=g1["ciclo"], cv=g1["cv"], grupo_id=g1["grupo_id"]
            )
            d_don = _crea_decision_budget(
                conn,
                ciclo=g1["ciclo"],
                cv=g1["cv"],
                lote_id=lote_live,
                campana_id=g1["donante"],
                old_val=Decimal("200.03"),
                new_val=Decimal("190.03"),
            )
            d_rec = _crea_decision_budget(
                conn,
                ciclo=g1["ciclo"],
                cv=g1["cv"],
                lote_id=lote_live,
                campana_id=g1["receptora"],
                old_val=Decimal("100.05"),
                new_val=Decimal("110.05"),
            )
            assert d_don and d_rec

            # Moneda distinta entre lote y decision falla.
            with pytest.raises(psycopg.Error):
                _crea_decision_budget(
                    conn,
                    ciclo=g1["ciclo"],
                    cv=g1["cv"],
                    lote_id=lote_live,
                    campana_id=g2["donante"],
                    old_val=Decimal("200.03"),
                    new_val=Decimal("190.03"),
                    moneda="USD",
                )
            # Grupo distinto falla.
            with pytest.raises(psycopg.Error):
                _crea_decision_budget(
                    conn,
                    ciclo=g1["ciclo"],
                    cv=g1["cv"],
                    lote_id=lote_live,
                    campana_id=g2["donante"],
                    old_val=Decimal("200.03"),
                    new_val=Decimal("190.03"),
                )
            # Plataforma distinta falla.
            with pytest.raises(psycopg.Error):
                _crea_decision_budget(
                    conn,
                    ciclo=g1["ciclo"],
                    cv=g1["cv"],
                    lote_id=lote_live,
                    campana_id=gus["donante"],
                    old_val=Decimal("200.03"),
                    new_val=Decimal("190.03"),
                )
            # Ciclo distinto falla.
            with pytest.raises(psycopg.Error):
                _crea_decision_budget(
                    conn,
                    ciclo=ciclo2,
                    cv=g1["cv"],
                    lote_id=lote_live,
                    campana_id=g1["donante"],
                    old_val=Decimal("200.03"),
                    new_val=Decimal("190.03"),
                )
            # Config distinta falla.
            with pytest.raises(psycopg.Error):
                _crea_decision_budget(
                    conn,
                    ciclo=g1["ciclo"],
                    cv=cv2,
                    lote_id=lote_live,
                    campana_id=g1["donante"],
                    old_val=Decimal("200.03"),
                    new_val=Decimal("190.03"),
                )
            # Duplicar campana dentro del mismo lote falla.
            with pytest.raises(psycopg.errors.UniqueViolation):
                _crea_decision_budget(
                    conn,
                    ciclo=g1["ciclo"],
                    cv=g1["cv"],
                    lote_id=lote_live,
                    campana_id=g1["donante"],
                    old_val=Decimal("200.03"),
                    new_val=Decimal("180.03"),
                )

            # Dos lotes budget distintos en el MISMO ciclo aceptan la misma campana.
            lote_shadow = _crea_lote_sql(
                conn,
                huella="h-shadow-1",
                ciclo=g1["ciclo"],
                cv=g1["cv"],
                grupo_id=g1["grupo_id"],
                modo_origen="shadow",
            )
            d_shadow = _crea_decision_budget(
                conn,
                ciclo=g1["ciclo"],
                cv=g1["cv"],
                lote_id=lote_shadow,
                campana_id=g1["donante"],
                old_val=Decimal("200.03"),
                new_val=Decimal("190.03"),
            )
            assert d_shadow != d_don

            # apply_attempt budget sobre lote shadow falla.
            with pytest.raises(psycopg.Error):
                conn.execute(
                    "INSERT INTO apply_attempt (decision_id, seq, tipo, request_payload,"
                    " quota_cobrada) VALUES (%s, 1, 'normal', '{}'::jsonb, false)",
                    (d_shadow,),
                )
            # apply_attempt tipo='reversa' sobre lote redistribucion falla.
            with pytest.raises(psycopg.Error):
                conn.execute(
                    "INSERT INTO apply_attempt (decision_id, seq, tipo, request_payload,"
                    " quota_cobrada) VALUES (%s, 1, 'reversa', '{}'::jsonb, false)",
                    (d_don,),
                )
            # apply_attempt tipo='normal' sobre lote live si pasa.
            conn.execute(
                "INSERT INTO apply_attempt (decision_id, seq, tipo, request_payload,"
                " quota_cobrada) VALUES (%s, 1, 'normal', '{}'::jsonb, false)",
                (d_don,),
            )
        finally:
            conn.execute("RESET ROLE")

        # UPDATE/DELETE sobre presupuesto_lote y decision fallan (append-only).
        with pytest.raises(psycopg.Error, match="APPEND-ONLY"):
            conn.execute(
                "UPDATE presupuesto_lote SET modo_origen = 'shadow' WHERE id = %s", (lote_live,)
            )
        with pytest.raises(psycopg.Error, match="APPEND-ONLY"):
            conn.execute("DELETE FROM presupuesto_lote WHERE id = %s", (lote_live,))
        with pytest.raises(psycopg.Error, match="APPEND-ONLY"):
            conn.execute("UPDATE decision SET new_value = 185.00 WHERE id = %s", (d_don,))
        with pytest.raises(psycopg.Error, match="APPEND-ONLY"):
            conn.execute("DELETE FROM decision WHERE id = %s", (d_don,))

        # Concurrencia: dos conexiones con evidencias distintas compiten por el grupo g2.
        # Solo una crea el lote; la otra espera el candado, vuelve a comprobar lote_abierto
        # y se abstiene.
        settings_live = {
            "ads_presupuesto_amazon_mx": "live",
            f"ads_presupuesto_grupo_{g2['grupo_id']}": "live",
        }
        cv_live = conn.execute(
            "INSERT INTO config_version (label, settings) VALUES ('live-g2', %s::jsonb)"
            " RETURNING id",
            (json.dumps(settings_live),),
        ).fetchone()[0]
        pol = PoliticaPresupuesto(
            topada=CampanaTopada(pct=Decimal("0.90"), dias=3),
            min_pedidos_maduros=2,
            max_antiguedad_evidencia=dt.timedelta(hours=48),
            ventana_utilizacion_dias=7,
            dias_subutilizacion_min=5,
            max_utilizacion_donante=Decimal("0.70"),
            max_cambio_pct=Decimal("0.10"),
            max_cambio_abs_por_moneda={"MXN": Dinero(Decimal("50.00"), "MXN")},
            piso_y_techo_por_campana={
                g2["donante"]: (Dinero(Decimal("100.00"), "MXN"), Dinero(Decimal("400.00"), "MXN")),
                g2["receptora"]: (
                    Dinero(Decimal("50.00"), "MXN"),
                    Dinero(Decimal("300.00"), "MXN"),
                ),
            },
            max_movimiento_grupo=Dinero(Decimal("50.00"), "MXN"),
            max_total_grupo=Dinero(Decimal("500.00"), "MXN"),
        )

        def _arma_lote(contenido: str):
            c_don = CasoPresupuesto(
                CampanaBase(
                    g2["donante"],
                    g2["grupo_id"],
                    "amazon_mx",
                    Dinero(Decimal("200.03"), "MXN"),
                    g2["cfg_donante"],
                    _OBS_CFG,
                    f"cfg:{g2['cfg_donante']}:200.03:MXN",
                    "ENABLED",
                ),
                EvidenciaMadura(
                    g2["donante"],
                    "MXN",
                    _W_INI,
                    _W_FIN,
                    _OBS_EV,
                    _ANCLA,
                    0,
                    Decimal("0.10"),
                    Dinero(Decimal("60.00"), "MXN"),
                    Dinero(Decimal("600.00"), "MXN"),
                    3,
                    Decimal("0.10"),
                    Decimal("0.25"),
                    7,
                    7,
                    contenido,
                ),
            )
            c_rec = CasoPresupuesto(
                CampanaBase(
                    g2["receptora"],
                    g2["grupo_id"],
                    "amazon_mx",
                    Dinero(Decimal("100.05"), "MXN"),
                    g2["cfg_receptora"],
                    _OBS_CFG,
                    f"cfg:{g2['cfg_receptora']}:100.05:MXN",
                    "ENABLED",
                ),
                EvidenciaMadura(
                    g2["receptora"],
                    "MXN",
                    _W_INI,
                    _W_FIN,
                    _OBS_EV,
                    _ANCLA,
                    5,
                    Decimal("0.98"),
                    Dinero(Decimal("300.00"), "MXN"),
                    Dinero(Decimal("2500.00"), "MXN"),
                    10,
                    Decimal("0.12"),
                    Decimal("0.25"),
                    7,
                    0,
                    contenido,
                ),
            )
            res = decide_redistribucion(
                (c_don, c_rec),
                pol,
                modo="live",
                evidencia_consumida=False,
                lote_abierto=False,
            )
            assert hasattr(res, "huella")
            return res

        lote_a = _arma_lote("EV-A")
        lote_b = _arma_lote("EV-B")
        barrera = threading.Barrier(2)
        resultados: list[object] = []

        def _trabaja(lote_obj):
            with psycopg.connect(dsn, autocommit=False) as c_hilo:
                c_hilo.execute("SET ROLE app_decide")
                barrera.wait()
                try:
                    lid = guarda_lote(
                        c_hilo,
                        cycle_id=g2["ciclo"],
                        config_version_id=cv_live,
                        lote=lote_obj,
                        decided_at=_ANCLA,
                    )
                    c_hilo.commit()
                    resultados.append(("ok", lid))
                except LoteBloqueadoError as exc:
                    c_hilo.rollback()
                    resultados.append(("abstencion", exc.motivo))

        t1 = threading.Thread(target=_trabaja, args=(lote_a,))
        t2 = threading.Thread(target=_trabaja, args=(lote_b,))
        t1.start()
        t2.start()
        t1.join(timeout=15)
        t2.join(timeout=15)
        assert sorted(r[0] for r in resultados) == ["abstencion", "ok"]
        total_g2 = conn.execute(
            "SELECT count(*) FROM presupuesto_lote WHERE grupo_id = %s", (g2["grupo_id"],)
        ).fetchone()[0]
        assert total_g2 == 1


@_skip_db
def test_0112_estado_se_deriva_de_intentos():
    """v_presupuesto_lote_estado deriva los 9 estados y grants de ads_campana_config_observation."""
    with db_0112() as (conn, _dsn):
        g1 = _sembrar_grupo(conn, platform="amazon_mx", prefijo="st1")

        # 1) shadow -> shadow
        l_sh = _crea_lote_sql(
            conn,
            huella="st-sh",
            ciclo=g1["ciclo"],
            cv=g1["cv"],
            grupo_id=g1["grupo_id"],
            modo_origen="shadow",
        )
        _crea_decision_budget(
            conn,
            ciclo=g1["ciclo"],
            cv=g1["cv"],
            lote_id=l_sh,
            campana_id=g1["donante"],
            old_val=Decimal("200.03"),
            new_val=Decimal("190.03"),
        )
        fila = conn.execute(
            "SELECT estado, es_terminal, bloquea_grupo, evidencia_consumida"
            " FROM v_presupuesto_lote_estado WHERE lote_id = %s",
            (l_sh,),
        ).fetchone()
        assert fila == ("shadow", True, False, False)

        # 2) live sin intentos -> sin_intentos
        l_live = _crea_lote_sql(
            conn, huella="st-live", ciclo=g1["ciclo"], cv=g1["cv"], grupo_id=g1["grupo_id"]
        )
        d1 = _crea_decision_budget(
            conn,
            ciclo=g1["ciclo"],
            cv=g1["cv"],
            lote_id=l_live,
            campana_id=g1["donante"],
            old_val=Decimal("200.03"),
            new_val=Decimal("190.03"),
        )
        d2 = _crea_decision_budget(
            conn,
            ciclo=g1["ciclo"],
            cv=g1["cv"],
            lote_id=l_live,
            campana_id=g1["receptora"],
            old_val=Decimal("100.05"),
            new_val=Decimal("110.05"),
        )
        assert conn.execute(
            "SELECT estado, es_terminal, bloquea_grupo, evidencia_consumida"
            " FROM v_presupuesto_lote_estado WHERE lote_id = %s",
            (l_live,),
        ).fetchone() == ("sin_intentos", False, True, False)

        # 3) con intento abierto -> incierto y evidencia consumida
        att1 = conn.execute(
            "INSERT INTO apply_attempt (decision_id, seq, tipo, request_payload, quota_cobrada)"
            " VALUES (%s, 1, 'normal', '{}'::jsonb, false) RETURNING id",
            (d1,),
        ).fetchone()[0]
        assert conn.execute(
            "SELECT estado, es_terminal, bloquea_grupo, evidencia_consumida"
            " FROM v_presupuesto_lote_estado WHERE lote_id = %s",
            (l_live,),
        ).fetchone() == ("incierto", False, True, True)

        # 4) duda resuelta ok:no_aplicado sin efectos -> reconciliado
        conn.execute(
            "UPDATE apply_attempt SET resultado = 'ok:no_aplicado', finished_at = now()"
            " WHERE id = %s",
            (att1,),
        )
        assert conn.execute(
            "SELECT estado, es_terminal, bloquea_grupo, evidencia_consumida"
            " FROM v_presupuesto_lote_estado WHERE lote_id = %s",
            (l_live,),
        ).fetchone() == ("reconciliado", False, True, True)

        # 5) donante confirmada y receptora sin confirmar -> compensacion_pendiente
        conn.execute(
            "INSERT INTO apply_attempt (decision_id, seq, tipo, request_payload, quota_cobrada,"
            " resultado, finished_at) VALUES (%s, 2, 'normal', '{}'::jsonb, false, 'ok', now())",
            (d1,),
        )
        conn.execute(
            "INSERT INTO decision_application (decision_id, confirmed_at, verify_ok, platform_ack)"
            " VALUES (%s, now(), true, '{\"ok\": true}'::jsonb)",
            (d1,),
        )
        assert conn.execute(
            "SELECT estado, es_terminal, bloquea_grupo, evidencia_consumida"
            " FROM v_presupuesto_lote_estado WHERE lote_id = %s",
            (l_live,),
        ).fetchone() == ("compensacion_pendiente", False, True, True)

        # 6) ambas con verify_ok=true -> confirmado
        conn.execute(
            "INSERT INTO apply_attempt (decision_id, seq, tipo, request_payload, quota_cobrada,"
            " resultado, finished_at) VALUES (%s, 1, 'normal', '{}'::jsonb, false, 'ok', now())",
            (d2,),
        )
        conn.execute(
            "INSERT INTO decision_application (decision_id, confirmed_at, verify_ok, platform_ack)"
            " VALUES (%s, now(), true, '{\"ok\": true}'::jsonb)",
            (d2,),
        )
        assert conn.execute(
            "SELECT estado, es_terminal, bloquea_grupo, evidencia_consumida"
            " FROM v_presupuesto_lote_estado WHERE lote_id = %s",
            (l_live,),
        ).fetchone() == ("confirmado", True, False, True)

        # 7) sin intentos + decision_sin_aplicar(base_invalida) -> invalidado
        l_inv = _crea_lote_sql(
            conn, huella="st-inv", ciclo=g1["ciclo"], cv=g1["cv"], grupo_id=g1["grupo_id"]
        )
        d_inv = _crea_decision_budget(
            conn,
            ciclo=g1["ciclo"],
            cv=g1["cv"],
            lote_id=l_inv,
            campana_id=g1["donante"],
            old_val=Decimal("200.03"),
            new_val=Decimal("190.03"),
        )
        conn.execute(
            "INSERT INTO decision_sin_aplicar (decision_id, cycle_id, motivo)"
            " VALUES (%s, %s, 'base_invalida')",
            (d_inv, g1["ciclo"]),
        )
        assert conn.execute(
            "SELECT estado, es_terminal, bloquea_grupo, evidencia_consumida"
            " FROM v_presupuesto_lote_estado WHERE lote_id = %s",
            (l_inv,),
        ).fetchone() == ("invalidado", True, False, False)

        # 8) rechazo sin efectos -> rechazado (evidencia consumida, no bloquea grupo)
        l_rej = _crea_lote_sql(
            conn, huella="st-rej", ciclo=g1["ciclo"], cv=g1["cv"], grupo_id=g1["grupo_id"]
        )
        d_rej = _crea_decision_budget(
            conn,
            ciclo=g1["ciclo"],
            cv=g1["cv"],
            lote_id=l_rej,
            campana_id=g1["donante"],
            old_val=Decimal("200.03"),
            new_val=Decimal("190.03"),
        )
        conn.execute(
            "INSERT INTO apply_attempt (decision_id, seq, tipo, request_payload, quota_cobrada,"
            " resultado, finished_at)"
            " VALUES (%s, 1, 'normal', '{}'::jsonb, false, 'fallo:403', now())",
            (d_rej,),
        )
        assert conn.execute(
            "SELECT estado, es_terminal, bloquea_grupo, evidencia_consumida"
            " FROM v_presupuesto_lote_estado WHERE lote_id = %s",
            (l_rej,),
        ).fetchone() == ("rechazado", True, False, True)

        # 9) reversa confirmada marca el lote original como revertido
        conn.execute("SET ROLE app_admin")
        ra_id = conn.execute(
            "INSERT INTO presupuesto_reversa_autorizacion (lote_id, actor, go_literal)"
            " VALUES (%s, 'david', 'REVERTIR LOTE') RETURNING id",
            (l_live,),
        ).fetchone()[0]
        conn.execute("RESET ROLE")
        l_rev = _crea_lote_sql(
            conn,
            huella="st-rev",
            ciclo=g1["ciclo"],
            cv=g1["cv"],
            grupo_id=g1["grupo_id"],
            tipo="reversa",
            reversa_de_lote_id=l_live,
            reversa_autorizacion_id=ra_id,
        )
        dr1 = _crea_decision_budget(
            conn,
            ciclo=g1["ciclo"],
            cv=g1["cv"],
            lote_id=l_rev,
            campana_id=g1["receptora"],
            old_val=Decimal("110.05"),
            new_val=Decimal("100.05"),
        )
        dr2 = _crea_decision_budget(
            conn,
            ciclo=g1["ciclo"],
            cv=g1["cv"],
            lote_id=l_rev,
            campana_id=g1["donante"],
            old_val=Decimal("190.03"),
            new_val=Decimal("200.03"),
        )
        for dr in (dr1, dr2):
            conn.execute(
                "INSERT INTO apply_attempt (decision_id, seq, tipo, request_payload, quota_cobrada,"
                " resultado, finished_at)"
                " VALUES (%s, 1, 'reversa', '{}'::jsonb, false, 'ok', now())",
                (dr,),
            )
            conn.execute(
                "INSERT INTO decision_application (decision_id, confirmed_at, verify_ok,"
                " platform_ack) VALUES (%s, now(), true, '{\"ok\": true}'::jsonb)",
                (dr,),
            )
        assert conn.execute(
            "SELECT estado, es_terminal, bloquea_grupo, evidencia_consumida"
            " FROM v_presupuesto_lote_estado WHERE lote_id = %s",
            (l_live,),
        ).fetchone() == ("revertido", True, False, True)

        # app_decide inserta observacion de configuracion y usa su secuencia al sellar.
        conn.execute("SET ROLE app_decide")
        try:
            obs_id = conn.execute(
                "INSERT INTO ads_campana_config_observation (ad_entity_id, observed_at,"
                " presupuesto_diario, presupuesto_moneda, estrategia_puja)"
                " VALUES (%s, %s, 190.03, 'MXN', 'MANUAL') RETURNING id",
                (g1["donante"], _ANCLA),
            ).fetchone()[0]
            assert obs_id > 0
        finally:
            conn.execute("RESET ROLE")


@_skip_db
def test_0112_autorizacion_total_es_de_admin_y_un_solo_uso():
    """app_admin autoriza total; app_decide solo SELECT + advisory locks; 1 lote live maximo."""
    from app.optimizer.presupuesto import Dinero, PoliticaPresupuesto
    from app.optimizer.temporada_config import CampanaTopada
    from app.presupuesto_io import (
        AutorizacionTotalError,
        crea_lote_cambio_total,
        revision_config_campana,
    )

    with db_0112() as (conn, dsn):
        g1 = _sembrar_grupo(conn, platform="amazon_mx", prefijo="at1")
        settings_live = {
            "ads_presupuesto_amazon_mx": "live",
            f"ads_presupuesto_grupo_{g1['grupo_id']}": "live",
        }
        cv = conn.execute(
            "INSERT INTO config_version (label, settings) VALUES ('live-at', %s::jsonb)"
            " RETURNING id",
            (json.dumps(settings_live),),
        ).fetchone()[0]

        rev_don = revision_config_campana(g1["cfg_donante"], Decimal("200.03"), "MXN")
        rev_rec = revision_config_campana(g1["cfg_receptora"], Decimal("100.05"), "MXN")
        destinos = {str(g1["donante"]): "250.00", str(g1["receptora"]): "150.00"}
        revisiones = {str(g1["donante"]): rev_don, str(g1["receptora"]): rev_rec}

        # app_decide NO puede insertar ni actualizar presupuesto_autorizacion_total.
        conn.execute("SET ROLE app_decide")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(
                "INSERT INTO presupuesto_autorizacion_total (grupo_id, platform, moneda,"
                " total_nuevo, destinos, revisiones, vence_el, actor, go_literal)"
                " VALUES (%s, 'amazon_mx', 'MXN', 400.00, %s::jsonb, %s::jsonb, %s,"
                " 'motor', 'AUTORIZAR TOTAL')",
                (
                    g1["grupo_id"],
                    json.dumps(destinos),
                    json.dumps(revisiones),
                    _ANCLA + dt.timedelta(hours=4),
                ),
            )
        conn.execute("RESET ROLE")

        # app_admin inserta la autorizacion.
        conn.execute("SET ROLE app_admin")
        auth_id = conn.execute(
            "INSERT INTO presupuesto_autorizacion_total (grupo_id, platform, moneda,"
            " total_nuevo, destinos, revisiones, vence_el, actor, go_literal)"
            " VALUES (%s, 'amazon_mx', 'MXN', 400.00, %s::jsonb, %s::jsonb, %s,"
            " 'david', 'AUTORIZAR TOTAL') RETURNING id",
            (
                g1["grupo_id"],
                json.dumps(destinos),
                json.dumps(revisiones),
                _ANCLA + dt.timedelta(hours=4),
            ),
        ).fetchone()[0]
        # Autorizacion con revision distinta falla al crear lote.
        auth_rev_mala = conn.execute(
            "INSERT INTO presupuesto_autorizacion_total (grupo_id, platform, moneda,"
            " total_nuevo, destinos, revisiones, vence_el, actor, go_literal)"
            " VALUES (%s, 'amazon_mx', 'MXN', 400.00, %s::jsonb, %s::jsonb, %s,"
            " 'david', 'AUTORIZAR TOTAL') RETURNING id",
            (
                g1["grupo_id"],
                json.dumps(destinos),
                json.dumps({str(g1["donante"]): "rev-vieja", str(g1["receptora"]): rev_rec}),
                _ANCLA + dt.timedelta(hours=4),
            ),
        ).fetchone()[0]
        # Autorizacion vencida falla al crear lote.
        auth_vencida = conn.execute(
            "INSERT INTO presupuesto_autorizacion_total (grupo_id, platform, moneda,"
            " total_nuevo, destinos, revisiones, vence_el, actor, go_literal)"
            " VALUES (%s, 'amazon_mx', 'MXN', 400.00, %s::jsonb, %s::jsonb, %s,"
            " 'david', 'AUTORIZAR TOTAL') RETURNING id",
            (
                g1["grupo_id"],
                json.dumps(destinos),
                json.dumps(revisiones),
                _ANCLA - dt.timedelta(minutes=5),
            ),
        ).fetchone()[0]
        conn.execute("RESET ROLE")

        pol = PoliticaPresupuesto(
            topada=CampanaTopada(pct=Decimal("0.90"), dias=3),
            min_pedidos_maduros=2,
            max_antiguedad_evidencia=dt.timedelta(hours=48),
            ventana_utilizacion_dias=7,
            dias_subutilizacion_min=5,
            max_utilizacion_donante=Decimal("0.70"),
            max_cambio_pct=Decimal("0.10"),
            max_cambio_abs_por_moneda={"MXN": Dinero(Decimal("100.00"), "MXN")},
            piso_y_techo_por_campana={
                g1["donante"]: (Dinero(Decimal("50.00"), "MXN"), Dinero(Decimal("400.00"), "MXN")),
                g1["receptora"]: (
                    Dinero(Decimal("50.00"), "MXN"),
                    Dinero(Decimal("400.00"), "MXN"),
                ),
            },
            max_movimiento_grupo=Dinero(Decimal("100.00"), "MXN"),
            max_total_grupo=Dinero(Decimal("500.00"), "MXN"),
        )

        # Revision distinta y vencimiento rechazan.
        with psycopg.connect(dsn, autocommit=False) as c_chk:
            c_chk.execute("SET ROLE app_decide")
            with pytest.raises(AutorizacionTotalError, match="revision"):
                crea_lote_cambio_total(
                    c_chk,
                    autorizacion_total_id=auth_rev_mala,
                    cycle_id=g1["ciclo"],
                    config_version_id=cv,
                    politica=pol,
                    decided_at=_ANCLA,
                )
            c_chk.rollback()
            with pytest.raises(AutorizacionTotalError, match="vencida"):
                crea_lote_cambio_total(
                    c_chk,
                    autorizacion_total_id=auth_vencida,
                    cycle_id=g1["ciclo"],
                    config_version_id=cv,
                    politica=pol,
                    decided_at=_ANCLA,
                )
            c_chk.rollback()

        # Dos conexiones concurrentes compiten con la MISMA autorizacion: a lo sumo 1 lote live.
        barrera = threading.Barrier(2)
        res_hilos: list[str] = []

        def _crea_concurrente():
            with psycopg.connect(dsn, autocommit=False) as c_h:
                c_h.execute("SET ROLE app_decide")
                barrera.wait()
                try:
                    crea_lote_cambio_total(
                        c_h,
                        autorizacion_total_id=auth_id,
                        cycle_id=g1["ciclo"],
                        config_version_id=cv,
                        politica=pol,
                        decided_at=_ANCLA,
                    )
                    c_h.commit()
                    res_hilos.append("ok")
                except (AutorizacionTotalError, psycopg.errors.UniqueViolation):
                    c_h.rollback()
                    res_hilos.append("rechazado")

        t1 = threading.Thread(target=_crea_concurrente)
        t2 = threading.Thread(target=_crea_concurrente)
        t1.start()
        t2.start()
        t1.join(timeout=15)
        t2.join(timeout=15)
        assert sorted(res_hilos) == ["ok", "rechazado"]
        assert (
            conn.execute(
                "SELECT count(*) FROM presupuesto_lote"
                " WHERE autorizacion_total_id = %s AND modo_origen = 'live'",
                (auth_id,),
            ).fetchone()[0]
            == 1
        )


@_skip_db
def test_0112_reversa_separa_autorizacion_admin_de_ejecucion():
    """app_admin autoriza reversa (inmutable, sin columna mutable); app_decide enlaza 1:1."""
    with db_0112() as (conn, _dsn):
        g1 = _sembrar_grupo(conn, platform="amazon_mx", prefijo="rv1")
        lote_live = _crea_lote_sql(
            conn, huella="rv-orig", ciclo=g1["ciclo"], cv=g1["cv"], grupo_id=g1["grupo_id"]
        )

        # app_decide NO puede crear presupuesto_reversa_autorizacion.
        conn.execute("SET ROLE app_decide")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(
                "INSERT INTO presupuesto_reversa_autorizacion (lote_id, actor, go_literal)"
                " VALUES (%s, 'motor', 'REVERTIR LOTE')",
                (lote_live,),
            )
        conn.execute("RESET ROLE")

        # app_admin crea la autorizacion, pero NO puede crear lote, decision ni apply_attempt.
        conn.execute("SET ROLE app_admin")
        ra_id = conn.execute(
            "INSERT INTO presupuesto_reversa_autorizacion (lote_id, actor, go_literal)"
            " VALUES (%s, 'david', 'REVERTIR LOTE') RETURNING id",
            (lote_live,),
        ).fetchone()[0]
        # Segunda autorizacion para el mismo lote falla (UNIQUE lote_id).
        with pytest.raises(psycopg.errors.UniqueViolation):
            conn.execute(
                "INSERT INTO presupuesto_reversa_autorizacion (lote_id, actor, go_literal)"
                " VALUES (%s, 'david', 'REVERTIR LOTE')",
                (lote_live,),
            )
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            _crea_lote_sql(
                conn,
                huella="rv-admin-bad",
                ciclo=g1["ciclo"],
                cv=g1["cv"],
                grupo_id=g1["grupo_id"],
                tipo="reversa",
                reversa_de_lote_id=lote_live,
                reversa_autorizacion_id=ra_id,
            )
        conn.execute("RESET ROLE")

        # La autorizacion no tiene columnas mutables (UPDATE falla con APPEND-ONLY).
        with pytest.raises(psycopg.Error, match="APPEND-ONLY"):
            conn.execute(
                "UPDATE presupuesto_reversa_autorizacion SET actor = 'otro' WHERE id = %s",
                (ra_id,),
            )

        # app_decide crea exactamente un lote de reversa enlazado 1:1.
        conn.execute("SET ROLE app_decide")
        try:
            l_rev = _crea_lote_sql(
                conn,
                huella="rv-exec-1",
                ciclo=g1["ciclo"],
                cv=g1["cv"],
                grupo_id=g1["grupo_id"],
                tipo="reversa",
                reversa_de_lote_id=lote_live,
                reversa_autorizacion_id=ra_id,
            )
            assert l_rev > 0
            with pytest.raises(psycopg.errors.UniqueViolation):
                _crea_lote_sql(
                    conn,
                    huella="rv-exec-2",
                    ciclo=g1["ciclo"],
                    cv=g1["cv"],
                    grupo_id=g1["grupo_id"],
                    tipo="reversa",
                    reversa_de_lote_id=lote_live,
                    reversa_autorizacion_id=ra_id,
                )
        finally:
            conn.execute("RESET ROLE")


@_skip_db
def test_0112_evaluacion_conserva_abstencion_y_frescura():
    """presupuesto_evaluacion conserva motivo/frescura historica y CHECK acepta los 4 motivos."""
    from app.presupuesto_io import (
        EvaluacionPresupuesto,
        guarda_evaluaciones,
        lee_evaluaciones_ciclo,
    )

    with db_0112() as (conn, _dsn):
        g1 = _sembrar_grupo(conn, platform="amazon_mx", prefijo="ev1")
        ev = EvaluacionPresupuesto(
            grupo_id=g1["grupo_id"],
            campana_id=g1["donante"],
            platform="amazon_mx",
            moneda="MXN",
            modo="shadow",
            motivo="sin_evidencia",
            evidencia_sha256="sha-hist",
            data_observed_at=_OBS_CFG,
            window_start=_W_INI,
            window_end=_W_FIN,
            lote_id=None,
            detalle={"nota": "sin metricas al corte"},
        )
        conn.execute("SET ROLE app_decide")
        guarda_evaluaciones(
            conn, cycle_id=g1["ciclo"], config_version_id=g1["cv"], evaluaciones=[ev]
        )
        conn.execute("RESET ROLE")

        # Aunque lleguen metricas nuevas despues, la lectura devuelve el motivo historico.
        run_m = conn.execute(
            "INSERT INTO ingest_run (source, ok) VALUES ('amazon_ads_reports_v3', true)"
            " RETURNING id"
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO ads_metric_observation (ad_entity_id, metric_date, observed_at,"
            " metric_currency, cost, ad_revenue, orders, clicks, impressions, ingest_run_id)"
            " VALUES (%s, %s, now(), 'MXN', 100.00, 1000.00, 10, 50, 500, %s)",
            (g1["donante"], _W_FIN, run_m),
        )
        hist = lee_evaluaciones_ciclo(conn, grupo_id=g1["grupo_id"], cycle_id=g1["ciclo"])
        assert len(hist) == 1
        assert hist[0].motivo == "sin_evidencia"
        assert hist[0].evidencia_sha256 == "sha-hist"
        assert hist[0].data_observed_at == _OBS_CFG

        # Los 4 nuevos motivos de decision_sin_aplicar se insertan junto a los previos.
        for idx, motivo in enumerate(
            (
                "base_invalida",
                "cambio_externo",
                "orden_posterior",
                "autorizacion_vencida",
                "modo_no_live",
            ),
            start=1,
        ):
            lote = _crea_lote_sql(
                conn,
                huella=f"ev-m-{idx}",
                ciclo=g1["ciclo"],
                cv=g1["cv"],
                grupo_id=g1["grupo_id"],
            )
            dec = _crea_decision_budget(
                conn,
                ciclo=g1["ciclo"],
                cv=g1["cv"],
                lote_id=lote,
                campana_id=g1["donante"],
                old_val=Decimal("200.03"),
                new_val=Decimal("190.03"),
            )
            conn.execute(
                "INSERT INTO decision_sin_aplicar (decision_id, cycle_id, motivo)"
                " VALUES (%s, %s, %s)",
                (dec, g1["ciclo"], motivo),
            )


@_skip_db
def test_0112_reversa_restaura_esquema():
    """La reversa restaura el esquema y conserva AUTO-04 cuando ubicacion_evaluacion existe."""
    sonda = _lee_sonda(MIGRACION)
    sql_reversa = REVERSA.read_text(encoding="utf-8")

    # Caso 1: con AUTO-04 presente (ubicacion_evaluacion existe), preserva grant de app_decide.
    with db_0112() as (conn, _dsn):
        assert conn.execute(sonda).fetchone()[0] is True
        conn.execute(sql_reversa)
        assert conn.execute(sonda).fetchone()[0] is False
        for obj in (
            "public.presupuesto_lote",
            "public.presupuesto_autorizacion_total",
            "public.presupuesto_reversa_autorizacion",
            "public.presupuesto_evaluacion",
            "public.v_presupuesto_lote_estado",
        ):
            assert conn.execute("SELECT to_regclass(%s)", (obj,)).fetchone()[0] is None
        assert (
            conn.execute(
                "SELECT count(*) FROM information_schema.columns"
                " WHERE table_name = 'decision' AND column_name = 'presupuesto_lote_id'"
            ).fetchone()[0]
            == 0
        )
        # Indice original restaurado incluyendo 'budget'.
        idx_def = conn.execute(
            "SELECT indexdef FROM pg_indexes WHERE indexname = 'decision_unica_entidad_ciclo'"
        ).fetchone()[0]
        assert "budget" in idx_def
        # CHECK previo (sin los 4 motivos nuevos, conserva espera_reciente_economica).
        chk_def = conn.execute(
            "SELECT pg_get_constraintdef(oid) FROM pg_constraint"
            " WHERE conrelid = 'decision_sin_aplicar'::regclass"
            " AND conname = 'decision_sin_aplicar_motivo_check'"
        ).fetchone()[0]
        assert "espera_reciente_economica" in chk_def
        for m in ("base_invalida", "cambio_externo", "orden_posterior", "autorizacion_vencida"):
            assert m not in chk_def
        # AUTO-04 sigue presente -> grant y trigger de AUTO-04 intactos.
        q_priv = (
            "SELECT has_table_privilege('app_decide', 'ads_campana_config_observation', 'INSERT')"
        )
        assert conn.execute(q_priv).fetchone()[0] is True
        assert (
            conn.execute(
                "SELECT count(*) FROM pg_trigger"
                " WHERE tgname = 'campana_ajuste_0104_frontera_roles'"
            ).fetchone()[0]
            == 1
        )

    # Caso 2: sin AUTO-04 (ubicacion_evaluacion no existe), la reversa si revoca el grant.
    with db_0112() as (conn, _dsn):
        conn.execute(REVERSA_0104.read_text(encoding="utf-8"))
        # Re-aplica 0112 grant tras quitar 0104 para simular base sin AUTO-04.
        conn.execute("GRANT INSERT ON ads_campana_config_observation TO app_decide")
        conn.execute(
            "GRANT USAGE, SELECT ON SEQUENCE ads_campana_config_observation_id_seq TO app_decide"
        )
        conn.execute(sql_reversa)
        q_priv2 = (
            "SELECT has_table_privilege('app_decide', 'ads_campana_config_observation', 'INSERT')"
        )
        assert conn.execute(q_priv2).fetchone()[0] is False
