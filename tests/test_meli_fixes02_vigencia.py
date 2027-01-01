"""Vigencia del margen (MELI FIXES 02, Etapa 1: falla 1.1 y la guarda 1.6).

Cada prueba entra por la función real del flujo: `ejecutar_ingesta`,
`leer_cuentas_para_promos`, `ejecutar_ciclo_meli_ads`,
`GET /api/dashboard/precios`, `GET /precios` y los POST de goals de precio.
"""

from __future__ import annotations

import datetime as dt
import time
from decimal import Decimal

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient
from helpers.pg import db_desde_template
from helpers.promos01 import cuenta
from psycopg.types.json import Json
from test_api_write import TOKEN, _secrets_token
from test_estimacion_fees import _snapshot_bridge, _token_response, make_client
from test_estimacion_reader import _fila as _fila_reader
from test_estimacion_venta import POLITICA_FBA_MX_SELLADA
from test_fabrica_f2 import _skip_db
from test_meli_ads_ciclo import (
    AHORA,
    _config,
    _escenario_topado,
    _fila_negativa,
    _ingesta,
    _siembra_margen_disponible_meli,
    _subidas,
    _test_dsn,
    _ultima_evaluacion,
)
from test_precio02_escenario_meli import (
    _muestra,
    _observacion,
    _politica,
    _producto,
    _publicacion,
)
from test_precio_goals import (
    GOAL_SETTINGS,
    _cadena,
    _escenario,
    _fee,
    _listing,
    _oferta,
)
from test_precio_goals import _config as _config_goals
from test_precio_goals import _costo as _costo_goals
from test_precio_goals import _db as _db_goals
from test_precio_goals import _producto as _producto_goal

from app.estimacion_ingest import ejecutar_ingesta
from app.estimacion_insumos import (
    FilaOfertaBridge,
    ResultadoResolucionOferta,
    construir_canonical_input,
    construir_source_event_id,
)
from app.estimacion_reader import leer_cuenta, leer_cuentas_para_promos
from app.main import app
from app.meli.client import ClienteMeli, MeliCredentials
from app.meli_ads.ciclo import ejecutar_ciclo_meli_ads
from app.promos.evaluacion import CuentaBase, SinCuenta

_CABECERA = {"x-orbit-token": TOKEN}
_AJUSTES = {
    **GOAL_SETTINGS,
    "precio_aviso_dias_sin_evaluar": 3,
    "precio_catalogo_max_dias_sin_reportar": 3,
}


def _ahora() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def _dos_corridas() -> tuple[dt.datetime, dt.datetime]:
    """Dos instantes del pasado reciente a ambos lados de la medianoche UTC."""
    medianoche = _ahora().replace(hour=0, minute=0, second=0, microsecond=0)
    if _ahora() - medianoche < dt.timedelta(minutes=15):
        medianoche -= dt.timedelta(days=1)
    return medianoche - dt.timedelta(minutes=10), medianoche + dt.timedelta(minutes=10)


def _mismo_dia() -> tuple[dt.datetime, dt.datetime]:
    """Dos instantes del mismo día UTC, ya pasados y con menos de 48 h."""
    ayer = (_ahora() - dt.timedelta(days=1)).replace(hour=12, minute=0, second=0, microsecond=0)
    return ayer, ayer + dt.timedelta(minutes=19)


def _respuesta_fee(fetched: dt.datetime, hecha: dt.datetime) -> dict:
    """Success de Product Fees para la única oferta del snapshot."""
    fila = FilaOfertaBridge(
        seller_sku="SS-MX-1",
        asin="B0EST01",
        marketplace_id="A1AM78C64UM0Y8",
        marketplace_name="amazon_mx",
        price=116.0,
        fulfillment_channel="AMAZON_NA",
        fetched_at=fetched.isoformat(),
    )
    canon = construir_canonical_input(fila, "amazon_mx", "fba", Decimal("116.0000"), "MXN")
    detalle = {"CurrencyCode": "MXN", "Amount": 7.5}
    return {
        "payload": {
            "FeesEstimateResult": {
                "Status": "Success",
                "FeesEstimateIdentifier": {
                    "MarketplaceId": "A1AM78C64UM0Y8",
                    "IdType": "SellerSKU",
                    "IdValue": "SS-MX-1",
                    "SellerInputIdentifier": construir_source_event_id("bridge-oferta", canon),
                    "IsAmazonFulfilled": True,
                    "PriceToEstimateFees": {
                        "ListingPrice": {"CurrencyCode": "MXN", "Amount": 116.0}
                    },
                },
                "FeesEstimate": {
                    "TimeOfFeesEstimation": hecha.isoformat(),
                    "TotalFeesEstimate": {"CurrencyCode": "MXN", "Amount": 15.0},
                    "FeeDetailList": [
                        {"FeeType": tipo, "FeeAmount": detalle, "FinalFee": detalle}
                        for tipo in ("FBAFees", "ReferralFee")
                    ],
                },
            }
        }
    }


