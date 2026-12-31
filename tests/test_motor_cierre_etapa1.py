"""Motor de pujas, etapa 1 (plan 2026-12-31-motor-cierre-etapa-1).

Cada prueba entra por `app.cycle.atender_plataforma` contra PostgreSQL
desechable con TODAS las migraciones y Amazon simulado con
`httpx.MockTransport`. Datos sinteticos. El ciclo corre con el rol
`app_decide`, como en produccion: la siembra, como superusuario.
"""

from __future__ import annotations

import datetime as dt
import json

import httpx
import pytest
from test_arreglos05_a_ciclo import (
    KW2,
    REMOTO_INICIAL,
    _atiende,
    _db,
    _directa,
    _Muerte,
)
from test_cycle import DECIDED_AT, _entidad, _estado, _metrica, _obs, _rango
from test_cycle_apply import (
    _agrega_kw2,
    secrets_falsos,  # noqa: F401 - fixture de la fabrica real
)
from test_cycle_ubicacion import (
    _AHORA,
    _OWNER,
    _AmazonE2E,
    _como_decide,
    _crea_campana_e2e,
    _fabrica_e2e,
    _ingest_e2e,
    _settings_live,
    _siembra_base_mx,
    _siembra_bid_recortable,
    _siembra_subida_lista,
)
from test_cycle_ubicacion import (
    _db as _db_ubicacion,
)
from test_motor_seis_arreglos import (
    COSECHA,
    DIA,
    GRUPO_HOJA,
    HOJA,
    HOY,
    _alertas_de_cosecha,
    _AmazonCortes,
    _AmazonCosecha,
    _AmazonHereda,
    _apaga,
    _atiende_cortes,
    _cache_hoja,
    _como_app_decide,  # noqa: F401 - fixture autouse: el ciclo corre como app_decide
    _decision_hoja,
    _deja_job_a_medias,
    _encola_la_cosecha,
    _encola_y_deja_solo_el_bloqueo,
    _job,
    _motivos_sin_aplicar,
    _mundo_bloqueo,
    _mundo_cosecha,
    _mundo_hereda,
    _skip_db,
)
from test_notifica import _canal
from test_temporada01_f import _config, _episodio

from app import apply_reconcilia
from app import cycle as ciclo

HOJA_2 = "9204"


# Punto 7: la espera por proteccion se ve en las notas
@_skip_db
def test_e7_la_espera_por_proteccion_aparece_en_las_notas():
    with _db("orbit_e1_7") as (conn, _extra):
        mundo = _mundo_bloqueo(conn, cubierto_hasta=HOY - 2 * DIA)
        amazon = _AmazonCortes(**REMOTO_INICIAL)
        _encola_y_deja_solo_el_bloqueo(conn, mundo, amazon)

        ciclo = _atiende_cortes(conn, amazon)

        liberados = json.loads(ciclo.notes)["apply"]["cortes_liberados"]
        assert liberados["espera_proteccion"] == 1


