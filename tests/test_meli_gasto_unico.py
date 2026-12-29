"""MELI FIXES 02 2.4: una sola fuente del gasto de anuncios de Mercado Libre.

La fila de la API (`meli_ads_campana_obs`) manda por (campana, dia); donde no la
hay, queda la de contabilidad (`ads_metric_observation`). Las pruebas escriben con
las dos ingestas reales (`ingest_meli_ads`, `ingestar_meli_ads`) y leen por las
entradas reales (`/api/dashboard/resumen` y `/campanas`).
"""

from __future__ import annotations

import datetime as dt
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from helpers.pg import db_desde_template
from test_fabrica_f2 import _skip_db
from test_meli_ads_ingest import _snapshot
from test_meli_ads_ingesta import ApiFalsa, ClienteConFallos, _metricas
from test_schema import _test_dsn

from app import api_dashboard as dash
from app.dia_cerrado import dia_local
from app.main import app
from app.meli.ads_ingest import ingest_meli_ads
from app.meli.client import PaseVencidoError
from app.meli_ads.ingesta import ingestar_meli_ads

RAIZ = Path(__file__).resolve().parents[1]
MIGRACION = RAIZ / "migrations" / "0114_meli_gasto_unico.sql"
REVERSA = RAIZ / "migrations" / "0114_reversa_meli_gasto_unico.sql"

# Reloj real: la ingesta de contabilidad no acepta un dia que aun no cerro.
AHORA = dt.datetime.now(dt.UTC).replace(microsecond=0)
AYER = dia_local("meli", AHORA) - dt.timedelta(days=1)
AS_OF = (AHORA - dt.timedelta(hours=1)).isoformat()


def _hace(dias: int) -> dt.date:
    return AYER - dt.timedelta(days=dias)


@contextmanager
def _base(prefijo: str, monkeypatch):
    with db_desde_template(prefijo, base=_test_dsn(), autocommit=True) as (conn, dsn):
        monkeypatch.setenv("ORBIT_DSN_READ", dsn)
        monkeypatch.setattr(dash, "_ahora_utc", lambda: AHORA)
        yield conn, TestClient(app)


def _contabilidad(conn, tmp_path: Path, gasto: dict[tuple[dt.date, str], tuple]) -> None:
    """`{(dia, campana): (gasto, venta)}` por la ingesta real de contabilidad."""
    filas = [
        (dia.isoformat(), campana, f"Campana {campana}", 1, 10, float(costo), float(venta))
        for (dia, campana), (costo, venta) in gasto.items()
    ]
    nombre = f"contabilidad-{len(list(tmp_path.iterdir()))}.db"
    ingest_meli_ads(conn, _snapshot(tmp_path / nombre, filas, as_of=AS_OF))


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
def test_la_api_manda_donde_existe_y_contabilidad_cubre_el_resto(tmp_path, monkeypatch):
    with _base("orbit_gasto_unico", monkeypatch) as (conn, cliente):
        _contabilidad(
            conn,
            tmp_path,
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
def test_el_periodo_anterior_usa_la_misma_regla(tmp_path, monkeypatch):
    with _base("orbit_gasto_anterior", monkeypatch) as (conn, cliente):
        _contabilidad(
            conn,
            tmp_path,
            {(_hace(n), "C1"): ("10", "100") for n in range(4)},
        )
        api = _api({(_hace(n), "C1"): ("12", "100") for n in range(3)})
        ingestar_meli_ads(conn, api, ahora=AHORA, dias=3)

        comparacion = _resumen(cliente, _hace(1), _hace(0))["comparison"]
        # anterior = hace(3) de contabilidad + hace(2) de la API
        assert comparacion["totals"]["cost"] == "22.0000"


@_skip_db
def test_campana_que_la_api_no_devolvio_sale_de_contabilidad_sin_duplicar(tmp_path, monkeypatch):
    campanas = ("C1", "C2", "C3", "C4")
    with _base("orbit_gasto_incompleto", monkeypatch) as (conn, cliente):
        _contabilidad(conn, tmp_path, {(_hace(0), c): ("10", "100") for c in campanas})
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
def test_acceso_rechazado_en_la_api_deja_contabilidad(tmp_path, monkeypatch):
    with _base("orbit_gasto_401", monkeypatch) as (conn, cliente):
        _contabilidad(conn, tmp_path, {(_hace(0), "C1"): ("10", "100")})
        api = ClienteConFallos(
            _api({(_hace(0), "C1"): ("99", "100")}), [PaseVencidoError("MeLi GET x: 401")]
        )
        with pytest.raises(Exception, match="401"):
            ingestar_meli_ads(conn, api, ahora=AHORA, dias=1, dormir=api.dormido.append)

        assert _resumen(cliente, _hace(0), _hace(0))["totals"]["cost"] == "10.0000"


@_skip_db
def test_dia_viejo_sin_conciliar_y_sin_fila_previa_sale_de_contabilidad(tmp_path, monkeypatch):
    with _base("orbit_gasto_descuadre", monkeypatch) as (conn, cliente):
        _contabilidad(
            conn, tmp_path, {(_hace(1), "C1"): ("10", "100"), (_hace(0), "C1"): ("20", "100")}
        )
        api = _api({(_hace(1), "C1"): ("11", "100"), (_hace(0), "C1"): ("21", "100")})
        api.dia("MLM-C1", _hace(1), _metricas(cost="99", total="100"))
        resultado = ingestar_meli_ads(conn, api, ahora=AHORA, dias=2)
        assert resultado["dias_sin_conciliar"] == [_hace(1)]

        por_dia = _gasto_por_dia(_resumen(cliente, _hace(1), _hace(0)))
        assert por_dia == {_hace(1).isoformat(): "10.0000", _hace(0).isoformat(): "21.0000"}


@_skip_db
def test_campana_de_la_api_sin_ad_entity_aparece_tras_la_ingesta_de_contabilidad(
    tmp_path, monkeypatch
):
    """Nota P2 de la revision del plan: `ad_entity` de MeLi solo la crea contabilidad."""
    with _base("orbit_gasto_sin_entidad", monkeypatch) as (conn, cliente):
        ingestar_meli_ads(conn, _api({(_hace(0), "C9"): ("8", "80")}), ahora=AHORA, dias=1)
        assert conn.execute("SELECT count(*) FROM v_meli_campana_dia").fetchone()[0] == 0
        assert _resumen(cliente, _hace(0), _hace(0))["totals"]["cost"] is None

        _contabilidad(conn, tmp_path, {(_hace(3), "C9"): ("1", "10")})

        assert _gasto_por_dia(_resumen(cliente, _hace(0), _hace(0))) == {
            _hace(0).isoformat(): "8.0000"
        }
        assert _gasto_por_campana(cliente) == {"Campana C9": "9.0000"}


@_skip_db
def test_la_fila_de_la_api_gana_completa_aunque_traiga_el_gasto_nulo(tmp_path, monkeypatch):
    with _base("orbit_gasto_nulo", monkeypatch) as (conn, cliente):
        _contabilidad(conn, tmp_path, {(_hace(0), "C1"): ("10", "100")})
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


def _sonda(conn) -> bool:
    cabecera = MIGRACION.read_text(encoding="utf-8").splitlines()[:10]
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
