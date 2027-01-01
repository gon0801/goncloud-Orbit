"""D.2: una sola regla de vigencia del margen para Fabrica y /precios.

Entradas reales: `fabrica_web.catalogo` (Fabrica), `app.cli precio` y
`leer_cuenta` (motor de precios). PostgreSQL real.
"""

from __future__ import annotations

import datetime as dt

import httpx
from psycopg.types.json import Json
from test_estimacion_fees import _snapshot_bridge, _token_response, make_client
from test_estimacion_venta import POLITICA_FBA_MX_SELLADA
from test_fabrica_f2 import _skip_db
from test_meli_fixes02_vigencia import (
    _ahora,
    _corridas_amazon,
    _margen_de_precios,
    _mismo_dia,
    _respuesta_fee,
    _sembrar_amazon,
)
from test_precio_corrida import SETTINGS

from app import fabrica_web
from app.api_precios import _motivo_sin_margen
from app.estimacion_ingest import ejecutar_ingesta
from app.estimacion_proyeccion import adjuntar_estimaciones
from app.estimacion_reader import leer_cuenta, leer_margenes_vigentes
from app.etiquetas import etiqueta

_SKU = "SS-MX-1"
_ASIN = "B0EST01"
_MARKET = "A1AM78C64UM0Y8"


def _estimacion_de_fabrica(
    conn, listing_id: int, as_of: dt.datetime, plataforma: str = "amazon_mx"
) -> dict:
    datos = fabrica_web.catalogo(conn, plataforma, as_of=as_of)
    for producto in datos["productos"]:
        for publicacion in producto["publicaciones"]:
            if publicacion["id"] == listing_id:
                return publicacion["estimacion"]
    raise AssertionError(f"publicacion {listing_id} ausente en Fabrica")


