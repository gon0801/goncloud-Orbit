"""PROMOCIONES 01 P4: ingesta de Amazon por `ingesta_promos(conn, "amazon_mx")`.

El transporte falso arma las tres lecturas con la forma real de la Promotions
API v2025-12-01: `searchPromotions` devuelve `{totalResults, promotions}`,
`getPromotion` devuelve la promocion y `getSelection` devuelve
`{selection: {selectionDetails: {items}}}`.

Cubre la matriz de fallos de la seccion 10 del diseno: 0 resultados (tambien con
listas nulas), 403 con «falta rol», 5xx reintentado, Listings de mas de 36 h,
una promocion RUNNING sin cambios al dia siguiente, la proyeccion de ventanas
`vigente_o_futuro` y una ventana futura como pendiente.
"""

from __future__ import annotations

import datetime as dt
import itertools
import os
import socket
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import httpx
import psycopg
import pytest
from psycopg.types.json import Json
from test_schema import _postgres_obligatorio_ausente

from app.promos.amazon import ingesta_promos
from app.spapi.client import SpapiClient

RAIZ = Path(__file__).resolve().parents[1]

ORDEN = (
    "0001_initial.sql",
    "0028_estimacion_venta.sql",
    "0033_ingest_run_llamadas.sql",
    "0035_spapi_listings_inventario.sql",
    "0036_ingest_run_platform.sql",
    "0039_precio.sql",
    "0047_familias.sql",
    "0053_precio02_canal_meli.sql",
    "0054_precio02_base.sql",
    "0108_promociones01_lista.sql",
)

AHORA = dt.datetime(2026, 12, 4, 6, 5, 0, tzinfo=dt.UTC)
CRED = {"lwa_app_id": "app", "lwa_client_secret": "secreto", "refresh_token": "refresh"}
TOKEN = "token-de-prueba"

_skip_sin_pg = pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)

_CONTADOR = itertools.count()


def _dsn_base() -> str:
    return os.environ.get("ORBIT_TEST_DSN", "postgresql://orbit:orbit@localhost:5432/postgres")


def _dsn_de_db(dsn_base: str, db: str) -> str:
    partes = urlsplit(dsn_base)
    return urlunsplit((partes.scheme, partes.netloc, "/" + db, partes.query, partes.fragment))


def _sql(nombre: str) -> str:
    return (RAIZ / "migrations" / nombre).read_text(encoding="utf-8")


@contextmanager
def _db():
    from psycopg import sql as pgsql

    dsn = _dsn_base()
    db = f"promos01p4a_{socket.gethostname().lower()}_{os.getpid()}_{next(_CONTADOR)}"
    admin = psycopg.connect(dsn, autocommit=True)
    conn = None
    try:
        admin.execute(pgsql.SQL("CREATE DATABASE {}").format(pgsql.Identifier(db)))
        conn = psycopg.connect(_dsn_de_db(dsn, db), autocommit=True)
        conn.execute("SET TIME ZONE 'UTC'")
        for nombre in ORDEN:
            conn.execute(_sql(nombre))
        conn.execute(_sql("0109_promociones01.sql"))
        # P7: la ingesta cierra las acciones del precio rebajado al sellar.
        conn.execute(_sql("0110_promociones01_acciones.sql"))
        yield conn
    finally:
        if conn is not None:
            conn.close()
        admin.execute(
            pgsql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(pgsql.Identifier(db))
        )
        admin.close()


def _listing(conn, *, platform: str = "amazon_mx", sku: str = "SKU-1", asin: str = "B000000001"):
    product_id = conn.execute(
        "INSERT INTO product (odoo_sku, name) VALUES (%s, %s) RETURNING id",
        (f"ODOO-{sku}", "Producto de prueba"),
    ).fetchone()[0]
    return conn.execute(
        "INSERT INTO listing (product_id, platform, external_id, seller_sku)"
        " VALUES (%s, %s, %s, %s) RETURNING id",
        (product_id, platform, asin, sku),
    ).fetchone()[0]


