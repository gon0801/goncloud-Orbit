"""Regresion del rediseno de Salud y Configuracion (bloque 7).

Estas pruebas describen el contrato visible del rediseno aprobado: una
plataforma por vista con rail de 190 px y hoja inferior movil, jerarquia de
tarjetas de estado, divulgacion progresiva de token y formularios de edicion,
filas moviles compactas y cero CSS/JS inline por la CSP `default-src 'self'`.

Fallan contra la base del bloque 1 (0d7b2ad2) y pasan con el rediseno. No
tocan la API ni la logica financiera: renderizan las plantillas con datos de
muestra y leen el CSS.
"""

from __future__ import annotations

import re
from pathlib import Path

from app import ui
from app.ui_salud import vista_salud

RAIZ = Path(ui.__file__).resolve().parent


def _html_salud(
    plataforma: str | None = None,
    *,
    sin_ciclo: bool = False,
    solo_aviso_campana: bool = False,
) -> str:
    datos = {
        "amazon_us": {
            "ultimo_ciclo": {
                "id": 482,
                "status": "done",
                "mode": "shadow",
                "decisions_count": 2,
                "applied_count": 0,
                "started_at": "2026-11-28T16:57:00+00:00",
            },
            "historico_14d": [
                {
                    "cycle_id": 482,
                    "status": "done",
                    "decisions_count": 2,
                    "started_at": "2026-11-28T16:57:00+00:00",
                    "motivo": "cierre normal",
                },
                {
                    "cycle_id": 481,
                    "status": "failed",
                    "decisions_count": 0,
                    "started_at": "2026-11-27T16:57:00+00:00",
                    "motivo": "sin datos",
                },
            ],
            "skips": {
                "entidad": {"estado_no_enabled": 3},
                "termino": {"sin_clics": 2},
            },
            "quota": {
                "bid": {"fuente": "sin_clave", "cap": None, "used": 2},
            },
            "avisos_campana": [
                "Campana A: se queda sin presupuesto",
                "Campana B: este presupuesto no limita",
            ],
            "avisos_propuesta": {"pendientes": 0, "fallo": None},
            "watermark": "2026-11-27",
            "synced_at": "2026-11-28T16:57:00+00:00",
            "ads_ingest": {
                "fuente": "ads",
                "reportes": [
                    {
                        "profile_id": "perfil-1",
                        "reporte": "campanas",
                        "ultimo_exito": "2026-11-28T16:57:00+00:00",
                        "metric_date": "2026-11-27",
                        "edad_dias": 1,
                        "ultimo_estado": "written",
                    }
                ],
                "incidentes": [],
            },
            "spapi": {
                "pedidos": {
                    "ultima": {
                        "id": 7,
                        "ok": True,
                        "rows_written": 3,
                        "rows_skipped": 0,
                        "skip_reason": None,
                        "finished_at": "2026-11-28T16:57:00+00:00",
                    },
                    "ultima_429": None,
                    "ultimo_lwa": None,
                }
            },
        },
        "amazon_mx": {
            "ultimo_ciclo": {
                "id": 120,
                "status": "done",
                "mode": "shadow",
                "decisions_count": 1,
                "applied_count": 1,
                "started_at": "2026-11-28T16:57:00+00:00",
            },
            "historico_14d": [],
            "skips": {},
            "quota": {},
            "avisos_campana": [],
            "watermark": "2026-11-27",
            "synced_at": "2026-11-28T16:57:00+00:00",
        },
    }
    if sin_ciclo:
        us = datos["amazon_us"]
        us["ultimo_ciclo"] = {}
        us["historico_14d"] = []
        us["avisos_campana"] = []
        us["skips"] = {}
    if solo_aviso_campana:
        us = datos["amazon_us"]
        us["historico_14d"] = [
            {
                "cycle_id": 482,
                "status": "done",
                "decisions_count": 2,
                "started_at": "2026-11-28T16:57:00+00:00",
                "motivo": "cierre normal",
            },
            {
                "cycle_id": 481,
                "status": "done",
                "decisions_count": 1,
                "started_at": "2026-11-27T16:57:00+00:00",
                "motivo": "cierre normal",
            },
        ]
        us["avisos_campana"] = ["Campana A: se queda sin presupuesto"]
    vista = vista_salud(datos, None, plataforma)
    return ui.templates.env.get_template("salud.html").render(pantalla="salud", vista=vista)


