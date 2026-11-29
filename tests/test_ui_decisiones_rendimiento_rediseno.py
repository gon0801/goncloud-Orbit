"""Rediseno UI de Decisiones y Rendimiento/Contribucion (bloque 5).

Pruebas de comportamiento sobre el HTML real de las rutas: la jerarquia nueva
(conteos, cabecera de columnas, fila compacta, selector de plataforma y una
plataforma visible por vista) sin tocar los contratos ni los datos.
"""

from __future__ import annotations

import re
from pathlib import Path

from fastapi.testclient import TestClient

from app import ui
from app.api import _conexion_lectura
from app.dashboard_pagina import PageWindow
from app.main import app

_DECISIONES = "/decisiones"
_CONTRIBUCION = "/contribucion"
_RAIZ = Path(ui.__file__).resolve().parent


def _decision(
    ident: int,
    kind: str,
    *,
    entidad: str,
    campana: str = "Campana A",
    motivo: str = "motivo",
    viejo: str | None = None,
    nuevo: str | None = None,
    search_term: str | None = None,
) -> dict:
    return {
        "id": ident,
        "ad_entity_id": ident + 100,
        "kind": kind,
        "entidad": entidad,
        "campana": campana,
        "motivo_es": motivo,
        "old_value": viejo,
        "new_value": nuevo,
        "value_currency": "USD" if viejo is not None else None,
        "target_acos_pct_usado": "25.00",
        "decided_at": "2026-11-28T16:16:00+00:00",
        "search_term": search_term,
        "evidencia_v2": None,
        "harvest_job": None,
    }


def _decisiones_html(monkeypatch, ruta: str = _DECISIONES) -> str:
    items = [
        _decision(1, "bid", entidad="arras para boda", viejo="1.00", nuevo="0.88"),
        _decision(2, "bid", entidad="wedding coin", viejo="0.88", nuevo="1.10"),
        _decision(3, "pause", entidad="B0B36NHWY5", motivo="Producto sin ventas"),
        _decision(4, "pause", entidad="B0CKB2413S", motivo="Producto sin ventas"),
        _decision(5, "negative", entidad="zapato blanco", search_term="zapato blanco"),
        _decision(6, "harvest", entidad="arras para boda"),
    ]
    monkeypatch.setattr(
        ui.dash,
        "decisiones_pagina",
        lambda conn, page=1, page_size=50, tipo="todas", q=None: (
            items,
            PageWindow.desde_total(total=len(items), page=page, page_size=page_size),
        ),
    )
    monkeypatch.setattr(
        ui.dash,
        "decisiones_conteos",
        lambda conn, q=None: {
            "todas": 6,
            "pausa": 2,
            "puja_sube": 1,
            "puja_baja": 1,
            "negativo": 1,
            "captura": 1,
        },
    )
    app.dependency_overrides[_conexion_lectura] = lambda: None
    try:
        resp = TestClient(app).get(ruta)
    finally:
        app.dependency_overrides.pop(_conexion_lectura, None)
    assert resp.status_code == 200, resp.text
    return resp.text


def _item(nombre: str, moneda: str, sin_halo: str | None, con_halo: str | None) -> dict:
    return {
        "ad_entity_id": 1,
        "nombre": nombre,
        "contrib_sin_halo": sin_halo,
        "contrib_con_halo": con_halo,
        "moneda": moneda,
        "metric_date_from": "2026-05-28",
        "metric_date_to": "2026-08-16",
        "fx_source": None,
        "motivo_ausencia": None if sin_halo is not None else "sin precio",
        "etiqueta": "contribucion pre-cargos · no decisoria",
    }


def _contribucion_html(monkeypatch, ruta: str = _CONTRIBUCION) -> str:
    payload = {
        "plataformas": {
            "amazon_mx": {
                "ventana": {"desde": "2026-05-28", "hasta": "2026-08-16"},
                "filas": [_item("Camp MX", "MXN", "26.0000", "50.0000")],
            },
            "amazon_us": {
                "ventana": {"desde": "2026-05-28", "hasta": "2026-08-16"},
                "filas": [_item("Camp US", "USD", None, None)],
            },
        }
    }
    monkeypatch.setattr(ui.dash, "contribucion_campanas", lambda conn: payload)
    app.dependency_overrides[_conexion_lectura] = lambda: None
    try:
        resp = TestClient(app).get(ruta)
    finally:
        app.dependency_overrides.pop(_conexion_lectura, None)
    assert resp.status_code == 200, resp.text
    return resp.text


