"""Rediseno UI de Precios y Familias (bloque 6A).

Verifica el comportamiento visible del rediseno aprobado: una plataforma por
vista con el selector compartido del bloque 1, divulgacion progresiva de los
formularios de escritura, contadores de Cobertura y las filas compactas
moviles. Sin base: los datos del endpoint se sustituyen por el contrato que
publica `dash.precios` y por las funciones de lectura de `familias`.

Los ids y textos de contrato se conservan: `#bloque-seguridad-<plataforma>`,
`#bloque-cobertura-<plataforma>`, `#bloque-goals-<plataforma>`,
`#familias-arbol`, `#familias-productos`, `#familias-crear` y
`#familias-asignar`.
"""

from __future__ import annotations

import re
from pathlib import Path

from fastapi.testclient import TestClient

from app import ui
from app.api import _conexion_lectura
from app.main import app

_RAIZ = Path(ui.__file__).resolve().parent


def _get(monkeypatch, ruta: str, **parches) -> str:
    for nombre, fake in parches.items():
        monkeypatch.setattr(ui.dash, nombre, fake)
    app.dependency_overrides[_conexion_lectura] = lambda: None
    try:
        resp = TestClient(app).get(ruta)
    finally:
        app.dependency_overrides.pop(_conexion_lectura, None)
    assert resp.status_code == 200, resp.text
    return resp.text


def _encabezado_csp(monkeypatch, ruta: str, **parches) -> str:
    for nombre, fake in parches.items():
        monkeypatch.setattr(ui.dash, nombre, fake)
    app.dependency_overrides[_conexion_lectura] = lambda: None
    try:
        resp = TestClient(app).get(ruta)
    finally:
        app.dependency_overrides.pop(_conexion_lectura, None)
    assert resp.status_code == 200
    return resp.headers["content-security-policy"]


# --- contrato falso de /precios -------------------------------------------


def _bloque(
    plataforma: str,
    *,
    activas: int = 0,
    evaluadas: int = 0,
    sin_goal: list | None = None,
    no_evaluadas: list | None = None,
    avisos: list | None = None,
    unidades: list | None = None,
    con_goal: list | None = None,
    acciones: list | None = None,
    no_evaluados_filas: list | None = None,
    divergentes: list | None = None,
    tacos: dict | None = None,
    retenciones: dict | None = None,
    liberable: int | None = None,
    huerfanas: int = 0,
) -> dict:
    """Bloque con la forma que arma `api_precios._bloque_precios`."""
    return {
        "hoy": "2026-11-28",
        "recuadro": {
            "activas": activas,
            "evaluadas": evaluadas,
            "sin_goal": list(sin_goal or []),
            "no_evaluadas": list(no_evaluadas or []),
            "fuera_de_alcance": [],
            "avisos": list(avisos or []),
        },
        "seguridad": {
            "modo_global": "shadow",
            "modo_universo": {f"{plataforma}/fba": "live"},
            "ultima_corrida": {
                "corrida_id": 482,
                "fecha": "2026-11-28",
                "estado": "completa",
                "decisiones": 3,
                "decisiones_dia": 4,
                "retenidas": 1,
                "errores": 0,
                "medicion": [{"canal": "fba", "medidas": 124, "nuevas": 0}],
            },
            "retenciones_abiertas": dict(retenciones or {}),
            "liberable_corrida_id": liberable,
        },
        "unidades": list(unidades if unidades is not None else _unidades()),
        "tacos": tacos,
        "con_goal": list(con_goal if con_goal is not None else _con_goal()),
        "acciones": list(acciones if acciones is not None else _acciones()),
        "no_evaluados_filas": list(no_evaluados_filas or []),
        "no_a_la_venta": 0,
        "divergentes": list(divergentes or []),
        "divergentes_umbral": 3,
        "huerfanas": huerfanas,
        "dia_datos": "2026-11-28",
        "dia_datos_texto": "28 de noviembre de 2026",
        "corrida_hoy_ausente": False,
    }


def _unidades() -> list[dict]:
    return [
        {
            "listing_id": 11,
            "sku": "SKU-MX-1",
            "canal": "fba",
            "margen_hoy": "0.324",
            "goal": "0.30",
            "goal_mode": "shadow",
            "precio_objetivo": "86.50",
            "envio_origen": "marketplace",
        }
    ]


def _con_goal() -> list[dict]:
    return [
        {
            "sku": "SKU-MX-1",
            "m_actual": "0.324",
            "goal": "0.30",
            "p_actual": "88.00",
            "p_objetivo": "86.50",
            "moneda": "MXN",
            "canal": "fba",
            "modo": "shadow",
            "decision_hoy": "subir",
            "ultimo_cambio": {
                "fecha": "2026-11-20",
                "antes": "110.00",
                "despues": "116.00",
                "moneda": "MXN",
                "estado": "confirmado",
                "estado_es": "confirmado",
            },
        }
    ]


