"""PROMOCIONES 02 PR B: el motor de precios ve las promociones de Mercado Libre.

Pruebas por la entrada real de cada flujo, contra `master` (44cb3d5b) fallan y
con el cambio pasan:

- `MercadoMeli.estado_vivo` (B1): un DEAL `started` que `GET /items` no refleja
  en `original_price` frena; `pending` tambien; `status` nulo o desconocido
  frena (vocabulario cerrado); 404 = sin ofertas; lista vacia = sin promocion;
  respuesta que no es lista o 400 -> `PrecioVivoAusente`. Con
  `original_price` presente no se lee la lista de ofertas. Solo exige lector.
- `app.precio.cambios.aplicar` (B1): con un DEAL vivo queda
  `saltado("en_promocion")`, sin fila y sin escritura.
- `MercadoMeli.insumos` (B2): una oferta vigente en la ultima corrida `ok` de
  `promos_meli` del dia frena aunque `precio_original_estado` no lo diga; un
  relampago terminado (las dos filas, `por_promocion` con `fin` y
  `por_publicacion` con `fin = NULL`) no frena los repasos; sin corrida `ok`
  del dia decide como hoy.
- `MercadoMeli.observado` (B3): con `precio_original_estado = 'ilegible'`
  devuelve `None` y `cerrar_por_observacion` deja el cambio intacto, sin
  evaluar `confirmado`, `no_confirmado` ni `sin_efecto`.
"""

from __future__ import annotations

import itertools
import os
import socket
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import httpx
import psycopg
import pytest
from psycopg.types.json import Json
from test_schema import _postgres_obligatorio_ausente

from app.meli.client import ClienteMeli, MeliCredentials
from app.meli.precio_mercado import MercadoMeli
from app.precio.cambios import aplicar, cerrar_por_observacion
from app.precio.config import leer_config
from app.precio.puerto import (
    Importe,
    MetaGoal,
    Miembro,
    PrecioVivoAusente,
    UnidadPrecio,
)

RAIZ = Path(__file__).resolve().parents[1]

_skip_sin_pg = pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)

ITEM = "MLM1890586139"

# Estados y fechas deterministas del carril M.3 (`test_precio02_mercado_meli`).
NOW = datetime(2026, 9, 8, 12, 0, 0, tzinfo=UTC)
HOY = date(2026, 9, 8)

_CONTADOR = itertools.count()


# ---------------------------------------------------------------------------
# DB: la cadena de MercadoMeli + promo_observacion (0109)
# ---------------------------------------------------------------------------


def _dsn_base() -> str:
    return os.environ.get("ORBIT_TEST_DSN", "postgresql://orbit:orbit@localhost:5432/postgres")


def _dsn_de_db(dsn_base: str, db: str) -> str:
    partes = urlsplit(dsn_base)
    return urlunsplit((partes.scheme, partes.netloc, "/" + db, partes.query, partes.fragment))


@contextmanager
def _db_motor():
    """DB temporal con la cadena de MercadoMeli + `promo_observacion` (0109)."""
    from psycopg import sql as pgsql
    from test_precio02_mercado_meli import ORDEN_M4

    orden = (*ORDEN_M4, "0109_promociones01.sql")
    dsn = _dsn_base()
    db = f"promo02b_{socket.gethostname().lower()}_{os.getpid()}_{next(_CONTADOR)}"
    admin = psycopg.connect(dsn, autocommit=True)
    conn = None
    try:
        admin.execute(pgsql.SQL("CREATE DATABASE {}").format(pgsql.Identifier(db)))
        conn = psycopg.connect(_dsn_de_db(dsn, db), autocommit=True)
        conn.execute("SET TIME ZONE 'UTC'")
        for nombre in orden:
            conn.execute((RAIZ / "migrations" / nombre).read_text(encoding="utf-8"))
        yield conn
    finally:
        if conn is not None:
            conn.close()
        admin.execute(
            pgsql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(pgsql.Identifier(db))
        )
        admin.close()


def _m3():
    import test_precio02_escenario_meli as m3

    return m3


def _configuracion(conn) -> None:
    from test_precio_corrida import SETTINGS, _config

    _config(conn, SETTINGS)


