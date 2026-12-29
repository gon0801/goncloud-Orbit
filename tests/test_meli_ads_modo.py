"""MELI ADS 01 (bloque M4): cambio de modo, descarte y superficie HTTP.

- `proxima_config` acepta y valida `meli_ads_propuestas_modo` (off|shadow|live).
- `cambia_modo_meli_ads` es atomico con el candado compartido y, al pasar
  `shadow -> live`, cierra las abiertas de shadow como `obsoleta`
  (`cambio_modo`), nunca como `descartada` (sin bloqueo de 30 dias).
- `descartar_propuesta` valida dias y actor, y distingue 404 de 409.
- `POST /api/ads-optimizer/meli-ads/propuestas/{id}/descartar`: 401 sin token,
  404 inexistente, 409 cerrada o no-live, 200 con token.
"""

from __future__ import annotations

import datetime as dt

import psycopg
import pytest
from fastapi.testclient import TestClient
from helpers.pg import db_desde_template
from psycopg.types.json import Json
from test_fabrica_f2 import _skip_db as _skip_db_fabrica
from test_schema import _test_dsn

from app.config_write import SettingsInvalido, proxima_config
from app.main import app
from app.meli_ads.descarte import (
    DescarteInvalido,
    PropuestaNoDescartable,
    PropuestaNoEncontrada,
    descartar_propuesta,
)
from app.meli_ads.modo import cambia_modo_meli_ads, modo_vigente
from app.meli_ads.modo_config import CLAVE_MELI_ADS_MODO, MODOS_MELI_ADS

AHORA = dt.datetime(2026, 11, 29, 20, 0, tzinfo=dt.UTC)
AYER = dt.date(2026, 11, 28)
TOKEN = "token-de-prueba"


def test_proxima_config_valida_el_modo_de_meli_ads():
    base = {"ads_optimizer_mode": "shadow"}
    nuevo, cambios = proxima_config(base, "meli", meli_ads_propuestas_modo="live")
    assert nuevo[CLAVE_MELI_ADS_MODO] == "live"
    assert cambios and "live" in cambios[0]
    # La clave ajena viaja intacta.
    assert nuevo["ads_optimizer_mode"] == "shadow"

    with pytest.raises(SettingsInvalido, match="meli_ads_propuestas_modo"):
        proxima_config(base, "meli", meli_ads_propuestas_modo="prendido")
    assert MODOS_MELI_ADS == ("off", "shadow", "live")


def _config(conn: psycopg.Connection, modo: str | None = "shadow") -> int:
    settings = {} if modo is None else {CLAVE_MELI_ADS_MODO: modo}
    return conn.execute(
        "INSERT INTO config_version (label, settings) VALUES ('prueba', %s) RETURNING id",
        (Json(settings),),
    ).fetchone()[0]


def _evaluacion(conn: psycopg.Connection, modo: str = "shadow") -> int:
    return conn.execute(
        "INSERT INTO meli_ads_evaluacion (fecha_corte, decided_at, modo, politica, entrada,"
        " resultado) VALUES (%s, %s, %s, 'meli_ads_v1', '{}', '{}') RETURNING id",
        (AYER, AHORA, modo),
    ).fetchone()[0]


def _propuesta(
    conn: psycopg.Connection,
    evaluacion_id: int,
    *,
    modo: str,
    entidad_id: str = "MLM1",
    tipo: str = "pausar_fuga_30d",
) -> int:
    return conn.execute(
        "INSERT INTO meli_ads_propuesta (tipo, nivel, entidad_id, modo, estado, titulo,"
        " accion_humana, resumen, moneda, snapshot_antes, valores_sugeridos, contexto,"
        " evaluacion_id, abierta_el)"
        " VALUES (%s, 'item', %s, %s, 'abierta', 't', 'a', 'r', 'MXN',"
        " '{}', '{}', '{}', %s, %s) RETURNING id",
        (tipo, entidad_id, modo, evaluacion_id, AHORA),
    ).fetchone()[0]


@_skip_db_fabrica
def test_modo_vigente_y_cambio_shadow_a_live_cierra_como_obsoleta():
    with db_desde_template("orbit_meli_modo", base=_test_dsn(), autocommit=True) as (conn, _):
        assert modo_vigente(conn) == "off"
        base = _config(conn, "shadow")
        assert modo_vigente(conn) == "shadow"

        evaluacion = _evaluacion(conn, "shadow")
        shadow_id = _propuesta(conn, evaluacion, modo="shadow", entidad_id="MLM1")
        live_id = _propuesta(conn, evaluacion, modo="live", entidad_id="MLM2")

        mismo = cambia_modo_meli_ads(conn, modo="shadow", actor="david", ahora=AHORA)
        assert mismo["cambio"] is False

        resultado = cambia_modo_meli_ads(
            conn, modo="live", actor="david", razon="revision", ahora=AHORA
        )
        assert resultado["cambio"] is True
        assert resultado["modo"] == "live"
        assert resultado["cerradas"] == 1
        assert modo_vigente(conn) == "live"
        assert base < resultado["config_version_id"]

        estados = dict(conn.execute("SELECT id, estado FROM meli_ads_propuesta").fetchall())
        motivos = dict(
            conn.execute(
                "SELECT id, cierre_motivo FROM meli_ads_propuesta WHERE estado = 'obsoleta'"
            ).fetchall()
        )
        assert estados[shadow_id] == "obsoleta"
        assert motivos[shadow_id] == "cambio_modo"
        assert estados[live_id] == "abierta"

        # Volver a shadow no toca las live (el modo es el dueno del cierre).
        vuelta = cambia_modo_meli_ads(conn, modo="shadow", actor="david", ahora=AHORA)
        assert vuelta["cerradas"] == 0
        assert (
            conn.execute(
                "SELECT estado FROM meli_ads_propuesta WHERE id = %s", (live_id,)
            ).fetchone()[0]
            == "abierta"
        )