def _error_item(codigo: str) -> dict:
    return {"payload": {"FeesEstimateResult": {"Status": "ClientError", "Error": {"Code": codigo}}}}


def _sembrar_amazon(conn: psycopg.Connection, costo_en: dt.datetime) -> int:
    """Producto, publicación, costo sincronizado en `costo_en`, política y config."""
    pid = conn.execute(
        "INSERT INTO product (odoo_sku, name) VALUES ('P-MX', 'P-MX') RETURNING id"
    ).fetchone()[0]
    lid = conn.execute(
        "INSERT INTO listing (product_id, platform, external_id, seller_sku)"
        " VALUES (%s, 'amazon_mx', 'B0EST01', 'SS-MX-1') RETURNING id",
        (pid,),
    ).fetchone()[0]
    run = conn.execute(
        "INSERT INTO ingest_run (source, started_at, finished_at, rows_written, rows_skipped, ok)"
        " VALUES ('accounting_sku_costs', %s, %s, 1, 0, TRUE) RETURNING id",
        (costo_en, costo_en),
    ).fetchone()[0]
    conn.execute(
        "INSERT INTO sku_cost (product_id, cost_amount, cost_currency, includes_tax,"
        " valid_from, ingest_run_id) VALUES (%s, 40, 'MXN', false, '2026-01-01', %s)",
        (pid, run),
    )
    conn.execute(
        "INSERT INTO estimacion_politica_version"
        " (created_at, label, universo, formula_version, settings, valid_from)"
        " VALUES (%s, 'vigencia-mx', 'amazon_mx/fba', 'S4', %s, '2026-01-01')",
        (costo_en - dt.timedelta(days=30), Json(POLITICA_FBA_MX_SELLADA)),
    )
    conn.execute(
        "INSERT INTO config_version (label, settings) VALUES ('vigencia', %s)", (Json(_AJUSTES),)
    )
    return lid


def _margen_de_precios(
    dsn: str, monkeypatch, listing_id: int, plataforma: str = "amazon_mx"
) -> dict:
    monkeypatch.setenv("ORBIT_DSN_READ", dsn)
    resp = TestClient(app).get("/api/dashboard/precios")
    assert resp.status_code == 200, resp.text
    datos = resp.json()["plataformas"][plataforma]
    (unidad,) = [u for u in datos["unidades"] if u["listing_id"] == listing_id]
    return unidad