def _tag_por_id(html: str, ident: str) -> str:
    encontrados = re.findall(rf'<article[^>]*id="{re.escape(ident)}"[^>]*>', html)
    assert len(encontrados) == 1, f"falta una sola tarjeta {ident}"
    return encontrados[0]


# ---------------------------------------------------------------------------
# Decisiones
# ---------------------------------------------------------------------------


def test_decisiones_muestra_los_cinco_conteos_de_la_pagina(monkeypatch):
    html = _decisiones_html(monkeypatch)
    assert "En esta página" in html
    for etiqueta in ("Pausas", "Pujas subidas", "Pujas bajadas", "Negativos", "Capturas"):
        assert etiqueta in html, etiqueta
    assert html.count("en esta página") == 5


def test_decisiones_tiene_cabecera_de_columnas_y_fila_compacta(monkeypatch):
    html = _decisiones_html(monkeypatch)
    assert 'class="decisiones-tabla-cab"' in html
    assert "Entidad y motivo" in html
    # Entidad e importe viajan juntos para que en movil compartan la 1a linea.
    fila = re.search(r'<div class="decisiones-fila">.*?</div>\s*</div>', html, re.S)
    assert fila is not None
    principal = re.search(r'class="decisiones-principal">(.*?)</div>', fila.group(0), re.S)
    assert principal is not None
    assert "decisiones-entidad" in principal.group(1)
    assert "decisiones-bid" in principal.group(1)


def test_decisiones_no_colorea_los_importes(monkeypatch):
    html = _decisiones_html(monkeypatch)
    assert "decisiones-bid-sube" not in html
    assert "decisiones-bid-baja" not in html
    # El color semantico vive en la etiqueta del tipo de decision.
    assert "chip-tipo-puja-baja" in html
    assert "chip-tipo-puja-sube" in html


def test_decisiones_conserva_filtros_y_paginador(monkeypatch):
    html = _decisiones_html(monkeypatch, f"{_DECISIONES}?tipo=puja_baja&q=arras")
    assert 'class="decisiones-filtros' in html
    activa = re.search(r'class="seg-btn[^"]*"[^>]*aria-pressed="true"[^>]*>([^<]+)', html)
    assert activa is not None and "Pujas" in activa.group(1)
    assert 'name="q"' in html and 'value="arras"' in html
    assert 'name="tipo" value="puja_baja"' in html
    assert "paginador-decisiones" in html
    assert "página 1 de 1" in html


def test_decisiones_agrupa_pausas_y_negativos(monkeypatch):
    html = _decisiones_html(monkeypatch)
    assert 'class="decisiones-dia' in html
    assert "decisiones-dia-cab" in html
    assert 'class="decisiones-grupo"' in html


# ---------------------------------------------------------------------------
# Rendimiento / Contribucion
# ---------------------------------------------------------------------------


def test_contribucion_usa_selector_de_plataforma_compartido(monkeypatch):
    html = _contribucion_html(monkeypatch)
    assert 'class="selector-plataforma-layout"' in html
    assert "data-selector-plataforma" in html
    rail = html.split('class="selector-plataforma-rail"', 1)[1].split("</nav>", 1)[0]
    assert "amazon_mx" in rail and "amazon_us" in rail
    assert "?plataforma=amazon_mx" in rail
    assert "?plataforma=amazon_us" in rail
    assert 'aria-current="page"' in rail
    assert "data-selector-trigger" in html


def test_contribucion_muestra_una_plataforma_por_vista(monkeypatch):
    por_defecto = _contribucion_html(monkeypatch)
    assert "hidden" not in _tag_por_id(por_defecto, "contribucion-card-amazon_mx")
    assert "hidden" in _tag_por_id(por_defecto, "contribucion-card-amazon_us")

    us = _contribucion_html(monkeypatch, f"{_CONTRIBUCION}?plataforma=amazon_us")
    assert "hidden" in _tag_por_id(us, "contribucion-card-amazon_mx")
    assert "hidden" not in _tag_por_id(us, "contribucion-card-amazon_us")

    # Un valor desconocido cae en la primera plataforma, como el filtro de tipo.
    desconocida = _contribucion_html(monkeypatch, f"{_CONTRIBUCION}?plataforma=nadie")
    assert "hidden" not in _tag_por_id(desconocida, "contribucion-card-amazon_mx")


