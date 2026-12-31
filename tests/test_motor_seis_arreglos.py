"""Seis arreglos del motor de pujas (plan 2026-12-30-motor-seis-arreglos).

Cada prueba entra por `app.cycle.atender_plataforma` salvo donde el nombre de la
entrada dice otra cosa, contra PostgreSQL desechable con TODAS las migraciones y
Amazon simulado con `httpx.MockTransport`. Datos sinteticos. El ciclo y la
reversa corren con el rol `app_decide`, como en produccion: la siembra, como
superusuario.
"""

from __future__ import annotations

import datetime as dt
import json
from contextlib import contextmanager
from decimal import Decimal

import httpx
import psycopg
import pytest
from test_apply_cola import _reloj
from test_arreglos05_a_ciclo import (
    REMOTO_INICIAL,
    _Amazon,
    _atiende,
    _db,
    _directa,
    _Muerte,
    _semilla_live,
)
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
from test_temporada01_f import _config, _episodio, _pausa_baja, _pausado, estacion_dia

from app import (
    apply,
    apply_cola,
    apply_negative,
    apply_store,
    cycle_persistencia,
    proteccion_venta,
    temporada_io,
)
from app import cycle as ciclo_mod
from app.ads.client import AdsApiError
from app.optimizer import temporada, windows

_skip_db = pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)


@pytest.fixture(autouse=True)
def _como_app_decide(monkeypatch):
    """Sin esto un permiso que le falte a `app_decide` pasa en verde."""

    def con_rol(entrada):
        def corre(conn, *args, **kwargs):
            conn.execute("SET ROLE app_decide")
            try:
                return entrada(conn, *args, **kwargs)
            finally:
                conn.execute("RESET ROLE")

        return corre

    monkeypatch.setattr(ciclo_mod, "atender_plataforma", con_rol(ciclo_mod.atender_plataforma))
    monkeypatch.setattr(apply, "reversa_manual", con_rol(apply.reversa_manual))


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
HORA = dt.timedelta(hours=1)
HOY = DECIDED_AT.date()
TERMINO = "zapato rojo"
GRUPO = "9103"


