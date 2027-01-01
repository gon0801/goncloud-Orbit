"""VENTAS 01 A2.1a: sondas de despliegue, muestra comun y permisos.

Prueba que todas las sondas de migraciones >= 0076 dan t con la cadena
completa y que con la cadena hasta la 0117 solo falte la 0118; que la muestra
de 10 dias sale de la misma cuenta y coincide con la cuenta a mano sobre la
base; y que cada rol que lee las vistas puede ejecutar la funcion del margen.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import os
import re
import socket
from decimal import Decimal

import psycopg
import pytest
from psycopg import sql as pgsql
from test_schema import _postgres_obligatorio_ausente

from tests.helpers.pg import (
    MIGRATIONS_DIR,
    db_desde_template,
    dsn_base,
    migraciones_canonicas,
)
from tests.helpers.ventas_a2 import (
    _asigna,
    _cargo,
    _desglose,
    _familia,
    _fila,
    _fresco,
    _hoy,
    _producto,
    _run,
    _venta,
)

pytestmark = pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)

CUATRO = (
    "v_target_margen_plataforma",
    "v_margen_producto",
    "v_margen_familia",
    "v_economia_producto",
)


def _sondas() -> list[tuple[str, str]]:
    """Mismo filtro que tools/despliegue/comun.sh migraciones_de (>= 0076)."""
    salida = []
    for ruta in sorted((MIGRATIONS_DIR).glob("*.sql")):
        nombre = ruta.name
        if not re.match(r"^\d+_", nombre) or int(nombre.split("_")[0]) < 76:
            continue
        if "_reversa_" in nombre:
            continue
        sonda = None
        for linea in ruta.read_text(encoding="utf-8").replace("\r", "").splitlines()[:10]:
            if linea.startswith("-- sonda-aplicada:"):
                sonda = linea.split("-- sonda-aplicada:", 1)[1].strip().rstrip(";")
                break
        assert sonda, f"{nombre} sin cabecera -- sonda-aplicada:"
        salida.append((nombre, sonda))
    return salida


@contextlib.contextmanager
def _db_con(prefijo: str, rutas):
    base = dsn_base()
    nombre = f"{prefijo}_{socket.gethostname().lower().replace('-', '_')}_{os.getpid()}"
    admin = psycopg.connect(base, autocommit=True)
    conn = None
    try:
        admin.execute(pgsql.SQL("DROP DATABASE IF EXISTS {}").format(pgsql.Identifier(nombre)))
        admin.execute(pgsql.SQL("CREATE DATABASE {}").format(pgsql.Identifier(nombre)))
        conn = psycopg.connect(base.rsplit("/", 1)[0] + f"/{nombre}", autocommit=True)
        conn.execute("SET TIME ZONE 'UTC'")
        for ruta in rutas:
            conn.execute(ruta.read_text(encoding="utf-8"))
        yield conn
    finally:
        with contextlib.suppress(Exception):
            conn.close()
        admin.execute(
            pgsql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(pgsql.Identifier(nombre))
        )
        admin.close()


def _evaluar(conn, sondas: list[tuple[str, str]]) -> dict[str, object]:
    salida = {}
    for nombre, sonda in sondas:
        try:
            salida[nombre] = conn.execute(sonda).fetchone()[0]
        except Exception as e:  # noqa: BLE001
            salida[nombre] = f"{type(e).__name__}: {e}"
    return salida


def test_sondas_de_migraciones_dan_t_con_la_cadena_completa_y_hasta_0117():
    sondas = _sondas()
    assert any(n.startswith("0118_") for n, _ in sondas)

    with _db_con("orbit_a2_sondas_full", migraciones_canonicas()) as conn:
        res = _evaluar(conn, sondas)
        malas = {n: v for n, v in res.items() if v is not True}
        assert not malas, malas

    hasta_0117 = [
        r for r in migraciones_canonicas() if not (r.name[:4].isdigit() and int(r.name[:4]) > 117)
    ]
    sondas_0117 = [(n, s) for n, s in sondas if not (n[:4].isdigit() and int(n[:4]) >= 118)]
    with _db_con("orbit_a2_sondas_117", hasta_0117) as conn:
        res = _evaluar(conn, sondas_0117)
        malas = {n: v for n, v in res.items() if v is not True}
        assert not malas, malas


def test_muestra_de_10_dias_sale_de_la_cuenta_y_coincide_con_la_mano():
    """10 dias: venta 1,000 (base 800, envio 100), costo 400, cargo -100.
    Ganancia diaria = 1,000 - 100 - 400 = 500; margen = 500 / 800 = 62.5 %.
    """
    with db_desde_template("orbit_a2_muestra", autocommit=True) as (conn, _dsn):
        conn.execute("SET TIME ZONE 'UTC'")
        _fresco(conn)
        run = _run(conn)
        hoy = _hoy(conn)
        pid = _producto(
            conn,
            "SKU-MUESTRA",
            costos=[(("400", "MXN"), hoy - dt.timedelta(days=200), None)],
        )
        for i in range(10):
            fecha = hoy - dt.timedelta(days=40 - i)
            orden = f"MUE-{i}"
            ev = _venta(conn, run, pid=pid, fecha=fecha, monto="1000", order_id=orden)
            _desglose(conn, ev, run, articulo="800", envio="100")
            _cargo(conn, run, fecha=fecha, monto="-100", fee_type="referral_fee", order_id=orden)

        prod = _fila(conn, "v_margen_producto", platform="amazon_mx", product_id=pid)
        assert prod["dias_con_venta"] == 10
        assert prod["cobertura"] == Decimal("1")
        assert prod["cogs"] == Decimal("4000")
        assert prod["cargos_con_orden"] == Decimal("-1000")
        assert prod["margen_neto_pct"] is None

        econ = _fila(conn, "v_economia_producto", platform="amazon_mx", product_id=pid)
        assert econ["integridad_ok"] is True
        assert econ["muestra_limitada"] is True
        assert econ["muestra_venta"] == Decimal("10000")
        assert econ["muestra_margen_neto_pct"] == Decimal("62.5")
        assert econ["margen_neto_pct"] is None
        assert econ["venta_total"] == prod["venta_total"]
        assert econ["cogs"] == prod["cogs"]


def test_funcion_de_margen_la_ejecutan_los_roles_que_leen_las_vistas():
    with db_desde_template("orbit_a2_permisos", autocommit=True) as (conn, _dsn):
        conn.execute("SET TIME ZONE 'UTC'")
        _fresco(conn)
        run = _run(conn)
        hoy = _hoy(conn)
        pid = _producto(
            conn,
            "SKU-PERM",
            costos=[(("500", "MXN"), hoy - dt.timedelta(days=200), None)],
        )
        fam = _familia(conn, "amazon_mx", "Fam Perm")
        _asigna(conn, pid, "amazon_mx", fam)
        for i in range(60):
            fecha = hoy - dt.timedelta(days=100 - i)
            orden = f"PERM-{i}"
            ev = _venta(conn, run, pid=pid, fecha=fecha, monto="1000", order_id=orden)
            _desglose(conn, ev, run, articulo="750")
            _cargo(conn, run, fecha=fecha, monto="-200", fee_type="referral_fee", order_id=orden)

        for rol in ("app_decide", "app_read", "app_admin"):
            conn.execute(f"SET ROLE {rol}")
            try:
                for vista in CUATRO:
                    assert conn.execute(f"SELECT count(*) FROM {vista}").fetchone()[0] == 1, (
                        rol,
                        vista,
                    )
                assert conn.execute(
                    "SELECT margen_sobre_base_pct(10::numeric, 100::numeric, 1::numeric)"
                ).fetchone()[0] == Decimal("10")
            finally:
                conn.execute("RESET ROLE")
