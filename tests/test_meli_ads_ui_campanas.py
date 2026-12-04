"""MELI CAMPANAS 01 (bloque C): `/cortes` dice la campana en lenguaje llano.

Estas pruebas llaman las rutas y funciones REALES (`GET /cortes`,
`GET /api/dashboard/cortes`, `GET /api/dashboard/chrome` y
`app.meli_ads.lectura.leer_propuestas_meli`) contra el Postgres de prueba y
comprueban lo que ve el dueno:

- Cada propuesta de campana nombra su campana destino en lenguaje llano:
  inclusion, movimiento, prueba y fin de prueba.
- Una campana destino del mapa que esta pausada deja UNA linea clara con su
  nombre, su estado y el ROAS que pide el mapa (sin inventar datos).
- Fuera de `live` no aparece nada de Mercado Libre y no hay aviso de campana.

La regla de dato faltante se respeta: sin campana en el contexto, el texto
degrada sin inventar un nombre; sin clics, no afirma un conteo que no existe.
"""

from __future__ import annotations

import datetime as dt

import psycopg
import pytest
from fastapi.testclient import TestClient
from helpers.pg import db_desde_template
from psycopg.conninfo import make_conninfo
from psycopg.types.json import Json
from test_fabrica_f2 import _skip_db
from test_meli_ads_ui import AHORA, _amazon_pendiente, _datos_meli, _evaluacion
from test_meli_ads_ui import _propuesta as _propuesta_base
from test_schema import _test_dsn

from app.main import app
from app.meli_ads.lectura import leer_propuestas_meli

MAPA = {
    "alto": {"campaign_id": "C_ALTO", "roas": "4.5"},
    "medio": {"campaign_id": "C_MEDIO", "roas": "6.0"},
}
NOMBRE_ALTO = "CORE_PROFIT_ARRAS"
NOMBRE_MEDIO = "NEW_LAUNCH_ARRAS"


# ---------------------------------------------------------------------------
# Semillas
# ---------------------------------------------------------------------------


def _config(conn: psycopg.Connection, modo: str = "live", mapa: dict | None = MAPA) -> int:
    settings: dict = {"meli_ads_propuestas_modo": modo}
    if mapa is not None:
        settings["meli_campanas"] = mapa
    return conn.execute(
        "INSERT INTO config_version (label, settings) VALUES ('prueba', %s) RETURNING id",
        (Json(settings),),
    ).fetchone()[0]


def _ingesta(conn: psycopg.Connection, *, finished: dt.datetime = AHORA) -> int:
    run_id = conn.execute(
        "INSERT INTO ingest_run (source) VALUES ('meli_ads_detalle') RETURNING id"
    ).fetchone()[0]
    conn.execute(
        "UPDATE ingest_run SET ok = true, finished_at = %s WHERE id = %s", (finished, run_id)
    )
    return run_id


def _campana_estado(
    conn: psycopg.Connection,
    run_id: int,
    campaign_id: str,
    nombre: str,
    status: str = "active",
) -> None:
    conn.execute(
        "INSERT INTO meli_ads_campana_estado_obs (campaign_id, observed_at, nombre, status,"
        " strategy, budget, acos_target, moneda, ingest_run_id)"
        " VALUES (%s, %s, %s, %s, 'budget', 240, 20, 'MXN', %s)",
        (campaign_id, AHORA, nombre, status, run_id),
    )


def _propuesta(
    conn: psycopg.Connection,
    evaluacion_id: int,
    tipo: str,
    *,
    entidad_id: str,
    contexto: dict,
    titulo: str = "Propuesta de campana",
) -> int:
    return _propuesta_base(
        conn,
        evaluacion_id,
        tipo=tipo,
        nivel="item",
        entidad_id=entidad_id,
        titulo=titulo,
        contexto=contexto,
        dinero=None,
    )


def _siembra_campanas(conn: psycopg.Connection) -> int:
    """Mapa + estados de campana + evaluacion + las cuatro propuestas nuevas."""
    _config(conn)
    run_id = _ingesta(conn)
    _campana_estado(conn, run_id, "C_ALTO", NOMBRE_ALTO, "active")
    _campana_estado(conn, run_id, "C_MEDIO", NOMBRE_MEDIO, "paused")
    evaluacion = _evaluacion(conn)
    _propuesta(
        conn,
        evaluacion,
        "incluir_publicacion",
        entidad_id="MLM1",
        titulo="Activar publicacion: Camisa",
        contexto={"campana": NOMBRE_ALTO, "campana_id": "C_ALTO", "grupo": "alto"},
    )
    _propuesta(
        conn,
        evaluacion,
        "mover_campana",
        entidad_id="MLM2",
        titulo="Cambiar de campana: Pantalon",
        contexto={
            "campana_actual": "SCALE_ML_ARRAS",
            "campana_destino": NOMBRE_ALTO,
            "campana_id": "C_ALTO",
            "grupo": "alto",
        },
    )
    _propuesta(
        conn,
        evaluacion,
        "iniciar_prueba",
        entidad_id="MLM3",
        titulo="Probar publicacion sin ventas: Gorra",
        contexto={"campana": NOMBRE_ALTO, "campana_id": "C_ALTO", "grupo": "alto"},
    )
    _propuesta(
        conn,
        evaluacion,
        "terminar_prueba",
        entidad_id="MLM4",
        titulo="Terminar prueba sin ventas: Calcetin",
        contexto={"clics_prueba": 260, "campana": NOMBRE_ALTO, "campana_id": "C_ALTO"},
    )
    return evaluacion