def _unidad(lid, ancla, miembros, externo) -> UnidadPrecio:
    return UnidadPrecio(
        listing_id=lid,
        plataforma="meli",
        externo=externo,
        canal=None,
        producto_ancla=ancla,
        miembros=tuple(miembros),
    )


def _meta(lid) -> dict:
    return {
        lid: MetaGoal(
            goal=Decimal("0.30"), mode="shadow", goal_vigente_desde=HOY - timedelta(days=30)
        )
    }


def _run_promos(conn, *, ok=True, finished_at=NOW - timedelta(minutes=1)) -> int:
    return conn.execute(
        "INSERT INTO ingest_run (source, started_at, finished_at, rows_written,"
        " rows_skipped, ok) VALUES ('promos_meli', %s, %s, 1, 0, %s) RETURNING id",
        (finished_at - timedelta(minutes=1), finished_at, ok),
    ).fetchone()[0]


def _oferta_observada(
    conn,
    run_id,
    externo,
    *,
    fuente="por_publicacion",
    promo_ref="P-MLMB2",
    clave_oferta="",
    estado="activa",
    fin=None,
    tipo="DEAL",
) -> None:
    conn.execute(
        "INSERT INTO promo_observacion"
        " (ingest_run_id, platform, fuente, promo_ref, clave_oferta, tipo,"
        "  es_invitacion, externo, estado, moneda, paga, fin, crudo, observed_at)"
        " VALUES (%s, 'meli', %s, %s, %s, %s, false, %s, %s, 'MXN', 'desconocido', %s,"
        " %s::jsonb, %s)",
        (run_id, fuente, promo_ref, clave_oferta, tipo, externo, estado, fin, Json({}), NOW),
    )


# ---------------------------------------------------------------------------
# B1: estado_vivo con lector unico
# ---------------------------------------------------------------------------


def _lector(handler) -> ClienteMeli:
    return ClienteMeli(
        MeliCredentials(access_token="tok-b"),
        transport=httpx.MockTransport(handler),
        backoff_base=0.0,
        plazo_s=600,
    )


def _mercado(handler) -> MercadoMeli:
    # Vitrina de solo lectura: solo lector, sin escritor ni fees.
    return MercadoMeli("meli", lector=_lector(handler))


def _unidad_pura(externo=ITEM) -> UnidadPrecio:
    return _unidad(1, 2, [Miembro(2, "SKU-B", None)], externo)


def _handler_item(
    item,
    *,
    original_price=None,
    ofertas=None,
    promo_status=200,
    promo_payload=None,
    toca_promos=None,
):
    """GET /items/{item} + GET /seller-promotions/items/{item} para el vivo."""

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == f"/items/{item}":
            cuerpo = {"id": item, "price": 1189.0, "currency_id": "MXN"}
            if original_price is not None:
                cuerpo["original_price"] = original_price
            return httpx.Response(200, json=cuerpo)
        if path == f"/seller-promotions/items/{item}":
            if toca_promos is not None:
                toca_promos.append(path)
            if promo_status != 200:
                return httpx.Response(promo_status, json={"message": "no"})
            payload = promo_payload if promo_payload is not None else ofertas
            return httpx.Response(200, json=payload if payload is not None else [])
        raise AssertionError(f"ruta inesperada: {path}")

    return handler


def test_estado_vivo_meli_deal_started_es_promocion():
    mercado = _mercado(_handler_item(ITEM, ofertas=[{"status": "started"}]))
    assert mercado.estado_vivo(_unidad_pura()).en_promocion is True
    mercado.cerrar()


def test_estado_vivo_meli_pending_es_promocion():
    mercado = _mercado(_handler_item(ITEM, ofertas=[{"status": "pending"}]))
    assert mercado.estado_vivo(_unidad_pura()).en_promocion is True
    mercado.cerrar()


def test_estado_vivo_meli_status_desconocido_frena():
    for status in ("nuevo_estado", None):
        mercado = _mercado(_handler_item(ITEM, ofertas=[{"status": status}]))
        assert mercado.estado_vivo(_unidad_pura()).en_promocion is True
        mercado.cerrar()