class _AmazonCortes(_Amazon):
    """`_Amazon` mas la lista y el alta de negative keywords."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.negativos: list[dict] = []
        self.altas_negative: list[dict] = []
        self.pierde_delete = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/sp/negativeKeywords/list":
            self.vistos.append(request)
            return httpx.Response(
                200,
                json={"negativeKeywords": self.negativos, "totalResults": len(self.negativos)},
            )
        if request.url.path == "/sp/negativeKeywords/delete":
            self.vistos.append(request)
            if self.pierde_delete:
                raise httpx.ReadTimeout("sin respuesta", request=request)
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
        _config_version(
            conn, {**settings, "ads_proteccion_venta": f"proteccion_venta_{proteccion}"}
        )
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
@pytest.mark.usefixtures("secrets_falsos")
def test_p4_una_reversa_que_no_se_aplico_deja_el_termino_bloqueado():
    with _db("orbit_m4_noap") as (conn, _extra):
        mundo = _mundo_bloqueo(conn, cubierto_hasta=HOY)
        amazon = _AmazonCortes(**REMOTO_INICIAL)
        fila = _bloquea_de_verdad(conn, mundo, amazon, confirmado=HOY - 9 * DIA)
        amazon.pierde_delete = True
        # La segunda llamada lee el bloqueo vivo, sella la primera como no
        # aplicada y vuelve a perder la respuesta.
        for _ in range(2):
            with pytest.raises(AdsApiError):
                apply.reversa_manual(
                    conn, tipo="negative", queue_id=fila, transport=httpx.MockTransport(amazon)
                )
        assert conn.execute(
            "SELECT count(*) FROM apply_attempt WHERE tipo = 'reversa'"
            " AND resultado = 'ok:no_aplicado'"
        ).fetchone() >= (1,)

        ciclo = _atiende_cortes(conn, amazon, ahora=DECIDED_AT + DIA)

        assert not _decidio_bloqueo(conn, mundo, ciclo.cycle_id)
        assert _skips(conn, ciclo.cycle_id)["ya_bloqueado"] == 1


@_skip_db
def test_p4_cada_bloqueo_confirmado_usa_su_propia_fecha():
    with _db("orbit_m4_fechas") as (conn, _extra):
        mundo = _mundo_bloqueo(conn, cubierto_hasta=HOY)
        terminos = ("sin clics despues", "con clics despues", "sin confirmar")
        for termino in terminos:
            fecha = HOY - 18 * DIA
            _termino(
                conn,
                mundo["run_id"],
                mundo["grupo"],
                termino,
                fecha,
                _obs(fecha),
                cost="0.50",
                ad_revenue="0",
                clicks=1,
                orders=0,
            )

        vetos = proteccion_venta.vetos_de_bloqueo(
            conn,
            "amazon_us",
            mundo["grupo"],
            terminos,
            terminos=windows.terminos_cortes(conn, mundo["grupo"], DECIDED_AT),
            confirmados={
                (mundo["grupo"], "sin clics despues"): HOY - 12 * DIA,
                (mundo["grupo"], "con clics despues"): HOY - 20 * DIA,
            },
            version=None,
            ahora=DECIDED_AT,
        )

        assert vetos == {"sin clics despues": "ya_bloqueado"}


@_skip_db
def test_p4_el_bloqueo_de_origen_de_una_cosecha_cuenta():
    """`apply_negative.bloqueos_confirmados`: la cosecha deja su bloqueo en el
    ledger aunque el job no haya terminado."""
    with _db("orbit_m4_cosecha") as (conn, _extra):
        _mundo_bloqueo(conn, cubierto_hasta=HOY)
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


# ---------------------------------------------------------------------------
# Punto 2: no cosechar hacia un destino apagado
# ---------------------------------------------------------------------------

COSECHA = "buena yarda"
DESTINO_CAMP, DESTINO_AG = "9002", "9102"


class _AmazonCosecha(_AmazonCortes):
    """`_AmazonCortes` mas la palabra exacta del destino. `falla` guarda las
    rutas que fallan hasta que la prueba las limpie (el alta del bloqueo queda
    sin respuesta, el resto responde 500); `tras` arma una falla al pasar por otra ruta."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.keywords: list[dict] = []
        self.falla: list[str] = []
        self.tras: dict[str, str] = {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        respuesta = self._responde(request)
        if request.url.path in self.tras:
            self.falla.append(self.tras.pop(request.url.path))
        return respuesta

    def _responde(self, request: httpx.Request) -> httpx.Response:
        ruta = request.url.path
        if ruta in self.falla:
            self.vistos.append(request)
            if ruta == "/sp/negativeKeywords":
                raise httpx.ReadTimeout("sin respuesta", request=request)
            return httpx.Response(500, json={"code": "INTERNAL_ERROR"})
        if ruta.startswith("/sp/targets/bid") or "bidRecommendation" in ruta:
            return httpx.Response(404, json={})
        if ruta == "/sp/keywords" and request.method == "POST":
            self.vistos.append(request)
            fila = json.loads(request.content)["keywords"][0]
            self.keywords.append({**fila, "keywordId": "k-1", "state": "ENABLED"})
            return httpx.Response(
                207, json={"keywords": {"error": [], "success": [{"index": 0, "keywordId": "k-1"}]}}
            )
        if ruta == "/sp/keywords/list":
            base = super().__call__(request).json()["keywords"]
            return httpx.Response(200, json={"keywords": base + self.keywords})
        return super().__call__(request)

    def altas(self, ruta: str) -> int:
        return sum(1 for r in self.vistos if r.method == "POST" and r.url.path == ruta)


def _mundo_cosecha(conn, via: str) -> dict:
    """La maestra live con el destino 9002/9102 sembrado y encendido, resuelto
    por grupo, excepcion o la terna de plataforma."""
    ids = _semilla_live(conn)
    camp, grupo = (
        conn.execute(
            "SELECT id FROM ad_entity WHERE platform = 'amazon_us' AND external_id = %s", (ext,)
        ).fetchone()[0]
        for ext in (DESTINO_CAMP, DESTINO_AG)
    )
    if via == "excepcion":
        conn.execute(
            "INSERT INTO harvest_excepcion (ad_entity_id, destino_campaign_external,"
            " destino_ad_group_external, go_literal) VALUES (%s, %s, %s, 'go')",
            (ids["camp"], DESTINO_CAMP, DESTINO_AG),
        )
    if via == "grupo":
        conn.execute(
            "INSERT INTO fabrica_lote (lote, platform, tipo_producto, nombre_base, go_literal,"
            " huella, plan, modo_goal, estado) VALUES ('l-m6', 'amazon_us', 'm6', 'Base', 'go',"
            " 'h', '{}'::jsonb, 'live', 'applied')"
        )
        grupo_id = conn.execute(
            "INSERT INTO campana_grupo (platform, tipo_producto, nombre_base, lote,"
            " target_acos_pct, target_derivado_pct, fraccion, target_procedencia, go_literal)"
            " VALUES ('amazon_us', 'm6', 'Base', 'l-m6', 20, 20, 0.5, 'humo', 'go') RETURNING id"
        ).fetchone()[0]
        for rol, campana, ad_group in (
            ("category_phrase", ids["camp"], ids["ag"]),
            ("category_exact", camp, grupo),
        ):
            conn.execute(
                "INSERT INTO campana_grupo_rol (grupo_id, rol, ad_entity_id,"
                " ad_group_ad_entity_id) VALUES (%s, %s, %s, %s)",
                (grupo_id, rol, campana, ad_group),
            )
    return {**ids, "destino_camp": camp, "destino_ag": grupo}


def _apaga(conn, mundo: dict, como: str) -> None:
    if como == "campana":
        conn.execute(
            "UPDATE ad_entity_state SET status = 'PAUSED' WHERE ad_entity_id = %s",
            (mundo["destino_camp"],),
        )
    elif como == "grupo":
        conn.execute(
            "UPDATE ad_entity_state SET status = 'PAUSED' WHERE ad_entity_id = %s",
            (mundo["destino_ag"],),
        )
    else:
        conn.execute("DELETE FROM ad_entity_state WHERE ad_entity_id = %s", (mundo["destino_ag"],))


def _enciende(conn, mundo: dict) -> None:
    conn.execute(
        "UPDATE ad_entity_state SET status = 'ENABLED' WHERE ad_entity_id IN (%s, %s)",
        (mundo["destino_camp"], mundo["destino_ag"]),
    )


def _cola_cosecha(conn, mundo: dict) -> list[tuple[str, str | None]]:
    return conn.execute(
        "SELECT estado, discard_motivo FROM apply_queue"
        " WHERE ad_entity_id = %s AND kind = 'harvest' AND search_term = %s ORDER BY id",
        (mundo["ag"], COSECHA),
    ).fetchall()


def _quota_harvest(conn) -> int:
    return conn.execute(
        "SELECT coalesce(sum(used), 0) FROM apply_quota_state"
        " WHERE motor = 'ads_optimizer:amazon_us:harvest'"
    ).fetchone()[0]


def _encola_la_cosecha(conn, mundo: dict, amazon) -> None:
    res = _atiende(conn, factory=_directa(amazon), ahora=DECIDED_AT - 3 * DIA)
    assert res.ciclo is not None and res.ciclo.status == "done", res
    assert _cola_cosecha(conn, mundo) == [("pending_veto", None)]
    conn.execute(
        "UPDATE apply_queue SET estado = 'vetoed', vetoed_at = now(), vetoed_by = 'test',"
        " vence_el = now() + interval '30 days' WHERE kind <> 'harvest'"
        " OR search_term <> %s",
        (COSECHA,),
    )


@_skip_db
@pytest.mark.parametrize("como", ["campana", "grupo", "sin_estado"])
@pytest.mark.parametrize("via", ["grupo", "excepcion", "terna"])
def test_p2_destino_apagado_no_se_propone_ni_se_envia(via, como):
    with _db("orbit_m6") as (conn, _extra):
        mundo = _mundo_cosecha(conn, via)
        _apaga(conn, mundo, como)
        amazon = _AmazonCosecha()

        ciclo_dec = _atiende_cortes(conn, amazon, ahora=DECIDED_AT - 3 * DIA)
        ciclo_lib = _atiende_cortes(conn, amazon)

        assert _cola_cosecha(conn, mundo) == []
        assert _skips(conn, ciclo_dec.cycle_id)["destino_apagado"] >= 1
        assert _skips(conn, ciclo_lib.cycle_id)["destino_apagado"] >= 1
        assert amazon.altas("/sp/keywords") == 0
        assert [a for a in amazon.altas_negative if a["keywordText"] == COSECHA] == []
        assert _quota_harvest(conn) == 0


@_skip_db
def test_p2_destino_apagado_durante_el_veto_descarta_y_al_encender_vuelve():
    with _db("orbit_m6") as (conn, _extra):
        mundo = _mundo_cosecha(conn, "terna")
        amazon = _AmazonCosecha()
        _encola_la_cosecha(conn, mundo, amazon)
        _apaga(conn, mundo, "campana")

        _atiende_cortes(conn, amazon)

        assert _cola_cosecha(conn, mundo) == [("discarded", "destino_apagado")]
        assert amazon.altas("/sp/negativeKeywords") == 0
        assert amazon.altas("/sp/keywords") == 0
        assert _quota_harvest(conn) == 0

        _enciende(conn, mundo)
        _atiende_cortes(conn, amazon, ahora=DECIDED_AT + DIA)

        assert _cola_cosecha(conn, mundo)[-1] == ("pending_veto", None)


def _job(conn) -> tuple[str, dict]:
    return conn.execute("SELECT fase, external_ids FROM harvest_job").fetchone()


def _alertas_de_cosecha(mensajes) -> list[str]:
    return [m["text"] for m in mensajes if "ALERTA harvest failed" in m["text"]]


def _deja_job_a_medias(conn, mundo: dict, amazon, *, falla: str, tras: str | None = None) -> str:
    """Libera la cosecha y corta en la llamada `falla` (armada al pasar por
    `tras`, o desde ya)."""
    _encola_la_cosecha(conn, mundo, amazon)
    if tras is None:
        amazon.falla.append(falla)
    else:
        amazon.tras[tras] = falla
    _atiende(conn, factory=_directa(amazon))
    amazon.falla.clear()
    amazon.tras.clear()
    return _job(conn)[0]


@_skip_db
def test_p2_job_con_bloqueo_propio_lo_retira_y_cierra(tmp_path, monkeypatch):
    with _db("orbit_m6") as (conn, _extra):
        mundo = _mundo_cosecha(conn, "terna")
        amazon = _AmazonCosecha()
        assert (
            _deja_job_a_medias(
                conn, mundo, amazon, falla="/sp/keywords/list", tras="/sp/negativeKeywords"
            )
            == "negative_created"
        )
        _apaga(conn, mundo, "grupo")

        with _canal(tmp_path, monkeypatch, status=200) as mensajes:
            _atiende_cortes(conn, amazon, ahora=DECIDED_AT + DIA)

        assert _job(conn)[0] == "failed"
        assert amazon.altas("/sp/keywords") == 0
        assert amazon.altas("/sp/negativeKeywords/delete") == 1
        assert [n["state"] for n in amazon.negativos] == ["ARCHIVED"]
        (aviso,) = _alertas_de_cosecha(mensajes)
        assert "destino_apagado" in aviso and "reversa: ok" in aviso


@_skip_db
def test_p2_job_con_bloqueo_ajeno_no_lo_borra_y_lo_dice(tmp_path, monkeypatch):
    with _db("orbit_m6") as (conn, _extra):
        mundo = _mundo_cosecha(conn, "terna")
        amazon = _AmazonCosecha()
        amazon.negativos.append(
            {
                "keywordId": "n-ajeno",
                "adGroupId": "9101",
                "campaignId": "9001",
                "keywordText": COSECHA,
                "matchType": "NEGATIVE_EXACT",
                "state": "ENABLED",
            }
        )
        assert (
            _deja_job_a_medias(
                conn, mundo, amazon, falla="/sp/keywords/list", tras="/sp/negativeKeywords/list"
            )
            == "negative_created"
        )
        _apaga(conn, mundo, "campana")

        with _canal(tmp_path, monkeypatch, status=200) as mensajes:
            _atiende_cortes(conn, amazon, ahora=DECIDED_AT + DIA)

        assert _job(conn)[0] == "failed"
        assert amazon.altas("/sp/negativeKeywords/delete") == 0
        assert amazon.altas("/sp/keywords") == 0
        (aviso,) = _alertas_de_cosecha(mensajes)
        assert "sigue puesto" in aviso


@_skip_db
def test_p2_job_pendiente_con_alta_sin_respuesta_no_envia_nada(tmp_path, monkeypatch):
    with _db("orbit_m6") as (conn, _extra):
        mundo = _mundo_cosecha(conn, "terna")
        amazon = _AmazonCosecha()
        assert _deja_job_a_medias(conn, mundo, amazon, falla="/sp/negativeKeywords") == "pending"
        _apaga(conn, mundo, "campana")
        enviados = len(amazon.vistos)

        with _canal(tmp_path, monkeypatch, status=200) as mensajes:
            _atiende_cortes(conn, amazon, ahora=DECIDED_AT + DIA)

        assert _job(conn)[0] == "failed"
        assert _cola_cosecha(conn, mundo)[0][0] == "failed"
        nuevos = [r.url.path for r in amazon.vistos[enviados:]]
        assert "/sp/negativeKeywords" not in nuevos and "/sp/keywords" not in nuevos
        (aviso,) = _alertas_de_cosecha(mensajes)
        assert "pudo crearse" in aviso and "revísalo" in aviso


@_skip_db
def test_p2_job_con_la_palabra_ya_creada_termina_su_verificacion():
    with _db("orbit_m6") as (conn, _extra):
        mundo = _mundo_cosecha(conn, "terna")
        amazon = _AmazonCosecha()
        _encola_la_cosecha(conn, mundo, amazon)
        amazon.tras["/sp/keywords"] = "/sp/keywords/list"
        _atiende(conn, factory=_directa(amazon))
        amazon.falla.clear()
        assert _job(conn)[0] == "exact_created"
        _apaga(conn, mundo, "campana")

        _atiende_cortes(conn, amazon, ahora=DECIDED_AT + DIA)

        assert _job(conn)[0] == "done"
        assert amazon.altas("/sp/negativeKeywords/delete") == 0


@_skip_db
def test_p2_lectura_fallida_al_retirar_deja_el_job_y_la_siguiente_termina(tmp_path, monkeypatch):
    with _db("orbit_m6") as (conn, _extra):
        mundo = _mundo_cosecha(conn, "terna")
        amazon = _AmazonCosecha()
        assert (
            _deja_job_a_medias(
                conn, mundo, amazon, falla="/sp/keywords/list", tras="/sp/negativeKeywords"
            )
            == "negative_created"
        )
        _apaga(conn, mundo, "grupo")
        amazon.falla.append("/sp/negativeKeywords/list")

        with _canal(tmp_path, monkeypatch, status=200):
            _atiende(conn, factory=_directa(amazon), ahora=DECIDED_AT + DIA)
            assert _job(conn)[0] == "negative_created"
            assert amazon.altas("/sp/negativeKeywords/delete") == 0

            amazon.falla.clear()
            conn.execute(
                "UPDATE ad_entity_state SET synced_at = %s", (DECIDED_AT + 2 * DIA - 4 * HORA,)
            )
            _atiende(conn, factory=_directa(amazon), ahora=DECIDED_AT + 2 * DIA)

        assert _job(conn)[0] == "failed"
        assert amazon.altas("/sp/negativeKeywords/delete") == 1


# ---------------------------------------------------------------------------
# Punto 5: los cortes vencidos salen en el siguiente horario del dia
# ---------------------------------------------------------------------------

SEGUNDOS = dt.timedelta(seconds=10)


def _ciclos(conn) -> int:
    return conn.execute("SELECT count(*) FROM optimizer_cycle").fetchone()[0]


def _decisiones(conn) -> int:
    return conn.execute("SELECT count(*) FROM decision").fetchone()[0]


def _vence_tras_el_ciclo_de_hoy(conn, mundo: dict, amazon) -> int:
    """El bloqueo se encola hace dos dias, 10 s despues de la hora de hoy, y el
    ciclo de hoy corre antes de que venza. Devuelve el id de ese origen."""
    res = _atiende(conn, factory=_directa(amazon), ahora=DECIDED_AT - 2 * DIA + SEGUNDOS)
    assert res.ciclo is not None and res.ciclo.status == "done", res
    conn.execute(
        "UPDATE apply_queue SET estado = 'vetoed', vetoed_at = now(), vetoed_by = 'test',"
        " vence_el = now() + interval '30 days'"
        " WHERE NOT (ad_entity_id = %s AND search_term = %s)",
        (mundo["grupo"], TERMINO),
    )
    origen = _atiende_cortes(conn, amazon)
    assert _cola(conn, mundo) == ("pending_veto", None)
    return origen.cycle_id


@_skip_db
def test_p5_el_veto_que_vence_tras_el_ciclo_sale_en_el_siguiente_horario():
    with _db("orbit_m5") as (conn, _extra):
        mundo = _mundo_bloqueo(conn, cubierto_hasta=HOY)
        amazon = _AmazonCortes(**REMOTO_INICIAL)
        origen = _vence_tras_el_ciclo_de_hoy(conn, mundo, amazon)
        decisiones, pujas = _decisiones(conn), len(amazon.puts_bid)

        una_hora = _atiende(conn, factory=_directa(amazon), ahora=DECIDED_AT + HORA)

        assert una_hora.ciclo is not None and una_hora.ciclo.resume_of == origen
        assert _cola(conn, mundo) == ("applied", None)
        assert len(amazon.altas_negative) == 1
        assert _decisiones(conn) == decisiones
        assert len(amazon.puts_bid) == pujas

        cuatro_horas = _atiende(conn, factory=_directa(amazon), ahora=DECIDED_AT + 4 * HORA)
        assert cuatro_horas.ciclo is None


@_skip_db
def test_p5_un_veto_al_que_le_falta_un_segundo_no_abre_nada():
    with _db("orbit_m5") as (conn, _extra):
        mundo = _mundo_bloqueo(conn, cubierto_hasta=HOY)
        amazon = _AmazonCortes(**REMOTO_INICIAL)
        _vence_tras_el_ciclo_de_hoy(conn, mundo, amazon)

        res = _atiende(
            conn,
            factory=_directa(amazon),
            ahora=DECIDED_AT + SEGUNDOS - dt.timedelta(seconds=1),
        )

        assert res.ciclo is None
        assert amazon.altas_negative == []


@_skip_db
@pytest.mark.parametrize("espera", ["proteccion", "cuota"])
def test_p5_una_fila_que_espera_a_proposito_no_abre_ejecutores(espera):
    with _db("orbit_m5") as (conn, _extra):
        mundo = _mundo_bloqueo(
            conn, cubierto_hasta=HOY - 2 * DIA if espera == "proteccion" else HOY
        )
        amazon = _AmazonCortes(**REMOTO_INICIAL)
        _encola_y_deja_solo_el_bloqueo(conn, mundo, amazon)
        if espera == "cuota":
            settings = conn.execute(
                "SELECT settings FROM config_version ORDER BY id DESC LIMIT 1"
            ).fetchone()[0]
            _config_version(conn, {**settings, "ads_apply_cap_amazon_us_negative": 0})
        _atiende_cortes(conn, amazon)
        assert _cola(conn, mundo) == ("released", None)
        ciclos = _ciclos(conn)

        for horas in (1, 4, 7):
            res = _atiende(conn, factory=_directa(amazon), ahora=DECIDED_AT + horas * HORA)
            assert res.ciclo is None, horas

        assert _ciclos(conn) == ciclos
        assert amazon.altas_negative == []


@_skip_db
def test_p5_el_ejecutor_que_muere_tras_soltar_lo_termina_el_siguiente(monkeypatch):
    with _db("orbit_m5") as (conn, _extra):
        mundo = _mundo_bloqueo(conn, cubierto_hasta=HOY)
        amazon = _AmazonCortes(**REMOTO_INICIAL)
        origen = _vence_tras_el_ciclo_de_hoy(conn, mundo, amazon)

        def muere(*_args, **_kwargs):
            raise _Muerte("el proceso murio tras soltar la fila")

        with monkeypatch.context() as parche:
            parche.setattr(apply_cola, "_revalida", muere)
            with pytest.raises(_Muerte):
                _atiende(conn, factory=_directa(amazon), ahora=DECIDED_AT + HORA)
        assert _cola(conn, mundo) == ("released", None)

        res = _atiende(conn, factory=_directa(amazon), ahora=DECIDED_AT + 4 * HORA)

        assert res.ciclo is not None and res.ciclo.resume_of == origen
        assert _cola(conn, mundo) == ("applied", None)
        assert len(amazon.altas_negative) == 1
        assert _atiende(conn, factory=_directa(amazon), ahora=DECIDED_AT + 7 * HORA).ciclo is None


@_skip_db
def test_p5_el_ejecutor_extra_no_reenvia_reactivaciones_confirmadas():
    """El origen ya confirmo su reactivacion; un corte que vence despues abre
    otro ejecutor y este no vuelve a mandar el PUT de estado."""
    with _db("orbit_m5_reactiva") as (conn, _extra):
        ids = _semilla_live(conn)
        ahora = _reloj()
        previo, origen = (
            conn.execute(
                "INSERT INTO optimizer_cycle (mode, platform) VALUES ('live', 'amazon_us')"
                " RETURNING id"
            ).fetchone()[0]
            for _ in range(2)
        )
        config_id, settings = _config(conn)
        cerrado = _episodio(conn, config_id, previo, ahora, cerrado=True)
        _pausa_baja(
            conn,
            ciclo_id=previo,
            config_id=config_id,
            hoja=ids["kw_pause"],
            ahora=ahora,
            episodio=cerrado,
        )
        _pausado(conn, ids["kw_pause"])
        conn.execute(
            "UPDATE optimizer_cycle SET status = 'done', finished_at = %s,"
            " decision_committed_at = %s, notes = '{}' WHERE id = %s",
            (ahora, ahora, origen),
        )
        estacion = temporada.resuelve(temporada.desde_settings(settings), estacion_dia())
        (pendiente,) = temporada_io.reactivaciones_pendientes(conn, "amazon_us", frozenset())
        propuesta = cycle_persistencia.pendiente_reactivacion(
            pendiente, estacion, decidido_el=ahora
        )
        conn.execute(
            "INSERT INTO decision (cycle_id, ad_entity_id, kind, decided_at, config_version_id,"
            " data_observed_at, window_start, window_end, inputs)"
            " VALUES (%s, %s, 'resume', %s, %s, %s, %s, %s, %s)",
            (
                origen,
                pendiente.ad_entity_id,
                ahora,
                config_id,
                propuesta.data_observed_at,
                propuesta.window_start,
                propuesta.window_end,
                json.dumps(propuesta.inputs),
            ),
        )
        amazon = _AmazonCortes(estados={"9202": "PAUSED"})

        primero = _atiende(conn, factory=_directa(amazon), ahora=ahora)
        assert primero.ciclo is not None and primero.ciclo.resume_of == origen
        assert len(amazon.puts_estado) == 1
        assert _atiende(conn, factory=_directa(amazon), ahora=ahora).ciclo is None

        corte = conn.execute(
            "INSERT INTO decision (cycle_id, ad_entity_id, kind, decided_at, config_version_id,"
            " data_observed_at, window_start, window_end, search_term, inputs)"
            " VALUES (%s, %s, 'negative', %s, %s, %s, %s, %s, 'sobra', '{}'::jsonb)"
            " RETURNING id",
            (
                origen,
                ids["ag"],
                ahora,
                config_id,
                ahora,
                ahora.date() - 60 * DIA,
                ahora.date() - 30 * DIA,
            ),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO apply_queue (platform, ad_entity_id, kind, search_term, decision_id,"
            " modo, estado, vence_el, encolado_at, request_payload) VALUES ('amazon_us', %s,"
            " 'negative', 'sobra', %s, 'live', 'pending_veto', %s, %s, '{}'::jsonb)",
            (ids["ag"], corte, ahora - HORA, ahora - 3 * DIA),
        )

        segundo = _atiende(conn, factory=_directa(amazon), ahora=ahora)

        assert segundo.ciclo is not None and segundo.ciclo.resume_of == origen
        assert len(amazon.puts_estado) == 1


# ---------------------------------------------------------------------------
# Punto 3: segmentaciones que heredan la puja del grupo
# ---------------------------------------------------------------------------

HOJA, GRUPO_HOJA = "9201", "9101"


class _AmazonHereda(_AmazonCortes):
    """`_AmazonCortes` mas la segmentacion `HOJA`, que puede no tener puja
    propia, y la lista de ad groups con su `defaultBid`."""

    def __init__(self, *, propia=None, del_grupo=1.0, grupo_responde: int = 200, **kwargs):
        super().__init__(**kwargs)
        self.propia = propia
        self.del_grupo = del_grupo
        self.grupo_responde = grupo_responde
        self.puts_target: list[dict] = []
        self.pierde_put = False
        self.aplica_y_pierde = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        ruta = request.url.path
        if ruta == "/sp/targets/list":
            self.vistos.append(request)
            fila = {"targetId": HOJA, "adGroupId": GRUPO_HOJA, "state": "ENABLED"}
            if self.propia is not None:
                fila["bid"] = self.propia
            return httpx.Response(200, json={"targetingClauses": [fila]})
        if ruta == "/sp/adGroups/list":
            self.vistos.append(request)
            if self.grupo_responde != 200:
                return httpx.Response(self.grupo_responde, json={"code": "X"})
            grupos = [] if self.del_grupo is None else [{"adGroupId": GRUPO_HOJA}]
            if grupos and self.del_grupo != "sin":
                grupos[0]["defaultBid"] = self.del_grupo
            return httpx.Response(200, json={"adGroups": grupos})
        if ruta == "/sp/targets" and request.method == "PUT":
            self.vistos.append(request)
            obj = json.loads(request.content)["targetingClauses"][0]
            self.puts_target.append(obj)
            if self.pierde_put:
                raise httpx.ReadTimeout("sin respuesta", request=request)
            self.propia = obj["bid"]
            if self.aplica_y_pierde:
                raise httpx.ReadTimeout("sin respuesta", request=request)
            return httpx.Response(207, json={"targetingClauses": {"success": [obj]}})
        return super().__call__(request)


def _mundo_hereda(conn, *, grupo_sin_puja: bool = False) -> dict:
    """La maestra live con `kw bid` convertida en segmentacion sin puja propia:
    rige la del grupo (1.00 USD)."""
    ids = _semilla_live(conn)
    conn.execute(
        "UPDATE ad_entity SET kind = 'product_target', match_type = NULL, keyword_text = NULL"
        " WHERE id = %s",
        (ids["kw_bid"],),
    )
    conn.execute(
        "UPDATE ad_entity_state SET current_bid = NULL, bid_currency = NULL"
        " WHERE ad_entity_id = %s",
        (ids["kw_bid"],),
    )
    if not grupo_sin_puja:
        conn.execute(
            "UPDATE ad_entity_state SET current_bid = 1.00, bid_currency = 'USD'"
            " WHERE ad_entity_id = %s",
            (ids["ag"],),
        )
    return ids


def _cache_hoja(conn, mundo: dict) -> tuple:
    return conn.execute(
        "SELECT current_bid, bid_currency FROM ad_entity_state WHERE ad_entity_id = %s",
        (mundo["kw_bid"],),
    ).fetchone()


def _decision_hoja(conn, mundo: dict) -> int | None:
    fila = conn.execute(
        "SELECT id FROM decision WHERE ad_entity_id = %s AND kind = 'bid' ORDER BY id LIMIT 1",
        (mundo["kw_bid"],),
    ).fetchone()
    return None if fila is None else fila[0]


def _motivos_sin_aplicar(conn, decision_id: int) -> list[str]:
    return [
        f[0]
        for f in conn.execute(
            "SELECT motivo FROM decision_sin_aplicar WHERE decision_id = %s", (decision_id,)
        ).fetchall()
    ]


@_skip_db
@pytest.mark.usefixtures("secrets_falsos")
def test_p3_heredada_baja_con_puja_propia_y_la_reversa_vuelve_a_la_que_regia():
    with _db("orbit_m3") as (conn, _extra):
        mundo = _mundo_hereda(conn)
        amazon = _AmazonHereda()

        ciclo_uno = _atiende_cortes(conn, amazon)

        (put,) = amazon.puts_target
        assert put["targetId"] == HOJA and put["bid"] < 1.0
        assert [r for r in amazon.vistos if r.method == "PUT" and "adGroups" in r.url.path] == []
        nueva, moneda = _cache_hoja(conn, mundo)
        assert (float(nueva), moneda) == (put["bid"], "USD")
        antes, despues = conn.execute(
            "SELECT old_value, new_value FROM decision WHERE cycle_id = %s AND id = %s",
            (ciclo_uno.cycle_id, _decision_hoja(conn, mundo)),
        ).fetchone()
        assert (float(antes), float(despues)) == (1.0, put["bid"])
        ((de, a),) = conn.execute(
            "SELECT bid_antes, bid_despues FROM v_cambio_bid WHERE hoja_id = %s", (mundo["kw_bid"],)
        ).fetchall()
        assert (float(de), float(a)) == (1.0, put["bid"])

        # La reversa tambien debe poder sellar una hoja sin puja ni moneda.
        conn.execute(
            "UPDATE ad_entity_state SET current_bid = NULL, bid_currency = NULL"
            " WHERE ad_entity_id = %s",
            (mundo["kw_bid"],),
        )
        apply.reversa_manual(
            conn,
            tipo="bid",
            decision_id=_decision_hoja(conn, mundo),
            transport=httpx.MockTransport(amazon),
        )

        assert amazon.puts_target[-1] == {"targetId": HOJA, "bid": 1.0}
        assert _cache_hoja(conn, mundo) == (1, "USD")


@_skip_db
@pytest.mark.parametrize(
    ("propia", "del_grupo", "cache"),
    [(None, 1.30, None), (1.30, 1.0, 1.30)],
    ids=["cambio_el_grupo", "puja_propia_del_dueno"],
)
def test_p3_puja_vigente_distinta_no_envia(propia, del_grupo, cache):
    with _db("orbit_m3") as (conn, _extra):
        mundo = _mundo_hereda(conn)
        amazon = _AmazonHereda(propia=propia, del_grupo=del_grupo)

        _atiende_cortes(conn, amazon)

        assert amazon.puts_target == []
        assert _motivos_sin_aplicar(conn, _decision_hoja(conn, mundo)) == ["bid_cambiado_fuera"]
        assert _cache_hoja(conn, mundo)[0] == (None if cache is None else Decimal(str(cache)))


@_skip_db
@pytest.mark.parametrize(
    "respuesta",
    [{"grupo_responde": 429}, {"grupo_responde": 500}, {"del_grupo": None}, {"del_grupo": "sin"}],
    ids=["429", "500", "lista_vacia", "sin_default_bid"],
)
def test_p3_sin_puja_de_grupo_legible_no_envia(respuesta):
    with _db("orbit_m3") as (conn, _extra):
        mundo = _mundo_hereda(conn)
        amazon = _AmazonHereda(**respuesta)

        _atiende(conn, factory=_directa(amazon))

        assert amazon.puts_target == []
        assert _motivos_sin_aplicar(conn, _decision_hoja(conn, mundo)) == ["sin_respuesta"]


@_skip_db
def test_p3_un_403_al_leer_el_grupo_detiene_la_fase():
    with _db("orbit_m3") as (conn, _extra):
        _mundo_hereda(conn)
        amazon = _AmazonHereda(grupo_responde=403)

        res = _atiende(conn, factory=_directa(amazon))

        assert res.ciclo is not None and res.ciclo.status == "degraded", res
        assert amazon.puts_target == []


@_skip_db
@pytest.mark.parametrize("temporada_abierta", [False, True], ids=["sin_temporada", "temporada"])
def test_p3_put_sin_respuesta_y_sin_puja_propia_cierra_perdida(temporada_abierta):
    with _db("orbit_m3") as (conn, _extra):
        mundo = _mundo_hereda(conn)
        amazon = _AmazonHereda()
        amazon.pierde_put = True
        _atiende(conn, factory=_directa(amazon))
        decision = _decision_hoja(conn, mundo)
        assert _motivos_sin_aplicar(conn, decision) == []
        if temporada_abierta:
            config_id, _settings = _config(conn)
            ciclo_id = conn.execute("SELECT max(id) FROM optimizer_cycle").fetchone()[0]
            episodio = _episodio(conn, config_id, ciclo_id, DECIDED_AT, cerrado=False)
            conn.execute(
                "INSERT INTO temporada_efecto (episodio_id, ad_entity_id, decision_id, tipo)"
                " VALUES (%s, %s, %s, 'entra')",
                (episodio, mundo["kw_bid"], decision),
            )
        amazon.pierde_put = False

        for horas, motivos in ((1, []), (4, []), (7, ["perdida"])):
            ahora = DECIDED_AT + dt.timedelta(hours=horas)
            _atiende(conn, factory=_directa(amazon), ahora=ahora)
            assert _motivos_sin_aplicar(conn, decision) == motivos, horas

        intentos = conn.execute(
            "SELECT resultado FROM apply_attempt WHERE decision_id = %s AND tipo = 'normal'",
            (decision,),
        ).fetchall()
        assert intentos == [("fallo:readback_sin_bid",)]


@_skip_db
def test_p3_put_sin_respuesta_que_amazon_aplico_se_concilia_y_completa_el_cache():
    with _db("orbit_m3") as (conn, _extra):
        mundo = _mundo_hereda(conn)
        amazon = _AmazonHereda()
        amazon.aplica_y_pierde = True
        _atiende(conn, factory=_directa(amazon))

        _atiende(conn, factory=_directa(amazon), ahora=DECIDED_AT + DIA)

        (put,) = amazon.puts_target
        nueva, moneda = _cache_hoja(conn, mundo)
        assert (float(nueva), moneda) == (put["bid"], "USD")
        assert conn.execute(
            "SELECT count(*) FROM decision_application"
            " WHERE decision_id = %s AND confirmed_at IS NOT NULL",
            (_decision_hoja(conn, mundo),),
        ).fetchone() == (1,)


@_skip_db
def test_p3_grupo_sin_puja_sigue_en_dato_faltante():
    with _db("orbit_m3") as (conn, _extra):
        mundo = _mundo_hereda(conn, grupo_sin_puja=True)
        amazon = _AmazonHereda()

        ciclo_uno = _atiende_cortes(conn, amazon)

        notas = json.loads(
            conn.execute(
                "SELECT notes FROM optimizer_cycle WHERE id = %s", (ciclo_uno.cycle_id,)
            ).fetchone()[0]
        )
        assert notas["skips"]["entidad"]["dato_faltante"] >= 1
        assert _decision_hoja(conn, mundo) is None
        assert amazon.puts_target == []
