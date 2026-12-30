"""Seis arreglos del motor de pujas (plan 2026-12-30-motor-seis-arreglos).

Cada prueba entra por `app.cycle.atender_plataforma` salvo donde el nombre de la
entrada dice otra cosa, contra PostgreSQL desechable con TODAS las migraciones y
Amazon simulado con `httpx.MockTransport`. Datos sinteticos.
"""

from __future__ import annotations

import json
from contextlib import contextmanager

import psycopg
import pytest
from test_arreglos05_a_ciclo import _atiende, _db
from test_cycle import _config_version, _siembra_margen
from test_cycle_apply import (
    _fabrica_real_mock,
    _handler,
    secrets_falsos,  # noqa: F401 - fixture de la fabrica real del ciclo
)
from test_notifica import _canal
from test_schema import _postgres_obligatorio_ausente

_skip_db = pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)


# ---------------------------------------------------------------------------
# Punto 6: la referencia de los avisos de meta avanza
# ---------------------------------------------------------------------------


@contextmanager
def _mundo_meta(prefijo: str, *, degradado: bool):
    """Mundo minimo del peldano margen (meta aplicada 29.5). `degradado` pone la
    escalera en live y una fabrica sin perfil: el ciclo cierra con alerta."""
    with _db(prefijo) as (conn, _extra):
        _siembra_margen(conn)
        factory = None
        if degradado:
            settings = conn.execute(
                "SELECT settings FROM config_version ORDER BY id DESC LIMIT 1"
            ).fetchone()[0]
            _config_version(conn, {**settings, "ads_optimizer_mode": "live"})
            handler, _vistos = _handler(perfiles="MX")
            factory = _fabrica_real_mock(handler)
        yield conn, factory


def _ancla(conn: psycopg.Connection, cycle_id: int) -> str | None:
    notas = conn.execute("SELECT notes FROM optimizer_cycle WHERE id = %s", (cycle_id,)).fetchone()
    return json.loads(notas[0])["target"]["ultimo_avisado"]


@_skip_db
@pytest.mark.usefixtures("secrets_falsos")
@pytest.mark.parametrize(
    ("degradado", "envio_status", "esperado", "mensajes_min"),
    [
        (True, 500, None, 1),
        (True, 200, "29.5", 1),
        (False, 200, "29.5", 0),
    ],
    ids=["alerta_envio_fallido", "alerta_enviada", "ciclo_sano"],
)
def test_p6_referencia_de_la_meta_segun_el_canal(
    tmp_path, monkeypatch, degradado, envio_status, esperado, mensajes_min
):
    with _mundo_meta("orbit_m6", degradado=degradado) as (conn, factory):
        with _canal(tmp_path, monkeypatch, status=envio_status) as mensajes:
            res = _atiende(conn, factory=factory)

        assert res.ciclo is not None
        assert res.ciclo.status == ("degraded" if degradado else "done"), res.ciclo.notes
        assert _ancla(conn, res.ciclo.cycle_id) == esperado
        assert len(mensajes) >= mensajes_min
        if not degradado:
            assert mensajes == [], "un ciclo sano no envia mensaje"
        fallo = json.loads(res.ciclo.notes).get("telegram", {}).get("digest")
        assert (fallo is not None) == (envio_status == 500)
