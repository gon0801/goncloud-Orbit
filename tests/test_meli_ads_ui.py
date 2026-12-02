"""MELI ADS 01 (bloque M5): proyeccion de Mercado Libre en `/cortes` y `/chrome`.

Estas pruebas llaman las rutas y funciones REALES contra el Postgres de prueba
(`GET /cortes`, `GET /api/dashboard/cortes`, `GET /api/dashboard/chrome` y
`app.meli_ads.lectura.leer_propuestas_meli`) y cubren la fila 7 de la matriz de
fallos del diseno:

- (a) un error SQL REAL (`DROP TABLE meli_ads_propuesta` en la base de prueba)
  deja `/cortes` y `/chrome` en `HTTP 200`, con Amazon intacto y
  `meli_ads.disponible = False` (savepoint real, no un `try` cosmico).
- (b) `off`/`shadow` NO consultan ninguna tabla `meli_ads_*`: con la tabla
  dropeada siguen respondiendo 200 y `disponible = True`.
- (c) `live` suma en `propuestas.meli`, pinta etiquetas humanas (sin el codigo
  crudo `hold`), valida el `permalink` (un enlace inseguro no abre `<a>`) y no
  dispara ninguna llamada a Telegram.

La frescura («Datos al ...» + aviso ambar a los 2 dias) se prueba llamando la
funcion de entrada con un `ahora` inyectado: el reloj real no hace determinista
una prueba de fechas.
"""

from __future__ import annotations

import datetime as dt
import re

import psycopg
import pytest
from fastapi.testclient import TestClient
from helpers.pg import db_desde_template
from psycopg.conninfo import make_conninfo
from psycopg.types.json import Json
from test_api_dashboard import (
    _campana as _campana_amazon,
)
from test_api_dashboard import (
    _ciclo as _ciclo_amazon,
)
from test_api_dashboard import (
    _config_version as _config_amazon,
)
from test_api_dashboard import (
    _decision as _decision_amazon,
)
from test_api_dashboard import (
    _encola_corte as _encola_corte_amazon,
)
from test_api_dashboard import (
    _grupo as _grupo_amazon,
)
from test_api_dashboard import (
    _keyword as _keyword_amazon,
)
from test_fabrica_f2 import _skip_db
from test_schema import _test_dsn

from app.main import app

AHORA = dt.datetime(2026, 11, 29, 18, 0, tzinfo=dt.UTC)  # 12:00 en Mexico City
AYER = dt.date(2026, 11, 28)
PERMALINK_SEGURO = "https://articulo.mercadolibre.com.mx/MLM-1234-camisa"
PERMALINK_INSEGURO = "https://evil.example.com/MLM-1234-camisa"


# ---------------------------------------------------------------------------
# Semillas
# ---------------------------------------------------------------------------


def _config(conn: psycopg.Connection, modo: str) -> int:
    return conn.execute(
        "INSERT INTO config_version (label, settings) VALUES ('prueba', %s) RETURNING id",
        (Json({"meli_ads_propuestas_modo": modo}),),
    ).fetchone()[0]


def _evaluacion(
    conn: psycopg.Connection,
    *,
    fecha_corte: dt.date = AYER,
    modo: str = "live",
    bloqueos: list[dict] | None = None,
) -> int:
    return conn.execute(
        "INSERT INTO meli_ads_evaluacion (fecha_corte, decided_at, modo, politica, entrada,"
        " resultado) VALUES (%s, %s, %s, 'meli_ads_v1', '{}'::jsonb, %s) RETURNING id",
        (fecha_corte, AHORA, modo, Json({"bloqueos": bloqueos or []})),
    ).fetchone()[0]