def _cliente(conn: psycopg.Connection, monkeypatch) -> TestClient:
    monkeypatch.setenv("ORBIT_DSN_READ", make_conninfo(_test_dsn(), dbname=conn.info.dbname))
    return TestClient(app)


# ---------------------------------------------------------------------------
# Lenguaje llano de cada propuesta
# ---------------------------------------------------------------------------


@_skip_db
def test_lectura_nombra_la_campana_en_cada_tipo_de_propuesta():
    with db_desde_template("orbit_meli_campanas_ui", base=_test_dsn(), autocommit=True) as (
        conn,
        _dsn,
    ):
        _siembra_campanas(conn)

        datos = leer_propuestas_meli(conn, ahora=AHORA)
        textos = {p["tipo"]: p["texto"] for p in datos["abiertas"]}

        assert textos["incluir_publicacion"] == (
            f"Activa esta publicación en la campaña {NOMBRE_ALTO}"
        )
        assert textos["mover_campana"] == f"Pásala de SCALE_ML_ARRAS a {NOMBRE_ALTO}"
        assert textos["iniciar_prueba"] == (
            f"Pruébala en {NOMBRE_ALTO}: no ha vendido y hay presupuesto sin usar"
        )
        assert textos["terminar_prueba"] == ("Pausa este anuncio: recibió 260 clics y no vendió")


@_skip_db
def test_lectura_inclusion_con_campana_actual_dice_pasala(monkeypatch):
    """Detalle 10: si hay que mover, el texto avisa que primero va la mudanza."""
    with db_desde_template("orbit_meli_campanas_actual", base=_test_dsn(), autocommit=True) as (
        conn,
        _dsn,
    ):
        _config(conn)
        evaluacion = _evaluacion(conn)
        _propuesta(
            conn,
            evaluacion,
            "incluir_publicacion",
            entidad_id="MLM1",
            contexto={
                "campana": NOMBRE_ALTO,
                "campana_id": "C_ALTO",
                "grupo": "alto",
                "campana_actual": NOMBRE_MEDIO,
            },
        )
        datos = leer_propuestas_meli(conn, ahora=AHORA)
        assert datos["abiertas"][0]["texto"] == (
            f"Pásala de {NOMBRE_MEDIO} a {NOMBRE_ALTO} y actívala"
        )


@_skip_db
def test_cortes_acepta_la_senal_de_estructura_sin_romperse():
    """Detalle 5: `senal_estructura:<campo>` es una clave mas de motivos."""
    with db_desde_template("orbit_meli_campanas_senal", base=_test_dsn(), autocommit=True) as (
        conn,
        _dsn,
    ):
        _config(conn)
        conn.execute(
            "INSERT INTO meli_ads_evaluacion (fecha_corte, decided_at, modo, politica,"
            " entrada, resultado) VALUES (%s, %s, 'live', 'meli_ads_v1', '{}', %s)",
            (
                AHORA.date(),
                AHORA,
                Json(
                    {
                        "motivos": {"senal_estructura:C_ALTO": "grupo_alto_mas_de_30"},
                        "bloqueos": [],
                    }
                ),
            ),
        )
        datos = leer_propuestas_meli(conn, ahora=AHORA)
        assert datos["visible"] is True
        assert datos["disponible"] is True


@_skip_db
def test_api_y_html_muestran_el_texto_y_el_aviso_de_campana_pausada(monkeypatch):
    with db_desde_template("orbit_meli_campanas_html", base=_test_dsn(), autocommit=True) as (
        conn,
        _dsn,
    ):
        _amazon_pendiente(conn)
        _siembra_campanas(conn)
        cliente = _cliente(conn, monkeypatch)

        api = cliente.get("/api/dashboard/cortes")
        assert api.status_code == 200
        meli = _datos_meli(api.json())
        textos = {p["tipo"]: p["texto"] for p in meli["abiertas"]}
        assert textos["incluir_publicacion"] == (
            f"Activa esta publicación en la campaña {NOMBRE_ALTO}"
        )
        assert textos["mover_campana"] == f"Pásala de SCALE_ML_ARRAS a {NOMBRE_ALTO}"

        pausadas = meli["campanas_pausadas"]
        assert len(pausadas) == 1
        assert pausadas[0]["campaign_id"] == "C_MEDIO"
        assert pausadas[0]["nombre"] == NOMBRE_MEDIO
        assert pausadas[0]["roas"] == "6"
        assert pausadas[0]["texto"] == (
            f"{NOMBRE_MEDIO} está pausada: actívala con ROAS 6 para que Orbit pueda"
            " mandar publicaciones ahí."
        )

        html = cliente.get("/cortes").text
        assert f"Activa esta publicación en la campaña {NOMBRE_ALTO}" in html
        assert f"Pásala de SCALE_ML_ARRAS a {NOMBRE_ALTO}" in html
        assert f"Pruébala en {NOMBRE_ALTO}: no ha vendido y hay presupuesto sin usar" in html
        assert "Pausa este anuncio: recibió 260 clics y no vendió" in html
        assert f"{NOMBRE_MEDIO} está pausada: actívala con ROAS 6" in html
        assert "data-meli-texto" in html
        assert "data-meli-campana-pausada" in html

        chrome = cliente.get("/api/dashboard/chrome")
        assert chrome.status_code == 200
        assert chrome.json()["propuestas"]["meli"] == 4