def _plataforma_settings(plataforma: str, moneda: str, valor: str, peldano: str) -> dict:
    return {
        "plataforma": plataforma,
        "moneda": moneda,
        "target_vigente": {"valor": valor, "peldano": peldano},
        "target_manual_pct": valor,
        "margen_habilitado": True,
        "fraccion_margen": "0.5",
        "confianza_recorte": "0.8",
        "confianza_subida": "0.7",
        "motor_bid": "niveles_v3",
        "motor_bid_vive": True,
        "caps": {"bid": "10", "pause": "2", "negative": "5", "harvest": "2"},
        "goal": {
            "id": 7,
            "plataforma": plataforma,
            "ad_entity_id": 99,
            "nombre": None,
            "target": valor,
            "moneda": moneda,
            "pisa_a": None,
            "mode": "shadow",
            "enabled": True,
            "floor": "0.1",
            "ceiling": "2.5",
        },
        "meta_alta": 25,
        "modo_temporada": "shadow",
        "recuperacion_modo": "shadow",
        "recuperacion_memoria_dias": 180,
        "campanas_con_meta_propia": 0,
        "temporada": {
            "frase_meta_hoy": "Meta de hoy.",
            "meta_alta_frase": "Meta de temporada alta.",
            "linea": None,
            "razon": "sin margen medido en la ventana",
            "aviso": None,
        },
        "temporada_estado": None,
    }


def _datos_settings() -> dict:
    return {
        "config_version_id": 70,
        "modo_global": "shadow",
        "advertencia_respaldo": (
            "este valor NO gobierna mientras el target por margen este encendido; queda de respaldo"
        ),
        "temporada_form": {
            "guardada": True,
            "fin_anticipado": None,
            "mantener_pausadas": [],
            "meses": ["normal"] * 12,
            "reduccion_baja_pct": 30,
            "dias_preparacion": 21,
            "mult_cortes_baja": 2,
            "aumento_presupuesto_alta_pct": 25,
        },
        "campana_topada": {"pct": 90, "dias": 5},
        "temporada_estado": None,
        "precio_modo_global": "shadow",
        "precio_modo_universo": {"amazon_us/fba": "shadow"},
        "precio_universos": ["amazon_us/fba"],
        "resumen_acos_objetivo": {"amazon_us": "25"},
        "resumen_canales": ["amazon_mx", "amazon_us", "meli"],
        "plataformas": [
            _plataforma_settings("amazon_us", "USD", "25.00", "goal_plataforma"),
            _plataforma_settings("amazon_mx", "MXN", "23.48", "margen_plataforma"),
        ],
        "goals": [],
    }


def _html_settings() -> str:
    return ui.templates.env.get_template("settings.html").render(
        pantalla="settings", datos=_datos_settings()
    )


# ---------------------------------------------------------------------------
# Salud
# ---------------------------------------------------------------------------


def test_salud_usa_selector_plataforma_con_rail_y_hoja():
    html = _html_salud()
    assert 'class="salud-plataformas selector-plataforma-layout"' in html
    assert "data-selector-plataforma" in html
    assert 'class="selector-plataforma-rail"' in html
    assert "data-selector-trigger" in html
    assert "data-selector-hoja" in html
    assert 'href="/salud?plataforma=amazon_us"' in html
    assert 'href="/salud?plataforma=amazon_mx"' in html
    rail = html.split('class="selector-plataforma-rail"', 1)[1].split("</nav>", 1)[0]
    assert rail.count('aria-current="page"') == 1
    hoja = re.search(r"<div[^>]*data-selector-hoja[^>]*>", html)
    assert hoja is not None and "hidden" in hoja.group(0)


def test_salud_jerarquia_v2_y_contratos_de_diagnostico():
    html = _html_salud()
    assert 'class="salud-estado' in html
    assert 'class="salud-checks"' in html
    assert 'class="salud-incidente"' in html
    assert 'class="salud-tabs"' in html
    for marcador in (
        "salud-estado",
        "salud-checks",
        "salud-ciclos-barras",
        "salud-skips",
        "salud-ingesta",
    ):
        assert marcador in html
    assert html.index("salud-estado") < html.index("salud-checks")
    assert html.index("salud-checks") < html.index("salud-ciclos-barras")
    assert "decisiones: 2" in html and "aplicadas: 0" in html
    assert "<h2>Amazon US" in html, "el encabezado de plataforma sigue siendo un h2 plano"
    assert "Ingesta Ads" in html and "SP-API" in html
    assert "chip-dx" in html
    assert "Últimos 14 ciclos" in html
    assert "Cambios permitidos hoy" in html
    assert "— (sin tope)" in html