def test_estado_vivo_meli_404_sin_ofertas():
    mercado = _mercado(_handler_item(ITEM, promo_status=404))
    assert mercado.estado_vivo(_unidad_pura()).en_promocion is False
    mercado.cerrar()


def test_estado_vivo_meli_lista_vacia_no_es_promocion():
    mercado = _mercado(_handler_item(ITEM, ofertas=[]))
    assert mercado.estado_vivo(_unidad_pura()).en_promocion is False
    mercado.cerrar()


def test_estado_vivo_meli_respuesta_ilegible_frena():
    # Objeto donde va una lista: contrato roto.
    mercado = _mercado(_handler_item(ITEM, promo_payload={"status": "started"}))
    with pytest.raises(PrecioVivoAusente):
        mercado.estado_vivo(_unidad_pura())
    mercado.cerrar()
    # 400: no elegible para promociones se trata en cerrado en la corrida.
    mercado400 = _mercado(_handler_item(ITEM, promo_status=400))
    with pytest.raises(PrecioVivoAusente):
        mercado400.estado_vivo(_unidad_pura())
    mercado400.cerrar()


def test_estado_vivo_meli_con_original_no_lee_promociones():
    tocado: list = []
    mercado = _mercado(
        _handler_item(
            ITEM, original_price=1499.0, ofertas=[{"status": "started"}], toca_promos=tocado
        )
    )
    estado = mercado.estado_vivo(_unidad_pura())
    assert estado.en_promocion is True
    assert estado.precio_lista == Importe(Decimal("1499.0"), "MXN")
    assert tocado == []  # no se llama get_lista si ya hay original_price
    mercado.cerrar()


# ---------------------------------------------------------------------------
# B1: aplicar con un DEAL vivo entra por cambios.aplicar
# ---------------------------------------------------------------------------


def _semilla_aplicar_meli(conn, *, item="MLM9000000001", sku="SKU-B-AP") -> int:
    from test_precio_write import _decision, _goal_live

    prod = conn.execute(
        "INSERT INTO product (odoo_sku, name) VALUES (%s, 'p') RETURNING id", (f"PR-{sku}",)
    ).fetchone()[0]
    lid = conn.execute(
        "INSERT INTO listing (product_id, platform, external_id, seller_sku)"
        " VALUES (%s, 'meli', %s, %s) RETURNING id",
        (prod, item, sku),
    ).fetchone()[0]
    conn.execute(
        "INSERT INTO listing_miembro"
        " (listing_id, platform, variante_ext, seller_sku, product_id, activo, visto_at)"
        " VALUES (%s, 'meli', 'v1', %s, %s, true, now())",
        (lid, sku, prod),
    )
    _goal_live(conn, lid, platform="meli")
    return _decision(conn, lid, platform="meli")


@_skip_sin_pg
def test_aplicar_meli_con_deal_vivo_salta():
    from test_precio_write import _db59, rol

    with _db59() as conn:
        dec = _semilla_aplicar_meli(conn)
        mercado = _mercado(_handler_item("MLM9000000001", ofertas=[{"status": "started"}]))
        with rol(conn):
            res = aplicar(conn, mercado, dec, ahora=datetime(2026, 9, 18, 13, tzinfo=UTC))
        assert res.estado == "saltado"
        assert res.motivo == "en_promocion"
        assert res.id_cambio is None
        assert conn.execute("SELECT count(*) FROM precio_cambio").fetchone()[0] == 0
        mercado.cerrar()


# ---------------------------------------------------------------------------
# B2: insumos lee promo_observacion de la corrida ok del dia
# ---------------------------------------------------------------------------


def _publicacion_en_promo(conn, *, item, sku, estado="active") -> tuple[int, int]:
    m3 = _m3()
    pid = m3._producto(conn, sku)
    lid = m3._publicacion(conn, item, [(sku, pid)], observado=NOW, estado=estado)
    return lid, pid


