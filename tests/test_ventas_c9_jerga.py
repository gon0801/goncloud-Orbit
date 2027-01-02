"""VENTAS 01 C.9: Ajustes, Productos y Dinero se leen sin saber programar.

Cada prueba pide la pagina servida y recorre TODO el texto que lee una
persona, no una lista de frases: el texto visible (con los desplegables), las
etiquetas que pinta el CSS (`data-etiqueta`), la ayuda de los campos
(`placeholder`, `title`, `alt`, `aria-label`), los mensajes de los guiones que
carga la pagina y los mensajes de error de los formularios. En ingles solo
quedan harvest, keyword, ad group y negative: cualquier otra palabra de jerga,
en cualquier rincon de la pantalla, rompe la prueba.
"""

from __future__ import annotations

import datetime as dt
import html as html_mod
import re

from fastapi.testclient import TestClient
from test_pantalla_dinero import _fila_ui
from test_ui import _html_productos, _pantalla_p4
from test_ui_temporadas_goals_rediseno import _datos

from app import ui
from app.api import _conexion_lectura
from app.api_common import _RAZON_POR_TIPO, NOMBRE_CAMPO
from app.etiquetas import ETIQUETAS
from app.main import app

# Palabras de la jerga con la que habla el codigo. En ingles solo quedan
# harvest, keyword, ad group y negative: esas no estan aqui.
JERGA = (
    "target",
    "targets",
    "goal",
    "goals",
    "bid",
    "bids",
    "floor",
    "ceiling",
    "enabled",
    "disabled",
    "rail",
    "config",
    "javascript",
    "negatives",
)

# Formas en espanol que hablaban como programador y ya no se dicen.
FORMAS_PROHIBIDAS = (
    "Motor de bids",
    "niveles v3",
    "Target manual",
    "Sin entrada = off",
    "Goals de campana",
    "Guardar goal campana",
    "Precedencia",
    "pisa a la meta",
    "Config vigente",
    "Config #",
    "Pedidos 90d",
    "Clics ads 60d",
    "grupos aptos",
    "Guardar limites con token",
    "goal de campana",
    "bolsas",
    "no puedo juzgar",
    "No crea lote",
    "Actualizar revisiones",
    "Lotes de presupuesto",
    "Revertir lote",
    "redistribucion",
)

_JERGA_RE = re.compile(r"\b(" + "|".join(JERGA) + r")\b", re.I)
_ATRIBUTO_RE = re.compile(r'\b(data-etiqueta|placeholder|title|alt|aria-label)="([^"]*)"')
_SCRIPT_RE = re.compile(r'<script[^>]+src="(/static/js/[^"]+?)(?:\?[^"]*)?"')
_LITERAL_JS_RE = re.compile(r'"((?:[^"\\]|\\.)*)"|\'((?:[^\'\\]|\\.)*)\'')


def _visible(texto_html: str) -> str:
    sin_scripts = re.sub(r"<script\b[^>]*>.*?</script>", " ", texto_html, flags=re.S)
    sin_estilos = re.sub(r"<style\b[^>]*>.*?</style>", " ", sin_scripts, flags=re.S)
    sin_tags = re.sub(r"<[^>]+>", " ", sin_estilos)
    return re.sub(r"\s+", " ", html_mod.unescape(sin_tags))


def _mensajes_js(codigo: str) -> str:
    """Mensajes que escribe un guion para la persona: sus literales con
    espacio (ni selectores ni nombres de campo los llevan)."""
    mensajes = []
    for doble, simple in _LITERAL_JS_RE.findall(codigo):
        literal = doble or simple
        if " " not in literal or any(signo in literal for signo in "[]#{}"):
            continue
        if re.search(r"[A-Za-zÁÉÍÓÚÜáéíóúüÑñ]{2}", literal):
            mensajes.append(literal)
    return " ".join(mensajes)


