"""MELI FIXES 03, Etapa 1, PR A: puntos 1.2, 1.5 (estimación), 1.6a y 1.6b.

Entradas reales: `ejecutar_ingesta` y su `main`, `leer_margenes_vigentes` y sus
lectores, `GET /api/dashboard/precios`, `GET /precios`,
`POST /api/precios/goals/plan` y `GET /api/promos`.
"""

from __future__ import annotations

import datetime as dt

import httpx
import psycopg
from fastapi.testclient import TestClient
from helpers.pg import db_desde_template
from helpers.promos01 import cuenta
from test_api_write import TOKEN, _secrets_token
from test_estimacion_fees import _snapshot_bridge, _token_response, make_client
from test_fabrica_f2 import _skip_db
from test_meli_fixes02_vigencia import (
    _ahora,
    _corridas_amazon,
    _ingesta_meli,
    _meli_exito,
    _mismo_dia,
    _sembrar_amazon,
    _sembrar_meli,
    _snapshot_vacio,
)
from test_precio02_escenario_meli import (
    _muestra,
    _observacion,
    _politica,
    _producto,
    _publicacion,
)

from app.estimacion_ingest import ejecutar_ingesta
from app.estimacion_ingest import main as main_estimacion
from app.estimacion_reader import leer_margenes_meli_para_ads, leer_margenes_vigentes
from app.main import app
from app.meli.client import MeliCredentials
from app.promos import lectura
from app.promos.evaluacion import CuentaBase

_CABECERA = {"x-orbit-token": TOKEN}


def _503(_request: httpx.Request) -> httpx.Response:
    return httpx.Response(503, json={})


def _ultimo(conn: psycopg.Connection, lid: int) -> tuple[str, list[str], str]:
    return conn.execute(
        "SELECT estado, motivos, seller_sku FROM estimacion_escenario"
        " WHERE listing_id = %s ORDER BY observed_at DESC, id DESC LIMIT 1",
        (lid,),
    ).fetchone()


def _margen(conn: psycopg.Connection, lid: int):
    return leer_margenes_vigentes(conn, [lid], as_of=_ahora())[lid]


def _corrida_costos(conn: psycopg.Connection, cuando: dt.datetime) -> int:
    return conn.execute(
        "INSERT INTO ingest_run (source, started_at, finished_at, rows_written, rows_skipped, ok)"
        " VALUES ('accounting_sku_costs', %s, %s, 1, 0, TRUE) RETURNING id",
        (cuando, cuando),
    ).fetchone()[0]


def _recargar_costo(conn: psycopg.Connection, pid: int, monto: str) -> None:
    """Como la carga de costos: cierra el vigente y abre uno nuevo desde hoy."""
    run = _corrida_costos(conn, _ahora())
    conn.execute(
        "UPDATE sku_cost SET valid_to = current_date WHERE product_id = %s AND valid_to IS NULL",
        (pid,),
    )
    conn.execute(
        "INSERT INTO sku_cost (product_id, cost_amount, cost_currency, includes_tax,"
        " valid_from, ingest_run_id) VALUES (%s, %s, 'MXN', false, current_date, %s)",
        (pid, monto, run),
    )


def _sembrar_meli_dos_variantes(conn: psycopg.Connection, t0: dt.datetime) -> tuple[int, int]:
    """Dos variantes; manda la de costo 400. Devuelve (listing, producto barato)."""
    caro = _producto(conn, "SKU-M3-A")
    barato = _producto(conn, "SKU-M3-B")
    lid = _publicacion(
        conn,
        "MLM1",
        [("SKU-M3-A", caro), ("SKU-M3-B", barato)],
        observado=t0 - dt.timedelta(minutes=5),
    )
    run = _corrida_costos(conn, t0)
    for pid, monto in ((caro, 400), (barato, 100)):
        conn.execute(
            "INSERT INTO sku_cost (product_id, cost_amount, cost_currency, includes_tax,"
            " valid_from, ingest_run_id) VALUES (%s, %s, 'MXN', false, '2026-01-01', %s)",
            (pid, monto, run),
        )
        _muestra(conn, pid)
    _politica(conn)
    return lid, barato