def _observacion(
    conn,
    *,
    platform: str = "amazon_mx",
    sku: str = "SKU-1",
    asin: str = "B000000001",
    observed_at: dt.datetime = AHORA,
    our_price: Decimal | None = None,
    currency: str | None = None,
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
            observed_at,
            None,
            our_price,
            currency,
            Json(descuentos) if descuentos is not None else None,
            estado,
        ),
    )


# --- Transporte falso de la Promotions API -----------------------------------


def _token_ok(_request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json={"access_token": TOKEN, "expires_in": 3600})


def _respuesta(valor: object) -> httpx.Response:
    if isinstance(valor, httpx.Response):
        return valor
    return httpx.Response(200, json=valor)


class SpapiFalso:
    """Transporte de las tres lecturas con inyeccion de fallos 5xx."""

    def __init__(
        self,
        *,
        abiertas: object | None = None,
        cerradas: object | None = None,
        detalles: dict[str, object] | None = None,
        selecciones: dict[str, object] | None = None,
        fallos_5xx: int = 0,
    ) -> None:
        self.abiertas = abiertas if abiertas is not None else {"totalResults": 0, "promotions": []}
        self.cerradas = cerradas if cerradas is not None else {"totalResults": 0, "promotions": []}
        self.detalles = detalles or {}
        self.selecciones = selecciones or {}
        self.fallos_5xx = fallos_5xx
        self.busquedas: list[dict] = []
        self.llamadas: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.amazon.com":
            return _token_ok(request)
        path = request.url.path
        self.llamadas.append(path)
        if path == "/promotions/2025-12-01/promotions":
            self.busquedas.append(dict(request.url.params))
            if self.fallos_5xx > 0:
                self.fallos_5xx -= 1
                return httpx.Response(500, json={"errors": []})
            estados = request.url.params.get("statuses", "")
            if estados.startswith("PROCESSING"):
                return _respuesta(self.abiertas)
            return _respuesta(self.cerradas)
        if "/selections/" in path:
            seleccion = path.rsplit("/", 1)[-1]
            valor = self.selecciones.get(seleccion)
            if valor is None:
                return httpx.Response(404, json={"errors": []})
            return _respuesta(valor)
        if path.startswith("/promotions/2025-12-01/promotions/"):
            promo = path.rsplit("/", 1)[-1]
            valor = self.detalles.get(promo)
            if valor is None:
                return httpx.Response(404, json={"errors": []})
            return _respuesta(valor)
        return httpx.Response(404, json={"errors": []})


def _cliente(fake: SpapiFalso) -> SpapiClient:
    return SpapiClient(
        credentials=CRED,
        transport=httpx.MockTransport(fake),
        sleep=lambda _segundos: None,
        clock=lambda: 1000.0,
    )


def _corre(conn, fake: SpapiFalso, *, ahora: dt.datetime = AHORA, plataforma: str = "amazon_mx"):
    return ingesta_promos(
        conn,
        plataforma,
        cliente=_cliente(fake),
        dormir=lambda _segundos: None,
        reloj=lambda: 1000.0,
        ahora=ahora,
    )


def _filas(conn, run_id: int | None = None):
    sql = (
        "SELECT fuente, promo_ref, clave_oferta, externo, estado, precio_lista,"
        " precio_promo, moneda, tipo, listing_id"
        " FROM promo_observacion"
    )
    if run_id is None:
        return conn.execute(sql + " ORDER BY id").fetchall()
    return conn.execute(sql + " WHERE ingest_run_id = %s ORDER BY id", (run_id,)).fetchall()


def _corrida(conn, run_id: int) -> tuple:
    return conn.execute(
        "SELECT ok, rows_written, rows_skipped, skip_reason, llamadas FROM ingest_run"
        " WHERE id = %s",
        (run_id,),
    ).fetchone()


def _vista(conn):
    return conn.execute(
        "SELECT fuente, promo_ref, clave_oferta, externo, estado, precio_lista,"
        " precio_promo, moneda, tipo, listing_id"
        " FROM v_promo_vigente ORDER BY id"
    ).fetchall()


# --- Escenarios --------------------------------------------------------------


