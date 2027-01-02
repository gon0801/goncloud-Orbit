"""VENTAS 01 C.6: la meta que uso el motor sale de un solo lector.

`target_margen_del_ciclo` lee el ultimo ciclo propio (sin reanudacion) que
guardo un bloque `target`, sea `done` o con la decision comprometida, y usa su
`target_aplicado` sin mirar la procedencia. Un ciclo de solo presupuesto, de
aprobacion manual o una reanudacion no lo borran; unas notas nulas o rotas se
saltan sin 500; un bloque con la meta nula usa la meta manual de ESE ciclo (su
`setting`, no la de hoy) y no busca mas atras.

Con un ciclo, las pantallas muestran SIEMPRE lo que aplico ese ajuste. Si la
fila de la meta propia de la plataforma se edito despues del ciclo (con
goals_write.edita_goal, tenga o no valor), la aplicada es la que el ciclo
congelo por hoja con `goal_plataforma` en `target_acos_ciclo` o, si no la
congelo, la del bloque; y un solo aviso dice que lo guardado entra en el
siguiente ajuste. Resumen, Dinero, Ajustes y Temporadas dicen lo mismo y MeLi
sigue «Sin meta».
"""

from __future__ import annotations

import datetime as dt
import json
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from psycopg.types.json import Json
from test_schema import _postgres_obligatorio_ausente

from app.main import app
from tests.helpers.pg import db_desde_template

_skip_db = pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)

INICIO = dt.datetime(2026, 12, 30, 12, 0, tzinfo=dt.UTC)
CONFIG_ANTES = dt.datetime(2026, 12, 1, 0, 0, tzinfo=dt.UTC)
CONFIG_DESPUES = dt.datetime(2026, 12, 31, 10, 0, tzinfo=dt.UTC)
AVISO_CONFIG = (
    "La configuración o los objetivos se guardaron después del ajuste del 30 dic:"
    " entran en el siguiente ajuste."
)
FRASES_DE_MARGEN = ("sale de tu margen", "el motor no pudo medir")


def _config(conn, settings: dict | None = None, *, creada: dt.datetime = CONFIG_ANTES) -> int:
    return conn.execute(
        "INSERT INTO config_version (label, settings, created_at) VALUES (%s, %s, %s) RETURNING id",
        (
            "test-c6",
            Json(settings if settings is not None else {"ads_optimizer_mode": "live"}),
            creada,
        ),
    ).fetchone()[0]


def _ciclo(
    conn,
    plataforma: str,
    notas,
    *,
    inicio: dt.datetime,
    status: str = "done",
    comprometido: bool = True,
    resume_of: int | None = None,
) -> int:
    """Ciclo sembrado tal cual lo deja el motor (notas TEXT con JSON)."""
    texto = None if notas is None else (notas if isinstance(notas, str) else json.dumps(notas))
    cid = conn.execute(
        "INSERT INTO optimizer_cycle (motor, mode, platform, status, started_at, finished_at,"
        " decisions_count, notes, resume_of)"
        " VALUES ('ads_optimizer', 'live', %s::platform, %s, %s, %s, 0, %s, %s) RETURNING id",
        (plataforma, status, inicio, inicio, texto, resume_of),
    ).fetchone()[0]
    if comprometido:
        conn.execute(
            "UPDATE optimizer_cycle SET decision_committed_at = finished_at WHERE id = %s",
            (cid,),
        )
    return cid


def _medido(meta: str | None, *, setting: str | None = None) -> dict:
    """Bloque `target` como lo deja el motor: `setting` es la meta manual de
    Ajustes que habia en ESE ciclo."""
    return {
        "target": {
            "version": "target_v2",
            "procedencia": "margen_plataforma" if meta is not None else None,
            "motivo_abstencion": None,
            "convergiendo_a_setting": False,
            "target_aplicado": meta,
            "setting": setting,
        }
    }