def _plan_margen_de_hoy(conn, dsn, monkeypatch, platform: str, lid: int) -> tuple:
    monkeypatch.setenv("ORBIT_DSN_READ", dsn)
    monkeypatch.setenv("ORBIT_DSN_ADMIN", dsn)
    resp = TestClient(app).post(
        "/api/precios/goals/plan",
        json={
            "platform": platform,
            "pedido": {"tipo": "margen_de_hoy", "mode": "shadow"},
            "listing_ids": [lid],
        },
        headers=_CABECERA,
    )
    assert resp.status_code == 200, resp.text
    (fila,) = resp.json()["filas"]
    return fila["bloqueo"], fila["motivo"]


@_skip_db
def test_precio_nuevo_con_comision_caida_invalida_en_precios_y_siembra(tmp_path, monkeypatch):
    _secrets_token(tmp_path, monkeypatch)
    with db_desde_template("orbit_f03a_precio", autocommit=True) as (conn, dsn):
        t0, t1 = _mismo_dia()
        lid = _sembrar_amazon(conn, t0)
        _corridas_amazon(conn, tmp_path, t0, t1, _503)
        assert _margen(conn, lid).situacion == "vigente", "mismo precio: se conserva"

        visto = t1 - dt.timedelta(minutes=1)
        nuevo = _snapshot_bridge(
            tmp_path / "bridge-nuevo.db",
            [
                (
                    "SS-MX-1",
                    "B0EST01",
                    "A1AM78C64UM0Y8",
                    "amazon_mx",
                    80.0,
                    "AMAZON_NA",
                    visto.isoformat(),
                )
            ],
        )

        def sin_comision(request: httpx.Request) -> httpx.Response:
            if request.url.host == "api.amazon.com":
                return _token_response()
            return httpx.Response(503, json={})

        ejecutar_ingesta(conn, ruta_sqlite=nuevo, now_utc=t1, client=make_client(sin_comision))

        assert _ultimo(conn, lid)[:2] == ("incompleta", ["fee_no_disponible"])
        monkeypatch.setenv("ORBIT_DSN_READ", dsn)
        cliente = TestClient(app)
        datos = cliente.get("/api/dashboard/precios").json()["plataformas"]["amazon_mx"]
        (unidad,) = [u for u in datos["unidades"] if u["listing_id"] == lid]
        assert unidad["margen_hoy"] is None
        assert unidad["margen_estado"] == "invalidado"
        assert unidad["margen_motivo"] == "cambió el precio"
        assert "Sin margen: cambió el precio" in cliente.get("/precios?plataforma=amazon_mx").text
        assert _plan_margen_de_hoy(conn, dsn, monkeypatch, "amazon_mx", lid) == (
            "sin_escenario",
            "margen_invalidado",
        )


@_skip_db
def test_precio_nuevo_en_mercado_libre_quita_el_margen_a_anuncios_y_promos(tmp_path):
    with db_desde_template("orbit_f03a_meliprecio", autocommit=True) as (conn, _):
        t0, t1 = _mismo_dia()
        lid = _sembrar_meli(conn, t0)
        snap = _snapshot_vacio(tmp_path)
        _ingesta_meli(conn, snap, t0, _meli_exito)
        assert _margen(conn, lid).situacion == "vigente"

        _observacion(conn, "MLM1", observado=t1 - dt.timedelta(minutes=5), precio="480.00")
        _ingesta_meli(conn, snap, t1, _503)

        assert _ultimo(conn, lid)[:2] == ("incompleta", ["fee_no_disponible"])
        margenes, _, hay_fuente = leer_margenes_meli_para_ads(conn, as_of=_ahora())
        assert (margenes["MLM1"], hay_fuente) == (None, False)
        assert not isinstance(
            lectura.leer_cuentas_para_promos(conn, [lid], as_of=_ahora())[lid], CuentaBase
        )


