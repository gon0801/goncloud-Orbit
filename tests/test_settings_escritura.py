"""Tests de settings de escritura (DASHBOARD 01 Phase 3 / task 3.1 + enmienda
2026-09-04 E1-E6).

DoD (regla 9: cada candado se demuestra fallando contra el codigo anterior):

1. Sin credencial -> rechazado (401) en POST de settings.
2. Edicion de goal = UPDATE con updated_at nuevo (camino goals_write).
3. Cambio de config = fila NUEVA de config_version (append-only).
4. Con margen encendido, editar el manual exige advertencia ANTES de guardar
   (HTML + ack_respaldo en el wire).
5. Apagar la fraccion = config nueva SIN la clave y el resolver cae al manual
   (fraccion ausente -> sin_fraccion).
6. La pantalla /settings muestra la procedencia del target vigente por
   plataforma (consume meta_acos).
"""

from __future__ import annotations

import datetime as dt
import re
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from psycopg.types.json import Json
from test_api_write import TOKEN, _db_con_rol_admin, _secrets_token
from test_goals_write import T_EDITADO, T_SEMBRADO, _siembra_goal_plataforma
from test_schema import _postgres_obligatorio_ausente

from app.main import app
from app.optimizer import goals as g

_skip_db = pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)

PLAT = "amazon_us"
CLAVE_TARGET = f"ads_target_acos_pct_{PLAT}"
CLAVE_FRACCION = f"ads_target_fraccion_margen_{PLAT}"
ADVERTENCIA_RESPALDO = (
    "este valor NO gobierna mientras el target por margen este encendido; queda de respaldo"
)


# ---------------------------------------------------------------------------
# 1. Auth: sin credencial -> rechazado
# ---------------------------------------------------------------------------


def test_settings_post_sin_token_401(tmp_path, monkeypatch):
    """DoD E5/auth: POST /api/ads-optimizer/settings/{plat} sin header
    x-orbit-token -> 401 ANTES de abrir el DSN."""
    _secrets_token(tmp_path, monkeypatch)
    monkeypatch.delenv("ORBIT_DSN_ADMIN", raising=False)
    resp = TestClient(app).post(
        f"/api/ads-optimizer/settings/{PLAT}",
        json={"target_manual_pct": "20", "base_config_version_id": 1},
    )
    assert resp.status_code == 401
    assert "x-orbit-token" in resp.json()["detail"]


def test_settings_post_token_en_query_no_autentica(tmp_path, monkeypatch):
    """Sellado 18: la query string JAMAS autentica."""
    _secrets_token(tmp_path, monkeypatch)
    monkeypatch.delenv("ORBIT_DSN_ADMIN", raising=False)
    resp = TestClient(app).post(
        f"/api/ads-optimizer/settings/{PLAT}",
        params={"x-orbit-token": TOKEN},
        json={"target_manual_pct": "20", "base_config_version_id": 1},
    )
    assert resp.status_code == 401


# ---------------------------------------------------------------------------
# 5. proxima_config puro: omitir fraccion + resolver sin_fraccion
# ---------------------------------------------------------------------------


def test_proxima_config_apaga_margen_omite_clave_nunca_null():
    """E3: apagar margen = la config nueva OMITE la clave (nunca NULL)."""
    import app.config_write as config_write

    actual = {
        "ads_optimizer_mode": "live",
        CLAVE_TARGET: "20",
        CLAVE_FRACCION: "0.5",
        f"ads_apply_cap_{PLAT}_bid": "10",
    }
    nuevo, cambios = config_write.proxima_config(
        actual,
        PLAT,
        margen_habilitado=False,
    )
    assert CLAVE_FRACCION not in nuevo
    assert nuevo.get(CLAVE_FRACCION) is not None or CLAVE_FRACCION not in nuevo
    assert "ads_optimizer_mode" in nuevo and nuevo["ads_optimizer_mode"] == "live"
    assert CLAVE_TARGET in nuevo
    assert any("fraccion" in c or "margen" in c for c in cambios)


def test_apagar_fraccion_resolver_cae_a_sin_fraccion():
    """DoD: tras omitir la clave, fraccion_desde_settings -> None y
    resuelve_target_margen -> motivo sin_fraccion (cae al manual)."""
    import app.config_write as config_write

    actual = {CLAVE_TARGET: "20", CLAVE_FRACCION: "0.5"}
    nuevo, _ = config_write.proxima_config(actual, PLAT, margen_habilitado=False)
    assert CLAVE_FRACCION not in nuevo
    assert g.fraccion_desde_settings(nuevo, PLAT) is None
    medicion = g.MedicionMargen(
        margen_neto_pct=Decimal("40"),
        cobertura=Decimal("0.98"),
        dias_con_venta=80,
        venta_cubierta=Decimal("1000"),
        ledger_fresco_at=dt.datetime(2026, 9, 4, tzinfo=dt.UTC),
        moneda="USD",
        ventana_desde=dt.date(2026, 5, 1),
        ventana_hasta=dt.date(2026, 8, 20),
    )
    res = g.resuelve_target_margen(
        medicion,
        g.fraccion_desde_settings(nuevo, PLAT),
        hoy=dt.date(2026, 9, 4),
        ultimo=Decimal("20"),
        setting=Decimal("20"),
    )
    assert res.motivo == "sin_fraccion"
    assert res.aplicado is None


