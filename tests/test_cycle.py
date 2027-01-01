"""Tests del orquestador del ciclo (`app.cycle`, task 3.1 de ORBIT 03).

INTEGRACION (patron _db_temporal de test_optimizer_hygiene, COPIADO; skipif
fail-closed `_postgres_obligatorio_ausente` de test_schema): el ciclo completo
contra la migracion entera, con fixture maestra siembrada por el test y reloj
FIJO tz-aware (decided_at por parametro; el modulo jamas esconde un now() en
las decisiones -- el reloj del LOCK si es now() de la DB, sellado por diseno
para la atomicidad del claim en una sola sentencia):

1. Ciclo shadow completo: decisiones EXACTAS pineadas (bid 1.00 -> 0.75 con
   factor -0.25, pause sin dinero, negative con search_term, harvest con
   default_bid) y notes JSON con contadores exactos por motivo.
2. Claim: lock vigente ajeno NO robable (CicloOcupado, sin envelope nuevo);
   TTL vencido SI reclamable (con rastro del ciclo muerto cerrado 'failed' y
   su id en ciclos_muertos); concurrencia REAL (2 threads + Barrier, 3
   rondas) deja exactamente un ganador. FLAKE TEORICO DECLARADO (residual
   del PR): si el perdedor llegara al claim DESPUES de que el ganador
   libero el lock, ganaria tambien — en la practica el perdedor falla en
   milisegundos mientras el ganador corre la fase de lecturas completa.
3. decisions_count del envelope cuadra contra SELECT count(*) de decision.
4. GOLDEN REPLAY: reproduce(inputs) == (kind, new_value, value_currency)
   para TODAS las decisions del ciclo (incluye pause y negative sin dinero).
5. Privilegio negativo con SET ROLE app_decide: escribe decision/lock/
   optimizer_cycle; JAMAS ads_optimizer_goal ni config_version (patron
   test_reports_pipeline; sin membresia por tunel -> skip salvo DSN explicito).
6. Guardas: watermark >7d -> degraded con motivo en notes; synced_at >48h ->
   idem; escalera global 'off' -> skipped.
7. Sello fail-closed: decide_bid que revienta a mitad -> excepcion re-lanzada,
   envelope 'failed' con el error scrubbado en notes y lock liberado.
8. Opt-out auditable: goal de campana enabled=false PISA al de plataforma
   (precedencia 2.4 resuelta EN LA APP): nadie decide, goal_disabled contado.
9. REPEATABLE READ verificable: la fase de lecturas corre en el nivel sellado
   (capturado con SHOW transaction_isolation dentro de un monkeypatch).
10. Sintaxis: las SQL del modulo parsean como Postgres real (pglast).
"""

from __future__ import annotations

import datetime as dt
import json
import os
import socket
import threading
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path

import pglast
import psycopg
import pytest
from psycopg.types.json import Json
from test_schema import SQL, SQL2, SQL3, _postgres_obligatorio_ausente, _test_dsn

from app import cycle as ciclo
from app import cycle_grupos, cycle_hoja, cycle_serializacion, cycle_target
from app.apply_reversa import SinPerfilAplicar
from app.optimizer import bid as bid_mod
from app.optimizer import cortes
from app.optimizer import windows as w
from app.optimizer.caso import CasoHoja

# BIDS 01 (1.2): la DB de prueba ES la de produccion — el ciclo lee
# v_entidad_inerte en TX2, asi que el fixture la aplica igual que SQL3.
SQL13 = (Path(__file__).resolve().parents[1] / "migrations" / "0013_entidad_inerte.sql").read_text(
    encoding="utf-8"
)
# A5: el mapeo campana -> familia usa kind 'product_ad' (0004) en TX2.
SQL4 = (
    Path(__file__).resolve().parents[1] / "migrations" / "0004_ad_entity_kind_product_ad.sql"
).read_text(encoding="utf-8")

# ORBIT 06 (2.3): el ciclo lee v_target_margen_plataforma UNA vez por ciclo
# en TX2 — sin esta migracion TODO ciclo revienta con UndefinedTable.
SQL15 = (
    Path(__file__).resolve().parents[1] / "migrations" / "0015_target_margen_plataforma.sql"
).read_text(encoding="utf-8")
# Cross-review de la implementacion (kimi + grok): 0016 REEMPLAZA la vista de
# 0015 (frescura desde la corrida de ingesta; guard de cargo sin tipo en los
# tres kinds). Se aplican EN ORDEN, como en produccion.
SQL16 = (
    Path(__file__).resolve().parents[1] / "migrations" / "0016_target_margen_correcciones.sql"
).read_text(encoding="utf-8")
SQL40 = (
    Path(__file__).resolve().parents[1] / "migrations" / "0040_ads_report_result.sql"
).read_text(encoding="utf-8")
SQL77 = (
    Path(__file__).resolve().parents[1] / "migrations" / "0077_auto03_evaluacion_producto.sql"
).read_text(encoding="utf-8")
SQL42 = (
    Path(__file__).resolve().parents[1] / "migrations" / "0042_ads_campaign_proposal.sql"
).read_text(encoding="utf-8")
# ADS D.1 (0044): decision_sin_aplicar + v_decision_huerfana; D.1b (0045)
# nombra el CHECK y agrega choque_clave. La cadena del ciclo ES la de
# produccion: el registro del choque de clave en ciclos live necesita la
# tabla.
SQL44 = (
    Path(__file__).resolve().parents[1] / "migrations" / "0044_decision_sin_aplicar.sql"
).read_text(encoding="utf-8")
SQL45 = (
    Path(__file__).resolve().parents[1] / "migrations" / "0045_sin_aplicar_choque_clave.sql"
).read_text(encoding="utf-8")
# ADS C.2a (0046): target_acos_ciclo — la TX3 del ciclo escribe el freeze del
# target por hoja; sin la tabla TODO ciclo con hojas revienta en TX3.
SQL46 = (
    Path(__file__).resolve().parents[1] / "migrations" / "0046_target_acos_ciclo.sql"
).read_text(encoding="utf-8")
# A7: el ciclo cruza campana_grupo_rol (0018, harvest_destino) y familia
# (0047, mapa A5 de _lee_familias_ciclo) en TX2 — sin estas TODO ciclo
# revienta con UndefinedTable.
SQL18 = (
    Path(__file__).resolve().parents[1] / "migrations" / "0018_fabrica_campanas.sql"
).read_text(encoding="utf-8")
SQL47 = (Path(__file__).resolve().parents[1] / "migrations" / "0047_familias.sql").read_text(
    encoding="utf-8"
)
# A5: _lee_familias_ciclo lee v_margen_familia en TX2 — sin esta TODO ciclo
# revienta con UndefinedTable.
SQL48 = (Path(__file__).resolve().parents[1] / "migrations" / "0048_margen_familia.sql").read_text(
    encoding="utf-8"
)
# ARREGLOS 02 D: los cargos del margen salen de v_ledger_cargo (la comision
# estimada no se cuenta dos veces); recrea las cuatro vistas de margen.
SQL86 = (
    Path(__file__).resolve().parents[1] / "migrations" / "0086_arreglos02_cargos.sql"
).read_text(encoding="utf-8")
# TEMPORADA 01 I: las vistas de margen agregan cogs_vigente/cobertura_vigente/
# margen_vigente_pct; el ciclo lee margen_vigente_pct en TX2 — sin esta TODO
# ciclo revienta con UndefinedColumn.
SQL92 = (
    Path(__file__).resolve().parents[1] / "migrations" / "0092_temporada01_margen_vigente.sql"
).read_text(encoding="utf-8")
# BIDS 02 M.3: con niveles_v3 el ciclo arma EconomiaPlataforma y lee
# v_hoja_activa + v_cambio_bid en TX2 — sin esta TODO ciclo con la clave
# revienta con UndefinedTable.
SQL60 = (
    Path(__file__).resolve().parents[1] / "migrations" / "0060_bids02_base_lectura.sql"
).read_text(encoding="utf-8")
# ORBIT 07 M1: la TX2 lee la proteccion de venta reciente (tabla + CHECK con
# espera_proteccion) y la TX3 escribe sus episodios.
SQL81 = (
    Path(__file__).resolve().parents[1] / "migrations" / "0081_orbit07_proteccion_venta.sql"
).read_text(encoding="utf-8")
# TEMPORADA 01 B (0093): episodia de temporada + origen temporada en la vista +
# bid_cambiado_fuera en el CHECK. 0093 recrea v_cambio_bid desde 0067, asi que
# 0061 (ads_campana_config) y 0067 (campana_ajuste) entran antes. El aplicador
# cierra temporada_efecto: la cadena del ciclo ES la de produccion.
SQL61 = (
    Path(__file__).resolve().parents[1] / "migrations" / "0061_bids02_campana_config.sql"
).read_text(encoding="utf-8")
SQL62 = (
    Path(__file__).resolve().parents[1] / "migrations" / "0062_bids02_placement.sql"
).read_text(encoding="utf-8")
SQL67 = (
    Path(__file__).resolve().parents[1] / "migrations" / "0067_bids02_campana_ajuste.sql"
).read_text(encoding="utf-8")
SQL93 = (
    Path(__file__).resolve().parents[1] / "migrations" / "0093_temporada01_episodio.sql"
).read_text(encoding="utf-8")
SQL94 = (
    Path(__file__).resolve().parents[1] / "migrations" / "0094_arreglos05_ciclo_origen.sql"
).read_text(encoding="utf-8")
SQL95 = (
    Path(__file__).resolve().parents[1] / "migrations" / "0095_arreglos05_evidencia_previa.sql"
).read_text(encoding="utf-8")
SQL96 = (
    Path(__file__).resolve().parents[1]
    / "migrations"
    / "0096_arreglos05_regreso_destino_efectivo.sql"
).read_text(encoding="utf-8")
# ARREGLOS 01 J: la guarda de frescura de estructura lee el acta de listado
# por plataforma (0051), no ad_entity_state.synced_at; sin la tabla TODO
# ciclo con metricas revienta en TX2 al evaluar la guarda.
SQL51 = (
    Path(__file__).resolve().parents[1] / "migrations" / "0051_ads_acta_listado.sql"
).read_text(encoding="utf-8")
# P03 (0099 + 0105): el CHECK de motivos con espera_reciente_economica y la
# tabla append-only de la pausa economica v2 que escribe TX3.
SQL99 = (
    Path(__file__).resolve().parents[1] / "migrations" / "0099_arreglos05_tope_ciclo.sql"
).read_text(encoding="utf-8")
SQL105 = (
    Path(__file__).resolve().parents[1] / "migrations" / "0105_pausa_economica_v2.sql"
).read_text(encoding="utf-8")

# ---------------------------------------------------------------------------
# Reloj FIJO y ventanas derivadas (mismas constantes que test_optimizer_windows)
# ---------------------------------------------------------------------------

DECIDED_AT = dt.datetime(2026, 8, 22, 12, 0, tzinfo=dt.UTC)
MAX_FECHA = dt.date(2026, 8, 19)  # max(metric_date) sembrado de las keywords
FIN_BIDS = dt.date(2026, 8, 16)  # MAX_FECHA - 3d
INICIO_BIDS = dt.date(2026, 7, 18)  # FIN_BIDS - 29d
FIN_CORTES = dt.date(2026, 8, 12)  # min(FIN_BIDS, DECIDED_AT - 10d)
INICIO_CORTES = dt.date(2026, 7, 14)  # FIN_CORTES - 29d
# Ventana de terminos: ancla en max(metric_date) de SUS observaciones (07-21)
# -> fin = min(07-18, 08-12) = 07-18, inicio = 06-19.
INICIO_TERMINOS = dt.date(2026, 6, 19)
FIN_TERMINOS = dt.date(2026, 7, 18)

OWNER = "test-host:1"
JOB_KEY = "ads_optimizer:amazon_us"

_DIA = dt.timedelta(days=1)

_DSN_EXPLICITO = bool(os.environ.get("ORBIT_TEST_DSN"))


def _obs(fecha: dt.date, hora: int = 1) -> dt.datetime:
    """observed_at de una observacion: medianoche + hora UTC (>= metric_date)."""
    return dt.datetime(fecha.year, fecha.month, fecha.day, hora, tzinfo=dt.UTC)


def _rango(inicio: dt.date, fin: dt.date) -> list[dt.date]:
    dias: list[dt.date] = []
    fecha = inicio
    while fecha <= fin:
        dias.append(fecha)
        fecha += _DIA
    return dias


# ---------------------------------------------------------------------------
# Patron _db_temporal COPIADO de test_optimizer_hygiene (con factory de conecs)
# ---------------------------------------------------------------------------


@contextmanager
def _db_temporal(prefijo: str):
    """DB temporal con la migracion entera; yields (conn, conectar_extra)."""
    from psycopg import sql as pgsql

    dsn = _test_dsn()
    db = f"{prefijo}_{socket.gethostname().lower()}_{os.getpid()}"
    admin = psycopg.connect(dsn, autocommit=True)
    conn = None

    def conectar_extra():
        """Conexion adicional a la MISMA DB temporal (threads del test)."""
        return psycopg.connect(dsn, dbname=db, autocommit=True)

    try:
        admin.execute(pgsql.SQL("CREATE DATABASE {}").format(pgsql.Identifier(db)))
        conn = psycopg.connect(dsn, dbname=db, autocommit=True)
        conn.execute("SET TIME ZONE 'UTC'")
        conn.execute(SQL)  # 0001: roles, esquema sellado, grants
        # ORBIT 04 2.4: la fase de apply del ciclo escribe en apply_queue/
        # apply_attempt (0002) — sin esta migracion el encolado revienta.
        conn.execute(SQL2)
        # ORBIT 05 preflight 1.2: la DB de prueba ES la de produccion —
        # ads_optimizer_goal sin DEFAULT en piso/techo (0003).
        conn.execute(SQL3)
        # BIDS 01 (1.2): la guarda entidad_inerte lee v_entidad_inerte en
        # TX2 — sin esta migracion TODO ciclo revienta con UndefinedTable.
        conn.execute(SQL13)
        # A5: kind 'product_ad' para el mapeo campana -> familia.
        conn.execute(SQL4)
        # ORBIT 06 (2.3): el peldano margen_plataforma lee su vista en TX2.
        conn.execute(SQL15)
        conn.execute(SQL16)
        # ADS PROTECCION C.5: resuelve_profile_id lee ads_report_result
        # (perfil por plataforma para el readback mismo campaignId/profile).
        conn.execute(SQL40)
        conn.execute(SQL77)
        conn.execute(SQL42)
        # ADS D.1/D.1b: decision_sin_aplicar (0044) + CHECK nombrado con
        # choque_clave (0045) — la cadena del ciclo es la de produccion.
        conn.execute(SQL44)
        conn.execute(SQL45)
        # ADS C.2a: target_acos_ciclo (0046) — la TX3 escribe el freeze.
        conn.execute(SQL46)
        # A7: harvest_destino cruza 0018 y la mapa A5 cruza 0047 en TX2.
        conn.execute(SQL18)
        conn.execute(SQL47)
        # A5: el peldano familiar lee v_margen_familia en TX2.
        conn.execute(SQL48)
        # ARREGLOS 02 D + TEMPORADA 01 I: el margen lee v_ledger_cargo y
        # publica el margen vigente (costo de hoy), que el ciclo gobierna.
        conn.execute(SQL86)
        conn.execute(SQL92)
        # BIDS 02 M.3: v_hoja_activa + v_cambio_bid para niveles_v3.
        conn.execute(SQL60)
        # ORBIT 07 M1: proteccion de venta reciente (tabla + CHECK).
        conn.execute(SQL81)
        # TEMPORADA 01 B: episodia de temporada y CHECK con bid_cambiado_fuera.
        conn.execute(SQL61)
        conn.execute(SQL62)
        conn.execute(SQL67)
        conn.execute(SQL93)
        conn.execute(SQL94)  # 0094 (ARREGLOS 05 A): sello de TX3 y origen del ejecutor
        conn.execute(SQL95)  # 0095 (ARREGLOS 05 B): evidencia previa del ledger
        conn.execute(SQL96)  # 0096 (ARREGLOS 05 B): historial del regreso del dueno
        # ARREGLOS 01 J: acta de listado por plataforma (la guarda la lee).
        conn.execute(SQL51)
        conn.execute(SQL99)  # 0099: motivo tope_ciclo del CHECK
        conn.execute(SQL105)  # 0105 (P03): pausa economica v2 + espera reciente
        yield conn, conectar_extra
    finally:
        if conn is not None:
            conn.close()
        admin.execute(
            pgsql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(pgsql.Identifier(db))
        )
        admin.close()


# ---------------------------------------------------------------------------
# Seeds (helpers del estilo test_optimizer_hygiene)
# ---------------------------------------------------------------------------


def _run(conn) -> int:
    return conn.execute("INSERT INTO ingest_run (source) VALUES ('test') RETURNING id").fetchone()[
        0
    ]


def _entidad(conn, platform: str, kind: str, external: str, parent=None, **extra) -> int:
    return conn.execute(
        "INSERT INTO ad_entity (platform, kind, external_id, parent_id, match_type,"
        " keyword_text) VALUES (%s, %s, %s, %s, %s, %s) RETURNING id",
        (platform, kind, external, parent, extra.get("match_type"), extra.get("keyword_text")),
    ).fetchone()[0]


def _metrica(
    conn,
    run_id,
    ad_entity_id,
    fecha,
    observed_at,
    *,
    moneda="USD",
    cost=None,
    ad_revenue=None,
    clicks=None,
    orders=None,
    # BIDS 01 (1.2): la vista v_entidad_inerte lee impressions; el default
    # None conserva lo sembrado antes (regla 3: ausente, no cero).
    impressions=None,
) -> None:
    conn.execute(
        "INSERT INTO ads_metric_observation (ad_entity_id, metric_date, observed_at,"
        " metric_currency, cost, ad_revenue, impressions, clicks, orders, ingest_run_id)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (
            ad_entity_id,
            fecha,
            observed_at,
            moneda,
            Decimal(cost) if cost is not None else None,
            Decimal(ad_revenue) if ad_revenue is not None else None,
            impressions,
            clicks,
            orders,
            run_id,
        ),
    )


def _termino(
    conn,
    run_id,
    ad_entity_id,
    term,
    fecha,
    observed_at,
    *,
    cost=None,
    ad_revenue=None,
    clicks=None,
    orders=None,
    asin=False,
) -> None:
    conn.execute(
        "INSERT INTO search_term_observation (platform, ad_entity_id, search_term,"
        " metric_date, observed_at, metric_currency, cost, clicks, orders, ad_revenue,"
        " is_asin_like, ingest_run_id) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (
            "amazon_us",
            ad_entity_id,
            term,
            fecha,
            observed_at,
            "USD",
            Decimal(cost) if cost is not None else None,
            clicks,
            orders,
            Decimal(ad_revenue) if ad_revenue is not None else None,
            asin,
            run_id,
        ),
    )


def _acta_sync(conn, platform: str, started_at: dt.datetime) -> None:
    """Corrida ok del sync de estructura con acta de UNA plataforma (0051):
    la guarda de frescura lee de aqui, no de ad_entity_state.synced_at."""
    run_id = conn.execute(
        "INSERT INTO ingest_run (source, started_at, ok)"
        " VALUES ('amazon_ads_structure_v2', %s, true) RETURNING id",
        (started_at,),
    ).fetchone()[0]
    conn.execute(
        "INSERT INTO ads_listado_plataforma (ingest_run_id, platform,"
        " ad_groups_recibidos, product_ads_recibidos, product_ads_sin_grupo)"
        " VALUES (%s, %s, 0, 0, 0)",
        (run_id, platform),
    )


