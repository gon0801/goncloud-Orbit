"""Tests de la migracion 0117 (VENTAS 01 A1.1) y de la exclusión de reversas.

Cubre lo que pide el plan aprobado en el diseno 1, 2, 3 y 6:

- la convencion de signos nueva: una venta nunca es reversa, un cargo positivo
  solo entra con `es_reversa`, un cargo negativo entra y el monto cero sigue
  admitido como hoy;
- `v_ledger_vigente`: sin filas de presencia el evento esta, la ultima fila
  `ausente` lo saca y un `presente` posterior lo devuelve;
- las tres tablas nuevas (`ledger_presencia_evento`, `ledger_venta_desglose`,
  `ledger_copia`) son append-only: UPDATE, DELETE y TRUNCATE fallan;
- permisos por rol real: todos leen, `app_ingest` inserta en las tres tablas y
  en `ledger_event` con `es_reversa`;
- ida, reversa e ida otra vez dejan el esquema igual, sobre base vacia y sobre
  una base con filas; la reversa aborta sin borrar eventos si ya hay filas
  `es_reversa`;
- una devolucion de envio (cargo `shipping_fee` con `es_reversa`) no cambia la
  muestra de costo de envio que escribe `app.envio_muestras`.
"""

from __future__ import annotations

import contextlib
import os
import re
import socket
from datetime import date
from decimal import Decimal
from pathlib import Path

import psycopg
import pytest
from psycopg import sql as pgsql
from test_schema import _postgres_obligatorio_ausente

from tests.helpers.pg import (
    MIGRATIONS_DIR,
    db_desde_template,
    dsn_base,
    dsn_de_db,
    migraciones_canonicas,
)

_skip_db = pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)

IDA = MIGRATIONS_DIR / "0117_ventas_a1_ledger.sql"
REVERSA = MIGRATIONS_DIR / "0117_reversa_ventas_a1_ledger.sql"


@contextlib.contextmanager
def _db_0117(prefijo: str):
    """DB temporal con la cadena hasta 0117, sin la 0118 (los ciclos de 0117
    van sin la cuenta y la fraccion nuevos)."""
    nombre = f"{prefijo}_{socket.gethostname().lower().replace('-', '_')}_{os.getpid()}"
    base = dsn_base()
    admin = psycopg.connect(base, autocommit=True)
    conn = None
    try:
        admin.execute(pgsql.SQL("DROP DATABASE IF EXISTS {}").format(pgsql.Identifier(nombre)))
        admin.execute(pgsql.SQL("CREATE DATABASE {}").format(pgsql.Identifier(nombre)))
        conn = psycopg.connect(base.rsplit("/", 1)[0] + f"/{nombre}", autocommit=True)
        conn.execute("SET TIME ZONE 'UTC'")
        for ruta in migraciones_canonicas():
            if not (ruta.name[:4].isdigit() and int(ruta.name[:4]) >= 118):
                conn.execute(ruta.read_text(encoding="utf-8"))
        yield conn
    finally:
        with contextlib.suppress(Exception):
            conn.close()
        admin.execute(
            pgsql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(pgsql.Identifier(nombre))
        )
        admin.close()


ROLES = ("app_read", "app_ingest", "app_decide", "app_admin")
DIA = date(2026, 12, 1)
_SIN_RELOJ = re.compile(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}(?:\.\d+)?\+00")


def _sql(ruta: Path) -> str:
    assert ruta.exists(), f"falta la migracion {ruta.name}"
    return ruta.read_text(encoding="utf-8")


def _sonda() -> str:
    """La primera linea `-- sonda-aplicada:` de las primeras 10, como la lee el instalador."""
    for linea in _sql(IDA).splitlines()[:10]:
        if linea.startswith("-- sonda-aplicada:"):
            return linea.split("-- sonda-aplicada:", 1)[1].strip().rstrip(";")
    raise AssertionError("0117 sin cabecera '-- sonda-aplicada:'")


def _sonda_da(conn) -> bool:
    return conn.execute(_sonda()).fetchone() == (True,)


def _run(conn, source: str = "ventas_a1") -> int:
    return conn.execute(
        "INSERT INTO ingest_run (source) VALUES (%s) RETURNING id", (source,)
    ).fetchone()[0]