def test_proxima_config_enciende_margen_escribe_fraccion():
    import app.config_write as config_write

    actual = {CLAVE_TARGET: "20", "ads_optimizer_mode": "live"}
    nuevo, _ = config_write.proxima_config(
        actual,
        PLAT,
        margen_habilitado=True,
        fraccion=Decimal("0.5"),
    )
    assert nuevo[CLAVE_FRACCION] == "0.5"
    assert g.fraccion_desde_settings(nuevo, PLAT) == Decimal("0.5")


def test_proxima_config_no_toca_mode():
    """E6: ads_optimizer_mode no se edita desde settings."""
    import app.config_write as config_write

    actual = {"ads_optimizer_mode": "shadow", CLAVE_TARGET: "20"}
    nuevo, _ = config_write.proxima_config(actual, PLAT, target_manual_pct=Decimal("22"))
    assert nuevo["ads_optimizer_mode"] == "shadow"


def test_proxima_config_exige_ack_si_manual_con_margen_on():
    """E2: editar target manual con margen encendido sin ack -> error."""
    import app.config_write as config_write

    actual = {CLAVE_TARGET: "20", CLAVE_FRACCION: "0.5"}
    with pytest.raises(config_write.SettingsInvalido) as exc:
        config_write.proxima_config(
            actual,
            PLAT,
            target_manual_pct=Decimal("25"),
            ack_respaldo=False,
        )
    assert "respaldo" in str(exc.value).lower() or "gobierna" in str(exc.value).lower()


def test_proxima_config_manual_igual_con_margen_on_no_exige_ack():
    """E2 es sobre EDITAR el manual: reenviar el mismo valor (el form manda
    el campo prellenado) con el margen encendido no es una edicion y no pide
    ack; el cambio real (un cap) pasa solo."""
    import app.config_write as config_write

    actual = {CLAVE_TARGET: "20", CLAVE_FRACCION: "0.5"}
    nuevo, cambios = config_write.proxima_config(
        actual, PLAT, target_manual_pct=Decimal("20"), caps={"bid": 3}, ack_respaldo=False
    )
    assert nuevo[CLAVE_TARGET] == "20" and nuevo[f"ads_apply_cap_{PLAT}_bid"] == "3"
    assert cambios == ["cap bid ausente -> 3"]


def test_arreglos01_d_proxima_config_rechaza_tope_diario_imposible():
    """D.1 (I-H1, ALTO): un cap que no cabe en apply_quota_state.cap INTEGER
    se rechaza al guardarlo. Antes se guardaba y tumbaba la fase de apply del
    ciclo; el tope del dominio (CAP_MAXIMO) se acepta tal cual."""
    import app.config_write as config_write
    from app.apply_cuota import CAP_MAXIMO

    actual = {CLAVE_TARGET: "20"}
    with pytest.raises(config_write.SettingsInvalido, match="fuera de rango"):
        config_write.proxima_config(actual, PLAT, caps={"bid": 2**31})
    nuevo, _ = config_write.proxima_config(actual, PLAT, caps={"bid": CAP_MAXIMO})
    assert nuevo[f"ads_apply_cap_{PLAT}_bid"] == str(CAP_MAXIMO)


def test_arreglos01_d_el_motor_lee_el_cap_con_el_mismo_lector():
    """D.2 (I-H1): el motor aplica el cap con `cap_desde_settings`. Un cap
    booleano o fuera de rango en la config vigente es ValueError; antes
    `int(True)` daba 1 y 2**31 se colaba al INSERT de quota del dia."""
    from app.apply_cuota import _cap_de_config

    class _ConnConfigFija:
        def __init__(self, settings):
            self.settings = settings

        def execute(self, _sql):
            return self

        def fetchone(self):
            return (self.settings,)

    clave = f"ads_apply_cap_{PLAT}_bid"
    assert _cap_de_config(_ConnConfigFija({clave: "50"}), PLAT, "bid") == 50
    with pytest.raises(ValueError, match="fuera de rango"):
        _cap_de_config(_ConnConfigFija({clave: 2**31}), PLAT, "bid")
    with pytest.raises(ValueError, match="booleano"):
        _cap_de_config(_ConnConfigFija({clave: True}), PLAT, "bid")


def test_proxima_config_fraccion_null_cuenta_como_apagada():
    """Una clave con JSON null es margen APAGADO para el resolver
    (fraccion_desde_settings -> None): editar el manual no pide ack y apagar
    limpia la clave a medias."""
    import app.config_write as config_write

    actual = {CLAVE_TARGET: "20", CLAVE_FRACCION: None}
    assert g.fraccion_desde_settings(actual, PLAT) is None
    nuevo, _ = config_write.proxima_config(actual, PLAT, target_manual_pct=Decimal("25"))
    assert nuevo[CLAVE_TARGET] == "25"
    nuevo, cambios = config_write.proxima_config(actual, PLAT, margen_habilitado=False)
    assert CLAVE_FRACCION not in nuevo
    assert cambios == ["margen apagado (fraccion None -> ausente)"]


# ---------------------------------------------------------------------------
# 3. Config = fila NUEVA (append-only)
# ---------------------------------------------------------------------------


