"""VENTAS 01 C.3a por la ruta real: Dinero y Resumen.

Base canonica desechable, reloj fijo y peticiones GET a las paginas y a sus
APIs gemelas. Cubre la ventana de 90 dias y la cobertura de Dinero (P2 2 y 3),
el «antes» sin asterisco (P2 6), la media de ordenes con un decimal (P2 7),
el «ayer» unico (P2 10) y el orden de «ultima semana» (P2 11).
"""

from __future__ import annotations

import datetime as dt
import re
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from test_schema import _postgres_obligatorio_ausente

from app import api_dashboard as dash
from app.formato import fecha_corta
from app.main import app
from tests.helpers.pg import db_desde_template

_skip_db = pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)

INSTANTE = dt.datetime(2026, 12, 20, 12, 0, tzinfo=dt.UTC)
HOY = dt.date(2026, 12, 20)
HASTA = dt.date(2026, 12, 19)


def _reloj(monkeypatch, instante: dt.datetime = INSTANTE) -> None:
    monkeypatch.setattr(dash, "_ahora_utc", lambda: instante)


def _entidad(conn, platform: str, kind: str, external: str, parent=None, match=None, texto=None):
    return conn.execute(
        "INSERT INTO ad_entity (platform, kind, external_id, parent_id, match_type, keyword_text)"
        " VALUES (%s, %s, %s, %s, %s, %s) RETURNING id",
        (platform, kind, external, parent, match, texto),
    ).fetchone()[0]


def _estado(conn, entidad: int, status: str = "ENABLED") -> None:
    conn.execute(
        "INSERT INTO ad_entity_state (ad_entity_id, status, synced_at) VALUES (%s, %s, %s)",
        (entidad, status, INSTANTE),
    )


def _run(conn) -> int:
    return conn.execute(
        "INSERT INTO ingest_run (source, ok) VALUES ('c3', true) RETURNING id"
    ).fetchone()[0]


def _metrica(
    conn,
    run: int,
    entidad: int,
    fecha: dt.date,
    *,
    cost,
    revenue,
    clicks: int = 1,
    orders: int = 0,
    moneda: str = "MXN",
) -> None:
    observado = dt.datetime(fecha.year, fecha.month, fecha.day, 8, tzinfo=dt.UTC) + dt.timedelta(
        days=1
    )
    conn.execute(
        "INSERT INTO ads_metric_observation (ad_entity_id, metric_date, observed_at,"
        " metric_currency, cost, ad_revenue, clicks, orders, ingest_run_id)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (
            entidad,
            fecha,
            observado,
            moneda,
            Decimal(str(cost)),
            Decimal(str(revenue)),
            clicks,
            orders,
            run,
        ),
    )


def _semilla_dinero(conn, *, desde: dt.date, hasta: dt.date) -> None:
    run = _run(conn)
    camp = _entidad(conn, "amazon_mx", "campaign", "c-dinero")
    ag = _entidad(conn, "amazon_mx", "ad_group", "ag-dinero", parent=camp)
    kw = _entidad(conn, "amazon_mx", "keyword", "kw-dinero", parent=ag, match="EXACT", texto="kw")
    for ent in (camp, ag, kw):
        _estado(conn, ent)
    fechas = [desde + dt.timedelta(days=i) for i in range(90)]
    faltan = {fechas[0], fechas[10], fechas[40]}
    for fecha in fechas:
        if fecha in faltan:
            continue
        _metrica(conn, run, kw, fecha, cost=10, revenue=100, clicks=2, orders=1)
        _metrica(conn, run, camp, fecha, cost=10, revenue=100, clicks=2, orders=1)
    fuera = desde - dt.timedelta(days=1)
    _metrica(conn, run, kw, fuera, cost=1000, revenue=10000, clicks=2, orders=1)
    _metrica(conn, run, camp, fuera, cost=1000, revenue=10000, clicks=2, orders=1)
    for fecha, costo in (
        (hasta, 5),
        (hasta - dt.timedelta(days=29), 5),
        (hasta - dt.timedelta(days=30), 100),
    ):
        conn.execute(
            "INSERT INTO ads_placement_observation (platform, ad_entity_id, placement,"
            " metric_date, observed_at, metric_currency, impressions, clicks, cost, orders,"
            " ad_revenue, source_report_id) VALUES ('amazon_mx', %s, 'fuera_de_amazon', %s,"
            " %s, 'MXN', 0, 1, %s, 0, 0, 'R1')",
            (camp, fecha, INSTANTE, Decimal(str(costo))),
        )
    conn.commit()


