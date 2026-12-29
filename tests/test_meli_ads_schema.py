"""MELI ADS 01 (0106): esquema, vistas de ultima corrida `ok`, permisos y reversa.

Verifica el contrato del diseno aprobado (docs/superpowers/specs/
2026-11-29-meli-ads-01-design.md, seccion 3.2) y del plan formal (bloque M1):

- Sonda `-- sonda-aplicada:` en la primera linea y cero BEGIN/COMMIT (la
  aplica `tools/despliegue/desplegar.sh` en una sola transaccion).
- Append-only de verdad: `prohibir_mutacion()` en UPDATE/DELETE y en
  TRUNCATE (sentencia aparte) de las cinco tablas de observacion/evaluacion.
- `meli_ads_propuesta` con vocabulario cerrado, coherencia de cierre, indice
  unico parcial de abiertas y trigger de transiciones.
- Vistas atadas a la ultima corrida `ok = true`: una corrida `ok = false` no
  aparece, un anuncio ausente deja de salir y el backfill no mueve la foto.
- Permisos por rol de grupo (nunca `orbit_*`) y reversa idempotente que deja
  reaplicar.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pglast
import psycopg
import pytest
from helpers.pg import db_desde_template
from test_fabrica_f2 import _skip_db
from test_schema import _test_dsn

ROOT = Path(__file__).resolve().parent.parent
IDA = ROOT / "migrations" / "0106_meli_ads_01.sql"
REVERSA = ROOT / "migrations" / "0106_reversa_meli_ads_01.sql"
# v_meli_campana_dia (0114) depende de las vistas de 0106: se revierte antes.
REVERSA_0114 = ROOT / "migrations" / "0114_reversa_meli_gasto_unico.sql"

TABLAS_APPEND = (
    "meli_ads_campana_obs",
    "meli_ads_anuncio_obs",
    "meli_ads_campana_estado_obs",
    "meli_ads_anuncio_estado_obs",
    "meli_ads_evaluacion",
)
VISTAS = (
    "v_meli_ads_campana_latest",
    "v_meli_ads_anuncio_latest",
    "v_meli_ads_campana_estado_actual",
    "v_meli_ads_anuncio_estado_actual",
)

T0 = datetime(2026, 11, 28, 15, 0, tzinfo=UTC)
T1 = T0 + timedelta(hours=1)
T2 = T0 + timedelta(hours=2)
T3 = T0 + timedelta(hours=3)
AYER = T0.date() - timedelta(days=1)


def _sonda() -> str:
    primera = IDA.read_text(encoding="utf-8").splitlines()[0]
    assert primera.startswith("-- sonda-aplicada: SELECT ")
    return primera.split(":", 1)[1].strip()


def _run(
    conn: psycopg.Connection,
    *,
    source: str = "meli_ads_detalle",
    ok: bool | None = True,
    finished: datetime | None = None,
) -> int:
    run_id = conn.execute(
        "INSERT INTO ingest_run (source) VALUES (%s) RETURNING id", (source,)
    ).fetchone()[0]
    if ok is not None:
        conn.execute(
            "UPDATE ingest_run SET ok = %s, finished_at = %s WHERE id = %s",
            (ok, finished or T0, run_id),
        )
    return run_id


def _huella(texto: str) -> str:
    import hashlib

    return hashlib.sha256(texto.encode("utf-8")).hexdigest()


def _campana(
    conn: psycopg.Connection,
    run_id: int,
    *,
    campaign_id: str = "C1",
    metric_date=AYER,
    observed_at: datetime = T0,
    cost: str = "10.0000",
    total_amount: str = "100.0000",
    huella: str | None = None,
) -> None:
    conn.execute(
        "INSERT INTO meli_ads_campana_obs (campaign_id, metric_date, observed_at, nombre,"
        " cost, direct_amount, indirect_amount, total_amount, clicks, prints,"
        " units_quantity, organic_units_quantity, sov, moneda, ingest_run_id, huella_fila)"
        " VALUES (%s, %s, %s, 'Campana', %s, %s, 0, %s, 10, 1000, 2, 0, 0.1, 'MXN', %s, %s)",
        (
            campaign_id,
            metric_date,
            observed_at,
            cost,
            total_amount,
            total_amount,
            run_id,
            huella or _huella(f"{campaign_id}|{metric_date}|{observed_at}|{cost}"),
        ),
    )


def _anuncio(
    conn: psycopg.Connection,
    run_id: int,
    *,
    item_id: str = "MLM1",
    metric_date=AYER,
    observed_at: datetime = T0,
    cost: str = "10.0000",
    total_amount: str = "100.0000",
    huella: str | None = None,
) -> None:
    conn.execute(
        "INSERT INTO meli_ads_anuncio_obs (item_id, metric_date, observed_at, campaign_id,"
        " titulo, permalink, cost, direct_amount, indirect_amount, total_amount, clicks,"
        " prints, direct_units, indirect_units, units_quantity, moneda, ingest_run_id,"
        " huella_fila)"
        " VALUES (%s, %s, %s, 'C1', 'Titulo', 'https://articulo.mercadolibre.com.mx/x',"
        " %s, %s, 0, %s, 10, 1000, 1, 0, 1, 'MXN', %s, %s)",
        (
            item_id,
            metric_date,
            observed_at,
            cost,
            total_amount,
            total_amount,
            run_id,
            huella or _huella(f"{item_id}|{metric_date}|{observed_at}|{cost}"),
        ),
    )


def _campana_estado(
    conn: psycopg.Connection,
    run_id: int,
    *,
    campaign_id: str = "C1",
    observed_at: datetime = T0,
    status: str = "active",
    budget: str = "240.0000",
) -> None:
    conn.execute(
        "INSERT INTO meli_ads_campana_estado_obs (campaign_id, observed_at, nombre, status,"
        " strategy, budget, acos_target, moneda, ingest_run_id)"
        " VALUES (%s, %s, 'Campana', %s, 'budget', %s, 20, 'MXN', %s)",
        (campaign_id, observed_at, status, budget, run_id),
    )


def _anuncio_estado(
    conn: psycopg.Connection,
    run_id: int,
    *,
    item_id: str = "MLM1",
    observed_at: datetime = T0,
    ad_status: str = "active",
) -> None:
    conn.execute(
        "INSERT INTO meli_ads_anuncio_estado_obs (item_id, observed_at, campaign_id, titulo,"
        " permalink, ad_status, status_raw, recommended, total_amount_30d_api,"
        " cost_30d_api, moneda, ingest_run_id)"
        " VALUES (%s, %s, 'C1', 'Titulo', 'https://articulo.mercadolibre.com.mx/x', %s,"
        " 'active', true, 100, 10, 'MXN', %s)",
        (item_id, observed_at, ad_status, run_id),
    )


def _evaluacion(conn: psycopg.Connection, *, modo: str = "shadow") -> int:
    return conn.execute(
        "INSERT INTO meli_ads_evaluacion (fecha_corte, decided_at, modo, politica, entrada,"
        " resultado) VALUES (%s, %s, %s, 'meli_ads_v1', '{}'::jsonb, '{}'::jsonb)"
        " RETURNING id",
        (AYER, T0, modo),
    ).fetchone()[0]


def _propuesta(conn: psycopg.Connection, evaluacion_id: int, *, modo: str = "shadow") -> int:
    return conn.execute(
        "INSERT INTO meli_ads_propuesta (tipo, nivel, entidad_id, modo, estado, titulo,"
        " accion_humana, resumen, dinero_en_juego, moneda, snapshot_antes, valores_sugeridos,"
        " contexto, evaluacion_id, abierta_el)"
        " VALUES ('subir_presupuesto', 'campaign', 'C1', %s, 'abierta', 'Subir presupuesto',"
        " 'Sube el presupuesto', 'Resumen', 240, 'MXN', '{}'::jsonb, '{}'::jsonb,"
        " '{}'::jsonb, %s, %s) RETURNING id",
        (modo, evaluacion_id, T0),
    ).fetchone()[0]


def test_0106_sintaxis_sonda_y_receta():
    """Mismo patron con el que tools/despliegue/comun.sh aborta una migracion."""
    assert IDA.is_file(), "falta migrations/0106_meli_ads_01.sql"
    assert REVERSA.is_file(), "falta migrations/0106_reversa_meli_ads_01.sql"
    control = re.compile(
        r"^\s*(BEGIN|START\s+TRANSACTION|COMMIT|ROLLBACK)\s*(TRANSACTION|WORK)?\s*;",
        re.IGNORECASE | re.MULTILINE,
    )
    for ruta in (IDA, REVERSA):
        texto = ruta.read_text(encoding="utf-8")
        assert pglast.parse_sql(texto)
        assert control.search(texto) is None, ruta.name
    # La sonda vive en la migracion que aplica desplegar.sh (como 0105).
    assert IDA.read_text(encoding="utf-8").splitlines()[0].startswith("-- sonda-aplicada: SELECT ")


@_skip_db
def test_0106_sonda_append_only_permisos_y_reversa():
    with db_desde_template("orbit_meli_ads_esq", base=_test_dsn(), autocommit=True) as (conn, _):
        assert conn.execute(_sonda()).fetchone()[0] is True

        run_id = _run(conn)
        for tabla in TABLAS_APPEND:
            assert (
                conn.execute(
                    "SELECT count(*) FROM pg_trigger WHERE tgrelid = %s::regclass"
                    " AND NOT tgisinternal AND tgname LIKE %s",
                    (tabla, f"{tabla}_append_only%"),
                ).fetchone()[0]
                >= 2
            ), tabla

        _campana(conn, run_id)
        _anuncio(conn, run_id)
        _campana_estado(conn, run_id)
        _anuncio_estado(conn, run_id)
        evaluacion_id = _evaluacion(conn)
        _propuesta(conn, evaluacion_id)

        for tabla in TABLAS_APPEND:
            for sentencia in (f"DELETE FROM {tabla}", f"TRUNCATE {tabla} CASCADE"):
                with pytest.raises(
                    psycopg.errors.RestrictViolation, match=f"La tabla {tabla} es APPEND-ONLY"
                ):
                    conn.execute(sentencia)

        # La propuesta no es append-only: se cierra, pero JAMAS se borra.
        with pytest.raises(psycopg.errors.RestrictViolation, match="meli_ads_propuesta"):
            conn.execute("DELETE FROM meli_ads_propuesta")
        with pytest.raises(psycopg.errors.RestrictViolation, match="meli_ads_propuesta"):
            conn.execute("TRUNCATE meli_ads_propuesta")

        # Permisos exactos por rol de grupo (nunca orbit_*). El ALTER DEFAULT
        # PRIVILEGES de 0001 da SELECT a los cuatro roles; INSERT/UPDATE solo
        # donde este subsistema los concede.
        esperado = {
            "app_ingest": {"SELECT", "INSERT"},
            "app_decide": {"SELECT"},
            "app_read": {"SELECT"},
            "app_admin": {"SELECT"},
        }
        for relacion in (
            "meli_ads_campana_obs",
            "meli_ads_anuncio_obs",
            "meli_ads_campana_estado_obs",
            "meli_ads_anuncio_estado_obs",
        ):
            for rol, concedidos in esperado.items():
                reales = {
                    privilegio
                    for privilegio in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE")
                    if conn.execute(
                        "SELECT has_table_privilege(%s, %s, %s)", (rol, relacion, privilegio)
                    ).fetchone()[0]
                }
                assert reales == concedidos, (rol, relacion)
            usan = [
                rol
                for rol in esperado
                if conn.execute(
                    "SELECT has_sequence_privilege(%s, %s, 'USAGE')", (rol, f"{relacion}_id_seq")
                ).fetchone()[0]
            ]
            assert usan == ["app_ingest"], relacion

        for relacion, por_rol in (
            (
                "meli_ads_evaluacion",
                {
                    "app_decide": {"SELECT", "INSERT"},
                    "app_read": {"SELECT"},
                    "app_ingest": {"SELECT"},
                    "app_admin": {"SELECT"},
                },
            ),
            (
                "meli_ads_propuesta",
                {
                    "app_decide": {"SELECT", "INSERT", "UPDATE"},
                    "app_admin": {"SELECT", "UPDATE"},
                    "app_read": {"SELECT"},
                    "app_ingest": {"SELECT"},
                },
            ),
        ):
            for rol, concedidos in por_rol.items():
                reales = {
                    privilegio
                    for privilegio in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE")
                    if conn.execute(
                        "SELECT has_table_privilege(%s, %s, %s)", (rol, relacion, privilegio)
                    ).fetchone()[0]
                }
                assert reales == concedidos, (rol, relacion)

        # El escritor real: la ingesta inserta observaciones y lee su vista;
        # el rol de lectura no escribe.
        conn.execute("SET ROLE app_ingest")
        _campana(conn, run_id, campaign_id="C2", huella=_huella("otra"))
        assert conn.execute("SELECT count(*) FROM v_meli_ads_campana_latest").fetchone()[0] == 2
        conn.execute("RESET ROLE")
        conn.execute("SET ROLE app_read")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            _campana(conn, run_id, campaign_id="C9", huella=_huella("novena"))
        conn.execute("RESET ROLE")

        # La reversa retira todo aun con filas, converge y deja reaplicar.
        conn.execute(REVERSA_0114.read_text(encoding="utf-8"))
        for _intento in range(2):
            conn.execute(REVERSA.read_text(encoding="utf-8"))
            assert conn.execute(_sonda()).fetchone()[0] is False
            assert conn.execute(
                "SELECT to_regclass('public.meli_ads_campana_obs'),"
                " to_regclass('public.meli_ads_propuesta'),"
                " to_regclass('public.v_meli_ads_campana_latest'),"
                " to_regprocedure('public.meli_ads_propuesta_transicion()')"
            ).fetchone() == (None, None, None, None)
        conn.execute(IDA.read_text(encoding="utf-8"))
        assert conn.execute(_sonda()).fetchone()[0] is True


@_skip_db
def test_0106_vistas_latest_solo_corridas_ok_y_ciclos_a_b_a():
    with db_desde_template("orbit_meli_ads_vistas", base=_test_dsn(), autocommit=True) as (conn, _):
        fallida = _run(conn, ok=False)
        _campana(conn, fallida, cost="99.0000")
        _anuncio(conn, fallida, cost="99.0000")
        assert conn.execute("SELECT count(*) FROM v_meli_ads_campana_latest").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM v_meli_ads_anuncio_latest").fetchone()[0] == 0

        corrida_1 = _run(conn, finished=T0)
        _campana(conn, corrida_1, cost="10.0000", observed_at=T0)
        _anuncio(conn, corrida_1, cost="10.0000", observed_at=T0)

        # A -> B -> A: la vista muestra A (la ultima observacion), no la suma.
        corrida_2 = _run(conn, finished=T1)
        _campana(conn, corrida_2, cost="20.0000", observed_at=T1)
        _anuncio(conn, corrida_2, cost="20.0000", observed_at=T1)
        corrida_3 = _run(conn, finished=T2)
        _campana(conn, corrida_3, cost="10.0000", observed_at=T2)
        _anuncio(conn, corrida_3, cost="10.0000", observed_at=T2)

        for vista in ("v_meli_ads_campana_latest", "v_meli_ads_anuncio_latest"):
            filas = conn.execute(f"SELECT cost FROM {vista}").fetchall()  # noqa: S608
            assert [fila[0] for fila in filas] == [Decimal("10.0000")], vista
            assert conn.execute(f"SELECT count(*) FROM {vista}").fetchone()[0] == 1

        # Un backfill escribe metricas diarias historicas sin pisar la vigente.
        backfill = _run(conn, source="meli_ads_backfill", finished=T3)
        _campana(conn, backfill, metric_date=AYER - timedelta(days=30), cost="5.0000")
        assert conn.execute("SELECT count(*) FROM v_meli_ads_campana_latest").fetchone()[0] == 2
        assert conn.execute(
            "SELECT cost FROM v_meli_ads_campana_latest WHERE metric_date = %s", (AYER,)
        ).fetchone()[0] == Decimal("10.0000")


@_skip_db
def test_0106_estado_actual_solo_ultima_corrida_ok():
    with db_desde_template("orbit_meli_ads_estado", base=_test_dsn(), autocommit=True) as (conn, _):
        corrida_1 = _run(conn, finished=T0)
        _campana_estado(conn, corrida_1, campaign_id="C1", budget="240", observed_at=T0)
        _campana_estado(conn, corrida_1, campaign_id="C2", observed_at=T0)
        _anuncio_estado(conn, corrida_1, item_id="MLM1", observed_at=T0)
        _anuncio_estado(conn, corrida_1, item_id="MLM2", observed_at=T0)

        corrida_2 = _run(conn, finished=T1)
        _campana_estado(conn, corrida_2, campaign_id="C1", budget="288", observed_at=T1)
        _anuncio_estado(conn, corrida_2, item_id="MLM1", ad_status="paused", observed_at=T1)

        campanas = conn.execute(
            "SELECT campaign_id, budget FROM v_meli_ads_campana_estado_actual ORDER BY campaign_id"
        ).fetchall()
        assert [(fila[0], fila[1]) for fila in campanas] == [("C1", Decimal("288.0000"))]
        anuncios = conn.execute(
            "SELECT item_id, ad_status FROM v_meli_ads_anuncio_estado_actual ORDER BY item_id"
        ).fetchall()
        assert anuncios == [("MLM1", "paused")]

        # Una corrida fallida de HOY no reemplaza la foto vigente...
        fallida = _run(conn, ok=False, finished=T2)
        _campana_estado(conn, fallida, campaign_id="C3", observed_at=T2)
        assert (
            conn.execute("SELECT count(*) FROM v_meli_ads_campana_estado_actual").fetchone()[0] == 1
        )

        # ...y un backfill tampoco mueve la foto (source distinto).
        backfill = _run(conn, source="meli_ads_backfill", finished=T3)
        _campana_estado(conn, backfill, campaign_id="C4", observed_at=T3)
        assert (
            conn.execute("SELECT count(*) FROM v_meli_ads_campana_estado_actual").fetchone()[0] == 1
        )

        # Una corrida nueva y completa de detalle si reemplaza la foto.
        corrida_3 = _run(conn, finished=T3)
        _campana_estado(conn, corrida_3, campaign_id="C1", budget="240", observed_at=T3)
        assert conn.execute(
            "SELECT budget FROM v_meli_ads_campana_estado_actual WHERE campaign_id = 'C1'"
        ).fetchone()[0] == Decimal("240.0000")


@_skip_db
def test_0106_solo_admin_descarta_propuestas():
    """El rol del evaluador no puede descartar (ni firmar) como el dueno."""
    with db_desde_template("orbit_meli_ads_rol", base=_test_dsn(), autocommit=True) as (conn, _):
        evaluacion_id = _evaluacion(conn)
        propuesta_id = _propuesta(conn, evaluacion_id, modo="live")

        conn.execute("SET ROLE app_decide")
        with pytest.raises(psycopg.errors.InsufficientPrivilege, match="app_admin"):
            conn.execute(
                "UPDATE meli_ads_propuesta SET estado = 'descartada', cerrada_el = %s,"
                " descartada_por = 'falso', descartada_hasta = %s WHERE id = %s",
                (T1, AYER, propuesta_id),
            )
        # El INSERT tampoco puede nacer descartado con un actor falso.
        with pytest.raises(psycopg.errors.InsufficientPrivilege, match="app_admin"):
            conn.execute(
                "INSERT INTO meli_ads_propuesta (tipo, nivel, entidad_id, modo, estado,"
                " titulo, accion_humana, resumen, moneda, snapshot_antes, valores_sugeridos,"
                " contexto, evaluacion_id, abierta_el, cerrada_el, descartada_por,"
                " descartada_hasta)"
                " VALUES ('incluir_publicacion', 'item', 'MLM9', 'live', 'descartada', 't',"
                " 'a', 'r', 'MXN', '{}', '{}', '{}', %s, %s, %s, 'falso', %s)",
                (evaluacion_id, T0, T1, AYER),
            )
        # El cierre que SI le toca al evaluador sigue permitido.
        conn.execute(
            "UPDATE meli_ads_propuesta SET estado = 'obsoleta', cerrada_el = %s,"
            " cierre_motivo = 'cambio_modo' WHERE id = %s",
            (T1, propuesta_id),
        )
        conn.execute("RESET ROLE")

        segunda = _propuesta(conn, evaluacion_id, modo="live")
        conn.execute("SET ROLE app_admin")
        conn.execute(
            "UPDATE meli_ads_propuesta SET estado = 'descartada', cerrada_el = %s,"
            " descartada_por = 'david', descartada_hasta = %s WHERE id = %s",
            (T1, AYER, segunda),
        )
        conn.execute("RESET ROLE")
        assert (
            conn.execute(
                "SELECT descartada_por FROM meli_ads_propuesta WHERE id = %s", (segunda,)
            ).fetchone()[0]
            == "david"
        )


@_skip_db
def test_0106_propuesta_transiciones_inmutabilidad_y_unica_abierta():
    with db_desde_template("orbit_meli_ads_prop", base=_test_dsn(), autocommit=True) as (conn, _):
        evaluacion_id = _evaluacion(conn)
        propuesta_id = _propuesta(conn, evaluacion_id)

        # Vocabulario cerrado.
        for columna, valor in (("tipo", "otro"), ("nivel", "ad"), ("modo", "off"), ("estado", "x")):
            columnas = {
                "tipo": "'subir_presupuesto'",
                "nivel": "'campaign'",
                "modo": "'shadow'",
                "estado": "'abierta'",
            }
            columnas[columna] = f"'{valor}'"
            with pytest.raises(psycopg.errors.CheckViolation):
                conn.execute(
                    "INSERT INTO meli_ads_propuesta (tipo, nivel, entidad_id, modo, estado,"
                    " titulo, accion_humana, resumen, moneda, snapshot_antes, valores_sugeridos,"
                    " contexto, evaluacion_id, abierta_el)"
                    f" VALUES ({columnas['tipo']}, {columnas['nivel']}, 'C9', {columnas['modo']},"
                    f" {columnas['estado']}, 't', 'a', 'r', 'MXN', '{{}}', '{{}}', '{{}}', %s, %s)",
                    (evaluacion_id, T0),
                )

        # Una sola abierta por (tipo, nivel, entidad, modo): shadow y live conviven.
        with pytest.raises(psycopg.errors.UniqueViolation):
            _propuesta(conn, evaluacion_id)
        live_id = _propuesta(conn, evaluacion_id, modo="live")
        assert live_id != propuesta_id

        # Columnas inmutables.
        with pytest.raises(psycopg.errors.RestrictViolation, match="inmutable"):
            conn.execute(
                "UPDATE meli_ads_propuesta SET entidad_id = 'C2' WHERE id = %s", (propuesta_id,)
            )
        with pytest.raises(psycopg.errors.RestrictViolation, match="inmutable"):
            conn.execute(
                "UPDATE meli_ads_propuesta SET dinero_en_juego = 999 WHERE id = %s", (propuesta_id,)
            )

        # Descartada exige sus tres columnas de cierre (transicion valida +
        # CHECK de coherencia).
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(
                "UPDATE meli_ads_propuesta SET estado = 'descartada' WHERE id = %s", (propuesta_id,)
            )
        conn.execute(
            "UPDATE meli_ads_propuesta SET estado = 'descartada', cerrada_el = %s,"
            " descartada_por = 'david', descartada_hasta = %s WHERE id = %s",
            (T1, AYER + timedelta(days=30), propuesta_id),
        )

        # Solo abierta -> aplicada_observada | descartada | obsoleta: una fila
        # ya cerrada no vuelve a moverse.
        with pytest.raises(psycopg.errors.RestrictViolation, match="transicion"):
            conn.execute(
                "UPDATE meli_ads_propuesta SET estado = 'obsoleta', cerrada_el = %s,"
                " cierre_motivo = 'condicion_ya_no_se_cumple' WHERE id = %s",
                (T1, propuesta_id),
            )

        # Medicion 14d: una sola vez y solo sobre aplicada_observada.
        # Medicion 14d: solo sobre una aplicada_observada y UNA vez. Medir en
        # la misma sentencia que cierra la propuesta esta prohibido (la
        # medicion exige 14 dias cerrados despues del cierre).
        with pytest.raises(psycopg.errors.RestrictViolation, match="medicion"):
            conn.execute(
                "UPDATE meli_ads_propuesta SET estado = 'aplicada_observada', cerrada_el = %s,"
                " cierre_motivo = 'aplicada', medicion_14d = '{}'::jsonb, medida_el = %s"
                " WHERE id = %s",
                (T1, T2, live_id),
            )
        conn.execute(
            "UPDATE meli_ads_propuesta SET estado = 'aplicada_observada', cerrada_el = %s,"
            " cierre_motivo = 'aplicada' WHERE id = %s",
            (T1, live_id),
        )
        with pytest.raises(psycopg.errors.RestrictViolation, match="medicion"):
            conn.execute(
                "UPDATE meli_ads_propuesta SET medicion_14d = '{\"ok\": 1}'::jsonb WHERE id = %s",
                (live_id,),
            )
        conn.execute(
            "UPDATE meli_ads_propuesta SET medicion_14d = '{\"ok\": 1}'::jsonb, medida_el = %s"
            " WHERE id = %s",
            (T2, live_id),
        )
        with pytest.raises(psycopg.errors.RestrictViolation, match="medicion"):
            conn.execute(
                "UPDATE meli_ads_propuesta SET medicion_14d = '{\"ok\": 2}'::jsonb, medida_el = %s"
                " WHERE id = %s",
                (T3, live_id),
            )