@_skip_db
def test_guarda_config_inserta_fila_nueva_con_label_settings_ui():
    """DoD: cambio de config = fila NUEVA; label con actor settings-ui."""
    import app.config_write as config_write

    with _db_con_rol_admin("orbit_cfg_new") as (conn, _dsn_a, _dsn_l):
        id_viejo = conn.execute(
            "INSERT INTO config_version (label, settings) VALUES (%s, %s) RETURNING id",
            (
                "previa",
                Json(
                    {
                        "ads_optimizer_mode": "live",
                        CLAVE_TARGET: "20",
                        CLAVE_FRACCION: "0.5",
                        f"ads_apply_cap_{PLAT}_bid": "5",
                    }
                ),
            ),
        ).fetchone()[0]
        resultado = config_write.guarda_config(
            conn,
            platform=PLAT,
            base_config_version_id=id_viejo,
            target_manual_pct=Decimal("21"),
            ack_respaldo=True,
            ahora=dt.datetime(2026, 9, 5, 12, 0, tzinfo=dt.UTC),
        )
        assert resultado["config_version_id"] > id_viejo
        fila = conn.execute(
            "SELECT id, label, settings FROM config_version WHERE id = %s",
            (resultado["config_version_id"],),
        ).fetchone()
        assert fila[0] == resultado["config_version_id"]
        assert "settings-ui" in fila[1]
        assert "settings UI" in fila[1]
        assert fila[2][CLAVE_TARGET] == "21"
        assert fila[2][CLAVE_FRACCION] == "0.5"
        assert fila[2]["ads_optimizer_mode"] == "live"
        # La vieja sigue intacta (append-only)
        vieja = conn.execute(
            "SELECT settings FROM config_version WHERE id = %s", (id_viejo,)
        ).fetchone()[0]
        assert vieja[CLAVE_TARGET] == "20"


@_skip_db
def test_guarda_config_apaga_margen_sin_clave_en_fila_nueva():
    import app.config_write as config_write

    with _db_con_rol_admin("orbit_cfg_off") as (conn, _dsn_a, _dsn_l):
        id_viejo = conn.execute(
            "INSERT INTO config_version (label, settings) VALUES (%s, %s) RETURNING id",
            (
                "con-margen",
                Json({CLAVE_TARGET: "20", CLAVE_FRACCION: "0.5", "ads_optimizer_mode": "live"}),
            ),
        ).fetchone()[0]
        resultado = config_write.guarda_config(
            conn,
            platform=PLAT,
            base_config_version_id=id_viejo,
            margen_habilitado=False,
            ahora=dt.datetime(2026, 9, 5, 12, 0, tzinfo=dt.UTC),
        )
        settings = conn.execute(
            "SELECT settings FROM config_version WHERE id = %s",
            (resultado["config_version_id"],),
        ).fetchone()[0]
        assert CLAVE_FRACCION not in settings
        assert g.fraccion_desde_settings(settings, PLAT) is None


# ---------------------------------------------------------------------------
# 2. Goal UPDATE + updated_at (reuso goals_write; UI lo despacha)
# ---------------------------------------------------------------------------


@_skip_db
def test_edicion_goal_desde_settings_actualiza_updated_at():
    """DoD: edicion de goal = UPDATE con updated_at nuevo (goals_write)."""
    from app import goals_write

    with _db_con_rol_admin("orbit_set_goal") as (conn, _dsn_a, _dsn_l):
        gid = _siembra_goal_plataforma(conn, target="25")
        antes = conn.execute(
            "SELECT updated_at FROM ads_optimizer_goal WHERE id = %s", (gid,)
        ).fetchone()[0]
        assert antes == T_SEMBRADO
        fila = goals_write.edita_goal(
            conn, gid, target_acos_pct=Decimal("18"), updated_at=T_EDITADO
        )
        assert fila["updated_at"] == T_EDITADO
        # FABRICA 02 (A.1): edita_goal restaura el row_factory del caller
        # (antes dejaba dict_row): se lee por posicion.
        despues = conn.execute(
            "SELECT target_acos_pct, updated_at FROM ads_optimizer_goal WHERE id = %s",
            (gid,),
        ).fetchone()
        assert despues[0] == Decimal("18")
        assert despues[1] == T_EDITADO


# ---------------------------------------------------------------------------
# 4 + 6. UI: advertencia + procedencia
# ---------------------------------------------------------------------------