def _acciones() -> list[str]:
    return ["Subiria SKU-MX-1 de 88.00 a 86.50 (practica)."]


def _precios(mx: dict | None = None, us: dict | None = None):
    def fake(conn):
        return {
            "hoy": "2026-11-28",
            "plataformas": {
                "amazon_us": us if us is not None else _bloque("amazon_us"),
                "amazon_mx": mx if mx is not None else _bloque("amazon_mx"),
            },
        }

    return fake


# --- /precios -------------------------------------------------------------


def test_precios_muestra_una_plataforma_por_vista(monkeypatch):
    html = _get(monkeypatch, "/precios", precios=_precios())
    assert "data-selector-plataforma" in html
    assert 'href="/precios?plataforma=amazon_us"' in html
    assert 'id="bloque-goals-amazon_mx"' in html
    assert 'id="bloque-goals-amazon_us"' not in html
    assert html.count('id="bloque-seguridad-') == 1
    assert html.count('id="bloque-cobertura-') == 1
    assert "<h2" in html and "Amazon MX" in html


def test_precios_plataforma_elegida_solo_muestra_esa(monkeypatch):
    html = _get(monkeypatch, "/precios?plataforma=amazon_us", precios=_precios())
    assert 'id="bloque-goals-amazon_us"' in html
    assert 'id="bloque-goals-amazon_mx"' not in html
    enlace = re.search(r'<a href="/precios\?plataforma=amazon_us"[^>]*aria-current="page"', html)
    assert enlace is not None, "el rail debe marcar la plataforma elegida"
    assert "Amazon US" in html


def test_precios_contadores_de_cobertura(monkeypatch):
    mx = _bloque(
        "amazon_mx",
        activas=171,
        evaluadas=164,
        sin_goal=[
            {"sku": f"S{i}", "precio": "10.00", "moneda": "MXN", "canal": "fba"} for i in range(5)
        ],
        no_evaluadas=[{"motivo": "sin_decision", "count": 2}],
    )
    html = _get(monkeypatch, "/precios", precios=_precios(mx=mx))
    for etiqueta in ("Activas", "Evaluadas", "Sin objetivo", "No evaluadas"):
        assert f">{etiqueta}<" in html, etiqueta
    assert "171 activas" in html


def test_precios_formulario_de_metas_bajo_divulgacion(monkeypatch):
    html = _get(monkeypatch, "/precios", precios=_precios())
    dentro = re.search(
        r"<details[^>]*>(?:(?!</details>).)*?<form[^>]*data-precios-bar",
        html,
        re.S,
    )
    assert dentro is not None, "el formulario de metas debe abrirse con un <details>"
    assert re.search(r"<details[^>]*>\s*<summary[^>]*>[^<]*Cambiar metas", html), (
        "el resumen debe invitar a cambiar metas"
    )
    assert "data-vista" in html


def test_precios_cobertura_vacia_no_inventa_ceros(monkeypatch):
    html = _get(monkeypatch, "/precios", precios=_precios())
    assert "sin publicaciones activas" in html.lower()
    assert ">0<" not in html


def test_precios_css_propio_csp_y_sin_inline(monkeypatch):
    html = _get(monkeypatch, "/precios", precios=_precios())
    assert 'href="/static/css/precios.css?v=' in html
    assert "<style" not in html
    assert "style=" not in html
    assert _encabezado_csp(monkeypatch, "/precios", precios=_precios()) == "default-src 'self'"
    hoja = TestClient(app).get("/static/css/precios.css")
    assert hoja.status_code == 200
    assert "text/css" in hoja.headers["content-type"]
    css = hoja.text
    assert "@media (max-width: 40rem)" in css
    assert "min-width: 0" in css


# --- /familias ------------------------------------------------------------


def _arbol() -> list[dict]:
    return [
        {
            "id": 1,
            "nombre": "Hogar",
            "productos": 2,
            "ventas_90d": 15,
            "target_familia": "0.25",
            "origen_meta": "usa la meta del país",
            "hijas": [
                {
                    "id": 2,
                    "nombre": "Cocina",
                    "productos": 1,
                    "ventas_90d": 8,
                    "target_familia": None,
                    "origen_meta": "hereda de Hogar",
                }
            ],
        }
    ]


