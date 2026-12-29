"""PROMOCIONES 02 PR C: detalles de lectura, simulador e ingesta.

Cada prueba cubre una fila de la matriz de fallos del plan y falla contra
`origin/master` antes del cambio (Regla 9):

- credenciales que fallan al crear el cliente sellan la corrida (Amazon y MeLi);
- `store.insertar` cuenta duplicadas en las dos ingestas;
- `get_lista` no lee un estado viejo cuando rechaza la ruta;
- `_monto_moneda` manda la moneda distinta a `rows_skipped`;
- el simulador rechaza un producto de otra plataforma o de otra moneda;
- `evaluar()` levanta `ValueError` y `carga_promociones` pinta esa fila sin
  cuenta en lugar de tumbar la pantalla.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

import httpx
import pytest
from fastapi.testclient import TestClient
from psycopg.types.json import Json

from app.api import _conexion_lectura
from app.main import app
from app.meli.client import ClienteMeli, MeliCredentials
from app.promos.amazon import ingesta_promos as ingesta_amazon
from app.promos.evaluacion import CuentaBase, evaluar
from app.promos.lectura import carga_promociones
from app.promos.meli import ingesta_promos as ingesta_meli
from app.promos.modelo import Financiamiento, OfertaPromo, tipo_de
from app.spapi.client import SpapiClient
from tests.helpers.pg import db_desde_template, pg_disponible
from tests.helpers.promos01 import corrida, cuenta, promo

pytestmark = pytest.mark.skipif(not pg_disponible(), reason="sin Postgres local")

AHORA = dt.datetime.now(dt.UTC).replace(microsecond=0)
HACE_1H = AHORA - dt.timedelta(hours=1)
HACE_2H = AHORA - dt.timedelta(hours=2)

SELLER = 123456
TOKEN = "token-de-prueba"
CRED = {
    "lwa_app_id": "app-de-prueba",
    "lwa_client_secret": "secreto-de-prueba",
    "refresh_token": "refresh-de-prueba",
}

PROMO_DEAL = {
    "id": "P-MELI-DEAL",
    "type": "DEAL",
    "name": "Descuentos de prueba",
    "start_date": "2026-12-01T06:00:00Z",
    "finish_date": "2027-01-06T05:59:00Z",
    "deadline_date": "2027-01-06T05:59:00Z",
}


def _item_meli(*, item: str = "MLM1", ref: str = "REF-1") -> dict:
    return {
        "id": item,
        "status": "candidate",
        "price": 1189.0,
        "original_price": 1189.0,
        "min_discounted_price": 470.84,
        "max_discounted_price": 1129.54,
        "suggested_discounted_price": 980.0,
        "meli_percentage": None,
        "seller_percentage": None,
        "stock": {"min": 1, "max": 5},
        "ref_id": ref,
    }


class MeliFalso:
    """Transporte falso de las tres lecturas de MeLi."""

    def __init__(
        self,
        *,
        promociones: object | None = None,
        por_promocion: dict[str, object] | None = None,
        por_item: dict[str, object] | None = None,
    ) -> None:
        self.promociones = promociones
        self.por_promocion = por_promocion or {}
        self.por_item = por_item or {}

    @staticmethod
    def _respuesta(valor: object) -> httpx.Response:
        if isinstance(valor, httpx.Response):
            return valor
        return httpx.Response(200, json=valor)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/users/me":
            return httpx.Response(200, json={"id": SELLER})
        if path == f"/seller-promotions/users/{SELLER}":
            if self.promociones is None:
                return httpx.Response(200, json={"results": [], "paging": {"total": 0}})
            return self._respuesta(self.promociones)
        if path.startswith("/seller-promotions/promotions/"):
            promo_id = path.split("/")[3]
            return self._respuesta(self.por_promocion.get(promo_id, {"results": [], "paging": {}}))
        if path.startswith("/seller-promotions/items/"):
            item = path.rsplit("/", 1)[-1]
            return self._respuesta(self.por_item.get(item, []))
        return httpx.Response(404, json={"message": "ruta no simulada"})


def _cliente_meli(fake: MeliFalso) -> ClienteMeli:
    return ClienteMeli(
        MeliCredentials(TOKEN),
        transport=httpx.MockTransport(fake),
        max_intentos=1,
        plazo_s=600,
    )


def _activa(conn, item: str) -> None:
    conn.execute(
        "INSERT INTO meli_publicacion_observation"
        " (item_id, metric_date, observed_at, estado)"
        " VALUES (%s, %s, %s, 'active')"
        " ON CONFLICT (item_id, observed_at) DO NOTHING",
        (item, AHORA.date(), AHORA),
    )


def _detalle_amazon(
    *,
    promo_ref: str = "P-AMZ",
    sku: str = "SKU-1",
    asin: str = "B0C",
    currency: str = "MXN",
    tipo: str = "PERCENTAGE_OFF",
    status: str = "RUNNING",
) -> dict:
    return {
        "promotionId": promo_ref,
        "promotionType": tipo,
        "promotionTitle": "Oferta de prueba",
        "status": status,
        "trackingId": "TRACK-1",
        "schedule": {
            "startDate": "2026-12-01T00:00:00Z",
            "endDate": "2027-01-01T00:00:00Z",
        },
        "selection": {
            "type": "ITEMS",
            "selectionDetails": {
                "items": [
                    {
                        "sku": sku,
                        "asin": asin,
                        "benefit": {
                            "type": "FIXED_PRICE",
                            "price": {"amount": 90, "currencyCode": currency},
                        },
                    }
                ]
            },
        },
    }


class SpapiFalso:
    """Transporte falso de la Promotions API de Amazon."""

    def __init__(
        self,
        *,
        abiertas: object | None = None,
        detalles: dict[str, object] | None = None,
    ) -> None:
        self.abiertas = abiertas if abiertas is not None else {"totalResults": 0, "promotions": []}
        self.detalles = detalles or {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.amazon.com":
            return httpx.Response(200, json={"access_token": TOKEN, "expires_in": 3600})
        path = request.url.path
        if path == "/promotions/2025-12-01/promotions":
            if request.url.params.get("statuses", "").startswith("PROCESSING"):
                return httpx.Response(200, json=self.abiertas)
            return httpx.Response(200, json={"totalResults": 0, "promotions": []})
        if path.startswith("/promotions/2025-12-01/promotions/"):
            promo_ref = path.rsplit("/", 1)[-1]
            detalle = self.detalles.get(promo_ref)
            if detalle is None:
                return httpx.Response(404, json={"errors": []})
            return httpx.Response(200, json=detalle)
        return httpx.Response(404, json={"errors": []})


def _cliente_amazon(fake: SpapiFalso) -> SpapiClient:
    return SpapiClient(
        credentials=CRED,
        transport=httpx.MockTransport(fake),
        sleep=lambda _segundos: None,
        clock=lambda: 1000.0,
    )


def _listing_amazon(
    conn,
    *,
    platform: str = "amazon_mx",
    sku: str = "SKU-1",
    asin: str = "B0C",
) -> int:
    product_id = conn.execute(
        "INSERT INTO product (odoo_sku, name) VALUES (%s, %s) RETURNING id",
        (f"ODOO-{platform}-{sku}", "Producto de prueba"),
    ).fetchone()[0]
    return conn.execute(
        "INSERT INTO listing (product_id, platform, external_id, seller_sku)"
        " VALUES (%s, %s, %s, %s) RETURNING id",
        (product_id, platform, asin, sku),
    ).fetchone()[0]


def _observacion_amazon(
    conn,
    *,
    sku: str = "SKU-1",
    asin: str = "B0C",
    platform: str = "amazon_mx",
    our_price: str = "100",
    currency: str = "MXN",
    descuentos: list | None = None,
    estado: str = "ninguno",
) -> None:
    conn.execute(
        "INSERT INTO spapi_listing_estado_observation"
        " (seller_sku, asin, platform, status, product_type, last_updated_date,"
        "  api_version, observed_at, ingest_run_id, our_price, our_price_currency,"
        "  descuentos, descuento_estado)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (
            sku,
            asin,
            platform,
            "BUYABLE",
            None,
            None,
            "2021-08-01",
            AHORA,
            None,
            our_price,
            currency,
            Json(descuentos) if descuentos is not None else None,
            estado,
        ),
    )


def _fila_corrida(conn, run_id: int) -> tuple:
    return conn.execute(
        "SELECT ok, rows_written, rows_skipped, skip_reason, llamadas FROM ingest_run"
        " WHERE id = %s",
        (run_id,),
    ).fetchone()


def _filas_promo(conn, run_id: int) -> list[tuple]:
    return conn.execute(
        "SELECT externo, tipo, precio_promo, moneda FROM promo_observacion"
        " WHERE ingest_run_id = %s ORDER BY id",
        (run_id,),
    ).fetchall()


# ---------------------------------------------------------------------------
# Creacion del cliente dentro del try (credenciales que fallan)
# ---------------------------------------------------------------------------


def test_amazon_sin_credenciales_sella_la_corrida(monkeypatch, tmp_path):
    monkeypatch.setenv("ORBIT_SECRETS_DIR", str(tmp_path))
    with db_desde_template("orbit_promos02c_amzcred", autocommit=True) as (conn, _dsn):
        resultado = ingesta_amazon(conn, "amazon_mx", ahora=AHORA)
        assert resultado.ok is False
        assert resultado.llamadas == 0
        ok, escritas, saltadas, motivo, _llamadas = _fila_corrida(conn, resultado.run_id)
        assert ok is False
        assert escritas == 0
        assert saltadas == 0
        assert motivo and "credenciales" in motivo
        assert conn.execute("SELECT count(*) FROM promo_observacion").fetchone()[0] == 0


def test_meli_sin_credenciales_sella_la_corrida(monkeypatch, tmp_path):
    monkeypatch.setenv("ORBIT_SECRETS_DIR", str(tmp_path))
    with db_desde_template("orbit_promos02c_melicred", autocommit=True) as (conn, _dsn):
        resultado = ingesta_meli(conn, "meli", ahora=AHORA)
        assert resultado.ok is False
        assert resultado.llamadas == 0
        ok, escritas, saltadas, motivo, _llamadas = _fila_corrida(conn, resultado.run_id)
        assert ok is False
        assert escritas == 0
        assert saltadas == 0
        assert motivo and "credenciales" in motivo
        assert conn.execute("SELECT count(*) FROM promo_observacion").fetchone()[0] == 0


# ---------------------------------------------------------------------------
# store.insertar cuenta duplicadas en las dos ingestas
# ---------------------------------------------------------------------------


def test_store_cuenta_duplicadas_meli():
    with db_desde_template("orbit_promos02c_dupmeli", autocommit=True) as (conn, _dsn):
        # La misma promocion aparece dos veces en la lectura 1: sus ofertas se
        # insertan una vez y la copia cuenta como duplicada.
        fake = MeliFalso(
            promociones={"results": [PROMO_DEAL, PROMO_DEAL], "paging": {"total": 2}},
            por_promocion={PROMO_DEAL["id"]: {"results": [_item_meli()], "paging": {}}},
        )
        resultado = ingesta_meli(
            conn,
            "meli",
            cliente=_cliente_meli(fake),
            dormir=lambda _segundos: None,
            ahora=AHORA,
        )
        assert resultado.ok is True, resultado.skip_reason
        assert resultado.escritos == 1
        assert resultado.omitidos == 1
        assert "duplicada" in (resultado.skip_reason or "")
        ok, escritas, saltadas, motivo, _llamadas = _fila_corrida(conn, resultado.run_id)
        assert ok is True
        assert escritas == 1
        assert saltadas == 1
        assert "1x duplicada" in motivo
        assert len(_filas_promo(conn, resultado.run_id)) == 1


def test_store_cuenta_duplicadas_amazon():
    with db_desde_template("orbit_promos02c_dupamz", autocommit=True) as (conn, _dsn):
        _listing_amazon(conn)
        # Dos ventanas con el mismo inicio comparten `clave_oferta`: la segunda
        # fila choca con el UNIQUE y se cuenta como duplicada.
        ventana = {"start_at": "2026-12-01T00:00:00Z", "value_with_tax": 90, "currency": "MXN"}
        _observacion_amazon(
            conn,
            descuentos=[
                {**ventana, "end_at": "2027-01-01T00:00:00Z"},
                {**ventana, "end_at": "2027-02-01T00:00:00Z"},
            ],
            estado="vigente_o_futuro",
        )
        resultado = ingesta_amazon(
            conn,
            "amazon_mx",
            cliente=_cliente_amazon(SpapiFalso()),
            dormir=lambda _segundos: None,
            reloj=lambda: 1000.0,
            ahora=AHORA,
        )
        assert resultado.ok is True, resultado.skip_reason
        assert resultado.escritos == 1
        assert resultado.omitidos == 1
        assert "duplicada" in (resultado.skip_reason or "")
        ok, escritas, saltadas, motivo, _llamadas = _fila_corrida(conn, resultado.run_id)
        assert ok is True
        assert escritas == 1
        assert saltadas == 1
        assert "1x duplicada" in motivo
        assert len(_filas_promo(conn, resultado.run_id)) == 1


# ---------------------------------------------------------------------------
# get_lista: una ruta fuera del contrato no lee el estado anterior
# ---------------------------------------------------------------------------


def test_get_lista_ruta_invalida_no_lee_estado_viejo():
    with db_desde_template("orbit_promos02c_ruta", autocommit=True) as (conn, _dsn):
        # El universo se ordena por item_id: los MLM validos responden 200 y
        # ZZZ1 (fuera del contrato de get_lista) llega al final. Antes del
        # cambio, el estado 200 del MLM anterior hacia fatal la corrida.
        for item in ("MLM1", "MLM2", "MLM3", "MLM4", "MLM5", "ZZZ1"):
            _activa(conn, item)
        resultado = ingesta_meli(
            conn,
            "meli",
            cliente=_cliente_meli(MeliFalso()),
            dormir=lambda _segundos: None,
            ahora=AHORA,
        )
        assert resultado.ok is True, resultado.skip_reason
        assert resultado.omitidos == 1
        assert "publicacion_sin_leer" in (resultado.skip_reason or "")
        ok, _escritas, saltadas, motivo, _llamadas = _fila_corrida(conn, resultado.run_id)
        assert ok is True
        assert saltadas == 1
        assert "publicacion_sin_leer" in motivo


# ---------------------------------------------------------------------------
# _monto_moneda: moneda distinta va a rows_skipped
# ---------------------------------------------------------------------------


def test_amazon_moneda_distinta_va_a_rows_skipped():
    with db_desde_template("orbit_promos02c_moneda", autocommit=True) as (conn, _dsn):
        _listing_amazon(conn)
        _observacion_amazon(conn)
        fake = SpapiFalso(
            abiertas={"totalResults": 1, "promotions": [{"promotionId": "P-EUR"}]},
            detalles={"P-EUR": _detalle_amazon(promo_ref="P-EUR", currency="EUR")},
        )
        resultado = ingesta_amazon(
            conn,
            "amazon_mx",
            cliente=_cliente_amazon(fake),
            dormir=lambda _segundos: None,
            reloj=lambda: 1000.0,
            ahora=AHORA,
        )
        assert resultado.ok is True, resultado.skip_reason
        assert resultado.escritos == 0
        assert resultado.omitidos == 1
        assert "moneda_distinta" in (resultado.skip_reason or "")
        assert _filas_promo(conn, resultado.run_id) == []
        ok, _escritas, saltadas, motivo, _llamadas = _fila_corrida(conn, resultado.run_id)
        assert ok is True
        assert saltadas == 1
        assert "1x moneda_distinta" in motivo


# ---------------------------------------------------------------------------
# Simulador: producto o moneda de otra plataforma
# ---------------------------------------------------------------------------


@pytest.fixture
def api():
    with db_desde_template("orbit_promos02c_api", autocommit=True) as (conn, _dsn):
        app.dependency_overrides[_conexion_lectura] = lambda: conn
        try:
            yield conn, TestClient(app)
        finally:
            app.dependency_overrides.pop(_conexion_lectura, None)


def test_simula_rechaza_producto_de_otra_plataforma(api):
    conn, cliente = api
    lid = cuenta(conn, external_id="MLM1", sku="SKU-1", observada_en=HACE_1H)
    assert (
        cliente.get(
            "/api/promos/simulador",
            params={"plataforma": "meli", "listing_id": lid, "descuento_pct": "10"},
        ).status_code
        == 200
    )
    ajeno = cliente.get(
        "/api/promos/simulador",
        params={"plataforma": "amazon_us", "listing_id": lid, "descuento_pct": "10"},
    )
    assert ajeno.status_code == 422, ajeno.text
    assert "no es de la plataforma" in ajeno.text


def test_simula_rechaza_cuenta_de_otra_moneda(api):
    conn, cliente = api
    lid = cuenta(
        conn,
        platform="amazon_mx",
        external_id="B0MON",
        sku="SKU-MON",
        observada_en=HACE_1H,
        moneda="USD",
    )
    respuesta = cliente.get(
        "/api/promos/simulador",
        params={"plataforma": "amazon_mx", "listing_id": lid, "descuento_pct": "10"},
    )
    assert respuesta.status_code == 422, respuesta.text
    assert "moneda" in respuesta.text


# ---------------------------------------------------------------------------
# Regla 4 en el evaluador y fila rara que no tumba la pantalla
# ---------------------------------------------------------------------------


def _oferta_meli() -> OfertaPromo:
    return OfertaPromo(
        plataforma="meli",
        fuente="por_promocion",
        promo_ref=PROMO_DEAL["id"],
        clave_oferta="REF-1",
        tipo=tipo_de("meli", "DEAL"),
        nombre=PROMO_DEAL["name"],
        inicio=None,
        fin=None,
        limite_aceptar=None,
        externo="MLM1",
        listing_id=None,
        estado="candidata",
        moneda="MXN",
        precio_lista=Decimal("1189"),
        precio_promo=None,
        rango=None,
        descuento=None,
        cargo_promocion=None,
        financiamiento=Financiamiento(paga="vendedor", plataforma_pct=None, vendedor_pct=None),
        stock_requerido=None,
        ref_plataforma="REF-1",
    )


def _cuenta_en(moneda: str) -> CuentaBase:
    return CuentaBase(
        moneda=moneda,  # type: ignore[arg-type]
        precio=Decimal("1189"),
        costo=Decimal("120"),
        envio=Decimal("40.68"),
        fee_fijo=Decimal("50"),
        proporcional=Decimal("0.30"),
        observada_en=HACE_1H,
    )


def test_evaluar_moneda_distinta_levanta_valueerror():
    with pytest.raises(ValueError, match="moneda"):
        evaluar(_oferta_meli(), _cuenta_en("USD"), Decimal("1100"), ahora=AHORA)


def test_carga_promociones_atrapa_la_fila_de_otra_moneda(api):
    conn, cliente = api
    run = corrida(conn, platform="meli", finished_at=HACE_2H)
    lid = cuenta(conn, external_id="MLM1", sku="SKU-1", observada_en=HACE_1H, moneda="USD")
    promo(
        conn,
        run_id=run,
        promo_ref=PROMO_DEAL["id"],
        tipo="DEAL",
        externo="MLM1",
        listing_id=lid,
        observed_at=HACE_2H,
    )
    datos = carga_promociones(conn, "meli", ahora=AHORA)
    assert [grupo["promo_ref"] for grupo in datos["invitaciones"]] == [PROMO_DEAL["id"]]
    fila = datos["invitaciones"][0]["ofertas"][0]
    assert fila["evaluacion_sugerido"] is None
    assert fila["evaluacion_minimo"] is None
    respuesta = cliente.get("/promociones")
    assert respuesta.status_code == 200
    assert "Sin precio para calcular esta opción." in respuesta.text
    assert f'data-promocion="{PROMO_DEAL["id"]}"' in respuesta.text