@_skip_db
def test_pagina_settings_muestra_procedencia_y_advertencia_con_margen(monkeypatch):
    """E1 + E2: /settings muestra peldano vigente y la advertencia de respaldo
    cuando el margen esta encendido."""
    from test_api_dashboard import _campana, _config_version, _db_temporal, _goal_db

    with _db_temporal("orbit_set_ui") as (conn, dsn_read):
        settings = {
            "ads_optimizer_mode": "live",
            CLAVE_TARGET: "20",
            CLAVE_FRACCION: "0.5",
            f"ads_apply_cap_{PLAT}_bid": "10",
            f"ads_apply_cap_{PLAT}_pause": "2",
            f"ads_apply_cap_{PLAT}_negative": "5",
            f"ads_apply_cap_{PLAT}_harvest": "2",
            "ads_target_acos_pct_amazon_mx": "20",
            "ads_apply_cap_amazon_mx_bid": "10",
            "ads_apply_cap_amazon_mx_pause": "2",
            "ads_apply_cap_amazon_mx_negative": "5",
            "ads_apply_cap_amazon_mx_harvest": "2",
        }
        _config_version(conn, settings)
        _campana(conn, PLAT, "c-set")
        _goal_db(conn, scope="platform", platform=PLAT, target=None)
        # Ciclo con margen gobernando (notes.target) para que la cascada
        # reporte margen_plataforma en la pantalla.
        conn.execute(
            "INSERT INTO optimizer_cycle (mode, platform, status, notes) VALUES"
            " ('live', %s::platform, 'done', %s)",
            (
                PLAT,
                Json(
                    {
                        "target": {
                            "procedencia": "margen_plataforma",
                            "target_aplicado": "19.5",
                        }
                    }
                ),
            ),
        )
        # La UI abre ConexionLectura -> ORBIT_DSN_READ (mismo patron que test_ui)
        monkeypatch.setenv("ORBIT_DSN_READ", dsn_read)
        resp = TestClient(app).get("/settings")
        assert resp.status_code == 200, resp.text
        html = resp.text
        assert 'data-pantalla="settings"' in html
        # El ciclo sembrado resolvio margen_plataforma (notes TEXT con JSON):
        # la pantalla debe decir ESE peldano y su aplicado, no el setting.
        assert "Margen de la plataforma" in html and "19.5" in html
        assert ADVERTENCIA_RESPALDO.split(";")[0] in html.lower() or (
            "NO gobierna" in html or "no gobierna" in html.lower()
        )
        assert "ads_optimizer_mode" in html or "live" in html
        # harvest no editable: no inputs harvest_*
        assert 'name="harvest_campaign_id"' not in html


@_skip_db
def test_endpoint_get_settings_expone_procedencia_por_plataforma(monkeypatch):
    """GET /api/dashboard/settings trae peldano por plataforma (E1)."""
    from test_api_dashboard import _config_version, _db_temporal, _goal_db

    with _db_temporal("orbit_set_api") as (conn, dsn_read):
        _config_version(
            conn,
            {
                "ads_optimizer_mode": "live",
                CLAVE_TARGET: "20",
                "ads_target_acos_pct_amazon_mx": "22",
            },
        )
        _goal_db(conn, scope="platform", platform=PLAT, target=None)
        _goal_db(conn, scope="platform", platform="amazon_mx", target=None)
        monkeypatch.setenv("ORBIT_DSN_READ", dsn_read)
        resp = TestClient(app).get("/api/dashboard/settings")
        assert resp.status_code == 200, resp.text
        cuerpo = resp.json()
        assert "plataformas" in cuerpo
        plats = {p["plataforma"]: p for p in cuerpo["plataformas"]}
        assert PLAT in plats
        assert "peldano" in plats[PLAT]["target_vigente"]
        assert plats[PLAT]["target_vigente"]["peldano"] in g.PELDANOS_CASCADA
        assert cuerpo.get("modo_global") == "live"
        # Fraccion ausente => margen apagado
        assert plats[PLAT]["margen_habilitado"] is False


def test_target_margen_del_ciclo_acepta_notes_como_string_json():
    """Regresion: notes jsonb a veces llega como str (driver sin codec).
    Antes se descartaba y la UI mentia setting_plataforma (regla 9)."""
    from app import api_dashboard as dash

    class _Conn:
        def execute(self, sql, params=None):
            class _R:
                def fetchone(self_inner):
                    return (
                        '{"target": {"procedencia": "margen_plataforma",'
                        ' "target_aplicado": "19.5"}}',
                    )

            return _R()

    assert dash._target_margen_del_ciclo(_Conn(), "amazon_us") == Decimal("19.5")


@_skip_db
def test_endpoint_post_settings_guarda_fila_nueva_y_409_si_base_obsoleta(tmp_path, monkeypatch):
    """Camino feliz por HTTP: token + body -> fila NUEVA con label settings-ui,
    la vieja intacta; repetir con la base ya superada -> 409 sin fila."""
    with _db_con_rol_admin("orbit_cfg_http") as (conn, dsn_admin, _dsn_l):
        id_viejo = conn.execute(
            "INSERT INTO config_version (label, settings) VALUES (%s, %s) RETURNING id",
            ("m", Json({CLAVE_TARGET: "20", CLAVE_FRACCION: "0.5", "ads_optimizer_mode": "live"})),
        ).fetchone()[0]
        _secrets_token(tmp_path, monkeypatch)
        monkeypatch.setenv("ORBIT_DSN_ADMIN", dsn_admin)
        cliente = TestClient(app)
        cuerpo = {
            "base_config_version_id": id_viejo,
            "margen": {"habilitado": False},
            "caps": {"bid": 7},
        }
        resp = cliente.post(
            f"/api/ads-optimizer/settings/{PLAT}", json=cuerpo, headers={"x-orbit-token": TOKEN}
        )
        assert resp.status_code == 200, resp.text
        nuevo_id = resp.json()["config_version_id"]
        assert nuevo_id > id_viejo and "settings-ui" in resp.json()["label"]
        settings = conn.execute(
            "SELECT settings FROM config_version WHERE id = %s", (nuevo_id,)
        ).fetchone()[0]
        assert CLAVE_FRACCION not in settings
        assert settings[f"ads_apply_cap_{PLAT}_bid"] == "7"
        assert settings["ads_optimizer_mode"] == "live"
        # La misma base ya no es la vigente: 409 y ninguna fila mas.
        resp = cliente.post(
            f"/api/ads-optimizer/settings/{PLAT}", json=cuerpo, headers={"x-orbit-token": TOKEN}
        )
        assert resp.status_code == 409, resp.text
        assert str(nuevo_id) in resp.json()["detail"]
        assert conn.execute("SELECT count(*) FROM config_version").fetchone()[0] == 2


