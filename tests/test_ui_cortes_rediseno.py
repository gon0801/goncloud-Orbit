"""Regresion del rediseno v3 de Propuestas (`/cortes` y `/propuestas`).

Estas pruebas describen lo que el usuario ve y usa, no la forma interna del
template: panel con conteo y grupos Crece/Recorta, filas compactas en movil,
divulgacion progresiva del veto y del token, y los hooks que cablea
`cortes.js`. El contrato de datos de la pantalla no cambia.
"""

import re
from pathlib import Path

from app import ui

_CSS = Path(ui.__file__).resolve().parent / "static" / "css" / "cortes.css"


def _item(**cambios):
    item = {
        "id": 11,
        "plataforma": "amazon_us",
        "familia": "entity_cut",
        "kind": "pause",
        "ad_entity_id": 3,
        "external_id": "9201",
        "nombre": "zapato",
        "search_term": None,
        "estado": "pending_veto",
        "modo": "live",
        "vence_el": "2026-09-25T12:00:00+00:00",
        "encolado_at": "2026-08-26T12:00:00+00:00",
        "decision_id": 99,
        "etiqueta": "Apagar palabra",
        "direccion": "recorta",
        "efecto_rechazo": "Rechazar: la palabra NO se apagara (seguira gastando)",
        "indicador": None,
    }
    item.update(cambios)
    return item


def _ctx():
    return {
        "pantalla": "cortes",
        "items": [
            _item(id=11),
            _item(
                id=12,
                familia="term_cut",
                kind="negative",
                search_term="zapato blanco",
                etiqueta="Bloquear busqueda",
                efecto_rechazo="Rechazar: la busqueda NO se bloqueara",
            ),
            _item(
                id=13,
                familia="term_cut",
                kind="harvest",
                etiqueta="Capturar termino que vende",
                direccion="crece",
                efecto_rechazo="Rechazar: la palabra NO se creara",
                indicador={
                    "ordenes": 2,
                    "ingreso": "203.2000",
                    "clics": 63,
                    "moneda": "USD",
                },
            ),
            _item(
                id=14,
                kind="pause",
                modo="shadow",
                etiqueta="Apagar palabra",
                search_term="tenis de practica",
            ),
        ],
        "bloqueos_jev": {
            "interruptor": True,
            "plataformas": [
                {
                    "plataforma": "amazon_us",
                    "pausada": False,
                    "aprobados": 0,
                    "muestra": 0,
                    "porcentaje": 0,
                    "propuestas": [
                        {
                            "senal_id": "sig-1",
                            "termino": "zapato blanco",
                            "grupo": "Grupo A",
                            "campana": "Campana A",
                            "gasto": "12.5000",
                            "moneda": "USD",
                            "clics": 9,
                            "frase": "Es del catalogo y no convierte.",
                        }
                    ],
                }
            ],
            "bloqueos": [],
        },
        "bloqueos_disponibles": True,
    }


def _render(ctx):
    return ui.templates.env.get_template("cortes.html").render(**ctx)


def _bloque_media(css, medida):
    bloques = re.findall(
        r"@media\s*\(\s*max-width:\s*" + re.escape(medida) + r"\s*\)\s*\{((?:[^{}]|\{[^{}]*\})*)\}",
        css,
    )
    return "\n".join(bloques)


def test_cortes_carga_css_dedicado_sin_inline_por_csp():
    """El rediseno suma su hoja dedicada; la CSP `default-src 'self'` sigue
    sin admitir `<style>` ni `style=` ni `onclick=`."""
    fuente = (ui._TEMPLATES_DIR / "cortes.html").read_text(encoding="utf-8")
    assert "{% block estilos %}" in fuente
    assert "/static/css/cortes.css" in fuente
    assert _CSS.is_file(), "falta app/static/css/cortes.css"

    html = _render(_ctx())
    assert "<style" not in html
    assert 'style="' not in html
    assert "onclick=" not in html


