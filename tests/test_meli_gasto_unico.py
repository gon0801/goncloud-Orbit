"""MELI FIXES 02 2.4: una sola fuente del gasto de anuncios de Mercado Libre.

La fila de la API (`meli_ads_campana_obs`) manda por (campana, dia); donde no la
hay, queda la de contabilidad (`ads_metric_observation`). Ese historial ya no tiene
cargador (MELI FIXES 03 2.4), asi que las pruebas lo siembran por SQL; la API se
escribe con `ingestar_meli_ads` y se lee por `/api/dashboard/resumen` y `/campanas`.
"""

from __future__ import annotations

import datetime as dt
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from helpers.pg import db_desde_template
from test_fabrica_f2 import _skip_db
from test_meli_ads_ingesta import ApiFalsa, ClienteConFallos, _metricas
from test_schema import _test_dsn

from app import api_dashboard as dash
from app import dashboard_resumen
from app.dia_cerrado import dia_local
from app.main import app
from app.meli.client import PaseVencidoError
from app.meli_ads.ingesta import ingestar_meli_ads

RAIZ = Path(__file__).resolve().parents[1]
MIGRACION = RAIZ / "migrations" / "0114_meli_gasto_unico.sql"
REVERSA = RAIZ / "migrations" / "0114_reversa_meli_gasto_unico.sql"
MIGRACION_PLAN = RAIZ / "migrations" / "0115_meli_gasto_unico_plan.sql"
REVERSA_PLAN = RAIZ / "migrations" / "0115_reversa_meli_gasto_unico_plan.sql"

AHORA = dt.datetime.now(dt.UTC).replace(microsecond=0)
AYER = dia_local("meli", AHORA) - dt.timedelta(days=1)


def _hace(dias: int) -> dt.date:
    return AYER - dt.timedelta(days=dias)


@contextmanager
def _base(prefijo: str, monkeypatch):
    with db_desde_template(prefijo, base=_test_dsn(), autocommit=True) as (conn, dsn):
        monkeypatch.setenv("ORBIT_DSN_READ", dsn)
        monkeypatch.setattr(dash, "_ahora_utc", lambda: AHORA)
        yield conn, TestClient(app)


