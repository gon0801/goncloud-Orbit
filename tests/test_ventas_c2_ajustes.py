"""C.2: ajustes retirados de la meta unica y `extra=forbid` en CuerpoSettings.

Movidas de `test_settings_escritura.py` (b84b6b5f y 7b20b37b) para que ese
archivo no pase de 900 lineas. Mismos cuerpos; los ayudantes se importan.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from psycopg.types.json import Json
from test_api_write import TOKEN, _db_con_rol_admin, _secrets_token
from test_settings_escritura import CLAVE_TARGET, PLAT, _skip_db

from app.main import app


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