def test_cortes_panel_con_conteo_y_grupos_crece_recorta():
    """La lista es un panel con conteo (en vivo / practica) y los dos grupos
    se distinguen por texto; Crecen va antes que Recortan."""
    html = _render(_ctx())
    assert "data-propuestas-panel" in html
    assert "Pendientes · 4" in html
    assert "3 en vivo · 1 de práctica" in html
    assert 'data-grupo="crece"' in html
    assert 'data-grupo="recorta"' in html
    assert html.index('data-grupo="crece"') < html.index('data-grupo="recorta"')
    assert "Crecen" in html and "Recortan" in html


def test_cortes_filas_en_articulos_con_entidad_y_plataforma():
    """Cada propuesta es una fila propia (no una tabla ancha) con su termino,
    entidad y plataforma visibles por fila."""
    html = _render(_ctx())
    assert html.count('class="propuesta-fila') == 4
    assert 'data-propuesta="13"' in html
    assert 'data-modo="shadow"' in html
    assert "Capturar termino que vende" in html
    assert "zapato blanco" in html
    assert "Amazon US" in html
    # Nunca se pinta el id externo de Amazon.
    assert "9201" not in html


def test_cortes_divulgacion_progresiva_del_veto_y_del_token():
    """El boton Rechazar no abre nada por defecto: el panel con el token
    nace oculto y solo se despliega al invocarlo."""
    html = _render(_ctx())
    for propuesta in (11, 12, 13, 14):
        boton = re.search(rf'<button[^>]*data-vetar="{propuesta}"[^>]*>', html)
        assert boton is not None, f"falta button[data-vetar={propuesta}]"
        assert 'aria-expanded="false"' in boton.group(0)
        assert f'aria-controls="form-{propuesta}"' in boton.group(0)
        panel = re.search(rf'id="form-{propuesta}"[^>]*', html)
        assert panel is not None, f"falta el panel del veto {propuesta}"
        assert "hidden" in panel.group(0), "el panel del veto no nace oculto"
        assert html.index(f'id="form-{propuesta}"') < html.index(f'data-veto="{propuesta}"')
    # El formulario de una propuesta de practica explica que no se aplica.
    assert "Es de práctica: no se aplica aunque no la rechaces" in html
    assert "Confirmar rechazo" in html
    assert 'name="token"' in html and 'placeholder="Clave para guardar cambios"' in html


def test_cortes_conserva_hooks_de_bloqueo_y_estado_vacio():
    html = _render(_ctx())
    assert 'data-bloquear="sig-1"' in html
    assert 'data-bloqueo="aprobar"' in html
    assert 'data-bloqueo="rechazar"' in html
    assert "Búsquedas que Jev marca como ajenas" in html
    assert "Tus bloqueos" in html

    vacio = _render({"pantalla": "cortes", "items": []})
    assert "Sin propuestas pendientes" in vacio
    assert "sin cortes pendientes" not in vacio


def test_cortes_filas_compactas_en_movil_sin_overflow_horizontal():
    """A 390 px la fila muestra entidad e importe en la primera linea y el
    contexto con la etiqueta de diagnostico en la segunda, sin scroll
    horizontal de pagina."""
    html = _render(_ctx())
    assert 'class="fila-compacta-entidad"' in html
    assert 'class="fila-compacta-importe"' in html or 'class="propuesta-importe' in html
    assert 'class="propuesta-evidencia-detalle"' in html
    assert "chip-dx" in html

    css = _CSS.read_text(encoding="utf-8")
    bloque = _bloque_media(css, "40rem")
    assert ".propuesta-fila" in bloque
    assert "grid-template-columns" in bloque
    assert re.search(r"minmax\(0,\s*1fr\)", bloque), "la fila movil no acota el ancho"
    assert ".propuesta-detalle" in bloque or "propuesta-detalle" in bloque


def test_cortes_sin_indicador_no_afirma_cero_ventas():
    """El lector no entrega metricas para toda pausa: un indicador ausente es
    «sin evidencia disponible», nunca «sin ventas»."""
    html = _render(_ctx())
    assert "sin ventas en la ventana" not in html
    assert "sin evidencia disponible" in html