def test_contribucion_conserva_monedas_separadas_y_ausencia(monkeypatch):
    html = _contribucion_html(monkeypatch)
    assert "MXN" in html and "USD" in html
    assert "Sin campañas con actividad madura" not in html
    filas = re.findall(r'class="tarjeta contribucion-tarjeta(?:\s[^"]*)?"', html)
    assert len(filas) == 2, "el drive de verificacion cuenta dos tarjetas"

    # La ausencia se ve al abrir la plataforma que no tiene dato, como guion.
    us = _contribucion_html(monkeypatch, f"{_CONTRIBUCION}?plataforma=amazon_us")
    assert "—" in us and "sin precio" in us
    assert "0.0000" not in us


def test_contribucion_sin_estilos_inline_ni_js_inline(monkeypatch):
    html = _contribucion_html(monkeypatch)
    assert "style=" not in html
    assert "<style" not in html
    assert re.search(r"<script(?![^>]*(?:\bsrc=|application/json))[^>]*>", html) is None
    assert "onclick=" not in html


def test_css_movil_compacto_y_tema_noche_en_ambas_pantallas():
    decisiones = (_RAIZ / "static" / "css" / "decisiones.css").read_text(encoding="utf-8")
    contribucion = (_RAIZ / "static" / "css" / "contribucion.css").read_text(encoding="utf-8")

    assert 'html[data-tema="noche"]' in decisiones
    assert 'html[data-tema="noche"]' in contribucion

    # La fila compacta entra desde 60rem: a 768 px la barra lateral sigue
    # visible y la entidad perderia su columna con el grid de escritorio.
    bloque_dec = re.search(
        r"@media\s*\(\s*max-width:\s*60rem\s*\)\s*\{(?:[^{}]|\{[^{}]*\})*\}",
        decisiones,
    )
    assert bloque_dec is not None, "Decisiones necesita el corte de 60rem"
    assert "display: flex" in bloque_dec.group(0)
    assert ".decisiones-tabla-cab { display: none; }" in bloque_dec.group(0)

    bloque_contrib = re.search(
        r"@media\s*\(\s*max-width:\s*40rem\s*\)\s*\{(?:[^{}]|\{[^{}]*\})*\}",
        contribucion,
    )
    assert bloque_contrib is not None, "Contribucion necesita el corte movil de 40rem"
    assert "display: grid" in bloque_contrib.group(0)
    assert "min-width: 0" in bloque_contrib.group(0)


def test_contribucion_sin_js_conserva_enlaces_y_escala_movil(monkeypatch):
    html = _contribucion_html(monkeypatch)
    noscript = html.split('class="contribucion-noscript"', 1)[1].split("</nav>", 1)[0]
    assert "?plataforma=amazon_mx" in noscript
    assert "?plataforma=amazon_us" in noscript
    assert 'aria-current="page"' in noscript
    assert 'class="contribucion-escala-movil"' in html
    escala = html.split('class="contribucion-escala-movil"', 1)[1].split("</div>", 1)[0]
    assert "contribucion-eje-max" in escala
    assert "contribucion-eje-cero" in escala


def test_css_grupos_desplegados_no_se_aplanan_en_escritorio():
    """Regresion ai-review: `display: contents` solo aplana la fila del grid.
    El detalle de un grupo (cuerpo + lado) conserva sus dos bloques."""
    css = (_RAIZ / "static" / "css" / "decisiones.css").read_text(encoding="utf-8")
    bloque = re.search(r"([^{}]+)\{[^}]*display:\s*contents;[^}]*\}", css)
    assert bloque is not None, "falta el bloque que aplana la fila"
    selectores = [s.strip() for s in bloque.group(1).split(",") if s.strip()]
    assert selectores
    assert all(s.startswith(".decisiones-fila >") for s in selectores), selectores
    # Ninguna regla global vuelve a aplanar cuerpo/principal/lado.
    assert re.search(r"^\s*\.decisiones-cuerpo\s*,", css, re.M) is None
    for regla in (
        r"\.decisiones-grupo-item \.decisiones-cuerpo \{[^}]*display:\s*flex",
        r"\.decisiones-grupo-item \.decisiones-principal \{[^}]*display:\s*flex",
        r"\.decisiones-grupo-item \.decisiones-lado \{[^}]*display:\s*flex",
    ):
        assert re.search(regla, css), regla
    # El corte compacto debe volver a declarar los mismos selectores acotados:
    # si no, el `display: contents` de escritorio ganaria por especificidad.
    compacto = re.search(
        r"@media\s*\(\s*max-width:\s*60rem\s*\)\s*\{(?:[^{}]|\{[^{}]*\})*\}",
        css,
    )
    assert compacto is not None
    assert ".decisiones-fila > .decisiones-cuerpo { display: flex;" in compacto.group(0)
    assert ".decisiones-fila > .decisiones-lado { display: flex;" in compacto.group(0)
