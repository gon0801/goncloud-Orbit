"""PROMOCIONES 02 A2: Mercado Libre solo DEAL, y el tipo no viaja en el cuerpo.

Entradas reales: `crea_aceptar` / `crea_salir`, `MeliPromoWriteClient.aceptar`
y `.salir`, y `POST /api/promos/meli/salir` con un `tipo` en el cuerpo que
debe ignorarse. El cuerpo que arma `promociones.js` no lleva `tipo`.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

import app.api_promos_write as api_promos_write
from app.api_write import _conexion_escritura
from app.main import app
from app.meli.client import MeliCredentials
from app.meli.promo_write_client import MeliPromoWriteClient
from app.promos import acciones
from tests.helpers.pg import db_desde_template, pg_disponible
from tests.helpers.promos01 import corrida, promo

pytestmark = pytest.mark.skipif(not pg_disponible(), reason="sin Postgres local")

AHORA = dt.datetime.now(dt.UTC).replace(microsecond=0)
PROMO = "P-TIPO"
TOKEN = "token-promos02-a2"
NO_APLICABLE = "todavía no se puede aplicar desde Orbit"


@pytest.fixture
def base():
    with db_desde_template("orbit_promos02_a2", autocommit=True) as (conn, _dsn):
        yield conn


def _config(conn, modo: str = "live") -> None:
    from psycopg.types.json import Jsonb

    conn.execute(
        "INSERT INTO config_version (label, settings) VALUES ('A2 fixture', %s)",
        (Jsonb({"promos_escritura": {"meli": modo}}),),
    )


def _oferta(conn, tipo: str) -> None:
    run = corrida(conn, platform="meli", finished_at=AHORA)
    promo(
        conn,
        run_id=run,
        promo_ref=PROMO,
        tipo=tipo,
        externo="MLM1",
        precio_min="50",
        precio_max="1000",
        observed_at=AHORA,
    )
    conn.execute(
        "INSERT INTO meli_publicacion_observation"
        " (item_id, metric_date, observed_at, estado, precio, moneda,"
        "  precio_original_estado)"
        " VALUES ('MLM1', %s, %s, 'active', 100, 'MXN', 'ninguno')"
        " ON CONFLICT (item_id, observed_at) DO NOTHING",
        (AHORA.date(), AHORA),
    )


def test_salir_no_deal_rechazado(base):
    conn = base
    _oferta(conn, "LIGHTNING")
    with pytest.raises(acciones.AccionNoPermitida, match=NO_APLICABLE):
        acciones.crea_salir(
            conn,
            actor="prueba",
            plataforma="meli",
            promo_ref=PROMO,
            clave_oferta="",
            externo="MLM1",
            ahora=AHORA,
        )
    assert conn.execute("SELECT count(*) FROM promo_accion").fetchone()[0] == 0


def test_aceptar_no_deal_rechazado(base):
    conn = base
    _config(conn, "live")
    _oferta(conn, "SMART")
    with pytest.raises(acciones.AccionNoPermitida, match=NO_APLICABLE):
        acciones.crea_aceptar(
            conn,
            actor="prueba",
            plataforma="meli",
            promo_ref=PROMO,
            clave_oferta="",
            externo="MLM1",
            precio=Decimal("70"),
            ahora=AHORA,
        )
    assert conn.execute("SELECT count(*) FROM promo_accion").fetchone()[0] == 0


def test_puerta_meli_rechaza_no_deal_sin_tocar_la_red():
    llamadas: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover
        llamadas.append(request)
        raise AssertionError("la puerta no debe tocar la red")

    puerta = MeliPromoWriteClient(
        creds=MeliCredentials("token"),
        transport=httpx.MockTransport(handler),
        sleep=lambda _s: None,
    )
    with pytest.raises(ValueError, match=NO_APLICABLE):
        puerta.aceptar("MLM1", "P-1", "LIGHTNING", Decimal("70"), "live")
    with pytest.raises(ValueError, match=NO_APLICABLE):
        puerta.salir("MLM1", "P-1", "SMART", "live")
    assert llamadas == []


def test_el_cuerpo_del_js_no_manda_tipo():
    fuente = Path(__file__).resolve().parents[1] / "app" / "static" / "js" / "promociones.js"
    texto = fuente.read_text(encoding="utf-8")
    assert "tipo" not in texto
    assert "promo_ref: accion.dataset.promoRef" in texto
    assert 'actor: "pantalla-promociones"' in texto


def _cliente_con_conn(conn, tmp_path, monkeypatch) -> TestClient:
    d = tmp_path / "secrets"
    d.mkdir(exist_ok=True)
    (d / "api_write_token").write_text(TOKEN, encoding="utf-8")
    (d / "meli_tokens.json").write_text('{"access_token": "tok-falso"}', encoding="utf-8")
    monkeypatch.setenv("ORBIT_SECRETS_DIR", str(d))
    app.dependency_overrides[_conexion_escritura] = lambda: conn
    return TestClient(app)


@pytest.fixture
def cliente(base, tmp_path, monkeypatch):
    conn = base
    cliente = _cliente_con_conn(conn, tmp_path, monkeypatch)
    try:
        yield conn, cliente
    finally:
        app.dependency_overrides.pop(_conexion_escritura, None)


def test_salir_tipo_del_cuerpo_no_manda(cliente):
    """Un `tipo="DEAL"` sobre una LIGHTNING no puede cambiar el DELETE (409)."""
    conn, api = cliente
    _oferta(conn, "LIGHTNING")
    respuesta = api.post(
        "/api/promos/meli/salir",
        json={
            "promo_ref": PROMO,
            "clave_oferta": "",
            "externo": "MLM1",
            "tipo": "DEAL",
            "actor": "dueno",
        },
        headers={"x-orbit-token": TOKEN},
    )
    assert respuesta.status_code == 409
    assert NO_APLICABLE in respuesta.json()["detail"]
    assert conn.execute("SELECT count(*) FROM promo_accion").fetchone()[0] == 0


def test_aplicar_y_salir_aceptan_el_cuerpo_sin_tipo(tmp_path, monkeypatch):
    """El mismo cuerpo de `promociones.js` (sin tipo) pasa en las dos rutas."""
    _secrets = tmp_path / "secrets"
    _secrets.mkdir(exist_ok=True)
    (_secrets / "api_write_token").write_text(TOKEN, encoding="utf-8")
    (_secrets / "meli_tokens.json").write_text('{"access_token": "tok-falso"}', encoding="utf-8")
    monkeypatch.setenv("ORBIT_SECRETS_DIR", str(_secrets))
    monkeypatch.setenv("ORBIT_DSN_ADMIN", "postgresql://fake:fake@127.0.0.1:5432/fake")

    import app.api_write as api_write

    class _ConnFake:
        def close(self) -> None:
            pass

    monkeypatch.setattr(api_write, "connect", lambda dsn, **kw: _ConnFake())
    capturado: dict = {}

    def _crea(conn, **kwargs):
        capturado.update(kwargs)
        return 3

    def _aplica(conn, accion_id, *, cliente):
        return {"accion_id": accion_id, "estado": "aceptada"}

    monkeypatch.setattr(api_promos_write.acciones, "crea_aceptar", _crea)
    monkeypatch.setattr(api_promos_write.acciones, "crea_salir", _crea)
    monkeypatch.setattr(api_promos_write.acciones, "aplicar_accion", _aplica)
    api = TestClient(app)
    cuerpo = {"promo_ref": PROMO, "clave_oferta": "", "externo": "MLM1", "actor": "dueno"}
    for ruta, extra in (
        ("/api/promos/meli/aplicar", {"precio": "70"}),
        ("/api/promos/meli/salir", {}),
    ):
        respuesta = api.post(ruta, json={**cuerpo, **extra}, headers={"x-orbit-token": TOKEN})
        assert respuesta.status_code == 200, respuesta.text
        assert capturado["actor"] == "dueno"
        assert "tipo" not in capturado