@_skip_sin_pg
def test_insumos_meli_promo_activa_no_evalua():
    with _db_motor() as conn:
        lid, pid = _publicacion_en_promo(conn, item="MLM-P2B-1", sku="SKU-P2B-1")
        _configuracion(conn)
        run = _run_promos(conn)
        _oferta_observada(conn, run, "MLM-P2B-1", estado="activa", fin=None)
        unidad = _unidad(lid, pid, [Miembro(pid, "SKU-P2B-1", "v1")], "MLM-P2B-1")
        lecturas = MercadoMeli("meli").insumos(
            conn,
            (unidad,),
            hoy=HOY,
            ahora=NOW,
            config=leer_config(_settings()),
            metas=_meta(lid),
        )
        lectura = lecturas[lid]
        assert lectura.en_promocion is True
        assert lectura.motivo == "en_promocion"


@_skip_sin_pg
def test_insumos_meli_relampago_terminado_no_frena():
    with _db_motor() as conn:
        lid_terminado, pid_t = _publicacion_en_promo(conn, item="MLM-P2B-2", sku="SKU-P2B-2")
        lid_vivo, pid_v = _publicacion_en_promo(conn, item="MLM-P2B-2V", sku="SKU-P2B-2V")
        _configuracion(conn)
        run = _run_promos(conn)
        # Control: una oferta que sigue viva (`fin` futuro) frena.
        _oferta_observada(
            conn,
            run,
            "MLM-P2B-2V",
            fuente="por_promocion",
            promo_ref="P-VIVA",
            clave_oferta="ref-v",
            estado="activa",
            fin=NOW + timedelta(hours=1),
        )
        # Relampago terminado: las DOS filas de la misma oferta, como meli.py.
        # `por_promocion` trae el `fin` de la ventana; `por_publicacion` trae
        # `fin = NULL`. Al agrupar por oferta, `max(fin)` es el pasado y no frena.
        _oferta_observada(
            conn,
            run,
            "MLM-P2B-2",
            fuente="por_promocion",
            promo_ref="P-MLMB2",
            clave_oferta="ref-1",
            estado="activa",
            fin=NOW - timedelta(hours=1),
        )
        _oferta_observada(
            conn,
            run,
            "MLM-P2B-2",
            fuente="por_publicacion",
            promo_ref="P-MLMB2",
            clave_oferta="ref-1",
            estado="activa",
            fin=None,
        )
        unidades = (
            _unidad(lid_terminado, pid_t, [Miembro(pid_t, "SKU-P2B-2", "v1")], "MLM-P2B-2"),
            _unidad(lid_vivo, pid_v, [Miembro(pid_v, "SKU-P2B-2V", "v1")], "MLM-P2B-2V"),
        )
        lecturas = MercadoMeli("meli").insumos(
            conn,
            unidades,
            hoy=HOY,
            ahora=NOW,
            config=leer_config(_settings()),
            metas={**_meta(lid_terminado), **_meta(lid_vivo)},
        )
        assert lecturas[lid_vivo].en_promocion is True  # control: la corrida ok se lee
        assert lecturas[lid_terminado].en_promocion is False
        assert lecturas[lid_terminado].motivo != "en_promocion"


@_skip_sin_pg
def test_insumos_meli_sin_corrida_promos_decide_como_hoy():
    with _db_motor() as conn:
        lid, pid = _publicacion_en_promo(conn, item="MLM-P2B-3", sku="SKU-P2B-3")
        _configuracion(conn)
        # Hay una oferta activa, pero la corrida de promos del dia no es ok:
        # B2 no inventa nada; B1 frena en vivo.
        run = _run_promos(conn, ok=False)
        _oferta_observada(conn, run, "MLM-P2B-3", estado="activa", fin=None)
        unidad = _unidad(lid, pid, [Miembro(pid, "SKU-P2B-3", "v1")], "MLM-P2B-3")
        lecturas = MercadoMeli("meli").insumos(
            conn,
            (unidad,),
            hoy=HOY,
            ahora=NOW,
            config=leer_config(_settings()),
            metas=_meta(lid),
        )
        assert lecturas[lid].en_promocion is False
        assert lecturas[lid].motivo != "en_promocion"


def _settings():
    from test_precio_corrida import SETTINGS

    return SETTINGS


