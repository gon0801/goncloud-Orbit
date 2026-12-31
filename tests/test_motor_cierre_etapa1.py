"""Motor de pujas, etapa 1 (plan 2026-12-31-motor-cierre-etapa-1).

Cada prueba entra por `app.cycle.atender_plataforma` contra PostgreSQL
desechable con TODAS las migraciones y Amazon simulado con
`httpx.MockTransport`. Datos sinteticos. El ciclo corre con el rol
`app_decide`, como en produccion: la siembra, como superusuario.
"""

from __future__ import annotations

import json

import httpx
from test_arreglos05_a_ciclo import REMOTO_INICIAL, _atiende, _db, _directa
from test_cycle import DECIDED_AT
from test_cycle_apply import secrets_falsos  # noqa: F401 - fixture de la fabrica real
from test_motor_seis_arreglos import (
    COSECHA,
    DIA,
    HOY,
    _alertas_de_cosecha,
    _AmazonCortes,
    _AmazonCosecha,
    _apaga,
    _atiende_cortes,
    _como_app_decide,  # noqa: F401 - fixture autouse: el ciclo corre como app_decide
    _deja_job_a_medias,
    _encola_la_cosecha,
    _encola_y_deja_solo_el_bloqueo,
    _job,
    _mundo_bloqueo,
    _mundo_cosecha,
    _skip_db,
)
from test_notifica import _canal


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
