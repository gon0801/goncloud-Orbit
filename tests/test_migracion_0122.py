"""Migracion `0122_precio_salto_motivo.sql` (ARREGLOS 05, punto 11).

`precio_salto` es el ledger append-only de los cambios en vivo que `aplicar`
salta (`precio_vivo_distinto`, `ya_aplicado`, `en_promocion`, ...): el motivo
queda guardado, una fila por (decision, corrida), con el vocabulario cerrado
en espejo con `app/precio/corrida.py::MOTIVOS_SALTO_PRECIO`. Cubre tambien la
frontera de roles (solo `app_decide` escribe) y la reversa.
"""

from __future__ import annotations

from pathlib import Path

import psycopg
import pytest
from test_schema import _postgres_obligatorio_ausente

from tests.helpers.pg import db_desde_template

_skip_db = pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN",
)

RAIZ = Path(__file__).resolve().parents[1]
REVERSA = (RAIZ / "migrations" / "0122_reversa_precio_salto_motivo.sql").read_text(encoding="utf-8")


@_skip_db
def _semilla(conn, sku: str = "SKU-122") -> tuple[int, int]:
    """(decision_id, corrida_id) minimos: listing + config + corrida + decision."""
    producto = conn.execute(
        "INSERT INTO product (odoo_sku, name) VALUES (%s, 'Prod 122') RETURNING id", (sku,)
    ).fetchone()[0]
    listing = conn.execute(
        "INSERT INTO listing (product_id, platform, external_id, seller_sku)"
        " VALUES (%s, 'amazon_mx', %s, %s) RETURNING id",
        (producto, f"B0{sku[-7:]}", sku),
    ).fetchone()[0]
    corrida = conn.execute(
        "INSERT INTO precio_corrida (platform, fecha, owner, config_version_id, modo_global)"
        " SELECT 'amazon_mx', (now() AT TIME ZONE 'UTC')::date, 'tdd', id, 'shadow'"
        " FROM config_version ORDER BY id DESC LIMIT 1"
        " RETURNING id"
    ).fetchone()[0]
    conn.execute(
        "INSERT INTO precio_goal (listing_id, platform, margen_goal_pct, mode,"
        " valid_from, creado_por, go_literal)"
        " VALUES (%s, 'amazon_mx', 0.30, 'live', '2026-09-01', 'tdd', 'GO-TDD')",
        (listing,),
    )
    decision = conn.execute(
        "INSERT INTO precio_decision (listing_id, platform, resultado, mode, goal,"
        " m_actual, p_actual, p_actual_currency, p_objetivo, p_objetivo_currency,"
        " p_aplicado, p_aplicado_currency, i_valor, i_currency, c_valor, c_currency,"
        " f_valor, f_currency, l_valor, l_currency, r_valor, r_currency,"
        " l_origen, verificacion, corrida_id)"
        " VALUES (%s, 'amazon_mx', 'subir', 'live', 0.30, 0.25,"
        " 100.00, 'MXN', 110.00, 'MXN', 110.00, 'MXN',"
        " 10.00, 'MXN', 20.00, 'MXN', 12.00, 'MXN', 5.00, 'MXN', 8.00, 'MXN',"
        " 'politica', 'cotizada', %s)"
        " RETURNING id",
        (listing, corrida),
    ).fetchone()[0]
    return decision, corrida