@_skip_db
def test_dinero_90_dias_cuadra_con_resumen_y_dice_cobertura(monkeypatch):
    _reloj(monkeypatch)
    with db_desde_template("orbit_c3_dinero") as (conn, dsn):
        desde = HASTA - dt.timedelta(days=89)
        _semilla_dinero(conn, desde=desde, hasta=HASTA)
        monkeypatch.setenv("ORBIT_DSN_READ", dsn)
        cliente = TestClient(app)

        api = cliente.get(
            "/api/dashboard/donde-poner-el-dinero", params={"plataforma": "amazon_mx"}
        )
        assert api.status_code == 200, api.text
        dato = api.json()
        assert (dato["desde"], dato["hasta"]) == (desde.isoformat(), HASTA.isoformat())
        assert Decimal(dato["total"]["gasto"]) == Decimal("870")
        assert Decimal(dato["total"]["venta"]) == Decimal("8700")
        assert dato["coverage"]["dias_rango"] == 90
        assert dato["coverage"]["dias_con_dato"] == 87
        assert dato["coverage"]["dias_faltantes"] == 3
        assert dato["maduracion"]["aplica"] is True
        assert dato["maduracion"]["ventana_inmaduros"] == {
            "desde": (HOY - dt.timedelta(days=8)).isoformat(),
            "hasta": HASTA.isoformat(),
        }
        ubicaciones = {u["ubicacion"]: u for u in dato["por_ubicacion"]}
        assert Decimal(ubicaciones["fuera_de_amazon"]["gasto"]) == Decimal("10")

        resumen = cliente.get(
            "/api/dashboard/resumen", params={"canal": "amazon_mx", "periodo": 90}
        )
        assert resumen.status_code == 200, resumen.text
        bloque = resumen.json()["canales"]["amazon_mx"]
        assert Decimal(bloque["totals"]["cost"]) == Decimal(dato["total"]["gasto"])
        assert Decimal(bloque["totals"]["ad_revenue"]) == Decimal(dato["total"]["venta"])

        html = cliente.get("/donde-poner-el-dinero", params={"plataforma": "amazon_mx"})
        assert html.status_code == 200, html.text
        texto = html.text
        assert f"Ventana por tipo {desde.isoformat()} a {HASTA.isoformat()}" in texto
        assert "87 de 90 días con datos" in texto
        assert "Días que aún pueden cambiar:" in texto
        assert f"del {fecha_corta(HOY - dt.timedelta(days=8))} al {fecha_corta(HASTA)}" in texto


@_skip_db
def test_ayer_es_el_mismo_para_todos_y_para_un_canal_a_las_07_utc(monkeypatch):
    _reloj(monkeypatch, dt.datetime(2026, 12, 20, 7, 0, tzinfo=dt.UTC))
    with db_desde_template("orbit_c3_ayer") as (_conn, dsn):
        monkeypatch.setenv("ORBIT_DSN_READ", dsn)
        cliente = TestClient(app)
        todos = cliente.get("/api/dashboard/resumen")
        solo = cliente.get("/api/dashboard/resumen", params={"canal": "amazon_mx"})
        assert todos.status_code == 200 and solo.status_code == 200
        todo, mx = todos.json(), solo.json()
        assert todo["hoy"] == mx["hoy"] == "2026-12-19"
        assert todo["hasta"] == mx["hasta"] == "2026-12-18"
        assert (todo["desde"], todo["hasta"]) == (mx["desde"], mx["hasta"])
        pagina = cliente.get("/", params={"canal": "amazon_mx"})
        assert pagina.status_code == 200
        ventana = (
            f"Ventana <strong>{fecha_corta(todo['desde'])} – {fecha_corta(todo['hasta'])}</strong>"
        )
        assert ventana in pagina.text


