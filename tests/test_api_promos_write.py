"""PROMOCIONES 01 P6: superficie de `app/api_promos_write.py`.

Misma introspeccion que `tests/test_api_write.py::test_toda_ruta_post_declara_
exige_token_antes_de_la_conexion`: toda ruta POST declara `exige_token` como
dependencia y ANTES de abrir `ORBIT_DSN_ADMIN`. Tambien prueba que el guard de
token corre antes del DSN (sin token y sin DSN -> 401) y que un cuerpo invalido
o un modo apagado no llegan al camino de escritura.
"""

from __future__ import annotations

from pathlib import Path

from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

import app.api_promos_write as api_promos_write
from app.main import app

TOKEN = "token-promos-p6-271828"


def _secrets_token(tmp_path: Path, monkeypatch, token: str = TOKEN) -> None:
    d = tmp_path / "secrets"
    d.mkdir(exist_ok=True)
    (d / "api_write_token").write_text(token, encoding="utf-8")
    # Llaves falsas: las rutas construyen el cliente antes de registrar la fila.
    (d / "meli_tokens.json").write_text('{"access_token": "tok-falso"}', encoding="utf-8")
    (d / "amazon_credentials.json").write_text(
        '{"lwa_app_id": "a", "lwa_client_secret": "b", "refresh_token": "c"}', encoding="utf-8"
    )
    monkeypatch.setenv("ORBIT_SECRETS_DIR", str(d))


class _ConnFake:
    def close(self) -> None:
        pass


def test_toda_ruta_post_declara_exige_token_antes_de_la_conexion():
    from fastapi import APIRouter

    routers = [valor for valor in vars(api_promos_write).values() if isinstance(valor, APIRouter)]
    posts = [
        ruta
        for router in routers
        for ruta in router.routes
        if isinstance(ruta, APIRoute) and set(ruta.methods) == {"POST"}
    ]
    assert posts, "el modulo de escritura de promociones no registro rutas POST"
    assert {
        "/api/promos/{plataforma}/aplicar",
        "/api/promos/{plataforma}/salir",
        "/api/promos/{plataforma}/precio-rebajado",
        "/api/promos/{plataforma}/precio-rebajado/salir",
    } <= {ruta.path for ruta in posts}
    for ruta in posts:
        llamadas = [d.call for d in ruta.dependant.dependencies]
        assert api_promos_write.exige_token in llamadas, f"{ruta.path} sin exige_token"
        assert api_promos_write._conexion_escritura in llamadas, (
            f"{ruta.path} sin ConexionEscritura"
        )
        assert llamadas.index(api_promos_write.exige_token) < llamadas.index(
            api_promos_write._conexion_escritura
        ), f"{ruta.path}: el guard de auth va ANTES de abrir el DSN"


def test_sin_token_401_antes_del_dsn(tmp_path, monkeypatch):
    _secrets_token(tmp_path, monkeypatch)
    monkeypatch.delenv("ORBIT_DSN_ADMIN", raising=False)
    respuesta = TestClient(app).post("/api/promos/meli/aplicar", json={})
    assert respuesta.status_code == 401


def test_token_incorrecto_401(tmp_path, monkeypatch):
    _secrets_token(tmp_path, monkeypatch)
    monkeypatch.setenv("ORBIT_DSN_ADMIN", "postgresql://fake:fake@127.0.0.1:5432/fake")
    respuesta = TestClient(app).post(
        "/api/promos/meli/salir",
        json={"promo_ref": "P-1", "externo": "MLM1", "actor": "dueno"},
        headers={"x-orbit-token": "otro"},
    )
    assert respuesta.status_code == 401


def _con_conn_falsa(monkeypatch, tmp_path):
    import app.api_write as api_write

    _secrets_token(tmp_path, monkeypatch)
    monkeypatch.setenv("ORBIT_DSN_ADMIN", "postgresql://fake:fake@127.0.0.1:5432/fake")
    monkeypatch.setattr(api_write, "connect", lambda dsn, **kw: _ConnFake())
    return TestClient(app)


def test_cuerpo_invalido_422(tmp_path, monkeypatch):
    cliente = _con_conn_falsa(monkeypatch, tmp_path)
    cuerpos = (
        {"promo_ref": "", "externo": "MLM1", "tipo": "DEAL", "precio": "100", "actor": "dueno"},
        {"promo_ref": "P-1", "externo": "", "tipo": "DEAL", "precio": "100", "actor": "dueno"},
        {"promo_ref": "P-1", "externo": "MLM1", "tipo": "DEAL", "precio": "0", "actor": "dueno"},
        {"promo_ref": "P-1", "externo": "MLM1", "tipo": "DEAL", "precio": "100", "actor": ""},
    )
    for cuerpo in cuerpos:
        respuesta = cliente.post(
            "/api/promos/meli/aplicar", json=cuerpo, headers={"x-orbit-token": TOKEN}
        )
        assert respuesta.status_code == 422, f"{cuerpo} deberia ser 422"


def test_modo_apagado_409(tmp_path, monkeypatch):
    cliente = _con_conn_falsa(monkeypatch, tmp_path)

    def _apagado(*_args, **_kwargs):
        raise api_promos_write.acciones.AccionNoPermitida("modo apagado: Aplicar no se abre")

    monkeypatch.setattr(api_promos_write.acciones, "crea_aceptar", _apagado)
    respuesta = cliente.post(
        "/api/promos/meli/aplicar",
        json={
            "promo_ref": "P-1",
            "externo": "MLM1",
            "tipo": "DEAL",
            "precio": "100",
            "actor": "dueno",
        },
        headers={"x-orbit-token": TOKEN},
    )
    assert respuesta.status_code == 409
    assert "modo apagado" in respuesta.json()["detail"]


