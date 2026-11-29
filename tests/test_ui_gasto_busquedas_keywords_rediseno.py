"""Rediseno del bloque 8A: Gasto sin venta, Busquedas sin vender y Keywords danadas.

Estas pruebas describen el contrato visual aprobado sobre el Bloque 1:
selector de una plataforma por vista con los GET reales de cada ruta, filas
compactas (entidad/importe en la primera linea y contexto mas etiqueta de
diagnostico en la segunda), divulgacion progresiva y hoja compartida.

Fallan contra `origin/ui-01-sistema-compartido-2` (commit `0d7b2ad2`), donde
las tres pantallas aun no incluyen ese rediseno, y pasan con el cambio.
"""

from __future__ import annotations

from pathlib import Path

from app import ui

RAIZ = Path(__file__).resolve().parents[1]
CSS = RAIZ / "app" / "static" / "css" / "oportunidades_detalle.css"


def _plano(html: str) -> str:
    return " ".join(html.split())


def _fila_gasto(**cambios) -> dict:
    fila = {
        "senal_id": "00000000-0000-0000-0000-000000000005",
        "clave": {"plataforma": "amazon_mx", "ad_group_id": 482, "termino": "zapato blanco"},
        "lectura": "relevante_sin_venta",
        "titulo": "Corresponde y no vende en ninguno",
        "frase": "Es del catálogo y no convierte.",
        "motivos": [],
        "economia": {
            "moneda": "MXN",
            "aqui": {
                "desde": "2026-08-03",
                "hasta": "2026-09-01",
                "clics": 42,
                "gasto": "184.20",
                "ordenes": 0,
            },
            "otros_que_venden": [],
            "otros_sin_venta": 0,
            "otros_sin_dato": 0,
            "historial": {
                "desde": "2026-07-01",
                "hasta": "2026-09-01",
                "clics": 10,
                "ordenes_conocidas": 0,
                "dias_sin_dato": 0,
            },
            "datos_hasta": "2026-09-01T00:00:00+00:00",
        },
        "relevancia": "corresponde",
        "satisfacen": 1,
        "evaluados": 3,
        "miembros": 5,
        "productos_ok": [7],
        "regla_version": 1,
        "roster_probado": True,
        "motivos_roster": [],
        "calculada_el": "2026-09-02T00:00:00+00:00",
        "valida_hasta": "2026-10-08T00:00:00+00:00",
        "vigente": True,
        "banda": "una_parte",
    }
    fila.update(cambios)
    return fila


def _ctx_gasto(plataforma: str = "amazon_mx", *, filas=None, secciones=None) -> dict:
    filas = [_fila_gasto()] if filas is None else filas
    if secciones is None:
        secciones = [
            {
                "lectura": "relevante_sin_venta",
                "titulo": "Corresponde y no vende en ninguno",
                "busquedas": len(filas),
                "gasto": "184.20",
                "moneda": "MXN",
                "filas": filas,
                "bandas": [
                    {"banda": "una_parte", "titulo": "Una parte", "filas": filas},
                ],
            }
        ]
    return {
        "pantalla": "gasto-sin-venta",
        "plataforma": plataforma,
        "calculado_el": "2026-10-06T12:00:00+00:00",
        "aviso_desactualizado": False,
        "secciones": secciones,
        "total_filas": len(filas),
    }


def _fila_busquedas(**cambios) -> dict:
    fila = {
        "asin": "B0AJENO001",
        "clics": 50,
        "gasto": "350.00",
        "campanas": ["Campana Uno"],
        "es_propio": False,
    }
    fila.update(cambios)
    return fila


def _ctx_busquedas(plataforma: str = "amazon_mx", **cambios) -> dict:
    datos = {
        "pantalla": "busquedas-sin-venta",
        "plataforma": plataforma,
        "moneda": "MXN",
        "desde": "2026-07-06",
        "hasta": "2026-10-04",
        "referencia": {"visto_pct": "60", "azar_pct": "25"},
        "asins": [
            _fila_busquedas(),
            _fila_busquedas(
                asin="B0PROPIO01", clics=4, gasto="400.00", campanas=["Campana Dos"], es_propio=True
            ),
        ],
        "palabras": [
            {
                "palabra": "gama",
                "busquedas": 2,
                "clics": 20,
                "gasto": "400.00",
                "ejemplos": ["gama dos", "gama uno"],
            }
        ],
        "asins_a_medio_camino": 3,
        "palabras_a_medio_camino": 5,
    }
    datos.update(cambios)
    return datos


