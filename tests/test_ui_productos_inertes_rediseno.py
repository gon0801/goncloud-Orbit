"""Rediseno de Productos sin clics e Inertes (bloque 8B).

Cubre el contrato visual aprobado sobre el sistema compartido del bloque 1:
una plataforma por vista con `_selector_plataforma.html`, divulgacion
progresiva de formularios y token, filas compactas en movil y datos ausentes
como `—` (nunca `0`). Los flujos y los hooks de la API no cambian: las
pruebas existentes de productos, inertes, navegacion y tema siguen mandando.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import ui
from app.api import _conexion_lectura
from app.main import app

RAIZ = Path(__file__).resolve().parents[1]


def _render(nombre: str, **ctx) -> str:
    return ui.templates.env.get_template(nombre).render(**ctx)


def _dp(**cambios) -> dict:
    """Contexto del ciclo con un producto con meta y una propuesta de pausa."""
    base = {
        "cycle_id": 7,
        "decidido_el": "2026-09-04 01:40:19+00:00",
        "modo_meta": "shadow",
        "modo_meta_texto": "en práctica",
        "con_meta": 1,
        "error": None,
        "motivos_presentes": [],
        "resumen": {
            "grupos_aptos": 1,
            "hojas_bajo_grupo_apto": 1,
            "hojas_efectivas": 1,
            "hojas_pisadas_por_goal_con_target": 0,
        },
        "productos": [
            {
                "product_id": 1,
                "nombre": "Collar demo",
                "sku": "PV-COLLAR",
                "meta_pct": "4.00",
                "margen_pct": "8.00",
                "margen_desde": "2026-01-01",
                "margen_hasta": "2026-09-01",
                "grupos": [],
                "motivos": [],
            }
        ],
        "pausa": {
            "modo": "shadow",
            "modo_texto": "en práctica",
            "con_propuestas": 1,
            "propuestas": 1,
            "confirmados": 0,
            "productos": [
                {
                    "product_id": 1,
                    "nombre": "Collar demo",
                    "sku": "PV-COLLAR",
                    "gasto_observado": "600.00",
                    "moneda": "MXN",
                    "clics": 150,
                    "ventana_desde": "2026-07-06",
                    "ventana_ultimo_dia": "2026-08-04",
                    "gasto_actuable": "400.00",
                    "elegibles": 2,
                    "excluidos": [],
                    "propuestas": [],
                    "confirmados": 0,
                    "total": 0,
                    "motivos": [],
                    "motivos_actividad": [],
                }
            ],
        },
        "limites_pausa": {
            "config_version_id": 44,
            "clics": 100,
            "gasto": "500",
            "gasto_texto": "500.00",
            "moneda": "MXN",
            "error": None,
            "modo": "shadow",
            "modo_texto": "Práctica",
            "modo_error": None,
            "guardados": False,
        },
    }
    base.update(cambios)
    return base


def _ctx_productos(**cambios) -> dict:
    base = {
        "pantalla": "productos-sin-clics",
        "plataforma": "amazon_mx",
        "asset_version": "t",
        "candidatos": [],
        "impulsos": [],
        "retiros_abiertos": [],
        "sin_pedido": [],
        "anuncios_sin_producto": 0,
        "subfamilias": ["aros"],
        "decisiones_producto": _dp(),
    }
    base.update(cambios)
    return base


def _ctx_inertes(**cambios) -> dict:
    base = {
        "pantalla": "inertes",
        "asset_version": "t",
        "totales": {"amazon_us": {"gasto_sin_ventas": 1}},
        "items": [
            {
                "plataforma": "amazon_us",
                "kind": "keyword",
                "texto": "arras para boda",
                "campana": "Campana A",
                "ad_group": "Grupo A",
                "clasificacion": "gasto_sin_ventas",
                "dias_sin_impresiones": 19,
                "ultima_impresion": "2026-07-28",
                "gasto_90d": "12.50",
                "moneda": "USD",
                "ordenes_90d": 0,
                "en_espera": True,
                "archivable_desde": "2026-10-04",
            },
            {
                "plataforma": "meli",
                "kind": "product_target",
                "texto": "producto sin visitas",
                "campana": "Campana ML",
                "ad_group": "Grupo ML",
                "clasificacion": "peso_muerto",
                "dias_sin_impresiones": None,
                "ultima_impresion": None,
                "gasto_90d": None,
                "moneda": None,
                "ordenes_90d": 0,
                "en_espera": False,
                "archivable_desde": None,
            },
        ],
        "lotes": [],
    }
    base.update(cambios)
    return base


def test_ambas_pantallas_enlazan_el_css_del_rediseno():
    for nombre in ("productos_sin_clics.html", "inertes.html"):
        fuente = (ui._TEMPLATES_DIR / nombre).read_text(encoding="utf-8")
        assert "{% block estilos %}" in fuente
        assert "/static/css/productos_inertes.css?v={{ asset_version }}" in fuente
    css = RAIZ / "app" / "static" / "css" / "productos_inertes.css"
    assert css.is_file()


def test_productos_usa_selector_de_plataforma_una_por_vista():
    html = _render("productos_sin_clics.html", **_ctx_productos())
    assert 'class="pi-pantalla selector-plataforma-layout"' in html
    assert "data-selector-plataforma" in html
    assert "selector-plataforma-rail" in html
    assert "selector-plataforma-picker" in html
    for canal in ("amazon_mx", "amazon_us"):
        assert f'href="/productos-sin-clics?plataforma={canal}"' in html
    assert (
        '<a href="/productos-sin-clics?plataforma=amazon_mx" '
        'class="seleccionada" aria-current="page">' in html
    )
    # El mercado real viaja en el enlace, no en un componente de pestanas suelto.
    assert ">Amazon MX</a>" not in html


def test_inertes_selector_escala_y_respeta_el_canal_elegido(monkeypatch):
    html = _render("inertes.html", **_ctx_inertes())
    assert 'class="pi-pantalla selector-plataforma-layout"' in html
    for canal in ("amazon_mx", "amazon_us", "meli"):
        assert f'href="/inertes?plataforma={canal}"' in html
    assert "arras para boda" in html
    assert "producto sin visitas" not in html

    def _inertes(conn):
        return _ctx_inertes(asset_version=None)

    monkeypatch.setattr(ui.dash, "inertes", _inertes)
    app.dependency_overrides[_conexion_lectura] = lambda: None
    try:
        resp = TestClient(app).get("/inertes", params={"plataforma": "meli"})
    finally:
        app.dependency_overrides.pop(_conexion_lectura, None)
    assert resp.status_code == 200
    assert "producto sin visitas" in resp.text
    assert "arras para boda" not in resp.text
    assert (
        '<a href="/inertes?plataforma=meli" class="seleccionada" aria-current="page">' in resp.text
    )


def test_limites_token_y_simulacion_bajo_divulgacion_progresiva():
    html = _render("productos_sin_clics.html", **_ctx_productos())
    ajustar = html.index(
        '<details class="detalle-progresivo pi-panel-edicion" id="limites-ajustar">'
    )
    simular = html.index('id="limites-simular"')
    guardar_panel = html.index(
        '<details class="detalle-progresivo pi-panel-edicion" id="limites-guardar-panel">'
    )
    guardar = html.index('id="limites-guardar"')
    assert ajustar < simular < guardar_panel < guardar
    assert (
        '<details class="detalle-progresivo pi-panel-edicion" id="limites-ajustar" open' not in html
    )
    # Los hooks que usa el JS siguen en el DOM aunque el panel este cerrado.
    assert 'id="limites-clics"' in html and 'id="limites-token"' in html
    assert ">Simular sin guardar</button>" in html
    assert ">Guardar límites</button>" in html


def test_confirmaciones_y_presupuesto_solo_al_invocarse():
    html = _render("productos_sin_clics.html", **_ctx_productos())
    assert 'id="pausa-confirmar"' in html and 'id="pausa-confirmar" hidden' not in html
    assert 'id="pausa-confirmar" class="pausa-confirmar"' in html
    assert 'role="group" aria-labelledby="pausa-confirmar-titulo" tabindex="-1" hidden' in html
    assert 'id="pausa-confirmar-form" class="filtros" hidden' in html
    assert 'id="productos-lanzamiento" hidden' in html
    assert 'id="productos-lanzar" data-plataforma="amazon_mx" hidden' in html
    assert 'id="productos-casilla-presupuesto" hidden' in html
    assert 'id="productos-retiro" hidden' in html


def test_reponer_tambien_es_progresivo_y_conserva_los_hooks():
    ctx = _ctx_productos(
        impulsos=[
            {
                "nombre": "Collar demo",
                "sku": "PV-COLLAR",
                "subfamilia": "aros",
                "frase": "Día 6 de 14 · sigue aprendiendo",
                "frase_fuera_de_amazon": "3 de sus 14 clics vinieron de fuera de Amazon.",
                "retiro_ids": [5],
            }
        ],
        retiros_abiertos=[
            {
                "retiro_id": 7,
                "motivo": "subfamilia",
                "ad_id_externo": "ad-7",
                "sku": "SS-7",
                "retirado_el": "2026-09-04 01:40:19+00:00",
            }
        ],
    )
    html = _render("productos_sin_clics.html", **ctx)
    assert html.count('<details class="detalle-progresivo pi-panel-edicion">') == 2
    assert 'data-reponer data-retiros="5"' in html
    assert 'data-reponer data-retiros="7"' in html
    assert ">Regresarlo a sus grupos de antes</button>" in html


def test_filas_compactas_en_inertes_y_tablas_de_productos():
    inertes = _render("inertes.html", **_ctx_inertes())
    assert "fila-compacta-linea" in inertes
    assert "fila-compacta-entidad" in inertes
    assert "fila-compacta-importe" in inertes
    assert "fila-compacta-contexto" in inertes
    assert 'class="chip-dx chip-dx-aviso"' in inertes
    assert ">Detalle</summary>" in inertes

    productos = _render("productos_sin_clics.html", **_ctx_productos())
    assert 'class="pi-lista pi-lista-decisiones"' in productos
    assert 'class="pi-lista pi-lista-pausas"' in productos


def test_dato_ausente_es_raya_y_las_monedas_no_se_mezclan():
    import re

    sin_dato = _render("inertes.html", **_ctx_inertes(plataforma="meli"))
    # El item de Mercado Libre no tiene gasto ni moneda: se pinta —, nunca 0.
    assert re.search(r'fila-compacta-importe">\s*<span class="mutado">—</span>', sin_dato)
    assert "0.00" not in sin_dato
    con_dato = _render("inertes.html", **_ctx_inertes(plataforma="amazon_us"))
    assert "12.50 USD" in con_dato
    # Un 0 sin moneda es dato faltante, no un cero medido.
    sin_moneda = {
        "plataforma": "meli",
        "kind": "keyword",
        "texto": "sin moneda",
        "campana": None,
        "ad_group": None,
        "clasificacion": "peso_muerto",
        "dias_sin_impresiones": None,
        "ultima_impresion": None,
        "gasto_90d": "0",
        "moneda": None,
        "ordenes_90d": 0,
        "en_espera": None,
        "archivable_desde": None,
    }
    cero = _render("inertes.html", **_ctx_inertes(items=[sin_moneda], totales={}, lotes=[]))
    assert "0.00" not in cero
    assert re.search(r'fila-compacta-importe">\s*<span class="mutado">—</span>', cero)


def test_tabla_anidada_de_grupos_conserva_thead_y_orden_de_columnas():
    """F1: la tabla de hojas dentro de «Grupos donde aplicaría» no es una
    `.pi-lista`; conserva su thead y el orden Keyword/Target/Veredicto y vive
    en su propio contenedor con scroll y etiqueta accesible."""
    dp = _dp()
    dp["productos"] = [
        {
            "product_id": 1,
            "nombre": "Collar demo",
            "sku": "PV-COLLAR",
            "meta_pct": "4.00",
            "margen_pct": "8.00",
            "margen_desde": "2026-01-01",
            "margen_hasta": "2026-09-01",
            "motivos": [],
            "grupos": [
                {
                    "grupo_id": 9,
                    "grupo": "Grupo collar",
                    "campana": "Campana P",
                    "domina_goal": False,
                    "hojas": [
                        {
                            "hoja_id": 101,
                            "texto": "collar plata",
                            "target_vigente": "10.00",
                            "procedencia_vigente": "margen_plataforma",
                            "veredicto_actual": "Mantener · Dentro de banda",
                            "target_con_meta": "8.80",
                            "veredicto_con_meta": "Mover · Acos sobre target",
                            "cambia": True,
                        },
                        {
                            "hoja_id": 102,
                            "texto": "collar oro",
                            "target_vigente": None,
                            "procedencia_vigente": None,
                            "veredicto_actual": "—",
                            "target_con_meta": "9.10",
                            "veredicto_con_meta": "Mantener · Dentro de banda",
                            "cambia": False,
                        },
                    ],
                }
            ],
        }
    ]
    html = _render("productos_sin_clics.html", **_ctx_productos(decisiones_producto=dp))
    assert '<details data-grupo="9">' in html
    grupo = html.split('<details data-grupo="9">', 1)[1].split("</details>", 1)[0]
    assert (
        "<thead><tr><th>Keyword o producto objetivo</th><th>Meta hoy</th><th>Veredicto hoy</th>"
        "<th>Meta con la del producto</th><th>Veredicto con la del producto</th></tr></thead>"
        in grupo
    )
    assert '<tr data-entidad="101">' in grupo and '<tr data-entidad="102">' in grupo
    assert "collar plata" in grupo and "collar oro" in grupo
    assert 'class="tabla-scroll pi-tabla-anidada"' in grupo
    assert 'aria-label="Keywords y productos objetivo del grupo"' in grupo
    # Solo la tabla exterior es lista movil; la anidada no hereda esa clase.
    assert 'class="pi-lista pi-lista-decisiones"' in html
    assert 'class="pi-lista' not in grupo


def test_css_del_rediseno_es_movil_sin_overflow():
    css = (RAIZ / "app" / "static" / "css" / "productos_inertes.css").read_text(encoding="utf-8")
    assert "@media (max-width: 40rem)" in css
    assert ".pi-lista" in css and "grid-template-columns: minmax(0, 1fr) auto" in css
    assert ".pi-tabla > table { min-width: 0; }" in css
    assert ".fila-compacta-entidad" in css
    assert "white-space: nowrap" not in css
    # F1: las reglas moviles solo tocan los hijos directos de la lista; la
    # tabla anidada conserva thead y celdas.
    assert ".pi-lista > tbody > tr > td" in css
    assert ".pi-lista-decisiones > tbody > tr > td" in css
    assert ".pi-lista > tbody > tr > td .pi-tabla-anidada" in css
    assert ".pi-lista thead" not in css
    assert ".pi-lista-decisiones td" not in css


def test_estados_vacios_se_conservan():
    productos = _render("productos_sin_clics.html", **_ctx_productos(decisiones_producto=None))
    assert "Sin candidatos en este mercado." in productos
    assert "Sin impulsos en este mercado." in productos
    assert "Sin retiros abiertos." in productos
    assert "Todo vendió en los últimos 11 meses." in productos
    inertes = _render("inertes.html", **_ctx_inertes(items=[], totales={}, lotes=[]))
    assert "Sin keywords ni productos inertes: todo lo activo tiene visitas recientes." in inertes
    assert "Sin lotes de archivado todavía." in inertes


@pytest.mark.parametrize(
    "nombre,ctx",
    [
        ("productos_sin_clics.html", _ctx_productos()),
        ("inertes.html", _ctx_inertes()),
    ],
)
def test_sin_css_ni_js_inline(nombre, ctx):
    html = _render(nombre, **ctx)
    assert "<style" not in html
    assert 'style="' not in html
    assert "onclick=" not in html