def _estado(
    conn,
    ad_entity_id,
    *,
    synced_at,
    current_bid=None,
    bid_currency=None,
    status="ENABLED",
    acos_target=None,
) -> None:
    conn.execute(
        "INSERT INTO ad_entity_state (ad_entity_id, current_bid, bid_currency, status,"
        " acos_target, synced_at) VALUES (%s, %s, %s, %s, %s, %s)",
        (ad_entity_id, current_bid, bid_currency, status, acos_target, synced_at),
    )
    # El sync de estructura escribe el estado por fila Y su acta por
    # plataforma; la guarda de frescura mide el acta (ARREGLOS 01 J).
    platform = conn.execute(
        "SELECT platform FROM ad_entity WHERE id = %s", (ad_entity_id,)
    ).fetchone()[0]
    _acta_sync(conn, platform, synced_at)


def _config_version(conn, settings: dict) -> int:
    return conn.execute(
        "INSERT INTO config_version (label, settings) VALUES (%s, %s) RETURNING id",
        ("test-cycle", Json(settings)),
    ).fetchone()[0]


def _goal_plataforma(conn) -> int:
    """Goal de plataforma habilitado: target 25, floor 0.40, ceiling 2.50 y
    config de harvest COMPLETA (default_bid 0.75 USD)."""
    return conn.execute(
        "INSERT INTO ads_optimizer_goal (scope, platform, target_acos_pct, bid_floor,"
        " bid_ceiling, bid_currency, harvest_campaign_id, harvest_ad_group_id,"
        " harvest_default_bid, enabled, mode)"
        " VALUES ('platform', 'amazon_us', 25, 0.40, 2.50, 'USD', '9002', '9102',"
        " 0.75, true, 'live') RETURNING id"
    ).fetchone()[0]


def _goal_campana_disabled(conn, camp_id) -> int:
    """El opt-out del Spec delta: goal de campana enabled=false que PISA al de
    plataforma (precedencia 2.4 resuelta EN LA APP)."""
    return conn.execute(
        "INSERT INTO ads_optimizer_goal (scope, ad_entity_id, target_acos_pct, bid_floor,"
        " bid_ceiling, bid_currency, enabled, mode)"
        " VALUES ('campaign', %s, NULL, 0.10, 2.50, 'USD', false, 'shadow') RETURNING id",
        (camp_id,),
    ).fetchone()[0]


def _siembra_kw_bid(conn, run_id, kw) -> None:
    """37 fechas diarias (07-14..08-19) en tres segmentos: la ventana de BIDS
    (07-18..08-16) suma cost 36 / revenue 100 / clicks 50 / orders 5 (ACoS 36%
    > 1.35x25 con orders>=1 -> banda -25%: bid 1.00 -> 0.75) y la de CORTES
    (07-14..08-12) queda con orders 9 (no pause: orders != 0).

    Re-siembra CORTES 03: las 4 fechas de 07-14..07-17 llevan orders 1 y
    ad_revenue 1.00 (fuera de la ventana de BIDS, con cost/clicks intactos
    para no mover el golden 27.00 de la ventana de CORTES) -- suben la
    EVIDENCIA del grupo a 9 ordenes / 99.00 de revenue (AOV 11.0000) para
    que el bruto adaptativo quede en 22 junto a los clicks extra de
    _siembra_kw_pause."""
    for fecha in _rango(dt.date(2026, 7, 14), dt.date(2026, 7, 17)):
        _metrica(
            conn,
            run_id,
            kw,
            fecha,
            _obs(fecha),
            cost="0.25",
            ad_revenue="1.00",
            clicks=0,
            orders=1,
        )
    for i, fecha in enumerate(_rango(dt.date(2026, 7, 18), dt.date(2026, 8, 12))):
        _metrica(
            conn,
            run_id,
            kw,
            fecha,
            _obs(fecha),
            cost="1.00",
            ad_revenue="2.50",
            clicks=1,
            orders=1 if i < 5 else 0,
            # BIDS 01: hoja servida -> impressions reales (sin ellas la
            # vista la marcaria inerte; NULL es ausencia, no cero).
            impressions=10,
        )
    for fecha in _rango(dt.date(2026, 8, 13), dt.date(2026, 8, 16)):
        _metrica(
            conn,
            run_id,
            kw,
            fecha,
            _obs(fecha),
            cost="2.50",
            ad_revenue="8.75",
            clicks=6,
            orders=0,
            impressions=60,
        )
    for fecha in _rango(dt.date(2026, 8, 17), dt.date(2026, 8, 19)):
        _metrica(
            conn,
            run_id,
            kw,
            fecha,
            _obs(fecha),
            cost="0.10",
            ad_revenue="0.10",
            clicks=1,
            orders=0,
            impressions=10,
        )


def _siembra_kw_pause(conn, run_id, kw) -> None:
    """La ventana de CORTES (07-14..08-12, las 30 fechas completas) suma
    orders 0 / clicks 105 / cost 45.00 -> PAUSE (umbrales us CORTES 03:
    clicks 100 y 40 USD). Re-siembra CORTES 03: clicks 105 (3 en fechas
    pares, 4 en impares) con cost 45.00 en las MISMAS 30 fechas ya sembradas
    (fechas_distintas de la evidencia intactas); junto a las ordenes extra
    de _siembra_kw_bid, la evidencia del grupo (D-90..D-10) queda en 131
    clicks / 9 ordenes / 30 fechas -> expected 14.5555... -> bruto 22 ->
    umbral pause 100 (el piso gana) y negative 22."""
    for i, fecha in enumerate(_rango(dt.date(2026, 7, 14), dt.date(2026, 8, 12))):
        _metrica(
            conn,
            run_id,
            kw,
            fecha,
            _obs(fecha),
            cost="1.50",
            ad_revenue="1.00",
            clicks=3 if i % 2 == 0 else 4,
            orders=0,
            # BIDS 01: hoja servida -> impressions reales (ver _siembra_kw_bid).
            impressions=30 if i % 2 == 0 else 40,
        )
    for fecha in _rango(dt.date(2026, 8, 13), dt.date(2026, 8, 19)):
        _metrica(
            conn,
            run_id,
            kw,
            fecha,
            _obs(fecha),
            cost="0.10",
            ad_revenue="0.10",
            clicks=1,
            orders=0,
            impressions=10,
        )


def _siembra_terminos(conn, run_id, ag) -> None:
    """Siete terminos del ad group, con ancla 07-21 (la ventana de terminos
    queda 06-19..07-18 y la entidad completa: 9 fechas dentro).

    Re-siembra CORTES 01 1.4 (declarada, mismo criterio que el hueco-legacy
    de 1.2): el piso de cost del grupo es adaptativo -- AOV del revenue sano
    del grupo x 1.0 -- y los cost 8.00/9.00 de la siembra original quedaban
    BAJO el piso; sin subirlos, "tortugas" no dispararia y el hueco-legacy
    quedaria doble-bloqueado (detectaria menos). Re-siembra CORTES 03: con
    el AOV nuevo 99.00/9 = 11.0000, el cost del hueco-piso baja de 15.00 a
    9.00 para seguir ENTRE el legacy 8 y el piso adaptativo (8 < 9 < 11)."""
    # NEGATIVE elegible: orders 0, clicks 23 (>= umbral adaptativo 22 del
    # grupo), cost 20.00 (>= piso adaptativo 11.0000 desde CORTES 03).
    # Re-siembras: con los 20 clicks viejos y umbral adaptativo 22 NO
    # disparaba (1.2); con el cost 8.00 viejo y el piso de entonces (19.40)
    # tampoco (1.4).
    for fecha, clicks, cost in (
        (dt.date(2026, 7, 10), 8, "8.00"),
        (dt.date(2026, 7, 11), 8, "8.00"),
        (dt.date(2026, 7, 12), 7, "4.00"),
    ):
        _termino(
            conn,
            run_id,
            ag,
            "tortugas ninja calzas",
            fecha,
            _obs(fecha),
            cost=cost,
            ad_revenue="1.00",
            clicks=clicks,
            orders=0,
        )
    # HUECO DISCRIMINANTE del cableado del umbral (hallazgo grok, 1.2):
    # clicks 21 vive ENTRE el legacy 20 y el umbral adaptativo 22 -- bajo la
    # regla nueva NO corta (21 < 22) pero bajo el legacy 20 SI dispararia.
    # Cost 20.00 desde 1.4: el hueco discrimina SOLO por clicks -- sobre el
    # piso de su epoca (19.40) y sobre el vigente (11.0000); con el cost
    # 9.00 original quedaba BAJO el piso de entonces y ya cortaba por cost
    # solo (hueco degradado).
    _termino(
        conn,
        run_id,
        ag,
        "hueco legacy",
        dt.date(2026, 7, 12),
        _obs(dt.date(2026, 7, 12), 2),
        cost="20.00",
        ad_revenue="1.00",
        clicks=21,
        orders=0,
    )
    # HUECO DISCRIMINANTE del cableado del PISO (1.4, re-siembra CORTES 03):
    # clicks 23 >= umbral 22 y cost 9.00 con 8 < 9 < 11.0000 (piso del grupo
    # re-sembrado) -- SOLO el piso lo bloquea. Si el ciclo dejara de pasar
    # piso_negative al motor (default legacy 8), generaria una negative
    # extra y el golden reventaria.
    _termino(
        conn,
        run_id,
        ag,
        "hueco piso",
        dt.date(2026, 7, 12),
        _obs(dt.date(2026, 7, 12), 3),
        cost="9.00",
        ad_revenue="1.00",
        clicks=23,
        orders=0,
    )
    # HARVEST elegible: orders 3 (1 por fecha, >= 2), ACoS 10% <= min(35, 25)
    for fecha, cost, revenue in (
        (dt.date(2026, 7, 13), "3.34", "30.00"),
        (dt.date(2026, 7, 14), "3.33", "30.00"),
        (dt.date(2026, 7, 15), "3.33", "40.00"),
    ):
        _termino(
            conn,
            run_id,
            ag,
            "buena yarda",
            fecha,
            _obs(fecha),
            cost=cost,
            ad_revenue=revenue,
            clicks=2,
            orders=1,
        )
    # ASIN-like: cumpliria negative pero SIEMPRE se salta
    _termino(
        conn,
        run_id,
        ag,
        "b0abcd1234",
        dt.date(2026, 7, 16),
        _obs(dt.date(2026, 7, 16)),
        cost="15.00",
        ad_revenue="1.00",
        clicks=30,
        orders=0,
        asin=True,
    )
    # orders None: DESCONOCIDO, jamas decision por dato faltante
    _termino(
        conn,
        run_id,
        ag,
        "sin orden conocida",
        dt.date(2026, 7, 17),
        _obs(dt.date(2026, 7, 17)),
        cost="1.00",
        ad_revenue="1.00",
        clicks=5,
        orders=None,
    )
    # relleno que SOLO sube el ancla de la ventana de terminos a 07-21
    for fecha in _rango(dt.date(2026, 7, 18), dt.date(2026, 7, 21)):
        _termino(
            conn,
            run_id,
            ag,
            "relleno diario",
            fecha,
            _obs(fecha),
            cost="0.01",
            ad_revenue="0.01",
            clicks=0,
            orders=0,
        )


def _siembra_destino(
    conn, camp_ext: str = "9002", ag_ext: str = "9102", *, platform: str = "amazon_us"
) -> tuple[int, int]:
    """Destino de cosecha encendido en el estado sincronizado: sin esas filas el
    motor lo trata como apagado y no cosecha hacia el."""
    camp = _entidad(conn, platform, "campaign", camp_ext)
    grupo = _entidad(conn, platform, "ad_group", ag_ext, parent=camp)
    for entidad in (camp, grupo):
        conn.execute(
            "INSERT INTO ad_entity_state (ad_entity_id, status, synced_at)"
            " VALUES (%s, 'ENABLED', %s)",
            (entidad, DECIDED_AT - dt.timedelta(hours=4)),
        )
    return camp, grupo


def _siembra_maestra(conn, *, escalera: str = "shadow", settings: dict | None = None) -> dict:
    """Fixture maestra del DoD: config + goal de plataforma + campana/ad_group/
    2 keywords con ventanas maduras + 7 terminos. Reloj FIJO DECIDED_AT."""
    run_id = _run(conn)
    base = {"ads_optimizer_mode": escalera}
    if settings:
        base.update(settings)
    config_id = _config_version(conn, base)
    _goal_plataforma(conn)
    camp = _entidad(conn, "amazon_us", "campaign", "9001")
    ag = _entidad(conn, "amazon_us", "ad_group", "9101", parent=camp)
    kw_bid = _entidad(
        conn, "amazon_us", "keyword", "9201", parent=ag, match_type="EXACT", keyword_text="kw bid"
    )
    kw_pause = _entidad(
        conn, "amazon_us", "keyword", "9202", parent=ag, match_type="EXACT", keyword_text="kw pause"
    )
    synced = DECIDED_AT - dt.timedelta(hours=4)
    _estado(conn, kw_bid, synced_at=synced, current_bid=Decimal("1.00"), bid_currency="USD")
    _estado(conn, kw_pause, synced_at=synced, current_bid=Decimal("1.00"), bid_currency="USD")
    _estado(conn, ag, synced_at=synced)
    _estado(conn, camp, synced_at=synced)
    _siembra_kw_bid(conn, run_id, kw_bid)
    _siembra_kw_pause(conn, run_id, kw_pause)
    _siembra_terminos(conn, run_id, ag)
    _camp_destino, ag_destino = _siembra_destino(conn)
    return {
        "config_id": config_id,
        "ag_destino": ag_destino,
        "camp": camp,
        "ag": ag,
        "kw_bid": kw_bid,
        "kw_pause": kw_pause,
        "run_id": run_id,
    }


def _siembra_ag_harvest(conn, run_id, campaign_id, external_ag: str, term: str) -> int:
    """Ad group ENABLED con un termino harvestable en su ventana madura: las
    10 fechas dejan 7 dentro de la ventana de cortes (completa y con venta)."""
    ag = _entidad(conn, "amazon_us", "ad_group", external_ag, parent=campaign_id)
    _estado(conn, ag, synced_at=DECIDED_AT - dt.timedelta(hours=4))
    for fecha in _rango(dt.date(2026, 7, 1), dt.date(2026, 7, 10)):
        _termino(
            conn,
            run_id,
            ag,
            term,
            fecha,
            _obs(fecha),
            cost="1.00",
            ad_revenue="10.00",
            clicks=1,
            orders=1,
        )
    return ag


def _siembra_termino_harvest(conn, run_id, ag, term: str) -> None:
    """Termino harvestable en la ventana madura de la maestra (06-19..07-18)."""
    for fecha, cost, ad_revenue in (
        (dt.date(2026, 7, 13), "3.34", "30.00"),
        (dt.date(2026, 7, 14), "3.33", "30.00"),
        (dt.date(2026, 7, 15), "3.33", "40.00"),
    ):
        _termino(
            conn,
            run_id,
            ag,
            term,
            fecha,
            _obs(fecha),
            cost=cost,
            ad_revenue=ad_revenue,
            clicks=2,
            orders=1,
        )


def _siembra_termino_negativo(conn, run_id, ag, term: str) -> None:
    """Termino negative elegible tambien con el fallback de grupo sin hojas
    (orders 0, clicks 75, cost 60)."""
    for fecha, clicks, cost in (
        (dt.date(2026, 7, 1), 25, "20.00"),
        (dt.date(2026, 7, 2), 25, "20.00"),
        (dt.date(2026, 7, 3), 25, "20.00"),
    ):
        _termino(
            conn,
            run_id,
            ag,
            term,
            fecha,
            _obs(fecha),
            cost=cost,
            ad_revenue="1.00",
            clicks=clicks,
            orders=0,
        )


def _siembra_dos_grupos_harvest(conn, **kwargs) -> dict:
    """Maestra + dos ad groups que cosechan el mismo texto normalizado
    (' Yoga Mat ' y 'yoga mat') hacia el mismo destino (terna del goal). El
    grupo de menor id es el de la maestra."""
    ids = _siembra_maestra(conn, **kwargs)
    run_id = ids["run_id"]
    _siembra_termino_harvest(conn, run_id, ids["ag"], " Yoga Mat ")
    ids["ag2"] = _siembra_ag_harvest(conn, run_id, ids["camp"], "9104", "yoga mat")
    return ids


def _corre(conn, *, owner=OWNER, platform="amazon_us"):
    return ciclo.corre_ciclo(
        conn, platform=platform, owner=owner, decided_at=DECIDED_AT, heartbeat_cada=1
    )


def _decisions_de(conn, cycle_id: int) -> list:
    return conn.execute(
        "SELECT ad_entity_id, kind, search_term, old_value, new_value, value_currency,"
        " window_start, window_end, data_observed_at, inputs"
        " FROM decision WHERE cycle_id = %s ORDER BY id",
        (cycle_id,),
    ).fetchall()


def _envelope(conn, cycle_id: int):
    return conn.execute(
        "SELECT status, decisions_count, notes, finished_at FROM optimizer_cycle WHERE id = %s",
        (cycle_id,),
    ).fetchone()


# ---------------------------------------------------------------------------
# 1. Ciclo shadow completo: decisiones exactas pineadas + notes exactos
# ---------------------------------------------------------------------------


@pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)
def test_ciclo_shadow_completo_decisiones_y_notes_exactos():
    with _db_temporal("orbit_ciclo_full") as (conn, _c):
        ids = _siembra_maestra(conn)
        res = _corre(conn)

        assert res.status == "done"
        assert res.decisions_count == 2
        env = _envelope(conn, res.cycle_id)
        assert env[0] == "done"
        assert env[2] == res.notes
        assert env[3] is not None  # finished_at sellado

        filas = _decisions_de(conn, res.cycle_id)
        por = {(f[0], f[1], f[2]): f for f in filas}

        # ARREGLOS 05 J: sin `ads_bid_politica` la hoja no muta; la PAUSE de
        # la era bandas ya no existe. El freeze de la pausa viva se prueba en
        # los tests con niveles_v3.
        assert (ids["kw_pause"], "pause", None) not in por
        # termino NEGATIVE: con search_term y SIN dinero
        neg_row = por[(ids["ag"], "negative", "tortugas ninja calzas")]
        assert neg_row[3] is None and neg_row[4] is None and neg_row[5] is None
        assert (neg_row[6], neg_row[7]) == (INICIO_TERMINOS, FIN_TERMINOS)
        assert neg_row[9]["motor"] == "hygiene"
        assert neg_row[9]["motivo"] == "negative_umbral"
        assert neg_row[9]["termino"]["search_term"] == "tortugas ninja calzas"
        assert neg_row[9]["termino"]["clicks"] == 23
        assert neg_row[9]["termino"]["cost"] == "20.0000"
        assert neg_row[9]["target_acos_pct_usado"] == "25.00"
        # SELLO BITEMPORAL (CORTES 01 1.2): data_observed_at = LEAST(decided_at,
        # max(obs directo del termino 07-12, observed_at_max de la evidencia
        # 08-12)) -> gana la evidencia (es mas reciente que el dato directo)
        assert neg_row[8] == _obs(FIN_CORTES)
        # inputs.corte TOP-LEVEL con el shape EXACTO del spec: umbral FINAL con
        # piso, elegible, expected como string Decimal y la evidencia del
        # GRUPO sembrado (131 clicks de las hojas kw_bid+kw_pause, 9 ordenes,
        # 30 fechas; ventana literal D-90..D-10). Desde 1.4 tambien congela el
        # PISO de cost resuelto: AOV 99.0000/9 = Decimal('11.0000') y piso
        # max(8, 11.0000 x 1.0) = Decimal('11.00000') -- la ESCALA nace del
        # money_amount NUMERIC(14,4) del revenue y _dec_str la conserva tal
        # cual (regla 4; hallazgo codex 1.4: pinear '19.40' mataba el golden
        # en CI). Sin la asercion del dict, un mapeo de grupo roto pasaria
        # los goldens en fallback sistematico (ronda 2 qwen).
        assert neg_row[9]["corte"] == {
            "umbral_clicks_usado": 22,
            "elegible": True,
            "expected_clicks": "14.55555555555555555555555556",
            "evidencia": {
                "clicks": 131,
                "orders": 9,
                "fechas": 30,
                "ventana_desde": "2026-05-24",
                "ventana_hasta": "2026-08-12",
                "observed_at_max": "2026-08-12T01:00:00+00:00",
            },
            "piso_cost_usado": "11.00000",
            "aov": "11.0000",
        }

        # termino HARVEST: new_value = default_bid del goal con SU moneda;
        # JAMAS lleva inputs.corte (su regla no usa umbral de clicks, sellado)
        harv_row = por[(ids["ag"], "harvest", "buena yarda")]
        assert harv_row[3] is None
        assert harv_row[4] == Decimal("0.75")
        assert harv_row[5] == "USD"
        assert harv_row[9]["motivo"] == "harvest_umbral"
        assert "corte" not in harv_row[9]

        # asin-like, orders=None y los DOS HUECOS: SIN decision (solo cuentan
        # en los notes)
        terminos_con_decision = {f[2] for f in filas if f[2] is not None}
        assert "b0abcd1234" not in terminos_con_decision
        assert "sin orden conocida" not in terminos_con_decision
        # el hueco 20<21<22 NO corta bajo la regla nueva; bajo el legacy 20
        # del default SI habria decision negative (cable roto detectado)
        assert "hueco legacy" not in terminos_con_decision
        # el hueco del PISO (clicks 23 >= 22, cost 9.00 con 8 < 9 < 11.0000)
        # SOLO el piso adaptativo lo bloquea: con el default legacy 8 este
        # termino generaria una negative extra (cable roto detectado, 1.4)
        assert "hueco piso" not in terminos_con_decision

        notes = json.loads(res.notes)
        assert notes["skips"] == {
            "entidad": {"politica_apagada": 2},
            "termino": {"asin_like": 1, "orders_desconocido": 1, "sin_umbral_negative": 3},
        }
        assert notes["decisiones"] == {"negative": 1, "harvest": 1}
        assert notes["entidades"] == 2
        assert notes["ad_groups"] == 2  # el de la maestra y el destino de la cosecha
        assert notes["terminos"] == 7
        assert notes["ciclos_muertos"] == []


@pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)
def test_ciclo_harvest_no_duplica_texto_archivado_en_destino():
    """BIDS 01 2.2 (a), H2 acotado: el termino harvestable "buena yarda"
    YA existe como EXACT ARCHIVADA en la campana destino (9002) -> el ciclo
    NO decide harvest y cae skips.termino.harvest_duplicado. Rojo: excluir
    archivadas del dedupe hace que el ciclo decida el duplicado (log en el
    plan); la archivada conserva su fila (el sync solo marca el estado)."""
    with _db_temporal("orbit_ciclo_harv_arch") as (conn, _c):
        ag_dest = _siembra_maestra(conn)["ag_destino"]
        kw_arch = _entidad(
            conn,
            "amazon_us",
            "keyword",
            "9209",
            parent=ag_dest,
            match_type="EXACT",
            keyword_text="buena yarda",
        )
        conn.execute(
            "INSERT INTO ad_entity_state (ad_entity_id, current_bid, bid_currency,"
            " status, synced_at) VALUES (%s, 0.75, 'USD', 'ARCHIVED', now())",
            (kw_arch,),
        )
        res = _corre(conn)

        assert res.status == "done"
        filas = _decisions_de(conn, res.cycle_id)
        harvests = [f for f in filas if f[1] == "harvest"]
        assert harvests == [], "el texto archivado NO se vuelve a cosechar"
        notes = json.loads(res.notes)
        assert notes["skips"]["termino"]["harvest_duplicado"] == 1
        assert notes["decisiones"] == {"negative": 1}
        assert notes["degradacion_live"] is None

        # lock liberado al terminar
        assert (
            conn.execute(
                "SELECT count(*) FROM ads_optimizer_lock WHERE job_key = %s", (JOB_KEY,)
            ).fetchone()[0]
            == 0
        )


def test_reservas_harvest_textos_por_destino_y_postcondicion():
    """Contrato puro de la reserva TX2 (PR 04): clave ordenable e inmutable,
    textos acotados al destino y `reserva` como postcondicion ruidosa."""
    from dataclasses import FrozenInstanceError

    from app.cycle_grupos import ClaveHarvest, ReservasHarvest

    clave = ClaveHarvest(campaign_destino="9002", texto_normalizado="yoga mat")
    assert clave == ClaveHarvest("9002", "yoga mat")
    assert ClaveHarvest("9001", "z") < ClaveHarvest("9002", "a")
    with pytest.raises(FrozenInstanceError):
        clave.texto_normalizado = "otro"

    reservas = ReservasHarvest()
    assert reservas.textos("9002") == frozenset()
    reservas.reserva(clave)
    assert reservas.textos("9002") == frozenset({"yoga mat"})
    assert reservas.textos("9003") == frozenset()
    with pytest.raises(ValueError, match="duplicado"):
        reservas.reserva(ClaveHarvest("9002", "yoga mat"))


@pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)
def test_ciclo_harvest_dos_grupos_mismo_destino_una_sola_decision():
    """PR 04: dos ad groups que normalizan al mismo texto (' Yoga Mat ' /
    'yoga mat') con el mismo destino producen UNA decision harvest; el segundo
    es skip harvest_duplicado y gana el ad_group de menor id. Antes: dos
    decisiones y cero skips."""
    with _db_temporal("orbit_ciclo_harv_dos") as (conn, _c):
        ids = _siembra_dos_grupos_harvest(conn)

        res = _corre(conn)

        assert res.status == "done"
        filas = _decisions_de(conn, res.cycle_id)
        harvest_yoga = [
            f for f in filas if f[1] == "harvest" and (f[2] or "").strip().casefold() == "yoga mat"
        ]
        assert len(harvest_yoga) == 1, f"un solo harvest del texto normalizado: {harvest_yoga}"
        assert harvest_yoga[0][0] == ids["ag"], "gana el menor ad_group_id"
        notes = json.loads(res.notes)
        assert notes["skips"]["termino"]["harvest_duplicado"] == 1


@pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)
def test_ciclo_harvest_prioridad_modo_live_sobre_shadow_menor_id():
    """Hallazgo P1 auditoria Astra (PR #915, cycle_grupos.py reserva TX2): el
    grupo de MENOR ad_group_id tiene goal shadow y el de MAYOR id goal live,
    ambos con el mismo destino y termino en un ciclo live. La reserva debe dar
    prioridad al modo efectivo live: UNA cosecha live del texto en la cola, del
    grupo live, y el grupo shadow cae a harvest_duplicado. Antes: el shadow
    reservaba primero y el live se perdia como duplicado."""
    with _db_temporal("orbit_ciclo_harv_prio_live") as (conn, _c):
        ids = _siembra_maestra(conn, escalera="live")
        _siembra_termino_harvest(conn, ids["run_id"], ids["ag"], " Yoga Mat ")
        conn.execute(
            "INSERT INTO ads_optimizer_goal (scope, ad_entity_id, target_acos_pct,"
            " bid_floor, bid_ceiling, bid_currency, harvest_campaign_id,"
            " harvest_ad_group_id, harvest_default_bid, enabled, mode)"
            " VALUES ('campaign', %s, 25, 0.40, 2.50, 'USD', '9002', '9102',"
            " 0.75, true, 'shadow')",
            (ids["camp"],),
        )
        camp_live = _entidad(conn, "amazon_us", "campaign", "9006")
        _estado(conn, camp_live, synced_at=DECIDED_AT - dt.timedelta(hours=4))
        ag_live = _siembra_ag_harvest(conn, ids["run_id"], camp_live, "9106", "yoga mat")
        assert ids["ag"] < ag_live, "el grupo shadow conserva el menor ad_group_id"

        def sin_aplicador(*_args, **_kwargs):
            raise SinPerfilAplicar("sin perfil en la prueba")

        res = ciclo.corre_ciclo(
            conn,
            platform="amazon_us",
            owner=OWNER,
            decided_at=DECIDED_AT,
            heartbeat_cada=1,
            aplicador_factory=sin_aplicador,
        )

        filas = _decisions_de(conn, res.cycle_id)
        harvest_yoga = [
            f for f in filas if f[1] == "harvest" and (f[2] or "").strip().casefold() == "yoga mat"
        ]
        assert len(harvest_yoga) == 1, f"un solo harvest del texto normalizado: {harvest_yoga}"
        assert harvest_yoga[0][0] == ag_live, "gana el grupo live aunque tenga mayor id"
        notes = json.loads(res.notes)
        assert notes["skips"]["termino"]["harvest_duplicado"] == 1
        cola = [
            fila
            for fila in conn.execute(
                "SELECT ad_entity_id, kind, search_term, modo FROM apply_queue ORDER BY id"
            ).fetchall()
            if fila[1] == "harvest" and (fila[2] or "").strip().casefold() == "yoga mat"
        ]
        assert cola == [(ag_live, "harvest", "yoga mat", "live")], f"cosecha live unica: {cola}"


@pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)
def test_ciclo_harvest_mismo_texto_dos_destinos_permitido():
    """PR 04: la reserva es por campana destino. El mismo texto hacia dos
    destinos distintos conserva las dos decisiones harvest."""
    with _db_temporal("orbit_ciclo_harv_dos_dest") as (conn, _c):
        ids = _siembra_maestra(conn)
        run_id = ids["run_id"]
        _siembra_termino_harvest(conn, run_id, ids["ag"], " Yoga Mat ")
        camp2 = _entidad(conn, "amazon_us", "campaign", "9005")
        _estado(conn, camp2, synced_at=DECIDED_AT - dt.timedelta(hours=4))
        conn.execute(
            "INSERT INTO ads_optimizer_goal (scope, ad_entity_id, target_acos_pct,"
            " bid_floor, bid_ceiling, bid_currency, harvest_campaign_id,"
            " harvest_ad_group_id, harvest_default_bid, enabled, mode)"
            " VALUES ('campaign', %s, 25, 0.40, 2.50, 'USD', '9003', '9103',"
            " 0.75, true, 'live')",
            (camp2,),
        )
        ag_destino_b = _siembra_ag_harvest(conn, run_id, camp2, "9105", "yoga mat")
        _siembra_destino(conn, "9003", "9103")

        res = _corre(conn)

        assert res.status == "done"
        filas = _decisions_de(conn, res.cycle_id)
        harvest_yoga = {
            f[0]
            for f in filas
            if f[1] == "harvest" and (f[2] or "").strip().casefold() == "yoga mat"
        }
        assert harvest_yoga == {ids["ag"], ag_destino_b}
        notes = json.loads(res.notes)
        assert "harvest_duplicado" not in notes["skips"]["termino"]


@pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)
def test_ciclo_harvest_negative_no_consume_reserva():
    """PR 04: un negative no reserva. Texto X negativo en el primer grupo y
    harvestable en el segundo se cosecha; texto Y harvesteable en el primero y
    negative en el segundo se negativiza (ninguno se frena por el otro)."""
    with _db_temporal("orbit_ciclo_harv_neg") as (conn, _c):
        ids = _siembra_maestra(conn)
        run_id = ids["run_id"]
        _siembra_termino_negativo(conn, run_id, ids["ag"], "zapato")
        _siembra_termino_harvest(conn, run_id, ids["ag"], "tenis")
        ag2 = _siembra_ag_harvest(conn, run_id, ids["camp"], "9104", "zapato")
        _siembra_termino_negativo(conn, run_id, ag2, "tenis")

        res = _corre(conn)

        assert res.status == "done"
        filas = _decisions_de(conn, res.cycle_id)
        por = {(f[0], f[1], (f[2] or "").strip().casefold()) for f in filas}
        assert (ids["ag"], "negative", "zapato") in por
        assert (ag2, "harvest", "zapato") in por
        assert (ids["ag"], "harvest", "tenis") in por
        assert (ag2, "negative", "tenis") in por
        notes = json.loads(res.notes)
        assert "harvest_duplicado" not in notes["skips"]["termino"]


@pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)
def test_ciclo_harvest_keyword_existente_en_destino_cero_decisiones():
    """PR 04: si la keyword EXACT ya existe en el destino (normalizada), los
    dos grupos son skip harvest_duplicado y no nace ninguna decision harvest."""
    with _db_temporal("orbit_ciclo_harv_kw_exist") as (conn, _c):
        _siembra_dos_grupos_harvest(conn)
        ag_dest = conn.execute(
            "SELECT id FROM ad_entity WHERE platform = 'amazon_us' AND external_id = '9102'"
        ).fetchone()[0]
        _entidad(
            conn,
            "amazon_us",
            "keyword",
            "9209",
            parent=ag_dest,
            match_type="EXACT",
            keyword_text=" Yoga Mat ",
        )

        res = _corre(conn)

        filas = _decisions_de(conn, res.cycle_id)
        harvest_yoga = [
            f for f in filas if f[1] == "harvest" and (f[2] or "").strip().casefold() == "yoga mat"
        ]
        assert harvest_yoga == []
        notes = json.loads(res.notes)
        assert notes["skips"]["termino"]["harvest_duplicado"] == 2


@pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)
def test_ciclo_harvest_duplicado_intra_llamada_conserva_comportamiento():
    """PR 04: dos terminos del MISMO ad group que normalizan igual siguen
    deduplicandose dentro de decide_hygiene: una decision y un skip, y la
    reserva solo ve el harvest emitido."""
    with _db_temporal("orbit_ciclo_harv_intra") as (conn, _c):
        ids = _siembra_maestra(conn)
        run_id = ids["run_id"]
        _siembra_termino_harvest(conn, run_id, ids["ag"], " Yoga Mat ")
        _siembra_termino_harvest(conn, run_id, ids["ag"], "yoga mat")

        res = _corre(conn)

        filas = _decisions_de(conn, res.cycle_id)
        harvest_yoga = [
            f for f in filas if f[1] == "harvest" and (f[2] or "").strip().casefold() == "yoga mat"
        ]
        assert len(harvest_yoga) == 1
        notes = json.loads(res.notes)
        assert notes["skips"]["termino"]["harvest_duplicado"] == 1


@pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)
def test_ciclo_harvest_fallo_antes_tx3_rollback_y_reintento(monkeypatch):
    """PR 04 (matriz, lectura TX2): un fallo en TX2 despues de que el primer
    grupo reservo revierte la transaccion, no deja decisiones ni una reserva
    durable; el reintento vuelve a producir un solo ganador."""
    from app.optimizer import hygiene as higiene

    with _db_temporal("orbit_ciclo_harv_rollback") as (conn, _c):
        ids = _siembra_dos_grupos_harvest(conn)
        original = higiene.decide_hygiene
        llamadas = {"n": 0}

        def falla_en_segundo(**kwargs):
            llamadas["n"] += 1
            if llamadas["n"] == 2:
                raise RuntimeError("fallo inyectado antes de TX3")
            return original(**kwargs)

        monkeypatch.setattr(higiene, "decide_hygiene", falla_en_segundo)
        with pytest.raises(RuntimeError, match="fallo inyectado antes de TX3"):
            _corre(conn)
        monkeypatch.setattr(higiene, "decide_hygiene", original)

        assert conn.execute("SELECT count(*) FROM decision").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM apply_queue").fetchone()[0] == 0
        assert conn.execute(
            "SELECT status FROM optimizer_cycle ORDER BY id DESC LIMIT 1"
        ).fetchone() == ("failed",)

        res = _corre(conn)

        assert res.status == "done"
        filas = _decisions_de(conn, res.cycle_id)
        harvest_yoga = [
            f for f in filas if f[1] == "harvest" and (f[2] or "").strip().casefold() == "yoga mat"
        ]
        assert len(harvest_yoga) == 1
        assert harvest_yoga[0][0] == ids["ag"]
        notes = json.loads(res.notes)
        assert notes["skips"]["termino"]["harvest_duplicado"] == 1


@pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)
def test_ciclo_harvest_dos_origenes_claim_un_ganador_sin_otro_lock():
    """PR 04 (matriz, claim): dos origenes rivales compiten por el claim; solo
    el ganador decide (un harvest del texto, un skip), el otro queda ocupado y
    no nace otro lock ni otra reserva durable."""
    with _db_temporal("orbit_ciclo_harv_claim") as (conn, conectar):
        ids = _siembra_dos_grupos_harvest(conn)
        ganadores: list[int] = []
        ocupados: list[bool] = []
        barrera = threading.Barrier(2)
        hilos = [
            threading.Thread(
                target=_trabajador_race,
                args=(f"harv-{i}", conectar, barrera, ganadores, ocupados),
            )
            for i in range(2)
        ]
        for h in hilos:
            h.start()
        for h in hilos:
            h.join(timeout=60)
        assert not any(h.is_alive() for h in hilos)
        assert len(ganadores) == 1 and len(ocupados) == 1

        res = conn.execute(
            "SELECT status, notes, decisions_count FROM optimizer_cycle WHERE id = %s",
            (ganadores[0],),
        ).fetchone()
        assert res[0] == "done"
        filas = _decisions_de(conn, ganadores[0])
        harvest_yoga = [
            f for f in filas if f[1] == "harvest" and (f[2] or "").strip().casefold() == "yoga mat"
        ]
        assert len(harvest_yoga) == 1 and harvest_yoga[0][0] == ids["ag"]
        assert json.loads(res[1])["skips"]["termino"]["harvest_duplicado"] == 1
        assert conn.execute("SELECT count(*) FROM optimizer_cycle").fetchone()[0] == 1
        assert conn.execute("SELECT count(*) FROM ads_optimizer_lock").fetchone()[0] == 0


@pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)
def test_ciclo_harvest_restart_despues_tx3_abre_resume_of_sin_rededecidir(monkeypatch):
    """PR 04 (matriz, restart tras TX3): el proceso muere despues de comprometer
    TX3; `atender_plataforma` abre un ejecutor con resume_of, no repite la
    decision ni crea otra reserva."""
    from app.cycle_apply import _FaseApply
    from tests.helpers.pg import db_desde_template

    class _Muerte(BaseException):
        pass

    with db_desde_template("orbit_ciclo_harv_resume", autocommit=True) as (conn, _dsn):
        conn.execute("SET TIME ZONE 'UTC'")
        ids = _siembra_dos_grupos_harvest(conn, escalera="live")
        llamadas: list[int] = []

        def fase_apply(*_args, **_kwargs):
            llamadas.append(len(llamadas) + 1)
            if len(llamadas) == 1:
                raise _Muerte("caida simulada despues de TX3")
            return _FaseApply(notas={}, fallo=False)

        monkeypatch.setattr(ciclo, "_fase_apply", fase_apply)
        with pytest.raises(_Muerte):
            _corre(conn)

        origen = conn.execute("SELECT max(id) FROM optimizer_cycle").fetchone()[0]
        assert _envelope(conn, origen)[0] == "done"
        assert (
            conn.execute(
                "SELECT decision_committed_at FROM optimizer_cycle WHERE id = %s", (origen,)
            ).fetchone()[0]
            is not None
        )
        decididas = conn.execute("SELECT count(*) FROM decision").fetchone()[0]
        assert decididas == 3

        res = ciclo.atender_plataforma(
            conn, "amazon_us", owner=OWNER, ahora=DECIDED_AT, heartbeat_cada=1
        )

        assert res.ciclo is not None and res.ciclo.resume_of == origen
        assert len(llamadas) == 2
        assert json.loads(res.ciclo.notes)["resume_of"] == origen
        assert conn.execute("SELECT count(*) FROM decision").fetchone()[0] == decididas
        filas = _decisions_de(conn, origen)
        harvest_yoga = [
            f for f in filas if f[1] == "harvest" and (f[2] or "").strip().casefold() == "yoga mat"
        ]
        assert len(harvest_yoga) == 1 and harvest_yoga[0][0] == ids["ag"]


# ---------------------------------------------------------------------------
# 2. Claim: vigente ajeno / TTL vencido con rastro / concurrencia real
# ---------------------------------------------------------------------------


@pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)
def test_claim_vigente_de_otro_owner_no_robable():
    with _db_temporal("orbit_ciclo_claim") as (conn, _c):
        _siembra_maestra(conn)
        conn.execute(
            "INSERT INTO ads_optimizer_lock (job_key, owner) VALUES (%s, 'otro')", (JOB_KEY,)
        )
        conn.execute(
            "UPDATE ads_optimizer_lock SET heartbeat_at = now() WHERE job_key = %s", (JOB_KEY,)
        )
        antes = conn.execute("SELECT count(*) FROM optimizer_cycle").fetchone()[0]

        with pytest.raises(ciclo.CicloOcupado):
            _corre(conn)

        # SIN envelope nuevo (nada corrio) y el lock sigue siendo del otro
        assert conn.execute("SELECT count(*) FROM optimizer_cycle").fetchone()[0] == antes
        dueno = conn.execute(
            "SELECT owner FROM ads_optimizer_lock WHERE job_key = %s", (JOB_KEY,)
        ).fetchone()[0]
        assert dueno == "otro"


@pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)
def test_claim_ttl_vencido_reclamable_con_rastro_del_muerto():
    with _db_temporal("orbit_ciclo_ttl") as (conn, _c):
        _siembra_maestra(conn)
        conn.execute(
            "INSERT INTO ads_optimizer_lock (job_key, owner) VALUES (%s, 'muerto')", (JOB_KEY,)
        )
        conn.execute(
            "UPDATE ads_optimizer_lock SET heartbeat_at = now() - interval '31 minutes'"
            " WHERE job_key = %s",
            (JOB_KEY,),
        )
        # envelope huerfano del ciclo muerto (quedo 'running' para siempre)
        huerfano = conn.execute(
            "INSERT INTO optimizer_cycle (motor, mode, platform)"
            " VALUES ('ads_optimizer', 'shadow', 'amazon_us') RETURNING id"
        ).fetchone()[0]

        res = _corre(conn)  # gana el claim: TTL de 30 min vencido hace 1

        assert res.status == "done"
        fila_huerfana = conn.execute(
            "SELECT status, notes FROM optimizer_cycle WHERE id = %s", (huerfano,)
        ).fetchone()
        assert fila_huerfana[0] == "failed"
        assert "rastro" in fila_huerfana[1]
        assert json.loads(res.notes)["ciclos_muertos"] == [huerfano]


def _trabajador_race(owner, conectar, barrera, ganadores, ocupados) -> None:
    """Un competidor del claim: conexion propia, sincronizada por la barrera.
    Todo por parametro (B023): nada capturado del loop."""
    propia = conectar()
    try:
        barrera.wait(timeout=30)
        res = ciclo.corre_ciclo(
            propia,
            platform="amazon_us",
            owner=owner,
            decided_at=DECIDED_AT,
            heartbeat_cada=1,
        )
        ganadores.append(res.cycle_id)
    except ciclo.CicloOcupado:
        ocupados.append(True)
    finally:
        propia.close()


@pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)
def test_claim_concurrencia_real_dos_threads_un_ganador():
    with _db_temporal("orbit_ciclo_race") as (conn, conectar):
        _siembra_maestra(conn)
        for ronda in range(3):
            ganadores: list[int] = []
            ocupados: list[bool] = []
            barrera = threading.Barrier(2)

            hilos = [
                threading.Thread(
                    target=_trabajador_race,
                    args=(f"th-{ronda}-a", conectar, barrera, ganadores, ocupados),
                ),
                threading.Thread(
                    target=_trabajador_race,
                    args=(f"th-{ronda}-b", conectar, barrera, ganadores, ocupados),
                ),
            ]
            for h in hilos:
                h.start()
            for h in hilos:
                h.join(timeout=60)
            assert not any(h.is_alive() for h in hilos)
            assert len(ganadores) == 1, f"ronda {ronda}: un solo ganador, hubo {ganadores}"
            assert len(ocupados) == 1, f"ronda {ronda}: el otro debe ver CicloOcupado"


# ---------------------------------------------------------------------------
# 3. decisions_count cuadra contra la tabla
# ---------------------------------------------------------------------------


@pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)
def test_decisions_count_cuadra_contra_decision():
    with _db_temporal("orbit_ciclo_count") as (conn, _c):
        _siembra_maestra(conn)
        res = _corre(conn)
        real = conn.execute(
            "SELECT count(*) FROM decision WHERE cycle_id = %s", (res.cycle_id,)
        ).fetchone()[0]
        assert res.decisions_count == real == 2
        assert _envelope(conn, res.cycle_id)[1] == real


# ---------------------------------------------------------------------------
# 4. GOLDEN TEST DE REPLAY: reproduce(inputs) == decision exacta
# ---------------------------------------------------------------------------


@pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)
def test_golden_replay_reproduce_todas_las_decisiones():
    """M.3: conserva sus filas historicas (era bandas, sin
    inputs.politica, rejuego con eras) y gana filas de la era nueva
    (niveles_v3 con inputs.caso)."""
    with _db_temporal("orbit_ciclo_replay") as (conn, _c):
        _siembra_r9(conn)
        res = _corre(conn)
        filas = conn.execute(
            "SELECT kind, new_value, value_currency, inputs FROM decision WHERE cycle_id = %s",
            (res.cycle_id,),
        ).fetchall()
        kinds = {f[0] for f in filas}
        assert kinds == {"bid"}
        for kind, new_value, moneda, inputs in filas:
            # Decimal de string (regla 4): inputs congelo los numeros como str
            assert inputs["politica"] == "niveles_v3"
            assert ciclo.reproduce(inputs) == (kind, new_value, moneda), kind
        # Filas historicas literales (era bandas_v1, sin inputs.politica).
        vieja_pause = _inputs_774()
        assert "politica" not in vieja_pause
        assert ciclo.reproduce(vieja_pause) == ("pause", None, None)
        vieja_banda = _inputs_774()
        vieja_banda["corte"]["umbral_clicks_usado"] = 100
        assert ciclo.reproduce(vieja_banda) == ("bid", Decimal("0.22"), "USD")


# ---------------------------------------------------------------------------
# 5. Privilegio negativo con SET ROLE app_decide (patron test_reports_pipeline)
# ---------------------------------------------------------------------------


@pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)
def test_privilegio_negativo_app_decide():
    with _db_temporal("orbit_ciclo_priv") as (conn, _c):
        config_id = _config_version(conn, {"ads_optimizer_mode": "shadow"})
        camp = _entidad(conn, "amazon_us", "campaign", "6001")
        try:
            conn.execute("SET ROLE app_decide")
        except psycopg.errors.InsufficientPrivilege:
            # Señal CI igual que _postgres_obligatorio_ausente (hallazgo
            # CodeRabbit): si CI corre sin ORBIT_TEST_DSN y el usuario no
            # tiene membresia, el DoD no puede evaporarse en skip verde.
            if _DSN_EXPLICITO or os.environ.get("CI"):
                raise AssertionError(
                    "CI con usuario sin membresia app_decide: el privilegio "
                    "negativo del DoD quedo sin ejercer"
                ) from None
            pytest.skip(
                "usuario del DSN sin membresia app_decide: el privilegio negativo "
                "se ejercita en CI, donde el DSN es superuser"
            )
        try:
            # LO QUE SI: el motor escribe decisiones, envelopes y el lock
            ciclo_id = conn.execute(
                "INSERT INTO optimizer_cycle (motor, mode, platform)"
                " VALUES ('ads_optimizer', 'shadow', 'amazon_us') RETURNING id"
            ).fetchone()[0]
            conn.execute("INSERT INTO ads_optimizer_lock (job_key, owner) VALUES ('t:lock', 't')")
            conn.execute(
                "INSERT INTO decision (cycle_id, ad_entity_id, kind, decided_at,"
                " config_version_id, data_observed_at, window_start, window_end,"
                " old_value, new_value, value_currency, inputs)"
                " VALUES (%s, %s, 'bid', %s, %s, %s, %s, %s, 1.00, 0.75, 'USD', '{}')",
                (
                    ciclo_id,
                    camp,
                    DECIDED_AT,
                    config_id,
                    DECIDED_AT - dt.timedelta(hours=1),
                    dt.date(2026, 7, 25),
                    dt.date(2026, 8, 12),
                ),
            )
            # LO QUE NO: goals y config son decision humana (app_admin).
            # Bounds EXPLICITOS (0003 quito el DEFAULT; aqui reventa igual
            # InsufficientPrivilege, que precede a todo chequeo de columnas).
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(
                    "INSERT INTO ads_optimizer_goal (scope, platform, bid_currency,"
                    " bid_floor, bid_ceiling, enabled)"
                    " VALUES ('platform', 'amazon_us', 'USD', 0.10, 2.50, false)"
                )
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute("INSERT INTO config_version (settings) VALUES ('{}')")
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(
                    "UPDATE config_version SET settings = '{}' WHERE id = %s", (config_id,)
                )
        finally:
            conn.execute("SET ROLE NONE")


# ---------------------------------------------------------------------------
# 6. Guardas: watermark viejo / synced_at >48h -> degraded; escalera off -> skipped
# ---------------------------------------------------------------------------


def _siembra_guarda(conn, *, metric_date, synced_at) -> None:
    run_id = _run(conn)
    _config_version(conn, {"ads_optimizer_mode": "shadow"})
    camp = _entidad(conn, "amazon_us", "campaign", "8001")
    kw = _entidad(
        conn, "amazon_us", "keyword", "8101", parent=camp, match_type="EXACT", keyword_text="kw g"
    )
    _estado(conn, camp, synced_at=synced_at)
    _estado(conn, kw, synced_at=synced_at, current_bid=Decimal("1.00"), bid_currency="USD")
    _metrica(
        conn,
        run_id,
        kw,
        metric_date,
        _obs(metric_date),
        cost="1.00",
        ad_revenue="3.00",
        clicks=1,
        orders=1,
        # BIDS 01: dia servido -> impressions reales (la guarda inerte no
        # debe cambiar el motivo de estos tests de guardas).
        impressions=10,
    )


@pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)
def test_guarda_watermark_viejo_degraded():
    with _db_temporal("orbit_ciclo_wm") as (conn, _c):
        _siembra_guarda(
            conn, metric_date=dt.date(2026, 8, 13), synced_at=DECIDED_AT - dt.timedelta(hours=4)
        )
        res = _corre(conn)
        assert res.status == "degraded"
        notes = json.loads(res.notes)
        assert notes["motivo_skip"] == "guarda_watermark"
        assert "watermark" in notes["detalle"]
        assert res.decisions_count == 0
        assert conn.execute("SELECT count(*) FROM decision").fetchone()[0] == 0


@pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)
def test_guarda_synced_at_viejo_degraded():
    with _db_temporal("orbit_ciclo_sync") as (conn, _c):
        _siembra_guarda(
            conn, metric_date=dt.date(2026, 8, 21), synced_at=DECIDED_AT - dt.timedelta(hours=60)
        )
        res = _corre(conn)
        assert res.status == "degraded"
        notes = json.loads(res.notes)
        assert notes["motivo_skip"] == "guarda_synced_at"
        assert "sincronizada" in notes["detalle"] or "synced" in notes["detalle"]


@pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)
def test_escalera_global_off_skipped():
    with _db_temporal("orbit_ciclo_off") as (conn, _c):
        _siembra_maestra(conn, escalera="off")
        res = _corre(conn)
        assert res.status == "skipped"
        assert res.decisions_count == 0
        notes = json.loads(res.notes)
        assert notes["motivo_skip"] == "escalera_off"
        assert conn.execute("SELECT count(*) FROM decision").fetchone()[0] == 0
        # el envelope existe, quedo cerrado skipped y el lock liberado
        env = _envelope(conn, res.cycle_id)
        assert env[0] == "skipped" and env[3] is not None
        assert (
            conn.execute(
                "SELECT count(*) FROM ads_optimizer_lock WHERE job_key = %s", (JOB_KEY,)
            ).fetchone()[0]
            == 0
        )


# ---------------------------------------------------------------------------
# 7. Sello fail-closed: re-lanza, sella 'failed' con error scrubbado, libera lock
# ---------------------------------------------------------------------------


@pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)
def test_sello_fail_closed_decide_explota(monkeypatch):
    with _db_temporal("orbit_ciclo_sello") as (conn, _c):
        _siembra_maestra(conn, settings={"ads_bid_politica_amazon_us": "niveles_v3"})

        def _boom(_caso):
            raise RuntimeError("boom decidir")

        monkeypatch.setattr(ciclo, "decide", _boom)
        with pytest.raises(RuntimeError, match="boom"):
            _corre(conn)
        monkeypatch.undo()

        ciclos = conn.execute(
            "SELECT id, status, notes FROM optimizer_cycle WHERE motor = 'ads_optimizer'"
        ).fetchall()
        assert len(ciclos) == 1
        ciclo_id, status, notes = ciclos[0]
        assert status == "failed"
        # el error scrubbado viaja DENTRO del notes JSON estructurado
        assert json.loads(notes)["error"].startswith("boom")
        # nada se decidio y el lock quedo liberado
        assert conn.execute("SELECT count(*) FROM decision").fetchone()[0] == 0
        assert (
            conn.execute(
                "SELECT count(*) FROM ads_optimizer_lock WHERE job_key = %s", (JOB_KEY,)
            ).fetchone()[0]
            == 0
        )


# ---------------------------------------------------------------------------
# 8. Opt-out auditable: goal de campana enabled=false pisa al de plataforma
# ---------------------------------------------------------------------------


@pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)
def test_opt_out_goal_campana_deshabilitado():
    with _db_temporal("orbit_ciclo_optout") as (conn, _c):
        ids = _siembra_maestra(conn)
        _goal_campana_disabled(conn, ids["camp"])
        res = _corre(conn)

        assert res.status == "done"
        assert res.decisions_count == 0
        assert conn.execute("SELECT count(*) FROM decision").fetchone()[0] == 0
        notes = json.loads(res.notes)
        # las 2 keywords y los 7 terminos del ad group quedaron fuera por el
        # goal de campana deshabilitado (pisa a la plataforma: 2.4 EN LA APP)
        assert notes["skips"]["entidad"] == {"goal_disabled": 2}
        assert notes["skips"]["termino"] == {"goal_disabled": 7}


@pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)
def test_gates_de_elegibilidad_sin_goal_mode_off_estado_y_cooldown():
    """Los gates de elegibilidad sin test propio (hallazgo verificador):
    sin_goal (ciclo 1, sin ningun goal), goal_mode_off, estado_no_enabled
    (ciclo 2, con goal de plataforma habilitado + overrides por campana).
    M.3: sin clave de politica el motor no mueve bids (politica_apagada);
    el gate generico de cooldown ya no existe (el cooldown vive en la
    PAUSE post-veredicto y la espera de un bid la decide R2). Cada keyword
    elegible queda contada por SU motivo exacto y ninguna genera decision."""
    with _db_temporal("orbit_ciclo_gates") as (conn, _c):
        run_id = _run(conn)
        config_id = _config_version(conn, {"ads_optimizer_mode": "shadow"})
        synced = DECIDED_AT - dt.timedelta(hours=4)

        # keyword S: campana SIN goal de ningun tipo
        camp_s = _entidad(conn, "amazon_us", "campaign", "9601")
        ag_s = _entidad(conn, "amazon_us", "ad_group", "9611", parent=camp_s)
        kw_s = _entidad(
            conn, "amazon_us", "keyword", "9621", parent=ag_s, match_type="EXACT", keyword_text="s"
        )
        _estado(conn, camp_s, synced_at=synced)
        _estado(conn, ag_s, synced_at=synced)
        _estado(conn, kw_s, synced_at=synced, current_bid=Decimal("1.00"), bid_currency="USD")
        _siembra_kw_bid(conn, run_id, kw_s)

        # ciclo 1: sin goals -> todo elegible-pero-sin-goal
        res1 = _corre(conn)
        assert res1.status == "done"
        assert res1.decisions_count == 0
        assert json.loads(res1.notes)["skips"]["entidad"] == {"sin_goal": 1}

        # ciclo 2: plataforma habilitada (mode shadow) + overrides por campana
        _goal_plataforma(conn)
        # M: goal de campana habilitado con mode 'off' -> goal_mode_off
        camp_m = _entidad(conn, "amazon_us", "campaign", "9602")
        ag_m = _entidad(conn, "amazon_us", "ad_group", "9612", parent=camp_m)
        kw_m = _entidad(
            conn, "amazon_us", "keyword", "9622", parent=ag_m, match_type="EXACT", keyword_text="m"
        )
        conn.execute(
            "INSERT INTO ads_optimizer_goal (scope, ad_entity_id, target_acos_pct, bid_floor,"
            " bid_ceiling, bid_currency, enabled, mode)"
            " VALUES ('campaign', %s, 25, 0.40, 2.50, 'USD', true, 'off')",
            (camp_m,),
        )
        _estado(conn, camp_m, synced_at=synced)
        _estado(conn, ag_m, synced_at=synced)
        _estado(conn, kw_m, synced_at=synced, current_bid=Decimal("1.00"), bid_currency="USD")
        _siembra_kw_bid(conn, run_id, kw_m)
        # E: cubierta por la plataforma pero su keyword esta PAUSED -> estado_no_enabled
        camp_e = _entidad(conn, "amazon_us", "campaign", "9603")
        ag_e = _entidad(conn, "amazon_us", "ad_group", "9613", parent=camp_e)
        kw_e = _entidad(
            conn, "amazon_us", "keyword", "9623", parent=ag_e, match_type="EXACT", keyword_text="e"
        )
        _estado(conn, camp_e, synced_at=synced)
        _estado(conn, ag_e, synced_at=synced)
        _estado(
            conn,
            kw_e,
            synced_at=synced,
            current_bid=Decimal("1.00"),
            bid_currency="USD",
            status="PAUSED",
        )
        _siembra_kw_bid(conn, run_id, kw_e)
        # C: elegible PERO en cooldown: apply verificado de un ciclo LIVE hace <7d
        camp_c = _entidad(conn, "amazon_us", "campaign", "9604")
        ag_c = _entidad(conn, "amazon_us", "ad_group", "9614", parent=camp_c)
        kw_c = _entidad(
            conn, "amazon_us", "keyword", "9624", parent=ag_c, match_type="EXACT", keyword_text="c"
        )
        _estado(conn, camp_c, synced_at=synced)
        _estado(conn, ag_c, synced_at=synced)
        _estado(conn, kw_c, synced_at=synced, current_bid=Decimal("1.00"), bid_currency="USD")
        _siembra_kw_bid(conn, run_id, kw_c)
        ciclo_vivo = conn.execute(
            "INSERT INTO optimizer_cycle (mode, platform) VALUES ('live', 'amazon_us') RETURNING id"
        ).fetchone()[0]
        dec_viva = conn.execute(
            "INSERT INTO decision (cycle_id, ad_entity_id, kind, decided_at, config_version_id,"
            " data_observed_at, window_start, window_end, old_value, new_value, value_currency,"
            " inputs) VALUES (%s, %s, 'bid', %s, %s, %s, %s, %s, 1.00, 0.75, 'USD', %s)"
            " RETURNING id",
            (
                ciclo_vivo,
                kw_c,
                DECIDED_AT - dt.timedelta(days=7),
                config_id,
                DECIDED_AT - dt.timedelta(days=7, hours=1),
                dt.date(2026, 7, 20),
                dt.date(2026, 8, 10),
                Json({"seed": "cooldown"}),
            ),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO decision_application (decision_id, attempted_at, confirmed_at,"
            " verify_ok, platform_ack, applied_cycle_id) VALUES (%s, %s, %s, true, %s, %s)",
            (
                dec_viva,
                DECIDED_AT - dt.timedelta(days=6),
                DECIDED_AT - dt.timedelta(days=6),
                Json({"estado": "ok"}),
                # ADV-06 (sellado 21): el cooldown mira el ciclo EJECUTOR
                # (aqui, el mismo live que decidio y aplico).
                ciclo_vivo,
            ),
        )

        res2 = _corre(conn)
        assert res2.status == "done"
        skips_entidad = json.loads(res2.notes)["skips"]["entidad"]
        # kw_s y kw_c ya NO deciden bid (sin clave de politica): caen con
        # politica_apagada. Los gates cuentan cada keyword gateada por SU
        # motivo exacto.
        assert skips_entidad == {
            "goal_mode_off": 1,
            "estado_no_enabled": 1,
            "politica_apagada": 2,
        }
        decs = conn.execute(
            "SELECT d.ad_entity_id, d.kind FROM decision d JOIN optimizer_cycle oc"
            " ON oc.id = d.cycle_id WHERE oc.id = %s",
            (res2.cycle_id,),
        ).fetchall()
        # sin clave de politica nadie decide: las gateadas y las elegibles
        # NO generan decision
        assert decs == []


# ---------------------------------------------------------------------------
# 9. REPEATABLE READ verificable en la fase de lecturas
# ---------------------------------------------------------------------------


@pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)
def test_fase_de_lecturas_corre_en_repeatable_read(monkeypatch):
    with _db_temporal("orbit_ciclo_rr") as (conn, _c):
        _siembra_maestra(conn, settings={"ads_bid_politica_amazon_us": "niveles_v3"})
        capturado: dict[str, str] = {}
        original = w.ventana_cortes

        def _espia(conn_entrante, ad_entity_id, decided_at, *, cerca=None):
            capturado["isolation"] = conn_entrante.execute("SHOW transaction_isolation").fetchone()[
                0
            ]
            return original(conn_entrante, ad_entity_id, decided_at, cerca=cerca)

        monkeypatch.setattr(w, "ventana_cortes", _espia)
        res = _corre(conn)
        assert res.status == "done"
        assert capturado["isolation"] == "repeatable read"