def _manual_sin_margen(setting: str | None) -> dict:
    """Bloque `target` con el margen apagado: el motor aplico la meta manual."""
    return {
        "target": {
            "version": "target_v2",
            "procedencia": None,
            "motivo_abstencion": "sin_fraccion",
            "convergiendo_a_setting": False,
            "target_aplicado": None,
            "setting": setting,
        }
    }


def _goal_plataforma(
    conn,
    plataforma: str,
    meta: str | None,
    *,
    creado: dt.datetime = CONFIG_ANTES,
    editado: dt.datetime = CONFIG_ANTES,
) -> int:
    """Meta propia de la plataforma (`ads_optimizer_goal` de scope platform)."""
    moneda = {"amazon_mx": "MXN", "amazon_us": "USD"}[plataforma]
    piso, techo = ("1.00", "45.00") if moneda == "MXN" else ("0.10", "2.50")
    return conn.execute(
        "INSERT INTO ads_optimizer_goal (scope, platform, target_acos_pct, bid_floor,"
        " bid_ceiling, bid_currency, enabled, mode, created_at, updated_at)"
        " VALUES ('platform', %s::platform, %s, %s, %s, %s, true, 'shadow', %s, %s)"
        " RETURNING id",
        (plataforma, meta, piso, techo, moneda, creado, editado),
    ).fetchone()[0]


def _entidad(conn, plataforma: str = "amazon_mx") -> int:
    """Una entidad cualquiera para colgar de ella el target congelado del ciclo."""
    return conn.execute(
        "INSERT INTO ad_entity (platform, kind, external_id) VALUES (%s::platform, 'campaign',"
        " 'ciclo-demo') RETURNING id",
        (plataforma,),
    ).fetchone()[0]


def _congela(
    conn,
    ciclo: int,
    entidad: int,
    meta: str,
    *,
    procedencia: str = "goal_plataforma",
    cuando: dt.datetime = INICIO,
) -> None:
    """Fila de `target_acos_ciclo`: lo que la cascada dio a esa hoja en el ciclo."""
    conn.execute(
        "INSERT INTO target_acos_ciclo (cycle_id, ad_entity_id, decided_at, target_acos_pct,"
        " procedencia) VALUES (%s, %s, %s, %s, %s)",
        (ciclo, entidad, cuando, meta, procedencia),
    )


def _cliente(monkeypatch, dsn: str) -> TestClient:
    monkeypatch.setenv("ORBIT_DSN_READ", dsn)
    return TestClient(app)


def _settings_de(cliente: TestClient, plataforma: str = "amazon_mx") -> dict:
    resp = cliente.get("/api/dashboard/settings")
    assert resp.status_code == 200, resp.text
    plats = {p["plataforma"]: p for p in resp.json()["plataformas"]}
    return plats[plataforma]


@_skip_db
def test_c6_solo_presupuesto_aprobacion_y_reanudacion_no_borran_la_meta(monkeypatch):
    with db_desde_template("orbit_c6_meta") as (conn, dsn):
        _config(conn)
        normal = _ciclo(conn, "amazon_mx", _medido("31.84"), inicio=INICIO)
        # Solo presupuesto: no guarda bloque `target`.
        _ciclo(
            conn,
            "amazon_mx",
            {"presupuesto": {"lotes": 1}},
            inicio=INICIO + dt.timedelta(hours=1),
        )
        # Aprobacion manual de un presupuesto: tampoco guarda `target`.
        _ciclo(
            conn,
            "amazon_mx",
            {"presupuesto_autorizacion": {"confirmadas": 2}},
            inicio=INICIO + dt.timedelta(hours=2),
        )
        # Reanudacion del ciclo normal: resume_of no cuenta como ciclo propio.
        _ciclo(
            conn,
            "amazon_mx",
            {"resume_of": normal},
            inicio=INICIO + dt.timedelta(hours=3),
            resume_of=normal,
        )
        # Ciclo en marcha: hasta que comprometa no pisa la meta.
        _ciclo(
            conn,
            "amazon_mx",
            _medido("12.00"),
            inicio=INICIO + dt.timedelta(hours=4),
            status="running",
            comprometido=False,
        )
        conn.commit()
        cliente = _cliente(monkeypatch, dsn)

        resumen = cliente.get("/api/dashboard/resumen")
        assert resumen.status_code == 200, resumen.text
        metas = resumen.json()["metas_acos"]
        assert metas["amazon_mx"] == "31.84"
        assert metas["meli"] is None
        assert resumen.json()["metas_acos_ajuste"]["amazon_mx"]["fecha"].startswith("2026-12-30")

        plataforma = _settings_de(cliente)
        assert plataforma["target_vigente"] == {"valor": "31.84", "peldano": "margen_plataforma"}
        assert plataforma["target_ajuste"]["fecha"].startswith("2026-12-30")

        dinero = cliente.get("/donde-poner-el-dinero", params={"plataforma": "amazon_mx"})
        assert dinero.status_code == 200, dinero.text
        assert "meta 31.84 %" in dinero.text

        temporadas = cliente.get("/settings/temporadas")
        assert temporadas.status_code == 200, temporadas.text
        assert "Hoy tu meta es 31.84 % (sale de tu margen; ajuste del 30 dic)." in temporadas.text