def _una_corrida_ok(conn, tmp_path, t0: dt.datetime) -> None:
    fetched = t0 - dt.timedelta(minutes=30)
    snap = _snapshot_bridge(
        tmp_path / "bridge.db",
        [(_SKU, _ASIN, _MARKET, "amazon_mx", 116.0, "AMAZON_NA", fetched.isoformat())],
    )

    def exito(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.amazon.com":
            return _token_response()
        return httpx.Response(200, json=_respuesta_fee(fetched, t0 - dt.timedelta(minutes=5)))

    ejecutar_ingesta(conn, ruta_sqlite=snap, now_utc=t0, client=make_client(exito))


def _prepara_motor(conn, listing_id: int, *, plataforma: str = "amazon_mx", sku: str = _SKU):
    hoy = conn.execute("SELECT (now() AT TIME ZONE 'UTC')::date").fetchone()[0]
    conn.execute(
        "INSERT INTO config_version (label, settings) VALUES ('d2', %s)", (Json(dict(SETTINGS)),)
    )
    conn.execute(
        "INSERT INTO precio_goal (listing_id, platform, margen_goal_pct, mode,"
        " valid_from, creado_por) VALUES (%s, %s::platform, 0.30, 'shadow', %s, 'd2')",
        (listing_id, plataforma, hoy - dt.timedelta(days=30)),
    )
    conn.execute(
        "INSERT INTO spapi_listing_estado_observation (seller_sku, platform, status,"
        " api_version, observed_at) VALUES (%s, %s::platform, 'BUYABLE', 'v1', now())",
        (sku, plataforma),
    )
    conn.commit()


def _corre_cli(monkeypatch, dsn: str) -> int:
    import app.cli as cli_mod
    from app import precio_avisos

    monkeypatch.setenv("ORBIT_DSN_DECIDE", dsn)
    monkeypatch.setattr(cli_mod, "_clientes_precio", lambda platform: (None, None, None, None))
    monkeypatch.setattr(precio_avisos, "avisar_precio", lambda *a, **k: None)
    return cli_mod.main(["precio", "--platform", "amazon_mx"])


@_skip_db
def test_fabrica_muestra_margen_con_aviso_despues_y_motor_no_decide(tmp_path, monkeypatch, capsys):
    from helpers.pg import db_desde_template

    with db_desde_template("orbit_d2_t1", autocommit=True) as (conn, dsn):
        t0, t1 = _mismo_dia()
        lid = _sembrar_amazon(conn, t0)
        _corridas_amazon(conn, tmp_path, t0, t1, lambda r: httpx.Response(429, json={"errors": []}))
        ahora = _ahora()
        est = _estimacion_de_fabrica(conn, lid, ahora)
        assert est["estado"] == "disponible"
        assert isinstance(est["contribucion"], str)

        assert leer_cuenta(conn, lid, as_of=ahora) == "fee_no_disponible"
        _prepara_motor(conn, lid)
        assert _corre_cli(monkeypatch, dsn) == 0
        fila = conn.execute(
            "SELECT resultado, motivo FROM precio_decision"
            " WHERE listing_id = %s ORDER BY id DESC LIMIT 1",
            (lid,),
        ).fetchone()
        assert fila == ("no_evaluado", "fee_no_disponible")


@_skip_db
def test_fabrica_muestra_cuenta_de_20_horas_y_motor_no_decide(tmp_path):
    from helpers.pg import db_desde_template

    with db_desde_template("orbit_d2_t2", autocommit=True) as (conn, _dsn):
        t0 = _ahora() - dt.timedelta(hours=20)
        lid = _sembrar_amazon(conn, t0)
        _una_corrida_ok(conn, tmp_path, t0)
        ahora = _ahora()
        est = _estimacion_de_fabrica(conn, lid, ahora)
        assert est["estado"] == "disponible"
        assert isinstance(est["contribucion"], str)

        assert isinstance(leer_cuenta(conn, lid, as_of=ahora), str)


@_skip_db
def test_fabrica_sin_margen_con_cuenta_de_mas_de_48_horas(tmp_path, monkeypatch):
    from helpers.pg import db_desde_template

    with db_desde_template("orbit_d2_t3", autocommit=True) as (conn, dsn):
        t0 = _ahora() - dt.timedelta(hours=49)
        lid = _sembrar_amazon(conn, t0)
        _una_corrida_ok(conn, tmp_path, t0)
        ahora = _ahora()
        est = _estimacion_de_fabrica(conn, lid, ahora)
        assert est["contribucion"] is None
        assert est["estado"] == "vencido"
        assert etiqueta(est["estado"], "estado_estimacion") == "Vencido"

        unidad = _margen_de_precios(dsn, monkeypatch, lid)
        assert unidad["margen_hoy"] is None
        assert unidad["margen_estado"] == "vencido"


@_skip_db
def test_fabrica_dice_por_que_cuando_cambia_el_precio(tmp_path):
    from helpers.pg import db_desde_template

    with db_desde_template("orbit_d2_t5", autocommit=True) as (conn, _dsn):
        t0 = _ahora() - dt.timedelta(hours=1)
        lid = _sembrar_amazon(conn, t0)
        _una_corrida_ok(conn, tmp_path, t0)
        ahora = conn.execute("SELECT now()").fetchone()[0]
        conn.execute(
            "INSERT INTO estimacion_oferta_observation (listing_id, platform, seller_sku, asin,"
            " canal, price_amount, price_currency, fetched_at, observed_at, source_event_id,"
            " canonical_input, context_fingerprint)"
            " VALUES (%s, 'amazon_mx', %s, %s, 'fba', 130.0000, 'MXN', %s, %s, 'd2-cambio-of',"
            " '{}'::jsonb, 'd2-cambio-fp')",
            (lid, _SKU, _ASIN, ahora, ahora),
        )
        conn.commit()
        as_of = _ahora()
        margen = leer_margenes_vigentes(conn, [lid], as_of=as_of)[lid]
        assert (margen.situacion, margen.cambio) == ("invalidado", "precio")
        est = _estimacion_de_fabrica(conn, lid, as_of)
        assert est["estado"] == "desactualizada"
        motivos = [etiqueta(codigo, "motivo_estimacion") for codigo in est["motivos"]]
        assert motivos == [_motivo_sin_margen(margen)] == ["cambió el precio"]


class _CuentaCursor:
    def __init__(self, cursor, cuenta):
        self._cursor = cursor
        self._cuenta = cuenta

    def execute(self, *args, **kwargs):
        self._cuenta.total += 1
        return self._cursor.execute(*args, **kwargs)

    def __enter__(self):
        self._cursor.__enter__()
        return self

    def __exit__(self, *exc):
        return self._cursor.__exit__(*exc)

    def __getattr__(self, nombre):
        return getattr(self._cursor, nombre)


class _CuentaQueries:
    def __init__(self, conn):
        self._conn = conn
        self.total = 0

    def execute(self, *args, **kwargs):
        self.total += 1
        return self._conn.execute(*args, **kwargs)

    def cursor(self, *args, **kwargs):
        return _CuentaCursor(self._conn.cursor(*args, **kwargs), self)

    def __getattr__(self, nombre):
        return getattr(self._conn, nombre)


def _sembrar_politica_mx(conn) -> None:
    conn.execute(
        "INSERT INTO estimacion_politica_version (created_at, label, universo, formula_version,"
        " settings, valid_from) VALUES (%s, 'd2-mx', 'amazon_mx/fba', 'S4', %s, '2026-01-01')",
        (_ahora(), Json(POLITICA_FBA_MX_SELLADA)),
    )
    conn.commit()


def _sembrar_con_escenario(conn, i: int) -> int:
    from app.estimacion_repository import persistir_escenario, sembrar_escenario_desde_refs

    hoy = conn.execute("SELECT (now() AT TIME ZONE 'UTC')::date").fetchone()[0]
    ahora = conn.execute("SELECT now()").fetchone()[0]
    sku, asin = f"SS-D2-{i}", f"B0D2{i:06d}"
    pid = conn.execute(
        "INSERT INTO product (odoo_sku, name) VALUES (%s, %s) RETURNING id", (sku, sku)
    ).fetchone()[0]
    lid = conn.execute(
        "INSERT INTO listing (product_id, platform, external_id, seller_sku)"
        " VALUES (%s, 'amazon_mx', %s, %s) RETURNING id",
        (pid, asin, sku),
    ).fetchone()[0]
    run = conn.execute(
        "INSERT INTO ingest_run (source, started_at, finished_at, rows_written, rows_skipped, ok)"
        " VALUES ('accounting_sku_costs', %s, %s, 1, 0, TRUE) RETURNING id",
        (ahora, ahora),
    ).fetchone()[0]
    conn.execute(
        "INSERT INTO sku_cost (product_id, cost_amount, cost_currency, includes_tax,"
        " valid_from, ingest_run_id) VALUES (%s, 40, 'MXN', false, '2026-01-01', %s)",
        (pid, run),
    )
    huella = f"d2:fp-{sku}"
    oid = conn.execute(
        "INSERT INTO estimacion_oferta_observation (listing_id, platform, seller_sku, asin,"
        " canal, price_amount, price_currency, fetched_at, observed_at, source_event_id,"
        " canonical_input, context_fingerprint)"
        " VALUES (%s, 'amazon_mx', %s, %s, 'fba', 116.0000, 'MXN', %s, %s, %s,"
        " '{}'::jsonb, %s) RETURNING id",
        (lid, sku, asin, ahora, ahora, f"of-{sku}", huella),
    ).fetchone()[0]
    fid = conn.execute(
        "INSERT INTO estimacion_fee_observation (oferta_observation_id, listing_id, platform,"
        " seller_sku, asin, canal, quoted_price_amount, quoted_price_currency, total_fees,"
        " fee_details, fees_estimated_at, fetched_at, observed_at, estado, source_event_id,"
        " canonical_input, context_fingerprint)"
        " VALUES (%s, %s, 'amazon_mx', %s, %s, 'fba', 116.0000, 'MXN', 15.0000, %s, %s, %s,"
        " %s, 'success', %s, '{}'::jsonb, %s) RETURNING id",
        (
            oid,
            lid,
            sku,
            asin,
            Json([{"fee_type": "ReferralFee", "final_fee": "15.0000"}]),
            ahora,
            ahora,
            ahora,
            f"fe-{sku}",
            huella,
        ),
    ).fetchone()[0]
    esc = sembrar_escenario_desde_refs(
        conn,
        listing_id=lid,
        oferta_observation_id=oid,
        fee_observation_id=fid,
        valoracion_date=hoy,
        observed_at=ahora,
    )
    persistir_escenario(conn, esc)
    conn.commit()
    return lid


@_skip_db
def test_fabrica_consultas_no_crecen_con_publicaciones():
    from helpers.pg import db_desde_template

    with db_desde_template("orbit_d2_t4", autocommit=True) as (conn, _dsn):
        _sembrar_politica_mx(conn)
        lids = [_sembrar_con_escenario(conn, i) for i in range(4)]
        ahora = _ahora()

        una = _CuentaQueries(conn)
        adjuntar_estimaciones(una, lids[:1], as_of=ahora)
        cuatro = _CuentaQueries(conn)
        adjuntar_estimaciones(cuatro, lids, as_of=ahora)
        assert una.total == cuatro.total


def _anclar_sembrado_b2(monkeypatch, ahora: dt.datetime) -> None:
    """El sembrado B2 usa fechas fijas; se anclan a ahora para que siga vigente."""
    import test_estimacion_b2 as b2
    import test_precio02_escenario_fbm as f3

    monkeypatch.setattr(f3, "NOW", ahora)
    monkeypatch.setattr(f3, "FETCH", ahora - dt.timedelta(hours=1))
    monkeypatch.setattr(f3, "FEE_TIME", ahora - dt.timedelta(minutes=30))
    monkeypatch.setattr(b2, "NOW", ahora)
    monkeypatch.setattr(b2, "VALORACION", ahora.date())


@_skip_db
def test_us_con_envio_cobrado_fabrica_da_el_pct_sobre_precio_y_precios_el_guardado(monkeypatch):
    """Caso B2 con la misma cuenta: precio 100, envio 5, ganancia 24.25.

    Fabrica muestra 24.2500 % (sobre el precio del articulo); /precios sigue
    con el porcentaje guardado, 23.0952 % (sobre el ingreso normalizado).
    """
    from decimal import Decimal

    from helpers.pg import db_desde_template
    from test_estimacion_b2 import _sembrar_b4_us, _sembrar_escenario

    from app.estimacion_repository import persistir_escenario

    with db_desde_template("orbit_d2_us", autocommit=True) as (conn, dsn):
        ahora = conn.execute("SELECT now()").fetchone()[0]
        _anclar_sembrado_b2(monkeypatch, ahora)
        # La plantilla canonical trae su propia politica S4 de amazon_us/fbm:
        # se cierra para que la unica vigente sea la del caso B2.
        conn.execute(
            "UPDATE estimacion_politica_version SET valid_to = %s"
            " WHERE universo = 'amazon_us/fbm' AND valid_to IS NULL",
            (ahora.date(),),
        )
        _pid, lid, oid, fid = _sembrar_b4_us(conn)
        esc = _sembrar_escenario(conn, lid=lid, oid=oid, fid=fid)
        assert esc.estado == "disponible"
        assert esc.contribucion == Decimal("24.2500")
        assert esc.contribucion_pct == Decimal("23.0952")
        persistir_escenario(conn, esc)
        as_of = conn.execute("SELECT now()").fetchone()[0]

        est = _estimacion_de_fabrica(conn, lid, as_of, "amazon_us")
        assert est["estado"] == "disponible"
        assert est["base_porcentaje"] == "precio_bruto"
        assert est["contribucion"] == "24.2500"
        assert est["contribucion_pct"] == "24.2500"

        _prepara_motor(conn, lid, plataforma="amazon_us", sku="SS-B4-US")
        unidad = _margen_de_precios(dsn, monkeypatch, lid, "amazon_us")
        assert unidad["margen_estado"] == "vigente"
        assert unidad["margen_hoy"] == "0.230952"


@_skip_db
def test_mx_sin_envio_cobrado_fabrica_y_precios_conservan_el_pct_guardado(monkeypatch):
    """MX no trae el componente de envio cobrado: el porcentaje no se mueve."""
    from helpers.pg import db_desde_template

    with db_desde_template("orbit_d2_mx", autocommit=True) as (conn, dsn):
        # La plantilla canonical ya trae la politica S4 vigente de amazon_mx/fba.
        lid = _sembrar_con_escenario(conn, 7)
        guardado = conn.execute(
            "SELECT contribucion_pct FROM estimacion_escenario WHERE listing_id = %s", (lid,)
        ).fetchone()[0]
        as_of = conn.execute("SELECT now()").fetchone()[0]

        est = _estimacion_de_fabrica(conn, lid, as_of)
        assert est["estado"] == "disponible"
        assert est["base_porcentaje"] == "precio_bruto"
        assert est["contribucion_pct"] == str(guardado)

        _prepara_motor(conn, lid, sku="SS-D2-7")
        unidad = _margen_de_precios(dsn, monkeypatch, lid)
        assert unidad["margen_estado"] == "vigente"
        assert unidad["margen_hoy"] == str(guardado / 100)
