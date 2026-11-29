from __future__ import annotations

import re
from pathlib import Path

from fastapi.testclient import TestClient

from app import ui
from app.api import _conexion_lectura
from app.api_dashboard import PageWindow
from app.formato import dinero, fecha_hora
from app.main import app

_RAIZ = Path(ui.__file__).resolve().parent


def _base(pantalla: str) -> str:
    return ui.templates.env.get_template("base.html").render(pantalla=pantalla)


def _html_sin_db(monkeypatch, ruta: str, **parches) -> str:
    for nombre, fake in parches.items():
        monkeypatch.setattr(ui.dash, nombre, fake)
    app.dependency_overrides[_conexion_lectura] = lambda: None
    try:
        resp = TestClient(app).get(ruta)
    finally:
        app.dependency_overrides.pop(_conexion_lectura, None)
    assert resp.status_code == 200
    return resp.text


def _contrato_vacio(conn, periodo=30, desde=None, hasta=None, canal=None):
    return {
        "desde": "2026-07-02",
        "hasta": "2026-07-31",
        "dias": 30,
        "periodo": 30,
        "recortado": False,
        "hasta_solicitado": "2026-07-31",
        "canales": {},
        "totales_por_moneda": [],
    }


def test_ui_html_default_dia_y_boton_tema(monkeypatch):
    html = _html_sin_db(monkeypatch, "/", resumen_ads=_contrato_vacio)
    assert 'data-tema="dia"' in html
    assert 'id="btn-tema"' in html
    assert 'src="/static/js/tema.js?v=' in html
    assert "onclick=" not in html
    assert "<style" not in html
    assert "http://" not in html and "https://" not in html


def test_tema_js_persiste_y_invalido_es_dia():
    fuente = (_RAIZ / "static" / "js" / "tema.js").read_text(encoding="utf-8")
    assert "localStorage" in fuente
    assert "orbit-tema" in fuente
    assert 'TEMA_DIA = "dia"' in fuente
    assert 'TEMA_NOCHE = "noche"' in fuente
    assert "temaValido" in fuente
    assert 'params.get("tema")' in fuente
    assert "valor === TEMA_NOCHE ? TEMA_NOCHE : TEMA_DIA" in fuente


def test_css_tokens_noche_y_celdas_envuelven():
    css = (_RAIZ / "static" / "css" / "dashboard.css").read_text(encoding="utf-8")
    assert 'data-tema="noche"' in css
    assert "overflow-wrap" in css
    assert "--color-borde" in css
    assert "--color-acento: #a8afff" in css
    tokens = (
        "--color-texto",
        "--color-mutado",
        "--color-borde",
        "--color-acento",
        "--color-ok",
        "--color-alerta",
    )
    dia, noche = css.split('data-tema="noche"', 1)
    for token in tokens:
        assert token in dia
        assert token in noche
    assert "overflow-x: hidden" not in css
    assert not re.search(r"th,\s*td\s*\{[^}]*white-space:\s*nowrap", css)
    assert "white-space: nowrap" not in css
    tarjeta = re.search(r"\.tarjeta\s*\{[^}]+\}", css)
    assert tarjeta is not None
    assert "overflow-x: auto" not in tarjeta.group(0)
    assert "overflow-x: visible" in tarjeta.group(0)


def test_css_a2_define_tokens_y_componentes_compartidos():
    css = (_RAIZ / "static" / "css" / "dashboard.css").read_text(encoding="utf-8")
    assert "--o-bg: #f6f6fb" in css
    assert "--o-ac: #635bff" in css
    assert "--o-ac2: #635bff" in css
    assert "--o-radio: 10px" in css
    assert "--o-sombra: 0 1px 2px rgba(26, 27, 37, .06)" in css
    assert ".accion-primaria" in css
    assert ".grupo-metricas" in css
    assert ".superficie" in css
    assert ".seccion-encabezado" in css
    dia, noche = css.split('html[data-tema="noche"]', 1)
    assert "--o-bg: #f6f6fb" in dia
    assert "--o-bg: #0f0f16" in noche
    assert "--o-card: #191923" in noche
    assert "--o-ac: #a8afff" in noche