@_skip_sin_pg
def test_cero_resultados_es_ok():
    with _db() as conn:
        _observacion(conn)
        fake = SpapiFalso()
        resultado = _corre(conn, fake)
        assert resultado.ok is True
        assert resultado.escritos == 0
        assert _filas(conn) == []
        assert _corrida(conn, resultado.run_id)[0] is True
        # Dos llamadas: estados abiertos (sin fecha) y cerrados (con fecha).
        assert len(fake.busquedas) == 2
        abierta, cerrada = fake.busquedas
        assert abierta["statuses"] == "PROCESSING,UPCOMING,RUNNING,CANCELLING"
        assert "updateDateAfter" not in abierta
        assert cerrada["statuses"] == "EXPIRED,CANCELLED,FAILED"


@_skip_sin_pg
def test_promotions_null_con_total_cero_es_lista_vacia():
    with _db() as conn:
        _observacion(conn)
        fake = SpapiFalso(
            abiertas={"totalResults": 0, "promotions": None},
            cerradas={"totalResults": 0, "promotions": None},
        )
        resultado = _corre(conn, fake)
        assert resultado.ok is True, resultado.skip_reason
        assert resultado.escritos == 0
        assert _filas(conn) == []


@_skip_sin_pg
def test_un_403_es_fatal_con_motivo_falta_rol():
    with _db() as conn:
        _observacion(conn)
        fake = SpapiFalso(abiertas=httpx.Response(403, json={"errors": []}))
        resultado = _corre(conn, fake)
        assert resultado.ok is False
        assert "falta rol" in resultado.skip_reason
        assert _filas(conn) == []
        ok, escritas, _omitidas, motivo, _llamadas = _corrida(conn, resultado.run_id)
        assert ok is False
        assert escritas == 0
        assert "falta rol" in motivo


@_skip_sin_pg
def test_5xx_dos_veces_y_luego_200_es_ok():
    with _db() as conn:
        _observacion(conn)
        fake = SpapiFalso(fallos_5xx=2)
        resultado = _corre(conn, fake)
        assert resultado.ok is True, resultado.skip_reason
        # 3 intentos de la lectura abierta + 1 de la cerrada.
        assert resultado.llamadas == 4
        assert len(fake.busquedas) == 4
        assert _filas(conn) == []


@_skip_sin_pg
def test_listings_de_mas_de_36_horas_es_ok_false_sin_red():
    with _db() as conn:
        _observacion(conn, observed_at=AHORA - dt.timedelta(hours=37))
        fake = SpapiFalso()
        resultado = _corre(conn, fake)
        assert resultado.ok is False
        assert "Listings" in resultado.skip_reason
        assert fake.llamadas == []
        assert _filas(conn) == []
        assert _corrida(conn, resultado.run_id)[0] is False


@_skip_sin_pg
def test_listings_justo_en_36_horas_sigue_siendo_ok():
    with _db() as conn:
        _observacion(conn, observed_at=AHORA - dt.timedelta(hours=36))
        fake = SpapiFalso()
        resultado = _corre(conn, fake)
        assert resultado.ok is True, resultado.skip_reason


def _promocion_running() -> tuple[dict, dict, dict]:
    promo = {
        "promotionId": "a1b2c3d4-e5f6-7890-abcd-ef1234567890",
        "trackingId": "v2024-a1b2c3d4-e5f6-7890-abcd-ef1234567890",
        "marketplaceId": "A1AM78C64UM0Y8",
        "status": "RUNNING",
        "promotionType": "DEAL",
        "promotionTitle": "Oferta de prueba",
        "createdDate": "2026-12-01T00:00:00-07:00",
        "lastUpdatedDate": "2026-12-01T00:00:00-07:00",
        "schedule": {
            "startDate": "2026-12-01T00:00:00-07:00",
            "endDate": "2027-01-31T23:59:59-07:00",
        },
        "selection": {
            "selectionId": "b1b2c3d4-e5f6-7890-abcd-ef1234567890",
            "revisionId": 1,
            "type": "ITEMS",
        },
    }
    detalle = {
        **promo,
        "selection": {
            **promo["selection"],
            "selectionDetails": {
                "items": [
                    {
                        "sku": "SKU-1",
                        "asin": "B000000001",
                        "benefit": {
                            "type": "FIXED_PRICE",
                            "price": {"amount": 90, "currencyCode": "MXN"},
                        },
                    }
                ]
            },
        },
    }
    seleccion = {
        "selection": {
            "selectionId": promo["selection"]["selectionId"],
            "revisionId": 1,
            "type": "ITEMS",
            "selectionDetails": {
                "items": [
                    {
                        "sku": "SKU-1",
                        "asin": "B000000001",
                        "benefit": {
                            "type": "FIXED_PRICE",
                            "price": {"amount": 90, "currencyCode": "MXN"},
                        },
                    }
                ]
            },
        }
    }
    return promo, detalle, seleccion


