"""Regresion del rediseno de Reputacion y Envios (bloque 6B).

Fija el contrato visual y de comportamiento aprobado en los mockups, sin
tocar los contratos de API:

- El selector compartido de una plataforma por vista (bloque 1) encabeza
  ambas pantallas y conserva los filtros existentes en sus enlaces.
- En movil cada pantalla pierde la tabla/columnas y muestra filas
  compactas: entidad e indicador en la primera linea, contexto en la
  segunda, sin overflow horizontal.
- Los datos ausentes siguen siendo `—` y las etiquetas de diagnostico
  conservan su color semantico con tokens de dia y noche.
- Los filtros, la paginacion, las alertas, los estados vacios y el
  marcado que ya consumian otras pruebas se conservan.

Estas pruebas fallan contra `origin/ui-01-sistema-compartido-2` (base del
bloque 1) porque las pantallas aun no usan el selector ni el CSS propio.
"""

from __future__ import annotations

import datetime as dt
import re

import pytest

from app import ui

RAIZ = ui._TEMPLATES_DIR.parent


def _fuente(nombre: str) -> str:
    return (ui._TEMPLATES_DIR / nombre).read_text(encoding="utf-8")


def _css(nombre: str) -> str:
    ruta = RAIZ / "static" / "css" / nombre
    assert ruta.is_file(), f"falta {ruta}"
    return ruta.read_text(encoding="utf-8")


def _bloques_movil(css: str) -> list[str]:
    return re.findall(
        r"@media\s*\(\s*max-width:\s*40rem\s*\)\s*\{(?:[^{}]|\{[^{}]*\})*\}",
        css,
    )


def _sin_inline(html: str) -> None:
    assert not re.findall(r"\sstyle=|\son\w+=|<style", html)
    for etiqueta in re.findall(r"<script[^>]*>", html):
        if "src=" in etiqueta:
            continue
        assert 'type="application/json"' in etiqueta, etiqueta


# ---------------------------------------------------------------------------
# Contrato de plantillas y CSS (sin base de datos)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("plantilla", "css"),
    [("reputacion.html", "reputacion.css"), ("envios.html", "envios.css")],
)
def test_pantallas_enlazan_su_css_externo_y_usan_el_selector(plantilla, css):
    fuente = _fuente(plantilla)
    assert f"/static/css/{css}" in fuente
    assert "selector-plataforma-layout" in fuente
    assert "_selector_plataforma.html" in fuente
    # CSP default-src 'self': nada de estilo ni JS inline.
    assert "<style" not in fuente


def test_css_reputacion_movil_compacta_y_sin_tabla():
    css = _css("reputacion.css")
    bloques = _bloques_movil(css)
    assert bloques, "falta el bloque movil de reputacion (40rem)"
    bloque = bloques[0]
    assert ".tabla-reputacion" in bloque and "display: none" in bloque
    assert "overflow-wrap: anywhere" in css
    # La fila compacta comparte el componente del bloque 1.
    assert ".fila-compacta" in css or "fila-compacta" in _fuente("reputacion.html")
    # Tokens canonicos: la pagina hereda dia y noche de dashboard.css.
    for token in ("var(--surface)", "var(--line)", "var(--ink)", "var(--muted)"):
        assert token in css, token


def test_css_envios_movil_reordena_la_tarjeta_y_oculta_columnas():
    css = _css("envios.css")
    bloques = _bloques_movil(css)
    assert bloques, "falta el bloque movil de envios (40rem)"
    bloque = bloques[0]
    assert ".envio-encabezado" in bloque and "display: none" in bloque
    assert "grid-template-columns" in bloque
    assert "overflow-wrap: anywhere" in css
    for token in ("var(--surface)", "var(--line)", "var(--ink)", "var(--muted)"):
        assert token in css, token


def test_css_envios_ventanas_intermedias_no_recortan_paquetes():
    """Con barra lateral y rail, a 1024 px el panel solo tiene ~532 px: las
    cuatro columnas pedian ~814 px y la tarjeta recorta la columna Paquete
    (`overflow: hidden` de `.tarjeta-lista`), ocultando guia y transportista.
    La tarjeta debe bajar de columnas por el ancho del panel, no solo por el
    viewport movil."""
    css = _css("envios.css")
    assert "container-type: inline-size" in css
    umbral = re.search(r"@container\s+envios-lista\s*\(max-width:\s*(\d+)px\)", css)
    assert umbral, "falta el container query del panel de envios"
    assert int(umbral.group(1)) > 640, "el umbral debe cubrir ventanas intermedias"
    # La variante intermedia usa dos columnas y reordena la tarjeta.
    tramo = css[umbral.start() :]
    assert "grid-template-columns" in tramo
    assert '"pedido estado"' in tramo and '"producto producto"' in tramo
    assert ".envio-paquete { grid-area: paquete; }" in tramo


# ---------------------------------------------------------------------------
# Reputacion renderizada (sin Postgres)
# ---------------------------------------------------------------------------