def _evento(
    conn,
    run: int,
    *,
    kind: str = "sale",
    platform: str = "amazon_mx",
    amount: str = "100",
    moneda: str = "MXN",
    order_id: str | None = None,
    fee_type: str | None = None,
    source: str | None = None,
    reversa: bool = False,
    dia: date = DIA,
) -> int:
    return conn.execute(
        "INSERT INTO ledger_event (platform, kind, event_date, order_id, amount,"
        " amount_currency, fee_type, source_event_id, ingest_run_id, es_reversa)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (
            platform,
            kind,
            dia,
            order_id,
            Decimal(amount),
            moneda,
            fee_type,
            source,
            run,
            reversa,
        ),
    ).fetchone()[0]


def _presencia(conn, evento: int, estado: str, run: int) -> None:
    conn.execute(
        "INSERT INTO ledger_presencia_evento (ledger_event_id, estado, ingest_run_id)"
        " VALUES (%s, %s, %s)",
        (evento, estado, run),
    )


def _desglose(conn, evento: int, run: int) -> None:
    conn.execute(
        "INSERT INTO ledger_venta_desglose (ledger_event_id, articulo, envio_cobrado,"
        " moneda, articulo_original, envio_cobrado_original, moneda_original,"
        " ingest_run_id) VALUES (%s, 100, 0, 'MXN', 100, 0, 'MXN', %s)",
        (evento, run),
    )


def _copia(conn, run: int, *, grupo: str = "amazon", filas: int = 3) -> None:
    conn.execute(
        "INSERT INTO ledger_copia (ingest_run_id, grupo, filas_leidas, max_created_at)"
        " VALUES (%s, %s, %s, now())",
        (run, grupo, filas),
    )


def _vigentes(conn) -> set[int]:
    return {fila[0] for fila in conn.execute("SELECT id FROM v_ledger_vigente").fetchall()}


def _columnas(conn, relacion: str) -> list[tuple]:
    return conn.execute(
        "SELECT column_name, data_type FROM information_schema.columns"
        " WHERE table_schema = 'public' AND table_name = %s ORDER BY ordinal_position",
        (relacion,),
    ).fetchall()


# ---------------------------------------------------------------------------
# 1 y 2. Convencion de signos y es_reversa
# ---------------------------------------------------------------------------


@_skip_db
def test_0117_una_venta_con_es_reversa_viola_la_base():
    with db_desde_template("orbit_a1_venta_rev", autocommit=True) as (conn, _dsn):
        run = _run(conn)
        with pytest.raises(psycopg.errors.CheckViolation, match="ledger_convencion_signos"):
            _evento(conn, run, kind="sale", amount="100", source="v|rev", reversa=True)
        assert conn.execute("SELECT count(*) FROM ledger_event").fetchone()[0] == 0


@_skip_db
def test_0117_cargo_positivo_sin_es_reversa_viola_y_con_es_reversa_entra():
    with db_desde_template("orbit_a1_cargo_pos", autocommit=True) as (conn, _dsn):
        run = _run(conn)
        with pytest.raises(psycopg.errors.CheckViolation, match="ledger_convencion_signos"):
            _evento(conn, run, kind="fee", amount="50", fee_type="Commission", source="f|pos")
        assert conn.execute("SELECT count(*) FROM ledger_event").fetchone()[0] == 0

        reversa = _evento(
            conn,
            run,
            kind="fee",
            amount="50",
            fee_type="Commission",
            source="f|rev",
            reversa=True,
        )
        negativo = _evento(
            conn, run, kind="fee", amount="-50", fee_type="Commission", source="f|neg"
        )
        cero = _evento(conn, run, kind="fee", amount="0", fee_type="Commission", source="f|cero")
        # El monto cero de un cargo sigue admitido, como decia el CHECK anterior.
        assert len({reversa, negativo, cero}) == 3

        idos = {
            fila[0]: fila[1]
            for fila in conn.execute("SELECT id, es_reversa FROM ledger_event").fetchall()
        }
        assert idos == {reversa: True, negativo: False, cero: False}