def test_salir_usa_el_mismo_camino(tmp_path, monkeypatch):
    """Salir despacha a acciones.crea_salir y aplicar_accion (un solo camino)."""
    cliente = _con_conn_falsa(monkeypatch, tmp_path)
    capturado: dict = {}

    def _crea(conn, **kwargs):
        capturado.update(kwargs)
        return 7

    def _aplica(conn, accion_id, *, cliente):
        capturado["accion_id"] = accion_id
        return {"accion_id": accion_id, "estado": "aceptada"}

    monkeypatch.setattr(api_promos_write.acciones, "crea_salir", _crea)
    monkeypatch.setattr(api_promos_write.acciones, "aplicar_accion", _aplica)
    respuesta = cliente.post(
        "/api/promos/meli/salir",
        json={"promo_ref": "P-1", "externo": "MLM1", "actor": "dueno"},
        headers={"x-orbit-token": TOKEN},
    )
    assert respuesta.status_code == 200
    assert capturado["accion_id"] == 7
    assert capturado["externo"] == "MLM1"
    assert capturado["actor"] == "dueno"
    assert "tipo" not in capturado


def test_la_query_string_no_autentica(tmp_path, monkeypatch):
    _secrets_token(tmp_path, monkeypatch)
    monkeypatch.delenv("ORBIT_DSN_ADMIN", raising=False)
    respuesta = TestClient(app).post("/api/promos/meli/aplicar?x-orbit-token=" + TOKEN, json={})
    assert respuesta.status_code == 401


def test_plataforma_amazon_todavia_es_422(tmp_path, monkeypatch):
    """Las rutas de MeLi siguen cerradas a Amazon; Amazon usa las de P7."""
    cliente = _con_conn_falsa(monkeypatch, tmp_path)
    respuesta = cliente.post(
        "/api/promos/amazon_mx/salir",
        json={"promo_ref": "P-1", "externo": "SKU-1", "actor": "dueno"},
        headers={"x-orbit-token": TOKEN},
    )
    assert respuesta.status_code == 422


CUERPO_AMAZON = {
    "externo": "SKU-1",
    "precio": "767.90",
    "inicio": "2026-12-06T06:00:00Z",
    "fin": "2026-12-07T06:00:00Z",
    "actor": "dueno",
}


def test_amazon_sin_token_401_antes_del_dsn(tmp_path, monkeypatch):
    _secrets_token(tmp_path, monkeypatch)
    monkeypatch.delenv("ORBIT_DSN_ADMIN", raising=False)
    respuesta = TestClient(app).post("/api/promos/amazon_mx/precio-rebajado", json=CUERPO_AMAZON)
    assert respuesta.status_code == 401


def test_amazon_cuerpo_invalido_422(tmp_path, monkeypatch):
    cliente = _con_conn_falsa(monkeypatch, tmp_path)
    cuerpos = (
        {**CUERPO_AMAZON, "externo": ""},
        {**CUERPO_AMAZON, "precio": "0"},
        {**CUERPO_AMAZON, "inicio": "2026-12-07T06:00:00Z"},
        {**CUERPO_AMAZON, "actor": ""},
        # Sin zona horaria: el handler no adivina.
        {**CUERPO_AMAZON, "inicio": "2026-12-06T06:00:00"},
    )
    for cuerpo in cuerpos:
        respuesta = cliente.post(
            "/api/promos/amazon_mx/precio-rebajado",
            json=cuerpo,
            headers={"x-orbit-token": TOKEN},
        )
        assert respuesta.status_code == 422, f"{cuerpo} deberia ser 422"


def test_amazon_modo_apagado_409(tmp_path, monkeypatch):
    cliente = _con_conn_falsa(monkeypatch, tmp_path)

    def _apagado(*_args, **_kwargs):
        raise api_promos_write.acciones.AccionNoPermitida("modo apagado: Aplicar no se abre")

    monkeypatch.setattr(api_promos_write.acciones_amazon, "crea_aceptar_amazon", _apagado)
    respuesta = cliente.post(
        "/api/promos/amazon_mx/precio-rebajado",
        json=CUERPO_AMAZON,
        headers={"x-orbit-token": TOKEN},
    )
    assert respuesta.status_code == 409
    assert "modo apagado" in respuesta.json()["detail"]


def test_amazon_salir_usa_el_mismo_camino(tmp_path, monkeypatch):
    """Salir despacha a crea_salir_amazon y aplicar_accion (un solo camino)."""
    cliente = _con_conn_falsa(monkeypatch, tmp_path)
    capturado: dict = {}

    def _crea(conn, **kwargs):
        capturado.update(kwargs)
        return 9

    def _aplica(conn, accion_id, *, cliente):
        capturado["accion_id"] = accion_id
        return {"accion_id": accion_id, "estado": "aceptada"}

    monkeypatch.setattr(api_promos_write.acciones_amazon, "crea_salir_amazon", _crea)
    monkeypatch.setattr(api_promos_write.acciones, "aplicar_accion", _aplica)
    respuesta = cliente.post(
        "/api/promos/amazon_us/precio-rebajado/salir",
        json={"externo": "SKU-1", "actor": "dueno"},
        headers={"x-orbit-token": TOKEN},
    )
    assert respuesta.status_code == 200
    assert capturado["accion_id"] == 9
    assert capturado["externo"] == "SKU-1"
    assert capturado["plataforma"] == "amazon_us"
    assert capturado["actor"] == "dueno"
