"""Regresiones del rediseno visual de Resumen (Bloque 2).

Cada prueba describe una decision visible del mockup aprobado: tira de KPIs
separada de la tarjeta de la grafica, seleccion de cifra por canal, titulo y
nota de huecos en la grafica, orden de columnas de canales y jerarquia movil.
"""

import re

from test_ui_resumen_a2 import _ctx_con_canales, _ctx_una_serie_sin_venta

from app import ui

CIFRAS = ("ad_revenue", "cost", "acos", "roas", "clicks", "orders")


def _render(contexto: dict | None = None) -> str:
    contexto = contexto or _ctx_con_canales()
    return ui.templates.env.get_template("resumen.html").render(**contexto)


def _css() -> str:
    return (ui._TEMPLATES_DIR.parent / "static" / "css" / "resumen.css").read_text(encoding="utf-8")


def _js() -> str:
    return (ui._TEMPLATES_DIR.parent / "static" / "js" / "dashboard.js").read_text(encoding="utf-8")


def _bloque_media(css: str, cabecera: str) -> str:
    inicio = css.index(cabecera)
    profundidad = 0
    for indice in range(inicio, len(css)):
        if css[indice] == "{":
            profundidad += 1
        elif css[indice] == "}":
            profundidad -= 1
            if profundidad == 0:
                return css[inicio : indice + 1]
    raise AssertionError(f"No se cerro el bloque {cabecera}")


def test_la_tira_de_kpis_vive_fuera_de_la_tarjeta_de_la_grafica():
    html = _render()
    assert 'class="resumen-kpis"' in html
    assert (
        html.index('class="resumen-kpis"')
        < html.index('class="cifras-tiles')
        < html.index('class="chart-card"')
    )


def test_cada_canal_tiene_su_tira_de_kpis_ligada_a_su_pestana():
    contexto = _ctx_con_canales()
    html = _render(contexto)
    canales = list(contexto["contrato"]["canales"])
    assert html.count("data-panel-kpi=") == len(canales)
    for canal in canales:
        assert f'data-panel-kpi="{canal}"' in html
    for clave in CIFRAS:
        assert html.count(f'data-cifra="{clave}"') == len(canales)
    for canal in canales:
        assert f'data-cifra-canal="{canal}"' in html
    primera = re.search(r'data-panel-kpi="([^"]+)"', html)
    assert primera is not None and primera.group(1) == canales[0]


def test_la_grafica_tiene_titulo_subtitulo_y_nota_de_huecos():
    html = _render()
    assert "data-titulo-grafica" in html
    assert "data-subtitulo-grafica" in html
    assert "los huecos nunca se convierten en cero" in html
    assert "actualizarTituloGrafica" in _js()


def test_la_tabla_de_canales_ordena_ventas_y_gasto_antes_del_acos():
    html = _render()
    tabla = re.search(r'<table class="tabla-canales">.*?</thead>', html, re.S)
    assert tabla is not None
    columnas = [
        re.sub(r"<[^>]+>", "", celda).strip()
        for celda in re.findall(r"<th[^>]*>(.*?)</th>", tabla.group(0), re.S)
    ]
    assert columnas[:7] == [
        "Canal",
        "Estado",
        "Ventas",
        "Gasto",
        "ACoS",
        "Meta ACoS",
        "ROAS",
    ]


def test_que_revisar_con_conteo_sin_perder_el_bloque_de_pendientes():
    html = _render()
    bloque = re.search(
        r'<section class="resumen-pendientes superficie".*?</section>',
        html,
        re.S,
    )
    assert bloque is not None
    assert "Pendientes de revisión" in bloque.group(0)
    assert "Qué revisar" in bloque.group(0)
    assert 'class="pendientes-count"' in bloque.group(0)


def test_tira_de_kpis_reserva_ancho_y_hace_scroll_antes_de_superponer():
    """En escritorio las seis columnas no pueden encogerse por debajo del
    importe: reservan 160 px y la tira se desplaza si no cabe."""
    contexto = _ctx_con_canales()
    for canal in contexto["contrato"]["canales"].values():
        canal["totals"].update({"ad_revenue": "1234567.8900", "cost": "123456.7800"})
        canal["comparison"]["totals"].update({"ad_revenue": "1234567.8900", "cost": "123456.7800"})
    html = _render(contexto)
    assert "$1,234,567.89" in html
    assert 'class="cifra-tile-val larga">$1,234,567.89' in html

    css = _css()
    tira = re.search(r"\.cifras-tiles\s*\{([^}]+)\}", css)
    assert tira is not None
    assert "repeat(6, minmax(160px, 1fr))" in tira.group(1)
    assert "overflow-x: auto" in tira.group(1)
    larga = re.search(r"\.cifra-tile-val\.larga\s*\{([^}]+)\}", css)
    assert larga is not None and "font-size: 18px" in larga.group(1)
    movil = _bloque_media(css, "@media (max-width: 40rem)")
    assert ".cifra-tile-val.larga { font-size: 15px; }" in movil


def test_pendientes_con_dos_enlaces_dejan_ancho_para_la_evidencia():
    """Amazon MX/US traen dos enlaces; en la tarjeta lateral deben bajar a su
    propia fila para no dejar la columna de la evidencia en cero."""
    contexto = _ctx_una_serie_sin_venta(3, "10.0000")
    html = _render(contexto)
    bloque = re.search(
        r'<section class="resumen-pendientes superficie".*?</section>',
        html,
        re.S,
    )
    assert bloque is not None
    assert bloque.group(0).count('class="action-link"') == 2
    assert 'class="action-row pendientes-fila"' in bloque.group(0)
    assert 'class="action-links pendientes-enlaces"' in bloque.group(0)
    assert "Ver gasto sin venta" in bloque.group(0)
    assert "Búsquedas que gastan sin vender" in bloque.group(0)

    escritorio = _bloque_media(_css(), "@media (min-width: 40.0625rem)")
    fila = re.search(r"\.resumen-pendientes \.pendientes-fila\s*\{([^}]+)\}", escritorio)
    enlaces = re.search(r"\.resumen-pendientes \.pendientes-enlaces\s*\{([^}]+)\}", escritorio)
    assert fila is not None and "grid-template-columns: 28px minmax(0, 1fr)" in fila.group(1)
    assert enlaces is not None
    assert "grid-column: 2" in enlaces.group(1)
    assert "grid-row: 2" in enlaces.group(1)


def test_movil_prioriza_pendientes_y_conserva_el_orden_de_escritorio():
    css = _css()
    assert "grid-template-columns: minmax(0, 2fr) minmax(280px, .85fr)" in css
    movil = _bloque_media(css, "@media (max-width: 40rem)")
    assert ".resumen-alto .resumen-pendientes { order: -1; }" in movil
    assert ".resumen-alto .resumen-tendencia { order: 1; }" in movil
    # El padding de 14 px se come con el snap si no se declara: la primera
    # tarjeta KPI quedaba pegada al borde izquierdo (left 0) a 390 px.
    assert "scroll-padding-inline: 14px" in movil
    # Sin stretch, la grafica conserva el ancho intrinseco del canvas y se
    # sale del documento a 390 px aunque el body lo recorte.
    assert "align-items: stretch" in movil
    assert ".chart-panel .lienzo canvas { max-width: 100%; }" in css
    hondo = _bloque_media(css, "@media (max-width: 390px)")
    assert 'body[data-pantalla="resumen"] .tabla-scroll' in hondo
    assert "overflow-x: auto" in hondo