# ---------------------------------------------------------------------------
# B3: cierre con precio_original_estado ilegible queda intacto
# ---------------------------------------------------------------------------


def _semilla_cambio_meli(conn, *, item, sku, estado="enviado") -> tuple[int, int]:
    from test_precio_write import ANTES, _decision, _goal_live, _sellar_enviado_sql, rol

    prod = conn.execute(
        "INSERT INTO product (odoo_sku, name) VALUES (%s, 'p') RETURNING id", (f"PR-{sku}",)
    ).fetchone()[0]
    lid = conn.execute(
        "INSERT INTO listing (product_id, platform, external_id, seller_sku)"
        " VALUES (%s, 'meli', %s, %s) RETURNING id",
        (prod, item, sku),
    ).fetchone()[0]
    conn.execute(
        "INSERT INTO listing_miembro"
        " (listing_id, platform, variante_ext, seller_sku, product_id, activo, visto_at)"
        " VALUES (%s, 'meli', 'v1', %s, %s, true, now())",
        (lid, sku, prod),
    )
    _goal_live(conn, lid, platform="meli")
    dec = _decision(conn, lid, platform="meli")
    cid = conn.execute(
        "INSERT INTO precio_cambio (decision_id, listing_id, platform, precio_antes,"
        " precio_antes_currency, precio_despues, precio_despues_currency, aplicado,"
        " estado, enviado_at)"
        " VALUES (%s, %s, 'meli', 100.00, 'MXN', 110.00, 'MXN', true, 'pendiente', %s)"
        " RETURNING id",
        (dec, lid, ANTES),
    ).fetchone()[0]
    if estado == "enviado":
        _sellar_enviado_sql(conn, cid)
    else:
        with rol(conn):
            conn.execute(
                "UPDATE precio_cambio SET estado = 'error', error_code = 'PATCH /items x'"
                " WHERE id = %s",
                (cid,),
            )
    return lid, cid


def _observacion_ilegible(conn, *, item, precio) -> None:
    from test_precio_write import HOY_CIERRE

    conn.execute(
        "INSERT INTO meli_publicacion_observation"
        " (item_id, metric_date, observed_at, estado, precio, moneda,"
        "  precio_original_estado)"
        " VALUES (%s, %s, %s, 'active', %s, 'MXN', 'ilegible')",
        (item, HOY_CIERRE, datetime(2026, 9, 18, 12, tzinfo=UTC), precio),
    )


@_skip_sin_pg
def test_cierre_meli_ilegible_enviado_queda_intacto():
    from test_precio_write import HOY_CIERRE, _db59, rol

    with _db59() as conn:
        _, cid = _semilla_cambio_meli(conn, item="MLM-P2B-C1", sku="SKU-P2B-C1")
        _observacion_ilegible(conn, item="MLM-P2B-C1", precio="105.00")
        with rol(conn):
            cuenta = cerrar_por_observacion(conn, MercadoMeli("meli"), HOY_CIERRE)
        assert cuenta == {"confirmado": 0, "no_confirmado": 0, "sin_efecto": 0, "intactos": 1}
        fila = conn.execute(
            "SELECT estado, confirmado_por FROM precio_cambio WHERE id = %s", (cid,)
        ).fetchone()
        assert fila == ("enviado", None)


@_skip_sin_pg
def test_cierre_meli_ilegible_error_no_sin_efecto():
    from test_precio_write import HOY_CIERRE, _db59, rol

    with _db59() as conn:
        _, cid = _semilla_cambio_meli(conn, item="MLM-P2B-C2", sku="SKU-P2B-C2", estado="error")
        # El precio quedo igual al de antes: sin B3 se marcaria `sin_efecto`.
        _observacion_ilegible(conn, item="MLM-P2B-C2", precio="100.00")
        with rol(conn):
            cuenta = cerrar_por_observacion(conn, MercadoMeli("meli"), HOY_CIERRE)
        assert cuenta == {"confirmado": 0, "no_confirmado": 0, "sin_efecto": 0, "intactos": 1}
        fila = conn.execute(
            "SELECT estado, confirmado_por FROM precio_cambio WHERE id = %s", (cid,)
        ).fetchone()
        assert fila == ("error", None)
