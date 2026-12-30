"""MELI FIXES 03, bloque 2.2: conducta de `ejecutar_ingesta` que el refactor de
carriles no puede cambiar. Entradas reales: `ejecutar_ingesta` y `main`.
"""

from __future__ import annotations

import datetime as dt

import httpx
import psycopg
import pytest
from helpers.pg import db_desde_template
from test_estimacion_fees import _snapshot_bridge, _token_response, make_client
from test_fabrica_f2 import _skip_db
from test_meli_fixes02_vigencia import _mismo_dia, _sembrar_amazon, _snapshot_vacio
from test_precio02_escenario_meli import _producto, _publicacion

from app import estimacion_ingest
from app.estimacion_ingest import ejecutar_ingesta
from app.estimacion_ingest import main as main_estimacion


def _explota(*_a, **_k):
    raise RuntimeError("fallo sembrado")


def _corridas(conn: psycopg.Connection) -> list[tuple]:
    return conn.execute(
        "SELECT ok, rows_written, rows_skipped, skip_reason, finished_at IS NULL"
        " FROM ingest_run WHERE source = 'bridge_estimacion_fees' ORDER BY id"
    ).fetchall()


def _snapshot_con_oferta(tmp_path, t0: dt.datetime):
    return _snapshot_bridge(
        tmp_path / "bridge.db",
        [
            (
                "SS-MX-1",
                "B0EST01",
                "A1AM78C64UM0Y8",
                "amazon_mx",
                116.0,
                "AMAZON_NA",
                (t0 - dt.timedelta(minutes=30)).isoformat(),
            )
        ],
    )


def _rechazo(request: httpx.Request) -> httpx.Response:
    if request.url.host == "api.amazon.com":
        return _token_response()
    return httpx.Response(403, json={"errors": []})


@_skip_db
def test_sin_cliente_de_comisiones_sella_todas_las_omitidas_de_meli(tmp_path, monkeypatch):
    """Las de MeLi sin cliente cuentan en el sello aunque vayan despues de Amazon."""
    monkeypatch.setattr(estimacion_ingest, "ProductFeesClient", _explota)
    with db_desde_template("orbit_carril_ctor", autocommit=True) as (conn, _):
        t0 = _mismo_dia()[0]
        _publicacion(conn, "MLM1", [("SKU-C-1", _producto(conn, "SKU-C-1"))], observado=t0)
        _sembrar_amazon(conn, t0)
        _publicacion(conn, "MLM2", [("SKU-C-2", _producto(conn, "SKU-C-2"))], observado=t0)

        with pytest.raises(RuntimeError, match="fallo sembrado"):
            ejecutar_ingesta(conn, ruta_sqlite=_snapshot_vacio(tmp_path), now_utc=t0)

        assert _corridas(conn) == [(False, 0, 2, "2x meli_sin_cliente", False)]


@_skip_db
def test_comision_rechazada_y_escenario_que_no_se_guarda_dejan_dos_saltos(tmp_path, monkeypatch):
    monkeypatch.setattr(estimacion_ingest, "persistir_escenario", _explota)
    with db_desde_template("orbit_carril_dos", autocommit=True) as (conn, _):
        t0 = _mismo_dia()[0]
        _sembrar_amazon(conn, t0)

        res = ejecutar_ingesta(
            conn,
            ruta_sqlite=_snapshot_con_oferta(tmp_path, t0),
            now_utc=t0,
            client=make_client(_rechazo),
        )

        assert (res.rows_skipped, res.fees_nuevos, res.fees_error) == (2, 1, 1)
        assert "1x escenario_persistencia" in res.skip_reason
        assert (res.ofertas_nuevas, res.rows_written) == (1, 2)
        assert res.sin_cotizar == (("amazon_mx", 1),)


@_skip_db
@pytest.mark.parametrize(
    ("roto", "motivo", "escritas", "sin_cotizar"),
    [
        ("persistir_oferta_observation", "oferta_persistencia", 0, ()),
        ("persistir_fee_observation", "fee_persistencia", 1, (("amazon_mx", 1),)),
    ],
)
def test_fallo_al_guardar_corta_la_publicacion(
    tmp_path, monkeypatch, roto, motivo, escritas, sin_cotizar
):
    monkeypatch.setattr(estimacion_ingest, roto, _explota)
    with db_desde_template("orbit_carril_guarda", autocommit=True) as (conn, _):
        t0 = _mismo_dia()[0]
        _sembrar_amazon(conn, t0)

        res = ejecutar_ingesta(
            conn,
            ruta_sqlite=_snapshot_con_oferta(tmp_path, t0),
            now_utc=t0,
            client=make_client(_rechazo),
        )

        assert (res.skip_reason, res.rows_written) == (f"1x {motivo}", escritas)
        assert (res.sin_cotizar, res.ok) == (sin_cotizar, False)