def _productos(conn, platform, q=None, sin_familia=False):
    base = [
        {
            "id": 10,
            "odoo_sku": "SAB-MAT",
            "name": "Juego de sabanas",
            "familia": {"id": 1, "nombre": "Hogar"},
            "ventas_90d": 9,
        },
        {
            "id": 11,
            "odoo_sku": "PV-ANILLO",
            "name": "Anillo demo",
            "familia": None,
            "ventas_90d": 2,
        },
    ]
    if sin_familia:
        base = [p for p in base if p["familia"] is None]
    if q:
        base = [
            p for p in base if q.lower() in p["name"].lower() or q.lower() in p["odoo_sku"].lower()
        ]
    return base


def _familias_get(monkeypatch, ruta: str) -> str:
    monkeypatch.setattr(ui.familias, "productos", _productos)
    monkeypatch.setattr(ui.familias, "arbol", lambda conn, platform: _arbol())
    app.dependency_overrides[_conexion_lectura] = lambda: None
    try:
        resp = TestClient(app).get(ruta)
    finally:
        app.dependency_overrides.pop(_conexion_lectura, None)
    assert resp.status_code == 200, resp.text
    return resp.text


def test_familias_selector_de_plataforma_y_resumen(monkeypatch):
    html = _familias_get(monkeypatch, "/familias")
    assert "data-selector-plataforma" in html
    assert "plataforma=amazon_us" in html
    assert re.search(r'<a href="/familias\?plataforma=amazon_mx"[^>]*aria-current="page"', html)
    assert 'class="catalogo-resumen' in html
    assert "productos" in html.lower()


def test_familias_conserva_ids_y_formularios_progresivos(monkeypatch):
    html = _familias_get(monkeypatch, "/familias")
    assert 'id="familias-arbol"' in html
    assert 'id="familias-productos"' in html
    for form_id in ("familias-crear", "familias-asignar"):
        dentro = re.search(
            r"<details[^>]*>(?:(?!</details>).)*?<form[^>]*id=\"" + form_id + r"\"",
            html,
            re.S,
        )
        assert dentro is not None, f"#{form_id} debe vivir bajo divulgacion progresiva"
    assert html.count('id="familias-token"') == 1
    assert "familias.js" in html


def test_familias_filtro_conserva_plataforma(monkeypatch):
    html = _familias_get(monkeypatch, "/familias?q=collar")
    assert 'name="plataforma"' in html
    assert 'value="amazon_mx"' in html
    assert "Anillo demo" not in html
    sin_familia = _familias_get(monkeypatch, "/familias?sin_familia=1")
    assert "Anillo demo" in sin_familia
    assert "Juego de sabanas" not in sin_familia


def test_familias_plataforma_elegida(monkeypatch):
    html = _familias_get(monkeypatch, "/familias?plataforma=amazon_us")
    assert re.search(r'<a href="/familias\?plataforma=amazon_us"[^>]*aria-current="page"', html)


def test_familias_css_propio_csp_y_sin_inline(monkeypatch):
    html = _familias_get(monkeypatch, "/familias")
    assert 'href="/static/css/familias.css?v=' in html
    assert "<style" not in html
    assert "style=" not in html
    hoja = TestClient(app).get("/static/css/familias.css")
    assert hoja.status_code == 200
    assert "text/css" in hoja.headers["content-type"]
    css = hoja.text
    assert "@media (max-width: 40rem)" in css
    assert "min-width: 0" in css


# --- regresiones de la revision (ronda 1) ----------------------------------


def test_precios_formulario_responde_al_ancho_del_panel():
    """A 768 px el rail deja ~260 px de panel: una rejilla fija de tres
    columnas sacaba el campo Token del panel (que recorta)."""
    css = (_RAIZ / "static" / "css" / "precios.css").read_text(encoding="utf-8")
    regla = re.search(r"\.precios-form\s*\{([^}]+)\}", css)
    assert regla is not None
    assert "auto-fit" in regla.group(1)
    assert "min(100%, 160px)" in regla.group(1)


def test_precios_fila_compacta_conserva_ultimo_cambio(monkeypatch):
    html = _get(monkeypatch, "/precios", precios=_precios())
    seccion = html.split('id="bloque-con-goal-amazon_mx"')[1].split("</section>")[0]
    compacta = seccion.split('class="precios-celda-compacta"')[1].split("</td>")[0]
    assert "2026-11-20" in compacta
    assert "110.00" in compacta and "116.00" in compacta


def test_familias_filtro_siempre_vuelve_a_productos(monkeypatch):
    html = _familias_get(monkeypatch, "/familias?vista=arbol")
    formulario = re.search(r'<form[^>]*id="familias-filtros".*?</form>', html, re.S).group(0)
    assert 'name="vista" value="productos"' in formulario
    assert 'value="arbol"' not in formulario