def _corridas_amazon(conn, tmp_path, t0, t1, segunda) -> None:
    """Ingesta real dos veces: la primera cotiza bien, la segunda usa `segunda`."""
    fetched = t0 - dt.timedelta(minutes=30)
    snap = _snapshot_bridge(
        tmp_path / "bridge.db",
        [
            (
                "SS-MX-1",
                "B0EST01",
                "A1AM78C64UM0Y8",
                "amazon_mx",
                116.0,
                "AMAZON_NA",
                fetched.isoformat(),
            )
        ],
    )

    def exito(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.amazon.com":
            return _token_response()
        return httpx.Response(200, json=_respuesta_fee(fetched, t0 - dt.timedelta(minutes=5)))

    def fallo(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.amazon.com":
            return _token_response()
        return segunda(request)

    ejecutar_ingesta(conn, ruta_sqlite=snap, now_utc=t0, client=make_client(exito))
    ejecutar_ingesta(conn, ruta_sqlite=snap, now_utc=t1, client=make_client(fallo))


def _ultimo_escenario(conn) -> tuple[str, list[str]]:
    return conn.execute(
        "SELECT estado, motivos FROM estimacion_escenario"
        " ORDER BY observed_at DESC, id DESC LIMIT 1"
    ).fetchone()


def _timeout(request: httpx.Request) -> httpx.Response:
    raise httpx.ReadTimeout("lento", request=request)


@_skip_db
@pytest.mark.parametrize(
    "respuesta",
    [
        pytest.param(lambda r: httpx.Response(429, json={"errors": []}), id="429"),
        pytest.param(lambda r: httpx.Response(403, json={"errors": []}), id="403"),
        pytest.param(lambda r: httpx.Response(503, json={}), id="503"),
        pytest.param(_timeout, id="timeout"),
        pytest.param(lambda r: httpx.Response(200, json={}), id="cuerpo_vacio"),
        pytest.param(
            lambda r: httpx.Response(200, json=_error_item("InternalError")), id="InternalError"
        ),
    ],
)
def test_fallo_pasajero_al_cotizar_conserva_el_margen(tmp_path, monkeypatch, respuesta):
    with db_desde_template("orbit_vig02_pasajero", autocommit=True) as (conn, dsn):
        t0, t1 = _mismo_dia()
        lid = _sembrar_amazon(conn, t0)

        _corridas_amazon(conn, tmp_path, t0, t1, respuesta)

        assert _ultimo_escenario(conn) == ("incompleta", ["fee_no_disponible"])
        unidad = _margen_de_precios(dsn, monkeypatch, lid)
        assert unidad["margen_estado"] == "vigente"
        assert unidad["margen_hoy"] is not None
        assert leer_cuenta(conn, lid, as_of=_ahora()) == "fee_no_disponible"


@_skip_db
def test_fallo_de_noche_con_costo_viejo_conserva_el_margen(tmp_path, monkeypatch):
    with db_desde_template("orbit_vig02_noche", autocommit=True) as (conn, dsn):
        t0, t1 = _dos_corridas()
        lid = _sembrar_amazon(conn, t0)

        _corridas_amazon(conn, tmp_path, t0, t1, lambda r: httpx.Response(429, json={"errors": []}))

        estado, motivos = _ultimo_escenario(conn)
        assert (estado, sorted(motivos)) == (
            "desactualizada",
            ["costo_desactualizado", "fee_no_disponible"],
        )
        assert _margen_de_precios(dsn, monkeypatch, lid)["margen_estado"] == "vigente"


@_skip_db
def test_rechazo_del_producto_invalida_el_margen(tmp_path, monkeypatch):
    with db_desde_template("orbit_vig02_rechazo", autocommit=True) as (conn, dsn):
        t0, t1 = _mismo_dia()
        lid = _sembrar_amazon(conn, t0)

        _corridas_amazon(
            conn,
            tmp_path,
            t0,
            t1,
            lambda r: httpx.Response(200, json=_error_item("InvalidParameterValue")),
        )

        assert "fee_incompatible" in _ultimo_escenario(conn)[1]
        unidad = _margen_de_precios(dsn, monkeypatch, lid)
        assert unidad["margen_hoy"] is None
        assert unidad["margen_estado"] == "invalidado"
        assert unidad["margen_motivo"] == "La cotización de comisiones no concilia"
        html = TestClient(app).get("/precios?plataforma=amazon_mx").text
        assert "Sin margen: La cotización de comisiones no concilia" in html


@_skip_db
def test_margen_de_mas_de_48h_sale_vencido_en_precios(tmp_path, monkeypatch):
    with db_desde_template("orbit_vig02_vencido", autocommit=True) as (conn, dsn):
        t0 = _ahora() - dt.timedelta(hours=49)
        lid = _sembrar_amazon(conn, t0)
        snap_t = t0 - dt.timedelta(minutes=30)
        snap = _snapshot_bridge(
            tmp_path / "bridge.db",
            [
                (
                    "SS-MX-1",
                    "B0EST01",
                    "A1AM78C64UM0Y8",
                    "amazon_mx",
                    116.0,
                    "AMAZON_NA",
                    snap_t.isoformat(),
                )
            ],
        )

        def exito(request: httpx.Request) -> httpx.Response:
            if request.url.host == "api.amazon.com":
                return _token_response()
            return httpx.Response(200, json=_respuesta_fee(snap_t, t0 - dt.timedelta(minutes=5)))

        ejecutar_ingesta(conn, ruta_sqlite=snap, now_utc=t0, client=make_client(exito))

        unidad = _margen_de_precios(dsn, monkeypatch, lid)
        assert unidad["margen_hoy"] is None
        assert unidad["margen_estado"] == "vencido"
        assert unidad["margen_fecha"] is not None
        html = TestClient(app).get("/precios?plataforma=amazon_mx").text
        assert "Vencido (calculado el " in html


def _meli_cliente(handler) -> ClienteMeli:
    return ClienteMeli(
        MeliCredentials(access_token="t"),
        transport=httpx.MockTransport(handler),
        backoff_base=0.0,
        plazo_s=600,
    )


def _meli_exito(_request: httpx.Request) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "currency_id": "MXN",
            "sale_fee_amount": 190.93,
            "sale_fee_details": {"percentage_fee": 19.5, "fixed_fee": 0},
            "listing_fee_amount": 0,
        },
    )