@_skip_db
def test_sin_campana_destino_pausada_no_hay_aviso():
    with db_desde_template("orbit_meli_campanas_activas", base=_test_dsn(), autocommit=True) as (
        conn,
        _dsn,
    ):
        _config(conn)
        run_id = _ingesta(conn)
        _campana_estado(conn, run_id, "C_ALTO", NOMBRE_ALTO, "active")
        _campana_estado(conn, run_id, "C_MEDIO", NOMBRE_MEDIO, "active")
        _evaluacion(conn)

        datos = leer_propuestas_meli(conn, ahora=AHORA)
        assert datos["campanas_pausadas"] == []


@_skip_db
def test_texto_degrada_sin_inventar_campana_ni_clics():
    """Regla 3: un contexto viejo o incompleto no inventa nombre ni conteo."""
    with db_desde_template("orbit_meli_campanas_degrada", base=_test_dsn(), autocommit=True) as (
        conn,
        _dsn,
    ):
        _config(conn)
        evaluacion = _evaluacion(conn)
        _propuesta(
            conn,
            evaluacion,
            "incluir_publicacion",
            entidad_id="MLM1",
            contexto={},
        )
        _propuesta(
            conn,
            evaluacion,
            "mover_campana",
            entidad_id="MLM2",
            contexto={},
        )
        _propuesta(
            conn,
            evaluacion,
            "iniciar_prueba",
            entidad_id="MLM3",
            contexto={},
        )
        _propuesta(
            conn,
            evaluacion,
            "terminar_prueba",
            entidad_id="MLM4",
            contexto={},
        )

        datos = leer_propuestas_meli(conn, ahora=AHORA)
        textos = {p["tipo"]: p["texto"] for p in datos["abiertas"]}
        assert textos["incluir_publicacion"] == "Activa esta publicación en Mercado Libre Ads"
        assert textos["mover_campana"] == (
            "Mueve esta publicación a la campaña que le toca por su margen"
        )
        assert textos["iniciar_prueba"] == ("Pruébala: no ha vendido y hay presupuesto sin usar")
        assert textos["terminar_prueba"] == "Pausa este anuncio: no vendió durante la prueba"
        assert "None" not in " ".join(textos.values())


@_skip_db
def test_fallo_al_leer_campanas_deja_las_propuestas_y_pierde_solo_el_aviso():
    """El aviso tiene su savepoint: si la vista falla, las propuestas siguen."""
    with db_desde_template("orbit_meli_campanas_vista", base=_test_dsn(), autocommit=True) as (
        conn,
        _dsn,
    ):
        _siembra_campanas(conn)
        conn.execute("DROP VIEW v_meli_ads_campana_estado_actual")

        datos = leer_propuestas_meli(conn, ahora=AHORA)
        assert datos["visible"] is True
        assert datos["disponible"] is True
        assert len(datos["abiertas"]) == 4
        assert datos["campanas_pausadas"] == []


@_skip_db
@pytest.mark.parametrize("modo", ["off", "shadow"])
def test_fuera_de_live_no_hay_aviso_de_campana(monkeypatch, modo):
    with db_desde_template(f"orbit_meli_campanas_{modo}", base=_test_dsn(), autocommit=True) as (
        conn,
        _dsn,
    ):
        _config(conn, modo=modo)
        run_id = _ingesta(conn)
        _campana_estado(conn, run_id, "C_MEDIO", NOMBRE_MEDIO, "paused")
        # `meli_ads_evaluacion` solo admite shadow/live; con off/shadow la
        # lectura cortocircuita antes de consultarla.
        _evaluacion(conn, modo="shadow")
        _campana_estado(conn, run_id, "C_ALTO", NOMBRE_ALTO, "active")

        datos = leer_propuestas_meli(conn, ahora=AHORA)
        assert datos["visible"] is False
        assert datos["campanas_pausadas"] == []

        cliente = _cliente(conn, monkeypatch)
        html = cliente.get("/cortes").text
        assert "data-meli-campana-pausada" not in html