def _propuesta(
    conn: psycopg.Connection,
    evaluacion_id: int,
    *,
    tipo: str = "subir_presupuesto",
    nivel: str = "campaign",
    entidad_id: str = "C1",
    modo: str = "live",
    estado: str = "abierta",
    titulo: str = "Subir presupuesto de Campana",
    contexto: dict | None = None,
    valores: dict | None = None,
    dinero: str | None = "288.0000",
    cerrada_el: dt.datetime | None = None,
    cierre_motivo: str | None = None,
    medicion: dict | None = None,
) -> int:
    return conn.execute(
        "INSERT INTO meli_ads_propuesta (tipo, nivel, entidad_id, modo, estado, titulo,"
        " accion_humana, resumen, dinero_en_juego, moneda, snapshot_antes, valores_sugeridos,"
        " contexto, evaluacion_id, abierta_el, cerrada_el, cierre_motivo, medicion_14d,"
        " medida_el)"
        " VALUES (%s, %s, %s, %s, %s, %s, 'Sube el presupuesto en Mercado Libre Ads',"
        " 'La campana topa su presupuesto.', %s, 'MXN', '{}'::jsonb, %s, %s, %s, %s, %s, %s,"
        " %s, %s) RETURNING id",
        (
            tipo,
            nivel,
            entidad_id,
            modo,
            estado,
            titulo,
            dinero,
            Json(valores or {}),
            Json(contexto or {}),
            evaluacion_id,
            AHORA - dt.timedelta(days=3),
            cerrada_el,
            cierre_motivo,
            Json(medicion) if medicion is not None else None,
            AHORA if medicion is not None else None,
        ),
    ).fetchone()[0]


def _amazon_pendiente(conn: psycopg.Connection) -> None:
    """Una propuesta de Amazon `pending_veto` (la pantalla nunca queda sola)."""
    ciclo = _ciclo_amazon(conn, platform="amazon_us")
    config = _config_amazon(conn, {})
    campana = _campana_amazon(conn, "amazon_us", "9001", name="Campana A")
    grupo = _grupo_amazon(conn, "amazon_us", "9101", campana)
    keyword = _keyword_amazon(conn, "amazon_us", "9201", grupo, "zapato")
    decision = _decision_amazon(
        conn,
        ciclo,
        keyword,
        kind="negative",
        config_id=config,
        inputs={"motivo": "x"},
        search_term="zapato blanco",
        # El trigger de madurez exige window_end <= decided_at - 10 dias.
        window_end=dt.date(2026, 8, 1),
    )
    _encola_corte_amazon(conn, "amazon_us", keyword, "negative", decision, term="zapato blanco")


def _cliente(conn: psycopg.Connection, monkeypatch) -> TestClient:
    monkeypatch.setenv("ORBIT_DSN_READ", make_conninfo(_test_dsn(), dbname=conn.info.dbname))
    return TestClient(app)


def _drop_propuesta(conn: psycopg.Connection) -> None:
    """Error SQL REAL: la tabla desaparece y la lectura tiene que sobrevivir."""
    conn.execute("DROP TABLE meli_ads_propuesta")


def _datos_meli(datos: dict) -> dict:
    assert "meli_ads" in datos, "el lector de /cortes no expone el bloque meli_ads"
    return datos["meli_ads"]


# ---------------------------------------------------------------------------
# (b) off / shadow: cortocircuito sin tocar las tablas de MeLi Ads
# ---------------------------------------------------------------------------


@_skip_db
@pytest.mark.parametrize("modo", ["off", "shadow"])
def test_modo_sin_live_no_consulta_tablas_meli_ads(monkeypatch, modo):
    """Con la tabla dropeada, `off`/`shadow` siguen en 200 y `disponible=True`."""
    from app.meli_ads.lectura import leer_propuestas_meli

    with db_desde_template(f"orbit_meli_ui_{modo}", base=_test_dsn(), autocommit=True) as (
        conn,
        _dsn,
    ):
        _config(conn, modo)
        _drop_propuesta(conn)

        datos = leer_propuestas_meli(conn)
        assert datos["visible"] is False
        assert datos["disponible"] is True
        assert datos["modo"] == modo
        assert datos["abiertas"] == []
        assert datos["bloqueos"] == []
        assert datos["historial"] == []

        cliente = _cliente(conn, monkeypatch)
        assert cliente.get("/cortes").status_code == 200
        assert cliente.get("/api/dashboard/cortes").status_code == 200
        chrome = cliente.get("/api/dashboard/chrome")
        assert chrome.status_code == 200
        assert chrome.json()["propuestas"]["meli"] is None


