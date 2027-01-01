"""VENTAS 01 A2.1b: la fraccion entra con la cuenta en la misma 0118.

P9: base vacia solo vistas (sin configuracion); con datos, la migracion
aborta entera si la fraccion vigente no es 0.5/0.8, si la cobertura de base
es 90 % o si la meta queda fuera de rango, dejando vistas y configuracion como
estaban. P10: ida, reversa e ida en una copia con datos y configuracion:
definiciones de vistas, permisos y configuracion iguales byte por byte.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import os
import socket
from decimal import Decimal

import psycopg
import pytest
from psycopg import sql as pgsql
from psycopg.types.json import Json
from test_schema import _postgres_obligatorio_ausente

from tests.helpers.pg import (
    MIGRATIONS_DIR,
    db_desde_template,
    dsn_base,
    migraciones_canonicas,
)
from tests.helpers.ventas_a2 import (
    _desglose,
    _fila,
    _hoy,
    _producto,
    _run,
    _sql,
    _venta,
)

pytestmark = pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)

IDA = MIGRATIONS_DIR / "0118_ventas_a2_cuenta.sql"
REVERSA = MIGRATIONS_DIR / "0118_reversa_ventas_a2_cuenta.sql"


def _settings(us: str = "0.8", mx: str = "0.5") -> dict:
    return {
        "ads_optimizer_mode": "live",
        "ads_target_acos_pct_amazon_mx": "20",
        "ads_target_acos_pct_amazon_us": "20",
        "ads_target_fraccion_margen_amazon_mx": mx,
        "ads_target_fraccion_margen_amazon_us": us,
        "ads_producto_meta_amazon_mx": "shadow",
        "ads_producto_meta_amazon_us": "shadow",
        "precio_modo_global": "shadow",
        "envios_meli_dias_cierre": "90",
    }


@contextlib.contextmanager
def _db_0117(prefijo: str):
    base = dsn_base()
    nombre = f"{prefijo}_{socket.gethostname().lower().replace('-', '_')}_{os.getpid()}"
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


def _config(conn, settings: dict, label: str = "previa") -> int:
    return conn.execute(
        "INSERT INTO config_version (label, settings) VALUES (%s, %s) RETURNING id",
        (label, Json(settings)),
    ).fetchone()[0]


def _siembra(conn, *, platform: str, moneda: str, sku: str, costo: str, falta_base: int = 0):
    run = _run(conn)
    hoy = _hoy(conn)
    pid = _producto(
        conn,
        sku,
        costos=[((costo, moneda), hoy - dt.timedelta(days=200), None)],
    )
    for i in range(60):
        fecha = hoy - dt.timedelta(days=100 - i)
        orden = f"{sku}-{i}"
        ev = _venta(
            conn,
            run,
            platform=platform,
            pid=pid,
            fecha=fecha,
            monto="1000",
            moneda=moneda,
            order_id=orden,
        )
        if i < 60 - falta_base:
            _desglose(conn, ev, run, articulo="1000", moneda=moneda)
    return pid


def _vistas(conn) -> list[tuple[str, str, tuple]]:
    filas = conn.execute(
        "SELECT c.relname, pg_get_viewdef(c.oid),"
        " coalesce(array_agg(DISTINCT"
        "   CASE WHEN a.grantee = 0 THEN 'PUBLIC'"
        "        ELSE (SELECT rolname FROM pg_roles r WHERE r.oid = a.grantee) END"
        "   || ':' || a.privilege_type), '{}')"
        " FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
        " LEFT JOIN LATERAL aclexplode(c.relacl) a ON true"
        " WHERE n.nspname = 'public' AND c.relkind IN ('v', 'm')"
        " GROUP BY c.oid, c.relname ORDER BY c.relname"
    ).fetchall()
    return [(n, d, tuple(sorted(g))) for n, d, g in filas]


def _config_foto(conn) -> list[tuple]:
    return conn.execute(
        "SELECT id, label, settings::text FROM config_version ORDER BY id"
    ).fetchall()


def _vigente(conn) -> tuple[str | None, dict | None]:
    fila = conn.execute(
        "SELECT label, settings FROM config_version ORDER BY id DESC LIMIT 1"
    ).fetchone()
    return (fila[0], fila[1]) if fila is not None else (None, None)


def _aplica_abortando(conn, sql: str, match: str) -> None:
    conn.autocommit = False
    try:
        with pytest.raises(psycopg.errors.RaiseException, match=match):
            conn.execute(sql)
    finally:
        conn.rollback()
        conn.autocommit = True


def test_p9_base_vacia_solo_instala_vistas_sin_configuracion():
    with db_desde_template("orbit_a2f_vacia", autocommit=True) as (conn, _dsn):
        filas = conn.execute("SELECT count(*) FROM config_version").fetchone()[0]
        for vista in (
            "v_margen_linea",
            "v_margen_producto_cuenta",
            "v_margen_fresco_plataforma",
            "v_margen_plataforma",
        ):
            reg = conn.execute("SELECT to_regclass(%s)", (f"public.{vista}",)).fetchone()[0]
            assert (reg is None) == (vista == "v_margen_plataforma"), vista
        assert conn.execute("SELECT count(*) FROM config_version").fetchone()[0] == filas

        # La base canonica ya trae la 0119; la vuelta atras va en orden inverso.
        conn.execute(
            (MIGRATIONS_DIR / "0119_reversa_ventas_c_contribucion.sql").read_text(encoding="utf-8")
        )
        conn.execute(_sql(REVERSA))
        assert conn.execute("SELECT count(*) FROM config_version").fetchone()[0] == filas
        assert conn.execute("SELECT to_regclass('public.v_margen_linea')").fetchone()[0] is None
        assert (
            conn.execute("SELECT to_regclass('public.v_margen_plataforma')").fetchone()[0]
            is not None
        )

        conn.execute(_sql(IDA))
        assert conn.execute("SELECT count(*) FROM config_version").fetchone()[0] == filas
        assert (
            conn.execute("SELECT to_regclass('public.v_margen_producto_cuenta')").fetchone()[0]
            is not None
        )


def test_p9_aborta_con_fraccion_vigente_distinta():
    with _db_0117("orbit_a2f_fraccion") as conn:
        _config(conn, _settings(us="0.9"))
        _siembra(conn, platform="amazon_mx", moneda="MXN", sku="F-MX", costo="363")
        _siembra(conn, platform="amazon_us", moneda="USD", sku="F-US", costo="363")
        vistas = _vistas(conn)
        config = _config_foto(conn)

        _aplica_abortando(conn, _sql(IDA), "fracciones vigentes no son 0.5 y 0.8")

        assert _vistas(conn) == vistas
        assert _config_foto(conn) == config


def test_p9_aborta_con_cobertura_de_base_al_90_por_ciento():
    with _db_0117("orbit_a2f_cobertura") as conn:
        _config(conn, _settings())
        _siembra(
            conn,
            platform="amazon_mx",
            moneda="MXN",
            sku="C-MX",
            costo="363",
            falta_base=6,
        )
        _siembra(conn, platform="amazon_us", moneda="USD", sku="C-US", costo="363")
        vistas = _vistas(conn)
        config = _config_foto(conn)

        _aplica_abortando(conn, _sql(IDA), "falta margen vigente de plataforma")

        assert _vistas(conn) == vistas
        assert _config_foto(conn) == config


def test_p9_aborta_con_meta_fuera_de_rango():
    with _db_0117("orbit_a2f_meta") as conn:
        _config(conn, _settings())
        _siembra(conn, platform="amazon_mx", moneda="MXN", sku="M-MX", costo="100")
        _siembra(conn, platform="amazon_us", moneda="USD", sku="M-US", costo="363")
        vistas = _vistas(conn)
        config = _config_foto(conn)

        _aplica_abortando(conn, _sql(IDA), "meta de amazon_mx fuera de 30 a 33")

        assert _vistas(conn) == vistas
        assert _config_foto(conn) == config


def test_p10_ida_reversa_ida_deja_vistas_permisos_y_configuracion_iguales():
    with _db_0117("orbit_a2f_p10") as conn:
        settings = _settings()
        _config(conn, settings)
        _siembra(conn, platform="amazon_mx", moneda="MXN", sku="P-MX", costo="363")
        _siembra(conn, platform="amazon_us", moneda="USD", sku="P-US", costo="363")
        vistas_base = _vistas(conn)
        config_base = _vigente(conn)
        settings_base = conn.execute(
            "SELECT settings::text FROM config_version ORDER BY id DESC LIMIT 1"
        ).fetchone()[0]
        filas_base = conn.execute("SELECT count(*) FROM config_version").fetchone()[0]
        assert config_base == ("previa", settings)

        conn.execute(_sql(IDA))
        vistas_ida = _vistas(conn)
        vigente_ida = _vigente(conn)
        settings_ida = conn.execute(
            "SELECT settings::text FROM config_version ORDER BY id DESC LIMIT 1"
        ).fetchone()[0]
        filas_ida = conn.execute("SELECT count(*) FROM config_version").fetchone()[0]
        assert filas_ida == filas_base + 1
        assert vigente_ida[1]["ads_target_fraccion_margen_amazon_us"] == "0.60"
        assert vigente_ida[1]["ads_target_fraccion_margen_amazon_mx"] == "0.5"
        assert "0.8 -> 0.60" in vigente_ida[0]
        for clave, valor in settings.items():
            if clave != "ads_target_fraccion_margen_amazon_us":
                assert vigente_ida[1][clave] == valor, clave
        assert (
            vigente_ida[1]
            == conn.execute(
                'SELECT %s::jsonb || \'{"ads_target_fraccion_margen_amazon_us": "0.60"}\'::jsonb',
                (Json(settings),),
            ).fetchone()[0]
        )

        conn.execute(_sql(REVERSA))
        assert _vistas(conn) == vistas_base
        vigente_reversa = _vigente(conn)
        assert vigente_reversa[1] == config_base[1]
        assert "0.60 -> 0.8" in vigente_reversa[0]
        assert conn.execute("SELECT count(*) FROM config_version").fetchone()[0] == filas_ida + 1
        assert (
            conn.execute(
                "SELECT settings::text FROM config_version ORDER BY id DESC LIMIT 1"
            ).fetchone()[0]
            == settings_base
        )

        conn.execute(_sql(IDA))
        assert _vistas(conn) == vistas_ida
        assert _vigente(conn)[1] == vigente_ida[1]
        assert (
            conn.execute(
                "SELECT settings::text FROM config_version ORDER BY id DESC LIMIT 1"
            ).fetchone()[0]
            == settings_ida
        )


def test_p10_el_margen_de_las_plataformas_sirve_para_las_metas():
    with _db_0117("orbit_a2f_metaok") as conn:
        _config(conn, _settings())
        _siembra(conn, platform="amazon_mx", moneda="MXN", sku="K-MX", costo="363")
        _siembra(conn, platform="amazon_us", moneda="USD", sku="K-US", costo="363")
        conn.execute(_sql(IDA))
        mx = _fila(conn, "v_target_margen_plataforma", platform="amazon_mx")
        us = _fila(conn, "v_target_margen_plataforma", platform="amazon_us")
        assert mx["margen_vigente_pct"] == Decimal("63.7")
        assert us["margen_vigente_pct"] == Decimal("63.7")
        assert Decimal("30") <= mx["margen_vigente_pct"] * Decimal("0.5") <= Decimal("33")
        assert Decimal("37") <= us["margen_vigente_pct"] * Decimal("0.60") <= Decimal("39")
