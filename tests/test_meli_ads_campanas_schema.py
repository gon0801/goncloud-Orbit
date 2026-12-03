"""MELI CAMPANAS 01 (0107): el CHECK de tipos y su reversa.

- La sonda `-- sonda-aplicada:` va en la primera linea y no hay BEGIN/COMMIT
  (la aplica `tools/despliegue/desplegar.sh` en una sola transaccion).
- Un tipo nuevo se inserta; uno inventado se rechaza.
- La reversa vuelve al CHECK de 4 tipos sin filas nuevas, y falla con un
  mensaje claro si ya existen propuestas de los tipos nuevos.
"""

from __future__ import annotations

from pathlib import Path

import psycopg
import pytest
from helpers.pg import db_desde_template, dsn_base, pg_disponible
from psycopg.types.json import Json

RAIZ = Path(__file__).resolve().parent.parent
MIGRACION = RAIZ / "migrations" / "0107_meli_campanas_01.sql"
REVERSA = RAIZ / "migrations" / "0107_reversa_meli_campanas_01.sql"

_skip_db = pytest.mark.skipif(
    not pg_disponible(), reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432"
)


def _test_dsn() -> str:
    return dsn_base()


def _evaluacion(conn: psycopg.Connection) -> int:
    return conn.execute(
        "INSERT INTO meli_ads_evaluacion (fecha_corte, decided_at, modo, politica, entrada,"
        " resultado) VALUES (DATE '2026-11-28', now(), 'shadow', 'meli_ads_v1', '{}', '{}')"
        " RETURNING id"
    ).fetchone()[0]


def _propuesta(conn: psycopg.Connection, tipo: str, evaluacion_id: int) -> int | None:
    return conn.execute(
        "INSERT INTO meli_ads_propuesta (tipo, nivel, entidad_id, modo, estado, titulo,"
        " accion_humana, resumen, moneda, snapshot_antes, valores_sugeridos, contexto,"
        " evaluacion_id, abierta_el)"
        " VALUES (%s, 'item', 'MLM1', 'shadow', 'abierta', 't', 'a', 'r', 'MXN', %s, %s, %s,"
        " %s, now()) RETURNING id",
        (tipo, Json({}), Json({}), Json({}), evaluacion_id),
    ).fetchone()[0]


def test_0107_sonda_y_sin_transaccion_propia():
    primera = MIGRACION.read_text(encoding="utf-8").splitlines()[0]
    assert primera.startswith("-- sonda-aplicada: SELECT ")
    texto = MIGRACION.read_text(encoding="utf-8")
    assert "BEGIN;" not in texto and "COMMIT;" not in texto


@_skip_db
def test_0107_inserta_tipo_nuevo_y_rechaza_inventado():
    with db_desde_template("orbit_mc_0107", base=_test_dsn(), autocommit=True) as (conn, _):
        sonda = MIGRACION.read_text(encoding="utf-8").splitlines()[0].split(":", 1)[1].strip()
        assert conn.execute(sonda).fetchone()[0] is True
        evaluacion = _evaluacion(conn)
        for tipo in ("mover_campana", "iniciar_prueba", "terminar_prueba"):
            assert _propuesta(conn, tipo, evaluacion) is not None
        with pytest.raises(psycopg.errors.CheckViolation):
            _propuesta(conn, "tipo_inventado", evaluacion)


@_skip_db
def test_0107_reversa_falla_clara_con_filas_nuevas():
    with db_desde_template("orbit_mc_0107_rev", base=_test_dsn(), autocommit=True) as (conn, _):
        evaluacion = _evaluacion(conn)
        _propuesta(conn, "mover_campana", evaluacion)
        with pytest.raises(psycopg.errors.RestrictViolation, match="reversa 0107"):
            conn.execute(REVERSA.read_text(encoding="utf-8"))


@_skip_db
def test_0107_reversa_vuelve_atras_sin_filas_nuevas_y_es_reapplicable():
    with db_desde_template("orbit_mc_0107_ok", base=_test_dsn(), autocommit=True) as (conn, _):
        conn.execute(REVERSA.read_text(encoding="utf-8"))
        definicion = conn.execute(
            "SELECT pg_get_constraintdef(oid) FROM pg_constraint"
            " WHERE conrelid = 'public.meli_ads_propuesta'::regclass"
            " AND conname = 'meli_ads_propuesta_tipo_check'"
        ).fetchone()[0]
        assert "mover_campana" not in definicion
        evaluacion = _evaluacion(conn)
        with pytest.raises(psycopg.errors.CheckViolation):
            _propuesta(conn, "mover_campana", evaluacion)
        conn.execute(MIGRACION.read_text(encoding="utf-8"))
        assert _propuesta(conn, "mover_campana", evaluacion) is not None