# ---------------------------------------------------------------------------
# (a) error SQL real: la pantalla sigue en pie con Amazon intacto
# ---------------------------------------------------------------------------


@_skip_db
def test_error_sql_real_deja_cortes_y_chrome_en_200_con_amazon_intacto(monkeypatch):
    with db_desde_template("orbit_meli_ui_error", base=_test_dsn(), autocommit=True) as (
        conn,
        _dsn,
    ):
        _amazon_pendiente(conn)
        _config(conn, "live")
        _evaluacion(conn)
        _propuesta(conn, _evaluacion(conn))
        _drop_propuesta(conn)

        cliente = _cliente(conn, monkeypatch)

        pagina = cliente.get("/cortes")
        assert pagina.status_code == 200
        html = pagina.text
        assert 'data-pantalla="cortes"' in html
        # Amazon sigue intacto aunque MeLi Ads no se pueda leer.
        assert "zapato blanco" in html
        assert 'data-meli-ads-disponible="false"' in html
        assert "no se pudieron leer" in html

        api = cliente.get("/api/dashboard/cortes")
        assert api.status_code == 200
        cuerpo = api.json()
        assert len(cuerpo["items"]) == 1
        assert cuerpo["items"][0]["search_term"] == "zapato blanco"
        meli = _datos_meli(cuerpo)
        assert meli["visible"] is True
        assert meli["disponible"] is False

        chrome = cliente.get("/api/dashboard/chrome")
        assert chrome.status_code == 200
        assert chrome.json()["propuestas"]["live"] == 1
        assert chrome.json()["propuestas"]["meli"] is None


# ---------------------------------------------------------------------------
# (c) live: suma, etiquetas humanas y permalink seguro
# ---------------------------------------------------------------------------


@_skip_db
def test_live_suma_en_chrome_y_expone_abiertas_y_bloqueos(monkeypatch):
    with db_desde_template("orbit_meli_ui_live", base=_test_dsn(), autocommit=True) as (
        conn,
        _dsn,
    ):
        _amazon_pendiente(conn)
        _config(conn, "live")
        evaluacion = _evaluacion(
            conn,
            bloqueos=[
                {
                    "item_id": "MLM9",
                    "titulo": "Ganadora en hold",
                    "permalink": PERMALINK_SEGURO,
                    "causa": "sin_stock",
                    "ventas_30d": "39407.0000",
                    "stock": 0,
                    "catalogo_estado": "active",
                }
            ],
        )
        _propuesta(conn, evaluacion, entidad_id="C1")
        _propuesta(
            conn,
            evaluacion,
            tipo="incluir_publicacion",
            nivel="item",
            entidad_id="MLM1",
            titulo="Activar publicacion: Camisa",
            contexto={"permalink": PERMALINK_SEGURO},
            dinero=None,
        )

        cliente = _cliente(conn, monkeypatch)

        chrome = cliente.get("/api/dashboard/chrome")
        assert chrome.status_code == 200
        assert chrome.json()["propuestas"]["meli"] == 2
        assert chrome.json()["propuestas"]["live"] == 1

        api = cliente.get("/api/dashboard/cortes")
        assert api.status_code == 200
        meli = _datos_meli(api.json())
        assert meli["visible"] is True
        assert meli["disponible"] is True
        assert meli["modo"] == "live"
        assert meli["fecha_corte"] == AYER.isoformat()
        assert meli["total_abiertas"] == 2
        etiquetas = {p["tipo"]: p["tipo_texto"] for p in meli["abiertas"]}
        assert etiquetas["subir_presupuesto"] == "Subir presupuesto"
        assert etiquetas["incluir_publicacion"] == "Activar publicación"
        assert all(p["estado_texto"] == "Abierta" for p in meli["abiertas"])
        assert meli["bloqueos"][0]["causa_texto"] == "Sin stock"
        assert meli["bloqueos"][0]["permalink"] == PERMALINK_SEGURO