def _hoja_danada(**cambios) -> dict:
    hoja = {
        "hoja_id": 2963,
        "nombre": "gorra roja",
        "campana": "AC - Category Exact",
        "recortes": 5,
        "bid_antes": "9.74",
        "bid_hoy": "3.73",
        "moneda": "MXN",
        "clics_antes_14d": 133,
        "clics_ahora_14d": 16,
        "pedidos_antes_90d": 31,
        "venta_antes_90d": "28672.00",
        "ya_regresada": False,
        "regresada_el": None,
    }
    hoja.update(cambios)
    return hoja


def _ctx_danadas(plataforma: str = "amazon_mx") -> dict:
    return {
        "pantalla": "keywords-danadas",
        "plataforma": plataforma,
        "calculado_el": "2026-10-09T00:00:00+00:00",
        "hojas": [
            _hoja_danada(),
            _hoja_danada(
                hoja_id=2880, nombre="gorra azul", ya_regresada=True, regresada_el="2026-10-08"
            ),
        ],
    }


def _render(nombre: str, **ctx) -> str:
    return ui.templates.env.get_template(nombre).render(**ctx)


def test_las_tres_pantallas_enlazan_la_hoja_compartida() -> None:
    for nombre, ctx in (
        ("gasto_sin_venta.html", _ctx_gasto()),
        ("busquedas_sin_venta.html", _ctx_busquedas()),
        ("keywords_danadas.html", _ctx_danadas()),
    ):
        html = _render(nombre, **ctx)
        assert "/static/css/oportunidades_detalle.css?v=" in html, nombre


def test_selector_una_plataforma_por_vista_con_los_get_reales() -> None:
    casos = (
        ("gasto_sin_venta.html", _ctx_gasto(), "/gasto-sin-venta"),
        ("busquedas_sin_venta.html", _ctx_busquedas(), "/busquedas-sin-venta"),
        ("keywords_danadas.html", _ctx_danadas(), "/keywords-danadas"),
    )
    for nombre, ctx, ruta in casos:
        html = _render(nombre, **ctx)
        assert 'class="selector-plataforma-layout"' in html, nombre
        assert "data-selector-plataforma" in html, nombre
        assert f'href="{ruta}?plataforma=amazon_mx"' in html, nombre
        assert f'href="{ruta}?plataforma=amazon_us"' in html, nombre
        assert 'class="seleccionada" aria-current="page"' in html, nombre


def test_selector_marca_el_mercado_pedido() -> None:
    html = _render("gasto_sin_venta.html", **_ctx_gasto("amazon_us"))
    assert (
        'href="/gasto-sin-venta?plataforma=amazon_us" class="seleccionada" aria-current="page"'
        in html
    )
    assert (
        'href="/gasto-sin-venta?plataforma=amazon_mx" class="seleccionada" aria-current="page"'
        not in html
    )


def test_gasto_filas_compactas_importe_y_contexto() -> None:
    html = _render("gasto_sin_venta.html", **_ctx_gasto())
    assert 'class="fila-dato' in html
    assert 'class="fila-dato-entidad"' in html
    assert 'class="fila-dato-importe"' in html
    assert 'class="fila-dato-contexto"' in html
    assert "184.20 MXN" in html
    assert "42 clics" in _plano(html)
    assert "Corresponde y no vende en ninguno" in html


def test_gasto_dato_ausente_no_se_vuelve_cero() -> None:
    fila = _fila_gasto()
    fila["economia"]["aqui"]["gasto"] = None
    html = _render("gasto_sin_venta.html", **_ctx_gasto(filas=[fila]))
    assert ">— MXN<" in html
    assert ">0 MXN<" not in html
    assert ">None<" not in html


def test_gasto_conserva_banda_vacio_y_aviso() -> None:
    html = _render("gasto_sin_venta.html", **_ctx_gasto())
    assert "Una parte" in html
    vacio = _render("gasto_sin_venta.html", **_ctx_gasto(filas=[], secciones=[]))
    assert "Sin filas en este mercado: la revisión está apagada o nada gasta sin vender." in _plano(
        vacio
    )
    viejo = _render(
        "gasto_sin_venta.html",
        **{
            **_ctx_gasto(filas=[], secciones=[]),
            "aviso_desactualizado": True,
            "calculado_el": None,
        },
    )
    assert "No hay cálculo vigente" in _plano(viejo)


