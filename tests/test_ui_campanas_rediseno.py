"""Regresiones del rediseno de Campanas (bloque 3).

Cubren lo que el rediseno anade sobre la base del bloque 1:

- selector compartido de una plataforma por vista (rail y hoja inferior);
- una sola tarjeta de plataforma visible por vista, escalable a N canales;
- filas moviles compactas de dos lineas, sin columnas heredadas;
- diagnostico semantico en etiquetas, no en los importes;
- cero JavaScript y CSS inline (CSP `default-src 'self'`);
- filtros, busqueda, orden, vistas rapidas y accion «Crear campanas» intactos.

Todos los renders pasan por la ruta real `/campanas` con el endpoint fakeado:
se prueba la vista, no el SQL.
"""

from __future__ import annotations

import re
from pathlib import Path

from fastapi.testclient import TestClient

from app import ui
from app.api import _conexion_lectura
from app.main import app

_CSS = Path(__file__).resolve().parents[1] / "app" / "static" / "css" / "campanas.css"


def _item(
    nombre: str,
    *,
    plataforma: str = "amazon_us",
    status: str | None = "ENABLED",
    clicks: int | None = 8,
    cost: str | None = "10.0000",
    revenue: str | None = "40.0000",
    acos: str | None = "25.00",
    sin_ventas: bool = False,
    target: str | None = "25.00",
) -> dict:
    """Fila con el shape de `_fila_campana` (api_dashboard)."""
    return {
        "ad_entity_id": abs(hash(nombre)) % 10000,
        "nombre": nombre,
        "status": status,
        "plataforma": plataforma,
        "moneda": "USD" if plataforma == "amazon_us" else "MXN",
        "metricas_30d": {
            "cost": cost,
            "ad_revenue": revenue,
            "clicks": clicks,
            "acos": acos,
            "sin_ventas": sin_ventas,
            "inmaduro": True,
        },
        "target_efectivo": None
        if target is None
        else {"valor": target, "peldano": "goal_plataforma"},
        "goal": None,
    }


def _render(monkeypatch, items: list[dict], **params) -> str:
    def _campanas(conn, platform=None):
        if platform is None:
            return {"items": items}
        return {"items": [i for i in items if i["plataforma"] == platform]}

    monkeypatch.setattr(ui.dash, "campanas", _campanas)
    app.dependency_overrides[_conexion_lectura] = lambda: None
    try:
        respuesta = TestClient(app).get("/campanas", params=params)
    finally:
        app.dependency_overrides.pop(_conexion_lectura, None)
    assert respuesta.status_code == 200, respuesta.text
    return respuesta.text


def _rail(html: str) -> str:
    return html.split('class="selector-plataforma-rail"', 1)[1].split("</nav>", 1)[0]


def _tarjetas(html: str) -> list[str]:
    return re.findall(r'<article class="tarjeta-plataforma"[^>]*data-tarjeta="([^"]+)"', html)


def test_campanas_usa_el_selector_compartido_con_rail_y_hoja(monkeypatch):
    """La pantalla adopta el parcial del bloque 1: layout, rail, disparador y
    hoja inferior, con una sola plataforma marcada como actual."""
    html = _render(monkeypatch, [_item("Alfa US")])

    assert 'class="selector-plataforma-layout"' in html
    assert "data-selector-plataforma" in html
    assert 'class="selector-plataforma-rail"' in html
    assert "data-selector-trigger" in html
    assert "data-selector-hoja" in html
    rail = _rail(html)
    assert rail.count('aria-current="page"') == 1
    assert "plataforma=amazon_mx" in rail
    assert "plataforma=amazon_us" in rail
    assert "plataforma=meli" in rail


def test_campanas_muestra_una_sola_plataforma_por_vista(monkeypatch):
    """Con campanas en MX y US solo se pinta la tarjeta de una plataforma; la
    lista conserva todas las filas y el rail permite acotarla."""
    items = [
        _item("Alfa MX", plataforma="amazon_mx"),
        _item("Beta US"),
    ]
    html = _render(monkeypatch, items)

    assert _tarjetas(html) == ["amazon_mx"], "una tarjeta por vista"
    assert "Alfa MX" in html
    assert "Beta US" in html, "la lista conserva los datos de todas las plataformas"
    assert "Amazon US" in _rail(html), "el rail ofrece las demas plataformas"

    us = _render(monkeypatch, items, plataforma="amazon_us")
    assert _tarjetas(us) == ["amazon_us"]
    assert "Beta US" in us
    assert "Alfa MX" not in us


