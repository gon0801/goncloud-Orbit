"""MELI FIXES 01 PR C: paginacion completa de resenas (falla 6) y
`Retry-After` en `ClienteMeli` (falla 7).

Todo entra por las funciones reales (`fetch_meli`, `ejecuta_snapshot`,
`ClienteMeli.get`, `ClienteMeli.get_lista`) sobre transporte simulado.
"""

from __future__ import annotations

import json
from email.utils import formatdate

import httpx
import pytest
from test_reputacion import (
    OBS,
    _creds_meli,
    _mock_meli_completo,
    _skip_db,
    db_reputacion,
)

from app.meli.client import PaseVencidoError
from app.reputacion import ClienteMeli, ReputacionError, ejecuta_snapshot, fetch_meli

INCOMPLETAS = "meli: resenas incompletas (se conservo lo leido)"
AHORA = 1_800_000_000.0

# ---------------------------------------------------------------------------
# Falla 6: paginacion de resenas
# ---------------------------------------------------------------------------


def _resenas(desde: int, cuantas: int) -> list[dict]:
    return [{"id": n, "rate": 5, "status": "published"} for n in range(desde, desde + cuantas)]


def _fetch_con_paginas(tmp_path, total: int, pagina_en):
    """`fetch_meli` con un solo item; `pagina_en(offset)` da `reviews`."""
    offsets: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        ruta = request.url.path
        if ruta == "/users/me":
            return httpx.Response(200, json={"id": 7})
        if ruta == "/users/7/items/search":
            return httpx.Response(200, json={"results": ["MLM1"], "paging": {"total": 1}})
        if ruta == "/items/MLM1":
            return httpx.Response(200, json={"id": "MLM1"})
        assert ruta == "/reviews/item/MLM1"
        offsets.append(int(request.url.params["offset"]))
        assert len(offsets) <= 200, "bucle de paginacion sin freno"
        return httpx.Response(
            200,
            json={"paging": {"total": total}, "reviews": pagina_en(offsets[-1])},
        )

    cliente = ClienteMeli(
        _creds_meli(tmp_path), transport=httpx.MockTransport(handler), plazo_s=600
    )
    try:
        snapshots, eventos, skips = fetch_meli(cliente)
    finally:
        cliente.close()
    assert len(snapshots) == 1
    return [e.review_external_id for e in eventos], skips, offsets


def test_pagina_corta_no_corta_la_lectura(tmp_path):
    paginas = {0: _resenas(0, 50), 50: _resenas(50, 20), 70: _resenas(70, 50)}
    ids, skips, offsets = _fetch_con_paginas(tmp_path, 120, paginas.__getitem__)
    assert ids == [str(n) for n in range(120)]
    assert offsets == [0, 50, 70]
    assert INCOMPLETAS not in skips


def test_pagina_vacia_conserva_lo_leido_y_lo_cuenta(tmp_path):
    paginas = {0: _resenas(0, 50), 50: _resenas(50, 20), 70: []}
    ids, skips, offsets = _fetch_con_paginas(tmp_path, 120, paginas.__getitem__)
    assert ids == [str(n) for n in range(70)]
    assert offsets == [0, 50, 70]
    assert skips[INCOMPLETAS] == 1


def test_pagina_que_no_es_lista_corta_y_lo_cuenta(tmp_path):
    paginas = {0: _resenas(0, 50), 50: {"id": 99}}
    ids, skips, offsets = _fetch_con_paginas(tmp_path, 120, paginas.__getitem__)
    assert len(ids) == 50
    assert offsets == [0, 50]
    assert skips[INCOMPLETAS] == 1


def test_pagina_repetida_corta_sin_bucle(tmp_path):
    ids, skips, offsets = _fetch_con_paginas(tmp_path, 120, lambda _offset: _resenas(0, 50))
    assert len(ids) == 50
    assert offsets == [0, 50]
    assert skips[INCOMPLETAS] == 1


def test_tope_de_paginas_corta_y_lo_cuenta(tmp_path):
    ids, skips, offsets = _fetch_con_paginas(tmp_path, 10_000, lambda offset: _resenas(offset, 1))
    assert len(offsets) == 100
    assert len(ids) == 100
    assert skips[INCOMPLETAS] == 1


@_skip_db
def test_resenas_incompletas_quedan_en_ingest_run_y_en_el_json(tmp_path, monkeypatch, capsys):
    completo = _mock_meli_completo().handler

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/reviews/item/"):
            offset = int(request.url.params["offset"])
            lote = _resenas(1000, 2) if offset == 0 else []
            return httpx.Response(200, json={"paging": {"total": 5}, "reviews": lote})
        return completo(request)

    with db_reputacion() as (conn, dsn_db):
        monkeypatch.setenv("ORBIT_DSN_INGEST", dsn_db)
        _creds_meli(tmp_path)
        codigo = ejecuta_snapshot(
            "meli",
            fecha="2026-09-08",
            observed_at=OBS,
            transport=httpx.MockTransport(handler),
            secrets_dir=tmp_path,
        )
        assert codigo == 0
        resumen = json.loads(capsys.readouterr().out)
        saltadas, motivo = conn.execute(
            "SELECT rows_skipped, skip_reason FROM ingest_run"
        ).fetchone()
    assert INCOMPLETAS in json.dumps(resumen)
    assert INCOMPLETAS in motivo
    assert saltadas >= 1