def _sembrar_meli(conn: psycopg.Connection, t0: dt.datetime) -> int:
    pid = _producto(conn, "SKU-M3-A")
    lid = _publicacion(conn, "MLM1", [("SKU-M3-A", pid)], observado=t0 - dt.timedelta(minutes=5))
    run = conn.execute(
        "INSERT INTO ingest_run (source, started_at, finished_at, rows_written, rows_skipped, ok)"
        " VALUES ('accounting_sku_costs', %s, %s, 1, 0, TRUE) RETURNING id",
        (t0, t0),
    ).fetchone()[0]
    conn.execute(
        "INSERT INTO sku_cost (product_id, cost_amount, cost_currency, includes_tax,"
        " valid_from, ingest_run_id) VALUES (%s, 400, 'MXN', false, '2026-01-01', %s)",
        (pid, run),
    )
    _muestra(conn, pid)
    _politica(conn)
    return lid


def _snapshot_vacio(tmp_path):
    return _snapshot_bridge(tmp_path / "vacio.db", [])


def _ingesta_meli(conn, snap, ahora, handler):
    cliente = _meli_cliente(handler)
    try:
        return ejecutar_ingesta(
            conn, ruta_sqlite=snap, now_utc=ahora, fee_now_utc=lambda: ahora, meli_client=cliente
        )
    finally:
        cliente.close()


@_skip_db
@pytest.mark.parametrize(
    ("caso", "motivo_final", "vigente"),
    [
        ("403", "fee_no_disponible", True),
        ("sin_categoria", "fee_incompatible", False),
        ("universo", "universo_no_soportado", False),
    ],
)
def test_meli_fallo_de_acceso_conserva_y_rechazos_invalidan(tmp_path, caso, motivo_final, vigente):
    with db_desde_template("orbit_vig02_meli", autocommit=True) as (conn, _):
        t0, t1 = _mismo_dia()
        lid = _sembrar_meli(conn, t0)
        snap = _snapshot_vacio(tmp_path)
        _ingesta_meli(conn, snap, t0, _meli_exito)
        assert _ultimo_escenario(conn)[0] == "disponible"

        segunda = _meli_exito
        observado = t1 - dt.timedelta(minutes=5)
        if caso == "403":
            _observacion(conn, "MLM1", observado=observado)
            segunda = lambda r: httpx.Response(403, json={})  # noqa: E731
        elif caso == "sin_categoria":
            conn.execute(
                "INSERT INTO meli_publicacion_observation (item_id, metric_date, observed_at,"
                " estado, precio, moneda, stock, variantes)"
                " VALUES ('MLM1', %s, %s, 'active', 979.11, 'MXN', 3, '[]')",
                (observado.date(), observado),
            )
        else:
            _observacion(conn, "MLM1", observado=observado, moneda="USD")
        _ingesta_meli(conn, snap, t1, segunda)

        assert motivo_final in _ultimo_escenario(conn)[1]
        leida = leer_cuentas_para_promos(conn, [lid], as_of=_ahora())[lid]
        assert isinstance(leida, CuentaBase) is vigente, leida


@_skip_db
def test_motivo_de_oferta_desconocido_se_cuenta_y_no_escribe(tmp_path, monkeypatch):
    with db_desde_template("orbit_vig02_motivo", autocommit=True) as (conn, _):
        t0, t1 = _mismo_dia()
        _sembrar_meli(conn, t0)
        snap = _snapshot_vacio(tmp_path)
        _ingesta_meli(conn, snap, t0, _meli_exito)
        monkeypatch.setattr(
            "app.estimacion_ingest.resolver_oferta_meli",
            lambda *_a, **_k: ResultadoResolucionOferta(motivo="motivo_inventado", oferta=None),
        )

        res = _ingesta_meli(conn, snap, t1, _meli_exito)

        assert res.skip_reason == "1x escenario_persistencia"
        assert conn.execute("SELECT count(*) FROM estimacion_escenario").fetchone()[0] == 1