def test_salud_sin_ciclos_no_dice_operando():
    """Dato faltante: sin ningun ciclo la tarjeta dice «sin ciclos», no
    «Operando» (regla 3: faltante es None/raya, no un estado inventado)."""
    html = _html_salud(sin_ciclo=True)
    assert "Amazon US sin ciclos registrados" in html
    assert "Operando" not in html
    assert "Sin datos" in html


def test_salud_incidente_apunta_a_la_seccion_del_aviso():
    html = _html_salud()
    incidente = re.search(r'<aside class="salud-incidente">.*?</aside>', html, re.DOTALL)
    assert incidente is not None
    assert 'href="#ciclos-amazon_us"' in incidente.group(0)
    campana = _html_salud(solo_aviso_campana=True)
    incidente = re.search(r'<aside class="salud-incidente">.*?</aside>', campana, re.DOTALL)
    assert incidente is not None
    assert 'href="#bloque-avisos-campana-amazon_us"' in incidente.group(0)


def test_salud_detalle_activo_visible_y_el_otro_oculto():
    us = _html_salud()
    assert 'id="detalle-amazon_us" aria-label' in us
    assert 'id="detalle-amazon_mx" hidden aria-label' in us
    mx = _html_salud("amazon_mx")
    assert 'id="detalle-amazon_mx" aria-label' in mx
    assert 'id="detalle-amazon_us" hidden aria-label' in mx


def test_salud_conserva_barras_skips_y_filas_moviles_compactas():
    html = _html_salud()
    assert "salud-ciclos-barras" in html
    assert "salud-skip-barra" in html
    assert 'id="datos-skips-amazon_us"' in html
    assert 'type="application/json"' in html
    assert 'class="fila-compacta"' in html
    css = (RAIZ / "static" / "css" / "salud.css").read_text(encoding="utf-8")
    assert "@media (max-width: 40rem)" in css
    assert "salud-checks" in css
    assert "fila-compacta" in css or "salud-aviso-fila" in css
    assert "overflow-x: hidden" not in css


# ---------------------------------------------------------------------------
# Configuracion
# ---------------------------------------------------------------------------


def test_settings_usa_selector_plataforma_y_una_plataforma_por_vista():
    html = _html_settings()
    assert 'class="subnavegacion"' in html
    assert 'aria-label="Secciones de Configuración"' in html
    assert 'href="/settings/temporadas"' in html
    assert 'href="/settings/goals"' in html
    assert "data-selector-plataforma" in html
    assert 'class="settings-layout selector-plataforma-layout"' in html
    assert 'class="selector-plataforma-rail"' in html
    assert "data-selector-trigger" in html
    assert 'href="#plataforma-amazon_us"' in html
    assert 'href="#plataforma-amazon_mx"' in html
    us = re.search(r'<section[^>]*id="plataforma-amazon_us"[^>]*>', html)
    mx = re.search(r'<section[^>]*id="plataforma-amazon_mx"[^>]*>', html)
    assert us is not None and "hidden" not in us.group(0)
    assert mx is not None and "hidden" in mx.group(0)
    assert 'data-plataforma="amazon_us"' in html
    assert 'data-plataforma="amazon_mx"' in html


def _dentro_de_details(html: str, posicion: int) -> bool:
    antes = html[:posicion]
    return antes.count("<details") > antes.count("</details>")


def test_settings_divulgacion_progresiva_de_token_y_edicion():
    html = _html_settings()
    token = re.search(
        r'<details[^>]*class="[^"]*settings-token[^"]*"[^>]*>(.*?)</details>',
        html,
        re.DOTALL,
    )
    assert token is not None, "el token debe vivir en un details de divulgacion"
    assert "open" not in token.group(0).split(">", 1)[0]
    assert 'id="settings-token"' in token.group(1)
    assert html.count('id="settings-token"') == 1

    configs = list(re.finditer(r"<form[^>]*data-settings-config[^>]*>", html))
    goals = list(re.finditer(r"<form[^>]*data-settings-goal[^>]*>", html))
    assert len(configs) == 2, "una plataforma por vista y su editor bajo details"
    assert len(goals) == 2
    for formulario in configs + goals:
        assert _dentro_de_details(html, formulario.start()), formulario.group(0)
    assert "detalle-progresivo settings-editor" in html
    assert "settings-goal-editor" in html