@_skip_db
def test_endpoint_post_settings_sin_ack_con_margen_422(tmp_path, monkeypatch):
    """E2 en el wire: target_manual con margen ON y sin ack_respaldo -> 422."""
    with _db_con_rol_admin("orbit_cfg_ack") as (conn, dsn_admin, _dsn_l):
        id_viejo = conn.execute(
            "INSERT INTO config_version (label, settings) VALUES (%s, %s) RETURNING id",
            ("m", Json({CLAVE_TARGET: "20", CLAVE_FRACCION: "0.5", "ads_optimizer_mode": "live"})),
        ).fetchone()[0]
        _secrets_token(tmp_path, monkeypatch)
        monkeypatch.setenv("ORBIT_DSN_ADMIN", dsn_admin)
        resp = TestClient(app).post(
            f"/api/ads-optimizer/settings/{PLAT}",
            json={
                "base_config_version_id": id_viejo,
                "target_manual_pct": "25",
                "ack_respaldo": False,
            },
            headers={"x-orbit-token": TOKEN},
        )
        assert resp.status_code == 422
        # No se inserto fila nueva
        n = conn.execute("SELECT count(*) FROM config_version").fetchone()[0]
        assert n == 1


@_skip_db
def test_c4_ajustes_sin_el_campo_viejo_guarda_y_con_el_campo_viejo_da_422(tmp_path, monkeypatch):
    """C.2/C4: la pantalla ya no manda resumen_acos_objetivo; una pestana vieja
    que lo manda recibe el 422 de siempre y no crea version. Una config vieja
    que trae la clave se conserva y guardar Ajustes no falla por ella."""
    with _db_con_rol_admin("orbit_c4_acos") as (conn, dsn_admin, _dsn_l):
        id_viejo = conn.execute(
            "INSERT INTO config_version (label, settings) VALUES (%s, %s) RETURNING id",
            ("m", Json({CLAVE_TARGET: "20", "resumen_acos_objetivo": {"amazon_mx": "30"}})),
        ).fetchone()[0]
        _secrets_token(tmp_path, monkeypatch)
        monkeypatch.setenv("ORBIT_DSN_ADMIN", dsn_admin)
        cliente = TestClient(app)

        vieja = cliente.post(
            f"/api/ads-optimizer/settings/{PLAT}",
            json={
                "base_config_version_id": id_viejo,
                "resumen_acos_objetivo": {"amazon_mx": "30"},
            },
            headers={"x-orbit-token": TOKEN},
        )
        assert vieja.status_code == 422, vieja.text
        assert vieja.json()["detail"] == (
            "La pantalla mandó un dato que no se esperaba: recárgala y vuelve a intentar."
        )
        assert conn.execute("SELECT count(*) FROM config_version").fetchone()[0] == 1

        nueva = cliente.post(
            f"/api/ads-optimizer/settings/{PLAT}",
            json={"base_config_version_id": id_viejo, "caps": {"bid": 7}},
            headers={"x-orbit-token": TOKEN},
        )
        assert nueva.status_code == 200, nueva.text
        assert conn.execute("SELECT count(*) FROM config_version").fetchone()[0] == 2
        guardada = conn.execute(
            "SELECT settings FROM config_version WHERE id = %s",
            (nueva.json()["config_version_id"],),
        ).fetchone()[0]
        assert guardada["resumen_acos_objetivo"] == {"amazon_mx": "30"}
        assert guardada[f"ads_apply_cap_{PLAT}_bid"] == "7"


# ---------------------------------------------------------------------------
# C.2: extra="forbid" en CuerpoSettings sin romper lo que manda cada pantalla
# ---------------------------------------------------------------------------

_RAIZ = Path(__file__).resolve().parents[1]


def _cuerpo_config_completo() -> dict:
    """Todas las llaves que puede armar `guardarConfig` (settings.js ~93-153)."""
    return {
        "base_config_version_id": 1,
        "ack_respaldo": True,
        "target_manual_pct": "22",
        "confianza_recorte": "0.80",
        "confianza_subida": "0.70",
        "motor_bid": "niveles_v3",
        "precio_modo_global": "shadow",
        "precio_modo_universo": {
            "amazon_mx/fba": "off",
            "amazon_mx/fbm": "off",
            "amazon_us/fbm": "shadow",
            "meli/meli": "off",
        },
        "margen": {"habilitado": True, "fraccion": "0.5"},
        "caps": {"bid": 10, "pause": 4, "negative": 4, "harvest": 4},
        "recuperacion_modo": "shadow",
        "recuperacion_memoria_dias": 365,
    }


