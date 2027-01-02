"""VENTAS 01 C.9: Ajustes, Productos y Dinero se leen sin saber programar.

Cada prueba pide la pagina servida y mira SOLO el texto visible (sin etiquetas
ni scripts): las frases que hablaban como programador («target», «floor»,
«enabled», «rail», «sin entrada = off», «lotes de presupuesto», «bolsas»...)
ya no estan, y las frases llanas si. En ingles solo quedan harvest, keyword,
ad group y negative.
"""

from __future__ import annotations

import html as html_mod
import re

from fastapi.testclient import TestClient
from test_pantalla_dinero import _fila_ui
from test_ui import _html_productos, _pantalla_p4
from test_ui_temporadas_goals_rediseno import _datos

from app import ui
from app.api import _conexion_lectura
from app.main import app


def _visible(texto_html: str) -> str:
    sin_scripts = re.sub(r"<script\b[^>]*>.*?</script>", " ", texto_html, flags=re.S)
    sin_estilos = re.sub(r"<style\b[^>]*>.*?</style>", " ", sin_scripts, flags=re.S)
    sin_tags = re.sub(r"<[^>]+>", " ", sin_estilos)
    return re.sub(r"\s+", " ", html_mod.unescape(sin_tags))


def _con_settings(monkeypatch, ruta: str) -> str:
    monkeypatch.setattr(ui.dash, "settings", lambda conn=None: _datos())
    app.dependency_overrides[_conexion_lectura] = lambda: None
    try:
        resp = TestClient(app).get(ruta)
    finally:
        app.dependency_overrides.pop(_conexion_lectura, None)
    assert resp.status_code == 200, resp.text
    return _visible(resp.text)


def test_ajustes_plataformas_hablan_llano(monkeypatch):
    texto = _con_settings(monkeypatch, "/settings")
    for frase in (
        "Motor de pujas",
        "Por niveles",
        "Meta manual (respaldo)",
        "Meta de ACoS",
        "Puja mínima",
        "Puja máxima",
        "Encendida",
        "Pujas activas",
        "Elige la plataforma en la lista o en el botón de abajo.",
        "Si no tiene valor, queda apagado.",
    ):
        assert frase in texto, frase
    for jerga in (
        "Motor de bids",
        "niveles v3",
        "Target manual",
        "Floor",
        "Ceiling",
        "Enabled",
        "rail",
        "Sin entrada = off",
    ):
        assert jerga not in texto, jerga


def test_ajustes_metas_de_campana_hablan_llano(monkeypatch):
    texto = _con_settings(monkeypatch, "/settings/goals")
    for frase in (
        "Metas de campaña",
        "Meta de ACoS",
        "Encendida",
        "Guardar meta de campaña",
        "Prioridad",
        "manda sobre la meta de la plataforma",
        "Sin meta",
    ):
        assert frase in texto, frase
    for jerga in (
        "Goals de campaña",
        "Target ACoS",
        "Enabled",
        "Guardar goal campaña",
        "Precedencia",
        "pisa a la meta",
        "Sin target",
    ):
        assert jerga not in texto, jerga


def test_temporadas_hablan_llano(monkeypatch):
    texto = _con_settings(monkeypatch, "/settings/temporadas")
    for frase in (
        "Configuración vigente",
        "Configuración #70",
        "Bajar las pujas al empezar la baja (%)",
        "Práctica",
        "En vivo",
    ):
        assert frase in texto, frase
    for jerga in ("Config vigente", "Config #", "bids", "Bids"):
        assert jerga not in texto, jerga


def _dp_productos() -> dict:
    return {
        "cycle_id": 5,
        "decidido_el": "2026-12-20T10:00:00+00:00",
        "modo_meta": "live",
        "modo_meta_texto": "en vivo",
        "error": None,
        "resumen": {
            "grupos_aptos": 2,
            "hojas_bajo_grupo_apto": 3,
            "hojas_efectivas": 2,
            "hojas_pisadas_por_goal_con_target": 1,
        },
        "con_meta": 1,
        "motivos_presentes": [],
        "productos": [
            {
                "product_id": 1,
                "nombre": "Collar",
                "sku": "SC-1",
                "margen_pct": "40.00",
                "margen_desde": "2026-11-01",
                "margen_hasta": "2026-12-01",
                "meta_pct": "20.00",
                "motivos": [],
                "grupos": [
                    {
                        "grupo_id": 9,
                        "grupo": "Grupo collar",
                        "campana": "Campana A",
                        "domina_goal": False,
                        "hojas": [
                            {
                                "hoja_id": 101,
                                "texto": "collar plata",
                                "target_vigente": "25.00",
                                "procedencia_vigente": "goal_plataforma",
                                "veredicto_actual": "Mantener",
                                "target_con_meta": "20.00",
                                "veredicto_con_meta": "Mover -12 % a 0.88",
                                "cambia": True,
                            }
                        ],
                    }
                ],
            }
        ],
        "pausa": {
            "modo": "shadow",
            "modo_texto": "en práctica",
            "con_propuestas": 0,
            "propuestas": 0,
            "confirmados": 0,
            "productos": [],
        },
        "limites_pausa": {
            "clics": 12,
            "gasto": "5.00",
            "gasto_texto": "5.00",
            "moneda": "MXN",
            "guardados": True,
            "config_version_id": 70,
            "error": None,
            "modo": "shadow",
            "modo_texto": "en práctica",
            "modo_error": None,
        },
    }


