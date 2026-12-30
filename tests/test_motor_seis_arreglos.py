"""Seis arreglos del motor de pujas (plan 2026-12-30-motor-seis-arreglos).

Cada prueba entra por `app.cycle.atender_plataforma` salvo donde el nombre de la
entrada dice otra cosa, contra PostgreSQL desechable con TODAS las migraciones y
Amazon simulado con `httpx.MockTransport`. Datos sinteticos.
"""

from __future__ import annotations

import datetime as dt
import json
from contextlib import contextmanager

import httpx
import psycopg
import pytest
from test_arreglos05_a_ciclo import REMOTO_INICIAL, _Amazon, _atiende, _db, _directa, _semilla_live
from test_cycle import (
    DECIDED_AT,
    _config_version,
    _entidad,
    _estado,
    _obs,
    _rango,
    _siembra_margen,
    _termino,
)
from test_cycle_apply import (
    _fabrica_real_mock,
    _handler,
    secrets_falsos,  # noqa: F401 - fixture de la fabrica real del ciclo
)
from test_notifica import _canal
from test_schema import _postgres_obligatorio_ausente

from app import apply, apply_negative, apply_store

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


# ---------------------------------------------------------------------------
# Puntos 1 y 4: mundo de bloqueos (grupo propio con la forma del caso real)
# ---------------------------------------------------------------------------

DIA = dt.timedelta(days=1)
HOY = DECIDED_AT.date()
TERMINO = "zapato rojo"
GRUPO = "9103"