@_skip_db
def test_sin_oferta_y_sin_contexto_previo_solo_suma_el_motivo(tmp_path):
    with db_desde_template("orbit_carril_sinoferta", autocommit=True) as (conn, _):
        t0 = _mismo_dia()[0]
        _sembrar_amazon(conn, t0)

        res = ejecutar_ingesta(
            conn,
            ruta_sqlite=_snapshot_vacio(tmp_path),
            now_utc=t0,
            client=make_client(_rechazo),
        )

        assert (res.skip_reason, res.rows_written) == ("1x oferta_ausente", 0)
        assert (res.escenarios_nuevos, res.escenarios_reutilizados) == (0, 0)
        assert res.sin_oferta_fresca == (("amazon_mx", None),)


@_skip_db
def test_si_no_se_abre_la_corrida_no_queda_fila(tmp_path, monkeypatch):
    monkeypatch.setattr(estimacion_ingest, "abrir_run", _explota)
    with db_desde_template("orbit_carril_abrir", autocommit=True) as (conn, _):
        with pytest.raises(RuntimeError, match="fallo sembrado"):
            ejecutar_ingesta(conn, ruta_sqlite=_snapshot_vacio(tmp_path))
        assert _corridas(conn) == []


@_skip_db
def test_si_falla_el_sello_la_corrida_queda_abierta(tmp_path, monkeypatch):
    monkeypatch.setattr(estimacion_ingest, "sellar_run", _explota)
    with db_desde_template("orbit_carril_sello", autocommit=True) as (conn, _):
        with pytest.raises(RuntimeError, match="fallo sembrado"):
            ejecutar_ingesta(conn, ruta_sqlite=_snapshot_vacio(tmp_path))
        assert _corridas(conn) == [(None, None, 0, None, True)]


class _FeesSinUso:
    def close(self) -> None:
        pass


@_skip_db
def test_main_con_snapshot_vacio_o_ilegible_sale_1(tmp_path, monkeypatch, capsys):
    def sin_credenciales(*_a, **_k):
        raise OSError("sin credenciales")

    monkeypatch.setattr(estimacion_ingest.MeliCredentials, "from_secrets_dir", sin_credenciales)
    monkeypatch.setattr(estimacion_ingest, "ProductFeesClient", _FeesSinUso)
    ilegible = tmp_path / "ilegible.db"
    ilegible.write_text("esto no es SQLite", encoding="utf-8")
    with db_desde_template("orbit_carril_snapshot", autocommit=True) as (conn, dsn):
        _sembrar_amazon(conn, _mismo_dia()[0])
        monkeypatch.setenv("ORBIT_DSN_INGEST", dsn)

        assert main_estimacion(["--sqlite", str(ilegible)]) == 1
        assert _corridas(conn) == []

        assert main_estimacion(["--sqlite", str(_snapshot_vacio(tmp_path))]) == 1
        assert "sin oferta fresca: amazon_mx" in capsys.readouterr().err


@_skip_db
def test_amazon_mx_y_us_comparten_un_cliente_de_comisiones_y_se_cierra(tmp_path, monkeypatch):
    creados, cerrados = [], []

    def fabrica():
        cliente = make_client(_rechazo)
        monkeypatch.setattr(cliente, "close", lambda: cerrados.append(cliente))
        creados.append(cliente)
        return cliente

    monkeypatch.setattr(estimacion_ingest, "ProductFeesClient", fabrica)
    with db_desde_template("orbit_carril_unico", autocommit=True) as (conn, _):
        t0 = _mismo_dia()[0]
        _sembrar_amazon(conn, t0)
        conn.execute(
            "INSERT INTO listing (product_id, platform, external_id, seller_sku)"
            " SELECT product_id, 'amazon_us', 'B0EST03', 'SS-US-1' FROM listing"
        )

        res = ejecutar_ingesta(conn, ruta_sqlite=_snapshot_vacio(tmp_path), now_utc=t0)

        assert res.skip_reason == "2x oferta_ausente"
        assert (len(creados), cerrados) == (1, creados)