# ---------------------------------------------------------------------------
# 10. Sintaxis: las SQL del modulo parsean como Postgres real
# ---------------------------------------------------------------------------

# TUPLA LITERAL hardcodeada (CORTES 01 1.2, DoD): cada SQL del modulo aparece
# EXPLICITO aqui, visible en cada diff que agregue uno. ORBIT 04 2.4 agrega
# los de la fase de apply (guard del cierre, ownership-check, sello apply y
# applied_count por columna).
_SQL_CYCLE = (
    "_SQL_CLAIM",
    "_SQL_RASTRO",
    "_SQL_ABRIR_ENVELOPE",
    "_SQL_CERRAR_ENVELOPE",
    "_SQL_SELLAR_FALLIDO",
    "_SQL_LIBERAR_LOCK",
    "_SQL_HEARTBEAT",
    "_SQL_CONFIG_RECIENTE",
    "_SQL_CAMPANAS",
    "_SQL_GOALS",
    "_SQL_DECISORAS",
    "_SQL_INERTES",
    "_SQL_GRUPOS_PAUSA_PRODUCTO",
    "_SQL_GRUPOS",
    "_SQL_INSERT_DECISION",
    # ADS C.2a: el freeze del target por hoja se escribe en TX3.
    "_SQL_INSERT_TARGET_CICLO",
    # TEMPORADA 01 F: el conteo del aviso del dia (confirmados y pendientes).
    "_SQL_TEMPORADA_CICLO",
    # TEMPORADA 01 F: las exclusiones que descubre la lectura fresca del
    # aplicador; `_conteo_temporada` las junta con las del recorrido.
    "_SQL_EXCLUSIONES_APLICADAS",
    "_SQL_OWNER_LOCK",
    "_SQL_SELLA_APPLY",
    "_SQL_APPLIED_COUNT_CICLO",
    # ADS PROTECCION C.3 R3: el merge pre-sello lee las notes vigentes.
    "_SQL_NOTAS_VIGENTES",
    # ORBIT 06 2.3: el peldano lee su vista + las notas previas en TX2.
    "_SQL_TARGET_MARGEN",
    "_SQL_NOTAS_PREVIAS",
    # ORBIT 06 2.3 segunda vuelta: ad revenue de la ventana (ratio A7).
    "_SQL_AD_REVENUE_VENTANA",
    # FABRICA 02 (A.6): membresia para el salto de grupo + notas previas
    # para el flanco del aviso.
    "_SQL_MEMBRESIA_GRUPO",
    "_SQL_SALTOS_PREVIOS",
    # A5: el peldano familiar lee margenes + mapeo + previos en TX2.
    "_SQL_MARGENES_FAMILIA",
    "_SQL_PAREJAS_CAMPANA_FAMILIA",
    "_SQL_TARGETS_PREVIOS",
    # ARREGLOS 05 A: el origen de hoy (plan del dia, sin la heuristica de 3 h)
    # y el cierre de TX3 con su sello.
    "_SQL_ORIGEN_HOY",
    "_SQL_CERRAR_TX3",
    "_SQL_CLAIM_EN_TX3",
    "_SQL_MARCA_APLICADO",
    "_SQL_TIENE_GRUPOS_FABRICA",
)


def test_sql_del_modulo_parsea_como_postgres():
    """Patron del repo: pglast es dev-dep declarada y su desaparicion debe
    FALLAR ruidosamente, no saltar en silencio. La lista es LITERAL (el SQL
    nuevo visible en diff) PERO exhaustiva contra todos los modulos del ciclo
    (hallazgos codex+grok, cross-review 1.2 + Ola D1)."""
    from app import (
        cycle_apply,
        cycle_grupos,
        cycle_persistencia,
        cycle_recorrido,
        cycle_sombra,
        cycle_target,
        cycle_temporada,
    )

    encontrados: dict[str, str] = {}
    for mod in (
        ciclo,
        cycle_target,
        cycle_recorrido,
        cycle_grupos,
        cycle_apply,
        cycle_persistencia,
        cycle_sombra,
        cycle_temporada,
    ):
        for n, v in vars(mod).items():
            if n.startswith("_SQL_"):
                encontrados[n] = v
    assert set(_SQL_CYCLE) == set(encontrados)
    for nombre in _SQL_CYCLE:
        sql = encontrados[nombre].replace("%s", "NULL")
        assert pglast.parse_sql(sql), f"{nombre} no parseo"


def test_mezcla_evidencias_persistidas_acepta_destino_tupla_sin_base():
    """R-C3-1 (obs3r2) SIN base: en el camino de EXITO
    cuerpo['apply']['revalidaciones_economicas'] llega como la TUPLA de
    ResultadoLiberacion (apply_cola) — el merge no puede reventar con
    AttributeError fuera de todo try (el ciclo se sellaria 'failed'): el
    destino se normaliza a lista antes de agregar. R-D1b-3 (revisor Claude
    r1 en #360): lo persistido trae una SEGUNDA evidencia (8) que la memoria
    no tiene, asi el append posterior a la normalizacion es parte del
    contrato — sin la normalizacion el propio append revienta (tuple no
    tiene append), sin depender de ningun assert isinstance."""
    import contextlib

    from app import cycle_apply

    class _ConnFalso:
        """Lo minimo que lee _mezcla_evidencias_persistidas: una TX nula y el
        SELECT de notes con DOS evidencias persistidas (la 8 no esta en
        memoria)."""

        def transaction(self):
            return contextlib.nullcontext()

        def execute(self, *_args, **_kwargs):
            return self

        def fetchone(self):
            return (
                json.dumps(
                    {
                        "revalidaciones_economicas": [
                            {"decision_id": 7, "resultado": "califica"},
                            {"decision_id": 8, "resultado": "califica"},
                        ]
                    }
                ),
            )

    cuerpo = {
        "apply": {"revalidaciones_economicas": ({"decision_id": 7, "resultado": "califica"},)}
    }
    cycle_apply._mezcla_evidencias_persistidas(_ConnFalso(), 1, cuerpo)

    entradas = cuerpo["apply"]["revalidaciones_economicas"]
    assert [e["decision_id"] for e in entradas] == [7, 8]


# ---------------------------------------------------------------------------
# 11. Regresiones CodeRabbit (ronda ready): perdedor no libera lock ajeno;
#     congelado EFECTIVO de floor/ceiling
# ---------------------------------------------------------------------------


@pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)
def test_claim_perdido_no_libera_lock_ajeno_con_mismo_owner():
    """Hallazgo CodeRabbit (major): el finally liberaba el lock aunque el
    claim se hubiera PERDIDO -- con owners IGUALES entre procesos (owner fijo
    de config, o hostname:pid repetido en contenedores del mismo host) el
    perdedor borraba el lock del ganador y dos ciclos quedaban escribiendo en
    paralelo. Quien nunca gano el claim NO libera nada."""
    with _db_temporal("orbit_ciclo_mismo_owner") as (conn, conectar):
        _siembra_maestra(conn)
        ocupante = conectar()  # otro proceso que YA tiene el lock, mismo owner
        ocupante.execute(
            "INSERT INTO ads_optimizer_lock (job_key, owner) VALUES (%s, %s)",
            (JOB_KEY, "gemelo"),
        )
        try:
            with pytest.raises(ciclo.CicloOcupado):
                ciclo.corre_ciclo(
                    conn,
                    platform="amazon_us",
                    owner="gemelo",
                    decided_at=DECIDED_AT,
                    heartbeat_cada=1,
                )
            fila = conn.execute(
                "SELECT owner FROM ads_optimizer_lock WHERE job_key = %s", (JOB_KEY,)
            ).fetchone()
            assert fila is not None, "el perdedor NO borra el lock del ocupante"
            assert fila[0] == "gemelo"
        finally:
            ocupante.close()


def test_goal_json_congela_floor_ceiling_efectivos():
    """Hallazgo CodeRabbit (major): el congelado llevaba bid_floor/ceiling
    CRUDOS del goal, pero decide_bid consume los EFECTIVOS
    (resuelve_floor_ceiling). Un goal construido a mano con None debe
    congelar los defaults DE SU MONEDA (preflight 1.2: USD -> 0.10/2.50;
    la moneda viaja EXPLICITA desde el llamador, PLATAFORMAS_MONEDA) --
    exactamente lo que el motor uso; el valor crudo None romperia
    reproduce() con Decimal(None)."""
    from app.optimizer import goals as g

    goal = g.Goal(
        scope="platform",
        ad_entity_id=None,
        platform="amazon_us",
        target_acos_pct=Decimal("25"),
        bid_floor=None,
        bid_ceiling=None,
        bid_currency="USD",
        harvest_campaign_id=None,
        harvest_ad_group_id=None,
        harvest_default_bid=None,
        enabled=True,
        mode="shadow",
    )
    congelado = cycle_serializacion._goal_json(goal, "USD")
    assert congelado["bid_floor"] == "0.10"
    assert congelado["bid_ceiling"] == "2.50"


def test_goal_json_congela_defaults_mxn_1_y_45():
    """Espejo MXN del hallazgo CodeRabbit (grok, cross-review 1.2 r2): la
    moneda que motivo el cambio era MXN y no tenia freeze golden. Un goal
    MXN construido a mano con None congela 1.00/45.00 (DEFAULTS_POR_MONEDA),
    JAMAS 0.10/2.50 -- un goal MXN nacido con techo 2.50 es exactamente el
    bug del spot-check 4.4 (144/233 keywords sobre el techo)."""
    from app.optimizer import goals as g

    goal = g.Goal(
        scope="platform",
        ad_entity_id=None,
        platform="amazon_mx",
        target_acos_pct=Decimal("25"),
        bid_floor=None,
        bid_ceiling=None,
        bid_currency="MXN",
        harvest_campaign_id="9002",
        harvest_ad_group_id="9102",
        harvest_default_bid=Decimal("2.50"),
        enabled=True,
        mode="shadow",
    )
    congelado = cycle_serializacion._goal_json(goal, "MXN")
    assert congelado["bid_floor"] == "1.00"
    assert congelado["bid_ceiling"] == "45.00"


# ---------------------------------------------------------------------------
# 12. CORTES 01 (1.2): sello bitemporal de la evidencia + replay del corte
# ---------------------------------------------------------------------------


@pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)
def test_bitemporal_evidencia_reciente_entra_al_max_del_data_observed_at():
    """Una correccion (observacion NUEVA append-only) de una hoja del grupo
    con observed_at MAS RECIENTE que el dato directo del termino pero <
    decided_at: entra al max -- data_observed_at del negative es el
    observed_at_max de la EVIDENCIA, no el del termino (sello bitemporal
    ronda 1 codex). La obs nueva replica los valores de la que colapsa: las
    sumas del grupo y el umbral quedan intactos."""
    with _db_temporal("orbit_ciclo_bi1") as (conn, _c):
        ids = _siembra_maestra(conn)
        run_id = conn.execute("SELECT id FROM ingest_run LIMIT 1").fetchone()[0]
        reciente = dt.datetime(2026, 8, 20, 1, tzinfo=dt.UTC)
        _metrica(  # colapsa a esta (observed_at mayor): suma identica
            conn,
            run_id,
            ids["kw_pause"],
            FIN_CORTES,
            reciente,
            cost="1.50",
            ad_revenue="1.00",
            clicks=4,  # 08-12 es fecha IMPAR de _siembra_kw_pause -> clicks 4
            orders=0,
        )
        res = _corre(conn)
        assert res.status == "done"
        neg = conn.execute(
            "SELECT data_observed_at, inputs FROM decision"
            " WHERE cycle_id = %s AND kind = 'negative'",
            (res.cycle_id,),
        ).fetchone()
        assert neg is not None
        # el dato directo del termino es _obs(07-12); la evidencia trae 08-20:
        # gana la evidencia y decided_at (08-22) no clampea nada
        assert neg[0] == reciente
        assert neg[1]["corte"]["evidencia"]["observed_at_max"] == reciente.isoformat()


@pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)
def test_bitemporal_clamp_observed_at_futuro_a_decided_at():
    """El borde sellado (ronda 2 qwen): un observed_at POSTERIOR a
    decided_at (backfill/skew; la convencion _obs() del repo no lo produce,
    se siembra EXPLICITO) debe CLAMPEARSE a decided_at. Sin el clamp, el
    CHECK decision_dato_no_del_futuro viola y UNA fila aborta el
    executemany de TX3 -- el ciclo ENTERO de la plataforma muere (regla 9:
    el test demuestra que el ciclo sobrevive y data_observed_at == decided_at
    exacto)."""
    with _db_temporal("orbit_ciclo_bi2") as (conn, _c):
        ids = _siembra_maestra(conn)
        run_id = conn.execute("SELECT id FROM ingest_run LIMIT 1").fetchone()[0]
        futuro = dt.datetime(2026, 8, 24, 1, tzinfo=dt.UTC)  # > DECIDED_AT (08-22)
        # La obs futura se siembra en una HOJA NUEVA sin ad_entity_state:
        # aporta a la EVIDENCIA del grupo pero NO decide (estado_no_enabled),
        # asi el test aisla el sello de 1.2 (negative) del camino bid/pause,
        # cuyo data_observed_at es preexistente y su clamp llega en 1.3.
        # Valores neutros (clicks 0 / orders 0 / cost 0.00): elegibilidad,
        # expected y umbral del grupo quedan intactos.
        kw_solo_evidencia = _entidad(
            conn,
            "amazon_us",
            "keyword",
            "9299",
            parent=ids["ag"],
            match_type="EXACT",
            keyword_text="hoja solo evidencia",
        )
        _metrica(
            conn,
            run_id,
            kw_solo_evidencia,
            FIN_CORTES,
            futuro,
            cost="0.00",
            ad_revenue="0.00",
            clicks=0,
            orders=0,
        )
        res = _corre(conn)  # sin clamp: CheckViolation aborta TX3 aqui
        assert res.status == "done"
        assert res.decisions_count == 2  # sin politica no hay bid ni pause
        neg = conn.execute(
            "SELECT data_observed_at FROM decision WHERE cycle_id = %s AND kind = 'negative'",
            (res.cycle_id,),
        ).fetchone()
        assert neg[0] == DECIDED_AT  # LEAST(decided_at, futuro) = decided_at


def _inputs_negative(
    clicks_termino: int,
    *,
    corte: dict | None,
    cost: str = "9.0000",
    platform: str = "amazon_us",
    moneda: str = "USD",
) -> dict:
    """Fixture de inputs congelados de una decision negative (motor hygiene)
    con clicks del termino entre el legacy 20 y el umbral adaptativo: SOLO
    la clave `corte` decide si replayea a negative o a no-op. `cost`,
    `platform` y `moneda` se parametrizan desde 1.4 (el piso de cost es por
    plataforma y su replay discrimina el borde en la moneda correcta)."""
    inputs = {
        "motor": "hygiene",
        "platform": platform,
        "ventana_terminos": {
            "window_start": "2026-06-19",
            "window_end": "2026-07-18",
            "fechas": 9,
        },
        "termino": {
            "search_term": "tortugas ninja calzas",
            "cost": cost,
            "ad_revenue": "1.0000",
            "clicks": clicks_termino,
            "orders": 0,
            "fechas_distintas": 3,
            "moneda": moneda,
            "observed_at_max": "2026-07-12T01:00:00+00:00",
        },
        "goal": {"harvest": None},
        "target_acos_pct_usado": "25.00",
        "motivo": "negative_umbral",
        "modo": "shadow",
    }
    if corte is not None:
        inputs["corte"] = corte
    return inputs


def test_replay_hygiene_lee_inputs_corte_congelado():
    """reproduce() LEE inputs.corte.umbral_clicks_usado, JAMAS recalcula
    evidencia (spec): termino con 25 clicks y umbral congelado 26 -> NO
    negative. Una implementacion que ignorara la clave y usara el legacy 20
    dejaria pasar el corte en el replay (regla 9: 25 >= 20 dispararia)."""
    inputs = _inputs_negative(
        25,
        corte={
            "umbral_clicks_usado": 26,
            "elegible": True,
            "expected_clicks": None,
            "evidencia": None,
        },
    )
    assert ciclo.reproduce(inputs) == (None, None, None)  # sin_umbral_negative


def test_replay_hygiene_legacy_sin_inputs_corte_usa_20():
    """Fila HISTORICA sin inputs.corte (previa a CORTES 01): replay con el
    legacy 20 -> termino de 25 clicks SI dispara negative. Compatibilidad
    sellada: el replay de la historia previa no cambia."""
    inputs = _inputs_negative(25, corte=None)
    assert ciclo.reproduce(inputs) == ("negative", None, None)


def test_replay_hygiene_lee_piso_cost_usado_congelado():
    """CORTES 01 1.4: reproduce() LEE inputs.corte.piso_cost_usado, JAMAS
    recalcula el AOV (el snapshot de la evidencia ya no existe): termino con
    clicks 25 (>= umbral congelado 20) y cost 15 (< piso 19.40 pero >=
    legacy 8) -> NO negative. Una implementacion que ignorara el congelado
    aplicaria el legacy 8 y dispararia el corte en el replay (regla 9)."""
    inputs = _inputs_negative(
        25,
        corte={
            "umbral_clicks_usado": 20,
            "elegible": True,
            "expected_clicks": None,
            "evidencia": None,
            "piso_cost_usado": "19.40",
            "aov": "19.4",
        },
        cost="15.0000",
    )
    assert ciclo.reproduce(inputs) == (None, None, None)  # sin_umbral_negative


def test_replay_hygiene_corte_sin_piso_usa_legacy_8():
    """Transicion 1.2/1.3: fila CON inputs.corte PERO sin piso_cost_usado
    (congelada antes de 1.4) -> replay con el legacy 8 (cost 15 >= 8
    dispara). El replay de la historia congelada no cambia."""
    inputs = _inputs_negative(
        25,
        corte={
            "umbral_clicks_usado": 20,
            "elegible": True,
            "expected_clicks": None,
            "evidencia": None,
        },
        cost="15.0000",
    )
    assert ciclo.reproduce(inputs) == ("negative", None, None)


def test_replay_hygiene_legacy_mx_130_exacto():
    """Espejo MX del compat legacy: corte sin piso_cost_usado en amazon_mx,
    termino MXN con clicks sobre el umbral congelado 20 -> cost justo 130.00
    dispara negative (>= inclusivo) y 129.00 no. Sin el default por
    plataforma, un replay MX usaria el 8 USD y dispararia TODO."""
    corte_mx = {
        "umbral_clicks_usado": 20,
        "elegible": True,
        "expected_clicks": None,
        "evidencia": None,
    }
    for cost, esperado in (
        ("130.0000", ("negative", None, None)),
        ("129.0000", (None, None, None)),
    ):
        inputs = _inputs_negative(25, corte=corte_mx, cost=cost, platform="amazon_mx", moneda="MXN")
        assert ciclo.reproduce(inputs) == esperado