@_skip_db
def test_live_pinta_la_seccion_mercado_libre_con_etiquetas_humanas(monkeypatch):
    with db_desde_template("orbit_meli_ui_html", base=_test_dsn(), autocommit=True) as (
        conn,
        _dsn,
    ):
        _amazon_pendiente(conn)
        _config(conn, "live")
        evaluacion = _evaluacion(
            conn,
            bloqueos=[
                {
                    "item_id": "MLM9",
                    "titulo": "Ganadora detenida",
                    "permalink": PERMALINK_SEGURO,
                    "causa": "hold_revisar_stock",
                    "ventas_30d": "12000.0000",
                    "stock": 18,
                    "catalogo_estado": "active",
                }
            ],
        )
        _propuesta(
            conn,
            evaluacion,
            tipo="incluir_publicacion",
            nivel="item",
            entidad_id="MLM1",
            titulo="Activar publicacion: Camisa",
            contexto={"permalink": PERMALINK_SEGURO},
            dinero=None,
        )
        _propuesta(
            conn,
            evaluacion,
            estado="aplicada_observada",
            cerrada_el=AHORA - dt.timedelta(days=20),
            cierre_motivo="presupuesto_subido",
            medicion={
                "cerrada_el": (AYER - dt.timedelta(days=20)).isoformat(),
                "antes": {"dias": 14, "cost": "900.0000", "ventas": "3000.0000"},
                "despues": {"dias": 14, "cost": "1200.0000", "ventas": "5100.0000"},
            },
        )

        html = _cliente(conn, monkeypatch).get("/cortes").text

        assert "Mercado Libre Ads" in html
        assert "Datos al" in html
        assert "Activar publicación" in html
        assert "Ganadoras detenidas en Mercado Libre" in html
        assert "Detenida en MeLi (revisar stock o publicación)" in html
        # El registro de etiquetas que viaja a `Orbit.etiqueta` (base.html)
        # lleva los codigos: la comprobacion es sobre el texto visible de la
        # seccion, que es donde el lector no debe ver `hold` ni codigos crudos.
        seccion = html[html.index("data-meli-ads") : html.index('class="oportunidad-detalle"')]
        assert "hold_revisar_stock" not in seccion
        assert not re.search(r"\bhold\b", seccion)
        assert ">abierta<" not in seccion
        assert "Historial reciente" in seccion
        assert "14 días antes" in seccion and "después" in seccion
        # El enlace externo lleva rel seguro.
        assert f'href="{PERMALINK_SEGURO}"' in html
        assert 'rel="noopener noreferrer"' in html


@_skip_db
def test_live_muestra_el_acos_objetivo_sugerido_de_la_campana(monkeypatch):
    """Devin (PR #834): el ajuste de campana guarda el ACoS recomendado en
    `valores_sugeridos`; la tarjeta debe mostrarlo. La variante sin ventas
    propone revisar una pausa y deja `acos_target` en None: no inventa un
    porcentaje (regla 3)."""
    with db_desde_template("orbit_meli_ui_acos", base=_test_dsn(), autocommit=True) as (
        conn,
        _dsn,
    ):
        _config(conn, "live")
        evaluacion = _evaluacion(conn)
        con_objetivo = _propuesta(
            conn,
            evaluacion,
            tipo="ajustar_acos_margen",
            nivel="campaign",
            entidad_id="CML1",
            titulo="Revisar ACoS sobre margen: Campana MK",
            valores={"acos_target": "21.25"},
            dinero="2100.0000",
        )
        sin_objetivo = _propuesta(
            conn,
            evaluacion,
            tipo="ajustar_acos_margen",
            nivel="campaign",
            entidad_id="CML2",
            titulo="Revisar ACoS sobre margen: Campana sin ventas",
            valores={"acos_target": None, "pausar": True},
            dinero="2500.0000",
        )
        # La variante de anuncio guarda su propio campo (`acos_objetivo_pct`),
        # no `acos_target`: la proyeccion de campana no debe exponerlo.
        de_anuncio = _propuesta(
            conn,
            evaluacion,
            tipo="ajustar_acos_margen",
            nivel="item",
            entidad_id="MLM77",
            titulo="Revisar ACoS sobre margen: Camisa",
            valores={"acos_objetivo_pct": "30"},
            dinero="600.0000",
        )

        cliente = _cliente(conn, monkeypatch)
        api = cliente.get("/api/dashboard/cortes").json()
        por_id = {prop["id"]: prop for prop in _datos_meli(api)["abiertas"]}
        assert por_id[con_objetivo]["acos_objetivo_pct"] == "21.25"
        assert por_id[sin_objetivo]["acos_objetivo_pct"] is None
        # Un nivel item jamas expone el campo: el ACoS objetivo es de campana.
        assert por_id[de_anuncio]["acos_objetivo_pct"] is None

        html = cliente.get("/cortes").text
        seccion = html[html.index("data-meli-ads") : html.index('class="oportunidad-detalle"')]
        assert "ACoS objetivo sugerido: 21.25 %" in seccion
        assert seccion.count("ACoS objetivo sugerido") == 1