@_skip_sin_pg
def test_una_promocion_running_sin_cambios_sigue_apareciendo_al_dia_siguiente():
    promo, detalle, seleccion = _promocion_running()
    with _db() as conn:
        _listing(conn)
        _observacion(conn, observed_at=AHORA)
        fake = SpapiFalso(
            abiertas={"totalResults": 1, "promotions": [promo]},
            detalles={promo["promotionId"]: detalle},
            selecciones={promo["selection"]["selectionId"]: seleccion},
        )
        primera = _corre(conn, fake, ahora=AHORA)
        assert primera.ok is True, primera.skip_reason
        manana = AHORA + dt.timedelta(days=1)
        _observacion(conn, observed_at=manana)
        segunda = _corre(conn, fake, ahora=manana)
        assert segunda.ok is True, segunda.skip_reason

        filas = [fila for fila in _filas(conn) if fila[1] == promo["promotionId"]]
        assert len(filas) == 2, "append-only: una fila por corrida ok"
        assert {fila[4] for fila in filas} == {"activa"}
        assert {fila[0] for fila in filas} == {"amazon_promociones"}
        # La lectura abierta nunca lleva updateDateAfter: por eso RUNNING sigue
        # apareciendo aunque no haya cambiado.
        abiertas = [b for b in fake.busquedas if b["statuses"].startswith("PROCESSING")]
        assert len(abiertas) == 2
        assert all("updateDateAfter" not in busqueda for busqueda in abiertas)
        # La vista vigente toma solo la ultima corrida ok.
        vista = [fila for fila in _vista(conn) if fila[1] == promo["promotionId"]]
        assert len(vista) == 1
        assert vista[0][4] == "activa"


@_skip_sin_pg
def test_una_promocion_sin_articulos_queda_a_nivel_promocion():
    promo, _detalle, _seleccion = _promocion_running()
    promo = {**promo, "selection": {"type": "CATALOG"}}
    detalle = {
        **promo,
        "promotionType": "BASKET_BUILDING",
        "selection": {"type": "CATALOG"},
    }
    with _db() as conn:
        _observacion(conn)
        fake = SpapiFalso(
            abiertas={"totalResults": 1, "promotions": [promo]},
            detalles={promo["promotionId"]: detalle},
        )
        resultado = _corre(conn, fake)
        assert resultado.ok is True, resultado.skip_reason
        filas = _filas(conn)
        assert len(filas) == 1
        assert filas[0][1] == promo["promotionId"]
        assert filas[0][3] == promo["promotionId"]
        assert filas[0][9] is None


@_skip_sin_pg
def test_proyecta_la_ventana_vigente_de_listings():
    ventana = {
        "start_at": "2026-12-01T00:00:00+00:00",
        "end_at": "2026-12-31T00:00:00+00:00",
        "value_with_tax": "80.0000",
        "currency": "MXN",
    }
    with _db() as conn:
        listing_id = _listing(conn)
        _observacion(
            conn,
            our_price=Decimal("100.00"),
            currency="MXN",
            descuentos=[ventana],
            estado="vigente_o_futuro",
        )
        fake = SpapiFalso()
        resultado = _corre(conn, fake)
        assert resultado.ok is True, resultado.skip_reason
        filas = _filas(conn)
        assert len(filas) == 1
        fuente, promo_ref, clave, externo, estado, lista, promo, moneda, tipo, lid = filas[0]
        assert fuente == "amazon_listings"
        assert promo_ref == "PRICE_DISCOUNT"
        assert clave == ventana["start_at"]
        assert externo == "SKU-1"
        assert estado == "activa"
        assert lista == Decimal("100.0000")
        assert promo == Decimal("80.0000")
        assert moneda == "MXN"
        assert tipo == "PRICE_DISCOUNT"
        assert lid == listing_id
        assert len(_vista(conn)) == 1


