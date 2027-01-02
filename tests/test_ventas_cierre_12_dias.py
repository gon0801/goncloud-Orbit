"""VENTAS cierre, punto 12: el minimo de dias con venta es uno solo (30).

La vista de plataforma ya no guarda dias: publica siempre y decide
goals.motivo_dato_invalido con MARGEN_DIAS_MIN, la misma constante que
producto y familia. Por la entrada real de la resolucion del ciclo
(`cycle_target._resuelve_target_ciclo`) contra PostgreSQL.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

import pytest
from psycopg.rows import dict_row
from test_schema import _postgres_obligatorio_ausente

from app import cycle_target
from app.optimizer import goals as g
from tests.helpers.pg import db_desde_template
from tests.helpers.ventas_a2 import (
    _asigna,
    _desglose,
    _familia,
    _hoy,
    _producto,
    _run,
    _venta,
    marca_ledger_fresco,
)

pytestmark = pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable ORBIT_TEST_DSN/localhost:5432",
)

_SETTINGS_US = {"ads_target_fraccion_margen_amazon_us": "0.60"}


def _dias_en_ventana(conn, *, dias: int, moneda: str = "USD"):
    """`dias` fechas seguidas con venta de 1000 y costo 400: margen 60 %.

    Venta 1000 (base 1000) y costo 400 por unidad -> (1000 - 400) / 1000 = 60.
    Las fechas caen dentro de la ventana [hoy-105, hoy-15) de la vista.
    """
    hoy = _hoy(conn)
    run = _run(conn)
    pid = _producto(conn, "SKU-12", costos=[(("400", moneda), hoy - dt.timedelta(days=200), None)])
    for i in range(dias):
        fecha = hoy - dt.timedelta(days=16 + i)
        orden = f"12-{i}"
        ev = _venta(
            conn,
            run,
            platform="amazon_us",
            pid=pid,
            fecha=fecha,
            monto="1000",
            moneda=moneda,
            order_id=orden,
        )
        _desglose(conn, ev, run, articulo="1000", moneda=moneda)
    return pid


def _cobertura_94(conn, *, moneda: str = "USD"):
    """50 fechas con venta: 47 cubiertas y 3 sin costo -> cobertura 0.94."""
    hoy = _hoy(conn)
    run = _run(conn)
    cubierto = _producto(
        conn, "SKU-12C", costos=[(("400", moneda), hoy - dt.timedelta(days=200), None)]
    )
    sin_costo = _producto(conn, "SKU-12S")
    for i in range(50):
        fecha = hoy - dt.timedelta(days=16 + i)
        pid = cubierto if i < 47 else sin_costo
        orden = f"12c-{i}"
        ev = _venta(
            conn,
            run,
            platform="amazon_us",
            pid=pid,
            fecha=fecha,
            monto="1000",
            moneda=moneda,
            order_id=orden,
        )
        _desglose(conn, ev, run, articulo="1000", moneda=moneda)


def _resuelve(conn, *, platform: str = "amazon_us", settings: dict | None = None):
    return cycle_target._resuelve_target_ciclo(
        conn,
        platform=platform,
        settings=settings if settings is not None else _SETTINGS_US,
        setting_target=None,
        cycle_id=10**9,
        decided_at=dt.datetime.now(dt.UTC),
    )


def test_59_dias_conservan_la_meta_de_ee_uu():
    """Rojo antes: la vista de plataforma guardaba 60 dias y EE. UU. se
    quedaba sin meta el 11-ene. Con 59 dias la meta se conserva."""
    with db_desde_template("orbit_cierre12_59", autocommit=True) as (conn, _dsn):
        conn.execute("SET TIME ZONE 'UTC'")
        marca_ledger_fresco(conn)
        _dias_en_ventana(conn, dias=59)

        res = _resuelve(conn)

        assert res.snapshot["motivo_abstencion"] is None
        assert res.snapshot["procedencia"] == "margen_plataforma"
        assert Decimal(res.snapshot["margen_neto_pct"]) == Decimal("60")
        assert Decimal(res.snapshot["target_derivado"]) == Decimal("36")
        assert res.margen == Decimal("36")


def test_30_dias_conservan_la_meta_y_29_se_abstienen():
    """El minimo es 30: con 30 dias hay meta; con 29 la vista ya mide, pero el
    resolver se abstiene con ventana_corta."""
    with db_desde_template("orbit_cierre12_30", autocommit=True) as (conn, _dsn):
        conn.execute("SET TIME ZONE 'UTC'")
        marca_ledger_fresco(conn)
        _dias_en_ventana(conn, dias=30)

        justa = _resuelve(conn)

        assert justa.snapshot["motivo_abstencion"] is None
        assert justa.margen == Decimal("36")

    with db_desde_template("orbit_cierre12_29", autocommit=True) as (conn, _dsn):
        conn.execute("SET TIME ZONE 'UTC'")
        marca_ledger_fresco(conn)
        _dias_en_ventana(conn, dias=29)

        corta = _resuelve(conn)

        assert Decimal(corta.snapshot["margen_neto_pct"]) == Decimal("60")
        assert corta.snapshot["motivo_abstencion"] == "ventana_corta"
        assert corta.margen is None


def test_cobertura_94_se_abstiene():
    """La guarda de cobertura sigue en su 95 %: con 94 % no hay meta."""
    with db_desde_template("orbit_cierre12_cob", autocommit=True) as (conn, _dsn):
        conn.execute("SET TIME ZONE 'UTC'")
        marca_ledger_fresco(conn)
        _cobertura_94(conn)

        res = _resuelve(conn)

        assert Decimal(res.snapshot["cobertura"]) == Decimal("0.94")
        assert res.snapshot["motivo_abstencion"] == "cobertura_baja"
        assert res.margen is None


def test_producto_y_familia_publican_con_margen_dias_min_y_callan_con_uno_menos():
    """MARGEN_DIAS_MIN es la unica constante: v_margen_producto y
    v_margen_familia publican el margen con esos dias y callan con uno menos."""
    assert g.MARGEN_DIAS_MIN == 30

    def _siembra(conn, dias: int) -> tuple[int, int]:
        marca_ledger_fresco(conn)
        run = _run(conn)
        hoy = _hoy(conn)
        pid = _producto(
            conn, "SKU-12F", costos=[(("400", "MXN"), hoy - dt.timedelta(days=200), None)]
        )
        fid = _familia(conn, "amazon_mx", "Fam cierre 12")
        _asigna(conn, pid, "amazon_mx", fid)
        for i in range(dias):
            fecha = hoy - dt.timedelta(days=16 + i)
            orden = f"12f-{i}"
            ev = _venta(conn, run, pid=pid, fecha=fecha, monto="1000", order_id=orden)
            _desglose(conn, ev, run, articulo="1000")
        with conn.cursor(row_factory=dict_row) as cur:
            prod = cur.execute(
                "SELECT margen_neto_pct, margen_vigente_pct, dias_con_venta"
                " FROM v_margen_producto WHERE platform = 'amazon_mx' AND product_id = %s",
                (pid,),
            ).fetchone()
            fam = cur.execute(
                "SELECT margen_neto_pct, margen_vigente_pct, dias_con_venta"
                " FROM v_margen_familia WHERE familia_id = %s",
                (fid,),
            ).fetchone()
        return prod, fam

    with db_desde_template("orbit_cierre12_prod30", autocommit=True) as (conn, _dsn):
        conn.execute("SET TIME ZONE 'UTC'")
        prod, fam = _siembra(conn, dias=g.MARGEN_DIAS_MIN)
        assert (prod["dias_con_venta"], fam["dias_con_venta"]) == (30, 30)
        assert prod["margen_vigente_pct"] == Decimal("60")
        assert prod["margen_neto_pct"] == Decimal("60")
        assert fam["margen_vigente_pct"] == Decimal("60")
        assert fam["margen_neto_pct"] == Decimal("60")

    with db_desde_template("orbit_cierre12_prod29", autocommit=True) as (conn, _dsn):
        conn.execute("SET TIME ZONE 'UTC'")
        prod, fam = _siembra(conn, dias=g.MARGEN_DIAS_MIN - 1)
        assert (prod["dias_con_venta"], fam["dias_con_venta"]) == (29, 29)
        assert prod["margen_vigente_pct"] is None
        assert prod["margen_neto_pct"] is None
        assert fam["margen_vigente_pct"] is None
        assert fam["margen_neto_pct"] is None