@_skip_db
def test_live_no_pinta_enlace_para_un_permalink_inseguro(monkeypatch):
    with db_desde_template("orbit_meli_ui_xss", base=_test_dsn(), autocommit=True) as (
        conn,
        _dsn,
    ):
        _config(conn, "live")
        evaluacion = _evaluacion(conn)
        _propuesta(
            conn,
            evaluacion,
            tipo="incluir_publicacion",
            nivel="item",
            entidad_id="MLM1",
            contexto={"permalink": PERMALINK_INSEGURO},
            dinero=None,
        )

        cliente = _cliente(conn, monkeypatch)
        api = cliente.get("/api/dashboard/cortes").json()
        meli = _datos_meli(api)
        assert meli["abiertas"][0]["permalink"] is None

        html = cliente.get("/cortes").text
        assert "evil.example.com" not in html
        assert "javascript:" not in html


@_skip_db
def test_live_no_dispara_telegram(monkeypatch):
    """Cero avisos por propuestas: ningun camino de envio se toca."""
    from app import notifica

    def _prohibido(*_args, **_kwargs):
        raise AssertionError("una propuesta de MeLi Ads jamas envia avisos")

    monkeypatch.setattr(notifica, "envia_aviso", _prohibido)
    monkeypatch.setattr(notifica, "_envia_texto", _prohibido)

    with db_desde_template("orbit_meli_ui_tg", base=_test_dsn(), autocommit=True) as (
        conn,
        _dsn,
    ):
        _config(conn, "live")
        evaluacion = _evaluacion(conn)
        _propuesta(conn, evaluacion)

        cliente = _cliente(conn, monkeypatch)
        assert cliente.get("/cortes").status_code == 200
        assert cliente.get("/api/dashboard/cortes").status_code == 200
        assert cliente.get("/api/dashboard/chrome").status_code == 200
        assert notifica.canal_activo() is False


# ---------------------------------------------------------------------------
# Frescura: «Datos al <fecha>» y aviso ambar a los 2 dias de atraso
# ---------------------------------------------------------------------------


@_skip_db
def test_frescura_marca_atraso_de_mas_de_dos_dias():
    from app.meli_ads.lectura import leer_propuestas_meli

    with db_desde_template("orbit_meli_ui_frescura", base=_test_dsn(), autocommit=True) as (
        conn,
        _dsn,
    ):
        _config(conn, "live")
        _evaluacion(conn)

        al_dia = leer_propuestas_meli(conn, ahora=AHORA)
        assert al_dia["fecha_corte"] == AYER.isoformat()
        assert al_dia["atraso_dias"] == 1
        assert al_dia["aviso_atraso"] is False

        tarde = leer_propuestas_meli(conn, ahora=dt.datetime(2026, 12, 5, 18, 0, tzinfo=dt.UTC))
        assert tarde["atraso_dias"] == 7
        assert tarde["aviso_atraso"] is True