def test_cortes_compacto_muestra_evidencia_y_no_superpone_hermanas():
    """En compacto los pedidos, clics y motivo del destino no se ocultan, y el
    aviso de hermanas no comparte fila con el boton Rechazar."""
    css = _CSS.read_text(encoding="utf-8")
    bloque = _bloque_media(css, "75rem")
    assert ".propuesta-evidencia-detalle" in bloque
    assert re.search(r"\.propuesta-evidencia-detalle\s*\{[^}]*grid-column:\s*1\s*/\s*-1", bloque), (
        "la evidencia detallada debe ocupar el ancho completo"
    )
    assert not re.search(r"\.propuesta-evidencia small\s*\{[^}]*display:\s*none", bloque), (
        "no se oculta la evidencia en compacto"
    )

    hermanas = re.search(r"\.propuesta-hermanas\s*\{([^}]+)\}", bloque)
    acciones = re.search(r"\.propuesta-acciones\s*\{([^}]+)\}", bloque)
    assert hermanas and acciones

    def fila(reglas: str) -> str:
        return re.search(r"grid-row:\s*(\d+)", reglas).group(1)

    assert fila(hermanas.group(1)) != fila(acciones.group(1)), "hermanas tapa Rechazar"


def test_cortes_compacto_entra_antes_de_que_la_cuadricula_recorte_el_boton():
    """La cuadricula de cinco columnas necesita ~858 px; con barra lateral,
    relleno del main y del panel no cabe por debajo de ~1182 px. El corte
    compacto debe entrar antes: a 1050 px el panel recortaba Rechazar."""
    css = _CSS.read_text(encoding="utf-8")
    assert "@media (max-width: 64rem)" not in css, "quedo el corte viejo que recortaba el boton"
    bloque = _bloque_media(css, "75rem")
    assert ".propuesta-fila" in bloque
    assert re.search(r"grid-template-columns:\s*minmax\(0,\s*1fr\)\s+auto", bloque)
    assert ".propuestas-cabecera" in bloque
    # La cuadricula de escritorio sigue declarada para 1440 px.
    assert "minmax(150px, 0.8fr)" in css


def test_cortes_css_usa_tokens_de_tema_dia_y_noche():
    """El color sale de los tokens del sistema (dia/noche), no de hex fijos."""
    css = _CSS.read_text(encoding="utf-8")
    for token in ("var(--surface)", "var(--ink)", "var(--line)", "var(--muted)"):
        assert token in css, token
    assert not re.search(r"(?m)^\s*background:\s*#", css), "fondo con hex fijo"
    assert not re.search(r"(?m)^\s*color:\s*#", css), "texto con hex fijo"


def test_cortes_no_duplica_pestanas_con_scroll_horizontal():
    """La subnavegacion ya la entrega el bloque 1 en base.html; la pantalla no
    agrega una segunda tira de pestanas."""
    html = _render(_ctx())
    assert html.count('class="subnavegacion"') == 1
    assert 'class="subnavegacion-movil"' in html
    assert "subnavegacion-select" in html


def test_cortes_pausa_y_negativa_muestran_gasto_clics_y_ventas():
    """Las propuestas que recortan muestran gasto, ordenes, clics y ventas (si > 0)
    en lugar de «sin evidencia disponible»."""
    ctx = _ctx()
    ctx["items"] = [
        _item(
            id=109,
            kind="pause",
            direccion="recorta",
            etiqueta="Apagar palabra",
            nombre="arras matrimoniales · AGM2M - Category Exact - MX",
            indicador={
                "gasto": "1020.1100",
                "ordenes": 0,
                "ingreso": "0.0000",
                "clics": 413,
                "moneda": "MXN",
                "tiene_ventas": False,
            },
        ),
        _item(
            id=110,
            kind="pause",
            direccion="recorta",
            etiqueta="Apagar palabra",
            nombre="arras para boda · AU2 - Category Phrase - US",
            indicador={
                "gasto": "129.2500",
                "ordenes": 1,
                "ingreso": "138.0000",
                "clics": 281,
                "moneda": "USD",
                "tiene_ventas": True,
            },
        ),
    ]
    html = _render(ctx)
    assert "sin evidencia disponible" not in html
    assert "1,020.11 MXN gastados" in html
    assert "0 órdenes · 413 clics" in html
    assert "129.25 USD gastados" in html
    assert "1 órdenes · 281 clics · 138.00 USD ventas" in html