@_skip_db
def test_c6_notes_nulas_o_rotas_se_saltan_sin_500(monkeypatch):
    with db_desde_template("orbit_c6_notas") as (conn, dsn):
        _config(conn)
        _ciclo(conn, "amazon_mx", _medido("31.84"), inicio=INICIO)
        _ciclo(conn, "amazon_mx", None, inicio=INICIO + dt.timedelta(hours=1))
        _ciclo(
            conn,
            "amazon_mx",
            "rastro: ciclo muerto (lock expirado, reclamado por x)",
            inicio=INICIO + dt.timedelta(hours=2),
        )
        _ciclo(conn, "amazon_mx", "[1, 2, 3]", inicio=INICIO + dt.timedelta(hours=3))
        _ciclo(
            conn,
            "amazon_mx",
            {"target": "no es un bloque"},
            inicio=INICIO + dt.timedelta(hours=4),
        )
        conn.commit()
        cliente = _cliente(monkeypatch, dsn)

        resumen = cliente.get("/api/dashboard/resumen")
        assert resumen.status_code == 200, resumen.text
        assert resumen.json()["metas_acos"]["amazon_mx"] == "31.84"
        assert _settings_de(cliente)["target_vigente"]["valor"] == "31.84"


@_skip_db
def test_c6_abstencion_con_meta_usa_el_aplicado_sin_mirar_la_procedencia(monkeypatch):
    with db_desde_template("orbit_c6_abstencion") as (conn, dsn):
        _config(conn, {"ads_optimizer_mode": "live", "ads_target_acos_pct_amazon_mx": 20})
        _ciclo(conn, "amazon_mx", _medido("31.84"), inicio=INICIO)
        _ciclo(
            conn,
            "amazon_mx",
            {
                "target": {
                    "version": "target_v2",
                    "procedencia": None,
                    "motivo_abstencion": "ventana_corta",
                    "convergiendo_a_setting": True,
                    "target_aplicado": "30.50",
                }
            },
            inicio=INICIO + dt.timedelta(days=1),
        )
        conn.commit()
        cliente = _cliente(monkeypatch, dsn)

        plataforma = _settings_de(cliente)
        assert plataforma["target_vigente"] == {"valor": "30.50", "peldano": "margen_plataforma"}
        assert plataforma["target_ajuste"]["fecha"].startswith("2026-12-31")

        resumen = cliente.get("/api/dashboard/resumen")
        assert resumen.status_code == 200, resumen.text
        assert resumen.json()["metas_acos"]["amazon_mx"] == "30.50"

        dinero = cliente.get("/donde-poner-el-dinero", params={"plataforma": "amazon_mx"})
        assert dinero.status_code == 200, dinero.text
        assert "meta 30.50 %" in dinero.text

        temporadas = cliente.get("/settings/temporadas")
        assert temporadas.status_code == 200, temporadas.text
        assert "Hoy tu meta es 30.50 %" in temporadas.text
        assert "sale de tu margen" not in temporadas.text


