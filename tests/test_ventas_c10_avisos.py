"""VENTAS 01 C.10: los avisos dicen solo lo que de verdad falta.

- Totales MXN: que MeLi no publique ordenes no es una falta de dias; el aviso
  de cobertura incompleta solo sale cuando falta gasto, ventas o clics, y dice
  cual.
- Datos diarios: el asterisco de las fechas inmaduras se explica junto a la
  tabla.
- Contribucion: el aviso que sale en todas las filas se dice una vez arriba;
  lo que es de una fila o de algunas se queda en su fila.
"""

from __future__ import annotations

import re

from test_dashboard_resumen import HOY, UN_DIA, _bloque, _dia
from test_ui_contribucion import _contribucion_html_fakeado, _fila_de
from test_ui_resumen_a2 import _ctx_con_canales
from test_ventas_c9_jerga import _visible

from app import dashboard_resumen as resumen
from app import ui
from app.etiquetas import PRECIO_MIN_MULTILISTING


def _render_resumen(contexto: dict) -> str:
    return ui.templates.env.get_template("resumen.html").render(**contexto)


def test_totales_mxn_completos_aunque_meli_no_publique_ordenes():
    amazon = _bloque(
        "MXN",
        [_dia(HOY - UN_DIA, "10.0000", "100.0000", 2, 1) for _ in range(1)],
        1,
    )
    meli = _bloque("MXN", [_dia(HOY - UN_DIA, "5.0000", "20.0000", 1)], 1)
    grupo = resumen.totales_por_moneda({"amazon_mx": amazon, "meli": meli}, resumen.CANALES)[0]
    assert grupo["orders"] is None
    assert grupo["completo"] is True
    assert grupo["faltan"] == []
    assert grupo["faltan_texto"] == ""


def test_totales_mxn_dicen_que_falta_cuando_falta_un_dia_de_gasto():
    amazon = _bloque(
        "MXN",
        [
            _dia(HOY - 2 * UN_DIA, "10.0000", "100.0000", 2, 1),
            _dia(HOY - UN_DIA, None, "100.0000", 2, 1),
        ],
        2,
    )
    meli = _bloque(
        "MXN",
        [
            _dia(HOY - 2 * UN_DIA, "5.0000", "20.0000", 1),
            _dia(HOY - UN_DIA, "5.0000", "20.0000", 1),
        ],
        2,
    )
    grupo = resumen.totales_por_moneda({"amazon_mx": amazon, "meli": meli}, resumen.CANALES)[0]
    assert grupo["completo"] is False
    assert grupo["faltan"] == ["gasto"]
    assert grupo["faltan_texto"] == "gasto"


def test_pagina_totales_mxn_dice_cobertura_completa_sin_faltas_de_meli():
    contexto = _ctx_con_canales()
    contexto["contrato"]["totales_por_moneda"][0].update(
        {
            "completo": True,
            "cobertura": {"cost": True, "ad_revenue": True, "clicks": True, "orders": True},
            "faltan": [],
            "faltan_texto": "",
        }
    )
    html = _render_resumen(contexto)
    visible = _visible(html)
    assert "cobertura completa" in visible
    assert "faltan días" not in visible
    assert "cobertura incompleta" not in visible


def test_pagina_totales_dice_que_falta_cuando_falta():
    contexto = _ctx_con_canales()
    contexto["contrato"]["totales_por_moneda"][0].update(
        {
            "completo": False,
            "faltan": ["gasto", "ventas"],
            "faltan_texto": "gasto, ventas",
        }
    )
    html = _render_resumen(contexto)
    visible = _visible(html)
    assert "faltan días de gasto, ventas" in visible
    assert "cobertura incompleta" not in visible


