"""VENTAS 01 A2.2: traductores sobre medicion_desde_fila y Fabrica vs motor.

Prueba que cycle_target._lee_familias_ciclo, economia_revalidacion_io y
productos_io dan el mismo MedicionMargen que goals.medicion_desde_fila con
una fila completa y una con nulos; y que Fabrica (datos y web) da el mismo
margen vigente que el motor para el mismo producto.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

import pytest
from psycopg.rows import dict_row
from test_schema import _postgres_obligatorio_ausente

from app import cycle_target, economia_revalidacion_io, fabrica_datos, fabrica_web, productos_io
from app.optimizer import goals as g
from app.optimizer import productos as p
from tests.helpers.pg import db_desde_template
from tests.helpers.ventas_a2 import (
    _desglose,
    _hoy,
    _producto,
    _run,
    _venta,
)

pytestmark = pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)

HOY = dt.date(2026, 7, 1)
AHORA = dt.datetime(2026, 7, 1, 12, 0, tzinfo=dt.UTC)
FRACCION = Decimal("0.5")


class _Res:
    def __init__(self, filas):
        self.filas = filas

    def __iter__(self):
        return iter(self.filas)

    def fetchall(self):
        return list(self.filas)

    def fetchone(self):
        return self.filas[0] if self.filas else None


class _CurDict:
    def __init__(self, filas):
        self.filas = filas

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return None

    def execute(self, _sql, _params=()):
        return _Res(self.filas)


class _ConnFalsa:
    def __init__(self, *, margenes=None, parejas=None):
        self.margenes = list(margenes or [])
        self.parejas = list(parejas or [])

    def cursor(self, row_factory=None):
        return _CurDict(self.margenes)

    def execute(self, sql: str, params=()):
        low = " ".join(sql.lower().split())
        if "from ad_entity camp" in low:
            return _Res(self.parejas)
        if "from target_acos_ciclo" in low:
            return _Res([])
        raise AssertionError(f"consulta no esperada: {sql}")


def _fila_familia(familia_id: int = 7, *, nula: bool = False) -> dict:
    return {
        "familia_id": familia_id,
        "padre_id": None,
        "ventana_desde": None if nula else dt.date(2026, 5, 1),
        "ventana_hasta": None if nula else dt.date(2026, 7, 1),
        "dias_con_venta": None if nula else 70,
        "margen_neto_pct": None if nula else Decimal("30"),
        "margen_vigente_pct": None if nula else Decimal("40"),
        "ledger_fresco_at": None if nula else AHORA,
        "moneda": None if nula else "MXN",
        "cobertura_vigente": None if nula else Decimal("1"),
        "venta_total": None if nula else Decimal("1000"),
    }


def test_cycle_target_lee_familias_por_medicion_desde_fila_completa_y_nula():
    lleno = _fila_familia()
    nulo = _fila_familia(nula=True)

    res_lleno = cycle_target._lee_familias_ciclo(
        _ConnFalsa(margenes=[lleno]),
        platform="amazon_mx",
        cycle_id=1,
        hoy=HOY,
        fraccion=FRACCION,
        destino=None,
    )
    assert res_lleno.mediciones[7] == g.medicion_desde_fila(lleno)
    assert res_lleno.mediciones[7].margen_neto_pct == Decimal("40")
    assert res_lleno.mediciones[7].margen_historico_pct == Decimal("30")

    res_nula = cycle_target._lee_familias_ciclo(
        _ConnFalsa(margenes=[nulo]),
        platform="amazon_mx",
        cycle_id=1,
        hoy=HOY,
        fraccion=FRACCION,
        destino=None,
    )
    assert res_nula.mediciones[7] == g.medicion_desde_fila(nulo) == g.MEDICION_NULA


def test_economia_revalidacion_lee_familias_por_medicion_desde_fila_completa_y_nula():
    for nula in (False, True):
        fila = _fila_familia(nula=nula)
        conn = _ConnFalsa(margenes=[fila], parejas=[(7, None)])
        aplicado, detalle = economia_revalidacion_io.familia_fresca(
            conn,
            "amazon_mx",
            campaign_id=1,
            ad_entity_id=2,
            cycle_id=5,
            ahora=AHORA,
            fraccion=FRACCION,
            destino=None,
            version=p.ECONOMIA_AUTO03,
        )
        med = g.medicion_desde_fila(fila)
        esperado = str(med.margen_neto_pct) if med.margen_neto_pct is not None else None
        assert detalle["margen_neto_pct"] == esperado
        assert detalle["usada"] == ("etiqueta" if not nula else None)
        assert aplicado == (Decimal("20") if not nula else None)


def test_productos_io_lee_margenes_por_medicion_desde_fila_completa_y_nula():
    with db_desde_template("orbit_a2_lectores_prod", autocommit=True) as (conn, _dsn):
        conn.execute("SET TIME ZONE 'UTC'")
        run = _run(conn)
        hoy = _hoy(conn)
        lleno = _producto(
            conn, "A2-LLENO", costos=[(("500", "MXN"), hoy - dt.timedelta(days=200), None)]
        )
        nulo = _producto(conn, "A2-NULO")
        for i in range(30):
            fecha = hoy - dt.timedelta(days=100 - i)
            ev = _venta(conn, run, pid=lleno, fecha=fecha, monto="1000", order_id=f"LL-{i}")
            _desglose(conn, ev, run, articulo="750", envio="100")
        _venta(
            conn, run, pid=nulo, fecha=hoy - dt.timedelta(days=40), monto="1000", order_id="NU-1"
        )

        margenes = productos_io._lee_margenes_producto(conn, "amazon_mx", [lleno, nulo])
        with conn.cursor(row_factory=dict_row) as cur:
            filas = {
                f["product_id"]: f
                for f in cur.execute(
                    "SELECT * FROM v_margen_producto WHERE platform = 'amazon_mx'"
                    " AND product_id = ANY(%s)",
                    ([lleno, nulo],),
                ).fetchall()
            }
        assert margenes[lleno] == g.medicion_desde_fila(filas[lleno])
        assert margenes[lleno].margen_neto_pct == filas[lleno]["margen_vigente_pct"]
        assert margenes[lleno].margen_neto_pct is not None
        assert margenes[nulo] == g.medicion_desde_fila(filas[nulo])
        assert margenes[nulo].margen_neto_pct is None


def test_fabrica_da_el_mismo_margen_vigente_que_el_motor():
    with db_desde_template("orbit_a2_lectores_fab", autocommit=True) as (conn, _dsn):
        conn.execute("SET TIME ZONE 'UTC'")
        run = _run(conn)
        hoy = _hoy(conn)
        pid = _producto(
            conn, "A2-FAB", costos=[(("500", "MXN"), hoy - dt.timedelta(days=200), None)]
        )
        lid = conn.execute(
            "INSERT INTO listing (product_id, platform, external_id, seller_sku)"
            " VALUES (%s, 'amazon_mx', 'B0A2FAB001', 'SKU-A2-FAB') RETURNING id",
            (pid,),
        ).fetchone()[0]
        for i in range(30):
            fecha = hoy - dt.timedelta(days=100 - i)
            ev = _venta(conn, run, pid=pid, fecha=fecha, monto="1000", order_id=f"FB-{i}")
            _desglose(conn, ev, run, articulo="750", envio="100")

        with conn.cursor(row_factory=dict_row) as cur:
            fila = cur.execute(
                "SELECT * FROM v_margen_producto WHERE platform = 'amazon_mx' AND product_id = %s",
                (pid,),
            ).fetchone()
        motor = g.medicion_desde_fila(fila)
        publicaciones = fabrica_datos._publicaciones_v2(conn, "amazon_mx", [lid])
        assert publicaciones[0].margen_neto_pct == motor.margen_neto_pct
        assert publicaciones[0].margen_neto_pct == fila["margen_vigente_pct"]
        catalogo = conn.execute(fabrica_web._SQL_CATALOGO, ("amazon_mx",)).fetchall()
        pub = next(
            pub for _pid, _sku, _nombre, pubs in catalogo for pub in pubs if pub["id"] == lid
        )
        assert Decimal(pub["margen_neto_pct"]) == motor.margen_neto_pct