def _cuerpo_temporada_completo() -> dict:
    """Todas las llaves de `temporadaDesdeFormulario` (settings.js ~301-338)."""
    return {
        "base_config_version_id": 1,
        "temporada": {
            "version": "temporada_v1",
            "meses": [
                "baja",
                "baja",
                "alta",
                "alta",
                "baja",
                "baja",
                "normal",
                "normal",
                "normal",
                "alta",
                "alta",
                "normal",
            ],
            "reduccion_baja_pct": "30",
            "dias_preparacion": "21",
            "mult_cortes_baja": "2",
            "aumento_presupuesto_alta_pct": "25",
            "fin_anticipado": None,
            "mantener_pausadas": [],
        },
        "campana_topada": {"pct": "90", "dias": 5},
        "temporada_modo": {"amazon_mx": "off", "amazon_us": "off"},
        "meta_alta": {"amazon_mx": "25", "amazon_us": "25"},
    }


def _cuerpo_limites_completo() -> dict:
    """Payload de `productos_pausa.js` (~230-248) a la misma ruta."""
    return {
        "base_config_version_id": 1,
        "limites_pausa": {"clics": 60, "gasto": {"valor": "300", "moneda": "MXN"}},
    }


def test_extra_forbid_cubre_las_llaves_que_arman_las_pantallas():
    """El modelo acepta todas las llaves que arman las tres pantallas; una
    llave ajena si truena (es el 422 de la pestana vieja)."""
    from pydantic import ValidationError

    from app.api_write import CuerpoSettings

    campos = set(CuerpoSettings.model_fields)
    js = (_RAIZ / "app" / "static" / "js" / "settings.js").read_text(encoding="utf-8")
    config = js[js.index("function guardarConfig") : js.index("function guardarGoal")]
    directos = set(re.findall(r"cuerpo\.([a-z_]+)\s*=", config))
    m = re.search(r'\[((?:\s*"[^"]+",?)+)\]\s*\.forEach\(function \(nombre\)', config)
    assert m is not None, "cambio el forEach de nombres dinamicos (settings.js:98)"
    dinamicos = set(re.findall(r'"([^"]+)"', m.group(1)))
    assert dinamicos == {"confianza_recorte", "confianza_subida"}
    assert directos | dinamicos | {"base_config_version_id", "ack_respaldo"} <= campos
    inicio = js.index("function temporadaDesdeFormulario")
    temporada_js = js[inicio : js.index("function temporadaCuerpoComparable")]
    salida = temporada_js[temporada_js.index("return {") :]
    llaves_temporada = set(re.findall(r"^ {4}([a-z_]+):", salida, flags=re.MULTILINE))
    assert llaves_temporada == {
        "base_config_version_id",
        "temporada",
        "campana_topada",
        "temporada_modo",
        "meta_alta",
    }
    assert llaves_temporada <= campos
    assert {"base_config_version_id", "limites_pausa"} <= campos
    assert "resumen_acos_objetivo" not in campos
    with pytest.raises(ValidationError) as exc:
        CuerpoSettings.model_validate({"base_config_version_id": 1, "campo_ajeno": True})
    assert "extra_forbidden" in str(exc.value)


def test_extra_forbid_acepta_el_conjunto_completo_de_cada_pantalla():
    from app.api_write import CuerpoSettings

    for cuerpo in (
        _cuerpo_config_completo(),
        _cuerpo_temporada_completo(),
        _cuerpo_limites_completo(),
    ):
        CuerpoSettings.model_validate(cuerpo)


@_skip_db
def test_extra_forbid_las_tres_pantallas_guardan_sin_422(tmp_path, monkeypatch):
    """De punta a punta: cada pantalla manda su conjunto completo de llaves a la
    ruta real y recibe 200 (ningun 422 por extra="forbid")."""
    with _db_con_rol_admin("orbit_c2_llaves") as (conn, dsn_admin, _dsn_l):
        base = conn.execute(
            "INSERT INTO config_version (label, settings) VALUES (%s, %s) RETURNING id",
            ("previa", Json({"ads_optimizer_mode": "shadow"})),
        ).fetchone()[0]
        _secrets_token(tmp_path, monkeypatch)
        monkeypatch.setenv("ORBIT_DSN_ADMIN", dsn_admin)
        cliente = TestClient(app)
        for cuerpo in (
            _cuerpo_config_completo(),
            _cuerpo_temporada_completo(),
            _cuerpo_limites_completo(),
        ):
            resp = cliente.post(
                "/api/ads-optimizer/settings/amazon_mx",
                json={**cuerpo, "base_config_version_id": base},
                headers={"x-orbit-token": TOKEN},
            )
            assert resp.status_code == 200, resp.text
            base = resp.json()["config_version_id"]
        assert conn.execute("SELECT count(*) FROM config_version").fetchone()[0] == 4


# ---------------------------------------------------------------------------
# AUTO-03 C.6 y C.7: interruptores y limites de la pausa por producto
# ---------------------------------------------------------------------------

MX = "amazon_mx"
CLAVE_META_MX = f"ads_producto_meta_{MX}"


def _cli_productos(*args: str) -> int:
    from app import cli

    return cli.main(["productos-modo", "--platform", MX, *args])


def _filas_config(conn) -> list:
    return conn.execute("SELECT id, label, settings FROM config_version ORDER BY id").fetchall()


