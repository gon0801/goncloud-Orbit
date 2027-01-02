"""VENTAS cierre, punto 1: la evaluacion ensena el margen vigente.

Fabrica mostraba dos margenes para el mismo producto: `/evaluacion` leia
`v_economia_producto` (margen historico) y `/catalogo` y el motor leian
`margen_vigente_pct`. Con el costo cambiado, las dos cifras difieren. Aqui
se compara `/evaluacion` con `/catalogo` y con la fuente del motor en MX y
US, y en MeLi (que no entra en la API de Fabrica: es solo Amazon) con el
mismo camino de lectura que usa el adaptador.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg.rows import dict_row
from test_schema import _postgres_obligatorio_ausente

from app import api_fabrica, economia_observada
from app import evaluacion_catalogo as ec
from app.optimizer import goals as g
from tests.helpers.pg import db_desde_template
from tests.helpers.ventas_a2 import (
    _hoy,
    _run,
    _venta,
    completa_desglose,
    marca_ledger_fresco,
)

pytestmark = pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable ORBIT_TEST_DSN/localhost:5432",
)

# (clave, dias con venta, costo vigente hasta hoy, costo vigente desde hoy)
_PRODUCTOS = (
    ("A", 40, "40", "120"),  # historico 60 %, vigente -20 %
    ("B", 40, "50", "60"),  # historico 50 %, vigente 40 %
    ("C", 5, "40", "30"),  # muestra: vigente 70 %
)


def _producto_con_listing(conn, sku: str, asin: str, seller_sku: str, platform: str):
    pid = conn.execute(
        "INSERT INTO product (odoo_sku, name) VALUES (%s, %s) RETURNING id", (sku, sku)
    ).fetchone()[0]
    lid = conn.execute(
        "INSERT INTO listing (product_id, platform, external_id, seller_sku)"
        " VALUES (%s, %s, %s, %s) RETURNING id",
        (pid, platform, asin, seller_sku),
    ).fetchone()[0]
    return pid, lid


def _mundo(conn, platform: str, moneda: str, prefijo: str) -> dict[str, tuple[int, int]]:
    """Tres productos con ventas en la ventana de margen y el costo cambiado
    hoy: el costeo historico (a la fecha de la venta) y el vigente (de hoy)
    dan margenes distintos."""
    hoy = _hoy(conn)
    run = _run(conn)
    marca_ledger_fresco(conn)
    datos: dict[str, tuple[int, int]] = {}
    for clave, dias, viejo, nuevo in _PRODUCTOS:
        pid, lid = _producto_con_listing(
            conn,
            f"SKU-{clave}-{platform}",
            f"{prefijo}{clave}",
            f"SS-{clave}",
            platform,
        )
        for monto, desde, hasta in ((viejo, hoy - dt.timedelta(days=200), hoy), (nuevo, hoy, None)):
            conn.execute(
                "INSERT INTO sku_cost (product_id, cost_amount, cost_currency, includes_tax,"
                " valid_from, valid_to) VALUES (%s, %s, %s, true, %s, %s)",
                (pid, Decimal(monto), moneda, desde, hasta),
            )
        for i in range(dias):
            fecha = hoy - dt.timedelta(days=20 + dias - i)
            evento = _venta(
                conn,
                run,
                platform=platform,
                pid=pid,
                fecha=fecha,
                monto="100",
                moneda=moneda,
                order_id=f"cierre1-{clave}-{i}",
            )
            if platform != "meli":
                completa_desglose(conn, evento, articulo="100")
        datos[clave] = (pid, lid)
    return datos


def _fuente(conn, platform: str) -> dict[int, dict]:
    """La cuenta vigente: la misma fuente del catalogo (v_margen_producto) y
    de la cuenta comun que lee el motor."""
    with conn.cursor(row_factory=dict_row) as cur:
        return {
            fila["product_id"]: fila
            for fila in cur.execute(
                "SELECT m.product_id, m.dias_con_venta, m.margen_vigente_pct,"
                " m.cobertura_vigente, c.margen_vigente_sin_dias"
                " FROM v_margen_producto m"
                " JOIN v_margen_producto_cuenta c"
                "   ON c.platform = m.platform AND c.product_id = m.product_id"
                " WHERE m.platform = %s",
                (platform,),
            ).fetchall()
        }


def _texto(valor: Decimal | None) -> str | None:
    return str(valor) if valor is not None else None


def _muestra_esperada(fila: dict) -> bool:
    return fila["margen_vigente_sin_dias"] is not None and 1 <= fila["dias_con_venta"] <= 29


def _cliente(monkeypatch, dsn: str) -> TestClient:
    monkeypatch.setenv("ORBIT_DSN_READ", dsn)
    app = FastAPI()
    app.include_router(api_fabrica.router)
    return TestClient(app)


def test_evaluacion_igual_a_catalogo_con_el_costo_cambiado(monkeypatch):
    """Rojo antes: `/evaluacion` daba el margen historico (60 % y 50 %) y
    `/catalogo` el vigente (-20 % y 40 %). Tras el arreglo, margen,
    cobertura, muestra, motivos y orden son los mismos en las dos rutas y en
    la fuente del motor."""
    with db_desde_template("orbit_cierre1_eval", autocommit=True) as (conn, dsn):
        conn.execute("SET TIME ZONE 'UTC'")
        for platform, moneda, prefijo in (
            ("amazon_mx", "MXN", "B0MXCI000"),
            ("amazon_us", "USD", "B0USCI000"),
        ):
            datos = _mundo(conn, platform, moneda, prefijo)
            fuente = _fuente(conn, platform)
            with _cliente(monkeypatch, dsn) as cliente:
                respuesta = cliente.get(f"/api/fabrica/evaluacion?plataforma={platform}")
                assert respuesta.status_code == 200, respuesta.text
                de_evaluacion = {p["listing_id"]: p for p in respuesta.json()["publicaciones"]}
                respuesta = cliente.get(f"/api/fabrica/catalogo?plataforma={platform}")
                assert respuesta.status_code == 200, respuesta.text
                de_catalogo = {
                    pub["id"]: pub
                    for prod in respuesta.json()["productos"]
                    for pub in prod["publicaciones"]
                }
            assert set(de_evaluacion) == set(de_catalogo) == {lid for _, lid in datos.values()}
            for pid, lid in datos.values():
                econ = de_evaluacion[lid]["economia"]
                catalogo = de_catalogo[lid]
                fila = fuente[pid]
                # evaluacion = catalogo = motor: el margen vigente
                assert econ["margen_neto_pct"] == catalogo["margen_neto_pct"]
                assert econ["margen_neto_pct"] == _texto(fila["margen_vigente_pct"])
                assert econ["cobertura"] == _texto(fila["cobertura_vigente"])
                assert (
                    econ["dias_con_venta"] == catalogo["dias_con_venta"] == fila["dias_con_venta"]
                )
                # la muestra es la vigente (producto de 5 dias: 70 %, no 60 %)
                assert econ["integridad_ok"] is (fila["margen_vigente_sin_dias"] is not None)
                esperada = _muestra_esperada(fila)
                assert econ["muestra_limitada"] is esperada
                assert econ["muestra_margen_neto_pct"] == (
                    _texto(fila["margen_vigente_sin_dias"]) if esperada else None
                )
                # motivos: los del margen vigente
                assert de_evaluacion[lid]["motivos"] == list(
                    ec.motivos_margen(fila["margen_vigente_pct"], None)
                )
                assert ("Margen negativo." in de_evaluacion[lid]["motivos"]) is (
                    fila["margen_vigente_pct"] is not None and fila["margen_vigente_pct"] < 0
                )
                assert ("Margen negativo." in catalogo["motivos"]) is (
                    fila["margen_vigente_pct"] is not None and fila["margen_vigente_pct"] < 0
                )
            # el costo cambiado de verdad movio las cifras: A queda negativa
            assert fuente[datos["A"][0]]["margen_vigente_pct"] == Decimal("-20.0000000000000000")
            # orden por margen vigente, NULL al final y desempate listing_id
            por_margen = sorted(
                (lid, fuente[pid]["margen_vigente_pct"]) for pid, lid in datos.values()
            )
            con_valor = sorted(
                ((lid, m) for lid, m in por_margen if m is not None), key=lambda par: -par[1]
            )
            sin_valor = [lid for lid, m in por_margen if m is None]
            assert [p["listing_id"] for p in de_evaluacion.values()] == (
                [lid for lid, _ in con_valor] + sin_valor
            )


def test_evaluacion_de_meli_es_la_vigente_como_el_motor():
    """MeLi no entra en `/evaluacion` (la API de Fabrica es solo Amazon), pero
    su economia sale de `economia_observada` y debe ser la misma vigente que
    leen el catalogo (la vista) y el motor (v_margen_producto)."""
    with db_desde_template("orbit_cierre1_meli", autocommit=True) as (conn, _dsn):
        conn.execute("SET TIME ZONE 'UTC'")
        datos = _mundo(conn, "meli", "MXN", "MLMCI000")
        fuente = _fuente(conn, "meli")
        economia = economia_observada.por_listing(conn, "meli")
        for pid, lid in datos.values():
            econ = economia[lid]
            fila = fuente[pid]
            with conn.cursor(row_factory=dict_row) as cur:
                margen = cur.execute(
                    "SELECT * FROM v_margen_producto WHERE platform = 'meli' AND product_id = %s",
                    (pid,),
                ).fetchone()
            medido = g.medicion_desde_fila(margen)
            # evaluacion = catalogo = motor
            assert econ.margen_neto_pct == fila["margen_vigente_pct"] == medido.margen_neto_pct
            assert econ.cobertura == fila["cobertura_vigente"] == medido.cobertura
            assert econ.integridad_ok is (fila["margen_vigente_sin_dias"] is not None)
            esperada = _muestra_esperada(fila)
            assert econ.muestra_limitada is esperada
            assert econ.muestra_margen_neto_pct == (
                fila["margen_vigente_sin_dias"] if esperada else None
            )
            assert list(ec.motivos_margen(econ.margen_neto_pct, None)) == list(
                ec.motivos_margen(medido.margen_neto_pct, None)
            )
        assert fuente[datos["A"][0]]["margen_vigente_pct"] is not None
        assert fuente[datos["A"][0]]["margen_vigente_pct"] < 0
