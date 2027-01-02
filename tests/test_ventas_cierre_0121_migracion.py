"""VENTAS cierre: la migracion 0121 y su reversa.

Ida, reversa e ida sobre base vacia y con datos: vistas, funcion del trigger,
permisos y comentarios vuelven exactamente a su texto anterior, la sonda
distingue aplicada de no aplicada (tambien despues de la reversa) y el CHECK
ampliado de ledger_reatribucion, las ligas y su auditoria se conservan. El
candado del trigger y los roles de siempre se ejercitan con SET ROLE.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from psycopg import errors
from test_schema import _postgres_obligatorio_ausente

from tests.helpers.pg import db_con_migraciones

pytestmark = pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable ORBIT_TEST_DSN/localhost:5432",
)

_MIG = Path(__file__).resolve().parents[1] / "migrations"
IDA = (_MIG / "0121_ventas_cierre_datos.sql").read_text(encoding="utf-8")
REVERSA = (_MIG / "0121_reversa_ventas_cierre_datos.sql").read_text(encoding="utf-8")
SONDA = (
    next(linea for linea in IDA.splitlines()[:10] if linea.startswith("-- sonda-aplicada:"))
    .split("-- sonda-aplicada:", 1)[1]
    .strip()
    .rstrip(";")
)

_VIEWS = ("v_target_margen_plataforma", "v_economia_producto")
_ROLES = ("app_read", "app_ingest", "app_decide", "app_admin")
_CHECK = (
    "SELECT pg_get_constraintdef(oid) FROM pg_constraint"
    " WHERE conrelid = 'public.ledger_reatribucion'::regclass"
    "   AND conname = 'ledger_reatribucion_un_cambio'"
)


def _estado(conn) -> dict:
    """Retrato comparable: vistas, funcion, permisos y comentarios."""
    estado: dict = {}
    for vista in _VIEWS:
        estado[f"viewdef:{vista}"] = conn.execute(
            "SELECT pg_get_viewdef(%s::regclass)", (vista,)
        ).fetchone()[0]
        estado[f"columnas:{vista}"] = conn.execute(
            "SELECT array_agg(attname::text || ':' || format_type(atttypid, atttypmod)"
            "                  ORDER BY attnum)"
            " FROM pg_attribute WHERE attrelid = %s::regclass AND attnum > 0"
            "  AND NOT attisdropped",
            (vista,),
        ).fetchone()[0]
        estado[f"comentario:{vista}"] = conn.execute(
            "SELECT obj_description(%s::regclass)", (vista,)
        ).fetchone()[0]
        estado[f"select:{vista}"] = [
            conn.execute("SELECT has_table_privilege(%s, %s, 'SELECT')", (rol, vista)).fetchone()[0]
            for rol in _ROLES
        ]
    estado["funcdef"] = conn.execute(
        "SELECT pg_get_functiondef('public.ledger_solo_reatribuye()'::regprocedure)"
    ).fetchone()[0]
    estado["comentario:funcion"] = conn.execute(
        "SELECT obj_description('public.ledger_solo_reatribuye()'::regprocedure, 'pg_proc')"
    ).fetchone()[0]
    estado["comentario:prohibir_mutacion"] = conn.execute(
        "SELECT obj_description('prohibir_mutacion()'::regprocedure, 'pg_proc')"
    ).fetchone()[0]
    estado["dueno:funcion"] = conn.execute(
        "SELECT proowner::regrole::text FROM pg_proc"
        " WHERE oid = 'public.ledger_solo_reatribuye()'::regprocedure"
    ).fetchone()[0]
    estado["execute:funcion"] = [
        conn.execute(
            "SELECT has_function_privilege(%s, 'public.ledger_solo_reatribuye()', 'EXECUTE')",
            (rol,),
        ).fetchone()[0]
        for rol in _ROLES
    ]
    return estado


def _siembra(conn) -> tuple[int, int, int]:
    run = conn.execute("INSERT INTO ingest_run (source) VALUES ('t') RETURNING id").fetchone()[0]
    pid = conn.execute(
        "INSERT INTO product (odoo_sku, name) VALUES ('SKU-0121', 'SKU-0121') RETURNING id"
    ).fetchone()[0]
    eid = _venta_sin_producto(conn, run, "702-0121")
    return pid, eid, run


def _venta_sin_producto(conn, run: int, orden: str) -> int:
    return conn.execute(
        "INSERT INTO ledger_event (platform, kind, event_date, order_id, quantity, amount,"
        " amount_currency, ingest_run_id, source_event_id)"
        " VALUES ('amazon_mx', 'sale', '2026-12-01', %s, 1, 100.00, 'MXN', %s, %s)"
        " RETURNING id",
        (orden, run, f"amazon|sale|{orden}"),
    ).fetchone()[0]


def _liga_como_ingest(conn, eid: int, pid: int, run_id: int) -> None:
    conn.execute("SET ROLE app_ingest")
    try:
        conn.execute("SELECT set_config('orbit.ingest_run_id', %s, false)", (str(run_id),))
        conn.execute("UPDATE ledger_event SET product_id = %s WHERE id = %s", (pid, eid))
    finally:
        conn.execute("RESET ROLE")


def _auditoria(conn) -> list[tuple]:
    return conn.execute(
        "SELECT ledger_event_id, product_antes, product_despues FROM ledger_reatribucion"
        " ORDER BY id"
    ).fetchall()


def test_sonda_ida_reversa_ida_sobre_base_vacia():
    with db_con_migraciones("orbit_0121_vacia", limite=120) as (conn, _dsn):
        conn.execute("SET TIME ZONE 'UTC'")
        antes = _estado(conn)
        check_antes = conn.execute(_CHECK).fetchone()[0]
        assert conn.execute(SONDA).fetchone()[0] is False

        conn.execute(IDA)
        assert conn.execute(SONDA).fetchone()[0] is True
        tras_ida = _estado(conn)
        assert tras_ida != antes
        assert "TG_RELID" in tras_ida["funcdef"]
        assert conn.execute(_CHECK).fetchone()[0] != check_antes
        assert (
            "(product_antes IS NULL) AND (product_despues IS NOT NULL)"
            in conn.execute(_CHECK).fetchone()[0]
        )

        conn.execute(REVERSA)
        assert conn.execute(SONDA).fetchone()[0] is False
        assert _estado(conn) == antes
        # el CHECK ampliado se conserva igual que las ligas y la auditoria
        assert (
            "(product_antes IS NULL) AND (product_despues IS NOT NULL)"
            in conn.execute(_CHECK).fetchone()[0]
        )

        conn.execute(IDA)
        assert conn.execute(SONDA).fetchone()[0] is True
        assert _estado(conn) == tras_ida


def test_con_datos_la_liga_conserva_auditoria_y_la_reversa_devuelve_el_candado():
    with db_con_migraciones("orbit_0121_datos", limite=120) as (conn, _dsn):
        conn.execute("SET TIME ZONE 'UTC'")
        pid, eid, run = _siembra(conn)
        antes = _estado(conn)
        assert conn.execute(SONDA).fetchone()[0] is False

        conn.execute(IDA)
        tras_ida = _estado(conn)
        _liga_como_ingest(conn, eid, pid, run)
        assert (
            conn.execute("SELECT product_id FROM ledger_event WHERE id = %s", (eid,)).fetchone()[0]
            == pid
        )
        assert _auditoria(conn) == [(eid, None, pid)]

        conn.execute(REVERSA)
        assert conn.execute(SONDA).fetchone()[0] is False
        assert _estado(conn) == antes
        # la liga y su auditoria siguen puestas; el candado viejo ya no liga
        assert (
            conn.execute("SELECT product_id FROM ledger_event WHERE id = %s", (eid,)).fetchone()[0]
            == pid
        )
        assert _auditoria(conn) == [(eid, None, pid)]
        otra = _venta_sin_producto(conn, run, "702-0122")
        with pytest.raises(errors.RestrictViolation):
            conn.execute("UPDATE ledger_event SET product_id = %s WHERE id = %s", (pid, otra))

        conn.execute(IDA)
        assert _estado(conn) == tras_ida
        conn.execute("SELECT set_config('orbit.ingest_run_id', %s, false)", (str(run),))
        conn.execute("UPDATE ledger_event SET product_id = %s WHERE id = %s", (pid, otra))
        assert _auditoria(conn) == [(eid, None, pid), (otra, None, pid)]


def test_candado_del_trigger_y_roles():
    with db_con_migraciones("orbit_0121_trg", limite=120) as (conn, _dsn):
        conn.execute("SET TIME ZONE 'UTC'")
        conn.execute(IDA)
        pid, eid, run = _siembra(conn)
        otro = conn.execute(
            "INSERT INTO product (odoo_sku, name) VALUES ('SKU-0121-B', 'SKU-0121-B') RETURNING id"
        ).fetchone()[0]
        cargo = conn.execute(
            "INSERT INTO ledger_event (platform, kind, event_date, order_id, amount,"
            " amount_currency, fee_type, ingest_run_id, source_event_id)"
            " VALUES ('amazon_mx', 'fee', '2026-12-01', '702-0121', -10.00, 'MXN',"
            " 'referral_fee', %s, 'amazon|finance|fee|702-0121') RETURNING id",
            (run,),
        ).fetchone()[0]
        meli = conn.execute(
            "INSERT INTO ledger_event (platform, kind, event_date, order_id, product_id,"
            " quantity, amount, amount_currency, ingest_run_id, source_event_id)"
            " VALUES ('meli', 'sale', '2026-12-01', 'MLM-0121', %s, 1, 100.00, 'MXN', %s,"
            " 'meli|sale|MLM-0121') RETURNING id",
            (pid, run),
        ).fetchone()[0]

        # lo que sigue inmutable o fuera de la regla se rechaza
        with pytest.raises(errors.RestrictViolation):
            conn.execute("UPDATE ledger_event SET amount = amount + 1 WHERE id = %s", (eid,))
        with pytest.raises(errors.RestrictViolation):
            conn.execute("UPDATE ledger_event SET product_id = %s WHERE id = %s", (pid, cargo))
        with pytest.raises(errors.RestrictViolation):
            conn.execute("UPDATE ledger_event SET product_id = %s WHERE id = %s", (otro, meli))
        with pytest.raises(errors.RestrictViolation):
            conn.execute("UPDATE ledger_event SET product_id = NULL WHERE id = %s", (meli,))
        assert _auditoria(conn) == []

        # sin producto -> producto (regla nueva) y luego producto -> producto
        # en Amazon (la vieja): las dos por el trigger y con rastro
        conn.execute("SELECT set_config('orbit.ingest_run_id', %s, false)", (str(run),))
        conn.execute("UPDATE ledger_event SET product_id = %s WHERE id = %s", (pid, eid))
        conn.execute("UPDATE ledger_event SET product_id = %s WHERE id = %s", (otro, eid))
        assert _auditoria(conn) == [(eid, None, pid), (eid, pid, otro)]

        # app_ingest liga (NULL -> producto) por el trigger y no fabrica auditoria
        nueva = _venta_sin_producto(conn, run, "702-0123")
        _liga_como_ingest(conn, nueva, pid, run)
        assert (
            conn.execute("SELECT product_id FROM ledger_event WHERE id = %s", (nueva,)).fetchone()[
                0
            ]
            == pid
        )
        conn.execute("SET ROLE app_ingest")
        try:
            with pytest.raises(errors.InsufficientPrivilege):
                conn.execute("UPDATE ledger_event SET amount = 1 WHERE id = %s", (eid,))
            with pytest.raises(errors.InsufficientPrivilege):
                conn.execute(
                    "INSERT INTO ledger_reatribucion (ledger_event_id, product_antes,"
                    " product_despues) VALUES (%s, NULL, %s)",
                    (eid, pid),
                )
        finally:
            conn.execute("RESET ROLE")
        assert _auditoria(conn) == [(eid, None, pid), (eid, pid, otro), (nueva, None, pid)]

        # EXECUTE es solo del dueno: PUBLIC ya no la tiene
        for rol in ("app_read", "app_ingest", "app_decide"):
            assert not conn.execute(
                "SELECT has_function_privilege(%s, 'public.ledger_solo_reatribuye()', 'EXECUTE')",
                (rol,),
            ).fetchone()[0]
        # las vistas las leen los roles de siempre
        for rol in ("app_read", "app_ingest", "app_decide", "app_admin"):
            conn.execute(f"SET ROLE {rol}")
            try:
                for vista in _VIEWS:
                    conn.execute(f"SELECT count(*) FROM {vista}").fetchone()
            finally:
                conn.execute("RESET ROLE")
        # con EXECUTE de sobra (dueno), en otra tabla TG_RELID la frena
        conn.execute(
            "CREATE TABLE copia_ledger (id BIGINT, kind ledger_kind, platform platform,"
            " product_id BIGINT)"
        )
        conn.execute("INSERT INTO copia_ledger VALUES (1, 'sale', 'amazon_mx', NULL)")
        conn.execute(
            "CREATE TRIGGER copia_se_reatribuye BEFORE UPDATE ON copia_ledger"
            " FOR EACH ROW EXECUTE FUNCTION public.ledger_solo_reatribuye()"
        )
        with pytest.raises(errors.RestrictViolation):
            conn.execute("UPDATE copia_ledger SET product_id = %s WHERE id = 1", (pid,))
        assert len(_auditoria(conn)) == 3