def _texto_de_la_pagina(html_txt: str, cliente: TestClient | None = None) -> str:
    """Todo el texto que lee una persona en una pagina servida."""
    partes = [_visible(html_txt)]
    partes.extend(valor for _, valor in _ATRIBUTO_RE.findall(html_txt))
    cliente = cliente or TestClient(app)
    for ruta in dict.fromkeys(_SCRIPT_RE.findall(html_txt)):
        resp = cliente.get(ruta)
        if resp.status_code == 200:
            partes.append(_mensajes_js(resp.text))
    return "\n".join(partes)


def _texto_de_etiquetas_y_errores() -> str:
    """Las etiquetas de la app y los mensajes de error de los formularios."""
    textos = [texto for valores in ETIQUETAS.values() for texto in valores.values()]
    textos.extend(NOMBRE_CAMPO.values())
    textos.extend(_RAZON_POR_TIPO.values())
    return "\n".join(str(texto) for texto in textos)


def _comprueba_llano(texto: str) -> None:
    """Ninguna palabra de jerga ni forma de programador en TODO el texto."""
    palabras = sorted({m.group(0).lower() for m in _JERGA_RE.finditer(texto)})
    assert palabras == [], f"palabras de jerga a la vista: {palabras}"
    formas = [forma for forma in FORMAS_PROHIBIDAS if forma in texto]
    assert formas == [], f"formas de programador a la vista: {formas}"


def _texto_settings(monkeypatch, ruta: str) -> str:
    monkeypatch.setattr(ui.dash, "settings", lambda conn=None: _datos())
    app.dependency_overrides[_conexion_lectura] = lambda: None
    try:
        cliente = TestClient(app)
        resp = cliente.get(ruta)
    finally:
        app.dependency_overrides.pop(_conexion_lectura, None)
    assert resp.status_code == 200, resp.text
    return _texto_de_la_pagina(resp.text, cliente)


def test_las_etiquetas_y_los_mensajes_de_error_hablan_llano():
    """Lo que la app rotula y lo que dicen los errores de sus formularios
    tambien es texto que lee el dueno."""
    _comprueba_llano(_texto_de_etiquetas_y_errores())


def test_ajustes_plataformas_hablan_llano(monkeypatch):
    texto = _texto_settings(monkeypatch, "/settings")
    for frase in (
        "Motor de pujas",
        "Por niveles",
        "Meta manual (respaldo)",
        "Meta de ACoS",
        "Puja mínima",
        "Puja máxima",
        "Encendida",
        "Pujas activas",
        "Elige la plataforma en la lista o en el botón de abajo.",
        "Si no tiene valor, queda apagado.",
        "Recordar la puja más alta de los últimos",
    ):
        assert frase in texto, frase
    _comprueba_llano(texto)


def test_ajustes_metas_de_campana_hablan_llano(monkeypatch):
    texto = _texto_settings(monkeypatch, "/settings/goals")
    for frase in (
        "Metas de campaña",
        "Meta de ACoS",
        "Encendida",
        "Guardar meta de campaña",
        "Prioridad",
        "manda sobre la meta de la plataforma",
        "Sin meta",
    ):
        assert frase in texto, frase
    _comprueba_llano(texto)