def test_productos_habla_llano(monkeypatch):
    resp = _html_productos(
        monkeypatch,
        _pantalla_p4(
            candidatos=[
                {
                    "product_id": 1,
                    "sku": "SC-1",
                    "nombre": "Collar",
                    "unidades_90d": 2,
                    "clics_ads_60d": 19,
                    "listing_ids": [11],
                }
            ],
            decisiones_producto=_dp_productos(),
        ),
    )
    assert resp.status_code == 200, resp.text
    texto = _visible(resp.text)
    for frase in (
        "Pedidos en 90 días",
        "Clics de anuncios en 60 días",
        "grupos que anuncian solo ese producto",
        "keywords y productos objetivo",
        "Keyword o producto objetivo",
        "Meta hoy",
        "Meta con la del producto",
        "Guardar límites con la clave",
        "Una meta de campaña con valor manda sobre ella.",
        "Sacar de los grupos compartidos",
        "que no se pueden evaluar.",
    ):
        assert frase in texto, frase
    for jerga in (
        "Pedidos 90d",
        "Clics ads 60d",
        "grupos aptos",
        "Target hoy",
        "Target con meta",
        "Guardar límites con token",
        "goal de campaña",
        "bolsas",
        "no puedo juzgar",
    ):
        assert jerga not in texto, jerga


def _grupo_presupuesto() -> dict:
    return {
        "grupo_id": 3,
        "nombre_base": "Grupo A",
        "tipo_producto": "bundle",
        "plataforma": "amazon_mx",
        "modo_plataforma": "shadow",
        "modo_grupo": "shadow",
        "modo_efectivo": "shadow",
        "total_actual": "300.00",
        "campanas_activas": [
            {
                "campana_id": 7,
                "nombre": "Campana A",
                "presupuesto_diario": "150.00",
                "revision": "rev-1",
            }
        ],
        "propuesta": None,
        "abstenciones": [],
        "fuente_stale": False,
        "alerta_stale": None,
        "autorizacion_total_vigente": None,
        "puede_autorizar_total": True,
    }


def _lote_presupuesto() -> dict:
    return {
        "lote_id": 9,
        "grupo_id": 3,
        "tipo": "redistribucion",
        "modo_origen": "live",
        "total_antes": "300.00 MXN",
        "total_despues": "300.00 MXN",
        "estado": "confirmado",
        "reversa_autorizada": False,
        "tipo_texto": "Reparto entre campañas",
        "estado_texto": "Confirmado",
    }


def test_dinero_habla_llano(monkeypatch):
    def _dinero(conn, plataforma=None):
        from app.campana_ajustes import CLASES_SELLADAS, ORDEN_CLASES

        return {
            "plataforma": plataforma or "amazon_mx",
            "moneda": "MXN",
            "desde": "2026-07-06",
            "hasta": "2026-10-04",
            "filas": [_fila_ui()],
            "total": _fila_ui(tipo=""),
            "hojas_sin_clasificar": 0,
            "target_acos_pct": "13.3",
            "por_ubicacion": [],
            "por_campana": [],
            "clases_ajuste": [c for c in ORDEN_CLASES if c in CLASES_SELLADAS],
            "propuestas_presupuesto": [_grupo_presupuesto()],
            "lotes_presupuesto": [_lote_presupuesto()],
        }

    monkeypatch.setattr(ui.dash, "donde_poner_el_dinero", _dinero)
    app.dependency_overrides[_conexion_lectura] = lambda: None
    try:
        resp = TestClient(app).get("/donde-poner-el-dinero", params={"plataforma": "amazon_mx"})
    finally:
        app.dependency_overrides.pop(_conexion_lectura, None)
    assert resp.status_code == 200, resp.text
    texto = _visible(resp.text)
    for frase in (
        "No aparta presupuesto ni envía cambios a Amazon.",
        "Actualizar montos de hoy",
        "Cambios de presupuesto",
        "Reparto entre campañas",
        "Confirmado",
        "Revertir este cambio",
    ):
        assert frase in texto, frase
    for jerga in (
        "No crea lote",
        "Actualizar revisiones",
        "Lotes de presupuesto",
        "Revertir lote",
        "redistribucion",
    ):
        assert jerga not in texto, jerga