@_skip_db
def test_c6_bloque_con_meta_nula_deja_la_meta_de_ajustes_sin_buscar_atras(monkeypatch):
    with db_desde_template("orbit_c6_nula") as (conn, dsn):
        _config(conn, {"ads_optimizer_mode": "live", "ads_target_acos_pct_amazon_mx": 22})
        _ciclo(conn, "amazon_mx", _medido("31.84", setting="22"), inicio=INICIO)
        _ciclo(
            conn,
            "amazon_mx",
            _manual_sin_margen("22"),
            inicio=INICIO + dt.timedelta(days=1),
        )
        conn.commit()
        cliente = _cliente(monkeypatch, dsn)

        plataforma = _settings_de(cliente)
        assert plataforma["target_vigente"] == {"valor": "22", "peldano": "setting_plataforma"}
        assert plataforma["target_ajuste"]["fecha"].startswith("2026-12-31")

        resumen = cliente.get("/api/dashboard/resumen")
        assert resumen.status_code == 200, resumen.text
        assert resumen.json()["metas_acos"]["amazon_mx"] == "22"

        html = cliente.get("/settings").text
        assert "31.84" not in html
        assert "viene de: Meta manual de la plataforma · ajuste del 31 dic" in html

        temporadas = cliente.get("/settings/temporadas")
        assert temporadas.status_code == 200, temporadas.text
        assert "Hoy tu meta es 22 % (ajuste del 31 dic)." in temporadas.text
        assert "31.84" not in temporadas.text
        for frase in FRASES_DE_MARGEN:
            assert frase not in temporadas.text, frase


@_skip_db
def test_c6_meta_manual_guardada_despues_no_explica_el_ciclo_pasado(monkeypatch):
    """P1 de la auditoria del conjunto: con el margen apagado el ciclo guardo
    `target_aplicado` nulo y `setting: 23`; una hora despues alguien guardo 26
    en Ajustes sin ciclo nuevo. Las cuatro pantallas dicen 23 %, el ajuste del
    30 dic y que lo nuevo entra en el siguiente ajuste."""
    with db_desde_template("orbit_c6_manual_nueva") as (conn, dsn):
        _config(
            conn,
            {"ads_optimizer_mode": "live", "ads_target_acos_pct_amazon_mx": 23},
        )
        _ciclo(conn, "amazon_mx", _manual_sin_margen("23"), inicio=INICIO)
        _config(
            conn,
            {"ads_optimizer_mode": "live", "ads_target_acos_pct_amazon_mx": 26},
            creada=dt.datetime(2026, 12, 30, 13, 0, tzinfo=dt.UTC),
        )
        conn.commit()
        cliente = _cliente(monkeypatch, dsn)

        plataforma = _settings_de(cliente)
        assert plataforma["target_vigente"] == {"valor": "23", "peldano": "setting_plataforma"}
        assert plataforma["target_manual_pct"] == "26"
        assert plataforma["target_ajuste"]["fecha"].startswith("2026-12-30")
        assert plataforma["target_ajuste"]["config_despues"] is True
        assert plataforma["target_ajuste"]["sin_medir"] is False

        resumen = cliente.get("/")
        assert resumen.status_code == 200, resumen.text
        assert "Meta 23.00 % · ajuste del 30 dic" in resumen.text
        assert AVISO_CONFIG in resumen.text

        dinero = cliente.get("/donde-poner-el-dinero", params={"plataforma": "amazon_mx"})
        assert dinero.status_code == 200, dinero.text
        assert "meta 23.00 % (ajuste del 30 dic)" in dinero.text
        assert AVISO_CONFIG in dinero.text

        ajustes = cliente.get("/settings")
        assert ajustes.status_code == 200, ajustes.text
        assert "viene de: Meta manual de la plataforma · ajuste del 30 dic" in ajustes.text
        assert AVISO_CONFIG in ajustes.text

        temporadas = cliente.get("/settings/temporadas")
        assert temporadas.status_code == 200, temporadas.text
        assert "Hoy tu meta es 23 % (ajuste del 30 dic)." in temporadas.text
        assert AVISO_CONFIG in temporadas.text
        for frase in FRASES_DE_MARGEN:
            assert frase not in temporadas.text, frase
        for html in (resumen.text, dinero.text, ajustes.text, temporadas.text):
            assert "26.00 %" not in html

        api = cliente.get("/api/dashboard/resumen")
        assert api.status_code == 200, api.text
        assert api.json()["metas_acos"]["amazon_mx"] == "23"
        assert api.json()["metas_acos_ajuste"]["amazon_mx"]["config_despues"] is True


