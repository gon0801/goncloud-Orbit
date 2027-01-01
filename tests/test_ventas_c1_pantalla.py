"""VENTAS 01 C.1, commit 2: la pantalla de Contribucion y su lectura.

Cubre el gasto cubierto por mercado, la fila de campana parcial, las clases en
lenguaje llano, el rango invertido ordenado y la etiqueta unica.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from test_schema import _postgres_obligatorio_ausente

from app import dashboard_contribucion as dc
from app import ui_contribucion as uc
from app.etiquetas import CLASES_CONTRIBUCION, ETIQUETA_CONTRIBUCION
from app.main import app
from tests.helpers.pg import db_desde_template
from tests.test_ventas_c1_contribucion import (
    _entidad,
    _metrica,
    _producto,
    _run,
    _venta,
    _ventana,
)

pytestmark = pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)

_INSTANTE = dt.datetime(2026, 12, 20, 12, 0, tzinfo=dt.UTC)


def _payload_plataforma(**extra) -> dict:
    return {
        "ventana": {"desde": "2026-05-28", "hasta": "2026-08-16"},
        "filas": [],
        **(extra or {}),
    }


def _item(
    nombre: str = "Camp MX",
    sin_halo: str | None = "26.0000",
    con_halo: str | None = "50.0000",
    *,
    motivo: str | None = None,
    moneda: str = "MXN",
) -> dict:
    return {
        "ad_entity_id": 1,
        "nombre": nombre,
        "contrib_sin_halo": sin_halo,
        "contrib_con_halo": con_halo,
        "moneda": moneda,
        "metric_date_from": "2026-05-28",
        "metric_date_to": "2026-08-16",
        "fx_source": None,
        "motivo_ausencia": motivo,
        "etiqueta": ETIQUETA_CONTRIBUCION,
    }


def _html(monkeypatch, payload: dict) -> str:
    from app import ui
    from app.api import _conexion_lectura

    monkeypatch.setattr(ui.dash, "contribucion_campanas", lambda conn: payload)
    app.dependency_overrides[_conexion_lectura] = lambda: None
    try:
        return TestClient(app).get("/contribucion").text
    finally:
        app.dependency_overrides.pop(_conexion_lectura, None)


def _fila_de(html: str, nombre: str) -> str:
    import re

    filas = [f for f in re.findall(r"<tr>.*?</tr>", html, re.S) if f">{nombre}</td>" in f]
    assert len(filas) == 1, f"la campana {nombre} debe aparecer en una sola fila"
    return filas[0]


def test_gasto_cubierto_texto_y_redondeo():
    assert dc._gasto_cubierto(None, None)["gasto_cubierto_texto"] == "Sin dato"
    assert dc._gasto_cubierto(Decimal("0"), Decimal("0"))["gasto_cubierto_texto"] == "Sin dato"
    cero = dc._gasto_cubierto(Decimal("0"), Decimal("0"))
    assert cero["gasto_cubierto_pct"] is None
    assert "0 %" not in cero["gasto_cubierto_texto"]
    assert "100 %" not in cero["gasto_cubierto_texto"]
    todo = dc._gasto_cubierto(Decimal("50"), Decimal("50"))
    assert todo["gasto_cubierto_texto"] == (
        "Esta cuenta incluye todo el gasto en anuncios de estos 90 días"
    )
    assert todo["gasto_cubierto_pct"] == 100
    casi = dc._gasto_cubierto(Decimal("100"), Decimal("99.96"))
    assert casi["gasto_cubierto_texto"] == (
        "Esta cuenta incluye el 99 % del gasto en anuncios de estos 90 días;"
        " del resto falta algún dato"
    )
    assert casi["gasto_cubierto_pct"] == 99
    noventa_y_ocho = dc._gasto_cubierto(Decimal("100"), Decimal("98"))
    assert noventa_y_ocho["gasto_cubierto_texto"] == (
        "Esta cuenta incluye el 98 % del gasto en anuncios de estos 90 días;"
        " del resto falta algún dato"
    )


def test_clases_en_lenguaje_llano_y_nota_fija(monkeypatch):
    assert CLASES_CONTRIBUCION == {
        "pos": "Deja dinero antes de comisiones",
        "cruza": "Puede ganar o perder",
        "neg": "Pierde dinero",
        "sin": "Sin dato",
    }
    payload = {
        "plataformas": {
            "amazon_mx": _payload_plataforma(
                filas=[
                    _item(nombre="A", sin_halo="5", con_halo="10"),
                    _item(nombre="B", sin_halo="-5", con_halo="10"),
                    _item(nombre="C", sin_halo="-10", con_halo="-5"),
                    _item(nombre="D", sin_halo=None, con_halo=None, motivo="sin precio"),
                ],
                gasto_cubierto_texto=(
                    "Esta cuenta incluye el 98 % del gasto en anuncios de estos 90 días;"
                    " del resto falta algún dato"
                ),
            ),
            "amazon_us": _payload_plataforma(
                filas=[],
                gasto_cubierto_texto=(
                    "Esta cuenta incluye todo el gasto en anuncios de estos 90 días"
                ),
            ),
        }
    }
    html = _html(monkeypatch, payload)
    assert "Deja dinero antes de comisiones" in html
    assert "Puede ganar o perder" in html
    assert "Pierde dinero" in html
    assert "Faltan comisiones" not in html
    assert (
        "Cada rango compara dos cuentas: solo el producto anunciado, o todo lo que"
        " compró ese cliente." in html
    )
    assert "Positiva" not in html and "Negativa" not in html and "Cruza 0" not in html
    assert (
        "Esta cuenta incluye el 98 % del gasto en anuncios de estos 90 días;"
        " del resto falta algún dato" in html
    )
    assert "Esta cuenta incluye todo el gasto en anuncios de estos 90 días" in html


def test_fila_ordena_el_rango_invertido_antes_de_clasificar_y_dibujar(monkeypatch):
    fila = uc._fila(_item(sin_halo="10.0000", con_halo="-5.0000"), None)
    assert fila["clase"] == "cruza"
    assert fila["etiqueta"] == "Puede ganar o perder"
    assert fila["texto"] == "-5.00 .. 10.00"

    payload = {
        "plataformas": {
            "amazon_mx": _payload_plataforma(
                filas=[_item(nombre="Invertida", sin_halo="10.0000", con_halo="-5.0000")]
            ),
            "amazon_us": _payload_plataforma(filas=[]),
        }
    }
    html = _html(monkeypatch, payload)
    row = _fila_de(html, "Invertida")
    assert "contribucion-cruza" in row
    assert "-5.00 .. 10.00" in row


def test_campana_parcial_lo_dice_en_su_fila(monkeypatch):
    payload = {
        "plataformas": {
            "amazon_mx": _payload_plataforma(
                filas=[
                    _item(
                        nombre="Camp parcial",
                        motivo="falta el costo o el precio de algún producto",
                    )
                ]
            ),
            "amazon_us": _payload_plataforma(filas=[]),
        }
    }
    html = _html(monkeypatch, payload)
    row = _fila_de(html, "Camp parcial")
    assert "Parte de su gasto sin cifra" in row
    assert "falta el costo o el precio de algún producto" in row


@pytest.mark.parametrize("valor", ["Positiva", "Negativa", "Cruza 0", "pre-cargos"])
def test_pagina_sin_jerga_vieja(monkeypatch, valor):
    payload = {
        "plataformas": {
            "amazon_mx": _payload_plataforma(
                filas=[_item(nombre="Camp MX")],
                gasto_cubierto_texto=(
                    "Esta cuenta incluye el 98 % del gasto en anuncios de estos 90 días;"
                    " del resto falta algún dato"
                ),
            ),
            "amazon_us": _payload_plataforma(filas=[]),
        }
    }
    html = _html(monkeypatch, payload)
    assert valor not in html


def _sembrar_pantalla(conn):
    """MX con 98 de gasto cubierto de 100. Una campana con dos grupos: uno
    publica (98) y el otro no tiene costo (2), asi que la fila es parcial."""
    d_from, d_to = _ventana()
    dia = d_to - dt.timedelta(days=5)
    run = _run(conn)
    pid_a, lid_a = _producto(
        conn, run, "SKU-PA", "amazon_mx", "ASIN-PA", 250, "MXN", 40, d_from - dt.timedelta(days=1)
    )
    pid_b, lid_b = _producto(conn, run, "SKU-PB", "amazon_mx", "ASIN-PB", 250, "MXN")
    cam = _entidad(conn, "amazon_mx", "campaign", "C-PANT")
    conn.execute("UPDATE ad_entity SET name = 'C-PANT' WHERE id = %s", (cam,))
    ag_a = _entidad(conn, "amazon_mx", "ad_group", "AG-PANT-A", cam)
    ag_b = _entidad(conn, "amazon_mx", "ad_group", "AG-PANT-B", cam)
    kw_a = _entidad(conn, "amazon_mx", "keyword", "KW-PANT-A", ag_a)
    kw_b = _entidad(conn, "amazon_mx", "keyword", "KW-PANT-B", ag_b)
    _entidad(conn, "amazon_mx", "product_ad", "PA-PANT-A", ag_a, listing_id=lid_a)
    _entidad(conn, "amazon_mx", "product_ad", "PA-PANT-B", ag_b, listing_id=lid_b)
    _venta(conn, run, "amazon_mx", pid_a, dia, 100, 100, "S-PANT-A")
    _venta(conn, run, "amazon_mx", pid_b, dia, 50, 100, "S-PANT-B")
    _metrica(conn, run, kw_a, dia, 98, 100, 60)
    _metrica(conn, run, kw_b, dia, 2, 10, 5)
    return {"kw_a": kw_a, "kw_b": kw_b, "dia": dia}


def test_gasto_cubierto_por_mercado_contra_sql_aparte_y_campana_parcial(monkeypatch):
    with db_desde_template("orbit_c1_pantalla", autocommit=True) as (conn, dsn):
        conn.execute("SET TIME ZONE 'UTC'")
        _sembrar_pantalla(conn)
        d_from, d_to = _ventana()
        total, cubierto = conn.execute(
            """
            SELECT sum(cost),
                   sum(cost) FILTER (
                       WHERE ad_entity_id IN (SELECT ad_entity_id FROM v_contribucion_entidad)
                   )
              FROM ads_metric_observation m
              JOIN ad_entity e ON e.id = m.ad_entity_id
             WHERE e.platform = 'amazon_mx'::platform
               AND e.kind IN ('keyword', 'product_target')
               AND m.metric_date BETWEEN %s AND %s
            """,
            (d_from, d_to),
        ).fetchone()
        assert Decimal(total) == Decimal("100")
        assert Decimal(cubierto) == Decimal("98")

        dc.invalidar_cache_contribucion()
        monkeypatch.setenv("ORBIT_DSN_READ", dsn)
        cliente = TestClient(app)
        api = cliente.get("/api/dashboard/contribucion").json()
        mx = api["plataformas"]["amazon_mx"]
        assert mx["gasto_cubierto_pct"] == 98
        assert mx["gasto_cubierto_texto"] == (
            "Esta cuenta incluye el 98 % del gasto en anuncios de estos 90 días;"
            " del resto falta algún dato"
        )
        assert Decimal(mx["gasto_total"]) == Decimal(total)
        assert Decimal(mx["gasto_cubierto"]) == Decimal(cubierto)
        assert [f["nombre"] for f in mx["filas"]] == ["C-PANT"]

        html = cliente.get("/contribucion").text
        assert (
            "Esta cuenta incluye el 98 % del gasto en anuncios de estos 90 días;"
            " del resto falta algún dato" in html
        )
        row = _fila_de(html, "C-PANT")
        assert "Parte de su gasto sin cifra" in row
        assert ETIQUETA_CONTRIBUCION in html
        dc.invalidar_cache_contribucion()