def test_css_a2_aplica_radio_sombra_y_objetivos_moviles():
    css = (_RAIZ / "static" / "css" / "dashboard.css").read_text(encoding="utf-8")
    for clase in ("tarjeta", "kpi", "grafica"):
        bloque = re.search(rf"\.{clase}\s*\{{([^}}]+)\}}", css)
        assert bloque is not None
        assert "border-radius: var(--o-radio)" in bloque.group(1)
        assert "box-shadow: var(--o-sombra)" in bloque.group(1)

    bloques_moviles = re.findall(
        r"@media\s*\(\s*max-width:\s*40rem\s*\)\s*\{(?:[^{}]|\{[^{}]*\})*\}",
        css,
    )
    assert any(
        all(
            selector in bloque
            for selector in (
                ".accion-primaria",
                ".seg-btn",
                ".nav-mas-toggle",
                "#btn-tema",
                "#nav-toggle",
                "min-height: 44px",
            )
        )
        for bloque in bloques_moviles
    )


def _luminancia(color: str) -> float:
    canales = [int(color[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    lineales = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in canales]
    return sum(v * peso for v, peso in zip(lineales, (0.2126, 0.7152, 0.0722), strict=True))


def _contraste(primero: str, segundo: str) -> float:
    claro, oscuro = sorted((_luminancia(primero), _luminancia(segundo)), reverse=True)
    return (claro + 0.05) / (oscuro + 0.05)


def _token(bloque: str, nombre: str) -> str:
    encontrado = re.search(
        rf"{re.escape(nombre)}:\s*#([0-9a-fA-F]{{6}}|[0-9a-fA-F]{{3}})\b", bloque
    )
    assert encontrado is not None
    color = encontrado.group(1)
    return "#" + "".join(caracter * 2 for caracter in color) if len(color) == 3 else "#" + color


def test_accion_primaria_conserva_color_de_acento_en_normal_y_hover():
    css = (_RAIZ / "static" / "css" / "dashboard.css").read_text(encoding="utf-8")
    normal = re.search(r"(?m)^\.accion-primaria\s*\{([^}]+)\}", css)
    hover = re.search(r"(?m)^\.accion-primaria:hover\s*\{([^}]+)\}", css)
    assert normal is not None and "color: var(--o-on-ac)" in normal.group(1)
    assert hover is not None and "color: var(--o-on-ac)" in hover.group(1)


def test_subnavegacion_movil_es_select_de_al_menos_44_y_sin_scroll_horizontal():
    css = (_RAIZ / "static" / "css" / "dashboard.css").read_text(encoding="utf-8")
    bloques = re.findall(
        r"@media\s*\(\s*max-width:\s*40rem\s*\)\s*\{(?:[^{}]|\{[^{}]*\})*\}",
        css,
    )
    select = [
        regla.group(1)
        for bloque in bloques
        if (regla := re.search(r"\.subnavegacion-select\s*\{([^}]+)\}", bloque))
    ]
    assert any("display: block" in regla and "min-height: 44px" in regla for regla in select), (
        "el select nativo movil debe medir al menos 44 px"
    )
    ir = [
        regla.group(1)
        for bloque in bloques
        if (regla := re.search(r"\.subnavegacion-ir\s*\{([^}]+)\}", bloque))
    ]
    assert any("min-height: 44px" in regla for regla in ir), (
        "el boton Ir que confirma la seccion movil debe medir al menos 44 px"
    )
    subnav = [
        regla.group(1)
        for bloque in bloques
        if (regla := re.search(r"(?m)\.subnavegacion\s*\{([^}]+)\}", bloque))
    ]
    assert any("overflow: visible" in regla for regla in subnav), (
        "en movil la subnavegacion no debe tener scroll horizontal"
    )
    enlaces = [
        regla.group(1)
        for bloque in bloques
        if (regla := re.search(r"\.subnavegacion a\s*\{([^}]+)\}", bloque))
    ]
    assert any("display: none" in regla for regla in enlaces), (
        "las pestanas con scroll se ocultan en movil"
    )


def test_menu_mas_cabe_en_pantallas_bajas_y_hace_scroll():
    css = (_RAIZ / "static" / "css" / "dashboard.css").read_text(encoding="utf-8")
    bloques = re.findall(
        r"@media\s*\(\s*max-width:\s*40rem\s*\)\s*\{(?:[^{}]|\{[^{}]*\})*\}",
        css,
    )
    menu = [
        regla.group(1)
        for bloque in bloques
        if (regla := re.search(r"\.nav-mas:not\(\[hidden\]\)\s*\{([^}]+)\}", bloque))
    ]
    assert any(
        "max-height: calc(100dvh" in regla and "overflow-y: auto" in regla for regla in menu
    ), "el menu Mas debe limitar su altura y hacer scroll en pantallas bajas"


def test_subtitulo_ink3_alcanza_aa_sobre_superficie_en_ambos_temas():
    css = (_RAIZ / "static" / "css" / "dashboard.css").read_text(encoding="utf-8")
    dia = re.search(r':root, html\[data-tema="dia"\]\s*\{([^}]+)\}', css)
    noche = re.search(r'html\[data-tema="noche"\]\s*\{([^}]+)\}', css)
    subtitulo = re.search(r"\.pagina-header p\s*\{([^}]+)\}", css)
    assert dia is not None and noche is not None and subtitulo is not None
    assert "color: var(--o-ink3)" in subtitulo.group(1)
    for tema in (dia.group(1), noche.group(1)):
        for fondo in ("--o-card", "--o-bg", "--o-bg2"):
            assert _contraste(_token(tema, "--o-ink3"), _token(tema, fondo)) >= 4.5


def test_h1_escala_del_mockup_en_escritorio_y_movil():
    css = (_RAIZ / "static" / "css" / "dashboard.css").read_text(encoding="utf-8")
    escritorio = re.search(r"(?m)^h1\s*\{([^}]+)\}", css)
    assert escritorio is not None and "font-size: 27px" in escritorio.group(1)
    bloques = re.findall(
        r"@media\s*\(\s*max-width:\s*40rem\s*\)\s*\{(?:[^{}]|\{[^{}]*\})*\}",
        css,
    )
    moviles = [re.search(r"(?m)^\s*h1\s*\{([^}]+)\}", bloque) for bloque in bloques]
    assert any(regla and "font-size: 25px" in regla.group(1) for regla in moviles)


def test_estilos_action_compartidos_no_dependen_de_resumen():
    dashboard = (_RAIZ / "static" / "css" / "dashboard.css").read_text(encoding="utf-8")
    resumen = (_RAIZ / "static" / "css" / "resumen.css").read_text(encoding="utf-8")
    for clase in (
        "action-row",
        "action-rank",
        "action-body",
        "action-title",
        "action-desc",
        "action-caveat",
        "action-links",
        "action-link",
    ):
        assert f".{clase}" in dashboard
    assert ".action-" not in resumen


def test_dinero_presentacion_sin_inventar():
    assert dinero("26.0000") == "26.00"
    assert dinero(None) == "—"
    assert dinero("x") == "x"


def test_fecha_hora_sin_microsegundos_en_hora_de_mexico():
    assert fecha_hora("2026-09-04 01:40:19.865606+00:00") == "3 sep, 19:40"
    assert fecha_hora(None) == "—"


def test_campanas_a2_tiene_una_accion_principal_y_conserva_filtros(monkeypatch):
    html = _html_sin_db(
        monkeypatch, "/campanas", campanas=lambda conn, platform=None: {"items": []}
    )
    assert html.count('href="/campanas/nuevas"') == 1
    assert "campanas-lista" in html
    assert 'class="buscador-campanas"' in html
    assert 'class="filtros"' in html
    assert 'class="filtros-campanas"' in html
    assert "Meta de ACoS" in html


def test_campanas_html_dinero_a_2_decimales_clicks_enteros(monkeypatch):
    item = {
        "ad_entity_id": 1,
        "nombre": "Alfa US",
        "status": "ENABLED",
        "plataforma": "amazon_us",
        "moneda": "USD",
        "metricas_30d": {
            "cost": "9.0000",
            "ad_revenue": "40.0000",
            "clicks": 0,
            "acos": "22.50",
            "sin_ventas": False,
            "inmaduro": True,
        },
        "target_efectivo": {"valor": "25.00", "peldano": "goal_plataforma"},
        "goal": None,
    }
    html = _html_sin_db(
        monkeypatch, "/campanas", campanas=lambda conn, platform=None: {"items": [item]}
    )
    assert "9.00" in html and "40.00" in html
    assert "9.0000" not in html and "40.0000" not in html
    assert 'class="num">0<' in html.replace("</td>", "<")
    assert ">Goal</th>" not in html
    assert "Sin regla de puja configurada" in html


def test_paginas_siguen_200_con_data_pantalla(monkeypatch):
    html_campanas = _html_sin_db(
        monkeypatch, "/campanas", campanas=lambda conn, platform=None: {"items": []}
    )
    assert 'data-pantalla="campanas"' in html_campanas
    html_decisiones = _html_sin_db(
        monkeypatch,
        "/decisiones",
        decisiones_pagina=lambda conn, page=1, page_size=50, tipo="todas", q=None: (
            [],
            PageWindow.desde_total(total=0, page=page, page_size=page_size),
        ),
        decisiones_conteos=lambda conn, q=None: {
            "todas": 0,
            "pausa": 0,
            "puja_sube": 0,
            "puja_baja": 0,
            "negativo": 0,
            "captura": 0,
        },
    )
    assert 'data-pantalla="decisiones"' in html_decisiones
    html_contrib = _html_sin_db(
        monkeypatch,
        "/contribucion",
        contribucion_campanas=lambda conn: {
            "plataformas": {
                "amazon_mx": {"ventana": None, "filas": []},
                "amazon_us": {"ventana": None, "filas": []},
            }
        },
    )
    assert 'data-pantalla="contribucion"' in html_contrib
    assert 'data-tema="dia"' in html_campanas
    assert 'id="btn-tema"' in html_decisiones


def test_css_campanas_plataforma_unica_y_filas_compactas():
    """El rediseno de Campanas cambia el carrusel de tarjetas por el selector
    de una plataforma por vista; la fila decide por el ancho de la propia
    lista (contenedor) para que la identidad conserve espacio legible, y baja
    a nombre + cifra con contexto en una segunda linea."""
    dashboard = (_RAIZ / "static" / "css" / "dashboard.css").read_text(encoding="utf-8")
    campanas = (_RAIZ / "static" / "css" / "campanas.css").read_text(encoding="utf-8")
    assert 'body[data-pantalla="campanas"] table,' not in dashboard
    assert 'body[data-pantalla="campanas"] thead' not in dashboard
    assert "font-family: ui-monospace" not in campanas
    assert "font-variant-numeric: tabular-nums" in campanas
    # El selector compartido pone el rail en escritorio y la hoja en movil.
    assert ".selector-plataforma-layout" in dashboard
    assert ".selector-plataforma-rail" in dashboard
    assert ".selector-plataforma-hoja" in dashboard

    # La lista es contenedor y la fila compacta entra por su ancho, no por la
    # ventana: a 1024 px la cuadricula dejaba la identidad en cero.
    assert "container-type: inline-size" in campanas
    assert "container-name: lista-campanas" in campanas
    bloques = re.findall(
        r"@container\s+lista-campanas\s*\(max-width:\s*700px\)\s*"
        r"\{(?:[^{}]|\{[^{}]*\})*\}",
        campanas,
    )
    assert bloques, "falta la consulta de contenedor de la lista"
    bloque = bloques[0]
    assert ".fila-campana .fila-cifra" in bloque
    assert "display: none" in bloque
    assert ".fila-compacta-movil" in bloque
    assert "display: block" in bloque

    # Una plataforma por vista: no hay carrusel horizontal de tarjetas.
    assert "scroll-snap-type: x mandatory" not in campanas
    assert "flex: 0 0 86%" not in campanas


def test_numero_miles_y_none():
    from app.formato import numero

    assert numero("1735") == "1,735"
    assert numero(1127) == "1,127"
    assert numero(None) == "—"
    assert numero("xyz") == "xyz"


def test_css_tokens_canonicos_del_mockup_en_dia_y_noche():
    """La paleta aprobada entra como tokens canonicos en ambos temas y los
    nombres viejos (--o-*, --color-*) siguen disponibles como alias."""
    css = (_RAIZ / "static" / "css" / "dashboard.css").read_text(encoding="utf-8")
    dia = re.search(r':root, html\[data-tema="dia"\]\s*\{([^}]+)\}', css)
    noche = re.search(r'html\[data-tema="noche"\]\s*\{([^}]+)\}', css)
    assert dia is not None and noche is not None

    valores_dia = {
        "--canvas": "#f5f6f8",
        "--ink": "#20232d",
        "--muted": "#535b68",
        "--line": "#e5e7ec",
        "--accent": "#5b5bd6",
        "--accent-soft": "#ededff",
        "--good": "#18794e",
        "--warn": "#a15c00",
        "--bad": "#b42335",
    }
    for token, valor in valores_dia.items():
        assert f"{token}: {valor}" in dia.group(1), token
    assert "--surface: #fff" in dia.group(1)
    assert "--shadow: 0 1px 2px rgba(24, 28, 38, .04)" in dia.group(1)
    for token in (*valores_dia, "--surface", "--shadow"):
        assert token in noche.group(1), f"falta {token} en noche"

    # Alias legacy intactos para las pantallas que aun no migran.
    assert "--o-bg: #f6f6fb" in dia.group(1)
    assert "--o-ac: #635bff" in dia.group(1)
    assert "--color-texto" in dia.group(1) and "--color-borde" in noche.group(1)


def test_tokens_canonicos_sostienen_contraste_aa_en_ambos_temas():
    css = (_RAIZ / "static" / "css" / "dashboard.css").read_text(encoding="utf-8")
    dia = re.search(r':root, html\[data-tema="dia"\]\s*\{([^}]+)\}', css)
    noche = re.search(r'html\[data-tema="noche"\]\s*\{([^}]+)\}', css)
    assert dia is not None and noche is not None
    pares = (
        ("--ink", "--canvas", 7.0),
        ("--muted", "--surface", 4.5),
        ("--accent", "--accent-soft", 4.5),
        ("--good", "--good-soft", 4.5),
        ("--warn", "--warn-soft", 4.5),
        ("--bad", "--bad-soft", 4.5),
    )
    for bloque, tema in ((dia.group(1), "dia"), (noche.group(1), "noche")):
        for frente, fondo, minimo in pares:
            assert _contraste(_token(bloque, frente), _token(bloque, fondo)) >= minimo, (
                f"{tema}: {frente} sobre {fondo}"
            )


def test_css_selector_plataforma_rail_190_y_hoja_inferior_tactil():
    """Una plataforma por vista: rail de 190 px en escritorio y hoja inferior
    movil con opciones de al menos 48 px."""
    css = (_RAIZ / "static" / "css" / "dashboard.css").read_text(encoding="utf-8")
    layout = re.search(r"\.selector-plataforma-layout\s*\{([^}]+)\}", css)
    assert layout is not None and "190px" in layout.group(1)
    rail = re.search(r"\.selector-plataforma-rail\s*\{([^}]+)\}", css)
    assert rail is not None
    opcion_rail = re.search(r"\.selector-plataforma-rail a\s*\{([^}]+)\}", css)
    assert opcion_rail is not None and "min-height: 50px" in opcion_rail.group(1)
    hoja = re.search(r"\.selector-plataforma-hoja\s*\{([^}]+)\}", css)
    assert hoja is not None
    assert "position: fixed" in hoja.group(1)
    assert "bottom:" in hoja.group(1)
    opcion_hoja = re.search(r"\.selector-plataforma-hoja a\s*\{([^}]+)\}", css)
    assert opcion_hoja is not None and "min-height: 48px" in opcion_hoja.group(1)

    bloques = re.findall(
        r"@media\s*\(\s*max-width:\s*40rem\s*\)\s*\{(?:[^{}]|\{[^{}]*\})*\}",
        css,
    )
    reglas_rail = [
        regla.group(1)
        for bloque in bloques
        if (regla := re.search(r"\.selector-plataforma-rail\s*\{([^}]+)\}", bloque))
    ]
    assert any("display: none" in regla for regla in reglas_rail)
    reglas_picker = [
        regla.group(1)
        for bloque in bloques
        if (regla := re.search(r"\.selector-plataforma-picker\s*\{([^}]+)\}", bloque))
    ]
    assert any("display: block" in regla for regla in reglas_picker)


def test_css_filas_compactas_chips_de_diagnostico_y_divulgacion():
    """Componentes compartidos para los bloques 2..9: fila movil compacta,
    color semantico solo en chips y paneles que aparecen al invocarlos."""
    css = (_RAIZ / "static" / "css" / "dashboard.css").read_text(encoding="utf-8")
    for clase in (
        ".fila-compacta",
        ".fila-compacta-linea",
        ".fila-compacta-entidad",
        ".fila-compacta-importe",
        ".fila-compacta-contexto",
        ".chip-dx",
        ".chip-dx-ok",
        ".chip-dx-aviso",
        ".chip-dx-alerta",
        ".chip-dx-info",
        ".panel-edicion",
        ".form-campo",
        ".form-acciones",
        ".confirmacion",
        ".detalle-progresivo",
    ):
        assert clase in css, clase
    bloques = re.findall(
        r"@media\s*\(\s*max-width:\s*40rem\s*\)\s*\{(?:[^{}]|\{[^{}]*\})*\}",
        css,
    )
    assert any(".fila-compacta" in bloque for bloque in bloques), (
        "la fila compacta debe tener su ajuste movil"
    )
    # El color semantico vive en chips de diagnostico, no en importes.
    assert ".chip-dx-ok" in css and "var(--good)" in css
    assert ".fila-compacta-importe" in css


def test_shell_renderizado_no_emite_css_ni_js_inline_por_csp():
    html = _base("cortes")
    assert "<style" not in html
    assert 'style="' not in html
    assert "onclick=" not in html
    for etiqueta in re.findall(r"<script\b[^>]*>", html):
        if "src=" in etiqueta:
            continue
        assert 'type="application/json"' in etiqueta, etiqueta
