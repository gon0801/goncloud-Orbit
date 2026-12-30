"""PROMOCIONES 02 A7: `actor` en `promo_accion` (migracion 0111) y su reversa.

La sonda de la 0111 se evalua ANTES y DESPUES de la reversa: tiene que volver
a `f`. La prueba de la reversa de la 0110 (Ola 4 #10) tambien evalua su sonda.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.api_write import _conexion_escritura
from app.main import app
from app.promos import acciones, acciones_amazon
from tests.helpers.pg import db_desde_template, pg_disponible
from tests.helpers.promos01 import corrida, promo

pytestmark = pytest.mark.skipif(not pg_disponible(), reason="sin Postgres local")

RAIZ = Path(__file__).resolve().parents[1]
MIGRACION = RAIZ / "migrations" / "0111_promociones02_actor.sql"
REVERSA = RAIZ / "migrations" / "0111_reversa_promociones02_actor.sql"
MIGRACION_0110 = RAIZ / "migrations" / "0110_promociones01_acciones.sql"
REVERSA_0110 = RAIZ / "migrations" / "0110_reversa_promociones01_acciones.sql"

AHORA = dt.datetime.now(dt.UTC).replace(microsecond=0)
PROMO = "P-ACTOR"
TOKEN = "token-promos02-a7"


@pytest.fixture
def base():
    with db_desde_template("orbit_promos02_a7", autocommit=True) as (conn, _dsn):
        yield conn


def _sonda(ruta: Path) -> str:
    for linea in ruta.read_text(encoding="utf-8").splitlines():
        if linea.startswith("-- sonda-aplicada:"):
            return linea.split(":", 1)[1].strip()
    raise AssertionError(f"{ruta.name} sin linea -- sonda-aplicada:")


def _evalua(conn, consulta: str) -> bool:
    return conn.execute(f"SELECT ({consulta})").fetchone()[0] is True


def _config(conn) -> None:
    from psycopg.types.json import Jsonb

    conn.execute(
        "INSERT INTO config_version (label, settings) VALUES ('A7 fixture', %s)",
        (Jsonb({"promos_escritura": {"meli": "live", "amazon_mx": "live"}}),),
    )


def _oferta_meli(conn, externo: str = "MLM1") -> None:
    run = corrida(conn, platform="meli", finished_at=AHORA)
    promo(
        conn,
        run_id=run,
        promo_ref=PROMO,
        tipo="DEAL",
        externo=externo,
        precio_min="50",
        precio_max="2000",
        observed_at=AHORA,
    )
    conn.execute(
        "INSERT INTO meli_publicacion_observation"
        " (item_id, metric_date, observed_at, estado, precio, moneda,"
        "  precio_original_estado)"
        " VALUES (%s, %s, %s, 'active', 1189, 'MXN', 'ninguno')"
        " ON CONFLICT (item_id, observed_at) DO NOTHING",
        (externo, AHORA.date(), AHORA),
    )


def _lista_amazon(conn, sku: str = "SKU-ACTOR") -> None:
    conn.execute(
        "INSERT INTO spapi_listing_estado_observation"
        " (seller_sku, asin, platform, status, product_type, last_updated_date,"
        "  api_version, observed_at, ingest_run_id, our_price, our_price_currency,"
        "  descuentos, descuento_estado)"
        " VALUES (%s, 'B0ACTOR', 'amazon_mx', 'BUYABLE', 'STORAGE_BOX', NULL,"
        "         '2021-08-01', %s, NULL, 1189, 'MXN', NULL, 'ninguno')",
        (sku, AHORA),
    )


def _actor(conn, accion_id: int) -> str | None:
    return conn.execute("SELECT actor FROM promo_accion WHERE id = %s", (accion_id,)).fetchone()[0]


def test_0111_sonda_aplicada_en_la_base(base):
    assert _evalua(base, _sonda(MIGRACION))


def test_0111_reversa_vuelve_la_sonda_a_f(base):
    conn = base
    assert _evalua(conn, _sonda(MIGRACION))
    conn.execute(REVERSA.read_text(encoding="utf-8"))
    assert _evalua(conn, _sonda(MIGRACION)) is False
    assert (
        conn.execute(
            "SELECT count(*) FROM information_schema.columns"
            " WHERE table_schema = 'public' AND table_name = 'promo_accion'"
            "   AND column_name = 'actor'"
        ).fetchone()[0]
        == 0
    )


def test_0111_reversa_con_actor_se_niega(base):
    conn = base
    _config(conn)
    _oferta_meli(conn)
    accion_id = acciones.crea_salir(
        conn,
        actor="dave",
        plataforma="meli",
        promo_ref=PROMO,
        clave_oferta="",
        externo="MLM1",
        ahora=AHORA,
    )
    with pytest.raises(psycopg.errors.RestrictViolation, match="reversa 0111"):
        conn.execute(REVERSA.read_text(encoding="utf-8"))
    assert _actor(conn, accion_id) == "dave"
    assert _evalua(conn, _sonda(MIGRACION)) is True


def test_0110_reversa_evalua_la_sonda(base):
    conn = base
    assert _evalua(conn, _sonda(MIGRACION_0110))
    conn.execute(REVERSA_0110.read_text(encoding="utf-8"))
    assert _evalua(conn, _sonda(MIGRACION_0110)) is False


def test_actor_se_guarda_en_los_cuatro_caminos(base):
    conn = base
    _config(conn)
    _oferta_meli(conn, "MLM1")
    _oferta_meli(conn, "MLM2")
    _lista_amazon(conn, "SKU-ACTOR")
    aceptar = acciones.crea_aceptar(
        conn,
        actor="  dave  ",
        plataforma="meli",
        promo_ref=PROMO,
        clave_oferta="",
        externo="MLM1",
        precio=Decimal("1100"),
        ahora=AHORA,
    )
    salir = acciones.crea_salir(
        conn,
        actor=" dave ",
        plataforma="meli",
        promo_ref=PROMO,
        clave_oferta="",
        externo="MLM2",
        ahora=AHORA,
    )
    amazon_aceptar = acciones_amazon.crea_aceptar_amazon(
        conn,
        actor="dave",
        plataforma="amazon_mx",
        externo="SKU-ACTOR",
        precio=Decimal("1100"),
        inicio=AHORA + dt.timedelta(days=1),
        fin=AHORA + dt.timedelta(days=2),
        ahora=AHORA,
    )
    amazon_salir = acciones_amazon.crea_salir_amazon(
        conn, actor="dave", plataforma="amazon_mx", externo="SKU-OTRO", ahora=AHORA
    )
    assert [_actor(conn, pid) for pid in (aceptar, salir, amazon_aceptar, amazon_salir)] == [
        "dave",
        "dave",
        "dave",
        "dave",
    ]


def test_actor_vacio_se_rechaza_antes_de_la_base(base):
    conn = base
    _config(conn)
    _oferta_meli(conn)
    with pytest.raises(ValueError, match="actor"):
        acciones.crea_aceptar(
            conn,
            actor="   ",
            plataforma="meli",
            promo_ref=PROMO,
            clave_oferta="",
            externo="MLM1",
            precio=Decimal("1100"),
            ahora=AHORA,
        )
    assert conn.execute("SELECT count(*) FROM promo_accion").fetchone()[0] == 0


def test_actor_no_se_reescribe(base):
    conn = base
    _config(conn)
    _oferta_meli(conn)
    accion_id = acciones.crea_salir(
        conn,
        actor="dave",
        plataforma="meli",
        promo_ref=PROMO,
        clave_oferta="",
        externo="MLM1",
        ahora=AHORA,
    )
    with pytest.raises(psycopg.errors.RestrictViolation, match="inmutables"):
        conn.execute("UPDATE promo_accion SET actor = 'otro' WHERE id = %s", (accion_id,))


def test_api_rechaza_actor_en_blanco_422(base, tmp_path, monkeypatch):
    conn = base
    _config(conn)
    _oferta_meli(conn)
    d = tmp_path / "secrets"
    d.mkdir(exist_ok=True)
    (d / "api_write_token").write_text(TOKEN, encoding="utf-8")
    (d / "meli_tokens.json").write_text('{"access_token": "tok-falso"}', encoding="utf-8")
    monkeypatch.setenv("ORBIT_SECRETS_DIR", str(d))
    app.dependency_overrides[_conexion_escritura] = lambda: conn
    try:
        respuesta = TestClient(app).post(
            "/api/promos/meli/salir",
            json={
                "promo_ref": PROMO,
                "clave_oferta": "",
                "externo": "MLM1",
                "actor": "   ",
            },
            headers={"x-orbit-token": TOKEN},
        )
    finally:
        app.dependency_overrides.pop(_conexion_escritura, None)
    assert respuesta.status_code == 422
    assert conn.execute("SELECT count(*) FROM promo_accion").fetchone()[0] == 0