@_skip_db
def test_cli_producto_modo_escribe_quita_y_no_repite(monkeypatch):
    """--meta live escribe la clave, repetirlo sale 0 sin fila nueva,
    off la quita y off otra vez tampoco escribe; lo demas viaja intacto."""
    with _db_con_rol_admin("orbit_prod_modo") as (conn, dsn_admin, _dsn_l):
        conn.execute(
            "INSERT INTO config_version (label, settings) VALUES (%s, %s)",
            ("previa", Json({"ads_optimizer_mode": "live", CLAVE_TARGET: "20"})),
        )
        monkeypatch.setenv("ORBIT_DSN_ADMIN", dsn_admin)

        assert _cli_productos("--meta", "live") == 0
        filas = _filas_config(conn)
        assert len(filas) == 2
        assert filas[-1][2] == {
            "ads_optimizer_mode": "live",
            CLAVE_TARGET: "20",
            CLAVE_META_MX: "live",
        }
        assert "productos-modo" in filas[-1][1]

        assert _cli_productos("--meta", "live") == 0
        assert len(_filas_config(conn)) == 2

        assert _cli_productos("--meta", "off") == 0
        filas = _filas_config(conn)
        assert len(filas) == 3 and CLAVE_META_MX not in filas[-1][2]
        assert _cli_productos("--meta", "off") == 0
        assert len(_filas_config(conn)) == 3


@_skip_db
def test_cli_producto_modo_rechaza_valor_ajeno_y_pausa_en_vivo(monkeypatch):
    """Otro valor es SettingsInvalido y la pausa en live no entra por
    proxima_config ni con limites guardados: solo por
    productos_modo.cambia_pausa (AUTO-03 I.7), que es lo que corre
    --pausa live. Sin las dos claves de limites sale 2 y no escribe (S8);
    con ellas escribe la pausa en live con el rol de admin."""
    import app.config_write as config_write

    with pytest.raises(config_write.SettingsInvalido):
        config_write.proxima_config({}, MX, producto_modo={"meta": "encendida"})
    con_limites = {
        f"ads_producto_pausa_clics_{MX}": "50",
        f"ads_producto_pausa_gasto_{MX}": "250",
    }
    with pytest.raises(config_write.SettingsInvalido, match="pausa"):
        config_write.proxima_config(con_limites, MX, producto_modo={"pausa": "live"})
    with _db_con_rol_admin("orbit_prod_vivo") as (conn, dsn_admin, _dsn_l):
        conn.execute(
            "INSERT INTO config_version (label, settings) VALUES (%s, %s)",
            ("previa", Json({f"ads_producto_pausa_clics_{MX}": "50"})),
        )
        monkeypatch.setenv("ORBIT_DSN_ADMIN", dsn_admin)
        assert _cli_productos("--pausa", "live") == 2
        assert len(_filas_config(conn)) == 1
        conn.execute(
            "INSERT INTO config_version (label, settings) VALUES (%s, %s)",
            ("con limites", Json(con_limites)),
        )
        assert _cli_productos("--pausa", "live") == 0
        filas = _filas_config(conn)
        assert len(filas) == 3
        assert filas[-1][2] == {**con_limites, f"ads_producto_pausa_{MX}": "live"}


@_skip_db
def test_cli_y_endpoint_guardan_limites_de_la_pausa(tmp_path, monkeypatch):
    """--clics/--gasto y POST /settings con limites_pausa escriben las dos
    claves en la moneda de la plataforma; bajo el piso, 422 sin fila."""
    with _db_con_rol_admin("orbit_prod_lim") as (conn, dsn_admin, _dsn_l):
        conn.execute(
            "INSERT INTO config_version (label, settings) VALUES (%s, %s)",
            ("previa", Json({"ads_optimizer_mode": "live"})),
        )
        monkeypatch.setenv("ORBIT_DSN_ADMIN", dsn_admin)
        assert _cli_productos("--clics", "50", "--gasto", "250") == 0
        ajustes = _filas_config(conn)[-1][2]
        assert ajustes[f"ads_producto_pausa_clics_{MX}"] == "50"
        assert ajustes[f"ads_producto_pausa_gasto_{MX}"] == "250"
        assert _cli_productos("--clics", "5", "--gasto", "250") == 2
        assert len(_filas_config(conn)) == 2

        _secrets_token(tmp_path, monkeypatch)
        cliente = TestClient(app)
        base = _filas_config(conn)[-1][0]

        def post(clics, valor, moneda):
            return cliente.post(
                f"/api/ads-optimizer/settings/{MX}",
                json={
                    "base_config_version_id": base,
                    "limites_pausa": {"clics": clics, "gasto": {"valor": valor, "moneda": moneda}},
                },
                headers={"x-orbit-token": TOKEN},
            )

        for clics, valor, moneda in ((50, "50", "MXN"), (50, "250", "USD")):
            resp = post(clics, valor, moneda)
            assert resp.status_code == 422, resp.text
        resp = post(60, "300", "MXN")
        assert resp.status_code == 200, resp.text
        ajustes = _filas_config(conn)[-1][2]
        assert ajustes[f"ads_producto_pausa_clics_{MX}"] == "60"
        assert ajustes[f"ads_producto_pausa_gasto_{MX}"] == "300"
        assert ajustes["ads_optimizer_mode"] == "live"


# ---------------------------------------------------------------------------
# ORBIT 07: activacion y reversa por config_version sin tocar pausa ni meta
# ---------------------------------------------------------------------------