# ---------------------------------------------------------------------------
# 13. CORTES 01 (1.3): PAUSE adaptativo -- golden bid-que-bloqueo-pause,
#     piso cableado, camino unico, replay legacy y clamp del motor de bids
# ---------------------------------------------------------------------------


@pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)
def test_piso_pause_100_en_el_freeze_del_ciclo():
    """Piso pause CABLEADO (DoD 1.3, piso CORTES 03): el grupo maestro es
    elegible con expected 14.5555... -> bruto ceil(21.83) = 22 < legacy 100.
    El umbral FINAL que el freeze congela en la decision pause es el PISO
    100 -- una implementacion sin el max() congelaria 22 y este test
    reventaria (la funcion pura ya vive en test_optimizer_cortes; esto
    testea el cableado por el ciclo)."""
    with _db_temporal("orbit_ciclo_piso") as (conn, _c):
        _siembra_maestra(conn, settings={"ads_bid_politica_amazon_us": "niveles_v3"})
        res = _corre(conn)
        assert res.status == "done"
        fila = conn.execute(
            "SELECT inputs FROM decision WHERE cycle_id = %s AND kind = 'pause'",
            (res.cycle_id,),
        ).fetchone()
        corte = fila[0]["corte"]
        assert corte["umbral_clicks_usado"] == 100  # el piso gano al bruto 22
        assert corte["elegible"] is True
        assert corte["expected_clicks"] == "14.55555555555555555555555556"
        # CORTES 03 (cierre replay): el freeze lleva el piso de costo usado
        assert corte["cost_min_usado"] == "40"


def _inputs_pause_legacy(
    clicks: int = 30, cost: str = "15.0000", corte: dict | None = None
) -> dict:
    """Fixture de inputs congelados de una pause HISTORICA (pre-CORTES 01,
    sin la clave corte): la fila clasica de 30 clicks / 15.00 USD y su
    ESPEJO de la pause real de produccion (119 clicks / 45.80 USD). Sin la
    clave, el replay rejuega con la HISTORIA congelada de su era (decision
    del lead 2026-08-28: 25 clicks / 12 USD, constantes REPLAY_*; jamas el
    vigente 100/40). Con `corte`, simula una fila CON freeze (era CORTES 01);
    `cost_min_usado` solo existe en freezes desde CORTES 03."""
    inputs = {
        "motor": "bid",
        "platform": "amazon_us",
        "ventanas": {
            "bids": None,
            "cortes": {
                "window_start": "2026-07-14",
                "window_end": "2026-08-12",
                "fechas": 30,
                "cost": cost,
                "ad_revenue": "30.0000",
                "revenue_same_sku": None,
                "clicks": clicks,
                "orders": 0,
                "moneda": "USD",
                "observed_at_max": "2026-08-12T01:00:00+00:00",
            },
        },
        "goal": {"bid_floor": "0.4000", "bid_ceiling": "2.5000", "harvest": None},
        "target_acos_pct_usado": "25.00",
        "bid_actual": "1.0000",
        "bid_moneda": "USD",
        "factor": None,
        "motivo": "pause_umbral",
        "modo": "shadow",
    }
    if corte is not None:
        inputs["corte"] = corte
    return inputs


def test_replay_legacy_pause_sin_inputs_corte_usa_historicos():
    """Fila de pause HISTORICA sin inputs.corte -> replay con la HISTORIA
    congelada de su era (decision del lead 2026-08-28: replay fiel por
    construccion; REPLAY_PAUSE_CLICKS_PRE_CORTES01=25 +
    REPLAY_PAUSE_COST_PRE_CORTES03=12 USD; JAMAS el vigente 100/40). DOS
    casos:
    (1) la fila clasica de 30 clicks / 15.00 USD REPRODUCE (30 >= 25 y
        15.00 >= 12) -- contra el default vigente 100/40 daba no-op (rojo
        del TDD); era una de las 27 pre-CORTES-01 que el piso vivo dejaba
        mudas.
    (2) la fila espejo de la real (119 clicks / 45.80 USD) -> PAUSE
        (119 >= 25 y 45.80 >= 12; VERDE TAMBIEN EN ROJO: con el default
        vigente 100/40 ya reproducia -- su fidelidad era coincidencia de
        datos, ahora es contrato)."""
    assert ciclo.reproduce(_inputs_pause_legacy()) == ("pause", None, None)
    espejo_real = _inputs_pause_legacy(clicks=119, cost="45.8000")
    assert ciclo.reproduce(espejo_real) == ("pause", None, None)


def test_replay_bid_kind_congelada_depende_del_piso_costo():
    """Guarda del hueco que vio grok (cross-review ronda del lead): no habia
    replay de una decision kind=BID cuya existencia dependa de la puerta de
    costo del pause -- si _pendiente_bid dejara de congelar cost_min_usado
    (o _replay_bid de leerlo), una fila viva CORTES 03 con clicks sobre el
    umbral y costo ENTRE el historico (12) y el vigente (40) rejugaria como
    pause y la suite seguiria verde. Espejo: freeze {umbral 100,
    cost_min "40"}, entidad 120 clicks / 25.21 USD / 0 ordenes (pause
    bloqueado SOLO por el piso congelado) y banda -25% en bids (36/100,
    orders 5). Si el replay usara el historico 12, rejugaria pause y la
    primera asercion reventaria."""
    inputs_bid = {
        "motor": "bid",
        "platform": "amazon_us",
        "ventanas": {
            "bids": {
                "window_start": "2026-07-18",
                "window_end": "2026-08-16",
                "fechas": 30,
                "cost": "36.0000",
                "ad_revenue": "100.0000",
                "revenue_same_sku": None,
                "clicks": 50,
                "orders": 5,
                "moneda": "USD",
                "observed_at_max": "2026-08-20T06:00:00+00:00",
            },
            "cortes": {
                "window_start": "2026-07-19",
                "window_end": "2026-08-17",
                "fechas": 30,
                "cost": "25.2100",
                "ad_revenue": "0.0000",
                "revenue_same_sku": None,
                "clicks": 120,
                "orders": 0,
                "moneda": "USD",
                "observed_at_max": "2026-08-25T08:06:11.871936+00:00",
            },
        },
        "goal": {"bid_floor": "0.4000", "bid_ceiling": "2.5000", "harvest": None},
        "target_acos_pct_usado": "25.00",
        "bid_actual": "1.0000",
        "bid_moneda": "USD",
        "factor": None,
        "motivo": "banda_menos_25",
        "modo": "shadow",
        "corte": {"umbral_clicks_usado": 100, "cost_min_usado": "40", "elegible": False},
    }
    assert ciclo.reproduce(inputs_bid) == ("bid", Decimal("0.75"), "USD")


def test_replay_pause_lee_el_umbral_congelado_jamas_el_default():
    """Guarda PURA del hallazgo grok (cross-review CORTES 03): el replay DEBE
    consumir inputs.corte.umbral_clicks_usado, jamas caer al default. Mismos
    agregados (120 clicks / 45 USD / 0 ordenes), dos filas: CON freeze 150
    (grupo elegible con bruto 150) NO pausa (120 < 150); SIN freeze los
    historicos REPLAY_* SI pausan (120 >= 25 y 45 >= 12). Si _replay_bid dejara de
    leer el congelado, ambas filas dan pause y la primera asercion
    reventaria. Es la discriminacion que el golden bid-que-bloqueo perdio con
    los umbrales 100/40 (su geometria de 30 clicks es bloqueada en toda era)."""
    con_freeze = _inputs_pause_legacy(
        clicks=120, cost="45.0000", corte={"umbral_clicks_usado": 150, "elegible": True}
    )
    assert ciclo.reproduce(con_freeze) == (None, None, None)
    sin_freeze = _inputs_pause_legacy(clicks=120, cost="45.0000")
    assert ciclo.reproduce(sin_freeze) == ("pause", None, None)


def test_replay_pause_congelada_cortes01_reproduce_con_piso_historico():
    """Misma geometria del hallazgo codex (cross-review CORTES 03), bajo el
    contrato NUEVO (decision del lead 2026-08-28: replay fiel por
    construccion): una pause CON inputs.corte de la era CORTES 01 (umbral de
    clicks congelado 50, SIN cost_min_usado -- la clave nace en CORTES 03)
    cuyo costo queda ENTRE el piso historico y el vigente -- 72 clicks /
    25.21 USD: la fila 30 del spot-check 4.4 (decision 774 y sus
    re-decisiones 423/541/659) -- REPRODUCE: 72 >= 50 congelado y
    25.21 >= 12 (REPLAY_PAUSE_COST_PRE_CORTES03, la historia de su era; el
    piso vigente 40 JAMAS entra al replay). Antes del cierre el piso VIVO
    mataba el pause y el replay daba (None, None, None)."""
    congelada = _inputs_pause_legacy(
        clicks=72,
        cost="25.2100",
        corte={"umbral_clicks_usado": 50, "elegible": False},
    )
    assert ciclo.reproduce(congelada) == ("pause", None, None)


def test_replay_fiel_por_construccion_ignora_el_vigente(monkeypatch):
    """FIDELIDAD POR CONSTRUCCION (decision del lead 2026-08-28): el replay
    de una fila CON `cost_min_usado` congelado manda sobre el piso VIVO. Con
    PAUSE_COST_MIN envenenado a 999, la fila 72 clicks / 45.00 USD con
    freeze {umbral_clicks_usado: 50, cost_min_usado: "40"} sigue pausando
    (45 >= 40 congelado); si _replay_bid dejara de leer el congelado, el
    999 vivo mataria el pause y la asercion reventaria. DESVIACION del pin
    literal de la task declarada: la task pidio esta fila con cost 25.21,
    pero 25.21 < 40 NO pausaria ni con el congelado (el test seria
    indistinguible: congelado y vivo dan el mismo no-op); el escenario
    historico real es una fila pausada BAJO el piso 40 de CORTES 03 cuyo
    vigente cambia despues."""
    monkeypatch.setitem(bid_mod.PAUSE_COST_MIN, "amazon_us", Decimal("999"))
    congelada = _inputs_pause_legacy(
        clicks=72,
        cost="45.0000",
        corte={"umbral_clicks_usado": 50, "cost_min_usado": "40"},
    )
    assert ciclo.reproduce(congelada) == ("pause", None, None)


def test_constantes_historicas_de_replay_son_inmutables():
    """Las constantes REPLAY_* son HISTORIA CONGELADA (decision del lead
    2026-08-28): solo las consume el replay de filas sin la clave, JAMAS el
    camino vivo. Cambiarlas ("actualizarlas" a la era nueva) rompe la
    auditoria de las 34 pauses historicas medidas fieles -- si alguien las
    toca, este test revienta. PAUSE_COST_MIN se pinea para detectar un
    cambio accidental del VIGENTE (su cambio legitimo exige re-medir el
    replay y actualizar este pin con evidencia)."""
    from app.optimizer import eras

    assert eras.REPLAY_PAUSE_CLICKS_PRE_CORTES01 == 25
    assert {
        "amazon_us": Decimal("12"),
        "amazon_mx": Decimal("200"),
    } == eras.REPLAY_PAUSE_COST_PRE_CORTES03
    assert {
        "amazon_us": Decimal("40"),
        "amazon_mx": Decimal("500"),
    } == bid_mod.PAUSE_COST_MIN


def test_replay_decision_774_real_reproduce_pause():
    """Replay con los inputs REALES congelados de la decision 774 (la fila 30
    del spot-check que motivo CORTES 03; extraidos por SELECT read-only
    2026-08-28 y espejados aqui), bajo el contrato NUEVO (decision del lead
    2026-08-28: replay fiel por construccion): 72 >= 50 (freeze de clicks) y
    25.21 >= 12 (la fila NO tiene cost_min_usado -> el piso historico de su
    era, REPLAY_PAUSE_COST_PRE_CORTES03) -> PAUSE, la decision persistida.
    Antes del cierre el piso VIVO 40 mataba el pause y el replay CAIA A LA
    BANDA -12% (bids: cost 25.21, ad_revenue 0, orders 0 -> baja sin minimo
    de ordenes; bid 0.25 x 0.88 = 0.22): un auditor veia un BID donde la
    decision persistida es PAUSE."""
    inputs_774 = _inputs_774()
    assert ciclo.reproduce(inputs_774) == ("pause", None, None)


def _inputs_774() -> dict:
    """Inputs REALES congelados de la decision 774 (era bandas_v1, sin
    inputs.politica): 72 >= 50 (freeze de clicks) y 25.21 >= 12 (sin
    cost_min_usado -> piso historico REPLAY_PAUSE_COST_PRE_CORTES03)."""
    return {
        "goal": {
            "scope": "platform",
            "harvest": None,
            "bid_floor": "0.1000",
            "bid_ceiling": "2.5000",
            "target_acos_pct": None,
        },
        "modo": "shadow",
        "corte": {
            "elegible": False,
            "evidencia": {
                "clicks": 283,
                "fechas": 52,
                "orders": 1,
                "ventana_desde": "2026-05-30",
                "ventana_hasta": "2026-08-18",
                "observed_at_max": "2026-08-25T08:06:11.871936+00:00",
            },
            "expected_clicks": None,
            "umbral_clicks_usado": 50,
        },
        "motor": "bid",
        "factor": None,
        "motivo": "pause_umbral",
        "platform": "amazon_us",
        "ventanas": {
            "bids": {
                "cost": "25.2100",
                "clicks": 72,
                "fechas": 30,
                "moneda": "USD",
                "orders": 0,
                "ad_revenue": "0.0000",
                "window_end": "2026-08-17",
                "window_start": "2026-07-19",
                "observed_at_max": "2026-08-25T08:06:11.871936+00:00",
                "revenue_same_sku": "0.0000",
            },
            "cortes": {
                "cost": "25.2100",
                "clicks": 72,
                "fechas": 30,
                "moneda": "USD",
                "orders": 0,
                "ad_revenue": "0.0000",
                "window_end": "2026-08-17",
                "window_start": "2026-07-19",
                "observed_at_max": "2026-08-25T08:06:11.871936+00:00",
                "revenue_same_sku": "0.0000",
            },
        },
        "target_acos_pct_usado": "25.00",
        "bid_actual": "0.2500",
        "bid_moneda": "USD",
    }


@pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)
def test_camino_unico_negative_y_pause_por_la_misma_umbral_corte(monkeypatch):
    """Regla 9 (camino UNICO): negative y pause resuelven por LA MISMA
    cortes.umbral_corte con la MISMA evidencia del grupo. Un espia cuenta
    las llamadas del ciclo: si un camino reimplementara el calculo (o
    divergiera a otra funcion), su regla dejaria de aparecer aqui y el test
    reventaria. El grupo maestro resuelve 'negative' (via _procesa_grupo)
    y 'pause' (via _procesa_decisora) con la evidencia del MISMO ag."""
    with _db_temporal("orbit_ciclo_unico") as (conn, _c):
        ids = _siembra_maestra(conn, settings={"ads_bid_politica_amazon_us": "niveles_v3"})
        llamadas: list[tuple[str, int | None]] = []
        real = cortes.umbral_corte

        def espia(evidencia, regla, *, mult_baja=None):
            llamadas.append((regla, evidencia.ad_group_id if evidencia is not None else None))
            return real(evidencia, regla, mult_baja=mult_baja)

        monkeypatch.setattr(cortes, "umbral_corte", espia)
        res = _corre(conn)
        monkeypatch.undo()
        assert res.status == "done"
        reglas = {regla for regla, _ in llamadas}
        assert {"negative", "pause"} <= reglas
        # misma evidencia (mismo grupo) alimenta ambas reglas
        por_regla: dict[str, set[int | None]] = {}
        for regla, gid in llamadas:
            por_regla.setdefault(regla, set()).add(gid)
        assert ids["ag"] in por_regla["negative"]
        assert ids["ag"] in por_regla["pause"]
        # CARDINALIDAD (ajuste TEMPORADA 01 D): el umbral de pause se resuelve
        # POR HOJA con su multiplicador de temporada (el x2 es por fase_hoja,
        # no por grupo), asi que el fixture con DOS hojas del mismo grupo da
        # DOS llamadas — una por hoja. Lo sellado es el CAMINO UNICO (la misma
        # cortes.umbral_corte con la misma evidencia del grupo), que el set de
        # reglas de arriba fija.
        llamadas_pause_ag = [1 for regla, gid in llamadas if regla == "pause" and gid == ids["ag"]]
        assert sum(llamadas_pause_ag) == 2


@pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)
def test_bitemporal_pause_clamp_observed_at_futuro_a_decided_at():
    """Cierra el hallazgo residual de 1.2: el camino bid/pause PREEXISTENTE
    era vulnerable al CHECK decision_dato_no_del_futuro (un observed_at
    futuro en la ventana de una entidad que decide PAUSE abortaba el
    executemany de TX3; con el codigo de 1.2 este test reventaba con
    CheckViolation). Con el sello bitemporal de 1.3 en TODA decision del
    motor de bids, el LEAST(decided_at, ...) clampea y el ciclo sobrevive."""
    with _db_temporal("orbit_ciclo_bip") as (conn, _c):
        ids = _siembra_maestra(conn, settings={"ads_bid_politica_amazon_us": "niveles_v3"})
        run_id = conn.execute("SELECT id FROM ingest_run LIMIT 1").fetchone()[0]
        futuro = dt.datetime(2026, 8, 24, 1, tzinfo=dt.UTC)  # > DECIDED_AT (08-22)
        # obs futura en la ventana de CORTES de kw_pause: SU pause decide, y
        # tanto el obs directo (cortes) como la evidencia traen el futuro
        _metrica(
            conn,
            run_id,
            ids["kw_pause"],
            FIN_CORTES,
            futuro,
            cost="1.50",
            ad_revenue="1.00",
            clicks=4,  # 08-12 es fecha IMPAR de _siembra_kw_pause -> clicks 4
            orders=0,
        )
        res = _corre(conn)  # con codigo 1.2: CheckViolation aborta TX3 aqui
        assert res.status == "done"
        assert res.decisions_count == 3
        pause = conn.execute(
            "SELECT data_observed_at FROM decision WHERE cycle_id = %s AND kind = 'pause'",
            (res.cycle_id,),
        ).fetchone()
        assert pause[0] == DECIDED_AT  # LEAST(decided_at, futuro)


@pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)
def test_gate_campana_y_grupo_no_enabled():
    """CAMPANA ACTIVA 01 (regla 9): una hoja ENABLED dentro de una campaña
    PAUSED, de una campaña SIN state o de un ad group PAUSED NO decide, y los
    terminos del ad group de una campaña pausada tampoco. Antes del fix el
    ciclo decidia (y en live APLICABA) bids en campañas pausadas: ciclos 33/34
    del 2026-09-02, 12 decisiones y 2 aplicadas (1989 y 2104)."""
    with _db_temporal("orbit_ciclo_campana") as (conn, _c):
        ids = _siembra_maestra(conn)  # campaña 9001 ENABLED: sigue decidiendo igual
        run_id = conn.execute("SELECT id FROM ingest_run LIMIT 1").fetchone()[0]
        synced = DECIDED_AT - dt.timedelta(hours=4)

        # P: campaña PAUSED, ad group y keyword ENABLED (el caso real del 2026-09-02)
        camp_p = _entidad(conn, "amazon_us", "campaign", "9701")
        ag_p = _entidad(conn, "amazon_us", "ad_group", "9711", parent=camp_p)
        kw_p = _entidad(
            conn, "amazon_us", "keyword", "9721", parent=ag_p, match_type="EXACT", keyword_text="p"
        )
        _estado(conn, camp_p, synced_at=synced, status="PAUSED")
        _estado(conn, ag_p, synced_at=synced)
        _estado(conn, kw_p, synced_at=synced, current_bid=Decimal("1.00"), bid_currency="USD")
        _siembra_kw_bid(conn, run_id, kw_p)
        _siembra_terminos(conn, run_id, ag_p)

        # G: campaña ENABLED, ad group PAUSED, keyword ENABLED
        camp_g = _entidad(conn, "amazon_us", "campaign", "9702")
        ag_g = _entidad(conn, "amazon_us", "ad_group", "9712", parent=camp_g)
        kw_g = _entidad(
            conn, "amazon_us", "keyword", "9722", parent=ag_g, match_type="EXACT", keyword_text="g"
        )
        _estado(conn, camp_g, synced_at=synced)
        _estado(conn, ag_g, synced_at=synced, status="PAUSED")
        _estado(conn, kw_g, synced_at=synced, current_bid=Decimal("1.00"), bid_currency="USD")
        _siembra_kw_bid(conn, run_id, kw_g)

        # N: campaña SIN fila de state (regla 3: ausencia = fuera), resto ENABLED
        camp_n = _entidad(conn, "amazon_us", "campaign", "9703")
        ag_n = _entidad(conn, "amazon_us", "ad_group", "9713", parent=camp_n)
        kw_n = _entidad(
            conn, "amazon_us", "keyword", "9723", parent=ag_n, match_type="EXACT", keyword_text="n"
        )
        _estado(conn, ag_n, synced_at=synced)
        _estado(conn, kw_n, synced_at=synced, current_bid=Decimal("1.00"), bid_currency="USD")
        _siembra_kw_bid(conn, run_id, kw_n)

        n_terminos_p = len(w.terminos_cortes(conn, ag_p, DECIDED_AT).terminos)
        assert n_terminos_p > 0  # la siembra de terminos del grupo pausado es real

        res = _corre(conn)
        assert res.status == "done"
        skips = json.loads(res.notes)["skips"]
        assert skips["entidad"]["campana_no_enabled"] == 2  # kw_p y kw_n
        assert skips["entidad"]["grupo_no_enabled"] == 1  # kw_g
        assert skips["termino"]["campana_no_enabled"] == n_terminos_p
        con_decision = {
            r[0]
            for r in conn.execute(
                "SELECT ad_entity_id FROM decision WHERE cycle_id = %s", (res.cycle_id,)
            )
        }
        # ninguna hoja gateada decide; el grupo de la campaña pausada tampoco
        assert con_decision.isdisjoint({kw_p, kw_g, kw_n, ag_p})
        # ARREGLOS 05 J: sin politica la hoja no muta; ni el bid ni la pausa
        # de la era bandas deciden ya.
        assert con_decision.isdisjoint({ids["kw_pause"], ids["kw_bid"]})


# ---------------------------------------------------------------------------
# BIDS 01 1.2: guarda entidad_inerte (hoja sin impresiones en 14d no decide)
# ---------------------------------------------------------------------------


@pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)
def test_ciclo_hoja_sin_impresiones_recientes_es_skip_entidad_inerte():
    """BIDS 01 (D3): hoja con metricas en ventana (el codigo viejo le
    decidia un bid -12%) pero sin impresiones en 14d desde el watermark ->
    skip entidad_inerte ANTES de decidir; la hoja gemela CON impresiones
    recientes sigue decidiendo. Grupo y campana nuevos para no mover la
    evidencia 131/9/30 de la maestra (el ancla max 08-19 la pone ella)."""
    with _db_temporal("orbit_ciclo_inerte") as (conn, _c):
        _siembra_maestra(conn)
        run_id = _run(conn)
        camp = _entidad(conn, "amazon_us", "campaign", "9401")
        ag = _entidad(conn, "amazon_us", "ad_group", "9402", parent=camp)
        inerte = _entidad(
            conn,
            "amazon_us",
            "keyword",
            "9403",
            parent=ag,
            match_type="EXACT",
            keyword_text="kw inerte",
        )
        viva = _entidad(
            conn,
            "amazon_us",
            "keyword",
            "9404",
            parent=ag,
            match_type="EXACT",
            keyword_text="kw viva",
        )
        synced = DECIDED_AT - dt.timedelta(hours=4)
        _estado(conn, camp, synced_at=synced)
        _estado(conn, ag, synced_at=synced)
        _estado(conn, inerte, synced_at=synced, current_bid=Decimal("1.00"), bid_currency="USD")
        _estado(conn, viva, synced_at=synced, current_bid=Decimal("1.00"), bid_currency="USD")
        # Inerte: 10 fechas 07-20..07-29 (en BIDS 07-18..08-16 y en CORTES
        # 07-14..08-12), clicks 50 y cost 50.00, impressions NULL. El codigo
        # viejo decide bid -12%; el nuevo la salta sin gastar consultas.
        for fecha in _rango(dt.date(2026, 7, 20), dt.date(2026, 7, 29)):
            _metrica(
                conn,
                run_id,
                inerte,
                fecha,
                _obs(fecha),
                cost="5.00",
                ad_revenue="0.00",
                clicks=5,
                orders=0,
            )
        # Viva: lo mismo 08-06..08-15 pero CON impresiones (decide en los
        # dos mundos).
        for fecha in _rango(dt.date(2026, 8, 6), dt.date(2026, 8, 15)):
            _metrica(
                conn,
                run_id,
                viva,
                fecha,
                _obs(fecha),
                cost="5.00",
                ad_revenue="0.00",
                clicks=5,
                orders=0,
                impressions=100,
            )

        res = _corre(conn)
        assert res.status == "done"
        # 2 selladas de la maestra (negative + harvest: sin politica no hay
        # bid ni pause); la inerte es skip y la viva cae politica_apagada
        assert res.decisions_count == 2
        skips = json.loads(res.notes)["skips"]
        assert skips["entidad"]["entidad_inerte"] == 1
        assert skips["entidad"]["politica_apagada"] == 3
        filas = _decisions_de(conn, res.cycle_id)
        por = {(f[0], f[1], f[2]) for f in filas}
        assert (inerte, "bid", None) not in por
        assert (inerte, "pause", None) not in por
        assert (viva, "bid", None) not in por


# ---------------------------------------------------------------------------
# BIDS 01 1.1: regla A' de punta a punta (congela expected y replayea fiel)
# ---------------------------------------------------------------------------


def _inputs_pre_bids() -> dict:
    """Fila pre-BIDS (regla 4.4): cero ventas sobre umbrales con
    inputs.corte.expected_clicks NO NULO (congelado desde CORTES 01) pero
    SIN la clave del marcador (los ciclos viejos no la escribian). El
    replay debe devolver lo persistido (-12%), jamas -25%."""
    return {
        "motor": "bid",
        "platform": "amazon_us",
        "target_acos_pct_usado": "25.00",
        "bid_actual": "1.0000",
        "bid_moneda": "USD",
        "goal": {"bid_floor": "0.4000", "bid_ceiling": "2.5000"},
        "ventanas": {
            "bids": {
                "window_start": "2026-07-18",
                "window_end": "2026-08-16",
                "fechas": 30,
                "moneda": "USD",
                "cost": "45.0000",
                "ad_revenue": "0.0000",
                "revenue_same_sku": None,
                "clicks": 120,
                "orders": 0,
                "observed_at_max": "2026-08-20T06:00:00+00:00",
            },
            "cortes": {
                "window_start": "2026-07-14",
                "window_end": "2026-08-12",
                "fechas": 30,
                "moneda": "USD",
                "cost": "20.0000",
                "ad_revenue": "0.0000",
                "revenue_same_sku": None,
                "clicks": 50,
                "orders": 0,
                "observed_at_max": "2026-08-19T07:30:00+00:00",
            },
        },
        "corte": {
            "umbral_clicks_usado": 100,
            "elegible": True,
            "expected_clicks": "120",
            "evidencia": None,
            "cost_min_usado": "40",
        },
    }


def test_replay_pre_bids_con_expected_congelado_no_aplica_regla_nueva():
    """Revision PR #132 (MAJOR, regla 4.4, PURO: corre en local): sin la
    clave del marcador el replay pasa expected None aunque expected_clicks
    venga congelado — la fila rejuega su -12% persistido, no -25%."""
    assert ciclo.reproduce(_inputs_pre_bids()) == ("bid", Decimal("0.88"), "USD")


def _fila_cola_corte(conn, ciclo_dec, config_id, entidad, kind, term=None) -> int:
    """Fila pending_veto de un corte (siembra directa: el ciclo de test no
    encola; sirve para bloquear la clave de efecto antes de correr)."""
    dec = dt.datetime(2026, 8, 22, 12, 0, tzinfo=dt.UTC) - dt.timedelta(days=3)
    decision_id = conn.execute(
        "INSERT INTO decision (cycle_id, ad_entity_id, kind, decided_at, config_version_id,"
        " data_observed_at, window_start, window_end, search_term, inputs)"
        " VALUES (%s, %s, %s, %s, %s, %s - interval '1 day', %s - 60, %s - 30, %s, '{}'::jsonb)"
        " RETURNING id",
        (ciclo_dec, entidad, kind, dec, config_id, dec, dec.date(), dec.date(), term),
    ).fetchone()[0]
    return conn.execute(
        "INSERT INTO apply_queue (platform, ad_entity_id, kind, search_term, decision_id,"
        " modo, estado, vence_el, encolado_at, request_payload) VALUES ('amazon_us', %s, %s, %s,"
        " %s, 'live', 'pending_veto', %s, %s, '{}'::jsonb) RETURNING id",
        (
            entidad,
            kind,
            term,
            decision_id,
            dt.datetime(2026, 8, 23, 12, 0, tzinfo=dt.UTC),
            dec,
        ),
    ).fetchone()[0]


def test_veto_pendiente_cuenta_el_ancestro_no_enabled():
    """CAMPANA ACTIVA 01 · 1.6(b): el chequeo de claves bloqueadas va DESPUES
    de los gates — una hoja con veto pendiente dentro de una campaña PAUSED
    se cuenta 'campana_no_enabled' (no 'veto_pendiente') y un grupo gateado
    cuenta TODOS sus terminos con el motivo del ancestro (incluidos los
    bloqueados). Solo cambian contadores: ninguna decision ni mutacion.
    Regla 9: antes del fix kw_bid contaba 'veto_pendiente' (1, no 2) y el
    termino bloqueado se descontaba antes del gate (6, no 7)."""
    with _db_temporal("orbit_ciclo_veto_anc") as (conn, _c):
        ids = _siembra_maestra(conn)
        ciclo_dec = conn.execute(
            "INSERT INTO optimizer_cycle (mode, platform) VALUES ('live', 'amazon_us') RETURNING id"
        ).fetchone()[0]
        # claves de efecto en vuelo: entity_cut de kw_bid y term_cut de un termino
        _fila_cola_corte(conn, ciclo_dec, ids["config_id"], ids["kw_bid"], "pause")
        _fila_cola_corte(
            conn, ciclo_dec, ids["config_id"], ids["ag"], "negative", term="tortugas ninja calzas"
        )
        n_terminos = len(w.terminos_cortes(conn, ids["ag"], DECIDED_AT).terminos)
        assert n_terminos > 1
        conn.execute(
            "UPDATE ad_entity_state SET status = 'PAUSED' WHERE ad_entity_id = %s",
            (ids["camp"],),
        )

        res = _corre(conn)

        assert res.status == "done"
        skips = json.loads(res.notes)["skips"]
        assert skips["entidad"]["campana_no_enabled"] == 2  # kw_bid (bloqueada) y kw_pause
        assert "veto_pendiente" not in skips["entidad"]
        assert skips["termino"]["campana_no_enabled"] == n_terminos  # TODOS, incluido el bloqueado
        assert "veto_pendiente" not in skips["termino"]


# ---------------------------------------------------------------------------
# ORBIT 06 2.3 - freeze del peldano margen_plataforma (rojo d)
# ---------------------------------------------------------------------------


def _goal_plataforma_sin_target(conn) -> int:
    """Goal de plataforma habilitado SIN target: el peldano margen puede ganar."""
    return conn.execute(
        "INSERT INTO ads_optimizer_goal (scope, platform, target_acos_pct, bid_floor,"
        " bid_ceiling, bid_currency, harvest_campaign_id, harvest_ad_group_id,"
        " harvest_default_bid, enabled, mode)"
        " VALUES ('platform', 'amazon_us', NULL, 0.40, 2.50, 'USD', '9002', '9102',"
        " 0.75, true, 'live') RETURNING id"
    ).fetchone()[0]


def _siembra_ledger_feliz(conn, hoy: dt.date) -> None:
    """Ledger feliz relativo a hoy (vista 0015): 70 ventas x100 con costo 50
    + 7 fees x-100 + 1 fee ads: margen 40, cobertura 1, dias 70."""
    # Frescura de v_target_margen_plataforma: sale de la corrida de ingesta
    # del ledger y su copia por grupo (cross-review grok H5), no de
    # max(observed_at) — una venta nueva blanqueaba la guarda `ledger_rancio`.
    # La siembra la sella.
    from tests.helpers.ventas_a2 import completa_desglose, marca_ledger_fresco

    marca_ledger_fresco(conn)
    run = _run(conn)
    prod = conn.execute(
        "INSERT INTO product (odoo_sku, name) VALUES ('PM1', 'PM1') RETURNING id"
    ).fetchone()[0]
    conn.execute(
        "INSERT INTO sku_cost (product_id, cost_amount, cost_currency, includes_tax,"
        " valid_from) VALUES (%s, 50, 'MXN', true, %s)",
        (prod, hoy - dt.timedelta(days=200)),
    )
    for i in range(70):
        evento = conn.execute(
            "INSERT INTO ledger_event (platform, kind, event_date, product_id, quantity,"
            " amount, amount_currency, ingest_run_id)"
            " VALUES ('amazon_us', 'sale', %s, %s, 1, 100, 'MXN', %s) RETURNING id",
            (hoy - dt.timedelta(days=100 - i), prod, run),
        ).fetchone()[0]
        completa_desglose(conn, evento)
    for i in range(7):
        conn.execute(
            "INSERT INTO ledger_event (platform, kind, event_date, amount,"
            " amount_currency, fee_type, ingest_run_id)"
            " VALUES ('amazon_us', 'fee', %s, -100, 'MXN', 'closing', %s)",
            (hoy - dt.timedelta(days=90 - i), run),
        )
    conn.execute(
        "INSERT INTO ledger_event (platform, kind, event_date, amount,"
        " amount_currency, fee_type, ingest_run_id)"
        " VALUES ('amazon_us', 'fee', %s, -9999, 'MXN', 'ads', %s)",
        (hoy - dt.timedelta(days=50), run),
    )


def _siembra_margen(conn, *, con_ledger: bool = True) -> dict:
    """Mundo minimo donde el peldano gana: config con manual 30 + fraccion
    0.5, goal de plataforma SIN target, una keyword con metricas de bid.
    Primer ciclo: ultimo = setting 30, derivado 20 -> aplicado 29.5."""
    run_id = _run(conn)
    config_id = _config_version(
        conn,
        {
            "ads_optimizer_mode": "shadow",
            "ads_target_acos_pct_amazon_us": 30,
            "ads_target_fraccion_margen_amazon_us": "0.5",
            "ads_bid_politica_amazon_us": "niveles_v3",
        },
    )
    _goal_plataforma_sin_target(conn)
    camp = _entidad(conn, "amazon_us", "campaign", "9301")
    ag = _entidad(conn, "amazon_us", "ad_group", "9302", parent=camp)
    relleno = _entidad(
        conn,
        "amazon_us",
        "keyword",
        "9304",
        parent=ag,
        match_type="EXACT",
        keyword_text="relleno",
    )
    synced_pre = DECIDED_AT - dt.timedelta(hours=4)
    _estado(conn, relleno, synced_at=synced_pre, status="PAUSED")
    dia = dt.date(2026, 5, 24)
    while dia <= dt.date(2026, 8, 21):
        _metrica(
            conn, run_id, relleno, dia, _obs(dia), cost="0", ad_revenue="0", clicks=0, orders=0
        )
        dia += dt.timedelta(days=1)
    kw = _entidad(
        conn,
        "amazon_us",
        "keyword",
        "9303",
        parent=ag,
        match_type="EXACT",
        keyword_text="kw margen",
    )
    synced = DECIDED_AT - dt.timedelta(hours=4)
    _estado(conn, kw, synced_at=synced, current_bid=Decimal("1.00"), bid_currency="USD")
    _estado(conn, ag, synced_at=synced)
    _estado(conn, camp, synced_at=synced)
    # M.3: metricas R9 (41 USD sin venta, 10 clics): la hoja decide bid
    # -12% con niveles_v3 y el freeze lleva el target del peldano.
    for i, fecha in enumerate(_rango(dt.date(2026, 7, 3), dt.date(2026, 8, 12))):
        _metrica(
            conn,
            run_id,
            kw,
            fecha,
            _obs(fecha),
            cost="1.00",
            ad_revenue="0",
            clicks=1 if i < 10 else 0,
            orders=0,
            impressions=10,
        )
    for fecha in _rango(dt.date(2026, 8, 13), dt.date(2026, 8, 19)):
        _metrica(
            conn,
            run_id,
            kw,
            fecha,
            _obs(fecha),
            cost="0.10",
            ad_revenue="0",
            clicks=0,
            orders=0,
            impressions=10,
        )
    if con_ledger:
        hoy = conn.execute("SELECT CURRENT_DATE").fetchone()[0]
        _siembra_ledger_feliz(conn, hoy)
    return {"config_id": config_id, "kw": kw, "camp": camp}


@pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)
def test_freeze_margen_gana_con_procedencia_y_snapshot():
    """Rojo (d): el peldano gana (aplicado 29.5): inputs con procedencia +
    snapshot, notes.target con aplicado, y reproduce() intacto."""
    from app.optimizer.replay import reproduce

    with _db_temporal("orbit_c_margen") as (conn, _c):
        _siembra_margen(conn)
        res = _corre(conn)
        assert res.status == "done", res.notes
        target = json.loads(res.notes)["target"]
        assert target["procedencia"] == "margen_plataforma"
        assert target["motivo_abstencion"] is None
        # D-2.3.2: Decimal exacto sin redondeos; la escala del snapshot es
        # artefacto deterministico del NUMERIC de la vista -> estos dos se
        # comparan numericos, no como string (20.000...0 == 20).
        assert Decimal(target["target_derivado"]) == 20
        assert target["target_aplicado"] == "29.5"
        assert Decimal(target["margen_neto_pct"]) == 40
        bids = [d for d in _decisions_de(conn, res.cycle_id) if d[1] == "bid"]
        assert len(bids) == 1
        inputs = bids[0][9]
        assert inputs["target_acos_pct_usado"] == "29.5"
        assert inputs["target_procedencia"] == "margen_plataforma"
        assert Decimal(inputs["target_snapshot"]["margen_neto_pct"]) == 40
        assert inputs["target_snapshot"]["target_aplicado"] == "29.5"
        # Ronda 2 CR-2312: las notas de familias viven en notes.target, no
        # copiadas en cada decision (familias x decisiones).
        assert "familias" not in inputs["target_snapshot"]
        assert "familias" in target
        assert reproduce(inputs) == (bids[0][1], bids[0][4], bids[0][5])


@pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)
def test_freeze_margen_abstencion_sin_ledger():
    """Rojo (d): sin filas de ledger -> sin_margen: las entidades caen al
    setting (procedencia setting, sin snapshot) y notes.target lo declara."""
    with _db_temporal("orbit_c_margen_abs") as (conn, _c):
        _siembra_margen(conn, con_ledger=False)
        res = _corre(conn)
        assert res.status == "done", res.notes
        target = json.loads(res.notes)["target"]
        assert target["procedencia"] is None
        assert target["motivo_abstencion"] == "sin_margen"
        assert target["target_aplicado"] is None
        bids = [d for d in _decisions_de(conn, res.cycle_id) if d[1] == "bid"]
        assert len(bids) == 1
        inputs = bids[0][9]
        assert inputs["target_acos_pct_usado"] == "30"
        assert inputs["target_procedencia"] == "setting_plataforma"
        assert "target_snapshot" not in inputs