def _resumen_fabricado() -> dict:
    return {
        "listings": [
            {
                "platform": "meli",
                "external_id": "MLM1",
                "rating": 4.3,
                "review_count": 412,
                "tendencia": "baja",
                "estado_fuente": "ok",
                "texto": "verificado",
                "url": None,
                "metric_date": "2026-09-06",
            },
            {
                "platform": "amazon_mx",
                "external_id": "B0X",
                "rating": None,
                "review_count": None,
                "tendencia": "sin-dato",
                "estado_fuente": "sin-datos",
                "texto": "sin-verificar",
                "url": "https://www.amazon.com.mx/dp/B0X",
                "metric_date": "2026-09-06",
            },
        ],
        "cuenta_meli": {
            "metric_date": "2026-09-06",
            "level_id": "5_green",
            "power_seller": "platinum",
            "disputas_total": 41,
            "disputas_abiertas": 3,
        },
        "preguntas_pendientes": [
            {
                "external_id": "MLM1",
                "question_external_id": "Q1",
                "texto": "texto?",
                "asked_at": "2026-09-08T08:00:00+00:00",
                "observed_at": "2026-09-08T08:00:00+00:00",
            }
        ],
        "total_pendientes": 1,
        "alertas_abiertas": [
            {
                "tipo": "caida_rating",
                "severidad": "critica",
                "platform": "meli",
                "external_id": "MLM1",
                "mensaje": "bajo a 4.3",
                "created_at": "2026-09-06T04:10:00",
            }
        ],
        "total_alertas": 1,
        "reviews_recientes": [
            {
                "external_id": "MLM1",
                "review_external_id": "RV1",
                "rating": 2,
                "titulo": "titulo",
                "texto": None,
                "published_at": "2026-09-06T10:00:00",
            }
        ],
        "amazon_texto": "sin-verificar",
        "kpi_rating_meli": {"promedio": 4.3, "n": 1},
        "kpi_reviews_meli": {"total": 412},
        "alertas_por_severidad": {"critica": 1, "aviso": 0, "info": 0},
    }


def _render_reputacion(filtros=None) -> str:
    ahora = dt.datetime(2026, 9, 8, 12, 0, tzinfo=dt.UTC)
    return ui.templates.env.get_template("reputacion.html").render(
        pantalla="reputacion",
        resumen=_resumen_fabricado(),
        ahora=ahora,
        filtros=filtros or {"q": None, "plataforma": None, "tendencia": None},
    )


def test_reputacion_render_selector_y_lista_movil():
    html = _render_reputacion()
    assert 'class="selector-plataforma-layout"' in html
    assert "data-selector-plataforma" in html
    assert "data-selector-trigger" in html and "data-selector-hoja" in html
    # Rail con una entrada por plataforma mas la vista completa.
    for href in (
        'href="/reputacion"',
        'href="/reputacion?plataforma=meli"',
        'href="/reputacion?plataforma=amazon_mx"',
        'href="/reputacion?plataforma=amazon_us"',
    ):
        assert href in html, href
    # Tabla de escritorio y filas compactas de movil conviven.
    assert "tabla-reputacion" in html
    assert "rep-lista-movil" in html and "fila-compacta" in html
    # La jerarquia conserva alertas antes de listings.
    assert html.index("Alertas abiertas") < html.index("Listings")
    # Datos ausentes como —, nunca 0 inventado.
    assert "Sin datos" in html or "—" in html
    _sin_inline(html)


def test_reputacion_selector_preserva_filtros_y_marca_la_actual():
    html = _render_reputacion({"q": "MLM", "plataforma": "meli", "tendencia": "baja"})
    assert 'href="/reputacion?plataforma=meli&amp;q=MLM&amp;tendencia=baja"' in html
    meli = re.search(r'<a href="/reputacion\?plataforma=meli[^"]*"[^>]*>', html)
    assert meli is not None and "seleccionada" in meli.group(0)
    assert 'aria-current="page"' in meli.group(0)
    todas = re.search(r'<a href="/reputacion\?q=MLM[^"]*"[^>]*>', html)
    assert todas is not None and "seleccionada" not in todas.group(0)


def test_reputacion_movil_muestra_la_fecha_del_dato():
    """La tabla (unica con `metric_date`) se oculta en movil: la fila compacta
    debe decir de cuando son los datos para que no parezcan actuales."""
    html = _render_reputacion()
    filas = re.findall(
        r'<article class="fila-compacta rep-fila-movil"[^>]*>(.*?)</article>', html, re.S
    )
    assert filas, "faltan las filas compactas de movil"
    assert "dato del 6 sep" in filas[0]


# ---------------------------------------------------------------------------
# Envios renderizados con la semilla real de la API
# ---------------------------------------------------------------------------


def _db_envios():
    from test_api_envios import _base, _siembra  # noqa: PLC0415

    return _base, _siembra