def _textos_de_temporadas() -> str:
    """Lo que la tarjeta de Temporadas arma desde la vista previa y al guardar:
    las frases del motor de temporadas y sus mensajes de error."""
    from decimal import Decimal

    from app.optimizer import temporada

    def _config(meses: list[str]):
        return temporada.valida(
            {
                "version": temporada.VERSION_TEMPORADA,
                "meses": meses,
                "reduccion_baja_pct": "30",
                "dias_preparacion": 21,
                "mult_cortes_baja": "2",
                "aumento_presupuesto_alta_pct": "25",
                "fin_anticipado": None,
                "mantener_pausadas": [],
            }
        )

    meses = ["baja"] * 12
    meses[3] = "alta"
    config = _config(meses)
    antes = _config(["normal"] * 12)
    metas = {"amazon_mx": Decimal("26.67"), "amazon_us": Decimal("19.44")}
    meta_alta = {"amazon_mx": Decimal("25"), "amazon_us": Decimal("25")}
    textos: list[str] = []
    for estado in (config, antes):
        res = temporada.resumen(
            config, dt.date(2027, 1, 15), antes=estado, metas_hoy=metas, meta_alta=meta_alta
        )
        textos.append(res.frase_hoy)
        textos.extend(evento.frase for evento in res.proximos)
        if res.aviso_cambio:
            textos.append(res.aviso_cambio)
        textos.append(temporada.mensaje_guardado(res))
    conteo = temporada.ConteoTemporada(
        entradas_confirmadas=2,
        regresos_confirmados=3,
        pendientes=1,
        retenidos_por_presupuesto=1,
        excluidas={"dueno_decidio": 1, "bid_heredado": 1},
        reactivaciones=2,
    )
    for dia in (dt.date(2027, 1, 1), dt.date(2027, 4, 1), dt.date(2027, 4, 29)):
        estacion = temporada.resuelve(config, dia)
        aviso = temporada.aviso_del_dia(config, estacion, conteo=conteo, propuestas=2)
        if aviso:
            textos.append(aviso)
    textos.extend(
        texto
        for nombre, texto in vars(temporada).items()
        if nombre.startswith("MSG_") and isinstance(texto, str)
    )
    return "\n".join(textos)


def test_temporadas_hablan_llano(monkeypatch):
    texto = _texto_settings(monkeypatch, "/settings/temporadas")
    for frase in (
        "Configuración vigente",
        "Configuración #70",
        "Bajar las pujas al empezar la baja (%)",
        "Práctica",
        "En vivo",
    ):
        assert frase in texto, frase
    _comprueba_llano(texto)
    _comprueba_llano(_textos_de_temporadas())


def _dp_productos() -> dict:
    return {
        "cycle_id": 5,
        "decidido_el": "2026-12-20T10:00:00+00:00",
        "modo_meta": "live",
        "modo_meta_texto": "en vivo",
        "error": None,
        "resumen": {
            "grupos_aptos": 2,
            "hojas_bajo_grupo_apto": 3,
            "hojas_efectivas": 2,
            "hojas_pisadas_por_goal_con_target": 1,
        },
        "con_meta": 1,
        "motivos_presentes": [],
        "productos": [
            {
                "product_id": 1,
                "nombre": "Collar",
                "sku": "SC-1",
                "margen_pct": "40.00",
                "margen_desde": "2026-11-01",
                "margen_hasta": "2026-12-01",
                "meta_pct": "20.00",
                "motivos": [],
                "grupos": [
                    {
                        "grupo_id": 9,
                        "grupo": "Grupo collar",
                        "campana": "Campana A",
                        "domina_goal": False,
                        "hojas": [
                            {
                                "hoja_id": 101,
                                "texto": "collar plata",
                                "target_vigente": "25.00",
                                "procedencia_vigente": "goal_plataforma",
                                "veredicto_actual": "Mantener",
                                "target_con_meta": "20.00",
                                "veredicto_con_meta": "Mover -12 % a 0.88",
                                "cambia": True,
                            }
                        ],
                    }
                ],
            }
        ],
        "pausa": {
            "modo": "shadow",
            "modo_texto": "en práctica",
            "con_propuestas": 0,
            "propuestas": 0,
            "confirmados": 0,
            "productos": [],
        },
        "limites_pausa": {
            "clics": 12,
            "gasto": "5.00",
            "gasto_texto": "5.00",
            "moneda": "MXN",
            "guardados": True,
            "config_version_id": 70,
            "error": None,
            "modo": "shadow",
            "modo_texto": "en práctica",
            "modo_error": None,
        },
    }


