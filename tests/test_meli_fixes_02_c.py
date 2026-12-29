"""MELI FIXES 02 Etapa 1 PR C: espera de Mercado Libre, reclamos parciales y reseña vieja.

Cada prueba entra por la funcion real de la matriz (seccion 3 del plan):
`ClienteMeli.get`/`get_lista`, las ingestas de estimacion, envios, reputacion
y catalogo, y `reputacion_alertas.ejecuta_alertas`.
"""

from __future__ import annotations

import datetime as dt
import json
from urllib.parse import urlsplit, urlunsplit

import httpx
import psycopg
import pytest
from test_envios_meli_ingesta import (
    MeliFalso,
    _correr,
    _envio,
    _orden,
    _total,
    base,  # noqa: F401 - fixture
)
from test_estimacion_fees import (
    _oferta_resuelta,
    _respuesta_exito,
    _snapshot_bridge,
    _token_response,
    make_client,
)
from test_estimacion_meli_commit import (
    FETCH as FETCH_MELI,
)
from test_estimacion_meli_commit import (
    NOW as NOW_MELI,
)
from test_estimacion_meli_commit import (
    RESPUESTA_FEE,
    _db_dsn,
    _semilla,
)
from test_precio02_meli_catalogo import _db as db_catalogo
from test_precio02_meli_catalogo import _dsn_base, _dsn_de_db, _item, _producto
from test_reputacion import (
    _ITEM,
    _QUESTIONS,
    _REVIEWS_VACIAS,
    _USER_REP,
    _creds_meli,
    _skip_db,
    db_reputacion,
)

from app import notifica
from app.estimacion_ingest import ejecutar_ingesta
from app.meli import catalogo
from app.meli import client as meli_client
from app.meli.client import ClienteMeli, MeliCredentials, ReputacionError
from app.reputacion import ejecuta_snapshot
from app.reputacion_alertas import ejecuta_alertas

RUTA_PROMOS = "/seller-promotions/items/MLM1"


@pytest.fixture
def dormidas(monkeypatch) -> list[float]:
    registro: list[float] = []
    monkeypatch.setattr(meli_client.time, "sleep", registro.append)
    return registro


class Red:
    """Transporte contado; `responde(request)` da la respuesta de cada peticion."""

    def __init__(self, responde) -> None:
        self.responde = responde
        self.rutas: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.rutas.append(request.url.path)
        return self.responde(request)


def _lento(retry_after: str = "3600", status: int = 429) -> httpx.Response:
    return httpx.Response(status, headers={"Retry-After": retry_after}, json={})


def _cliente(red: Red, **mas) -> ClienteMeli:
    return ClienteMeli(
        MeliCredentials("tk"), transport=httpx.MockTransport(red), **mas, plazo_s=600
    )


def _leer(cliente: ClienteMeli, metodo: str):
    if metodo == "get":
        return cliente.get("/items/MLM1")
    return cliente.get_lista(RUTA_PROMOS)


METODOS = ["get", "get_lista"]


@pytest.mark.parametrize("metodo", METODOS)
@pytest.mark.parametrize("anunciada", ["0", "0.1", "Wed, 21 Oct 2015 07:28:00 GMT"])
def test_retry_after_corto_respeta_el_backoff(dormidas, metodo, anunciada):
    red = Red(lambda _r: _lento(anunciada))
    with pytest.raises(ReputacionError, match="agotados"):
        _leer(_cliente(red), metodo)
    assert dormidas == [0.5, 1.0]


@pytest.mark.parametrize("metodo", METODOS)
@pytest.mark.parametrize("status", [429, 503])
def test_espera_sobre_el_tope_cierra_el_cliente(dormidas, metodo, status):
    red = Red(lambda _r: _lento("61", status))
    cliente = _cliente(red)
    with pytest.raises(ReputacionError) as primera:
        _leer(cliente, metodo)
    with pytest.raises(ReputacionError):
        cliente.get("/users/me")
    with pytest.raises(ReputacionError):
        cliente.get_lista(RUTA_PROMOS)
    assert len(red.rutas) == 1
    assert dormidas == []
    assert type(primera.value).__name__ == "EsperaExcesivaError"
    assert cliente.espera_agotada is True


def test_presupuesto_de_la_corrida_cierra_el_cliente(dormidas):
    red = Red(lambda _r: _lento("60"))
    cliente = _cliente(red)
    errores = []
    for _ in range(6):
        with pytest.raises(ReputacionError) as error:
            cliente.get("/items/MLM1")
        errores.append(type(error.value).__name__)
    assert sum(dormidas) == 300.0
    # 3 peticiones por las dos primeras lecturas, 2 en la tercera y ninguna mas.
    assert len(red.rutas) == 8
    assert errores[:2] == ["ReputacionError", "ReputacionError"]
    assert errores[2:] == ["EsperaExcesivaError"] * 4