@_skip_db
def test_c6_margen_encendido_que_luego_se_apaga_conserva_la_meta_aplicada(monkeypatch):
    """El ciclo aplico el margen (31.84) y despues se apago el margen: hasta el
    siguiente ajuste las pantallas dicen 31.84 %, con la fecha y el aviso."""
    with db_desde_template("orbit_c6_apagado") as (conn, dsn):
        _config(
            conn,
            {
                "ads_optimizer_mode": "live",
                "ads_target_acos_pct_amazon_mx": 20,
                "ads_target_fraccion_margen_amazon_mx": "0.6",
            },
        )
        _ciclo(conn, "amazon_mx", _medido("31.84", setting="20"), inicio=INICIO)
        _config(
            conn,
            {"ads_optimizer_mode": "live", "ads_target_acos_pct_amazon_mx": 20},
            creada=CONFIG_DESPUES,
        )
        conn.commit()
        cliente = _cliente(monkeypatch, dsn)

        plataforma = _settings_de(cliente)
        assert plataforma["target_vigente"] == {"valor": "31.84", "peldano": "margen_plataforma"}
        assert plataforma["target_ajuste"]["fecha"].startswith("2026-12-30")
        assert plataforma["target_ajuste"]["config_despues"] is True

        resumen = cliente.get("/")
        assert resumen.status_code == 200, resumen.text
        assert "Meta 31.84 % · ajuste del 30 dic" in resumen.text
        assert AVISO_CONFIG in resumen.text

        dinero = cliente.get("/donde-poner-el-dinero", params={"plataforma": "amazon_mx"})
        assert dinero.status_code == 200, dinero.text
        assert "meta 31.84 % (ajuste del 30 dic)" in dinero.text
        assert AVISO_CONFIG in dinero.text

        ajustes = cliente.get("/settings")
        assert ajustes.status_code == 200, ajustes.text
        assert "viene de: Margen de la plataforma · ajuste del 30 dic" in ajustes.text
        assert AVISO_CONFIG in ajustes.text

        temporadas = cliente.get("/settings/temporadas")
        assert temporadas.status_code == 200, temporadas.text
        assert "Hoy tu meta es 31.84 % (sale de tu margen; ajuste del 30 dic)." in temporadas.text
        assert AVISO_CONFIG in temporadas.text


def _edita(conn, goal_id: int, **cambios) -> dict:
    """Edita la meta propia por el camino real (goals_write.edita_goal)."""
    from app import goals_write

    return goals_write.edita_goal(conn, goal_id, updated_at=CONFIG_DESPUES, **cambios)


def _pantallas(cliente: TestClient) -> dict[str, str]:
    """Las cuatro rutas reales donde se ve la meta (el HTML tal cual)."""
    respuestas = {
        "resumen": cliente.get("/"),
        "ajustes": cliente.get("/settings"),
        "dinero": cliente.get("/donde-poner-el-dinero", params={"plataforma": "amazon_mx"}),
        "temporadas": cliente.get("/settings/temporadas"),
    }
    for nombre, resp in respuestas.items():
        assert resp.status_code == 200, (nombre, resp.text)
    return {nombre: resp.text for nombre, resp in respuestas.items()}


