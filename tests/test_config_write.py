"""Confianzas del motor (A3): proxima_config/guarda_config con
confianza_recorte/confianza_subida por plataforma.

Casos del plan: el label nombra ambos valores; fraccion sin cambio es
no-op; segundo guardado identico es no-op; 0.40 y 1.0 se rechazan sin
fila nueva; cada plataforma conserva sus valores.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from psycopg.types.json import Json
from test_api_write import TOKEN, _db_con_rol_admin, _secrets_token
from test_schema import _postgres_obligatorio_ausente

import app.config_write as config_write
from app.main import app
from app.optimizer import goals as g

_skip_db = pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)

PLAT = "amazon_us"
OTRA = "amazon_mx"
AHORA = dt.datetime(2026, 10, 2, 12, 0, tzinfo=dt.UTC)


def _base(fraccion="0.5"):
    return {
        "ads_optimizer_mode": "live",
        f"ads_target_acos_pct_{PLAT}": "20",
        f"ads_target_fraccion_margen_{PLAT}": fraccion,
    }


@_skip_db
def test_guardar_confianzas_label_nombra_ambos_valores():
    """Plan A3: guardar un cambio escribe fila nueva con label que nombra
    ambos valores; lo demas viaja intacto."""
    with _db_con_rol_admin("orbit_cfg_conf") as (conn, _a, _b):
        vieja = conn.execute(
            "INSERT INTO config_version (label, settings) VALUES (%s, %s) RETURNING id",
            ("previa", Json(_base())),
        ).fetchone()[0]
        salida = config_write.guarda_config(
            conn,
            platform=PLAT,
            base_config_version_id=vieja,
            ahora=AHORA,
            confianza_recorte=Decimal("0.90"),
            confianza_subida=Decimal("0.60"),
        )
        fila = conn.execute(
            "SELECT label, settings FROM config_version WHERE id = %s",
            (salida["config_version_id"],),
        ).fetchone()
        assert "confianza recorte ausente -> 0.90" in fila[0]
        assert "confianza subida ausente -> 0.60" in fila[0]
        assert fila[1][f"ads_confianza_recorte_{PLAT}"] == "0.90"
        assert fila[1][f"ads_confianza_subida_{PLAT}"] == "0.60"
        assert fila[1][f"ads_target_fraccion_margen_{PLAT}"] == "0.5"
        assert g.confianza_recorte_desde_settings(fila[1], PLAT) == Decimal("0.90")
        assert g.confianza_subida_desde_settings(fila[1], PLAT) == Decimal("0.60")


def test_fraccion_sin_cambio_es_noop():
    """Plan A3: guardar la fraccion vigente sin tocar nada es edicion
    vacia (no escribe fila)."""
    with pytest.raises(config_write.SettingsInvalido, match="Nada que cambiar"):
        config_write.proxima_config(
            _base(),
            PLAT,
            margen_habilitado=True,
            fraccion=Decimal("0.5"),
        )


@_skip_db
def test_segundo_guardado_identico_es_noop():
    """Plan A3: repetir la misma edicion no escribe otra fila."""
    with _db_con_rol_admin("orbit_cfg_conf2") as (conn, _a, _b):
        vieja = conn.execute(
            "INSERT INTO config_version (label, settings) VALUES (%s, %s) RETURNING id",
            ("previa", Json(_base())),
        ).fetchone()[0]
        primera = config_write.guarda_config(
            conn,
            platform=PLAT,
            base_config_version_id=vieja,
            ahora=AHORA,
            confianza_recorte=Decimal("0.90"),
        )
        with pytest.raises(config_write.SettingsInvalido, match="Nada que cambiar"):
            config_write.guarda_config(
                conn,
                platform=PLAT,
                base_config_version_id=primera["config_version_id"],
                ahora=AHORA,
                confianza_recorte=Decimal("0.90"),
            )
        total = conn.execute("SELECT count(*) FROM config_version").fetchone()[0]
        assert total == 2


@_skip_db
@pytest.mark.parametrize("mala", ["0.40", "1.0", "1.5", "0.49"])
def test_confianza_fuera_de_rango_rechazada_sin_fila(mala):
    """Plan A3: 0.40 y 1.0 (y vecinos) se rechazan sin fila nueva."""
    with _db_con_rol_admin("orbit_cfg_conf3") as (conn, _a, _b):
        vieja = conn.execute(
            "INSERT INTO config_version (label, settings) VALUES (%s, %s) RETURNING id",
            ("previa", Json(_base())),
        ).fetchone()[0]
        with pytest.raises(config_write.SettingsInvalido, match="confianza"):
            config_write.guarda_config(
                conn,
                platform=PLAT,
                base_config_version_id=vieja,
                ahora=AHORA,
                confianza_subida=Decimal(mala),
            )
        total = conn.execute("SELECT count(*) FROM config_version").fetchone()[0]
        assert total == 1


@_skip_db
def test_endpoint_post_confianzas_wire_200_y_422(tmp_path, monkeypatch):
    """F2 AI-review PR #383: el contrato por el wire que usa el dueno
    (0.99 -> 200 con "0.99" exacto en la fila; 1.0 y 0.40 -> 422)."""
    with _db_con_rol_admin("orbit_cfg_wire") as (conn, dsn_admin, _dsn_l):
        vieja = conn.execute(
            "INSERT INTO config_version (label, settings) VALUES (%s, %s) RETURNING id",
            ("previa", Json(_base())),
        ).fetchone()[0]
        _secrets_token(tmp_path, monkeypatch)
        monkeypatch.setenv("ORBIT_DSN_ADMIN", dsn_admin)
        cliente = TestClient(app)
        headers = {"x-orbit-token": TOKEN}
        url = f"/api/ads-optimizer/settings/{PLAT}"
        ok = cliente.post(
            url,
            json={
                "base_config_version_id": vieja,
                "confianza_recorte": "0.99",
                "confianza_subida": "0.50",
            },
            headers=headers,
        )
        assert ok.status_code == 200, ok.text
        settings = conn.execute(
            "SELECT settings FROM config_version WHERE id = %s",
            (ok.json()["config_version_id"],),
        ).fetchone()[0]
        assert settings[f"ads_confianza_recorte_{PLAT}"] == "0.99"
        assert settings[f"ads_confianza_subida_{PLAT}"] == "0.50"
        for mala in ("1.0", "0.40"):
            resp = cliente.post(
                url,
                json={
                    "base_config_version_id": ok.json()["config_version_id"],
                    "confianza_recorte": mala,
                },
                headers=headers,
            )
            assert resp.status_code == 422, (mala, resp.text)
        assert conn.execute("SELECT count(*) FROM config_version").fetchone()[0] == 2


@_skip_db
def test_get_settings_expone_confianzas_resueltas(monkeypatch):
    """F2 AI-review PR #383: GET /api/dashboard/settings trae ambas claves
    resueltas (guardada + default relleno)."""
    from test_api_dashboard import _config_version, _db_temporal, _goal_db

    with _db_temporal("orbit_cfg_get") as (conn, dsn_read):
        _config_version(
            conn,
            {
                "ads_optimizer_mode": "live",
                f"ads_target_acos_pct_{PLAT}": "20",
                "ads_target_acos_pct_amazon_mx": "22",
                f"ads_confianza_recorte_{PLAT}": "0.90",
            },
        )
        _goal_db(conn, scope="platform", platform=PLAT, target=None)
        _goal_db(conn, scope="platform", platform="amazon_mx", target=None)
        monkeypatch.setenv("ORBIT_DSN_READ", dsn_read)
        resp = TestClient(app).get("/api/dashboard/settings")
        assert resp.status_code == 200, resp.text
        plats = {p["plataforma"]: p for p in resp.json()["plataformas"]}
        assert plats[PLAT]["confianza_recorte"] == "0.90"
        assert plats[PLAT]["confianza_subida"] == "0.70"
        assert plats["amazon_mx"]["confianza_recorte"] == "0.80"


@_skip_db
def test_get_settings_fraccion_corrupta_no_se_muestra(monkeypatch):
    """Lane 5 A3: fraccion corrupta en la vigente = el GET NO muestra
    (500, igual que target y confianzas corruptas)."""
    from test_api_dashboard import _config_version, _db_temporal, _goal_db

    with _db_temporal("orbit_cfg_corrupt") as (conn, dsn_read):
        _config_version(
            conn,
            {
                "ads_optimizer_mode": "live",
                f"ads_target_acos_pct_{PLAT}": "20",
                f"ads_target_fraccion_margen_{PLAT}": "5",
            },
        )
        _goal_db(conn, scope="platform", platform=PLAT, target=None)
        monkeypatch.setenv("ORBIT_DSN_READ", dsn_read)
        resp = TestClient(app, raise_server_exceptions=False).get("/api/dashboard/settings")
        assert resp.status_code == 500


def test_cada_plataforma_conserva_sus_valores():
    """Plan A3: editar una plataforma no toca las claves de la otra."""
    base = dict(_base())
    base[f"ads_confianza_recorte_{OTRA}"] = "0.95"
    nuevo, cambios = config_write.proxima_config(base, PLAT, confianza_recorte=Decimal("0.90"))
    assert nuevo[f"ads_confianza_recorte_{OTRA}"] == "0.95"
    assert nuevo[f"ads_confianza_recorte_{PLAT}"] == "0.90"
    # F4 AI-review PR #383: el rastro nombra SOLO el cambio us (nada de mx).
    assert cambios == ["confianza recorte ausente -> 0.90"]


# ---------------------------------------------------------------------------
# Interruptor del motor de bids (M.3): ads_bid_politica_<platform>
# ---------------------------------------------------------------------------


def test_motor_bid_proxima_guarda_niveles_quita_con_apagado_y_no_toca():
    """M.3: "niveles_v3" ESCRIBE la clave, "apagado" la QUITA, None no
    toca, ajeno (incluidos los IDs viejos "bandas_v1" y "evidencia_v2")
    = SettingsInvalido, repetir valor = vacia."""
    k = f"ads_bid_politica_{PLAT}"
    nuevo, cambios = config_write.proxima_config(_base(), PLAT, motor_bid="niveles_v3")
    assert nuevo[k] == "niveles_v3"
    assert cambios == ["motor bid ausente -> niveles_v3"]
    assert g.politica_bid_desde_settings(nuevo, PLAT) == "niveles_v3"
    assert g.politica_bid_desde_settings(nuevo, OTRA) is None

    base_on = dict(_base())
    base_on[k] = "niveles_v3"
    nuevo2, cambios2 = config_write.proxima_config(base_on, PLAT, motor_bid="apagado")
    assert k not in nuevo2
    assert cambios2 == ["motor bid niveles_v3 -> ausente"]
    assert g.politica_bid_desde_settings(nuevo2, PLAT) is None

    for malo in ("", "bandas_v1", "evidencia_v2", "v2"):
        with pytest.raises(config_write.SettingsInvalido, match="motor de pujas"):
            config_write.proxima_config(_base(), PLAT, motor_bid=malo)
    with pytest.raises(config_write.SettingsInvalido, match="Nada que cambiar"):
        config_write.proxima_config(base_on, PLAT, motor_bid="niveles_v3")
    with pytest.raises(config_write.SettingsInvalido, match="Nada que cambiar"):
        config_write.proxima_config(_base(), PLAT)
    with pytest.raises(config_write.SettingsInvalido, match="Nada que cambiar"):
        config_write.proxima_config(_base(), PLAT, motor_bid="apagado")


def test_motor_bid_vigente_con_bandas_v1_rechaza_edicion_que_no_toca_clave():
    """M.3: con una config vigente que trae "bandas_v1", una edicion que
    no toca la clave levanta SettingsInvalido (la validacion final relee
    con politica_bid_desde_settings)."""
    k = f"ads_bid_politica_{PLAT}"
    base_vieja = dict(_base())
    base_vieja[k] = "bandas_v1"
    with pytest.raises(config_write.SettingsInvalido, match="motor de pujas"):
        config_write.proxima_config(
            base_vieja, PLAT, caps={"bid": 10}, target_manual_pct=Decimal("20")
        )


@_skip_db
def test_guardar_motor_bid_label_y_lector():
    """M.3: guardar el interruptor escribe fila nueva con label y la
    config resultante pasa el lector del motor (regla 2). Apagar quita
    la clave."""
    with _db_con_rol_admin("orbit_cfg_motor") as (conn, _a, _b):
        vieja = conn.execute(
            "INSERT INTO config_version (label, settings) VALUES (%s, %s) RETURNING id",
            ("previa", Json(_base())),
        ).fetchone()[0]
        salida = config_write.guarda_config(
            conn, platform=PLAT, base_config_version_id=vieja, ahora=AHORA, motor_bid="niveles_v3"
        )
        fila = conn.execute(
            "SELECT label, settings FROM config_version WHERE id = %s",
            (salida["config_version_id"],),
        ).fetchone()
        assert "motor bid ausente -> niveles_v3" in fila[0]
        assert fila[1][f"ads_bid_politica_{PLAT}"] == "niveles_v3"
        assert g.politica_bid_desde_settings(fila[1], PLAT) == "niveles_v3"
        # Apagar quita la clave (ausente = el motor no mueve bids).
        salida2 = config_write.guarda_config(
            conn,
            platform=PLAT,
            base_config_version_id=salida["config_version_id"],
            ahora=AHORA,
            motor_bid="apagado",
        )
        fila2 = conn.execute(
            "SELECT settings FROM config_version WHERE id = %s",
            (salida2["config_version_id"],),
        ).fetchone()[0]
        assert f"ads_bid_politica_{PLAT}" not in fila2


@_skip_db
def test_endpoint_post_motor_bid_wire_200_y_422(tmp_path, monkeypatch):
    """M.3: el contrato por el wire (niveles_v3 -> 200 con la clave en la
    fila; apagado -> 200 y la quita; bandas_v1 -> 422 del Literal)."""
    with _db_con_rol_admin("orbit_cfg_motorw") as (conn, dsn_admin, _dsn_l):
        vieja = conn.execute(
            "INSERT INTO config_version (label, settings) VALUES (%s, %s) RETURNING id",
            ("previa", Json(_base())),
        ).fetchone()[0]
        _secrets_token(tmp_path, monkeypatch)
        monkeypatch.setenv("ORBIT_DSN_ADMIN", dsn_admin)
        cliente = TestClient(app)
        headers = {"x-orbit-token": TOKEN}
        url = f"/api/ads-optimizer/settings/{PLAT}"
        ok = cliente.post(
            url,
            json={"base_config_version_id": vieja, "motor_bid": "niveles_v3"},
            headers=headers,
        )
        assert ok.status_code == 200, ok.text
        settings = conn.execute(
            "SELECT settings FROM config_version WHERE id = %s",
            (ok.json()["config_version_id"],),
        ).fetchone()[0]
        assert settings[f"ads_bid_politica_{PLAT}"] == "niveles_v3"
        malo = cliente.post(
            url,
            json={
                "base_config_version_id": ok.json()["config_version_id"],
                "motor_bid": "bandas_v1",
            },
            headers=headers,
        )
        assert malo.status_code == 422, malo.text
        apaga = cliente.post(
            url,
            json={
                "base_config_version_id": ok.json()["config_version_id"],
                "motor_bid": "apagado",
            },
            headers=headers,
        )
        assert apaga.status_code == 200, apaga.text
        settings2 = conn.execute(
            "SELECT settings FROM config_version WHERE id = %s",
            (apaga.json()["config_version_id"],),
        ).fetchone()[0]
        assert f"ads_bid_politica_{PLAT}" not in settings2


def test_literal_motor_bid_api_pineado_contra_valor():
    """M.3: el Literal del endpoint admite EXACTAMENTE los dos valores
    sellados; si goals cambia el vocabulario, este test truena."""
    from typing import get_args

    from app.api_write import CuerpoSettings

    anotacion = CuerpoSettings.model_fields["motor_bid"].annotation
    literales = [a for a in get_args(anotacion) if a is not type(None)]
    assert len(literales) == 1
    assert set(get_args(literales[0])) == {g.POLITICA_BID_VIGENTE, "apagado"}


@_skip_db
def test_get_settings_expone_motor_bid_crudo_y_vive(monkeypatch):
    """M.3: GET /api/dashboard/settings trae motor_bid CRUDO (None =
    ausente) + motor_bid_vive RESUELTO por plataforma."""
    from test_api_dashboard import _config_version, _db_temporal, _goal_db

    with _db_temporal("orbit_cfg_getmotor") as (conn, dsn_read):
        _config_version(
            conn,
            {
                "ads_optimizer_mode": "live",
                f"ads_target_acos_pct_{PLAT}": "20",
                "ads_target_acos_pct_amazon_mx": "22",
                f"ads_bid_politica_{PLAT}": "niveles_v3",
            },
        )
        _goal_db(conn, scope="platform", platform=PLAT, target=None)
        _goal_db(conn, scope="platform", platform="amazon_mx", target=None)
        monkeypatch.setenv("ORBIT_DSN_READ", dsn_read)
        resp = TestClient(app).get("/api/dashboard/settings")
        assert resp.status_code == 200, resp.text
        plats = {p["plataforma"]: p for p in resp.json()["plataformas"]}
        assert plats[PLAT]["motor_bid"] == "niveles_v3"
        assert plats[PLAT]["motor_bid_vive"] is True
        assert plats["amazon_mx"]["motor_bid"] is None
        assert plats["amazon_mx"]["motor_bid_vive"] is False


@_skip_db
def test_get_settings_motor_bid_corrupto_no_se_muestra(monkeypatch):
    """M.3: clave presente pero corrupta (el ID viejo bandas_v1) = el GET
    NO muestra (500, igual que target/fraccion/confianzas corruptas)."""
    from test_api_dashboard import _config_version, _db_temporal, _goal_db

    with _db_temporal("orbit_cfg_motorc") as (conn, dsn_read):
        _config_version(
            conn,
            {
                "ads_optimizer_mode": "live",
                f"ads_target_acos_pct_{PLAT}": "20",
                f"ads_bid_politica_{PLAT}": "bandas_v1",
            },
        )
        _goal_db(conn, scope="platform", platform=PLAT, target=None)
        monkeypatch.setenv("ORBIT_DSN_READ", dsn_read)
        resp = TestClient(app, raise_server_exceptions=False).get("/api/dashboard/settings")
        assert resp.status_code == 500


# ---------------------------------------------------------------------------
# Apagador de precios (REPRICING 02 S.2): precio_modo_global y
# precio_modo_universo desde /settings
# ---------------------------------------------------------------------------


def _base_precio():
    return {
        **_base(),
        "precio_modo_global": "live",
        "precio_modo_universo": {"amazon_mx/fba": "live", "meli/meli": "shadow"},
    }


@_skip_db
def test_s2_guardar_precio_modo_global_off_conserva_claves():
    """S.2: guardar el modo global inserta una config_version que conserva
    todas las demas claves (Ads y universos intactos)."""
    with _db_con_rol_admin("orbit_cfg_s2glob") as (conn, _a, _b):
        vieja = conn.execute(
            "INSERT INTO config_version (label, settings) VALUES (%s, %s) RETURNING id",
            ("previa", Json(_base_precio())),
        ).fetchone()[0]
        salida = config_write.guarda_config(
            conn,
            platform=PLAT,
            base_config_version_id=vieja,
            ahora=AHORA,
            precio_modo_global="off",
        )
        fila = conn.execute(
            "SELECT label, settings FROM config_version WHERE id = %s",
            (salida["config_version_id"],),
        ).fetchone()
        assert "precio modo global live -> off" in fila[0]
        assert fila[1]["precio_modo_global"] == "off"
        assert fila[1]["precio_modo_universo"] == {"amazon_mx/fba": "live", "meli/meli": "shadow"}
        assert fila[1][f"ads_target_fraccion_margen_{PLAT}"] == "0.5"
        assert fila[1]["ads_optimizer_mode"] == "live"


def test_s2_proxima_precio_modo_universo_fusiona_por_universo():
    """S.2: el objeto universo se fusiona por llave (un POST parcial no
    borra los demas universos); repetir valor es edicion vacia."""
    nuevo, cambios = config_write.proxima_config(
        _base_precio(), PLAT, precio_modo_universo={"meli/meli": "live"}
    )
    assert nuevo["precio_modo_universo"] == {"amazon_mx/fba": "live", "meli/meli": "live"}
    assert cambios == ["precio modo meli/meli shadow -> live"]
    with pytest.raises(config_write.SettingsInvalido, match="Nada que cambiar"):
        config_write.proxima_config(
            _base_precio(), PLAT, precio_modo_universo={"meli/meli": "shadow"}
        )


def test_s2_proxima_precio_modos_rechaza_vocabulario_y_fuera_de_registro():
    """S.2: modo fuera de off/shadow/live, universo fuera del registro o
    objeto que no es objeto = SettingsInvalido (422 en la ruta)."""
    with pytest.raises(config_write.SettingsInvalido, match="precio_modo_global"):
        config_write.proxima_config(_base_precio(), PLAT, precio_modo_global="turbo")
    for malo in ("amazon_mx/nope", "sin-diagonal", "meli/meli/extra", ""):
        with pytest.raises(config_write.SettingsInvalido, match="universo"):
            config_write.proxima_config(_base_precio(), PLAT, precio_modo_universo={malo: "live"})
    with pytest.raises(config_write.SettingsInvalido, match="universo"):
        config_write.proxima_config(
            _base_precio(), PLAT, precio_modo_universo={"amazon_mx/fba": "turbo"}
        )
    with pytest.raises(config_write.SettingsInvalido, match="precio_modo_universo"):
        config_write.proxima_config(_base_precio(), PLAT, precio_modo_universo=["live"])


def test_s2_proxima_precio_global_corrupto_rechaza_edicion_que_no_lo_toca():
    """S.2: con un global corrupto en la vigente, una edicion que no lo
    toca se rechaza (la resultante se valida con el vocabulario del
    motor, igual que motor_bid con bandas_v1)."""
    base = dict(_base_precio())
    base["precio_modo_global"] = "turbo"
    with pytest.raises(config_write.SettingsInvalido, match="precio_modo_global"):
        config_write.proxima_config(base, PLAT, caps={"bid": 10})


@_skip_db
def test_s2_endpoint_post_precio_modos_wire_200_422_401(tmp_path, monkeypatch):
    """S.2: el contrato por el wire (off -> 200 con la fila; modo ajeno y
    universo fuera del registro -> 422; meli/meli se guarda desde una de
    las dos rutas; sin token -> 401)."""
    with _db_con_rol_admin("orbit_cfg_s2wire") as (conn, dsn_admin, _dsn_l):
        vieja = conn.execute(
            "INSERT INTO config_version (label, settings) VALUES (%s, %s) RETURNING id",
            ("previa", Json(_base_precio())),
        ).fetchone()[0]
        _secrets_token(tmp_path, monkeypatch)
        monkeypatch.setenv("ORBIT_DSN_ADMIN", dsn_admin)
        cliente = TestClient(app)
        headers = {"x-orbit-token": TOKEN}
        url = f"/api/ads-optimizer/settings/{PLAT}"
        ok = cliente.post(
            url,
            json={"base_config_version_id": vieja, "precio_modo_global": "off"},
            headers=headers,
        )
        assert ok.status_code == 200, ok.text
        settings = conn.execute(
            "SELECT settings FROM config_version WHERE id = %s",
            (ok.json()["config_version_id"],),
        ).fetchone()[0]
        assert settings["precio_modo_global"] == "off"
        assert settings["precio_modo_universo"]["meli/meli"] == "shadow"
        # meli/meli se guarda con una de las dos rutas (amazon_us aqui).
        meli = cliente.post(
            url,
            json={
                "base_config_version_id": ok.json()["config_version_id"],
                "precio_modo_universo": {"meli/meli": "live"},
            },
            headers=headers,
        )
        assert meli.status_code == 200, meli.text
        settings_meli = conn.execute(
            "SELECT settings FROM config_version WHERE id = %s",
            (meli.json()["config_version_id"],),
        ).fetchone()[0]
        assert settings_meli["precio_modo_universo"]["meli/meli"] == "live"
        assert settings_meli["precio_modo_universo"]["amazon_mx/fba"] == "live"
        vigente = meli.json()["config_version_id"]
        for cuerpo in (
            {"precio_modo_global": "turbo"},
            {"precio_modo_universo": {"amazon_mx/nope": "live"}},
            {"precio_modo_universo": {"amazon_mx/fba": "turbo"}},
        ):
            resp = cliente.post(
                url, json={"base_config_version_id": vigente, **cuerpo}, headers=headers
            )
            assert resp.status_code == 422, (cuerpo, resp.text)
        sin_token = cliente.post(url, json={"base_config_version_id": vigente})
        assert sin_token.status_code == 401, sin_token.text
        assert conn.execute("SELECT count(*) FROM config_version").fetchone()[0] == 3


def test_s2_literal_precio_modo_global_pineado_contra_vocabulario():
    """S.2: el Literal del endpoint admite EXACTAMENTE off/shadow/live; si
    el vocabulario del motor cambia, este test truena."""
    from typing import get_args

    from app.api_write import CuerpoSettings
    from app.precio.config import MODOS

    anotacion = CuerpoSettings.model_fields["precio_modo_global"].annotation
    literales = [a for a in get_args(anotacion) if a is not type(None)]
    assert len(literales) == 1
    assert set(get_args(literales[0])) == set(MODOS)


@_skip_db
def test_s2_get_settings_expone_precio_modos(monkeypatch):
    """S.2: GET /api/dashboard/settings trae el modo global y el objeto por
    universo de la vigente (ausentes = null y {}: la pagina tolera configs
    viejas)."""
    from test_api_dashboard import _config_version, _db_temporal, _goal_db

    with _db_temporal("orbit_cfg_s2get") as (conn, dsn_read):
        _config_version(
            conn,
            {
                "ads_optimizer_mode": "live",
                f"ads_target_acos_pct_{PLAT}": "20",
                "ads_target_acos_pct_amazon_mx": "22",
                "precio_modo_global": "shadow",
                "precio_modo_universo": {"amazon_mx/fba": "shadow"},
            },
        )
        _goal_db(conn, scope="platform", platform=PLAT, target=None)
        _goal_db(conn, scope="platform", platform="amazon_mx", target=None)
        monkeypatch.setenv("ORBIT_DSN_READ", dsn_read)
        resp = TestClient(app).get("/api/dashboard/settings")
        assert resp.status_code == 200, resp.text
        datos = resp.json()
        assert datos["precio_modo_global"] == "shadow"
        assert datos["precio_modo_universo"] == {"amazon_mx/fba": "shadow"}
        assert datos["precio_universos"] == [
            "amazon_mx/fba",
            "amazon_mx/fbm",
            "amazon_us/fbm",
            "meli/meli",
        ]
    with _db_temporal("orbit_cfg_s2getvieja") as (conn, dsn_read):
        _config_version(
            conn,
            {
                "ads_optimizer_mode": "live",
                f"ads_target_acos_pct_{PLAT}": "20",
                "ads_target_acos_pct_amazon_mx": "22",
            },
        )
        _goal_db(conn, scope="platform", platform=PLAT, target=None)
        _goal_db(conn, scope="platform", platform="amazon_mx", target=None)
        monkeypatch.setenv("ORBIT_DSN_READ", dsn_read)
        resp = TestClient(app).get("/api/dashboard/settings")
        assert resp.status_code == 200, resp.text
        assert resp.json()["precio_modo_global"] is None
        assert resp.json()["precio_modo_universo"] == {}


def test_arreglos01_x_la_meta_manual_de_settings_vive_en_la_banda():
    for fuera in (Decimal("5"), Decimal("60")):
        with pytest.raises(config_write.SettingsInvalido, match="entre 10 % y 45 %"):
            config_write.proxima_config(_base(), PLAT, target_manual_pct=fuera, ack_respaldo=True)
    nuevo, cambios = config_write.proxima_config(
        _base(), PLAT, target_manual_pct=Decimal("10"), ack_respaldo=True
    )
    assert nuevo[f"ads_target_acos_pct_{PLAT}"] == "10"
    assert cambios == ["target manual 20 -> 10"]


def test_aplica_recuperacion_normaliza_memoria_a_int():
    """Hallazgo #17: recuperacion_memoria_dias en str o float se persiste como
    int normalizado y repetir con el mismo entero produce 0 cambios."""
    clave = f"ads_bid_recuperacion_memoria_dias_{PLAT}"

    nuevo_str, cambios_str = config_write.proxima_config(
        _base(), PLAT, recuperacion_memoria_dias="180"
    )
    assert nuevo_str[clave] == 180
    assert type(nuevo_str[clave]) is int
    assert cambios_str == ["memoria del bid mas alto ausente -> 180"]
    for repetido in (180, "180", 180.0):
        with pytest.raises(config_write.EdicionVacia):
            config_write.proxima_config(nuevo_str, PLAT, recuperacion_memoria_dias=repetido)

    nuevo_flt, cambios_flt = config_write.proxima_config(
        _base(), PLAT, recuperacion_memoria_dias=180.0
    )
    assert nuevo_flt[clave] == 180
    assert type(nuevo_flt[clave]) is int
    assert cambios_flt == ["memoria del bid mas alto ausente -> 180"]
    with pytest.raises(config_write.EdicionVacia):
        config_write.proxima_config(nuevo_flt, PLAT, recuperacion_memoria_dias=180)