def test_datos_diarios_explica_el_asterisco_junto_a_la_tabla():
    html = _render_resumen(_ctx_con_canales())
    nota = re.search(r"data-nota-inmaduro[^>]*>(.*?)</p>", html, re.S)
    assert nota is not None, "falta la explicacion del asterisco"
    texto = re.sub(r"<[^>]+>", "", nota.group(1))
    assert texto.startswith("* Día que todavía puede cambiar")
    assert "sigue sumando ventas y ajustando el gasto" in texto
    assert "28 oct" in texto
    # El asterisco de la fecha es el que la nota explica.
    assert ">28 oct *<" in html


def _payload_contribucion(mx_items: list[dict]) -> dict:
    return {
        "plataformas": {
            "amazon_mx": {
                "ventana": {"desde": "2026-05-28", "hasta": "2026-08-16"},
                "filas": mx_items,
            },
            "amazon_us": {
                "ventana": {"desde": "2026-05-28", "hasta": "2026-08-16"},
                "filas": [],
            },
        }
    }


def _item(nombre: str, **extra) -> dict:
    base = {
        "ad_entity_id": 1,
        "nombre": nombre,
        "contrib_sin_halo": "10.0000",
        "contrib_con_halo": "20.0000",
        "moneda": "MXN",
        "metric_date_from": "2026-05-28",
        "metric_date_to": "2026-08-16",
        "fx_source": None,
        "motivo_ausencia": None,
        "precio_min_multilisting": False,
    }
    base.update(extra)
    return base


def test_contribucion_aviso_repetido_se_dice_una_vez_arriba(monkeypatch):
    filas = [
        _item("Camp A", fx_source="nearest_prior", precio_min_multilisting=True),
        _item("Camp B", fx_source="nearest_prior", precio_min_multilisting=True),
    ]
    html = _contribucion_html_fakeado(monkeypatch, _payload_contribucion(filas))
    avisos = re.search(r"data-avisos-generales>(.*?)</ul>", html, re.S)
    assert avisos is not None
    bloque = re.sub(r"<[^>]+>", " ", avisos.group(1))
    assert "Tipo de cambio aproximado" in bloque
    assert PRECIO_MIN_MULTILISTING in bloque
    assert html.count("Tipo de cambio aproximado") == 1
    assert html.count(PRECIO_MIN_MULTILISTING) == 1
    for nombre in ("Camp A", "Camp B"):
        fila = _fila_de(html, nombre)
        assert "Tipo de cambio aproximado" not in fila
        assert PRECIO_MIN_MULTILISTING not in fila


def test_contribucion_aviso_de_una_sola_fila_se_queda_en_su_fila(monkeypatch):
    filas = [
        _item("Camp A", fx_source="nearest_prior"),
        _item("Camp B"),
    ]
    html = _contribucion_html_fakeado(monkeypatch, _payload_contribucion(filas))
    assert "data-avisos-generales" not in html
    assert "Tipo de cambio aproximado" in _fila_de(html, "Camp A")
    assert "Tipo de cambio aproximado" not in _fila_de(html, "Camp B")


def test_contribucion_motivo_repetido_sube_y_el_propio_se_queda(monkeypatch):
    mismo = "catalogo parcial"
    filas = [
        _item("Camp A", motivo_ausencia=mismo),
        _item("Camp B", motivo_ausencia=mismo),
    ]
    html = _contribucion_html_fakeado(monkeypatch, _payload_contribucion(filas))
    avisos = re.search(r"data-avisos-generales>(.*?)</ul>", html, re.S)
    assert avisos is not None
    assert "Parte de su gasto sin cifra: catalogo parcial" in avisos.group(1)
    assert "Parte de su gasto sin cifra" not in _fila_de(html, "Camp A")

    distintos = [
        _item("Camp A", motivo_ausencia="catalogo parcial"),
        _item("Camp B", motivo_ausencia="sin mezcla en el libro"),
    ]
    html = _contribucion_html_fakeado(monkeypatch, _payload_contribucion(distintos))
    assert "data-avisos-generales" not in html
    assert "catalogo parcial" in _fila_de(html, "Camp A")
    assert "sin mezcla en el libro" in _fila_de(html, "Camp B")