@_skip_db
def test_cambio_de_costo_en_la_variante_que_no_manda_invalida(tmp_path):
    with db_desde_template("orbit_f03a_costo", autocommit=True) as (conn, _):
        t0, _t1 = _mismo_dia()
        lid, barato = _sembrar_meli_dos_variantes(conn, t0)
        _ingesta_meli(conn, _snapshot_vacio(tmp_path), t0, _meli_exito)
        assert _margen(conn, lid).situacion == "vigente"

        (caro,) = conn.execute("SELECT id FROM product WHERE odoo_sku = 'SKU-M3-A'").fetchone()
        _recargar_costo(conn, caro, "400.0000")
        assert _margen(conn, lid).situacion == "vigente", "recarga idéntica no invalida"

        _recargar_costo(conn, barato, "300.0000")
        margen = _margen(conn, lid)
        assert (margen.situacion, margen.cambio) == ("invalidado", "costo")


@_skip_db
def test_cambio_de_costo_amazon_invalida_y_la_noche_no(tmp_path):
    with db_desde_template("orbit_f03a_amz", autocommit=True) as (conn, _):
        t0, t1 = _mismo_dia()
        lid = _sembrar_amazon(conn, t0)
        _corridas_amazon(conn, tmp_path, t0, t1, _503)
        assert _margen(conn, lid).situacion == "vigente"

        (pid,) = conn.execute("SELECT product_id FROM listing WHERE id = %s", (lid,)).fetchone()
        _recargar_costo(conn, pid, "55.0000")
        margen = _margen(conn, lid)
        assert (margen.situacion, margen.cambio) == ("invalidado", "costo")


@_skip_db
def test_sku_nuevo_con_oferta_vieja_guarda_la_negativa_e_invalida(tmp_path):
    with db_desde_template("orbit_f03a_sku", autocommit=True) as (conn, _):
        t0 = _mismo_dia()[0]
        t1 = t0 + dt.timedelta(hours=7)
        lid = _sembrar_meli(conn, t0)
        snap = _snapshot_vacio(tmp_path)
        _ingesta_meli(conn, snap, t0, _meli_exito)

        nuevo = _producto(conn, "SKU-M3-NUEVO")
        conn.execute(
            "UPDATE listing SET seller_sku = 'SKU-M3-NUEVO', product_id = %s WHERE id = %s",
            (nuevo, lid),
        )
        conn.execute(
            "UPDATE listing_miembro SET seller_sku = 'SKU-M3-NUEVO', product_id = %s"
            " WHERE listing_id = %s",
            (nuevo, lid),
        )
        res = _ingesta_meli(conn, snap, t1, _meli_exito)

        assert res.skip_reason == "1x oferta_desactualizada"
        assert _ultimo(conn, lid)[1:] == (["oferta_desactualizada"], "SKU-M3-NUEVO")
        margen = _margen(conn, lid)
        assert (margen.situacion, margen.cambio) == ("invalidado", "sku")


@_skip_db
def test_variante_sin_producto_invalida_aunque_el_listing_no_cambie(tmp_path):
    with db_desde_template("orbit_f03a_sinmapa", autocommit=True) as (conn, _):
        t0 = _mismo_dia()[0]
        lid = _sembrar_meli(conn, t0)
        _ingesta_meli(conn, _snapshot_vacio(tmp_path), t0, _meli_exito)

        conn.execute(
            "UPDATE listing_miembro SET seller_sku = 'SKU-SIN-MAPA', product_id = NULL"
            " WHERE listing_id = %s",
            (lid,),
        )

        margen = _margen(conn, lid)
        assert (margen.situacion, margen.cambio) == ("invalidado", "producto")