def test_campanas_selector_escala_a_cualquier_numero_de_plataformas(monkeypatch):
    """Las opciones del rail salen de los datos de la vista, no de una lista
    fija de dos o tres canales."""
    original = ui.vista_tabla_campanas

    def _vista(*args, **kwargs):
        vista = original(*args, **kwargs)
        vista["plataformas"] = (
            "amazon_mx",
            "amazon_us",
            "meli",
            "google_ads",
            "shopify",
        )
        return vista

    monkeypatch.setattr(ui, "vista_tabla_campanas", _vista)
    html = _render(monkeypatch, [_item("Alfa US")])

    rail = _rail(html)
    for clave in ("amazon_mx", "amazon_us", "meli", "google_ads", "shopify"):
        assert f"plataforma={clave}" in rail
    assert "Google ads" in rail
    assert "Shopify" in rail


def test_campanas_filas_moviles_compactas_de_dos_lineas(monkeypatch):
    """Cada fila trae el bloque compacto compartido: entidad e importe clave
    en la primera linea y contexto mas diagnostico en la segunda."""
    items = [
        _item("Sobre US", cost="30.0000", revenue="100.0000", acos="30.00"),
        _item(
            "Gasto US",
            cost="12.0000",
            revenue="0.0000",
            acos=None,
            sin_ventas=True,
        ),
    ]
    html = _render(monkeypatch, items)

    assert html.count('class="fila-compacta-linea"') == 2
    assert html.count('class="fila-compacta-entidad"') == 2
    assert len(re.findall(r'class="fila-compacta-importe', html)) == 2
    assert html.count('class="fila-compacta-contexto"') == 2
    assert "Amazon US · Gasto $30.00 · Ventas $100.00" in html
    assert "sin ventas" in html

    css = _CSS.read_text(encoding="utf-8")
    # La lista decide por su ancho (tableta incluida), no solo por la ventana.
    compacta = css.split("@container lista-campanas (max-width: 700px)", 1)[1]
    assert re.search(r"\.fila-campana \.fila-cifra\s*\{[^}]*display:\s*none", compacta)
    assert re.search(r"\.fila-compacta-movil\s*\{[^}]*display:\s*block", compacta)

    # Sin actividad: el importe clave es el gasto 0 (dato), no un hueco.
    inactiva = _item("Inactiva US", cost="0.0000", revenue="0.0000", acos=None)
    html_inactiva = _render(monkeypatch, [inactiva])
    assert '<span class="fila-compacta-importe num">$0.00</span>' in html_inactiva


def test_campanas_diagnostico_en_etiquetas_y_no_en_los_importes(monkeypatch):
    """El color semantico vive en chips de diagnostico; los importes quedan
    neutros para no colorearlos indiscriminadamente."""
    items = [
        _item("Sobre US", cost="30.0000", revenue="100.0000", acos="30.00"),
        _item("Gasto US", cost="12.0000", revenue="0.0000", acos=None, sin_ventas=True),
        _item("Sin meta US", target=None, cost="5.0000", revenue="20.0000", acos="25.00"),
    ]
    html = _render(monkeypatch, items)

    assert "chip-dx-aviso" in html
    assert "chip-dx-alerta" in html
    assert "+5.00 puntos sobre la meta" in html
    assert "sin ventas" in html
    assert "acos-sobre" not in html
    assert "acos-gasto" not in html
    assert "acos-en" not in html


def test_campanas_detalle_tablet_conserva_clics_meta_y_estado(monkeypatch):
    """En tableta la fila compacta no tiene otra via: un detalle propio
    conserva clics, meta y estado. En «Gasto sin venta» no repite los clics."""
    html = _render(monkeypatch, [_item("Alfa US", clicks=18, acos="22.00")])
    detalle = re.search(r'<p class="fila-compacta-detalle">([^<]*)</p>', html)
    assert detalle is not None
    texto = detalle.group(1)
    assert "activa" in texto
    assert "18 clics" in texto
    assert "meta 25.00 %" in texto

    gasto = _item(
        "Gasto US",
        cost="5.0000",
        revenue="0.0000",
        acos=None,
        clicks=7,
        sin_ventas=True,
    )
    html_gasto = _render(monkeypatch, [gasto])
    detalle_gasto = re.search(r'<p class="fila-compacta-detalle">([^<]*)</p>', html_gasto)
    assert detalle_gasto is not None
    assert "clics" not in detalle_gasto.group(1), "los clics ya van en la linea del gasto"