class _AmazonCortes(_Amazon):
    """`_Amazon` mas la lista y el alta de negative keywords."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.negativos: list[dict] = []
        self.altas_negative: list[dict] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/sp/negativeKeywords/list":
            self.vistos.append(request)
            return httpx.Response(
                200,
                json={"negativeKeywords": self.negativos, "totalResults": len(self.negativos)},
            )
        if request.url.path == "/sp/negativeKeywords/delete":
            self.vistos.append(request)
            for negativo in self.negativos:
                negativo["state"] = "ARCHIVED"
            return httpx.Response(
                207,
                json={
                    "negativeKeywords": {
                        "error": [],
                        "success": [{"index": 0, "negativeKeywordId": "n-1"}],
                    }
                },
            )
        if request.url.path == "/sp/negativeKeywords" and request.method == "POST":
            self.vistos.append(request)
            fila = json.loads(request.content)["negativeKeywords"][0]
            self.altas_negative.append(fila)
            self.negativos.append({**fila, "keywordId": "n-1", "state": "ENABLED"})
            return httpx.Response(
                207,
                json={
                    "negativeKeywords": {
                        "error": [],
                        "success": [{"index": 0, "negativeKeywordId": "n-1"}],
                    }
                },
            )
        return super().__call__(request)


def _dias(conn, mundo: dict, desde: dt.date, hasta: dt.date) -> None:
    """Dias descargados de la plataforma: una fila de relleno en cero por dia."""
    for fecha in _rango(desde, hasta):
        _termino(
            conn,
            mundo["run_id"],
            mundo["grupo"],
            "relleno diario",
            fecha,
            _obs(fecha),
            cost="0",
            ad_revenue="0",
            clicks=0,
            orders=0,
        )


def _clics(conn, mundo: dict, fecha: dt.date, *, clicks: int, cost: str, orders: int = 0) -> None:
    _termino(
        conn,
        mundo["run_id"],
        mundo["grupo"],
        TERMINO,
        fecha,
        _obs(fecha),
        cost=cost,
        ad_revenue="10.00" if orders else "0",
        clicks=clicks,
        orders=orders,
    )


def _mundo_bloqueo(conn, *, cubierto_hasta: dt.date, proteccion: str | None = "v2") -> dict:
    """La maestra live mas un grupo cuya busqueda `TERMINO` califica para
    bloqueo (60 clics y 60 USD sin pedidos, hace un mes)."""
    ids = _semilla_live(conn)
    if proteccion is not None:
        settings = conn.execute(
            "SELECT settings FROM config_version ORDER BY id DESC LIMIT 1"
        ).fetchone()[0]
        _config_version(conn, {**settings, "ads_proteccion_venta": f"proteccion_venta_{proteccion}"})
    grupo = _entidad(conn, "amazon_us", "ad_group", GRUPO, parent=ids["camp"])
    _estado(conn, grupo, synced_at=DECIDED_AT - dt.timedelta(hours=4))
    mundo = {**ids, "grupo": grupo}
    _dias(conn, mundo, HOY - 45 * DIA, cubierto_hasta)
    for dia in (33, 32, 31):
        _clics(conn, mundo, HOY - dia * DIA, clicks=20, cost="20.00")
    return mundo


def _cola(conn, mundo: dict) -> tuple[str, str | None] | None:
    """(estado, motivo de descarte) de la fila de bloqueo de `TERMINO`."""
    return conn.execute(
        "SELECT estado, discard_motivo FROM apply_queue"
        " WHERE ad_entity_id = %s AND kind = 'negative' AND search_term = %s",
        (mundo["grupo"], TERMINO),
    ).fetchone()


def _decidio_bloqueo(conn, mundo: dict, cycle_id: int) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM decision WHERE cycle_id = %s AND ad_entity_id = %s"
            " AND kind = 'negative' AND search_term = %s",
            (cycle_id, mundo["grupo"], TERMINO),
        ).fetchone()
        is not None
    )


def _skips(conn, cycle_id: int) -> dict:
    notas = conn.execute("SELECT notes FROM optimizer_cycle WHERE id = %s", (cycle_id,)).fetchone()
    return json.loads(notas[0])["skips"]["termino"]


def _quota_negative(conn) -> int:
    fila = conn.execute(
        "SELECT coalesce(sum(used), 0) FROM apply_quota_state"
        " WHERE motor = 'ads_optimizer:amazon_us:negative'"
    ).fetchone()
    return fila[0]


def _encola_y_deja_solo_el_bloqueo(conn, mundo: dict, amazon) -> None:
    """Primer ciclo, tres dias antes: decide y encola el bloqueo con su veto.
    Las demas filas de la cola quedan vetadas."""
    res = _atiende(conn, factory=_directa(amazon), ahora=DECIDED_AT - 3 * DIA)
    assert res.ciclo is not None and res.ciclo.status == "done", res
    assert _cola(conn, mundo) == ("pending_veto", None)
    conn.execute(
        "UPDATE apply_queue SET estado = 'vetoed', vetoed_at = now(), vetoed_by = 'test',"
        " vence_el = now() + interval '30 days'"
        " WHERE NOT (ad_entity_id = %s AND search_term = %s)",
        (mundo["grupo"], TERMINO),
    )


def _atiende_cortes(conn, amazon, *, ahora=DECIDED_AT):
    res = _atiende(conn, factory=_directa(amazon), ahora=ahora)
    assert res.ciclo is not None and res.ciclo.status == "done", res
    return res.ciclo


# ---------------------------------------------------------------------------
# Punto 1: no bloquear una busqueda que acaba de vender
# ---------------------------------------------------------------------------


@_skip_db
@pytest.mark.parametrize("proteccion", ["v2", "v1"])
def test_p1_no_decide_bloquear_con_pedido_posterior_a_la_ventana(proteccion):
    """Forma de la decision 2923: ventana madura sin pedidos y un pedido
    despues de ella, ya visible al decidir."""
    with _db("orbit_m1_dec") as (conn, _extra):
        mundo = _mundo_bloqueo(conn, cubierto_hasta=HOY - DIA, proteccion=proteccion)
        _clics(conn, mundo, HOY - 6 * DIA, clicks=1, cost="0.50", orders=1)

        ciclo = _atiende_cortes(conn, _AmazonCortes(**REMOTO_INICIAL))

        assert not _decidio_bloqueo(conn, mundo, ciclo.cycle_id)
        assert _cola(conn, mundo) is None
        assert _skips(conn, ciclo.cycle_id)["termino_vendio_hace_poco"] == 1


@_skip_db
def test_p1_dia_sin_descargar_no_decide_el_bloqueo():
    with _db("orbit_m1_hueco") as (conn, _extra):
        mundo = _mundo_bloqueo(conn, cubierto_hasta=HOY - 2 * DIA)

        ciclo = _atiende_cortes(conn, _AmazonCortes(**REMOTO_INICIAL))

        assert not _decidio_bloqueo(conn, mundo, ciclo.cycle_id)
        assert _skips(conn, ciclo.cycle_id)["termino_venta_sin_medir"] >= 1


@_skip_db
@pytest.mark.parametrize("proteccion", ["v2", None])
def test_p1_cero_pedidos_medido_bloquea_como_siempre(proteccion):
    with _db("orbit_m1_cero") as (conn, _extra):
        mundo = _mundo_bloqueo(conn, cubierto_hasta=HOY - DIA, proteccion=proteccion)

        ciclo = _atiende_cortes(conn, _AmazonCortes(**REMOTO_INICIAL))

        assert _decidio_bloqueo(conn, mundo, ciclo.cycle_id)
        assert _cola(conn, mundo) == ("pending_veto", None)


@_skip_db
def test_p1_pedido_durante_el_veto_descarta_sin_post_ni_cuota():
    with _db("orbit_m1_veto") as (conn, _extra):
        mundo = _mundo_bloqueo(conn, cubierto_hasta=HOY - DIA)
        amazon = _AmazonCortes(**REMOTO_INICIAL)
        _encola_y_deja_solo_el_bloqueo(conn, mundo, amazon)
        _clics(conn, mundo, HOY - 2 * DIA, clicks=1, cost="0.50", orders=1)

        _atiende_cortes(conn, amazon)

        assert _cola(conn, mundo) == ("discarded", "termino_vendio_hace_poco")
        assert amazon.altas_negative == []
        assert _quota_negative(conn) == 0


@_skip_db
def test_p1_dia_sin_descargar_al_liberar_espera_y_luego_aplica_una_vez():
    with _db("orbit_m1_espera") as (conn, _extra):
        mundo = _mundo_bloqueo(conn, cubierto_hasta=HOY - 2 * DIA)
        amazon = _AmazonCortes(**REMOTO_INICIAL)
        _encola_y_deja_solo_el_bloqueo(conn, mundo, amazon)

        _atiende_cortes(conn, amazon)

        assert _cola(conn, mundo) == ("released", None)
        assert amazon.altas_negative == []
        assert _quota_negative(conn) == 0

        _dias(conn, mundo, HOY - DIA, HOY)
        _atiende_cortes(conn, amazon, ahora=DECIDED_AT + DIA)

        assert _cola(conn, mundo) == ("applied", None)
        assert [a["keywordText"] for a in amazon.altas_negative] == [TERMINO]
        assert _quota_negative(conn) == 1


# ---------------------------------------------------------------------------
# Punto 4: no volver a bloquear lo ya bloqueado
# ---------------------------------------------------------------------------


def _bloqueo_vivo(conn, mundo: dict, amazon) -> None:
    amazon.negativos.append(
        {
            "keywordId": "n-viejo",
            "adGroupId": GRUPO,
            "campaignId": "9001",
            "keywordText": TERMINO,
            "matchType": "NEGATIVE_EXACT",
            "state": "ENABLED",
        }
    )


def _bloquea_de_verdad(conn, mundo: dict, amazon, *, confirmado: dt.date) -> int:
    """Decide, libera y confirma el bloqueo por el camino real; devuelve la fila
    de la cola con la confirmacion fechada en `confirmado`."""
    _encola_y_deja_solo_el_bloqueo(conn, mundo, amazon)
    _atiende_cortes(conn, amazon)
    assert _cola(conn, mundo) == ("applied", None)
    fila = conn.execute(
        "SELECT id, decision_id FROM apply_queue WHERE ad_entity_id = %s AND search_term = %s",
        (mundo["grupo"], TERMINO),
    ).fetchone()
    conn.execute(
        "UPDATE decision_application SET confirmed_at = %s WHERE decision_id = %s",
        (dt.datetime.combine(confirmado, dt.time(12), dt.UTC), fila[1]),
    )
    return fila[0]


@_skip_db
def test_p4_la_fila_en_cola_con_el_bloqueo_ya_vivo_se_descarta_sin_cuota_ni_aviso():
    """Forma de las decisiones 2997 y 3004."""
    with _db("orbit_m4_cola") as (conn, _extra):
        mundo = _mundo_bloqueo(conn, cubierto_hasta=HOY)
        amazon = _AmazonCortes(**REMOTO_INICIAL)
        _encola_y_deja_solo_el_bloqueo(conn, mundo, amazon)
        _bloqueo_vivo(conn, mundo, amazon)

        ciclo = _atiende_cortes(conn, amazon)

        assert _cola(conn, mundo) == ("discarded", "ya_bloqueado")
        assert amazon.altas_negative == []
        assert _quota_negative(conn) == 0
        liberados = json.loads(ciclo.notes)["apply"]["cortes_liberados"]
        assert liberados["fallidas"] == 0


@_skip_db
def test_p4_un_bloqueo_confirmado_no_se_vuelve_a_proponer():
    with _db("orbit_m4_conf") as (conn, _extra):
        mundo = _mundo_bloqueo(conn, cubierto_hasta=HOY)
        amazon = _AmazonCortes(**REMOTO_INICIAL)
        _bloquea_de_verdad(conn, mundo, amazon, confirmado=HOY - 9 * DIA)

        ciclo = _atiende_cortes(conn, amazon, ahora=DECIDED_AT + DIA)

        assert not _decidio_bloqueo(conn, mundo, ciclo.cycle_id)
        assert _skips(conn, ciclo.cycle_id)["ya_bloqueado"] == 1


@_skip_db
@pytest.mark.parametrize(
    ("clics_hace", "candidato"),
    [(19, False), (18, True), (4, False)],
    ids=["dia_de_margen", "clics_maduros", "clics_sin_madurar"],
)
def test_p4_bloqueo_quitado_a_mano_vuelve_cuando_los_clics_maduran(clics_hace, candidato):
    with _db("orbit_m4_mano") as (conn, _extra):
        mundo = _mundo_bloqueo(conn, cubierto_hasta=HOY)
        amazon = _AmazonCortes(**REMOTO_INICIAL)
        _bloquea_de_verdad(conn, mundo, amazon, confirmado=HOY - 20 * DIA)
        amazon.negativos.clear()
        _clics(conn, mundo, HOY - clics_hace * DIA, clicks=1, cost="0.50")

        ciclo = _atiende_cortes(conn, amazon, ahora=DECIDED_AT + DIA)

        assert _decidio_bloqueo(conn, mundo, ciclo.cycle_id) is candidato


@_skip_db
@pytest.mark.usefixtures("secrets_falsos")
def test_p4_la_reversa_de_orbit_lo_vuelve_candidato_de_inmediato():
    with _db("orbit_m4_rev") as (conn, _extra):
        mundo = _mundo_bloqueo(conn, cubierto_hasta=HOY)
        amazon = _AmazonCortes(**REMOTO_INICIAL)
        fila = _bloquea_de_verdad(conn, mundo, amazon, confirmado=HOY - 9 * DIA)
        resultado = apply.reversa_manual(
            conn, tipo="negative", queue_id=fila, transport=httpx.MockTransport(amazon)
        )
        assert resultado["confirmada"] is True

        ciclo = _atiende_cortes(conn, amazon, ahora=DECIDED_AT + DIA)

        assert _decidio_bloqueo(conn, mundo, ciclo.cycle_id)


@_skip_db
def test_p4_el_bloqueo_de_origen_de_una_cosecha_cuenta():
    """`apply_negative.bloqueos_confirmados`: la cosecha deja su bloqueo en el
    ledger aunque el job no haya terminado."""
    with _db("orbit_m4_cosecha") as (conn, _extra):
        mundo = _mundo_bloqueo(conn, cubierto_hasta=HOY)
        ciclo = _atiende_cortes(conn, _AmazonCortes(**REMOTO_INICIAL))
        decision = conn.execute(
            "SELECT id, ad_entity_id, search_term FROM decision"
            " WHERE cycle_id = %s AND kind = 'harvest'",
            (ciclo.cycle_id,),
        ).fetchone()
        intento = apply_store._ledger(
            conn,
            decision[0],
            "normal",
            {"adGroupId": "9101", "keywordText": decision[2], "matchType": "NEGATIVE_EXACT"},
            quota_cobrada=True,
        )
        apply_store._sella_ledger(conn, intento, ack={}, resultado="ok")

        bloqueos = apply_negative.bloqueos_confirmados(conn, "amazon_us")

        assert (decision[1], decision[2]) in bloqueos