# ---------------------------------------------------------------------------
# Falla 7: Retry-After
# ---------------------------------------------------------------------------

RUTAS = {
    "get": ("/users/me", {"id": 1}),
    "get_lista": ("/seller-promotions/items/MLM1", [{"id": "P1"}]),
}


@pytest.fixture
def esperas(monkeypatch) -> list[float]:
    dormidas: list[float] = []
    monkeypatch.setattr("app.meli.client.time.sleep", dormidas.append)
    monkeypatch.setattr("app.meli.client.time.time", lambda: AHORA)
    return dormidas


@pytest.fixture(params=sorted(RUTAS))
def ruta(request) -> str:
    return request.param


def _cliente_con_fallos(tmp_path, ruta, fallos, estado=429, retry_after=None, **kwargs):
    """Cliente cuyo servidor falla `fallos` veces y luego responde 200."""
    peticiones: list[str] = []
    cabeceras = {} if retry_after is None else {"Retry-After": retry_after}
    _, cuerpo = RUTAS[ruta]

    def handler(request: httpx.Request) -> httpx.Response:
        peticiones.append(request.url.path)
        if len(peticiones) <= fallos:
            return httpx.Response(estado, headers=cabeceras, json={})
        return httpx.Response(200, json=cuerpo)

    cliente = ClienteMeli(
        _creds_meli(tmp_path), transport=httpx.MockTransport(handler), **kwargs, plazo_s=600
    )
    return cliente, peticiones


def _lee(cliente, ruta):
    path, _ = RUTAS[ruta]
    datos, _fetched = getattr(cliente, ruta)(path)
    return datos


@pytest.mark.parametrize("estado", [429, 503])
@pytest.mark.parametrize(
    ("cabecera", "espera"),
    [("7", 7.0), (formatdate(AHORA + 30, usegmt=True), 30.0), ("60", 60.0)],
)
def test_reintento_respeta_retry_after(tmp_path, esperas, ruta, estado, cabecera, espera):
    cliente, peticiones = _cliente_con_fallos(tmp_path, ruta, 1, estado, cabecera)
    assert _lee(cliente, ruta) == RUTAS[ruta][1]
    assert esperas == [espera]
    assert len(peticiones) == 2


@pytest.mark.parametrize("estado", [429, 503])
@pytest.mark.parametrize(
    ("cabecera", "tope", "pedido"),
    [
        ("61", 60.0, "61"),
        ("6", 5.0, "6"),
        (formatdate(AHORA + 3600, usegmt=True), 60.0, "3600"),
    ],
)
def test_retry_after_sobre_el_tope_falla_sin_dormir(
    tmp_path, esperas, ruta, estado, cabecera, tope, pedido
):
    extra = {} if tope == 60.0 else {"max_retry_after": tope}
    cliente, peticiones = _cliente_con_fallos(tmp_path, ruta, 9, estado, cabecera, **extra)
    with pytest.raises(ReputacionError, match=rf"{pedido}\b.*tope.*{tope:g}"):
        _lee(cliente, ruta)
    assert esperas == []
    assert len(peticiones) == 1
    assert cliente.ultimo_estado == estado
    assert cliente.ultimo_retry_after == float(pedido)


@pytest.mark.parametrize("cabecera", [None, "pronto", "-5", "nan"])
def test_sin_retry_after_valido_usa_backoff_exponencial(tmp_path, esperas, ruta, cabecera):
    cliente, peticiones = _cliente_con_fallos(tmp_path, ruta, 2, 429, cabecera)
    assert _lee(cliente, ruta) == RUTAS[ruta][1]
    assert esperas == [0.5, 1.0]
    assert len(peticiones) == 3


@pytest.mark.parametrize(
    ("cabecera", "anunciada"),
    [("7", 7.0), ("3600", 3600.0), (formatdate(AHORA + 30, usegmt=True), 30.0), (None, None)],
)
def test_un_solo_intento_no_duerme_y_conserva_la_senal(
    tmp_path, esperas, ruta, cabecera, anunciada
):
    cliente, peticiones = _cliente_con_fallos(tmp_path, ruta, 9, 429, cabecera, max_intentos=1)
    with pytest.raises(ReputacionError, match="agotados 1 intentos"):
        _lee(cliente, ruta)
    assert esperas == []
    assert len(peticiones) == 1
    assert cliente.ultimo_estado == 429
    assert cliente.ultimo_retry_after == anunciada


def test_401_falla_inmediato_sin_dormir(tmp_path, esperas, ruta):
    cliente, peticiones = _cliente_con_fallos(tmp_path, ruta, 9, 401, "7")
    with pytest.raises(PaseVencidoError):
        _lee(cliente, ruta)
    assert esperas == []
    assert len(peticiones) == 1