@_skip_db
def test_noches_y_feriado_no_borran_el_margen_de_amazon():
    """Amazon conserva de noche y en feriado el margen de menos de 48 h; el
    `costo_ausente` sigue invalidando aunque luego llegue un fallo de refresco."""
    ahora = _ahora()

    def hace(horas: float) -> dt.datetime:
        return ahora - dt.timedelta(hours=horas)

    casos = {
        "noche_costo": [("desactualizada", ("costo_desactualizado",))],
        "noche_us": [("desactualizada", ("costo_desactualizado", "fx_ausente"))],
        "feriado": [("incompleta", ("fx_desactualizado", "fx_ausente"))],
        "sin_costo": [
            ("incompleta", ("costo_ausente",)),
            ("desactualizada", ("oferta_desactualizada",)),
        ],
    }
    with db_desde_template("orbit_vig02_amazon", autocommit=True) as (conn, _):
        for indice, (nombre, filas) in enumerate(casos.items()):
            platform = "amazon_us" if nombre != "noche_costo" else "amazon_mx"
            lid = cuenta(
                conn,
                platform=platform,
                external_id=f"B0VIG{indice}",
                sku=f"VIG-{indice}",
                sufijo=f"-{indice}",
                observada_en=hace(20),
            )
            for orden, (estado, motivos) in enumerate(filas):
                _fila_reader(conn, lid, estado=estado, motivos=motivos, observed_at=hace(8 - orden))

            leida = leer_cuentas_para_promos(conn, [lid], as_of=ahora)[lid]

            if nombre == "sin_costo":
                assert leida == SinCuenta(estado="incompleta", observada_en=hace(8)), nombre
            else:
                assert isinstance(leida, CuentaBase), (nombre, leida)
                assert leida.observada_en == hace(20)


@_skip_db
def test_fee_no_disponible_no_borra_el_margen_de_los_anuncios():
    with db_desde_template("orbit_vig02_ads_fee", base=_test_dsn(), autocommit=True) as (conn, _):
        _config(conn)
        run_id = _ingesta(conn)
        _escenario_topado(conn, run_id, "C1", "MLM1")
        _siembra_margen_disponible_meli(conn, "MLM1", observed_at=AHORA - dt.timedelta(hours=8))
        _fila_negativa(
            conn,
            "MLM1",
            estado="incompleta",
            motivo="fee_no_disponible",
            observed_at=AHORA - dt.timedelta(hours=1),
        )

        ejecutar_ciclo_meli_ads(conn, ahora=AHORA)

        assert _subidas(conn) == {"C1"}


@_skip_db
def test_guarda_sin_ninguna_publicacion_vigente_apaga_el_margen():
    """Con solo negativos recientes la fuente está caída: antes quedaba en verdadero."""
    with db_desde_template("orbit_vig02_guarda", base=_test_dsn(), autocommit=True) as (conn, _):
        _config(conn)
        run_id = _ingesta(conn)
        _escenario_topado(conn, run_id, "C1", "MLM1")
        _siembra_margen_disponible_meli(conn, "MLM1", observed_at=AHORA - dt.timedelta(hours=50))
        _fila_negativa(
            conn,
            "MLM1",
            estado="incompleta",
            motivo="oferta_ausente",
            observed_at=AHORA - dt.timedelta(hours=1),
        )

        ejecutar_ciclo_meli_ads(conn, ahora=AHORA)

        entrada, _resultado = _ultima_evaluacion(conn)
        assert entrada["margen_disponible"] is False


def _plan(cliente, listing_id: int, pedido: dict):
    base = {"platform": "amazon_mx", "pedido": pedido, "listing_ids": [listing_id]}
    resp = cliente.post("/api/precios/goals/plan", json=base, headers=_CABECERA)
    assert resp.status_code == 200, resp.text
    return base, resp.json()


def _invalidar(conn, listing_id: int) -> None:
    _fila_reader(
        conn,
        listing_id,
        estado="incompleta",
        motivos=("costo_ausente",),
        observed_at=_ahora(),
    )