@_skip_db
def test_live_sin_corrida_no_inventa_fecha_de_corte():
    from app.meli_ads.lectura import leer_propuestas_meli

    with db_desde_template("orbit_meli_ui_sin_corrida", base=_test_dsn(), autocommit=True) as (
        conn,
        _dsn,
    ):
        _config(conn, "live")

        datos = leer_propuestas_meli(conn, ahora=AHORA)
        assert datos["visible"] is True
        assert datos["disponible"] is True
        assert datos["fecha_corte"] is None
        assert datos["atraso_dias"] is None
        assert datos["aviso_atraso"] is False


# ---------------------------------------------------------------------------
# Contador de la pantalla: shell.js suma propuestas.meli
# ---------------------------------------------------------------------------


def test_shell_suma_las_propuestas_de_meli_al_contador():
    """El badge de Oportunidades suma el campo nuevo sin perder el de Amazon."""
    from pathlib import Path

    from app import ui

    shell = (Path(ui.__file__).resolve().parent / "static" / "js" / "shell.js").read_text(
        encoding="utf-8"
    )
    assert "prop.meli" in shell
    assert "Number(prop.live)" in shell
    assert "pendientes" in shell


def test_cortes_js_descarta_propuestas_de_meli_con_el_token():
    """El boton Descartar de Mercado Libre usa el endpoint y el header token."""
    from pathlib import Path

    from app import ui

    cortes_js = (Path(ui.__file__).resolve().parent / "static" / "js" / "cortes.js").read_text(
        encoding="utf-8"
    )
    assert "data-descartar-meli" in cortes_js
    assert "/api/ads-optimizer/meli-ads/propuestas/" in cortes_js
    assert "/descartar" in cortes_js


@_skip_db
def test_live_dice_en_que_campana_vive_la_publicacion(monkeypatch):
    """Caso real del 2026-11-29: la tarjeta pedia activar una publicacion sin
    decir que su campana (NEW_LAUNCH_ARRAS) estaba pausada. La campana sale de
    la foto vigente, asi que tambien la ven las propuestas abiertas antes del
    arreglo; una propuesta de campana no lleva la linea."""
    with db_desde_template("orbit_meli_ui_campana", base=_test_dsn(), autocommit=True) as (
        conn,
        _dsn,
    ):
        _config(conn, "live")
        run_id = conn.execute(
            "INSERT INTO ingest_run (source) VALUES ('meli_ads_detalle') RETURNING id"
        ).fetchone()[0]
        conn.execute(
            "UPDATE ingest_run SET ok = true, finished_at = %s WHERE id = %s", (AHORA, run_id)
        )
        conn.execute(
            "INSERT INTO meli_ads_campana_estado_obs (campaign_id, observed_at, nombre, status,"
            " ingest_run_id) VALUES ('356150422', %s, 'NEW_LAUNCH_ARRAS', 'paused', %s)",
            (AHORA, run_id),
        )
        conn.execute(
            "INSERT INTO meli_ads_anuncio_estado_obs (item_id, observed_at, campaign_id,"
            " ad_status, ingest_run_id) VALUES ('MLM4766746790', %s, '356150422', 'paused', %s)",
            (AHORA, run_id),
        )
        evaluacion = _evaluacion(conn)
        de_item = _propuesta(
            conn,
            evaluacion,
            tipo="incluir_publicacion",
            nivel="item",
            entidad_id="MLM4766746790",
            titulo="Activar publicacion: Arras Matrimoniales Oro 24k",
            dinero=None,
        )
        de_campana = _propuesta(conn, evaluacion, entidad_id="356150422")

        cliente = _cliente(conn, monkeypatch)
        por_id = {
            prop["id"]: prop
            for prop in _datos_meli(cliente.get("/api/dashboard/cortes").json())["abiertas"]
        }
        assert por_id[de_item]["campana_actual"] == "NEW_LAUNCH_ARRAS (pausada)"
        assert por_id[de_campana]["campana_actual"] is None

        html = cliente.get("/cortes").text
        seccion = html[html.index("data-meli-ads") : html.index('class="oportunidad-detalle"')]
        assert "Campaña actual: <span data-dato-libre>NEW_LAUNCH_ARRAS (pausada)</span>" in seccion
        assert seccion.count("data-meli-campana") == 1