def test_presupuesto_configurable_tambien_cuenta_fallos_de_red(dormidas):
    def cae(_request):
        raise httpx.ConnectError("boom")

    red = Red(cae)
    cliente = _cliente(red, presupuesto_espera=1.0)
    with pytest.raises(ReputacionError) as error:
        cliente.get("/items/MLM1")
    assert dormidas == [0.5]
    assert type(error.value).__name__ == "EsperaExcesivaError"


def test_un_intento_no_duerme_ni_gasta_presupuesto(dormidas):
    red = Red(lambda _r: _lento("3600"))
    cliente = _cliente(red, max_intentos=1, presupuesto_espera=0.0)
    for _ in range(3):
        with pytest.raises(ReputacionError, match="agotados 1 intentos") as error:
            cliente.get("/items/MLM1")
        assert type(error.value) is ReputacionError
    assert len(red.rutas) == 3
    assert dormidas == []
    assert cliente.espera_agotada is False
    assert cliente.ultimo_retry_after == 3600.0


# ---------------------------------------------------------------------------
# Ciclos por articulo
# ---------------------------------------------------------------------------


@_skip_db
def test_estimacion_espera_agotada_no_golpea_mas_y_amazon_sigue(tmp_path, dormidas):
    puente = _snapshot_bridge(
        tmp_path / "bridge.db",
        [
            (
                "SS-MX-1",
                "B0EST01",
                "A1AM78C64UM0Y8",
                "amazon_mx",
                116.0,
                "AMAZON_NA",
                FETCH_MELI.isoformat(),
            )
        ],
    )
    payload = _respuesta_exito(_oferta_resuelta(seller_sku="SS-MX-1"))

    def amazon(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.amazon.com":
            return _token_response()
        return httpx.Response(200, json=payload)

    peticiones = {"n": 0}

    def meli(_request: httpx.Request) -> httpx.Response:
        peticiones["n"] += 1
        if peticiones["n"] == 1:
            return httpx.Response(200, json=RESPUESTA_FEE)
        return _lento()

    with _db_dsn() as dsn:
        admin = psycopg.connect(dsn, autocommit=True)
        _semilla(admin)
        pid = admin.execute("SELECT id FROM product").fetchone()[0]
        for externo in ("MLM-COMMIT-2", "MLM-COMMIT-3"):
            lid = admin.execute(
                "INSERT INTO listing (product_id, platform, external_id, seller_sku)"
                " VALUES (%s, 'meli', %s, 'SKU-COMMIT-A') RETURNING id",
                (pid, externo),
            ).fetchone()[0]
            admin.execute(
                "INSERT INTO listing_miembro (listing_id, platform, variante_ext,"
                " seller_sku, product_id, activo, visto_at)"
                " VALUES (%s, 'meli', '', 'SKU-COMMIT-A', %s, true, %s)",
                (lid, pid, FETCH_MELI),
            )
            admin.execute(
                "INSERT INTO meli_publicacion_observation (item_id, metric_date,"
                " observed_at, estado, precio, moneda, stock, tipo_publicacion,"
                " categoria_id, variantes) VALUES (%s, %s, %s, 'active', '979.11',"
                " 'MXN', 3, 'gold_pro', 'MLM1440', '[]')",
                (externo, FETCH_MELI.date(), FETCH_MELI),
            )
        admin.execute(
            "INSERT INTO listing (product_id, platform, external_id, seller_sku)"
            " VALUES (%s, 'amazon_mx', 'B0EST01', 'SS-MX-1')",
            (pid,),
        )
        cliente = ClienteMeli(
            MeliCredentials("tk"), transport=httpx.MockTransport(meli), plazo_s=600
        )
        conn = psycopg.connect(dsn)
        try:
            resultado = ejecutar_ingesta(
                conn,
                ruta_sqlite=puente,
                now_utc=NOW_MELI,
                meli_client=cliente,
                client=make_client(amazon),
            )
        finally:
            conn.close()
        fees = admin.execute(
            "SELECT estado, error_code FROM estimacion_fee_observation ORDER BY id"
        ).fetchall()
        sello = admin.execute(
            "SELECT ok, skip_reason FROM ingest_run WHERE id = %s", (resultado.run_id,)
        ).fetchone()
        motivos = admin.execute(
            "SELECT DISTINCT unnest(motivos) FROM ("
            " SELECT ARRAY(SELECT jsonb_array_elements_text(motivos)) AS motivos"
            " FROM estimacion_escenario) e"
        ).fetchall()
        admin.close()

    assert peticiones["n"] == 2
    assert resultado.ok is False
    assert sello[0] is False and "meli_espera_agotada" in sello[1]
    # Las tres de MeLi quedan cotizadas o con fee_error; Amazon, con su fee bueno.
    assert [f[0] for f in fees] == ["success", "error", "error", "success"]
    assert ("fee_no_disponible",) in motivos
    assert ("fee_incompatible",) not in motivos


@_skip_db
def test_envios_espera_agotada_corta_y_conserva_lo_leido(base, dormidas):  # noqa: F811
    conn, dsn = base
    falso = MeliFalso(
        paginas=[[_orden(1, 1), _orden(2, 2), _orden(3, 3), _orden(4, 4)]],
        envios={ref: _envio(int(ref)) for ref in ("1", "2", "3", "4")},
    )

    class Lento(MeliFalso):
        def __call__(self, request):
            if request.url.path == "/shipments/2":
                self.leidos.append("2")
                return _lento()
            return super().__call__(request)

    falso.__class__ = Lento
    resultado = _correr(dsn, falso)

    assert falso.leidos == ["1", "2"]
    assert resultado.ok is False
    assert resultado.escritos == 1
    assert resultado.skip_reason == "3x envio_no_leido"
    assert _total(conn) == 1


def _meli_reputacion(*, claims=None, item=None):
    """MeLi en memoria para `ejecuta_snapshot`; `claims(offset)` e `item(id)` opcionales."""

    def responde(request: httpx.Request) -> httpx.Response:
        ruta = request.url.path
        if ruta == "/users/me":
            return httpx.Response(200, json={"id": 135734858})
        if ruta.endswith("/items/search"):
            return httpx.Response(
                200, json={"results": ["MLM1", "MLM2", "MLM3"], "paging": {"total": 3}}
            )
        if ruta.startswith("/items/"):
            respuesta = item(ruta.removeprefix("/items/")) if item else None
            return respuesta or httpx.Response(200, json=_ITEM)
        if ruta.startswith("/reviews/item/"):
            return httpx.Response(200, json=_REVIEWS_VACIAS)
        if ruta.startswith("/users/"):
            return httpx.Response(200, json=_USER_REP)
        if ruta.startswith("/post-purchase/"):
            offset = int(request.url.params["offset"])
            cuerpo = claims(offset) if claims else {"paging": {"total": 0}, "data": []}
            return httpx.Response(200, json=cuerpo)
        assert ruta == "/questions/search", ruta
        return httpx.Response(200, json=_QUESTIONS)

    return Red(responde)


def _snapshot(dsn, red, tmp_path, monkeypatch, fecha: dt.date) -> int:
    monkeypatch.setenv("ORBIT_DSN_INGEST", dsn)
    _creds_meli(tmp_path)
    return ejecuta_snapshot(
        "meli",
        fecha=fecha.isoformat(),
        observed_at=dt.datetime.combine(fecha, dt.time(12), tzinfo=dt.UTC),
        transport=httpx.MockTransport(red),
        secrets_dir=tmp_path,
    )


@_skip_db
def test_reputacion_espera_agotada_no_escribe_nada(tmp_path, monkeypatch, dormidas):
    red = _meli_reputacion(item=lambda i: _lento() if i == "MLM2" else None)
    with db_reputacion("orbit_fx02c") as (conn, dsn):
        codigo = _snapshot(dsn, red, tmp_path, monkeypatch, dt.date(2026, 9, 8))
        hechos = conn.execute("SELECT count(*) FROM reputation_snapshot").fetchone()[0]
        sello = conn.execute("SELECT ok FROM ingest_run").fetchone()
    assert red.rutas[-1] == "/items/MLM2"
    assert codigo == 1
    assert hechos == 0
    assert sello == (False,)


def _reclamos_truncados(segunda: list):
    def claims(offset: int) -> dict:
        data = [{"id": i, "status": "open"} for i in range(50)] if offset == 0 else segunda
        return {"paging": {"total": 120}, "data": data}

    return claims


@_skip_db
@pytest.mark.parametrize(
    "segunda",
    [[], [{"id": i, "status": "open"} for i in range(50)]],
    ids=["pagina_vacia", "pagina_repetida"],
)
def test_reclamos_truncados_quedan_vacios_y_no_disparan_alerta(
    tmp_path, monkeypatch, capsys, segunda
):
    hoy = dt.date(2026, 9, 22)
    with db_reputacion("orbit_fx02c") as (conn, dsn):
        for fecha, total in ((hoy - dt.timedelta(days=14), 100), (hoy, 120)):
            conn.execute(
                "INSERT INTO seller_reputation_snapshot"
                " (platform, metric_date, level_id, disputas_total, fetched_at)"
                " VALUES ('meli', %s, '5_green', %s, now())",
                (fecha, total),
            )
        red = _meli_reputacion(claims=_reclamos_truncados(segunda))
        assert _snapshot(dsn, red, tmp_path, monkeypatch, hoy - dt.timedelta(days=7)) == 0
        fila = conn.execute(
            "SELECT disputas_total, disputas_abiertas FROM seller_reputation_snapshot"
            " WHERE metric_date = %s",
            (hoy - dt.timedelta(days=7),),
        ).fetchone()
        monkeypatch.setenv("ORBIT_DSN_DECIDE", dsn)
        assert ejecuta_alertas(fecha=hoy.isoformat()) == 0
        tipos = [f[0] for f in conn.execute("SELECT tipo FROM reputation_alert").fetchall()]
    assert fila == (None, None)
    assert "reclamos_suben" not in tipos


def _catalogo(monkeypatch, red: Red) -> tuple[int, int, int]:
    with db_catalogo() as conn:
        _producto(conn, "SKU-M1-A")
        db = conn.execute("SELECT current_database()").fetchone()[0]
        partes = urlsplit(_dsn_de_db(_dsn_base(), db))
        monkeypatch.setenv(
            "ORBIT_DSN_INGEST",
            urlunsplit((partes.scheme, partes.netloc, partes.path, "", "")),
        )
        codigo = catalogo.main([], cliente=_cliente(red))
        observadas = conn.execute("SELECT count(*) FROM meli_publicacion_observation").fetchone()[0]
        corridas = conn.execute("SELECT count(*) FROM ingest_run").fetchone()[0]
    return codigo, observadas, corridas


def _red_catalogo(falla: str) -> Red:
    def responde(request: httpx.Request) -> httpx.Response:
        ruta = request.url.path
        if ruta == falla:
            return _lento()
        if ruta == "/users/me":
            return httpx.Response(200, json={"id": 7})
        if ruta == "/users/7/items/search":
            return httpx.Response(
                200, json={"results": ["MLM1", "MLM2", "MLM3"], "paging": {"total": 3}}
            )
        if ruta.endswith("/visits/time_window"):
            return httpx.Response(200, json={"total_visits": 1})
        item = ruta.removeprefix("/items/")
        return httpx.Response(200, json=_item(item, sku_raiz="SKU-M1-A", stock_raiz=1))

    return Red(responde)


@_skip_db
@pytest.mark.parametrize("falla", ["/items/MLM2", "/items/MLM2/visits/time_window"])
def test_catalogo_espera_agotada_corta_y_no_escribe(monkeypatch, dormidas, falla):
    red = _red_catalogo(falla)
    codigo, observadas, corridas = _catalogo(monkeypatch, red)
    assert red.rutas[-1] == falla
    assert codigo == 1
    assert observadas == 0
    # MELI FIXES 03 1.5: la corrida se abre antes de la red y queda `ok=false`.
    assert corridas == 1


# ---------------------------------------------------------------------------
# Reseña vieja
# ---------------------------------------------------------------------------


@_skip_db
def test_resena_de_1_estrella_vieja_nace_aviso_sin_telegram(monkeypatch):
    ahora = dt.datetime.now(dt.UTC)
    avisos: list[str] = []
    monkeypatch.setattr(notifica, "envia_aviso", lambda texto: avisos.append(texto) or True)
    with db_reputacion("orbit_fx02c") as (conn, dsn):
        for review, publicada_el in (
            ("VIEJA", ahora - dt.timedelta(days=15)),
            ("LIMITE", ahora - dt.timedelta(days=14)),
            ("NUEVA", ahora - dt.timedelta(days=1)),
            ("SINFECHA", None),
        ):
            conn.execute(
                "INSERT INTO review_event (platform, external_id, review_external_id,"
                " rating, publicada, published_at, fetched_at, observed_at)"
                " VALUES ('meli', 'MLM1', %s, 1, true, %s, %s, %s)",
                (review, publicada_el, ahora, ahora),
            )
        conn.execute(
            "INSERT INTO ingest_run (source, started_at, finished_at, ok)"
            " VALUES ('reputacion_meli', %s, %s, true)",
            (ahora, ahora),
        )
        monkeypatch.setenv("ORBIT_DSN_DECIDE", dsn)
        assert ejecuta_alertas() == 0
        severidades = {
            f[0].split("review ")[1].split()[0]: f[1]
            for f in conn.execute("SELECT mensaje, severidad FROM reputation_alert").fetchall()
        }
    assert severidades == {
        "VIEJA": "aviso",
        "LIMITE": "critica",
        "NUEVA": "critica",
        "SINFECHA": "critica",
    }
    texto = json.dumps(avisos)
    assert "VIEJA" not in texto
    assert all(r in texto for r in ("LIMITE", "NUEVA", "SINFECHA"))