@_skip_db
def test_0117_reversa_no_oculta_la_comision_provisional():
    """VENTAS 01 A2: v_ledger_cargo lee lo vigente (las ausencias las marca la
    ingesta), incluye las reversas y ya no filtra fee_estimate: una provisional
    solo desaparece si la fuente la borra, no por existir una real del pedido."""
    with db_desde_template("orbit_a1_provisional", autocommit=True) as (conn, _dsn):
        run = _run(conn)
        provisional = _evento(
            conn,
            run,
            kind="fee",
            amount="-100",
            fee_type="Commission",
            order_id="a1-prov",
            source="amazon|fee_estimate|referral_fee|a1-prov",
        )
        reversa = _evento(
            conn,
            run,
            kind="fee",
            amount="40",
            fee_type="Commission",
            order_id="a1-prov",
            source="amazon|finance|fee|a1-prov|SKU|Commission|reversa",
            reversa=True,
        )
        cargos = {fila[0] for fila in conn.execute("SELECT id FROM v_ledger_cargo").fetchall()}
        assert provisional in cargos, "la provisional sigue sin la real"
        assert reversa in cargos, "A2 incluye la reversa con su signo real"

        real = _evento(
            conn,
            run,
            kind="fee",
            amount="-100",
            fee_type="Commission",
            order_id="a1-prov",
            source="amazon|finance|fee|a1-prov|SKU|Commission",
        )
        cargos = {fila[0] for fila in conn.execute("SELECT id FROM v_ledger_cargo").fetchall()}
        assert provisional in cargos, "sin ausencia en la fuente la provisional sigue contando"
        assert real in cargos


# ---------------------------------------------------------------------------
# 1. v_ledger_vigente
# ---------------------------------------------------------------------------


@_skip_db
def test_0117_v_ledger_vigente_sigue_la_ultima_fila_de_presencia():
    with db_desde_template("orbit_a1_vigente", autocommit=True) as (conn, _dsn):
        run1 = _run(conn, "a1_vig_1")
        e1 = _evento(conn, run1, kind="sale", source="v|e1")
        e2 = _evento(conn, run1, kind="sale", source="v|e2")

        assert _columnas(conn, "v_ledger_vigente") == _columnas(conn, "ledger_event")
        assert _vigentes(conn) == {e1, e2}, "sin filas de presencia el evento esta"

        _presencia(conn, e1, "ausente", run1)
        assert _vigentes(conn) == {e2}, "la ultima fila ausente saca al evento"

        run2 = _run(conn, "a1_vig_2")
        _presencia(conn, e1, "presente", run2)
        assert _vigentes(conn) == {e1, e2}, "presente despues de ausente lo devuelve"

        run3 = _run(conn, "a1_vig_3")
        _presencia(conn, e1, "ausente", run3)
        assert _vigentes(conn) == {e2}, "manda la fila de mayor id"


# ---------------------------------------------------------------------------
# 3. Las tablas nuevas son append-only
# ---------------------------------------------------------------------------


@_skip_db
def test_0117_tablas_nuevas_rechazan_update_delete_y_truncate():
    with db_desde_template("orbit_a1_append", autocommit=True) as (conn, _dsn):
        run = _run(conn)
        evento = _evento(conn, run, kind="sale", source="v|a")
        _presencia(conn, evento, "ausente", run)
        _desglose(conn, evento, run)
        _copia(conn, run)

        prohibidas = (
            "UPDATE ledger_presencia_evento SET estado = 'presente'",
            "DELETE FROM ledger_presencia_evento",
            "TRUNCATE ledger_presencia_evento",
            "UPDATE ledger_venta_desglose SET articulo = 101",
            "DELETE FROM ledger_venta_desglose",
            "TRUNCATE ledger_venta_desglose",
            "UPDATE ledger_copia SET filas_leidas = 4",
            "DELETE FROM ledger_copia",
            "TRUNCATE ledger_copia",
        )
        for sql in prohibidas:
            with pytest.raises(psycopg.errors.RestrictViolation, match="APPEND-ONLY"):
                conn.execute(sql)


# ---------------------------------------------------------------------------
# 3. Permisos por rol real
# ---------------------------------------------------------------------------