@_skip_db
def test_c6_meta_propia_editada_a_otro_valor_no_se_atribuye_al_ajuste(monkeypatch):
    """El 30 dic la meta propia de la plataforma era 24 % y el ciclo la aplico
    (congelada por hoja con procedencia goal_plataforma). El 31 se edita a
    28 % con goals_write.edita_goal, sin ciclo nuevo: las cuatro pantallas
    siguen diciendo 24 % con la fecha del ajuste y el aviso, y el 28 % no
    aparece como meta."""
    with db_desde_template("orbit_c6_goal_otro") as (conn, dsn):
        _config(conn, {"ads_optimizer_mode": "live", "ads_target_acos_pct_amazon_mx": 20})
        goal_id = _goal_plataforma(
            conn, "amazon_mx", "24.00", creado=CONFIG_ANTES, editado=CONFIG_ANTES
        )
        ciclo = _ciclo(conn, "amazon_mx", _manual_sin_margen("20"), inicio=INICIO)
        _congela(conn, ciclo, _entidad(conn), "24.00")
        _edita(conn, goal_id, target_acos_pct=Decimal("28.00"))
        conn.commit()
        cliente = _cliente(monkeypatch, dsn)

        plataforma = _settings_de(cliente)
        assert plataforma["target_vigente"] == {"valor": "24.00", "peldano": "goal_plataforma"}
        assert plataforma["target_ajuste"]["fecha"].startswith("2026-12-30")
        assert plataforma["target_ajuste"]["config_despues"] is True
        assert plataforma["goal"]["target"] == "28.00"

        html = _pantallas(cliente)
        assert "Meta 24.00 % · ajuste del 30 dic" in html["resumen"]
        assert "meta 24.00 % (ajuste del 30 dic)" in html["dinero"]
        assert "viene de: Meta de la plataforma · ajuste del 30 dic" in html["ajustes"]
        assert "Hoy tu meta es 24 % (ajuste del 30 dic)." in html["temporadas"]
        for nombre, texto in html.items():
            assert AVISO_CONFIG in texto, nombre
            assert "28.00 %" not in texto, nombre
        assert "Hoy tu meta es 28" not in html["temporadas"]


@_skip_db
def test_c6_meta_propia_limpiada_despues_del_ciclo_conserva_la_aplicada(monkeypatch):
    """La meta propia era 24 % y el ciclo la aplico; el 31 se limpia
    (limpia_target=True), sin ciclo nuevo: las pantallas siguen diciendo 24 %
    con la fecha y el aviso, no la meta manual de hoy (20 %)."""
    with db_desde_template("orbit_c6_goal_limpia") as (conn, dsn):
        _config(conn, {"ads_optimizer_mode": "live", "ads_target_acos_pct_amazon_mx": 20})
        goal_id = _goal_plataforma(
            conn, "amazon_mx", "24.00", creado=CONFIG_ANTES, editado=CONFIG_ANTES
        )
        ciclo = _ciclo(conn, "amazon_mx", _manual_sin_margen("20"), inicio=INICIO)
        _congela(conn, ciclo, _entidad(conn), "24.00")
        _edita(conn, goal_id, limpia_target=True)
        conn.commit()
        cliente = _cliente(monkeypatch, dsn)

        plataforma = _settings_de(cliente)
        assert plataforma["target_vigente"] == {"valor": "24.00", "peldano": "goal_plataforma"}
        assert plataforma["target_ajuste"]["config_despues"] is True
        assert plataforma["goal"]["target"] is None

        html = _pantallas(cliente)
        assert "Meta 24.00 % · ajuste del 30 dic" in html["resumen"]
        assert "meta 24.00 % (ajuste del 30 dic)" in html["dinero"]
        assert "viene de: Meta de la plataforma · ajuste del 30 dic" in html["ajustes"]
        assert "Hoy tu meta es 24 % (ajuste del 30 dic)." in html["temporadas"]
        for nombre, texto in html.items():
            assert AVISO_CONFIG in texto, nombre
            assert "20.00 %" not in texto, nombre