def _contabilidad(conn, gasto: dict[tuple[dt.date, str], tuple]) -> None:
    """Historial ya guardado, `{(dia, campana): (gasto, venta)}`, como lo dejo el cargador."""
    run = conn.execute(
        "INSERT INTO ingest_run (source, ok, finished_at)"
        " VALUES ('accounting_meli_ads_campaigns', true, now()) RETURNING id"
    ).fetchone()[0]
    for (dia, campana), (costo, venta) in gasto.items():
        entidad = conn.execute(
            "INSERT INTO ad_entity (platform, kind, external_id, name)"
            " VALUES ('meli', 'campaign', %s, %s)"
            " ON CONFLICT (platform, kind, external_id) DO UPDATE SET name = EXCLUDED.name"
            " RETURNING id",
            (campana, f"Campana {campana}"),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO ads_metric_observation (ad_entity_id, metric_date, observed_at,"
            " metric_currency, cost, ad_revenue, impressions, clicks, ingest_run_id)"
            " VALUES (%s, %s, now(), 'MXN', %s, %s, 10, 1, %s)",
            (entidad, dia, costo, venta, run),
        )


def _api(gasto: dict[tuple[dt.date, str], tuple]) -> ApiFalsa:
    """API falsa: una publicacion por campana, con el mismo gasto (concilia)."""
    api = ApiFalsa()
    for campana in sorted({campana for _, campana in gasto}):
        api.campana(campana).anuncio(f"MLM-{campana}", campaign_id=campana)
    for (dia, campana), (costo, venta) in gasto.items():
        metricas = _metricas(cost=costo, total=venta, clicks=2)
        api.dia(campana, dia, metricas)
        api.dia(f"MLM-{campana}", dia, metricas)
    return api


def _resumen(cliente: TestClient, desde: dt.date, hasta: dt.date) -> dict:
    respuesta = cliente.get(
        "/api/dashboard/resumen",
        params={"canal": "meli", "desde": desde.isoformat(), "hasta": hasta.isoformat()},
    )
    assert respuesta.status_code == 200, respuesta.text
    return respuesta.json()["canales"]["meli"]


def _gasto_por_dia(bloque: dict) -> dict[str, str | None]:
    return {fila["fecha"]: fila["cost"] for fila in bloque["series"]}


def _gasto_por_campana(cliente: TestClient) -> dict[str, str | None]:
    respuesta = cliente.get("/api/dashboard/campanas", params={"platform": "meli"})
    assert respuesta.status_code == 200, respuesta.text
    return {item["nombre"]: item["metricas_30d"]["cost"] for item in respuesta.json()["items"]}


@_skip_db
def test_la_api_manda_donde_existe_y_contabilidad_cubre_el_resto(monkeypatch):
    with _base("orbit_gasto_unico", monkeypatch) as (conn, cliente):
        _contabilidad(
            conn,
            {
                (_hace(10), "C1"): ("5", "50"),
                (_hace(1), "C1"): ("10", "100"),
                (_hace(1), "C2"): ("20", "200"),
            },
        )
        api = _api(
            {
                (_hace(1), "C1"): ("11", "100"),
                (_hace(1), "C2"): ("22", "200"),
                (_hace(0), "C1"): ("33", "300"),
                (_hace(0), "C2"): ("0", "0"),
            }
        )
        ingestar_meli_ads(conn, api, ahora=AHORA, dias=2)

        bloque = _resumen(cliente, _hace(10), _hace(0))
        por_dia = _gasto_por_dia(bloque)
        assert por_dia[_hace(10).isoformat()] == "5.0000"
        assert por_dia[_hace(1).isoformat()] == "33.0000"
        assert por_dia[_hace(0).isoformat()] == "33.0000"
        assert por_dia[_hace(5).isoformat()] is None
        assert bloque["totals"]["cost"] == "71.0000"
        assert bloque["max_metric_date"] == _hace(0).isoformat()
        ultima_api = conn.execute(
            "SELECT finished_at FROM ingest_run WHERE source = 'meli_ads_detalle'"
        ).fetchone()[0]
        assert dt.datetime.fromisoformat(bloque["last_ingest_at"]) == ultima_api

        assert _gasto_por_campana(cliente) == {"Campana C1": "49.0000", "Campana C2": "22.0000"}


@_skip_db
def test_el_periodo_anterior_usa_la_misma_regla(monkeypatch):
    with _base("orbit_gasto_anterior", monkeypatch) as (conn, cliente):
        _contabilidad(
            conn,
            {(_hace(n), "C1"): ("10", "100") for n in range(4)},
        )
        api = _api({(_hace(n), "C1"): ("12", "100") for n in range(3)})
        ingestar_meli_ads(conn, api, ahora=AHORA, dias=3)

        comparacion = _resumen(cliente, _hace(1), _hace(0))["comparison"]
        # anterior = hace(3) de contabilidad + hace(2) de la API
        assert comparacion["totals"]["cost"] == "22.0000"


@_skip_db
def test_campana_que_la_api_no_devolvio_sale_de_contabilidad_sin_duplicar(monkeypatch):
    campanas = ("C1", "C2", "C3", "C4")
    with _base("orbit_gasto_incompleto", monkeypatch) as (conn, cliente):
        _contabilidad(conn, {(_hace(0), c): ("10", "100") for c in campanas})
        ingestar_meli_ads(
            conn, _api({(_hace(0), c): ("7", "100") for c in campanas[:3]}), ahora=AHORA, dias=1
        )

        assert _resumen(cliente, _hace(0), _hace(0))["totals"]["cost"] == "31.0000"
        assert _gasto_por_campana(cliente) == {
            "Campana C1": "7.0000",
            "Campana C2": "7.0000",
            "Campana C3": "7.0000",
            "Campana C4": "10.0000",
        }


@_skip_db
def test_acceso_rechazado_en_la_api_deja_contabilidad(monkeypatch):
    with _base("orbit_gasto_401", monkeypatch) as (conn, cliente):
        _contabilidad(conn, {(_hace(0), "C1"): ("10", "100")})
        api = ClienteConFallos(
            _api({(_hace(0), "C1"): ("99", "100")}), [PaseVencidoError("MeLi GET x: 401")]
        )
        with pytest.raises(Exception, match="401"):
            ingestar_meli_ads(conn, api, ahora=AHORA, dias=1, dormir=api.dormido.append)

        assert _resumen(cliente, _hace(0), _hace(0))["totals"]["cost"] == "10.0000"


@_skip_db
def test_dia_viejo_sin_conciliar_y_sin_fila_previa_sale_de_contabilidad(monkeypatch):
    with _base("orbit_gasto_descuadre", monkeypatch) as (conn, cliente):
        _contabilidad(conn, {(_hace(1), "C1"): ("10", "100"), (_hace(0), "C1"): ("20", "100")})
        api = _api({(_hace(1), "C1"): ("11", "100"), (_hace(0), "C1"): ("21", "100")})
        api.dia("MLM-C1", _hace(1), _metricas(cost="99", total="100"))
        resultado = ingestar_meli_ads(conn, api, ahora=AHORA, dias=2)
        assert resultado["dias_sin_conciliar"] == [_hace(1)]

        por_dia = _gasto_por_dia(_resumen(cliente, _hace(1), _hace(0)))
        assert por_dia == {_hace(1).isoformat(): "10.0000", _hace(0).isoformat(): "21.0000"}


@_skip_db
def test_campana_de_la_api_se_ve_sin_contabilidad_y_luego_suma_su_historia(monkeypatch):
    """MELI FIXES 03 1.5: la ingesta de la API da de alta la campana en `ad_entity`."""
    with _base("orbit_gasto_sin_entidad", monkeypatch) as (conn, cliente):
        ingestar_meli_ads(conn, _api({(_hace(0), "C9"): ("8", "80")}), ahora=AHORA, dias=1)
        assert conn.execute("SELECT count(*) FROM v_meli_campana_dia").fetchone()[0] == 1
        assert _resumen(cliente, _hace(0), _hace(0))["totals"]["cost"] == "8.0000"

        _contabilidad(conn, {(_hace(3), "C9"): ("1", "10")})

        assert _gasto_por_dia(_resumen(cliente, _hace(0), _hace(0))) == {
            _hace(0).isoformat(): "8.0000"
        }
        assert _gasto_por_campana(cliente) == {"Campana C9": "9.0000"}


@_skip_db
def test_la_fila_de_la_api_gana_completa_aunque_traiga_el_gasto_nulo(monkeypatch):
    with _base("orbit_gasto_nulo", monkeypatch) as (conn, cliente):
        _contabilidad(conn, {(_hace(0), "C1"): ("10", "100")})
        api = _api({(_hace(0), "C1"): ("10", "100")})
        api.campanas["C1"]["dias"].clear()
        api.anuncios["MLM-C1"]["dias"].clear()
        ingestar_meli_ads(conn, api, ahora=AHORA, dias=1)
        run = conn.execute(
            "INSERT INTO ingest_run (source, ok, finished_at)"
            " VALUES ('meli_ads_detalle', true, now()) RETURNING id"
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO meli_ads_campana_obs"
            " (campaign_id, metric_date, observed_at, cost, total_amount, ingest_run_id,"
            "  huella_fila)"
            " VALUES ('C1', %s, %s, NULL, 100, %s, %s)",
            (_hace(0), AHORA + dt.timedelta(minutes=1), run, "a" * 64),
        )

        total = _resumen(cliente, _hace(0), _hace(0))["totals"]
        assert total["cost"] is None
        assert total["ad_revenue"] == "100.0000"


@_skip_db
def test_acceso_rechazado_sin_historia_deja_el_dia_sin_dato_y_otra_corrida_lo_llena(
    monkeypatch,
):
    with _base("orbit_gasto_401_vacio", monkeypatch) as (conn, cliente):
        bueno = _api({(_hace(0), "C1"): ("9", "90")})
        api = ClienteConFallos(bueno, [PaseVencidoError("MeLi GET x: 401")])
        with pytest.raises(Exception, match="401"):
            ingestar_meli_ads(conn, api, ahora=AHORA, dias=1, dormir=api.dormido.append)

        bloque = _resumen(cliente, _hace(0), _hace(0))
        assert bloque["totals"]["cost"] is None
        assert bloque["coverage"]["completo"] is False

        ingestar_meli_ads(conn, bueno, ahora=AHORA, dias=1)
        bloque = _resumen(cliente, _hace(0), _hace(0))
        assert bloque["totals"]["cost"] == "9.0000"
        assert bloque["coverage"]["completo"] is True


@_skip_db
def test_campana_ausente_en_una_respuesta_la_completa_la_corrida_siguiente(monkeypatch):
    campanas = ("C1", "C2", "C3", "C4")
    with _base("orbit_gasto_3de4", monkeypatch) as (conn, cliente):
        ingestar_meli_ads(
            conn, _api({(_hace(0), c): ("7", "70") for c in campanas[:3]}), ahora=AHORA, dias=1
        )
        assert _resumen(cliente, _hace(0), _hace(0))["totals"]["cost"] == "21.0000"

        ingestar_meli_ads(
            conn, _api({(_hace(0), c): ("7", "70") for c in campanas}), ahora=AHORA, dias=1
        )
        assert _resumen(cliente, _hace(0), _hace(0))["totals"]["cost"] == "28.0000"


@_skip_db
def test_dia_viejo_sin_conciliar_y_sin_historia_queda_sin_dato(monkeypatch):
    with _base("orbit_gasto_hueco", monkeypatch) as (conn, cliente):
        api = _api({(_hace(1), "C1"): ("11", "100"), (_hace(0), "C1"): ("21", "100")})
        api.dia("MLM-C1", _hace(1), _metricas(cost="99", total="100"))
        resultado = ingestar_meli_ads(conn, api, ahora=AHORA, dias=2)
        assert resultado["dias_sin_conciliar"] == [_hace(1)]

        por_dia = _gasto_por_dia(_resumen(cliente, _hace(1), _hace(0)))
        assert por_dia == {_hace(1).isoformat(): None, _hace(0).isoformat(): "21.0000"}


@_skip_db
def test_renombre_en_la_api_muestra_la_campana_una_sola_vez_con_su_historia(monkeypatch):
    with _base("orbit_gasto_renombre", monkeypatch) as (conn, cliente):
        _contabilidad(conn, {(_hace(3), "C1"): ("5", "50")})
        api = _api({(_hace(0), "C1"): ("8", "80")})
        api.campanas["C1"]["nombre"] = "Renombrada"
        ingestar_meli_ads(conn, api, ahora=AHORA, dias=1)

        assert _gasto_por_campana(cliente) == {"Renombrada": "13.0000"}


def _sonda(conn, migracion: Path = MIGRACION) -> bool:
    cabecera = migracion.read_text(encoding="utf-8").splitlines()[:10]
    consulta = next(
        linea.removeprefix("-- sonda-aplicada: ")
        for linea in cabecera
        if linea.startswith("-- sonda-aplicada: ")
    )
    return conn.execute(consulta).fetchone()[0]


@_skip_db
def test_0114_reversa_y_reaplicada_con_permiso_de_lectura():
    with db_desde_template("orbit_gasto_0114", base=_test_dsn(), autocommit=True) as (conn, _):
        assert _sonda(conn) is True
        conn.execute("SET ROLE app_read")
        conn.execute("SELECT * FROM v_meli_campana_dia").fetchall()
        conn.execute("RESET ROLE")

        conn.execute(REVERSA.read_text(encoding="utf-8"))
        assert _sonda(conn) is False

        conn.execute(MIGRACION.read_text(encoding="utf-8"))
        assert _sonda(conn) is True


def _sembrar_observaciones(conn, plataforma: str, campana: str, dias: int, moneda: str) -> int:
    """`dias` dias de una campana, con dos observaciones por dia (gana la ultima)."""
    entidad = conn.execute(
        "INSERT INTO ad_entity (platform, kind, external_id, name)"
        " VALUES (%s, 'campaign', %s, %s) RETURNING id",
        (plataforma, campana, campana),
    ).fetchone()[0]
    run = conn.execute(
        "INSERT INTO ingest_run (source, ok, finished_at) VALUES ('t', true, now()) RETURNING id"
    ).fetchone()[0]
    conn.execute(
        "INSERT INTO ads_metric_observation (ad_entity_id, metric_date, observed_at,"
        " metric_currency, cost, ingest_run_id)"
        " SELECT %s, DATE '2020-01-01' + d, DATE '2020-01-01' + d + make_interval(days => v),"
        " %s, d + v, %s"
        " FROM generate_series(0, %s - 1) d, generate_series(1, 2) v",
        (entidad, moneda, run, dias),
    )
    return dias * 2


def _lecturas(nodo: dict, tabla: str) -> float:
    propias = 0
    if nodo.get("Relation Name") == tabla:
        propias = nodo["Actual Loops"] * (
            nodo["Actual Rows"] + nodo.get("Rows Removed by Filter", 0)
        )
    return propias + sum(_lecturas(hijo, tabla) for hijo in nodo.get("Plans", ()))


@_skip_db
def test_max_metric_date_de_meli_no_lee_las_observaciones_de_amazon():
    with db_desde_template("orbit_gasto_plan", base=_test_dsn(), autocommit=True) as (conn, _):
        ajenas = sum(
            _sembrar_observaciones(conn, "amazon_us", f"A{n}", 50, "USD") for n in range(400)
        )
        propias = sum(_sembrar_observaciones(conn, "meli", f"C{n}", 30, "MXN") for n in range(4))
        conn.execute("ANALYZE")
        consulta = dashboard_resumen._PLANTILLA_MAX_METRIC_DATE.format(
            fuente=dashboard_resumen.fuente_campana("meli", "ads_metric_observation")
        )

        plan = conn.execute("EXPLAIN (ANALYZE, FORMAT JSON) " + consulta, ("meli",)).fetchone()[0][
            0
        ]["Plan"]

        leidas = _lecturas(plan, "ads_metric_observation")
        assert 0 < leidas < ajenas, f"leyo {leidas} filas; las de meli son {propias}"


def _filas(conn) -> list[tuple]:
    conn.execute("SET ROLE app_read")
    filas = conn.execute("SELECT * FROM v_meli_campana_dia ORDER BY 1, 2").fetchall()
    conn.execute("RESET ROLE")
    return filas


@_skip_db
def test_0115_reversa_y_reaplicada_da_las_mismas_filas_que_0114():
    with db_desde_template("orbit_gasto_0115", base=_test_dsn(), autocommit=True) as (conn, _):
        _sembrar_observaciones(conn, "amazon_us", "A1", 3, "USD")
        _sembrar_observaciones(conn, "meli", "C1", 3, "MXN")
        _sembrar_observaciones(conn, "meli", "C2", 2, "MXN")
        run = conn.execute(
            "INSERT INTO ingest_run (source, ok, finished_at)"
            " VALUES ('meli_ads_detalle', true, now()) RETURNING id"
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO meli_ads_campana_obs"
            " (campaign_id, metric_date, observed_at, cost, ingest_run_id, huella_fila)"
            " VALUES ('C1', '2020-01-02', '2020-01-05', 99, %s, %s)",
            (run, "a" * 64),
        )
        assert _sonda(conn, MIGRACION_PLAN) is True
        con_0115 = _filas(conn)
        assert [(f[1].day, int(f[2]), f[9]) for f in con_0115] == [
            (1, 2, "contabilidad"),
            (2, 99, "api"),
            (3, 4, "contabilidad"),
            (1, 2, "contabilidad"),
            (2, 3, "contabilidad"),
        ]

        conn.execute(REVERSA_PLAN.read_text(encoding="utf-8"))
        assert _sonda(conn, MIGRACION_PLAN) is False
        assert _sonda(conn) is True
        assert _filas(conn) == con_0115

        conn.execute(MIGRACION_PLAN.read_text(encoding="utf-8"))
        assert _sonda(conn, MIGRACION_PLAN) is True
        assert _filas(conn) == con_0115