@_skip_db
def test_0117_roles_leer_por_todos_y_app_ingest_inserta():
    with db_desde_template("orbit_a1_roles", autocommit=True) as (conn, _dsn):
        run = _run(conn)
        evento = _evento(conn, run, kind="sale", order_id="a1-rol", source="v|rol")
        _evento(conn, run, kind="fee", amount="-10", fee_type="Commission", source="f|rol")
        _presencia(conn, evento, "presente", run)
        _desglose(conn, evento, run)
        _copia(conn, run)

        for rol in ROLES:
            conn.execute(f"SET ROLE {rol}")
            try:
                for tabla in (
                    "ledger_presencia_evento",
                    "ledger_venta_desglose",
                    "ledger_copia",
                    "v_ledger_vigente",
                    "v_ledger_cargo",
                ):
                    assert conn.execute(f"SELECT count(*) FROM {tabla}").fetchone()[0] >= 1, (
                        f"{rol} debe leer {tabla}"
                    )
            finally:
                conn.execute("RESET ROLE")

        # app_ingest inserta en las tres tablas y en ledger_event con es_reversa.
        conn.execute("SET ROLE app_ingest")
        try:
            run2 = _run(conn, "a1_roles_ingest")
            nuevo = conn.execute(
                "INSERT INTO ledger_event (platform, kind, event_date, amount,"
                " amount_currency, fee_type, source_event_id, ingest_run_id, es_reversa)"
                " VALUES ('amazon_mx', 'fee', DATE '2026-12-01', 25, 'MXN', 'Commission',"
                " 'f|rol|rev', %s, true) RETURNING id",
                (run2,),
            ).fetchone()[0]
            conn.execute(
                "INSERT INTO ledger_presencia_evento (ledger_event_id, estado, ingest_run_id)"
                " VALUES (%s, 'ausente', %s)",
                (nuevo, run2),
            )
            _desglose(conn, nuevo, run2)
            _copia(conn, run2, grupo="meli")
        finally:
            conn.execute("RESET ROLE")

        assert conn.execute(
            "SELECT has_column_privilege('app_ingest', 'ledger_event', 'es_reversa', 'INSERT'),"
            " has_column_privilege('app_read', 'ledger_event', 'es_reversa', 'INSERT')"
        ).fetchone() == (True, False)

        # app_read no inserta en ninguna de las tres.
        conn.execute("SET ROLE app_read")
        try:
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                _presencia(conn, evento, "ausente", run)
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                _desglose(conn, evento, run)
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                _copia(conn, run, grupo="meli")
        finally:
            conn.execute("RESET ROLE")


# ---------------------------------------------------------------------------
# 5. Ida, reversa e ida otra vez
# ---------------------------------------------------------------------------