@_skip_db
def test_corrida_con_salto_de_persistencia_no_queda_ok(tmp_path, monkeypatch):
    from app import estimacion_ingest

    real = estimacion_ingest.persistir_escenario

    def rota(conn, escenario):
        if escenario.asin == "MLM2":
            raise RuntimeError("disco lleno")
        return real(conn, escenario)

    with db_desde_template("orbit_f03a_persist", autocommit=True) as (conn, _):
        t0 = _mismo_dia()[0]
        _sembrar_meli(conn, t0)
        pid = _producto(conn, "SKU-M3-C")
        _publicacion(conn, "MLM2", [("SKU-M3-C", pid)], observado=t0 - dt.timedelta(minutes=5))
        conn.execute(
            "INSERT INTO sku_cost (product_id, cost_amount, cost_currency, includes_tax,"
            " valid_from, ingest_run_id) VALUES (%s, 400, 'MXN', false, '2026-01-01', %s)",
            (pid, _corrida_costos(conn, t0)),
        )
        _muestra(conn, pid)
        monkeypatch.setattr(estimacion_ingest, "persistir_escenario", rota)

        res = _ingesta_meli(conn, _snapshot_vacio(tmp_path), t0, _meli_exito)

        assert res.skip_reason == "1x escenario_persistencia"
        assert res.escenarios_nuevos == 1
        assert res.ok is False


@_skip_db
def test_corrida_sin_ningun_escenario_no_queda_ok_y_avisa(tmp_path, monkeypatch, capsys):
    with db_desde_template("orbit_f03a_cero", autocommit=True) as (conn, dsn):
        t0 = _mismo_dia()[0]
        pid = _producto(conn, "SKU-M3-E")
        _publicacion(conn, "MLM4", [("SKU-M3-E", pid)], estado="paused", observado=t0)
        snap = _snapshot_vacio(tmp_path)

        res = _ingesta_meli(conn, snap, t0, _meli_exito)
        assert res.skip_reason == "1x oferta_ausente"
        assert res.ok is False

        monkeypatch.setenv("ORBIT_DSN_INGEST", dsn)
        monkeypatch.setattr(
            "app.estimacion_ingest.MeliCredentials.from_secrets_dir",
            lambda *_a, **_k: MeliCredentials(access_token="t"),
        )
        assert main_estimacion(["--sqlite", str(snap)]) == 1
        assert "no se guardó ningún escenario" in capsys.readouterr().err


@_skip_db
def test_oferta_ausente_junto_a_una_buena_sigue_ok(tmp_path):
    with db_desde_template("orbit_f03a_normal", autocommit=True) as (conn, _):
        t0 = _mismo_dia()[0]
        _sembrar_meli(conn, t0)
        pid = _producto(conn, "SKU-M3-D")
        _publicacion(conn, "MLM3", [("SKU-M3-D", pid)], estado="paused", observado=t0)

        res = _ingesta_meli(conn, _snapshot_vacio(tmp_path), t0, _meli_exito)

        assert res.skip_reason == "1x oferta_ausente"
        assert res.ok is True


def _api_promos(monkeypatch, dsn: str) -> dict:
    monkeypatch.setenv("ORBIT_DSN_READ", dsn)
    resp = TestClient(app).get("/api/promos?plataforma=meli")
    assert resp.status_code == 200, resp.text
    return resp.json()


@_skip_db
def test_simulador_lista_y_cuenta_solo_margenes_vigentes(monkeypatch):
    with db_desde_template("orbit_f03a_simul", autocommit=True) as (conn, dsn):
        hace = _ahora() - dt.timedelta(hours=1)
        lids = [
            cuenta(conn, external_id=f"MLM{i}", sku=f"SKU-{i}", sufijo=f"-{i}", observada_en=hace)
            for i in (1, 2, 3)
        ]
        conn.execute("UPDATE listing SET seller_sku = 'OTRO' WHERE id = %s", (lids[0],))
        assert isinstance(
            lectura.leer_cuentas_para_promos(conn, lids, as_of=_ahora())[lids[1]], CuentaBase
        )
        monkeypatch.setattr(lectura, "LIMITE_SIMULADOR", 1)

        datos = _api_promos(monkeypatch, dsn)

        assert [p["listing_id"] for p in datos["productos"]] == [lids[1]]
        assert datos["productos_total"] == 2