@_skip_sin_pg
def test_un_sku_con_ultima_lectura_de_mas_de_36_horas_no_proyecta_su_ventana():
    ventana = {
        "start_at": "2026-12-01T00:00:00+00:00",
        "end_at": "2026-12-31T00:00:00+00:00",
        "value_with_tax": "80.0000",
        "currency": "MXN",
    }
    with _db() as conn:
        _listing(conn, sku="SKU-FRESCO", asin="B000000001")
        _listing(conn, sku="SKU-VIEJO", asin="B000000002")
        _observacion(
            conn,
            sku="SKU-FRESCO",
            asin="B000000001",
            observed_at=AHORA,
            our_price=Decimal("100.00"),
            currency="MXN",
            descuentos=[ventana],
            estado="vigente_o_futuro",
        )
        _observacion(
            conn,
            sku="SKU-VIEJO",
            asin="B000000002",
            observed_at=AHORA - dt.timedelta(hours=37),
            our_price=Decimal("200.00"),
            currency="MXN",
            descuentos=[ventana],
            estado="vigente_o_futuro",
        )
        resultado = _corre(conn, SpapiFalso())
        assert resultado.ok is True, resultado.skip_reason
        filas = _filas(conn)
        assert {fila[3] for fila in filas} == {"SKU-FRESCO"}
        assert all(fila[0] == "amazon_listings" for fila in filas)


@_skip_sin_pg
def test_una_ventana_futura_queda_pendiente():
    ventana = {
        "start_at": "2026-12-10T00:00:00+00:00",
        "end_at": "2026-12-20T00:00:00+00:00",
        "value_with_tax": "75.0000",
        "currency": "MXN",
    }
    with _db() as conn:
        _listing(conn)
        _observacion(
            conn,
            our_price=Decimal("100.00"),
            currency="MXN",
            descuentos=[ventana],
            estado="vigente_o_futuro",
        )
        resultado = _corre(conn, SpapiFalso())
        assert resultado.ok is True, resultado.skip_reason
        fila = _filas(conn)[0]
        assert fila[4] == "pendiente"
        assert fila[6] == Decimal("75.0000")


@_skip_sin_pg
def test_ventana_vencida_entre_la_lectura_y_la_corrida_no_se_proyecta():
    ventana = {
        "start_at": "2026-11-01T00:00:00+00:00",
        "end_at": "2026-12-03T00:00:00+00:00",
        "value_with_tax": "75.0000",
        "currency": "MXN",
    }
    with _db() as conn:
        _observacion(
            conn,
            our_price=Decimal("100.00"),
            currency="MXN",
            descuentos=[ventana],
            estado="vigente_o_futuro",
        )
        resultado = _corre(conn, SpapiFalso())
        assert resultado.ok is True, resultado.skip_reason
        assert _filas(conn) == []
        assert resultado.omitidos == 1
        assert "ventana_vencida" in resultado.skip_reason


@_skip_sin_pg
def test_un_contrato_roto_en_promotions_es_fatal():
    with _db() as conn:
        _observacion(conn)
        fake = SpapiFalso(abiertas={"totalResults": 1, "promotions": {"no": "es lista"}})
        resultado = _corre(conn, fake)
        assert resultado.ok is False
        assert "promotions" in resultado.skip_reason
        assert _filas(conn) == []


def test_amazon_usa_la_moneda_de_la_fuente_unica():
    from app.promos.modelo import moneda_de

    assert moneda_de("amazon_mx") == "MXN"
    assert moneda_de("amazon_us") == "USD"