def _foto(conn) -> dict:
    """Foto comparable del esquema: objetos, columnas, constraints, vistas, triggers y permisos."""
    columnas = conn.execute(
        "SELECT attname, format_type(atttypid, atttypmod), attnotnull,"
        " pg_get_expr(d.adbin, d.adrelid)"
        " FROM pg_attribute a"
        " LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum"
        " WHERE a.attrelid = 'public.ledger_event'::regclass"
        " AND a.attnum > 0 AND NOT a.attisdropped ORDER BY a.attnum"
    ).fetchall()
    constraints = conn.execute(
        "SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint"
        " WHERE conrelid = 'public.ledger_event'::regclass ORDER BY conname"
    ).fetchall()
    # Algunas vistas (v_decision_huerfana) graban un now() literal al crearse:
    # se normaliza el timestamp para comparar el esquema, no el reloj.
    vistas = [
        (nombre, _SIN_RELOJ.sub("<ts>", definicion))
        for nombre, definicion in conn.execute(
            "SELECT c.relname, pg_get_viewdef(c.oid) FROM pg_class c"
            " JOIN pg_namespace n ON n.oid = c.relnamespace"
            " WHERE n.nspname = 'public' AND c.relkind = 'v' ORDER BY 1"
        ).fetchall()
    ]
    triggers = conn.execute(
        "SELECT tgrelid::regclass::text, tgname, pg_get_triggerdef(oid)"
        " FROM pg_trigger WHERE NOT tgisinternal ORDER BY 1, 2"
    ).fetchall()
    enums = conn.execute(
        "SELECT t.typname, e.enumlabel FROM pg_type t"
        " JOIN pg_enum e ON e.enumtypid = t.oid ORDER BY 1, e.enumsortorder"
    ).fetchall()
    tablas = conn.execute(
        "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY 1"
    ).fetchall()

    permisos = []
    for objeto in (
        "ledger_event",
        "ledger_presencia_evento",
        "ledger_venta_desglose",
        "ledger_copia",
        "v_ledger_vigente",
        "v_ledger_cargo",
    ):
        oid = conn.execute("SELECT to_regclass(%s)::oid", (f"public.{objeto}",)).fetchone()[0]
        for rol in ROLES:
            for priv in ("SELECT", "INSERT", "UPDATE", "DELETE"):
                permite = conn.execute(
                    "SELECT coalesce(has_table_privilege(%s, %s::oid, %s), false)",
                    (rol, oid, priv),
                ).fetchone()[0]
                permisos.append((objeto, rol, priv, permite))

    columnas_priv = [
        fila[0]
        for fila in conn.execute(
            "SELECT attname FROM pg_attribute"
            " WHERE attrelid = 'public.ledger_event'::regclass AND attnum > 0"
            " AND NOT attisdropped AND attname IN ('es_reversa', 'product_id', 'amount')"
            " ORDER BY 1"
        ).fetchall()
    ]
    permisos_columna = []
    for columna in columnas_priv:
        for rol in ROLES:
            for priv in ("INSERT", "UPDATE"):
                permite = conn.execute(
                    "SELECT has_column_privilege(%s, 'public.ledger_event', %s, %s)",
                    (rol, columna, priv),
                ).fetchone()[0]
                permisos_columna.append((columna, rol, priv, permite))

    return {
        "tablas": tablas,
        "columnas_ledger_event": columnas,
        "constraints_ledger_event": constraints,
        "vistas": vistas,
        "triggers": triggers,
        "enums": enums,
        "permisos": permisos,
        "permisos_columna": permisos_columna,
    }


def _foto_0116() -> dict:
    """Esquema canonico sin la 0117: la cadena de migraciones hasta la 0116."""
    nombre = f"orbit_a1_base0116_{socket.gethostname().lower()}_{os.getpid()}"
    base = dsn_base()
    admin = psycopg.connect(base, autocommit=True)
    try:
        admin.execute(pgsql.SQL("CREATE DATABASE {}").format(pgsql.Identifier(nombre)))
        with psycopg.connect(dsn_de_db(base, nombre), autocommit=True) as conn:
            for ruta in migraciones_canonicas():
                if ruta.name[:4].isdigit() and int(ruta.name[:4]) >= 117:
                    continue
                conn.execute(ruta.read_text(encoding="utf-8"))
            assert not _sonda_da(conn), "la sonda de 0117 debe dar false antes de aplicarla"
            return _foto(conn)
    finally:
        admin.execute(
            pgsql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(pgsql.Identifier(nombre))
        )
        admin.close()


@_skip_db
def test_0117_ida_reversa_ida_en_base_vacia_deja_el_esquema_igual():
    foto_0116 = _foto_0116()
    with _db_0117("orbit_a1_ciclo_vacia") as conn:
        assert _sonda_da(conn), "la sonda de 0117 debe dar true recien aplicada"
        foto_ida = _foto(conn)

        conn.execute(_sql(REVERSA))
        assert not _sonda_da(conn), "tras la reversa la sonda debe dar false"
        assert conn.execute(
            "SELECT to_regclass('public.ledger_presencia_evento'),"
            " to_regclass('public.ledger_venta_desglose'),"
            " to_regclass('public.ledger_copia'),"
            " to_regclass('public.v_ledger_vigente')"
        ).fetchone() == (None, None, None, None)
        assert _foto(conn) == foto_0116, "la reversa devuelve el esquema de la 0116"

        conn.execute(_sql(IDA))
        assert _sonda_da(conn), "la ida vuelve a aplicar tras la reversa"
        assert _foto(conn) == foto_ida, "ida, reversa e ida dejan el esquema igual"