def test_busquedas_filas_compactas_y_un_solo_sello_de_producto_propio() -> None:
    html = _render("busquedas_sin_venta.html", **_ctx_busquedas())
    assert 'class="fila-dato' in html
    assert html.count("es un producto tuyo") == 1
    assert "Páginas de producto ajenas" in html
    assert "Palabras y frases" in html
    assert "350.00 MXN" in html
    assert "A medio camino" in html


def test_busquedas_conserva_frases_de_vacio() -> None:
    html = _render(
        "busquedas_sin_venta.html",
        **_ctx_busquedas(referencia={"visto_pct": None, "azar_pct": None}, asins=[], palabras=[]),
    )
    assert "Sin pedidos o sin clics en estos 90 días: no hay referencia de azar." in html
    assert "Ninguna página de producto pasó el mínimo sin vender." in html
    assert "Ninguna palabra pasó el mínimo sin vender." in html


def test_busquedas_no_agrega_formularios_ni_botones() -> None:
    fuente = (RAIZ / "app" / "templates" / "busquedas_sin_venta.html").read_text(encoding="utf-8")
    assert "<button" not in fuente
    assert "<form" not in fuente


def test_danadas_divulgacion_progresiva_y_confirmacion() -> None:
    html = _render("keywords_danadas.html", **_ctx_danadas())
    assert "Regresar todas" in html
    assert "data-regresar-todas" in html
    assert 'data-regresar="2963"' in html
    assert 'aria-expanded="false"' in html
    assert 'aria-controls="regreso-2963"' in html
    assert 'id="regreso-2963"' in html
    assert "Regresar la puja a 9.74" in html


def test_danadas_conserva_las_tres_lineas_de_la_hoja() -> None:
    plano = _plano(_render("keywords_danadas.html", **_ctx_danadas()))
    assert "gorra roja · AC - Category Exact - MX" in plano
    assert "Vendía 31 pedidos (28,672.00 MXN) en los 3 meses antes de los recortes." in plano
    assert (
        "Clics cada 2 semanas: 133 antes, 16 ahora. Puja: 9.74 antes, 3.73 hoy, tras 5 recortes."
        in plano
    )


def test_danadas_sin_pendientes_conserva_el_vacio() -> None:
    ctx = _ctx_danadas()
    ctx["hojas"] = []
    html = _render("keywords_danadas.html", **ctx)
    assert "Sin keywords dañadas en este mercado: nada que regresar." in html


def test_danadas_js_cablea_aria_expanded_y_foco_sin_inline() -> None:
    fuente = (RAIZ / "app" / "static" / "js" / "danadas.js").read_text(encoding="utf-8")
    assert "aria-expanded" in fuente
    assert "aria-controls" in fuente
    assert "onclick" not in fuente
    assert "javascript:" not in fuente


def test_hoja_css_compacta_responsive_y_con_tokens() -> None:
    assert CSS.is_file()
    css = CSS.read_text(encoding="utf-8")
    assert "@media (max-width: 40rem)" in css
    for clase in (
        ".fila-dato",
        ".fila-dato-entidad",
        ".fila-dato-importe",
        ".fila-dato-contexto",
        ".detalle-panel",
        ".detalle-resumen",
    ):
        assert clase in css, clase
    assert "var(--surface)" in css
    assert "var(--line)" in css
    assert "var(--ink)" in css
    assert "var(--chip" not in css  # los chips compartidos viven en dashboard.css
    assert "#20232d" not in css  # paleta por token, no color de mockup


def test_las_tres_pantallas_no_emiten_estilo_ni_js_inline() -> None:
    for nombre, ctx in (
        ("gasto_sin_venta.html", _ctx_gasto()),
        ("busquedas_sin_venta.html", _ctx_busquedas()),
        ("keywords_danadas.html", _ctx_danadas()),
    ):
        html = _render(nombre, **ctx)
        assert "<style" not in html, nombre
        assert 'style="' not in html, nombre
        assert "onclick=" not in html, nombre