@_skip_db
def test_c6_meta_propia_puesta_por_primera_vez_conserva_la_del_bloque(monkeypatch):
    """La fila de la meta propia ya existia con valor nulo y el ciclo aplico el
    margen (31.84 %): al poner 28 % por primera vez, sin ciclo nuevo, las
    pantallas siguen diciendo 31.84 % con la fecha y el aviso, y el 28 % no
    aparece como meta."""
    with db_desde_template("orbit_c6_goal_primera") as (conn, dsn):
        _config(conn, {"ads_optimizer_mode": "live", "ads_target_acos_pct_amazon_mx": 20})
        goal_id = _goal_plataforma(
            conn, "amazon_mx", None, creado=CONFIG_ANTES, editado=CONFIG_ANTES
        )
        # Sin filas goal_plataforma en target_acos_ciclo: la meta propia (sin
        # valor) no goberno ese ciclo; el ciclo aplico el margen.
        _ciclo(conn, "amazon_mx", _medido("31.84", setting="20"), inicio=INICIO)
        _edita(conn, goal_id, target_acos_pct=Decimal("28.00"))
        conn.commit()
        cliente = _cliente(monkeypatch, dsn)

        plataforma = _settings_de(cliente)
        assert plataforma["target_vigente"] == {"valor": "31.84", "peldano": "margen_plataforma"}
        assert plataforma["target_ajuste"]["fecha"].startswith("2026-12-30")
        assert plataforma["target_ajuste"]["config_despues"] is True
        assert plataforma["goal"]["target"] == "28.00"

        html = _pantallas(cliente)
        assert "Meta 31.84 % · ajuste del 30 dic" in html["resumen"]
        assert "meta 31.84 % (ajuste del 30 dic)" in html["dinero"]
        assert "viene de: Margen de la plataforma · ajuste del 30 dic" in html["ajustes"]
        assert (
            "Hoy tu meta es 31.84 % (sale de tu margen; ajuste del 30 dic)." in html["temporadas"]
        )
        for nombre, texto in html.items():
            assert AVISO_CONFIG in texto, nombre
            assert "28.00 %" not in texto, nombre
        assert "Hoy tu meta es 28" not in html["temporadas"]


@_skip_db
def test_c6_meta_propia_editar_solo_una_puja_conserva_la_aplicada(monkeypatch):
    """Editar solo un limite de puja mueve `updated_at` sin tocar la meta: las
    pantallas siguen diciendo lo que aplico el ajuste, con el mismo aviso."""
    with db_desde_template("orbit_c6_goal_puja") as (conn, dsn):
        _config(conn, {"ads_optimizer_mode": "live", "ads_target_acos_pct_amazon_mx": 20})
        goal_id = _goal_plataforma(
            conn, "amazon_mx", "24.00", creado=CONFIG_ANTES, editado=CONFIG_ANTES
        )
        ciclo = _ciclo(conn, "amazon_mx", _manual_sin_margen("20"), inicio=INICIO)
        _congela(conn, ciclo, _entidad(conn), "24.00")
        _edita(conn, goal_id, bid_floor=Decimal("1.50"))
        conn.commit()
        cliente = _cliente(monkeypatch, dsn)

        plataforma = _settings_de(cliente)
        assert plataforma["target_vigente"] == {"valor": "24.00", "peldano": "goal_plataforma"}
        assert plataforma["target_ajuste"]["config_despues"] is True

        html = _pantallas(cliente)
        assert "Meta 24.00 % · ajuste del 30 dic" in html["resumen"]
        assert "meta 24.00 % (ajuste del 30 dic)" in html["dinero"]
        assert "viene de: Meta de la plataforma · ajuste del 30 dic" in html["ajustes"]
        assert "Hoy tu meta es 24 % (ajuste del 30 dic)." in html["temporadas"]
        for nombre, texto in html.items():
            assert AVISO_CONFIG in texto, nombre