@_skip_db
@pytest.mark.parametrize(
    ("pedido", "extra"),
    [
        pytest.param(
            {"tipo": "valor", "mode": "live", "goal_pct": "55.00"},
            {"go_literal": "sí, en vivo"},
            id="salto_confirmado_en_vivo",
        ),
        pytest.param({"tipo": "margen_de_hoy", "mode": "shadow"}, {}, id="margen_de_hoy"),
    ],
)
def test_confirmacion_previa_no_se_aplica_si_el_margen_se_invalida(
    tmp_path, monkeypatch, pedido, extra
):
    _secrets_token(tmp_path, monkeypatch)
    with _db_goals() as (conn, dsn):
        datos = _cadena(conn)
        monkeypatch.setenv("ORBIT_DSN_ADMIN", dsn)
        cliente = TestClient(app)
        base, plan = _plan(cliente, datos["listing"], pedido)
        _invalidar(conn, datos["listing"])

        resp = cliente.post(
            "/api/precios/goals/aplicar",
            json={
                **base,
                "huella": plan["huella"],
                "actor": "dueno",
                "confirmados": [datos["listing"]],
                **extra,
            },
            headers=_CABECERA,
        )

        assert resp.status_code == 409, resp.text
        assert conn.execute("SELECT count(*) FROM precio_goal").fetchone()[0] == 0
        fila = resp.json()["detail"]["plan_nuevo"]["filas"][0]
        assert fila["motivo"] == "margen_invalidado"
        assert fila["bloqueo"] == (
            "sin_escenario" if pedido["tipo"] == "margen_de_hoy" else "sin_referencia"
        )


def _cadena_de_hace(conn, edad: dt.timedelta) -> int:
    """La cadena de `test_precio_goals` con la cuenta observada hace `edad`."""
    marca = _ahora() - edad
    pid = _producto_goal(conn, sku="SKU-GOAL-1")
    lid = _listing(conn, pid, ext="ASIN-G1", sku="SKU-GOAL-1")
    _config_goals(conn)
    oferta = _oferta(conn, lid, sku="SKU-GOAL-1", fetched=marca, observed=marca)
    fee = _fee(conn, oferta, lid, sku="SKU-GOAL-1", fetched=marca, observed=marca)
    run = conn.execute(
        "INSERT INTO ingest_run (source, finished_at, ok, rows_skipped)"
        " VALUES ('accounting_sku_costs', %s, true, 0) RETURNING id",
        (marca,),
    ).fetchone()[0]
    politica = conn.execute(
        "INSERT INTO estimacion_politica_version (created_at, label, universo,"
        " formula_version, settings, valid_from)"
        " VALUES (%s, 'test-goals', 'amazon_mx/fba', 'S4',"
        " '{\"referral_fee_iva_multiplicador\": \"1\"}', '2026-09-01') RETURNING id",
        (marca - dt.timedelta(days=30),),
    ).fetchone()[0]
    _escenario(
        conn,
        lid,
        oferta,
        fee,
        politica,
        _costo_goals(conn, pid),
        run,
        marca,
        sku="SKU-GOAL-1",
        observed=marca,
        valoracion=marca.date(),
    )
    return lid


@_skip_db
def test_margen_que_vence_entre_planear_y_aplicar_no_se_aplica(tmp_path, monkeypatch):
    _secrets_token(tmp_path, monkeypatch)
    with _db_goals() as (conn, dsn):
        lid = _cadena_de_hace(conn, dt.timedelta(hours=48) - dt.timedelta(seconds=8))
        monkeypatch.setenv("ORBIT_DSN_ADMIN", dsn)
        cliente = TestClient(app)
        base, vigente = _plan(cliente, lid, {"tipo": "margen_de_hoy", "mode": "shadow"})
        assert vigente["filas"][0]["motivo"] is None
        time.sleep(10)

        resp = cliente.post(
            "/api/precios/goals/aplicar",
            json={
                **base,
                "huella": vigente["huella"],
                "actor": "dueno",
                "confirmados": [lid],
            },
            headers=_CABECERA,
        )

        assert resp.status_code == 409, resp.text
        fila = resp.json()["detail"]["plan_nuevo"]["filas"][0]
        assert (fila["bloqueo"], fila["motivo"]) == ("sin_escenario", "margen_vencido")
        assert conn.execute("SELECT count(*) FROM precio_goal").fetchone()[0] == 0