def test_escritura_declara_post_para_no_filtrar_el_token_por_url(monkeypatch):
    familias = _familias_get(monkeypatch, "/familias")
    for form_id in ("familias-crear", "familias-asignar"):
        etiqueta = re.search(r'<form[^>]*id="' + form_id + r'"[^>]*>', familias).group(0)
        assert 'method="post"' in etiqueta, form_id
        assert 'action="/familias"' in etiqueta, form_id
    precios = _get(monkeypatch, "/precios", precios=_precios())
    etiqueta = re.search(r"<form[^>]*data-precios-bar[^>]*>", precios).group(0)
    assert 'method="post"' in etiqueta


# --- regresiones de la ronda 1 de ai-review --------------------------------


def _etiqueta_abierta(html: str, ident: str) -> str:
    return re.search(r'<[a-z]+[^>]*id="' + ident + r'"[^>]*>', html).group(0)


def test_precios_chip_de_estado_deriva_del_ultimo_cambio(monkeypatch):
    html = _get(monkeypatch, "/precios", precios=_precios())
    seccion = html.split('id="bloque-con-goal-amazon_mx"')[1].split("</section>")[0]
    assert re.search(r'class="chip-dx chip-dx-ok">confirmado<', seccion)

    mx = _bloque("amazon_mx")
    mx["con_goal"][0]["ultimo_cambio"]["estado"] = "pendiente"
    mx["con_goal"][0]["ultimo_cambio"]["estado_es"] = "pendiente"
    aviso = _get(monkeypatch, "/precios", precios=_precios(mx=mx))
    tramo = aviso.split('id="bloque-con-goal-amazon_mx"')[1].split("</section>")[0]
    assert re.search(r'class="chip-dx chip-dx-aviso">pendiente<', tramo)

    mx = _bloque("amazon_mx")
    mx["con_goal"][0]["ultimo_cambio"]["estado"] = "error"
    mx["con_goal"][0]["ultimo_cambio"]["estado_es"] = "error"
    alerta = _get(monkeypatch, "/precios", precios=_precios(mx=mx))
    tramo = alerta.split('id="bloque-con-goal-amazon_mx"')[1].split("</section>")[0]
    assert re.search(r'class="chip-dx chip-dx-alerta">error<', tramo)


def test_precios_plural_retenciones(monkeypatch):
    una = _bloque(
        "amazon_mx",
        retenciones={
            "fba": {
                "causa": "movimiento_masivo",
                "medidas": 10,
                "nuevas": 2,
                "insumo": None,
                "detalle": None,
            }
        },
    )
    html = _get(monkeypatch, "/precios", precios=_precios(mx=una))
    assert "1 retención abierta" in html
    dos = _bloque(
        "amazon_mx",
        retenciones={
            "fba": {
                "causa": "movimiento_masivo",
                "medidas": 10,
                "nuevas": 2,
                "insumo": None,
                "detalle": None,
            },
            "fbm": {
                "causa": "movimiento_masivo",
                "medidas": 4,
                "nuevas": 1,
                "insumo": None,
                "detalle": None,
            },
        },
    )
    html = _get(monkeypatch, "/precios", precios=_precios(mx=dos))
    assert "2 retenciones abiertas" in html
    assert "retenciónes" not in html


def test_familias_vista_arbol_oculta_productos(monkeypatch):
    html = _familias_get(monkeypatch, "/familias?vista=arbol")
    assert "hidden" not in _etiqueta_abierta(html, "vista-arbol")
    assert "hidden" in _etiqueta_abierta(html, "vista-productos")
    assert re.search(r'<button[^>]*data-vista-familias="arbol"[^>]*aria-pressed="true"', html)
    assert re.search(r'<option value="arbol" selected', html)
    assert html.count("data-vista-panel=") == 2
    assert "data-vista-movil" in html


def test_familias_productos_por_omision(monkeypatch):
    html = _familias_get(monkeypatch, "/familias")
    assert "hidden" in _etiqueta_abierta(html, "vista-arbol")
    assert "hidden" not in _etiqueta_abierta(html, "vista-productos")
    assert re.search(r'<button[^>]*data-vista-familias="productos"[^>]*aria-pressed="true"', html)
    assert re.search(r'<option value="productos" selected', html)


def test_familias_conmutador_de_vistas_cableado():
    fuente = (_RAIZ / "static" / "js" / "familias.js").read_text(encoding="utf-8")
    assert "function cambiarVista(vista)" in fuente
    assert 'panel.hidden = panel.getAttribute("data-vista-panel") !== vista' in fuente
    assert 'boton.setAttribute("aria-pressed", activo ? "true" : "false")' in fuente
    assert 'document.querySelector("[data-vista-movil]")' in fuente
    assert 'selector.addEventListener("change"' in fuente
    assert "cambiarVista(selector.value)" in fuente
    assert 'boton.getAttribute("data-vista-familias")' in fuente