@_skip_db
def test_c6_meta_propia_sin_edicion_queda_como_hoy(monkeypatch):
    """Sin editar la meta propia despues del ciclo, todo queda como hoy: la
    meta aplicada con su fecha y sin aviso."""
    with db_desde_template("orbit_c6_goal_igual") as (conn, dsn):
        _config(conn, {"ads_optimizer_mode": "live", "ads_target_acos_pct_amazon_mx": 20})
        _goal_plataforma(conn, "amazon_mx", "24.00", creado=CONFIG_ANTES, editado=CONFIG_ANTES)
        ciclo = _ciclo(conn, "amazon_mx", _manual_sin_margen("20"), inicio=INICIO)
        _congela(conn, ciclo, _entidad(conn), "24.00")
        conn.commit()
        cliente = _cliente(monkeypatch, dsn)

        plataforma = _settings_de(cliente)
        assert plataforma["target_vigente"] == {"valor": "24.00", "peldano": "goal_plataforma"}
        assert plataforma["target_ajuste"]["fecha"].startswith("2026-12-30")
        assert plataforma["target_ajuste"]["config_despues"] is False

        html = _pantallas(cliente)
        assert "Meta 24.00 % · ajuste del 30 dic" in html["resumen"]
        assert "meta 24.00 % (ajuste del 30 dic)" in html["dinero"]
        assert "viene de: Meta de la plataforma · ajuste del 30 dic" in html["ajustes"]
        assert "Hoy tu meta es 24 % (ajuste del 30 dic)." in html["temporadas"]
        for nombre, texto in html.items():
            assert "entra en el siguiente ajuste" not in texto, nombre


@_skip_db
def test_c6_plataforma_sin_ningun_ciclo_usa_la_meta_de_ajustes_sin_fecha(monkeypatch):
    with db_desde_template("orbit_c6_sin_ciclos") as (conn, dsn):
        _config(
            conn,
            {"ads_optimizer_mode": "live", "ads_target_acos_pct_amazon_mx": 23},
        )
        conn.commit()
        cliente = _cliente(monkeypatch, dsn)

        plataforma = _settings_de(cliente)
        assert plataforma["target_vigente"] == {"valor": "23", "peldano": "setting_plataforma"}
        assert plataforma["target_ajuste"] == {
            "fecha": None,
            "config_despues": False,
            "sin_medir": False,
            "aviso": None,
        }

        resumen = cliente.get("/")
        assert resumen.status_code == 200, resumen.text
        assert "Meta 23.00 %" in resumen.text
        assert "ajuste del" not in resumen.text
        assert "entra en el siguiente ajuste" not in resumen.text

        dinero = cliente.get("/donde-poner-el-dinero", params={"plataforma": "amazon_mx"})
        assert dinero.status_code == 200, dinero.text
        assert "meta 23.00 %" in dinero.text
        assert "(ajuste del" not in dinero.text

        ajustes = cliente.get("/settings")
        assert ajustes.status_code == 200, ajustes.text
        assert "viene de: Meta manual de la plataforma" in ajustes.text
        assert "ajuste del" not in ajustes.text
        assert "entra en el siguiente ajuste" not in ajustes.text

        temporadas = cliente.get("/settings/temporadas")
        assert temporadas.status_code == 200, temporadas.text
        assert "Hoy tu meta es 23 %." in temporadas.text
        assert "ajuste del" not in temporadas.text
        for frase in FRASES_DE_MARGEN:
            assert frase not in temporadas.text, frase


@_skip_db
def test_c6_meli_sigue_sin_meta_aunque_tenga_un_ciclo(monkeypatch):
    with db_desde_template("orbit_c6_meli") as (conn, dsn):
        _config(conn)
        _ciclo(conn, "meli", _medido("25.00"), inicio=INICIO)
        conn.commit()
        cliente = _cliente(monkeypatch, dsn)

        resumen = cliente.get("/api/dashboard/resumen")
        assert resumen.status_code == 200, resumen.text
        assert resumen.json()["metas_acos"]["meli"] is None

        pagina = cliente.get("/")
        assert pagina.status_code == 200, pagina.text
        inicio_meli = pagina.text.index('data-canal-lista="meli"')
        assert '<span class="canal-meta">Sin meta</span>' in pagina.text[inicio_meli:]