def _goal_campana_sin_target(conn, camp_id: int) -> int:
    """Goal de campana habilitado SIN target (espejo de prod 6/7: solo
    floor/ceiling): bloquea goal_plataforma pero NO al peldano margen."""
    return conn.execute(
        "INSERT INTO ads_optimizer_goal (scope, ad_entity_id, target_acos_pct, bid_floor,"
        " bid_ceiling, bid_currency, harvest_campaign_id, harvest_ad_group_id,"
        " harvest_default_bid, enabled, mode)"
        " VALUES ('campaign', %s, NULL, 0.40, 2.50, 'USD', '9002', '9102',"
        " 0.75, true, 'live') RETURNING id",
        (camp_id,),
    ).fetchone()[0]


@pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)
def test_peldano_gana_con_goal_campana_sin_target():
    """Rojo (h, A2): con goal de campana NULL (prod 6/7), el peldano gana
    igual: procedencia margen_plataforma y aplicado 29.5 en freeze y notes."""
    with _db_temporal("orbit_c_margen_camp") as (conn, _c):
        mundo = _siembra_margen(conn, con_ledger=False)
        _goal_campana_sin_target(conn, mundo["camp"])
        hoy = conn.execute("SELECT CURRENT_DATE").fetchone()[0]
        _siembra_ledger_feliz(conn, hoy)
        res = _corre(conn)
        assert res.status == "done", res.notes
        target = json.loads(res.notes)["target"]
        assert target["procedencia"] == "margen_plataforma"
        assert target["target_aplicado"] == "29.5"
        bids = [d for d in _decisions_de(conn, res.cycle_id) if d[1] == "bid"]
        assert len(bids) == 1
        assert bids[0][9]["target_procedencia"] == "margen_plataforma"


@pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)
def test_ancla_ultimo_avisado_se_lee_y_persiste():
    """Rojo (h, D-2.3.14): primer ciclo sin ancla -> avisa y persiste
    ultimo_avisado = aplicado; segundo ciclo sin deriva -> el ancla NO
    avanza (el acumulado manda, no el previo)."""
    with _db_temporal("orbit_c_ancla") as (conn, _c):
        _siembra_margen(conn)
        res1 = _corre(conn)
        assert res1.status == "done", res1.notes
        assert json.loads(res1.notes)["target"]["ultimo_avisado"] == "29.5"
        res2 = _corre(conn)
        assert res2.status == "done", res2.notes
        assert json.loads(res2.notes)["target"]["ultimo_avisado"] == "29.5"


@pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)
def test_replay_ignora_la_vista():
    """Rojo (h): reproduce() sobre inputs persistidos devuelve EXACTO lo
    decidido aunque la vista este VACIA (segunda base sin una sola fila de
    ledger; el DELETE esta prohibido: ledger append-only). El replay no
    recibe conexion por construccion: este test lo sella contra un replay
    futuro que lea margen vivo (ahi no habria filas que leer)."""
    from app.optimizer.replay import reproduce

    with _db_temporal("orbit_c_replay_vista") as (conn, _c):
        _siembra_margen(conn)
        res = _corre(conn)
        assert res.status == "done", res.notes
        bids = [d for d in _decisions_de(conn, res.cycle_id) if d[1] == "bid"]
        assert len(bids) == 1
        inputs, esperado = bids[0][9], (bids[0][1], bids[0][4], bids[0][5])
    with _db_temporal("orbit_c_replay_vacia") as (_conn2, _c2):
        assert reproduce(inputs) == esperado


@pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)
def test_ciclo_lee_flag_economico_de_settings():
    """B1'r2: el ciclo decide con la regla economica solo si settings trae
    el flag (mata `pause_economica = True` en _recorre_plataforma); con
    flag apagado el freeze registra version None."""
    from test_apply_cola import _fechas

    for flag, espera_economica in ((True, True), (False, False)):
        with _db_temporal("orbit_c_flag_econ") as (conn, _c):
            ids = _siembra_maestra(conn)
            settings = {
                "ads_optimizer_mode": "shadow",
                "ads_bid_politica_amazon_us": "niveles_v3",
            }
            if flag:
                settings["ads_pause_economica_amazon_us"] = "live"
            _config_version(conn, settings)
            conn.execute(
                "UPDATE ads_optimizer_goal SET target_acos_pct = 20 WHERE platform = 'amazon_us'"
            )
            kw3 = _entidad(
                conn,
                "amazon_us",
                "keyword",
                "9203",
                parent=ids["ag"],
                match_type="EXACT",
                keyword_text="kw cara",
            )
            _estado(
                conn,
                kw3,
                synced_at=DECIDED_AT - dt.timedelta(hours=4),
                current_bid=Decimal("1.00"),
                bid_currency="USD",
            )
            run = _run(conn)
            for i, fecha in enumerate(
                _fechas(
                    DECIDED_AT.date() - dt.timedelta(days=20),
                    DECIDED_AT.date() - dt.timedelta(days=11),
                )
            ):
                _metrica(
                    conn,
                    run,
                    kw3,
                    fecha,
                    _obs(fecha),
                    cost="10" if i == 0 else "15",
                    ad_revenue="100" if i == 0 else "0",
                    clicks=5,
                    orders=1 if i == 0 else 0,
                )
            # P03: la ventana reciente de v2 tiene que ser medible (ceros).
            for fecha in _rango(
                DECIDED_AT.date() - dt.timedelta(days=10),
                DECIDED_AT.date() - dt.timedelta(days=1),
            ):
                _metrica(
                    conn,
                    run,
                    kw3,
                    fecha,
                    _obs(fecha),
                    cost="0",
                    ad_revenue="0",
                    clicks=0,
                    orders=0,
                )
            res = _corre(conn)
            decisiones = _decisions_de(conn, res.cycle_id)
            motivos = [d[9].get("motivo") for d in decisiones if d[1] == "pause"]
            if espera_economica:
                assert "pause_economica" in motivos
            else:
                assert "pause_economica" not in motivos
                for d in decisiones:
                    if d[1] in ("pause", "bid"):
                        assert d[9]["caso"]["pausa"]["politica_economica"] is None


# ---------------------------------------------------------------------------
# BIDS 02 M.3: el cableado del ciclo (niveles_v3 o apagado)
# ---------------------------------------------------------------------------


def _siembra_r9(conn) -> dict:
    """Una hoja que R9 recorta 12 %: 0 pedidos y 41 USD de gasto en la
    ventana madura, 10 clics (bajo el umbral de pause), sin cambios de
    bid previos. El relleno marca ingesta 05-24..08-21 para que los
    tramos sin fila de la hoja cuenten cero medido (M.2)."""
    from app.optimizer import caso as caso_mod

    assert caso_mod.POLITICA_BID == "niveles_v3"
    run_id = _run(conn)
    _config_version(
        conn,
        {
            "ads_optimizer_mode": "shadow",
            "ads_bid_politica_amazon_us": "niveles_v3",
            "ads_proteccion_venta": "proteccion_venta_v1",
        },
    )
    _goal_plataforma(conn)
    camp = _entidad(conn, "amazon_us", "campaign", "9301")
    ag = _entidad(conn, "amazon_us", "ad_group", "9401", parent=camp)
    kw = _entidad(
        conn, "amazon_us", "keyword", "9501", parent=ag, match_type="EXACT", keyword_text="kw r9"
    )
    relleno = _entidad(
        conn, "amazon_us", "keyword", "9502", parent=ag, match_type="EXACT", keyword_text="relleno"
    )
    synced = DECIDED_AT - dt.timedelta(hours=4)
    _estado(conn, kw, synced_at=synced, current_bid=Decimal("1.00"), bid_currency="USD")
    _estado(conn, relleno, synced_at=synced, status="PAUSED")
    _estado(conn, ag, synced_at=synced)
    _estado(conn, camp, synced_at=synced)
    dia = dt.date(2026, 5, 24)
    while dia <= dt.date(2026, 8, 21):
        _metrica(
            conn, run_id, relleno, dia, _obs(dia), cost="0", ad_revenue="0", clicks=0, orders=0
        )
        dia += dt.timedelta(days=1)
    # Reciente con dato (07-03..08-12: 41 filas): 10 clics y 41 USD sin
    # venta (R9: gasto para concluir 36 USD); el antiguo (05-24..07-02)
    # cuenta cero medido.
    for i, fecha in enumerate(_rango(dt.date(2026, 7, 3), dt.date(2026, 8, 12))):
        _metrica(
            conn,
            run_id,
            kw,
            fecha,
            _obs(fecha),
            cost="1.00",
            ad_revenue="0",
            clicks=1 if i < 10 else 0,
            orders=0,
            impressions=10,
        )
    # Inmaduras con trafico y sin venta (ni R8 ni inerte).
    for fecha in _rango(dt.date(2026, 8, 13), dt.date(2026, 8, 19)):
        _metrica(
            conn,
            run_id,
            kw,
            fecha,
            _obs(fecha),
            cost="0.10",
            ad_revenue="0",
            clicks=0,
            orders=0,
            impressions=10,
        )
    return {"camp": camp, "ag": ag, "kw": kw, "relleno": relleno}


@pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)
def test_ciclo_clave_ausente_no_emite_bids_cuenta_politica_apagada():
    """M.3 + ARREGLOS 05 J: sin ads_bid_politica_<p> la hoja no muta. No hay
    bid ni pause; el skip se cuenta y el harvest/negative sigue igual."""
    with _db_temporal("orbit_ciclo_m3off") as (conn, _c):
        _siembra_maestra(conn)
        res = _corre(conn)
        assert res.status == "done"
        filas = _decisions_de(conn, res.cycle_id)
        kinds = {f[1] for f in filas}
        assert "bid" not in kinds and "pause" not in kinds
        assert kinds == {"negative", "harvest"}
        assert res.decisions_count == 2
        notes = json.loads(res.notes)
        assert notes["decisiones"] == {"negative": 1, "harvest": 1}
        assert notes["skips"]["entidad"] == {"politica_apagada": 2}


@pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)
def test_ciclo_niveles_v3_decide_con_caso_y_replayea():
    """M.3: con niveles_v3 cada decision bid guarda inputs.politica e
    inputs.caso, y reproduce(inputs) da el kind, el valor y la moneda
    guardados."""
    with _db_temporal("orbit_ciclo_m3on") as (conn, _c):
        ids = _siembra_r9(conn)
        res = _corre(conn)
        assert res.status == "done"
        filas = _decisions_de(conn, res.cycle_id)
        por = {(f[0], f[1], f[2]): f for f in filas}
        bid_row = por[(ids["kw"], "bid", None)]
        assert bid_row[3] == Decimal("1.00")
        assert bid_row[4] == Decimal("0.88")
        assert bid_row[5] == "USD"
        ins = bid_row[9]
        assert ins["motor"] == "bid"
        assert ins["politica"] == "niveles_v3"
        assert ins["motivo"] == "gasto_sin_venta"
        assert ins["caso"]["hoja_id"] == ids["kw"]
        assert ins["caso"]["economia"]["plataforma"]["gasto_para_concluir"] == "36"
        assert ciclo.reproduce(ins) == ("bid", Decimal("0.88"), "USD")
        for _ent, kind, _term, _old, new, moneda, *_resto, inputs in filas:
            assert ciclo.reproduce(inputs) == (kind, new, moneda), kind


@pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)
def test_ciclo_politica_desconocida_falla_cerrado():
    """M.3: clave presente con otro valor (la config vieja trae
    bandas_v1) => ciclo failed, igual que un target corrupto."""
    with _db_temporal("orbit_ciclo_m3bad") as (conn, _c):
        _siembra_maestra(conn, settings={"ads_bid_politica_amazon_us": "bandas_v1"})
        with pytest.raises(ValueError, match="politica de bids"):
            _corre(conn)
        status, notes = conn.execute(
            "SELECT status, notes FROM optimizer_cycle WHERE motor = 'ads_optimizer'"
        ).fetchone()
        assert status == "failed"
        assert json.loads(notes)["error"].startswith("setting ads_bid_politica")
        assert conn.execute("SELECT count(*) FROM decision").fetchone()[0] == 0


def _caso_regreso_dueno(*, dias_post: int, clics_post: int, bid: str) -> CasoHoja:
    """Caso R9 (41 USD sin venta) con trayectoria: recorte del motor
    1.00 -> 0.50 y regreso del dueno 0.50 -> 1.00 (piso aprendido 0.50).
    R0 no dispara (cortes None); el juicio y los frenos deciden."""
    from app.optimizer.caso import (
        BidVigente,
        CambioBid,
        CasoHoja,
        Economia,
        EconomiaPlataforma,
        EfectoCambio,
        EvidenciaNivel,
        InsumosPausa,
        PrecioVentana,
        Tramo,
        Trayectoria,
    )

    propia = EvidenciaNivel(
        reciente=Tramo(
            clics=10, pedidos=0, venta=Decimal("0"), gasto=Decimal("41"), impresiones=410
        ),
        antiguo=Tramo(clics=0, pedidos=0, venta=Decimal("0"), gasto=Decimal("0"), impresiones=0),
    )
    efecto = EfectoCambio(
        dias_post=dias_post,
        impresiones_pre7=700,
        clics_pre7=70,
        impresiones_post=700,
        dias_post_trafico=min(7, dias_post),
        clics_post=clics_post,
        gasto_post=Decimal("5"),
        clics_pre=70,
        gasto_pre=Decimal("40"),
        vendia=True,
    )
    return CasoHoja(
        plataforma="amazon_us",
        hoja_id=4925,
        ad_group_id=3927,
        bid=BidVigente(
            valor=Decimal(bid), moneda="USD", piso=Decimal("0.40"), techo=Decimal("2.50")
        ),
        economia=Economia(
            plataforma=EconomiaPlataforma(
                moneda="USD",
                equilibrio_acos_pct=None,
                gasto_para_concluir=Decimal("36"),
                confianza_recorte=Decimal("0.80"),
                confianza_subida=Decimal("0.70"),
            ),
            target_acos_pct=Decimal("25"),
        ),
        propia=propia,
        pedidos_inmaduros=0,
        grupo=None,
        cuenta=None,
        precio=PrecioVentana(gasto=Decimal("5"), clics=10),
        trayectoria=Trayectoria(
            cambios=(
                CambioBid(
                    fecha=DECIDED_AT.date() - dt.timedelta(days=20),
                    bid_antes=Decimal("1.00"),
                    bid_despues=Decimal("0.50"),
                    origen="motor",
                ),
                CambioBid(
                    fecha=DECIDED_AT.date() - dt.timedelta(days=dias_post),
                    bid_antes=Decimal("0.50"),
                    bid_despues=Decimal("1.00"),
                    origen="regreso_del_dueno",
                ),
            ),
            efecto=efecto,
        ),
        pausa=InsumosPausa(
            cortes=None,
            umbral_clics=100,
            gasto_minimo=Decimal("40"),
            expected_clicks=None,
            politica_economica=None,
        ),
        ventana_desde=dt.date(2026, 5, 24),
        ventana_hasta=dt.date(2026, 8, 12),
        observado_al=DECIDED_AT - dt.timedelta(days=3),
    )


def _corre_decisora_niveles(monkeypatch, caso: CasoHoja, tick=lambda: None):
    """_procesa_decisora con niveles_v3 y lecturas fijas (el caso dado):
    decide() corre de verdad; el cooldown de pause se parchea ausente."""
    from types import SimpleNamespace

    from app.cycle_grupos import ReservasHarvest
    from app.optimizer import goals as g

    monkeypatch.setattr(ciclo.windows, "ventana_cortes", lambda *_, **__: None)
    monkeypatch.setattr(ciclo.g, "en_cooldown", lambda *_a, **_k: False)
    goal = g.Goal(
        scope="platform",
        ad_entity_id=None,
        platform="amazon_us",
        target_acos_pct=Decimal("25"),
        bid_floor=Decimal("0.40"),
        bid_ceiling=Decimal("2.50"),
        bid_currency="USD",
        harvest_campaign_id=None,
        harvest_ad_group_id=None,
        harvest_default_bid=None,
        enabled=True,
        mode="shadow",
    )
    lecturas = SimpleNamespace(
        caso=lambda _conn, **_k: caso,
        casos=lambda _conn, **_k: (caso, None),
        frontera=lambda _hoja, _bid, *, piso, techo: None,
        pendiente=lambda *_a, **_k: None,
        tiene_pendiente=lambda *_a, **_k: False,
    )
    contadores = ciclo._Contadores()
    pendientes: list = []
    cycle_hoja._procesa_decisora(
        object(),
        fila=(
            4925,
            3927,
            3926,
            caso.bid.valor,
            "USD",
            "ENABLED",
            "ENABLED",
            "ENABLED",
            None,
        ),
        contexto=cycle_grupos.ContextoHoja(
            platform="amazon_us",
            setting_target=None,
            goals=(goal, {}),
            modo="shadow",
            decided_at=DECIDED_AT,
            evidencia_ad_groups={},
            bloqueadas=set(),
            inertes=set(),
            margen_plataforma=None,
            snapshot_margen={},
            familias_ciclo=cycle_target._FamiliasCiclo(
                {}, {}, {}, {}, {}, None, DECIDED_AT.date(), None, {}
            ),
            modo_economica="off",
            politica="niveles_v3",
            politica_economica=None,
            economia_live=False,
            lecturas=lecturas,
            keywords_propias={},
            bloqueos={},
            tiene_grupos_fabrica=False,
            proteccion_version=None,
        ),
        salida=cycle_grupos.SalidaRecorrido(
            contadores=contadores,
            pendientes=pendientes,
            reservas_harvest=ReservasHarvest(),
            corte_pause_por_grupo={},
            tick=tick,
        ),
    )
    return pendientes, contadores


def test_ciclo_regreso_dueno_espera_efecto_y_precio_medido(monkeypatch):
    """M.3: reversa ok del dueno hace 3 dias + evidencia para recortar:
    sin decision, esperando_efecto. Al dia 8 con 19 clics al bid nuevo:
    esperando_precio_medido. Con 20 clics, o al dia 14: el recorte."""
    pendientes, contadores = _corre_decisora_niveles(
        monkeypatch, _caso_regreso_dueno(dias_post=3, clics_post=5, bid="1.00")
    )
    assert pendientes == []
    assert contadores.skips_entidad == {"esperando_efecto": 1}

    pendientes, contadores = _corre_decisora_niveles(
        monkeypatch, _caso_regreso_dueno(dias_post=8, clics_post=19, bid="1.00")
    )
    assert pendientes == []
    assert contadores.skips_entidad == {"esperando_precio_medido": 1}

    pendientes, _ = _corre_decisora_niveles(
        monkeypatch, _caso_regreso_dueno(dias_post=8, clics_post=20, bid="1.00")
    )
    assert [(p.kind, p.new_value) for p in pendientes] == [("bid", Decimal("0.88"))]
    assert pendientes[0].inputs["motivo"] == "gasto_sin_venta"

    pendientes, _ = _corre_decisora_niveles(
        monkeypatch, _caso_regreso_dueno(dias_post=14, clics_post=19, bid="1.00")
    )
    assert [(p.kind, p.new_value) for p in pendientes] == [("bid", Decimal("0.88"))]


def test_ciclo_regreso_dueno_piso_aprendido_frena_recorte(monkeypatch):
    """M.3: un recorte que dejaria el bid en el bid que la dano (0.50)
    o por debajo se cuenta con piso_aprendido."""
    pendientes, contadores = _corre_decisora_niveles(
        monkeypatch, _caso_regreso_dueno(dias_post=8, clics_post=20, bid="0.55")
    )
    assert pendientes == []
    assert contadores.skips_entidad == {"piso_aprendido": 1}


def test_ciclo_decisora_que_abstiene_late(monkeypatch):
    """R03-F2: la decisora que abstiene (Mantener) tambien late: una
    entidad procesada es un tick, decida o abstenga."""
    latidos = []
    pendientes, contadores = _corre_decisora_niveles(
        monkeypatch,
        _caso_regreso_dueno(dias_post=3, clics_post=5, bid="1.00"),
        tick=lambda: latidos.append(1),
    )
    assert pendientes == []
    assert contadores.skips_entidad == {"esperando_efecto": 1}
    assert latidos == [1]