# Punto 4: el aviso de destino apagado dice lo que consta
class _AmazonRechazaBloqueo(_AmazonCosecha):
    """El alta del bloqueo se rechaza con un 403 determinista."""

    def _responde(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/sp/negativeKeywords" and request.method == "POST":
            self.vistos.append(request)
            return httpx.Response(403, json={"code": "FORBIDDEN"})
        return super()._responde(request)


def _aviso_con_destino_apagado(conn, mundo, amazon, tmp_path, monkeypatch, *, dias=1) -> str:
    """A dos dias los datos sembrados ya son viejos: el ciclo sale degradado,
    pero la conciliacion del job corre igual."""
    _apaga(conn, mundo, "campana")
    with _canal(tmp_path, monkeypatch, status=200) as mensajes:
        _atiende(conn, factory=_directa(amazon), ahora=DECIDED_AT + dias * DIA)
    assert _job(conn)[0] == "failed"
    (aviso,) = _alertas_de_cosecha(mensajes)
    return aviso


@_skip_db
def test_e4_sin_alta_enviada_dice_que_no_se_creo_ningun_bloqueo(tmp_path, monkeypatch):
    with _db("orbit_e1_4a") as (conn, _extra):
        mundo = _mundo_cosecha(conn, "terna")
        amazon = _AmazonCosecha()
        fase = _deja_job_a_medias(conn, mundo, amazon, falla="/sp/negativeKeywords/list")
        assert fase == "pending" and amazon.altas("/sp/negativeKeywords") == 0

        aviso = _aviso_con_destino_apagado(conn, mundo, amazon, tmp_path, monkeypatch)

        assert "no creó ningún bloqueo" in aviso and "pudo crearse" not in aviso


@_skip_db
def test_e4_alta_rechazada_dice_que_no_se_creo_ningun_bloqueo(tmp_path, monkeypatch):
    with _db("orbit_e1_4b") as (conn, _extra):
        mundo = _mundo_cosecha(conn, "terna")
        amazon = _AmazonRechazaBloqueo()
        _encola_la_cosecha(conn, mundo, amazon)
        _atiende(conn, factory=_directa(amazon))
        assert _job(conn)[0] == "pending" and amazon.altas("/sp/negativeKeywords") == 1

        aviso = _aviso_con_destino_apagado(conn, mundo, amazon, tmp_path, monkeypatch)

        assert "no creó ningún bloqueo" in aviso and "pudo crearse" not in aviso


@_skip_db
def test_e4_bloqueo_adoptado_como_incierto_dice_que_pudo_crearse(tmp_path, monkeypatch):
    with _db("orbit_e1_4c") as (conn, _extra):
        mundo = _mundo_cosecha(conn, "terna")
        amazon = _AmazonCosecha()
        assert _deja_job_a_medias(conn, mundo, amazon, falla="/sp/negativeKeywords") == "pending"
        amazon.negativos.append(
            {
                "keywordId": "n-1",
                "adGroupId": "9101",
                "campaignId": "9001",
                "keywordText": COSECHA,
                "matchType": "NEGATIVE_EXACT",
                "state": "ENABLED",
            }
        )
        amazon.tras["/sp/negativeKeywords/list"] = "/sp/keywords/list"
        _atiende_cortes(conn, amazon, ahora=DECIDED_AT + DIA)
        amazon.falla.clear()
        fase, ids = _job(conn)
        assert (fase, ids["negative_creada"]) == ("negative_created", "incierta")

        aviso = _aviso_con_destino_apagado(conn, mundo, amazon, tmp_path, monkeypatch, dias=2)

        assert "pudo crearse" in aviso and "revísalo" in aviso
        assert amazon.altas("/sp/negativeKeywords/delete") == 0


# Punto 3: un 429 al leer el grupo no corta las pujas propias
class _AmazonDosHeredadas(_AmazonHereda):
    """`_AmazonHereda` con una segunda segmentacion sin puja propia."""

    def __call__(self, request: httpx.Request) -> httpx.Response:
        respuesta = super().__call__(request)
        if request.url.path != "/sp/targets/list":
            return respuesta
        filas = respuesta.json()["targetingClauses"]
        return httpx.Response(
            200, json={"targetingClauses": [*filas, {**filas[0], "targetId": HOJA_2}]}
        )


def _mundo_lote_mixto(conn) -> dict:
    """Dos heredadas y una keyword con puja propia en otro grupo, las tres con
    evidencia para bajar. `hoja2` gasta mas, asi que encabeza el lote."""
    mundo = _mundo_hereda(conn)
    kw2 = _agrega_kw2(conn, mundo)
    hoja2 = _entidad(conn, "amazon_us", "product_target", HOJA_2, parent=mundo["ag"])
    _estado(conn, hoja2, synced_at=DECIDED_AT - dt.timedelta(hours=4))
    run_id = conn.execute("SELECT id FROM ingest_run LIMIT 1").fetchone()[0]
    for i, fecha in enumerate(_rango(dt.date(2026, 7, 3), dt.date(2026, 8, 12))):
        _metrica(
            conn,
            run_id,
            hoja2,
            fecha,
            _obs(fecha),
            cost="2.00",
            ad_revenue="0",
            clicks=1 if i < 10 else 0,
            orders=0,
            impressions=10,
        )
    return {**mundo, "kw2": kw2, "hoja2": hoja2}


def _desenlaces(conn, entidad: int) -> list[tuple]:
    return conn.execute(
        "SELECT sa.motivo, sa.detalle->>'ruta' FROM decision d"
        " JOIN decision_sin_aplicar sa ON sa.decision_id = d.id"
        " WHERE d.ad_entity_id = %s AND d.kind = 'bid'",
        (entidad,),
    ).fetchall()


@_skip_db
def test_e3_un_429_del_grupo_deja_pendientes_solo_las_heredadas():
    with _db("orbit_e1_3") as (conn, _extra):
        mundo = _mundo_lote_mixto(conn)
        amazon = _AmazonDosHeredadas(grupo_responde=429, **REMOTO_INICIAL)

        _atiende_cortes(conn, amazon)

        assert [p["keywordId"] for p in amazon.puts_bid] == [KW2]
        assert amazon.puts_target == []
        for hoja in (mundo["kw_bid"], mundo["hoja2"]):
            assert _desenlaces(conn, hoja) == [("sin_respuesta", "grupo")]
        rutas = [r.url.path for r in amazon.vistos]
        assert rutas.count("/sp/targets/list") == 2
        segunda_hoja = [i for i, r in enumerate(rutas) if r == "/sp/targets/list"][1]
        assert "/sp/adGroups/list" not in rutas[segunda_hoja:], "no se vuelve a llamar al grupo"


# Punto 1: una lectura atrasada no cierra una puja como perdida
class _AmazonLeeAtrasado(_AmazonHereda):
    """El LIST de segmentaciones segun `lectura`: al dia, sin la hoja, sin
    poder leerse (500) o sin terminar nunca de paginar."""

    lectura = "al_dia"

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/sp/targets/list" and self.lectura != "al_dia":
            self.vistos.append(request)
            if self.lectura == "500":
                return httpx.Response(500, json={"code": "INTERNAL_ERROR"})
            siguiente = {"nextToken": "mas"} if self.lectura == "sin_fin" else {}
            return httpx.Response(200, json={"targetingClauses": [], **siguiente})
        return super().__call__(request)


def _put_sin_respuesta(conn, *, aplicado=False):
    mundo = _mundo_hereda(conn)
    amazon = _AmazonLeeAtrasado()
    amazon.pierde_put = not aplicado
    amazon.aplica_y_pierde = aplicado
    _atiende(conn, factory=_directa(amazon))
    amazon.pierde_put = amazon.aplica_y_pierde = False
    return mundo, amazon, _decision_hoja(conn, mundo)


def _concilia(conn, amazon, horas: int, lectura: str = "ausente"):
    amazon.lectura = lectura
    ahora = DECIDED_AT + dt.timedelta(hours=horas)
    return _atiende(conn, factory=_directa(amazon), ahora=ahora)


def _sellos_normales(conn, decision) -> list:
    filas = conn.execute(
        "SELECT resultado FROM apply_attempt WHERE decision_id = %s AND tipo = 'normal'",
        (decision,),
    ).fetchall()
    return [resultado for (resultado,) in filas]


def _huerfana(conn, decision) -> bool:
    fila = conn.execute("SELECT 1 FROM v_decision_huerfana WHERE decision_id = %s", (decision,))
    return fila.fetchone() is not None


@_skip_db
@pytest.mark.parametrize("temporada_abierta", [False, True], ids=["sin_temporada", "temporada"])
def test_e1_la_hoja_que_no_sale_en_el_listado_se_cierra_a_la_tercera_lectura(temporada_abierta):
    with _db("orbit_e1_1") as (conn, _extra):
        mundo, amazon, decision = _put_sin_respuesta(conn)
        if temporada_abierta:
            config_id, _settings = _config(conn)
            ciclo_id = conn.execute("SELECT max(id) FROM optimizer_cycle").fetchone()[0]
            episodio = _episodio(conn, config_id, ciclo_id, DECIDED_AT, cerrado=False)
            conn.execute(
                "INSERT INTO temporada_efecto (episodio_id, ad_entity_id, decision_id, tipo)"
                " VALUES (%s, %s, %s, 'entra')",
                (episodio, mundo["kw_bid"], decision),
            )

        for horas in (1, 4):
            _concilia(conn, amazon, horas)
            assert _motivos_sin_aplicar(conn, decision) == []
            assert _sellos_normales(conn, decision) == [None]
            assert _huerfana(conn, decision)
        _concilia(conn, amazon, 7)

        assert _motivos_sin_aplicar(conn, decision) == ["perdida"]
        assert _sellos_normales(conn, decision) == ["fallo:readback_sin_bid"]
        assert not _huerfana(conn, decision)
        assert len(amazon.puts_target) == 1
        if temporada_abierta:
            assert conn.execute(
                "SELECT desenlace FROM temporada_efecto WHERE decision_id = %s", (decision,)
            ).fetchone() == ("sin_aplicar",)


@_skip_db
@pytest.mark.parametrize("fallo", ["500", "sin_fin"])
def test_e1_una_lectura_que_no_se_completa_no_cuenta(fallo):
    """El primer fallo deja el intento sellado como ambiguo: la conciliacion
    sigue por la otra ruta, con la misma cuenta."""
    with _db("orbit_e1_1f") as (conn, _extra):
        _mundo, amazon, decision = _put_sin_respuesta(conn)

        _concilia(conn, amazon, 1, fallo)
        assert _sellos_normales(conn, decision) == ["fallo:readback_ambiguo"]
        _concilia(conn, amazon, 4)
        _concilia(conn, amazon, 7, fallo)
        _concilia(conn, amazon, 10)
        assert _motivos_sin_aplicar(conn, decision) == []
        _concilia(conn, amazon, 13)

        assert _motivos_sin_aplicar(conn, decision) == ["perdida"]
        assert len(amazon.puts_target) == 1


@_skip_db
def test_e1_dos_lecturas_atrasadas_y_la_tercera_confirma():
    with _db("orbit_e1_1c") as (conn, _extra):
        mundo, amazon, decision = _put_sin_respuesta(conn, aplicado=True)

        _concilia(conn, amazon, 1)
        _concilia(conn, amazon, 4)
        _concilia(conn, amazon, 7, "al_dia")

        assert _sellos_normales(conn, decision) == ["ok:reconciliado"]
        assert _motivos_sin_aplicar(conn, decision) == []
        nueva, moneda = _cache_hoja(conn, mundo)
        assert (float(nueva), moneda) == (amazon.puts_target[0]["bid"], "USD")


@_skip_db
def test_e1_si_el_proceso_muere_al_cerrar_no_queda_nada_a_medias(monkeypatch):
    with _db("orbit_e1_1m") as (conn, _extra):
        _mundo, amazon, decision = _put_sin_respuesta(conn)
        _concilia(conn, amazon, 1)
        _concilia(conn, amazon, 4)

        def muere(*args, **kwargs):
            raise _Muerte("el proceso cayo dentro de la transaccion que cierra")

        monkeypatch.setattr(apply_reconcilia, "registra_sin_aplicar", muere)
        with pytest.raises(_Muerte):
            _concilia(conn, amazon, 7)
        monkeypatch.undo()
        assert _sellos_normales(conn, decision) == [None]
        assert conn.execute(
            "SELECT count(*) FROM apply_attempt WHERE decision_id = %s AND tipo = 'probe'",
            (decision,),
        ).fetchone() == (2,)

        _concilia(conn, amazon, 10)

        assert _motivos_sin_aplicar(conn, decision) == ["perdida"]


# Punto 2: la lectura de vuelta sin puja no sella el intento
class _AmazonOcultaPuja(_AmazonHereda):
    """Tras el PUT, el LIST aun no muestra la puja hasta `al_dia()`."""

    oculta = False

    def al_dia(self) -> None:
        self.oculta = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if self.oculta and request.url.path == "/sp/targets/list":
            self.vistos.append(request)
            fila = {"targetId": HOJA, "adGroupId": GRUPO_HOJA, "state": "ENABLED"}
            return httpx.Response(200, json={"targetingClauses": [fila]})
        respuesta = super().__call__(request)
        if request.url.path == "/sp/targets" and request.method == "PUT":
            self.oculta = True
        return respuesta


@_skip_db
@pytest.mark.parametrize("del_dueno", [None, 0.55], ids=["la_enviada", "otra_del_dueno"])
def test_e2_el_ejecutor_del_mismo_dia_concilia_la_lectura_sin_puja(del_dueno):
    with _db("orbit_e1_2") as (conn, _extra):
        mundo = _mundo_hereda(conn)
        amazon = _AmazonOcultaPuja()

        primero = _atiende(conn, factory=_directa(amazon))

        decision = _decision_hoja(conn, mundo)
        assert _sellos_normales(conn, decision) == [None]
        assert json.loads(primero.ciclo.notes)["apply"]["bids_inciertos"] == 1
        assert _huerfana(conn, decision)
        config_id, _settings = _config(conn)
        episodio = _episodio(conn, config_id, primero.ciclo.cycle_id, DECIDED_AT, cerrado=False)
        conn.execute(
            "INSERT INTO temporada_efecto (episodio_id, ad_entity_id, decision_id, tipo)"
            " VALUES (%s, %s, %s, 'entra')",
            (episodio, mundo["kw_bid"], decision),
        )
        amazon.al_dia()
        if del_dueno is not None:
            amazon.propia = del_dueno

        _atiende(conn, factory=_directa(amazon), ahora=DECIDED_AT + dt.timedelta(hours=1))

        assert len(amazon.puts_target) == 1
        desenlace = conn.execute(
            "SELECT desenlace FROM temporada_efecto WHERE decision_id = %s", (decision,)
        ).fetchone()
        exclusiones = conn.execute("SELECT count(*) FROM temporada_exclusion").fetchone()
        valor, moneda = _cache_hoja(conn, mundo)
        assert moneda == "USD"
        if del_dueno is None:
            assert _sellos_normales(conn, decision) == ["ok:reconciliado"]
            assert float(valor) == amazon.puts_target[0]["bid"]
            assert (desenlace, exclusiones) == (("confirmado",), (0,))
        else:
            assert _sellos_normales(conn, decision) == ["fallo:divergencia_readback"]
            assert float(valor) == del_dueno
            assert exclusiones == (1,)


class _AmazonPujaSinLectura(_AmazonE2E):
    """El LIST de keywords deja de traer `bid` despues del primer PUT de puja."""

    def __call__(self, request: httpx.Request) -> httpx.Response:
        respuesta = super().__call__(request)
        if self.puts_bid and request.url.path == "/sp/keywords/list":
            filas = [{"keywordId": ext, "state": "ENABLED"} for ext in self.bids]
            return httpx.Response(200, json={"keywords": filas})
        return respuesta


@_skip_db
def test_e2_una_puja_sin_leer_descarta_el_ajuste_de_ubicacion_del_mercado():
    with _db_ubicacion() as (conn, dsn):
        _siembra_base_mx(conn, settings=_settings_live(bid_politica="niveles_v3"))
        ingest = _ingest_e2e(conn)
        campana = _crea_campana_e2e(conn, ext="92001", kw_exts=("kw-92001",), top=0)
        _siembra_subida_lista(conn, campana, ingest, con_metricas_hoja=False)
        _siembra_bid_recortable(conn, campana["hojas"][0], ingest)
        amazon = _AmazonPujaSinLectura(
            campanas={"92001": {"top": 0, "estrategia": "LEGACY_FOR_SALES"}},
            bids={"kw-92001": "2.00"},
        )

        with _como_decide(conn, dsn) as c_dec:
            res = ciclo.atender_plataforma(
                c_dec,
                "amazon_mx",
                owner=_OWNER,
                ahora=_AHORA,
                heartbeat_cada=1,
                aplicador_factory=_fabrica_e2e(amazon),
            )

        assert json.loads(res.ciclo.notes)["apply"]["bids_inciertos"] == 1
        assert amazon.puts_campana == []
        assert conn.execute("SELECT motivo FROM ubicacion_sin_aplicar").fetchall() == [
            ("pujas_pendientes",)
        ]