@_skip_db
def test_cli_orbit07_activa_y_revierte_sin_tocar_pausa_ni_meta(monkeypatch):
    """Las tres selecciones de ORBIT 07 viajan en una fila nueva; la pausa,
    sus limites, la meta y el modo quedan intactos. `off` las quita. Una base
    de config obsoleta (escritura concurrente) no se pisa: ConfigObsoleta."""
    import app.cli as cli
    import app.config_write as config_write

    with _db_con_rol_admin("orbit_o7_activa") as (conn, dsn_admin, _dsn_l):
        previa = {
            "ads_optimizer_mode": "live",
            "ads_producto_meta_amazon_us": "live",
            "ads_producto_pausa_amazon_us": "shadow",
            "ads_producto_pausa_clics_amazon_us": "100",
            "ads_producto_pausa_gasto_amazon_us": "40",
        }
        conn.execute(
            "INSERT INTO config_version (label, settings) VALUES (%s, %s)",
            ("previa", Json(previa)),
        )
        base = _filas_config(conn)[-1][0]
        monkeypatch.setenv("ORBIT_DSN_ADMIN", dsn_admin)

        concurrente = {**previa, "ads_target_acos_pct_amazon_us": "25"}
        conn.execute(
            "INSERT INTO config_version (label, settings) VALUES (%s, %s)",
            ("concurrente", Json(concurrente)),
        )
        with pytest.raises(config_write.ConfigObsoleta):
            config_write.guarda_config(
                conn,
                platform="amazon_us",
                base_config_version_id=base,
                ahora=dt.datetime.now(dt.UTC),
                actor="test",
                economia_producto="producto_directo_v1",
            )

        assert (
            cli.main(
                [
                    "productos-modo",
                    "--platform",
                    "amazon_us",
                    "--economia",
                    "producto_directo_v1",
                    "--bid-economia",
                    "economia_cambio_v1",
                    "--proteccion",
                    "proteccion_venta_v1",
                ]
            )
            == 0
        )
        activa = _filas_config(conn)[-1][2]
        assert activa["ads_proteccion_venta"] == "proteccion_venta_v1"
        assert activa["ads_producto_economia_amazon_us"] == "producto_directo_v1"
        assert activa["ads_bid_economia_amazon_us"] == "economia_cambio_v1"
        assert activa == {
            **concurrente,
            **{
                "ads_proteccion_venta": "proteccion_venta_v1",
                "ads_producto_economia_amazon_us": "producto_directo_v1",
                "ads_bid_economia_amazon_us": "economia_cambio_v1",
            },
        }

        try:
            rc_v2 = cli.main(
                [
                    "productos-modo",
                    "--platform",
                    "amazon_us",
                    "--proteccion",
                    "proteccion_venta_v2",
                ]
            )
        except SystemExit as exc:
            rc_v2 = exc.code
        assert rc_v2 == 0
        v2 = _filas_config(conn)[-1][2]
        assert v2["ads_proteccion_venta"] == "proteccion_venta_v2"
        assert v2["ads_producto_economia_amazon_us"] == "producto_directo_v1"
        assert v2["ads_bid_economia_amazon_us"] == "economia_cambio_v1"

        assert (
            cli.main(
                [
                    "productos-modo",
                    "--platform",
                    "amazon_us",
                    "--economia",
                    "off",
                    "--bid-economia",
                    "off",
                    "--proteccion",
                    "off",
                ]
            )
            == 0
        )
        revertida = _filas_config(conn)[-1][2]
        assert revertida == concurrente
        assert "ads_proteccion_venta" not in revertida
        assert "ads_producto_economia_amazon_us" not in revertida
        assert "ads_bid_economia_amazon_us" not in revertida


def test_orbit07_rechaza_un_valor_ajeno():
    """Los lectores del motor validan la config resultante: un valor ajeno es
    SettingsInvalido y jamas llega a una fila."""
    import app.config_write as config_write

    with pytest.raises(config_write.SettingsInvalido):
        config_write.proxima_config({}, PLAT, proteccion_venta="otra")
    with pytest.raises(config_write.SettingsInvalido):
        config_write.proxima_config({}, PLAT, economia_producto="otra")
    with pytest.raises(config_write.SettingsInvalido):
        config_write.proxima_config({}, PLAT, economia_cambio="otra")


def test_orbit07_proteccion_v2_valida_y_off_la_quita():
    """El lector unico acepta v1/v2, off quita la clave y un valor ajeno falla."""
    import app.config_write as config_write
    from app.optimizer import proteccion as subproteccion

    v2, cambios = config_write.proxima_config({}, PLAT, proteccion_venta="proteccion_venta_v2")
    assert cambios
    assert v2["ads_proteccion_venta"] == "proteccion_venta_v2"
    assert subproteccion.version_desde_settings(v2) == "proteccion_venta_v2"

    off, _ = config_write.proxima_config(v2, PLAT, proteccion_venta="off")
    assert "ads_proteccion_venta" not in off
    assert subproteccion.version_desde_settings(off) is None

    v1, _ = config_write.proxima_config({}, PLAT, proteccion_venta="proteccion_venta_v1")
    assert subproteccion.version_desde_settings(v1) == "proteccion_venta_v1"
    with pytest.raises(config_write.SettingsInvalido):
        config_write.proxima_config(v1, PLAT, proteccion_venta="proteccion_venta_v9")