@_skip_db
def test_0117_ida_reversa_ida_con_filas_conserva_los_eventos():
    with _db_0117("orbit_a1_ciclo_filas") as conn:
        run = _run(conn)
        venta = _evento(conn, run, kind="sale", order_id="a1-fila", source="v|fila")
        cargo = _evento(conn, run, kind="fee", amount="-20", fee_type="Commission", source="f|fila")
        eventos_antes = conn.execute(
            "SELECT id, kind, amount, es_reversa FROM ledger_event ORDER BY id"
        ).fetchall()
        foto_ida = _foto(conn)

        conn.execute(_sql(REVERSA))
        assert not _sonda_da(conn)
        assert conn.execute("SELECT id, kind, amount FROM ledger_event ORDER BY id").fetchall() == [
            (venta, "sale", eventos_antes[0][2]),
            (cargo, "fee", eventos_antes[1][2]),
        ]

        conn.execute(_sql(IDA))
        assert _sonda_da(conn)
        assert _foto(conn) == foto_ida, "el esquema queda igual tambien con filas"
        assert (
            conn.execute(
                "SELECT id, kind, amount, es_reversa FROM ledger_event ORDER BY id"
            ).fetchall()
            == eventos_antes
        )


@_skip_db
def test_0117_reversa_aborta_con_es_reversa_y_no_borra_eventos():
    with _db_0117("orbit_a1_reversa_aborta") as conn:
        run = _run(conn)
        _evento(conn, run, kind="sale", source="v|aborta")
        cargo = _evento(
            conn,
            run,
            kind="fee",
            amount="30",
            fee_type="Commission",
            source="f|aborta",
            reversa=True,
        )
        total = conn.execute("SELECT count(*) FROM ledger_event").fetchone()[0]

        with pytest.raises(psycopg.errors.RestrictViolation, match="es_reversa"):
            conn.execute(_sql(REVERSA))

        assert conn.execute("SELECT count(*) FROM ledger_event").fetchone()[0] == total, (
            "la reversa no borra eventos"
        )
        assert conn.execute(
            "SELECT es_reversa FROM ledger_event WHERE id = %s", (cargo,)
        ).fetchone() == (True,)
        assert _sonda_da(conn), "el esquema sigue como lo dejo 0117"


# ---------------------------------------------------------------------------
# 2. Una devolucion de envio no cambia la muestra de costo de envio
# ---------------------------------------------------------------------------


@_skip_db
def test_devolucion_de_envio_no_cambia_la_muestra_de_costo():
    from test_envio_muestras import DIA as DIA_ENVIO
    from test_envio_muestras import HOY, _cargo, _muestras, _producto, _venta
    from test_envio_muestras import _run as _run_envio
    from test_precio02_base import _db

    from app.envio_muestras import refrescar_muestras

    with _db() as conn:
        pid, _lid = _producto(conn, "SKU-A1-DEV")
        run = _run_envio(conn)
        _venta(conn, run, orden="a1-dev-1", producto=pid)
        _cargo(conn, run, orden="a1-dev-1", fuente="shipping_label", monto="-450")
        refrescar_muestras(conn, "amazon_mx", "fbm", hoy=HOY, ventana_dias=180)
        (fila,) = _muestras(conn, pid)
        assert fila[4] == Decimal("450.0000")

        # Devolucion de la guia: cargo positivo marcado es_reversa.
        conn.execute(
            "INSERT INTO ledger_event (platform, kind, event_date, order_id, amount,"
            " amount_currency, fee_type, source_event_id, ingest_run_id, es_reversa)"
            " VALUES ('amazon_mx', 'fee', %s, 'a1-dev-1', 450, 'MXN', 'shipping_fee',"
            " 'amazon|shipping_label|a1-dev-1|devolucion', %s, true)",
            (DIA_ENVIO, run),
        )
        refrescar_muestras(conn, "amazon_mx", "fbm", hoy=HOY, ventana_dias=180)

        filas = _muestras(conn, pid)
        assert len(filas) == 1, "la devolucion no puede mover la muestra ni agregar fila"
        assert filas[0][4] == Decimal("450.0000")