@_skip_db
def test_antes_sin_asterisco_escribe_el_motivo_con_los_dias(monkeypatch):
    _reloj(monkeypatch)
    with db_desde_template("orbit_c3_antes") as (conn, dsn):
        run = _run(conn)
        camp = _entidad(conn, "amazon_mx", "campaign", "c-antes")
        _estado(conn, camp)
        desde = HASTA - dt.timedelta(days=6)
        for i in range(7):
            _metrica(
                conn,
                run,
                camp,
                desde - dt.timedelta(days=7) + dt.timedelta(days=i),
                cost=10,
                revenue=100,
                clicks=1,
            )
        for i in range(6):
            _metrica(
                conn,
                run,
                camp,
                desde + dt.timedelta(days=i),
                cost=10,
                revenue=100,
                clicks=1,
            )
        conn.commit()
        monkeypatch.setenv("ORBIT_DSN_READ", dsn)
        html = TestClient(app).get("/", params={"periodo": 7})
        assert html.status_code == 200, html.text
        assert "este periodo tiene 6 de 7 días; antes $700.00" in html.text
        assert "este periodo tiene 6 de 7 días; antes $70.00" in html.text
        assert re.search(r"antes \$[^<]*\*", html.text) is None


@_skip_db
def test_media_de_ordenes_de_7_dias_lleva_un_decimal_en_resumen(monkeypatch):
    _reloj(monkeypatch)
    with db_desde_template("orbit_c3_ma7") as (conn, dsn):
        run = _run(conn)
        camp = _entidad(conn, "amazon_us", "campaign", "c-ma7")
        _estado(conn, camp)
        desde = HASTA - dt.timedelta(days=6)
        for i, ordenes in enumerate([0, 0, 0, 0, 0, 1, 1]):
            _metrica(
                conn,
                run,
                camp,
                desde + dt.timedelta(days=i),
                cost=1,
                revenue=10,
                clicks=1,
                orders=ordenes,
                moneda="USD",
            )
        conn.commit()
        monkeypatch.setenv("ORBIT_DSN_READ", dsn)
        html = TestClient(app).get("/", params={"periodo": 7, "canal": "amazon_us"})
        assert html.status_code == 200, html.text
        tramo = html.text[html.text.index('id="serie-amazon_us"') :]
        cuerpo = tramo[: tramo.index("</tbody>")]
        ultima = cuerpo[cuerpo.rindex("<tr>") :]
        assert ">0.3<" in ultima
        assert ">1<" in ultima


@_skip_db
def test_ultima_semana_se_ordena_por_cambio_porcentual_del_gasto(monkeypatch):
    _reloj(monkeypatch)
    with db_desde_template("orbit_c3_semana") as (conn, dsn):
        run = _run(conn)
        for plataforma, moneda, previo, ultimo in (
            ("amazon_mx", "MXN", 100, 105),
            ("amazon_us", "USD", 10, 15),
        ):
            camp = _entidad(conn, plataforma, "campaign", f"c-{plataforma}")
            _estado(conn, camp)
            for i in range(30):
                fecha = HASTA - dt.timedelta(days=29) + dt.timedelta(days=i)
                costo = ultimo if i >= 23 else previo
                _metrica(
                    conn,
                    run,
                    camp,
                    fecha,
                    cost=costo,
                    revenue=costo * 10,
                    clicks=1,
                    orders=1,
                    moneda=moneda,
                )
        conn.commit()
        monkeypatch.setenv("ORBIT_DSN_READ", dsn)
        html = TestClient(app).get("/", params={"periodo": 30})
        assert html.status_code == 200, html.text
        texto = html.text
        acciones = texto[texto.index("Pendientes de revisión") : texto.index("resumen-tendencia")]
        assert "Amazon US, última semana" in acciones
        assert "Amazon MX, última semana" in acciones
        assert acciones.index("Amazon US, última semana") < acciones.index(
            "Amazon MX, última semana"
        )