@_skip_db
def test_0122_espejo_de_vocabulario_y_una_fila_por_corrida():
    """Cada motivo del espejo de Python lo acepta el CHECK vivo; uno fuera de
    el lo rechaza; repetir (decision, corrida) no duplica (ON CONFLICT)."""
    from app.precio.corrida import MOTIVOS_SALTO_PRECIO

    with db_desde_template("orbit_0122", autocommit=True) as (conn, _dsn):
        assert conn.execute("SELECT to_regclass('public.precio_salto')").fetchone()[0] is not None
        for n, motivo in enumerate(sorted(MOTIVOS_SALTO_PRECIO)):
            decision, corrida = _semilla(conn, sku=f"SKU-122-{n}")
            conn.execute(
                "INSERT INTO precio_salto (decision_id, corrida_id, motivo, detalle)"
                " VALUES (%s, %s, %s, %s)",
                (decision, corrida, motivo, None),
            )
        total = conn.execute(
            "SELECT count(*) FROM precio_salto WHERE motivo = ANY(%s)",
            (sorted(MOTIVOS_SALTO_PRECIO),),
        ).fetchone()[0]
        assert total == len(MOTIVOS_SALTO_PRECIO), "el espejo y el CHECK viven distintos"
        decision, corrida = _semilla(conn, sku="SKU-122-X")
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(
                "INSERT INTO precio_salto (decision_id, corrida_id, motivo)"
                " VALUES (%s, %s, 'motivo_inventado')",
                (decision, corrida),
            )
        conn.execute(
            "INSERT INTO precio_salto (decision_id, corrida_id, motivo, detalle)"
            " VALUES (%s, %s, 'ya_aplicado', %s)"
            " ON CONFLICT (decision_id, corrida_id) DO NOTHING",
            (decision, corrida, "ya_aplicado"),
        )
        conn.execute(
            "INSERT INTO precio_salto (decision_id, corrida_id, motivo, detalle)"
            " VALUES (%s, %s, 'ya_aplicado', %s)"
            " ON CONFLICT (decision_id, corrida_id) DO NOTHING",
            (decision, corrida, "ya_aplicado"),
        )
        duplicados = conn.execute(
            "SELECT count(*) FROM precio_salto WHERE decision_id = %s", (decision,)
        ).fetchone()[0]
        assert duplicados == 1, "el reintento del mismo dia duplico"


@_skip_db
def test_0122_append_only_y_roles():
    """Nadie actualiza ni borra; escribe solo app_decide; app_read lee."""
    with db_desde_template("orbit_0122_ro", autocommit=True) as (conn, _dsn):
        decision, corrida = _semilla(conn)
        salto = conn.execute(
            "INSERT INTO precio_salto (decision_id, corrida_id, motivo)"
            " VALUES (%s, %s, 'en_promocion') RETURNING id",
            (decision, corrida),
        ).fetchone()[0]
        decision_2, corrida_2 = _semilla(conn, sku="SKU-122-B")
        with pytest.raises(psycopg.errors.RestrictViolation):
            conn.execute("UPDATE precio_salto SET motivo = 'ya_aplicado' WHERE id = %s", (salto,))
        with pytest.raises(psycopg.errors.RestrictViolation):
            conn.execute("DELETE FROM precio_salto WHERE id = %s", (salto,))
        conn.execute("SET ROLE app_decide")
        try:
            conn.execute(
                "INSERT INTO precio_salto (decision_id, corrida_id, motivo)"
                " VALUES (%s, %s, 'ya_aplicado')",
                (decision_2, corrida_2),
            )
        finally:
            conn.execute("RESET ROLE")
        conn.execute("SET ROLE app_read")
        try:
            assert conn.execute("SELECT count(*) FROM precio_salto").fetchone()[0] == 2
        finally:
            conn.execute("RESET ROLE")
        conn.execute("SET ROLE app_ingest")
        try:
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(
                    "INSERT INTO precio_salto (decision_id, corrida_id, motivo)"
                    " VALUES (%s, %s, 'ya_aplicado')",
                    (decision, corrida),
                )
        finally:
            conn.execute("RESET ROLE")


@_skip_db
def test_0122_reversa_deja_la_tabla_fuera():
    """La reversa probada en copia: `precio_salto` deja de existir."""
    with db_desde_template("orbit_0122_rev", autocommit=True) as (conn, _dsn):
        assert conn.execute("SELECT to_regclass('public.precio_salto')").fetchone()[0] is not None
        conn.execute(REVERSA)
        assert conn.execute("SELECT to_regclass('public.precio_salto')").fetchone()[0] is None