@_skip_db_fabrica
def test_descarte_valida_actor_dias_y_estado():
    with db_desde_template("orbit_meli_desc", base=_test_dsn(), autocommit=True) as (conn, _):
        _config(conn, "live")
        evaluacion = _evaluacion(conn, "live")
        propuesta_id = _propuesta(conn, evaluacion, modo="live", entidad_id="MLM1")

        with pytest.raises(DescarteInvalido):
            descartar_propuesta(conn, propuesta_id, dias=0, actor="david", ahora=AHORA)
        with pytest.raises(DescarteInvalido):
            descartar_propuesta(conn, propuesta_id, dias=366, actor="david", ahora=AHORA)
        with pytest.raises(DescarteInvalido):
            descartar_propuesta(conn, propuesta_id, dias=30, actor="   ", ahora=AHORA)

        resultado = descartar_propuesta(conn, propuesta_id, dias=30, actor="david", ahora=AHORA)
        assert resultado["estado"] == "descartada"
        # El cooldown corre desde el dia local de MeLi (hoy) + 30 dias.
        assert resultado["descartada_hasta"] == dt.date(2026, 12, 29)
        fila = conn.execute(
            "SELECT estado, descartada_por, cierre_motivo FROM meli_ads_propuesta WHERE id = %s",
            (propuesta_id,),
        ).fetchone()
        assert fila == ("descartada", "david", None)

        with pytest.raises(PropuestaNoDescartable):
            descartar_propuesta(conn, propuesta_id, dias=30, actor="david", ahora=AHORA)
        with pytest.raises(PropuestaNoEncontrada):
            descartar_propuesta(conn, 999_999, dias=30, actor="david", ahora=AHORA)


@_skip_db_fabrica
def test_descarte_de_una_propuesta_shadow_es_409():
    with db_desde_template("orbit_meli_desc_sh", base=_test_dsn(), autocommit=True) as (conn, _):
        _config(conn, "shadow")
        evaluacion = _evaluacion(conn, "shadow")
        propuesta_id = _propuesta(conn, evaluacion, modo="shadow", entidad_id="MLM1")
        with pytest.raises(PropuestaNoDescartable, match="live"):
            descartar_propuesta(conn, propuesta_id, dias=30, actor="david", ahora=AHORA)


def _secrets_token(tmp_path, monkeypatch) -> None:
    carpeta = tmp_path / "secrets"
    carpeta.mkdir(exist_ok=True)
    (carpeta / "api_write_token").write_text(TOKEN, encoding="utf-8")
    monkeypatch.setenv("ORBIT_SECRETS_DIR", str(carpeta))


def test_endpoint_descartar_sin_token_401(tmp_path, monkeypatch):
    _secrets_token(tmp_path, monkeypatch)
    monkeypatch.delenv("ORBIT_DSN_ADMIN", raising=False)
    resp = TestClient(app).post(
        "/api/ads-optimizer/meli-ads/propuestas/1/descartar", json={"actor": "david"}
    )
    assert resp.status_code == 401


@_skip_db_fabrica
def test_endpoint_descartar_404_409_y_200(tmp_path, monkeypatch):
    from app.api_write import _conexion_escritura

    with db_desde_template("orbit_meli_api", base=_test_dsn(), autocommit=True) as (conn, dsn):
        _config(conn, "live")
        evaluacion = _evaluacion(conn, "live")
        abierta = _propuesta(conn, evaluacion, modo="live", entidad_id="MLM1")
        cerrada = _propuesta(
            conn, evaluacion, modo="live", entidad_id="MLM2", tipo="incluir_publicacion"
        )
        conn.execute(
            "UPDATE meli_ads_propuesta SET estado = 'obsoleta',"
            " cerrada_el = %s, cierre_motivo = 'cambio_modo' WHERE id = %s",
            (AHORA, cerrada),
        )

        _secrets_token(tmp_path, monkeypatch)
        monkeypatch.setenv("ORBIT_DSN_ADMIN", dsn)
        app.dependency_overrides[_conexion_escritura] = lambda: conn
        try:
            cliente = TestClient(app)
            sin = cliente.post(
                "/api/ads-optimizer/meli-ads/propuestas/999999/descartar",
                json={"actor": "david"},
                headers={"x-orbit-token": TOKEN},
            )
            assert sin.status_code == 404, sin.text

            ya = cliente.post(
                f"/api/ads-optimizer/meli-ads/propuestas/{cerrada}/descartar",
                json={"actor": "david"},
                headers={"x-orbit-token": TOKEN},
            )
            assert ya.status_code == 409, ya.text

            ok = cliente.post(
                f"/api/ads-optimizer/meli-ads/propuestas/{abierta}/descartar",
                json={"actor": "david", "dias": 45},
                headers={"x-orbit-token": TOKEN},
            )
            assert ok.status_code == 200, ok.text
            assert ok.json()["estado"] == "descartada"

            invalido = cliente.post(
                f"/api/ads-optimizer/meli-ads/propuestas/{abierta}/descartar",
                json={"actor": "david", "dias": 0},
                headers={"x-orbit-token": TOKEN},
            )
            assert invalido.status_code == 422
        finally:
            app.dependency_overrides.pop(_conexion_escritura, None)