def test_productos_habla_llano(monkeypatch):
    resp = _html_productos(
        monkeypatch,
        _pantalla_p4(
            candidatos=[
                {
                    "product_id": 1,
                    "sku": "SC-1",
                    "nombre": "Collar",
                    "unidades_90d": 2,
                    "clics_ads_60d": 19,
                    "listing_ids": [11],
                }
            ],
            decisiones_producto=_dp_productos(),
        ),
    )
    assert resp.status_code == 200, resp.text
    texto = _texto_de_la_pagina(resp.text)
    for frase in (
        "Pedidos en 90 días",
        "Clics de anuncios en 60 días",
        "grupos que anuncian solo ese producto",
        "keywords y productos objetivo",
        "Keyword o producto objetivo",
        "Meta hoy",
        "Meta con la del producto",
        "Guardar límites con la clave",
        "Una meta de campaña con valor manda sobre ella.",
        "Sacar de los grupos compartidos",
        "que no se pueden evaluar.",
    ):
        assert frase in texto, frase
    _comprueba_llano(texto)


def _grupo_presupuesto() -> dict:
    return {
        "grupo_id": 3,
        "nombre_base": "Grupo A",
        "tipo_producto": "bundle",
        "plataforma": "amazon_mx",
        "modo_plataforma": "shadow",
        "modo_grupo": "shadow",
        "modo_efectivo": "shadow",
        "total_actual": "300.00",
        "campanas_activas": [
            {
                "campana_id": 7,
                "nombre": "Campana A",
                "presupuesto_diario": "150.00",
                "revision": "rev-1",
            }
        ],
        "propuesta": None,
        "abstenciones": [],
        "fuente_stale": False,
        "alerta_stale": None,
        "autorizacion_total_vigente": None,
        "puede_autorizar_total": True,
    }


def _lote_presupuesto() -> dict:
    return {
        "lote_id": 9,
        "grupo_id": 3,
        "tipo": "redistribucion",
        "modo_origen": "live",
        "total_antes": "300.00 MXN",
        "total_despues": "300.00 MXN",
        "estado": "confirmado",
        "reversa_autorizada": False,
        "tipo_texto": "Reparto entre campañas",
        "estado_texto": "Confirmado",
    }


def test_dinero_habla_llano(monkeypatch):
    def _dinero(conn, plataforma=None):
        from app.campana_ajustes import CLASES_SELLADAS, ORDEN_CLASES

        return {
            "plataforma": plataforma or "amazon_mx",
            "moneda": "MXN",
            "desde": "2026-07-06",
            "hasta": "2026-10-04",
            "filas": [_fila_ui()],
            "total": _fila_ui(tipo=""),
            "hojas_sin_clasificar": 0,
            "target_acos_pct": "13.3",
            "por_ubicacion": [],
            "por_campana": [],
            "clases_ajuste": [c for c in ORDEN_CLASES if c in CLASES_SELLADAS],
            "propuestas_presupuesto": [_grupo_presupuesto()],
            "lotes_presupuesto": [_lote_presupuesto()],
        }

    monkeypatch.setattr(ui.dash, "donde_poner_el_dinero", _dinero)
    app.dependency_overrides[_conexion_lectura] = lambda: None
    try:
        cliente = TestClient(app)
        resp = cliente.get("/donde-poner-el-dinero", params={"plataforma": "amazon_mx"})
    finally:
        app.dependency_overrides.pop(_conexion_lectura, None)
    assert resp.status_code == 200, resp.text
    texto = _texto_de_la_pagina(resp.text, cliente)
    for frase in (
        "No aparta presupuesto ni envía cambios a Amazon.",
        "Actualizar montos de hoy",
        "Cambios de presupuesto",
        "Reparto entre campañas",
        "Confirmado",
        "Revertir este cambio",
    ):
        assert frase in texto, frase
    _comprueba_llano(texto)
