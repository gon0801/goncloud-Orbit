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
from test_arreglos05_a_ciclo import KW2, REMOTO_INICIAL, _atiende, _db, _directa
from test_cycle import DECIDED_AT, _entidad, _estado, _metrica, _obs, _rango
from test_cycle_apply import (
    _agrega_kw2,
    secrets_falsos,  # noqa: F401 - fixture de la fabrica real
)
from test_motor_seis_arreglos import (
    COSECHA,
    DIA,
    HOY,
    _alertas_de_cosecha,
    _AmazonCortes,
    _AmazonCosecha,
    _AmazonHereda,
    _apaga,
    _atiende_cortes,
    _como_app_decide,  # noqa: F401 - fixture autouse: el ciclo corre como app_decide
    _deja_job_a_medias,
    _encola_la_cosecha,
    _encola_y_deja_solo_el_bloqueo,
    _job,
    _mundo_bloqueo,
    _mundo_cosecha,
    _mundo_hereda,
    _skip_db,
)
from test_notifica import _canal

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
