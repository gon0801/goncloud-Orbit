"""Regresion del rediseno UI de Detalle de ciclos y Donde poner el dinero.

Estas pruebas fijan lo que el usuario ve: selector de una plataforma por
vista, resumen, filas compactas y ausencia de CSS/JS inline. Fallan contra
la base del bloque 1 (0d7b2ad2) porque alli no existen ni la hoja
`analisis_detalle.css` ni el selector de plataforma en estas pantallas.
"""

from __future__ import annotations

from app import ui


def _html_ruido(**datos):
    base = {
        "pantalla": "ruido",
        "plataforma": "amazon_mx",
        "ciclos": [],
        "encogimiento": [],
        "antes_y_despues": None,
    }
    base.update(datos)
    return ui.templates.env.get_template("ruido.html").render(**base)


def _html_dinero(filas=None, total=None, **datos):
    base = {
        "pantalla": "donde-poner-el-dinero",
        "plataforma": "amazon_mx",
        "moneda": "MXN",
        "desde": "2026-07-06",
        "hasta": "2026-10-04",
        "filas": filas if filas is not None else [_fila_tipo()],
        "total": total
        or {
            "tipo": "",
            "gasto": "500",
            "pedidos": 50,
            "venta": "5000",
            "acos_pct": "10.0",
            "parte_del_gasto_pct": "100.0",
            "hojas": 10,
            "sin_ventas": False,
        },
        "hojas_sin_clasificar": 0,
        "target_acos_pct": "13.3",
        "clases_ajuste": ["presupuesto", "ajuste_ubicacion"],
        "por_ubicacion": [],
        "por_campana": [],
    }
    base.update(datos)
    return ui.templates.env.get_template("donde_poner_el_dinero.html").render(**base)


def _fila_tipo(**cambios):
    fila = {
        "tipo": "exact",
        "gasto": "10",
        "pedidos": 4,
        "venta": "100",
        "acos_pct": "10.0",
        "parte_del_gasto_pct": "2.0",
        "hojas": 2,
        "sin_ventas": False,
    }
    fila.update(cambios)
    return fila


def _fila_campana(**cambios):
    fila = {
        "campana_id": 7,
        "nombre": "Campana 7",
        "presupuesto_diario": "100",
        "gasto_medio_diario": "43.00",
        "uso_presupuesto_pct": "43.0",
        "estrategia": "solo_hacia_abajo",
        "ajustes_ubicacion": [["paginas_de_producto", 40]],
        "gasto_fuera_de_amazon": "25",
        "dias_al_tope_7d": 2,
        "avisos": [],
        "ajustes_regresables": [],
        "aviso_ajuste": None,
        "propuesta_temporada": None,
        "sugerencia_ubicacion": None,
    }
    fila.update(cambios)
    return fila


def test_ambas_pantallas_cargan_la_hoja_del_rediseno():
    ruido = _html_ruido()
    dinero = _html_dinero()
    for html in (ruido, dinero):
        assert "/static/css/analisis_detalle.css" in html
        assert "<style" not in html


def test_selector_de_una_plataforma_por_vista_enlazado_al_get_real():
    ruido = _html_ruido()
    dinero = _html_dinero()
    for html, ruta in (
        (ruido, "/ruido?plataforma=amazon_mx"),
        (dinero, "/donde-poner-el-dinero?plataforma=amazon_mx"),
    ):
        assert 'class="selector-plataforma-layout' in html
        assert "data-selector-plataforma" in html
        assert 'href="' + ruta + '"' in html
        assert 'aria-current="page"' in html
        otro = ruta.replace("amazon_mx", "amazon_us")
        assert 'href="' + otro + '"' in html


def test_ruido_usa_resumen_y_filas_compactas_con_etiqueta_semantica():
    html = _html_ruido(
        ciclos=[
            {
                "cycle_id": 7,
                "started_at": "2026-10-09T08:41:00+00:00",
                "decisiones": [{"motivo": "gasto_sin_venta", "nivel": "hoja", "count": 2}],
                "abstenciones": {"espera_precio": 1},
                "shadow": 3,
            }
        ],
        encogimiento=[
            {
                "hoja_id": 11,
                "nombre": "arras para boda",
                "campana": "Campana A",
                "bid_base": "0.35",
                "bid_hoy": "0.17",
                "razon": "0.4857",
                "moneda": "USD",
            }
        ],
    )
    assert 'class="analisis-resumen' in html
    assert 'class="analisis-fila' in html
    assert 'class="analisis-entidad' in html
    assert 'class="analisis-importe' in html
    assert 'class="chip-dx' in html
    assert "De práctica, no aplicadas: 3." in html
    assert "arras para boda" in html
    assert "<small data-dato-libre>Campana A</small>" in html
    assert "Quedó en 48.57 %" in html
    # La reduccion no se oculta: el panel de encogimiento nace abierto.
    assert html.count('<details class="analisis-panel superficie" open>') == 1
    assert html.index('<details class="analisis-panel superficie" open>') < html.index(
        "Cuánto bajó cada puja"
    )
    assert "/donde-poner-el-dinero" not in html


def test_ruido_conserva_sus_estados_vacios():
    html = _html_ruido()
    plano = " ".join(html.split())
    assert "Sin ciclos del motor en este mercado." in plano
    assert "Sin keywords ni productos con cambios de puja en los últimos 90 días." in plano
    assert "Sin fecha de encendido: todavía no hay comparación de antes y después." in plano


def test_dinero_muestra_el_total_real_y_la_meta_sin_inventar():
    html = _html_dinero()
    plano = " ".join(html.split())
    assert "500.00" in plano and "MXN" in plano
    assert "10.00 %" in plano
    assert "meta 13.30 %" in plano


def test_dinero_deja_las_tablas_para_escritorio_y_marca_las_etiquetas_moviles():
    html = _html_dinero(
        por_campana=[_fila_campana()],
        por_ubicacion=[
            {
                "ubicacion": "arriba_de_busqueda",
                "gasto": "10",
                "parte_del_gasto_pct": "50.0",
                "pedidos": 2,
                "clics": 10,
                "cpc": "1.00",
                "conversion_pct": "20.0",
                "acos_pct": "10.0",
                "gasta_sin_vender": False,
            }
        ],
    )
    assert "<table" in html
    assert 'data-etiqueta="Uso"' in html
    assert 'data-etiqueta="Estrategia"' in html
    assert 'data-etiqueta="Gasto"' in html
    assert 'tabindex="0"' in html
    assert 'role="region"' in html
    assert 'aria-label="Presupuesto por campaña"' in html
    assert "Cambiar presupuesto" in html


def test_plantillas_sin_css_ni_js_inline():
    for nombre in ("ruido.html", "donde_poner_el_dinero.html"):
        fuente = (ui._TEMPLATES_DIR / nombre).read_text(encoding="utf-8")
        assert "<style" not in fuente
        assert "style=" not in fuente
        assert "onclick=" not in fuente
        assert "<script>" not in fuente