def test_settings_jerarquia_v2_y_contratos_existentes():
    """Bloque 9: /settings queda enfocado en Plataformas; Temporadas y Goals
    viven en sus rutas propias enlazadas por la subnavegacion."""
    html = _html_settings()
    assert "<h2>Settings</h2>" in html
    assert "Config vigente:" in html
    assert "Meta vigente:" in html
    assert "Meta de la plataforma" in html
    assert "25.00" in html
    assert 'id="seccion-plataformas"' in html
    assert 'id="seccion-temporadas"' not in html
    assert 'id="seccion-goals"' not in html
    assert "data-temporada" not in html
    assert "sin goals de campaña" not in html
    assert html.index('class="subnavegacion"') < html.index(
        'class="settings-layout selector-plataforma-layout"'
    )
    assert 'class="detalle-progresivo ' in html


def test_settings_token_no_se_expone_hasta_abrirlo():
    html = _html_settings()
    detalle = re.search(r'<details[^>]*class="[^"]*settings-token[^"]*"[^>]*>', html)
    assert detalle is not None
    assert "open" not in detalle.group(0)
    assert 'id="settings-token"' in html


def test_settings_disparador_conserva_el_nombre_en_strong():
    """Al cambiar de plataforma, el disparador movil conserva <strong> y el
    detalle; clonar el span del rail lo dejaba sin jerarquia."""
    html = _html_settings()
    trigger = re.search(r"<button[^>]*data-selector-trigger[^>]*>(.*?)</button>", html, re.DOTALL)
    assert trigger is not None
    assert "<strong>" in trigger.group(1)
    assert "Amazon US" in trigger.group(1)
    js = (RAIZ / "static" / "js" / "settings.js").read_text(encoding="utf-8")
    assert 'createElement("strong")' in js
    assert "replaceChildren(fuerte)" in js


# ---------------------------------------------------------------------------
# CSS, CSP y sin inline
# ---------------------------------------------------------------------------


def test_settings_css_nuevo_se_carga_en_su_bloque():
    fuente = (RAIZ / "templates" / "settings.html").read_text(encoding="utf-8")
    assert "{% block estilos %}" in fuente
    assert "/static/css/settings.css?v={{ asset_version }}" in fuente
    assert (RAIZ / "static" / "css" / "settings.css").is_file()


def test_css_responsive_y_tokens_de_tema():
    salud = (RAIZ / "static" / "css" / "salud.css").read_text(encoding="utf-8")
    settings = (RAIZ / "static" / "css" / "settings.css").read_text(encoding="utf-8")
    for css in (salud, settings):
        assert "@media (max-width: 40rem)" in css
        assert "var(--surface)" in css and "var(--line)" in css
        assert "var(--muted)" in css
        assert "overflow-x: hidden" not in css
    assert "grid-template-columns: repeat(3" in settings
    assert ".settings-campos" in settings


def test_settings_css_no_apila_en_columna_checks_ni_radios():
    """La regla de columna se limita a label.form-campo.

    Con un selector amplio como `.settings-campos label` (0,2,2) ganaba a
    `.settings-check`/`.settings-radio` (0,2,1) y apilaba en columna el
    checkbox de Margen/Enabled y los radios de temporada.
    """
    css = (RAIZ / "static" / "css" / "settings.css").read_text(encoding="utf-8")
    assert 'body[data-pantalla="settings"] label.form-campo {' in css
    for amplio in (
        'body[data-pantalla="settings"] .settings-campos label,',
        'body[data-pantalla="settings"] .settings-temporada label,',
        'body[data-pantalla="settings"] .settings-token label {',
    ):
        assert amplio not in css, f"selector de columna demasiado amplio: {amplio}"
    columna = re.search(
        r'body\[data-pantalla="settings"\] label\.form-campo \{(.*?)\}', css, re.DOTALL
    )
    assert columna is not None and "flex-direction: column" in columna.group(1)
    control = re.search(
        r'body\[data-pantalla="settings"\] \.settings-check,\s*'
        r'body\[data-pantalla="settings"\] \.settings-radio \{(.*?)\}',
        css,
        re.DOTALL,
    )
    assert control is not None and "flex-direction: row" in control.group(1)


def test_salud_y_settings_sin_css_ni_js_inline():
    for nombre in ("salud.html", "settings.html"):
        fuente = (RAIZ / "templates" / nombre).read_text(encoding="utf-8")
        assert "<style" not in fuente
        assert "onclick=" not in fuente
        assert "style=" not in fuente
        for etiqueta in re.findall(r"<script\b[^>]*>", fuente):
            assert "src=" in etiqueta or 'type="application/json"' in etiqueta
    js = (RAIZ / "static" / "js" / "settings.js").read_text(encoding="utf-8")
    assert "configurarPlataformas" in js
    assert "settings-token" in js