def test_campanas_meta_ausente_es_guion_y_el_rango_conserva_su_dato(monkeypatch):
    """La columna Meta nunca inventa un numero: un hueco es «—» y un rango
    se conserva tal cual, igual que en el subtitulo."""
    items = [
        _item("Sin meta US", target=None),
        _item("Rango US", target="28.00–29.50", cost="5.0000", revenue="20.0000"),
    ]
    html = _render(monkeypatch, items)

    assert '<b class="num">—</b><span>Meta</span>' in html
    assert "28.00–29.50 %" in html


def _opcion_rail(rail: str, clave: str) -> str:
    patron = rf'<a href="/campanas\?plataforma={clave}(?:&amp;[^"]*)?"[\s\S]*?</a>'
    hallado = re.search(patron, rail)
    assert hallado is not None, clave
    return hallado.group(0)


def test_campanas_selector_no_inventa_conteos_de_plataformas_no_evaluadas(monkeypatch):
    """Con un filtro activo solo se cargan las filas de una plataforma: las
    demas no se pueden contar y no deben anunciarse como «sin campañas»."""
    items = [
        _item("Alfa MX", plataforma="amazon_mx"),
        _item("Beta US"),
    ]
    sin_filtro = _rail(_render(monkeypatch, items))
    assert "1 campaña" in _opcion_rail(sin_filtro, "amazon_mx")
    assert "1 campaña" in _opcion_rail(sin_filtro, "amazon_us")
    assert "sin campañas" in _opcion_rail(sin_filtro, "meli")

    filtrado = _rail(_render(monkeypatch, items, plataforma="amazon_us"))
    assert "sin campañas" not in _opcion_rail(filtrado, "amazon_mx")
    assert "sin campañas" not in _opcion_rail(filtrado, "meli")
    assert "1 campaña" in _opcion_rail(filtrado, "amazon_us")

    con_busqueda = _rail(_render(monkeypatch, items, nombre="Beta"))
    assert "sin campañas" not in _opcion_rail(con_busqueda, "amazon_mx")


def test_campanas_conserva_filtros_busqueda_orden_y_accion(monkeypatch):
    """El rediseno no pierde el formulario GET, sus nombres, el orden ni la
    accion primaria; las vistas rapidas son enlaces y conservan el filtro."""
    html = _render(
        monkeypatch,
        [_item("Alfa US", acos="30.00")],
        plataforma="amazon_us",
        ordenar="cost",
        dir="desc",
    )

    assert 'class="buscador-campanas"' in html
    assert 'name="nombre"' in html
    assert 'class="filtros-campanas"' in html
    for nombre in (
        "plataforma",
        "estado",
        "clicks",
        "acos",
        "cost",
        "revenue",
        "target",
        "procedencia",
        "ordenar",
        "dir",
    ):
        assert f'name="{nombre}"' in html, nombre
    assert "Ordenar por" in html
    assert 'value="cost" selected' in html
    assert 'class="vistas-rapidas"' in html
    assert "vista=gasto" in html
    assert "plataforma=amazon_us" in html
    assert 'href="/campanas/nuevas"' in html
    assert "Crear campañas" in html
    assert 'class="contador-campanas"' in html
    assert 'data-grupo="sobre"' in html


def test_campanas_sin_javascript_ni_css_inline(monkeypatch):
    """CSP `default-src 'self'`: ni estilo ni manejador inline en la pagina."""
    html = _render(monkeypatch, [_item("Alfa US")])

    assert "style=" not in html
    assert "onclick=" not in html
    assert "javascript:" not in html
    for etiqueta in re.findall(r"<script\b[^>]*>", html):
        # Solo scripts externos o bloques de datos JSON (no ejecutables).
        assert "src=" in etiqueta or 'type="application/json"' in etiqueta, etiqueta
