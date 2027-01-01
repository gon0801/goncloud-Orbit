"""VENTAS 01 A2.1a (migracion 0118): una sola cuenta de margen por linea.

Cubre el plan aprobado (diseno 4 y matriz de fallos): P7 con cuenta a mano de
un pedido de dos productos con envio cobrado, P1 con la fuente que borra,
MeLi sin cambio salvo reversas, cobertura de base al 90 % que se abstiene,
cargos sin tipo, dos monedas, costo ausente, la comparacion vieja contra nueva
con base = venta, permisos y comentarios, e ida-reversa-ida.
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
from test_schema import _postgres_obligatorio_ausente

from tests.helpers.pg import (
    MIGRATIONS_DIR,
    db_desde_template,
    dsn_base,
    migraciones_canonicas,
)
from tests.helpers.ventas_a2 import (
    _NUM,
    _SIN_RELOJ,
    IDA,
    MOMENTO,
    REVERSA,
    ROLES,
    _asigna,
    _cargo,
    _desglose,
    _familia,
    _fila,
    _fresco,
    _hoy,
    _presencia,
    _producto,
    _run,
    _sql,
    _venta,
)

pytestmark = pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)

# ---------------------------------------------------------------------------
# P7: cuenta a mano de un pedido de dos productos con envio cobrado
# ---------------------------------------------------------------------------


def test_p7_cuenta_a_mano_pedido_dos_productos_con_envio():
    """60 pedidos iguales, cada uno con dos productos y su envio cobrado.
    Producto A: venta 1,000 y base 750 (articulo), envio 100; costo 500.
    Producto B: venta 500 y base 500, envio 50; costo 200.
    Cargo del pedido -300 prorrateado por venta: A -200, B -100.
    A gana 1,000-200-500=300 sobre 750 -> 40 %; B gana 500-100-200=200 sobre
    500 -> 40 %; plataforma y familia padre: 60*(300+200)/(60*(750+500)) = 40 %.
    """
    with db_desde_template("orbit_a2_p7", autocommit=True) as (conn, _dsn):
        conn.execute("SET TIME ZONE 'UTC'")
        _fresco(conn)
        run = _run(conn)
        hoy = _hoy(conn)
        pid_a = _producto(
            conn, "SKU-A", costos=[(("500", "MXN"), hoy - dt.timedelta(days=200), None)]
        )
        pid_b = _producto(
            conn, "SKU-B", costos=[(("200", "MXN"), hoy - dt.timedelta(days=200), None)]
        )
        padre = _familia(conn, "amazon_mx", "Padre P7")
        hija = _familia(conn, "amazon_mx", "Hija P7", padre_id=padre)
        _asigna(conn, pid_a, "amazon_mx", hija)
        _asigna(conn, pid_b, "amazon_mx", padre)

        for i in range(60):
            fecha = hoy - dt.timedelta(days=100 - i)
            orden = f"O7-{i}"
            ev_a = _venta(conn, run, pid=pid_a, fecha=fecha, monto="1000", order_id=orden)
            _desglose(conn, ev_a, run, articulo="750", envio="100")
            ev_b = _venta(conn, run, pid=pid_b, fecha=fecha, monto="500", order_id=orden)
            _desglose(conn, ev_b, run, articulo="500", envio="50")
            _cargo(conn, run, fecha=fecha, monto="-300", fee_type="referral_fee", order_id=orden)

        # Linea base de la cuenta nueva
        linea_a = _fila(conn, "v_margen_linea", product_id=pid_a, order_id="O7-0")
        assert linea_a["venta"] == Decimal("1000")
        assert linea_a["base"] == Decimal("750")
        assert linea_a["costo_historico"] == Decimal("500")
        assert linea_a["costo_vigente"] == Decimal("500")
        assert linea_a["cargos"] == Decimal("-200")
        assert linea_a["cargos_sin_tipo"] == 0
        assert linea_a["monedas"] == 1
        assert linea_a["moneda"] == "MXN"
        linea_b = _fila(conn, "v_margen_linea", product_id=pid_b, order_id="O7-0")
        assert linea_b["base"] == Decimal("500")
        assert linea_b["cargos"] == Decimal("-100")

        plat = _fila(conn, "v_target_margen_plataforma", platform="amazon_mx")
        assert plat["venta_total"] == Decimal("90000")
        assert plat["venta_cubierta"] == Decimal("90000")
        assert plat["cargos_con_orden"] == Decimal("-18000")
        assert plat["cargos_sin_orden"] == Decimal("0")
        assert plat["cogs"] == Decimal("42000")
        assert plat["cobertura"] == Decimal("1")
        assert plat["dias_con_venta"] == 60
        assert plat["fees_sin_tipo"] == 0
        assert plat["margen_neto_pct"] == Decimal("40")
        assert plat["moneda"] == "MXN"
        assert plat["ledger_fresco_at"] == MOMENTO
        assert plat["cogs_vigente"] == Decimal("42000")
        assert plat["cobertura_vigente"] == Decimal("1")
        assert plat["margen_vigente_pct"] == Decimal("40")

        prod_a = _fila(conn, "v_margen_producto", platform="amazon_mx", product_id=pid_a)
        assert prod_a["venta_total"] == Decimal("60000")
        assert prod_a["venta_cubierta"] == Decimal("60000")
        assert prod_a["cargos_con_orden"] == Decimal("-12000")
        assert prod_a["cogs"] == Decimal("30000")
        assert prod_a["dias_con_venta"] == 60
        assert prod_a["margen_neto_pct"] == Decimal("40")
        assert prod_a["margen_vigente_pct"] == Decimal("40")
        prod_b = _fila(conn, "v_margen_producto", platform="amazon_mx", product_id=pid_b)
        assert prod_b["venta_total"] == Decimal("30000")
        assert prod_b["cargos_con_orden"] == Decimal("-6000")
        assert prod_b["cogs"] == Decimal("12000")
        assert prod_b["margen_neto_pct"] == Decimal("40")

        fam_hija = _fila(conn, "v_margen_familia", platform="amazon_mx", familia_id=hija)
        assert fam_hija["padre_id"] == padre
        assert fam_hija["venta_total"] == Decimal("60000")
        assert fam_hija["cargos_con_orden"] == Decimal("-12000")
        assert fam_hija["margen_neto_pct"] == Decimal("40")
        fam_padre = _fila(conn, "v_margen_familia", platform="amazon_mx", familia_id=padre)
        assert fam_padre["venta_total"] == Decimal("90000")
        assert fam_padre["cargos_con_orden"] == Decimal("-18000")
        assert fam_padre["cogs"] == Decimal("42000")
        assert fam_padre["dias_con_venta"] == 60
        assert fam_padre["margen_neto_pct"] == Decimal("40")
        assert fam_padre["margen_vigente_pct"] == Decimal("40")


# ---------------------------------------------------------------------------
# P1: lo que la fuente borra deja de contar; si reaparece, vuelve a contar
# ---------------------------------------------------------------------------


def test_p1_provisional_definitiva_venta_cancelada_y_reaparicion():
    with db_desde_template("orbit_a2_p1", autocommit=True) as (conn, _dsn):
        conn.execute("SET TIME ZONE 'UTC'")
        _fresco(conn)
        run = _run(conn)
        borrado = _run(conn, source="ventas_a2_borrado")
        vuelve = _run(conn, source="ventas_a2_vuelve")
        hoy = _hoy(conn)
        pid = _producto(
            conn, "SKU-P1", costos=[(("500", "MXN"), hoy - dt.timedelta(days=200), None)]
        )
        pid_q = _producto(
            conn, "SKU-Q1", costos=[(("300", "MXN"), hoy - dt.timedelta(days=200), None)]
        )

        fechas = [hoy - dt.timedelta(days=100 - i) for i in range(61)]
        for i, fecha in enumerate(fechas):
            orden = f"P1-{i}"
            ev = _venta(conn, run, pid=pid, fecha=fecha, monto="1000", order_id=orden)
            _desglose(conn, ev, run, articulo="750")
            _cargo(conn, run, fecha=fecha, monto="-200", fee_type="referral_fee", order_id=orden)

        # Venta cancelada: sale y su cargo desaparecieron de la fuente
        ev_q = _venta(conn, run, pid=pid_q, fecha=fechas[0], monto="500", order_id="P1-CANCEL")
        _desglose(conn, ev_q, run, articulo="375", envio="25")
        cargo_q = _cargo(
            conn, run, fecha=fechas[0], monto="-50", fee_type="referral_fee", order_id="P1-CANCEL"
        )
        _presencia(conn, ev_q, "ausente", borrado)
        _presencia(conn, cargo_q, "ausente", borrado)

        # Comision provisional que Paso a definitiva: la estimada ya no esta en la fuente
        provisional = _cargo(
            conn,
            run,
            fecha=fechas[1],
            monto="-150",
            fee_type="referral_fee",
            order_id="P1-1",
            source_event_id="amazon|fee_estimate|referral_fee|P1-1",
        )
        _presencia(conn, provisional, "ausente", borrado)

        plat = _fila(conn, "v_target_margen_plataforma", platform="amazon_mx")
        assert plat["venta_total"] == Decimal("61000")
        assert plat["cargos_con_orden"] == Decimal("-12200")
        assert plat["cogs"] == Decimal("30500")
        assert plat["margen_neto_pct"] == Decimal("40")
        assert (
            conn.execute(
                "SELECT count(*) FROM v_ledger_cargo WHERE id IN (%s, %s)", (cargo_q, provisional)
            ).fetchone()[0]
            == 0
        )

        # La venta cancelada reaparece y vuelve a contar (margen sigue en 40 %)
        _presencia(conn, ev_q, "presente", vuelve)
        _presencia(conn, cargo_q, "presente", vuelve)
        plat = _fila(conn, "v_target_margen_plataforma", platform="amazon_mx")
        assert plat["venta_total"] == Decimal("61500")
        assert plat["cargos_con_orden"] == Decimal("-12250")
        assert plat["cogs"] == Decimal("30800")
        assert plat["margen_neto_pct"] == Decimal("40")
        assert _fila(conn, "v_margen_producto", platform="amazon_mx", product_id=pid_q)[
            "venta_total"
        ] == Decimal("500")

        # La llave de la provisional reaparece: ahora cuenta junto con la definitiva
        _presencia(conn, provisional, "presente", vuelve)
        plat = _fila(conn, "v_target_margen_plataforma", platform="amazon_mx")
        assert plat["cargos_con_orden"] == Decimal("-12400")
        esperado = Decimal("100") * (Decimal("61500") - Decimal("12400") - Decimal("30800"))
        esperado = esperado / Decimal("46125")
        assert abs(plat["margen_neto_pct"] - esperado) < Decimal("0.0001")


# ---------------------------------------------------------------------------
# MeLi: la base es la venta; solo cambia por las reversas
# ---------------------------------------------------------------------------


def test_meli_base_venta_y_solo_cambia_por_reversas():
    with db_desde_template("orbit_a2_meli", autocommit=True) as (conn, _dsn):
        conn.execute("SET TIME ZONE 'UTC'")
        _fresco(conn)
        run = _run(conn)
        hoy = _hoy(conn)
        pid = _producto(
            conn, "SKU-M", costos=[(("500", "MXN"), hoy - dt.timedelta(days=200), None)]
        )
        for i in range(60):
            fecha = hoy - dt.timedelta(days=100 - i)
            orden = f"M-{i}"
            _venta(conn, run, platform="meli", pid=pid, fecha=fecha, monto="1000", order_id=orden)
            _cargo(
                conn,
                run,
                platform="meli",
                fecha=fecha,
                monto="-200",
                fee_type="comision",
                order_id=orden,
            )
        linea = _fila(conn, "v_margen_linea", platform="meli", order_id="M-0")
        assert linea["base"] == linea["venta"] == Decimal("1000")
        plat = _fila(conn, "v_target_margen_plataforma", platform="meli")
        assert plat["margen_neto_pct"] == Decimal("30")

        _cargo(
            conn,
            run,
            platform="meli",
            fecha=hoy - dt.timedelta(days=100),
            monto="100",
            fee_type="comision",
            order_id="M-0",
            source_event_id="meli|reversal|M-0",
            es_reversa=True,
        )
        plat = _fila(conn, "v_target_margen_plataforma", platform="meli")
        assert plat["cargos_con_orden"] == Decimal("-11900")
        esperado = Decimal("100") * (Decimal("60000") - Decimal("11900") - Decimal("30000"))
        esperado = esperado / Decimal("60000")
        assert abs(plat["margen_neto_pct"] - esperado) < Decimal("0.0001")


# ---------------------------------------------------------------------------
# Cobertura de base al 90 %: se abstiene; la cobertura exige costo Y base
# ---------------------------------------------------------------------------


def test_cobertura_de_base_90_por_ciento_se_abstiene():
    with db_desde_template("orbit_a2_cob", autocommit=True) as (conn, _dsn):
        conn.execute("SET TIME ZONE 'UTC'")
        _fresco(conn)
        run = _run(conn)
        hoy = _hoy(conn)
        pid = _producto(
            conn, "SKU-C", costos=[(("100", "MXN"), hoy - dt.timedelta(days=200), None)]
        )
        for i in range(60):
            fecha = hoy - dt.timedelta(days=100 - i)
            ev = _venta(conn, run, pid=pid, fecha=fecha, monto="100", order_id=f"C-{i}")
            if i < 54:
                _desglose(conn, ev, run, articulo="100")

        prod = _fila(conn, "v_margen_producto", platform="amazon_mx", product_id=pid)
        assert prod["venta_total"] == Decimal("6000")
        assert prod["venta_cubierta"] == Decimal("5400")
        assert prod["cobertura"] == Decimal("0.9")
        assert prod["cogs"] == Decimal("5400")
        assert prod["margen_neto_pct"] is None
        assert prod["margen_vigente_pct"] is None
        plat = _fila(conn, "v_target_margen_plataforma", platform="amazon_mx")
        assert plat["cobertura"] == Decimal("0.9")
        assert plat["margen_neto_pct"] is None


def test_costo_ausente_y_costo_en_otra_moneda_es_null():
    with db_desde_template("orbit_a2_sincosto", autocommit=True) as (conn, _dsn):
        conn.execute("SET TIME ZONE 'UTC'")
        _fresco(conn)
        run = _run(conn)
        hoy = _hoy(conn)
        pid_otra = _producto(
            conn, "SKU-USD", costos=[(("300", "USD"), hoy - dt.timedelta(days=200), None)]
        )
        pid_nada = _producto(conn, "SKU-NADA")
        ev1 = _venta(
            conn, run, pid=pid_otra, fecha=hoy - dt.timedelta(days=40), monto="1000", order_id="S-1"
        )
        _desglose(conn, ev1, run, articulo="750")
        ev2 = _venta(
            conn, run, pid=pid_nada, fecha=hoy - dt.timedelta(days=40), monto="1000", order_id="S-2"
        )
        _desglose(conn, ev2, run, articulo="750")

        l1 = _fila(conn, "v_margen_linea", order_id="S-1")
        assert l1["costo_historico"] is None and l1["costo_vigente"] is None
        assert l1["base"] == Decimal("750")
        l2 = _fila(conn, "v_margen_linea", order_id="S-2")
        assert l2["costo_historico"] is None and l2["costo_vigente"] is None
        for pid in (pid_otra, pid_nada):
            prod = _fila(conn, "v_margen_producto", platform="amazon_mx", product_id=pid)
            assert prod["cobertura"] == Decimal("0")
            assert prod["margen_neto_pct"] is None


# ---------------------------------------------------------------------------
# Cargos sin tipo y dos monedas
# ---------------------------------------------------------------------------


def test_cargo_sin_tipo_nulifica_margen_y_se_cuenta():
    with db_desde_template("orbit_a2_sintipo", autocommit=True) as (conn, _dsn):
        conn.execute("SET TIME ZONE 'UTC'")
        _fresco(conn)
        run = _run(conn)
        hoy = _hoy(conn)
        pid = _producto(
            conn, "SKU-T", costos=[(("500", "MXN"), hoy - dt.timedelta(days=200), None)]
        )
        for i in range(60):
            fecha = hoy - dt.timedelta(days=100 - i)
            orden = f"T-{i}"
            ev = _venta(conn, run, pid=pid, fecha=fecha, monto="1000", order_id=orden)
            _desglose(conn, ev, run, articulo="750")
            _cargo(conn, run, fecha=fecha, monto="-200", fee_type="referral_fee", order_id=orden)
        _cargo(
            conn, run, fecha=hoy - dt.timedelta(days=40), monto="-10", fee_type=None, order_id="T-0"
        )

        plat = _fila(conn, "v_target_margen_plataforma", platform="amazon_mx")
        assert plat["fees_sin_tipo"] == 1
        assert plat["margen_neto_pct"] is None
        assert plat["margen_vigente_pct"] is None
        prod = _fila(conn, "v_margen_producto", platform="amazon_mx", product_id=pid)
        assert prod["fees_sin_tipo"] == Decimal("1")
        assert prod["margen_neto_pct"] is None
        assert prod["margen_vigente_pct"] is None


@pytest.mark.parametrize(
    ("cargo", "fees_esperados"),
    [
        ({"monto": "-10", "fee_type": "isr", "moneda": "USD"}, 0),
        ({"monto": "-10", "fee_type": None, "moneda": "MXN"}, 1),
    ],
)
def test_cargo_sin_pedido_con_otra_moneda_o_sin_tipo_nulifica_margen_vigente(cargo, fees_esperados):
    with db_desde_template("orbit_a2_sinorden_guard", autocommit=True) as (conn, _dsn):
        conn.execute("SET TIME ZONE 'UTC'")
        _fresco(conn)
        run = _run(conn)
        hoy = _hoy(conn)
        pid = _producto(
            conn, "SKU-SO", costos=[(("500", "MXN"), hoy - dt.timedelta(days=200), None)]
        )
        for i in range(60):
            fecha = hoy - dt.timedelta(days=100 - i)
            orden = f"SO-{i}"
            ev = _venta(conn, run, pid=pid, fecha=fecha, monto="1000", order_id=orden)
            _desglose(conn, ev, run, articulo="750")
        _cargo(conn, run, fecha=hoy - dt.timedelta(days=30), order_id=None, **cargo)

        plat = _fila(conn, "v_target_margen_plataforma", platform="amazon_mx")
        assert plat["fees_sin_tipo"] == fees_esperados
        assert plat["margen_neto_pct"] is None
        assert plat["margen_vigente_pct"] is None


def test_familia_margenes_nulos_con_otra_moneda_del_mercado_fuera_de_la_familia():
    with db_desde_template("orbit_a2_familia_vp", autocommit=True) as (conn, _dsn):
        conn.execute("SET TIME ZONE 'UTC'")
        _fresco(conn)
        run = _run(conn)
        hoy = _hoy(conn)
        pid = _producto(
            conn, "SKU-FAM", costos=[(("500", "MXN"), hoy - dt.timedelta(days=200), None)]
        )
        fid = _familia(conn, "amazon_mx", "Familia Moneda")
        _asigna(conn, pid, "amazon_mx", fid)
        for i in range(30):
            fecha = hoy - dt.timedelta(days=100 - i)
            orden = f"FAM-{i}"
            ev = _venta(conn, run, pid=pid, fecha=fecha, monto="1000", order_id=orden)
            _desglose(conn, ev, run, articulo="750")
        otro = _producto(conn, "SKU-OTRA-MONEDA")
        _venta(
            conn,
            run,
            pid=otro,
            fecha=hoy - dt.timedelta(days=40),
            monto="100",
            moneda="USD",
            order_id="OTRO-USD",
        )

        fila = _fila(conn, "v_margen_familia", platform="amazon_mx", familia_id=fid)
        assert fila["margen_neto_pct"] is None
        assert fila["margen_vigente_pct"] is None


def test_dos_monedas_nulifica_moneda_y_margen():
    with db_desde_template("orbit_a2_monedas", autocommit=True) as (conn, _dsn):
        conn.execute("SET TIME ZONE 'UTC'")
        _fresco(conn)
        run = _run(conn)
        hoy = _hoy(conn)
        pid = _producto(
            conn, "SKU-2M", costos=[(("500", "MXN"), hoy - dt.timedelta(days=200), None)]
        )
        for i in range(60):
            fecha = hoy - dt.timedelta(days=100 - i)
            orden = f"B-{i}"
            ev = _venta(conn, run, pid=pid, fecha=fecha, monto="1000", order_id=orden)
            _desglose(conn, ev, run, articulo="750")
        ev_usd = _venta(
            conn,
            run,
            pid=pid,
            fecha=hoy - dt.timedelta(days=60),
            monto="100",
            moneda="USD",
            order_id="B-USD",
        )
        _desglose(conn, ev_usd, run, articulo="100", moneda="USD")

        plat = _fila(conn, "v_target_margen_plataforma", platform="amazon_mx")
        assert plat["moneda"] is None
        assert plat["margen_neto_pct"] is None
        assert plat["margen_vigente_pct"] is None
        prod = _fila(conn, "v_margen_producto", platform="amazon_mx", product_id=pid)
        assert prod["moneda"] is None
        assert prod["margen_neto_pct"] is None
        assert prod["margen_vigente_pct"] is None


# ---------------------------------------------------------------------------
# Sin cambios: base = venta, sin ausentes ni reversas, vieja contra nueva
# ---------------------------------------------------------------------------


def _cargar_viejas(conn) -> None:
    """Las vistas de hoy (0092) en el esquema viejo, sobre las mismas tablas."""
    conn.execute("CREATE SCHEMA viejo")
    conn.execute("SET search_path = viejo, public")
    try:
        conn.execute(_sql(MIGRATIONS_DIR / "0092_temporada01_margen_vigente.sql"))
    finally:
        conn.execute("SET search_path = public")


def test_sin_cambios_vieja_contra_nueva():
    from psycopg.rows import dict_row

    with db_desde_template("orbit_a2_sc", autocommit=True) as (conn, _dsn):
        conn.execute("SET TIME ZONE 'UTC'")
        _fresco(conn)
        run = _run(conn)
        hoy = _hoy(conn)
        _cargar_viejas(conn)

        # amazon_mx: P1 con costo que cambia por fecha (hist vs vig), P2 con
        # costo vencido (cubierta hist, no vig), P3 con costo nuevo (no hist,
        # si vig). P1 y P2 comparten familia hija de un padre.
        p1 = _producto(
            conn,
            "SC-P1",
            costos=[
                (("300", "MXN"), hoy - dt.timedelta(days=200), hoy - dt.timedelta(days=50)),
                (("400", "MXN"), hoy - dt.timedelta(days=50), None),
            ],
        )
        p2 = _producto(
            conn,
            "SC-P2",
            costos=[(("200", "MXN"), hoy - dt.timedelta(days=200), hoy - dt.timedelta(days=60))],
        )
        p3 = _producto(
            conn,
            "SC-P3",
            costos=[(("100", "MXN"), hoy - dt.timedelta(days=20), None)],
        )
        padre = _familia(conn, "amazon_mx", "SC Padre")
        hija = _familia(conn, "amazon_mx", "SC Hija", padre_id=padre)
        _asigna(conn, p1, "amazon_mx", hija)
        _asigna(conn, p2, "amazon_mx", hija)

        for i in range(65):
            fecha = hoy - dt.timedelta(days=100 - i)
            orden = f"SC-P1-{i}"
            ev = _venta(conn, run, pid=p1, fecha=fecha, monto="1000", order_id=orden)
            _desglose(conn, ev, run, articulo="1000")
            _cargo(conn, run, fecha=fecha, monto="-200", fee_type="referral_fee", order_id=orden)
        for i in range(10):
            fecha = hoy - dt.timedelta(days=70 - i)
            orden = f"SC-P2-{i}"
            ev = _venta(conn, run, pid=p2, fecha=fecha, monto="500", order_id=orden)
            _desglose(conn, ev, run, articulo="500")
        for i in range(5):
            fecha = hoy - dt.timedelta(days=40 - i)
            orden = f"SC-P3-{i}"
            ev = _venta(conn, run, pid=p3, fecha=fecha, monto="400", order_id=orden)
            _desglose(conn, ev, run, articulo="400")

        # Pedido de dos lineas: P1 y P3 el mismo dia; el cargo se prorratea
        # distinto en historico (solo P1 cubierta) que en vigente (ambas).
        orden_2p = "SC-2P"
        fecha_2p = hoy - dt.timedelta(days=40)
        ev_1 = _venta(conn, run, pid=p1, fecha=fecha_2p, monto="1000", order_id=orden_2p)
        _desglose(conn, ev_1, run, articulo="1000")
        ev_3 = _venta(conn, run, pid=p3, fecha=fecha_2p, monto="400", order_id=orden_2p)
        _desglose(conn, ev_3, run, articulo="400")
        _cargo(
            conn,
            run,
            fecha=hoy - dt.timedelta(days=20),
            monto="-120",
            fee_type="referral_fee",
            order_id=orden_2p,
        )
        _cargo(
            conn,
            run,
            fecha=hoy - dt.timedelta(days=20),
            monto="-30",
            fee_type="closing",
            order_id=orden_2p,
            kind="refund",
        )
        _cargo(
            conn,
            run,
            fecha=hoy - dt.timedelta(days=20),
            monto="-15",
            fee_type="isr",
            order_id=orden_2p,
            kind="withholding",
        )
        # Cargos sin pedido y un cargo de ads que no debe entrar
        _cargo(conn, run, fecha=hoy - dt.timedelta(days=30), monto="-50", fee_type="isr")
        _cargo(
            conn,
            run,
            fecha=hoy - dt.timedelta(days=25),
            monto="-20",
            fee_type="refund",
            kind="refund",
        )
        _cargo(conn, run, fecha=hoy - dt.timedelta(days=24), monto="-9999", fee_type="ads")

        # amazon_us: cargo sin tipo para comparar guardas y conteo
        pu = _producto(conn, "SC-PU", costos=[(("200", "USD"), hoy - dt.timedelta(days=200), None)])
        for i in range(65):
            fecha = hoy - dt.timedelta(days=100 - i)
            orden = f"SC-PU-{i}"
            ev = _venta(
                conn,
                run,
                platform="amazon_us",
                pid=pu,
                fecha=fecha,
                monto="500",
                moneda="USD",
                order_id=orden,
            )
            _desglose(conn, ev, run, articulo="500", moneda="USD")
        _cargo(
            conn,
            run,
            platform="amazon_us",
            fecha=hoy - dt.timedelta(days=30),
            monto="-5",
            fee_type=None,
            order_id="SC-PU-0",
            moneda="USD",
        )

        # MeLi: base = venta sin desglose, con cargo por pedido y sin pedido
        pm = _producto(conn, "SC-PM", costos=[(("300", "MXN"), hoy - dt.timedelta(days=200), None)])
        for i in range(65):
            fecha = hoy - dt.timedelta(days=100 - i)
            orden = f"SC-PM-{i}"
            _venta(conn, run, platform="meli", pid=pm, fecha=fecha, monto="800", order_id=orden)
            _cargo(
                conn,
                run,
                platform="meli",
                fecha=fecha,
                monto="-100",
                fee_type="comision",
                order_id=orden,
            )
        _cargo(
            conn,
            run,
            platform="meli",
            fecha=hoy - dt.timedelta(days=30),
            monto="-7",
            fee_type="isr",
        )

        for vista, orden in (
            ("v_target_margen_plataforma", "platform"),
            ("v_margen_producto", "platform, product_id"),
            ("v_margen_familia", "platform, familia_id"),
        ):
            with conn.cursor(row_factory=dict_row) as cur:
                nuevas = cur.execute(f"SELECT * FROM {vista} ORDER BY {orden}").fetchall()
                viejas = cur.execute(f"SELECT * FROM viejo.{vista} ORDER BY {orden}").fetchall()
            assert len(nuevas) == len(viejas) and nuevas, (vista, len(nuevas), len(viejas))
            for i, (n, v) in enumerate(zip(nuevas, viejas, strict=True)):
                assert n == v, (vista, i, {k: (n[k], v[k]) for k in n if n[k] != v[k]})


# ---------------------------------------------------------------------------
# Permisos, comentarios e ida-reversa-ida
# ---------------------------------------------------------------------------


def _foto(conn) -> dict:
    vistas = (
        "v_target_margen_plataforma",
        "v_margen_producto",
        "v_margen_familia",
        "v_economia_producto",
        "v_margen_plataforma",
        "v_margen_linea",
        "v_margen_producto_cuenta",
        "v_margen_fresco_plataforma",
        "v_ledger_cargo",
        "v_ledger_vigente",
        "v_contribucion_cobertura",
        "v_contribucion_entidad",
        "v_precio_venta_unidad",
        "v_tacos",
        "v_desfase_gasto_ads",
    )
    foto = {}
    for vista in vistas:
        oid = conn.execute("SELECT to_regclass(%s)::oid", (f"public.{vista}",)).fetchone()[0]
        if oid is None:
            foto[vista] = None
            continue
        definicion = conn.execute("SELECT pg_get_viewdef(%s::oid, true)", (oid,)).fetchone()[0]
        comentario = conn.execute("SELECT obj_description(%s::oid, 'pg_class')", (oid,)).fetchone()[
            0
        ]
        columnas = conn.execute(
            "SELECT attname, format_type(atttypid, atttypmod) FROM pg_attribute"
            " WHERE attrelid = %s AND attnum > 0 AND NOT attisdropped ORDER BY attnum",
            (oid,),
        ).fetchall()
        permisos = []
        for rol in ROLES:
            for priv in ("SELECT", "INSERT", "UPDATE", "DELETE"):
                ok = conn.execute(
                    "SELECT coalesce(has_table_privilege(%s, %s::oid, %s), false)",
                    (rol, oid, priv),
                ).fetchone()[0]
                permisos.append((rol, priv, ok))
        foto[vista] = (
            _SIN_RELOJ.sub("<ts>", definicion),
            comentario,
            tuple(columnas),
            tuple(permisos),
        )
    return foto


@contextlib.contextmanager
def _db_sin_0118(prefijo: str):
    nombre = (
        f"{prefijo}_{socket.gethostname().lower().replace('-', '_')}_{os.getpid()}_{next(_NUM)}"
    )
    base = dsn_base()
    admin = psycopg.connect(base, autocommit=True)
    try:
        admin.execute(pgsql.SQL("CREATE DATABASE {}").format(pgsql.Identifier(nombre)))
        conn = psycopg.connect(base.rsplit("/", 1)[0] + f"/{nombre}", autocommit=True)
        conn.execute("SET TIME ZONE 'UTC'")
        for ruta in migraciones_canonicas():
            if ruta.name[:4].isdigit() and int(ruta.name[:4]) >= 118:
                continue
            conn.execute(ruta.read_text(encoding="utf-8"))
        yield conn
    finally:
        with contextlib.suppress(Exception):
            conn.close()
        admin.execute(
            pgsql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(pgsql.Identifier(nombre))
        )
        admin.close()


def _sonda() -> str:
    for linea in _sql(IDA).splitlines()[:10]:
        if linea.startswith("-- sonda-aplicada:"):
            return linea.split("-- sonda-aplicada:", 1)[1].strip().rstrip(";")
    raise AssertionError("0118 sin cabecera '-- sonda-aplicada:'")


def _sonda_da(conn) -> bool:
    return conn.execute(_sonda()).fetchone() == (True,)


def test_0118_ida_reversa_ida_deja_los_cambios_iguales():
    with _db_sin_0118("orbit_a2_ciclo") as conn:
        assert not _sonda_da(conn)
        base = _foto(conn)
        assert base["v_margen_linea"] is None
        assert base["v_margen_producto_cuenta"] is None
        assert base["v_margen_fresco_plataforma"] is None
        assert base["v_margen_plataforma"] is not None
        assert (
            conn.execute(
                "SELECT to_regprocedure('public.margen_sobre_base_pct(numeric,numeric,numeric)')"
            ).fetchone()[0]
            is None
        )

        conn.execute(_sql(IDA))
        assert _sonda_da(conn)
        ida = _foto(conn)
        assert ida["v_margen_linea"] is not None
        assert ida["v_margen_producto_cuenta"] is not None
        assert ida["v_margen_fresco_plataforma"] is not None
        assert ida["v_margen_plataforma"] is None
        assert (
            conn.execute(
                "SELECT to_regprocedure('public.margen_sobre_base_pct(numeric,numeric,numeric)')"
            ).fetchone()[0]
            is not None
        )
        # Mismos permisos y comentarios que hoy en las vistas que ya existian
        for vista in (
            "v_target_margen_plataforma",
            "v_margen_producto",
            "v_margen_familia",
            "v_economia_producto",
            "v_ledger_cargo",
            "v_ledger_vigente",
            "v_contribucion_cobertura",
            "v_contribucion_entidad",
            "v_precio_venta_unidad",
            "v_tacos",
            "v_desfase_gasto_ads",
        ):
            assert ida[vista][1] == base[vista][1], f"comentario cambio en {vista}"
            assert ida[vista][3] == base[vista][3], f"permisos cambiaron en {vista}"
            assert ida[vista][2] == base[vista][2], f"columnas cambiaron en {vista}"
        assert "v_ledger_vigente" in ida["v_ledger_cargo"][0]
        assert "fee_estimate" not in ida["v_ledger_cargo"][0]
        assert "v_margen_producto_cuenta" in ida["v_margen_producto"][0]
        assert "v_ledger_cargo" in ida["v_margen_producto_cuenta"][0]
        assert "margen_sobre_base_pct" in ida["v_margen_producto_cuenta"][0]
        assert "margen_sobre_base_pct" in ida["v_target_margen_plataforma"][0]
        assert "margen_sobre_base_pct" in ida["v_margen_familia"][0]
        assert "v_margen_fresco_plataforma" in ida["v_margen_familia"][0]
        assert "v_margen_producto" in ida["v_economia_producto"][0]
        assert "v_margen_producto_cuenta" in ida["v_economia_producto"][0]
        assert "ledger_event" not in ida["v_economia_producto"][0]
        assert "v_ledger_cargo" not in ida["v_economia_producto"][0]
        for vista in (
            "v_contribucion_cobertura",
            "v_contribucion_entidad",
            "v_precio_venta_unidad",
            "v_tacos",
        ):
            assert "v_ledger_vigente" in ida[vista][0], vista
            assert ida[vista][0].replace("v_ledger_vigente", "ledger_event") == base[vista][0], (
                vista
            )
        for rol in ROLES:
            assert (
                conn.execute(
                    "SELECT has_table_privilege(%s, 'public.v_margen_linea', 'SELECT')", (rol,)
                ).fetchone()[0]
                is True
            )

        conn.execute(_sql(REVERSA))
        assert not _sonda_da(conn)
        assert _foto(conn) == base, (
            "la reversa devuelve las definiciones, permisos y comentarios de hoy"
        )
        assert (
            conn.execute(
                "SELECT to_regprocedure('public.margen_sobre_base_pct(numeric,numeric,numeric)')"
            ).fetchone()[0]
            is None
        )

        conn.execute(_sql(IDA))
        assert _sonda_da(conn)
        assert _foto(conn) == ida, "ida, reversa e ida dejan las vistas iguales"


def test_0118_roles_leen_las_vistas_nuevas():
    with db_desde_template("orbit_a2_roles", autocommit=True) as (conn, _dsn):
        for rol in ROLES:
            conn.execute(f"SET ROLE {rol}")
            try:
                for vista in (
                    "v_margen_linea",
                    "v_margen_producto_cuenta",
                    "v_margen_fresco_plataforma",
                    "v_target_margen_plataforma",
                    "v_margen_producto",
                    "v_margen_familia",
                    "v_economia_producto",
                    "v_ledger_cargo",
                ):
                    assert conn.execute(f"SELECT count(*) FROM {vista}").fetchone()[0] >= 0, (
                        rol,
                        vista,
                    )
            finally:
                conn.execute("RESET ROLE")