def test_envios_render_selector_y_conserva_lista_y_paginacion(monkeypatch):
    from test_api_envios import ORDEN_TODOS  # noqa: PLC0415

    _base, _siembra = _db_envios()
    with _base(monkeypatch) as (conn, cliente):
        _siembra(conn)
        conn.execute("SET ROLE app_read")
        resp = cliente.get("/envios?vista=todos&plataforma=&tipo=&estado=&q=")
        assert resp.status_code == 200, resp.text
        html = resp.text

        assert 'class="selector-plataforma-layout"' in html
        assert "data-selector-plataforma" in html
        for href in (
            'href="/envios?vista=todos"',
            'href="/envios?vista=todos&amp;plataforma=amazon_mx"',
            'href="/envios?vista=todos&amp;plataforma=amazon_us"',
            'href="/envios?vista=todos&amp;plataforma=meli"',
        ):
            assert href in html, href

        # El orden y el marcado de tarjetas no cambian con el rediseno.
        assert re.findall(r'data-envio="([^"]+)"', html) == ORDEN_TODOS
        # Fila compacta movil: pedido e indicador en la primera linea.
        assert "envio-tarjeta" in html
        assert "envio-indicador" in html and "envio-plazo" in html
        assert html.count("envio-tarjeta") == len(ORDEN_TODOS)
        # Filtros y paginacion conservados.
        assert 'name="tipo"' in html and 'name="estado"' in html and 'name="q"' in html
        assert 'aria-label="Vistas"' in html
        assert "página 1 de 1" in html
        assert resp.headers["content-security-policy"] == "default-src 'self'"
        _sin_inline(html)


def test_envios_selector_filtra_por_plataforma_conservando_la_vista(monkeypatch):
    from test_api_envios import _base, _siembra  # noqa: PLC0415

    with _base(monkeypatch) as (conn, cliente):
        _siembra(conn)
        conn.execute("SET ROLE app_read")
        html = cliente.get("/envios?vista=todos&plataforma=meli").text
        refs = re.findall(r'data-envio="([^"]+)"', html)
        assert refs, "la vista filtrada no tiene envios"
        assert all(ref.startswith("4400") for ref in refs), refs
        # La plataforma activa queda marcada y conserva la vista.
        assert re.search(
            r'<a href="/envios\?vista=todos&amp;plataforma=meli"[^>]*seleccionada', html
        )
        # El enlace a "todas" quita la plataforma sin perder la vista.
        assert 'href="/envios?vista=todos"' in html

        vacio = cliente.get("/envios?q=no-existe-9q2x").text
        assert "Sin envíos con esta vista y estos filtros." in vacio


def _tarjeta_html(html: str, ref: str) -> str:
    hallado = re.search(
        rf'<article class="envio-tarjeta" data-envio="{ref}".*?</article>', html, re.S
    )
    assert hallado, f"falta la tarjeta de {ref}"
    return hallado.group(0)


def _texto(fragmento: str) -> str:
    return " ".join(re.sub(r"<[^>]+>", " ", fragmento).split())


def _plazo(html: str, ref: str) -> str:
    hallado = re.search(
        r'<div class="envio-plazo[^"]*"[^>]*>(.*?)</div>', _tarjeta_html(html, ref), re.S
    )
    assert hallado, f"falta el plazo de {ref}"
    return _texto(hallado.group(1))


def _detalle(html: str, ref: str) -> str:
    hallado = re.search(
        r'<details class="envio-detalle">(.*?)</details>', _tarjeta_html(html, ref), re.S
    )
    assert hallado, f"falta el detalle de {ref}"
    return _texto(hallado.group(1))


def test_envios_plazo_destaca_el_que_corre_en_el_estado(monkeypatch):
    """`fecha_limite` usa despacho solo antes de salir y entrega en ruta. La
    tarjeta elegia por presencia de fecha y destacaba un despacho viejo junto
    a una alerta de entrega; el historico debe quedar solo en el detalle."""
    from test_api_envios import AHORA, D, H, _base, _corrida, _meli  # noqa: PLC0415

    from app.envios.store import guardar  # noqa: PLC0415

    with _base(monkeypatch) as (conn, cliente):
        run = _corrida(conn, "envios_meli", "meli", 1 * H)
        en_ruta = _meli(
            "900",
            "1900",
            "shipped",
            despachar_antes_de=AHORA - 7 * D,
            entrega_limite_el=AHORA - 1 * D,
            entrega_prometida_el=AHORA - 2 * D,
            pedido_creado_el=AHORA - 5 * D,
        )
        sin_plazo = _meli(
            "901",
            "1901",
            "shipped",
            "waiting_for_withdrawal",
            despachar_antes_de=AHORA - 7 * D,
            entrega_limite_el=AHORA - 1 * D,
            pedido_creado_el=AHORA - 5 * D,
        )
        guardar(conn, [en_ruta, sin_plazo], observed_at=AHORA - H, run_id=run)
        conn.execute("SET ROLE app_read")
        html = cliente.get("/envios?vista=todos").text

        plazo = _plazo(html, "900")
        assert "Entrega límite" in plazo
        assert "Despachar antes de" not in plazo
        # El historico sigue disponible en el detalle.
        assert "Despachar antes de" in _detalle(html, "900")

        # Estado sin plazo corriendo: ninguna fecha historica se destaca.
        plazo_sin = _plazo(html, "901")
        assert "Sin plazo activo" in plazo_sin
        assert "Entrega límite" not in plazo_sin
        assert "Despachar antes de" not in plazo_sin
