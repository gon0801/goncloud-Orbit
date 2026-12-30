"""Regresion del bloque 9: Temporadas y Goals como vistas de Configuracion.

Estas pruebas describen el contrato visible del rediseno aprobado: tres rutas
bajo Configuracion (`/settings`, `/settings/temporadas`, `/settings/goals`),
la subnavegacion compartida del bloque 1 (enlaces en escritorio y `<select>`
nativo en movil), una plataforma por vista con rail de 190 px y hoja inferior,
divulgacion progresiva del token y de la edicion, y cero CSS/JS inline por la
CSP `default-src 'self'`.

Fallan contra la base del bloque 7 (`a5eb8a2b`): alli temporadas y goals son
secciones de `/settings` y las rutas propias no existen. No tocan la API ni la
logica financiera: renderizan las rutas reales con un lector de muestra.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import ui
from app.api import _conexion_lectura
from app.main import app

RAIZ = Path(ui.__file__).resolve().parent


def _plataforma(plataforma: str, moneda: str, valor: str, peldano: str, modo: str) -> dict:
    return {
        "plataforma": plataforma,
        "moneda": moneda,
        "target_vigente": {"valor": valor, "peldano": peldano},
        "target_manual_pct": valor,
        "margen_habilitado": True,
        "fraccion_margen": "0.5",
        "confianza_recorte": "0.8",
        "confianza_subida": "0.7",
        "motor_bid": "niveles_v3",
        "motor_bid_vive": True,
        "caps": {"bid": "10", "pause": "2", "negative": "5", "harvest": "2"},
        "goal": {
            "id": 7,
            "plataforma": plataforma,
            "ad_entity_id": 99,
            "nombre": None,
            "target": valor,
            "moneda": moneda,
            "pisa_a": None,
            "mode": "shadow",
            "enabled": True,
            "floor": "0.1",
            "ceiling": "2.5",
        },
        "meta_alta": 25,
        "modo_temporada": modo,
        "recuperacion_modo": "shadow",
        "recuperacion_memoria_dias": 180,
        "campanas_con_meta_propia": 1,
        "temporada": {
            "frase_meta_hoy": "Meta de hoy.",
            "meta_alta_frase": "Meta de temporada alta.",
            "linea": None,
            "razon": "sin margen medido en la ventana",
            "aviso": None,
        },
        "temporada_estado": None,
    }


def _goal(
    goal_id: int,
    plataforma: str,
    *,
    nombre: str | None,
    target: str | None,
    floor: str | None,
    ceiling: str | None,
    mode: str,
    enabled: bool,
    pisa_a: str | None,
    moneda: str,
    ad_entity_id: int,
) -> dict:
    return {
        "id": goal_id,
        "plataforma": plataforma,
        "ad_entity_id": ad_entity_id,
        "nombre": nombre,
        "target": target,
        "moneda": moneda,
        "pisa_a": pisa_a,
        "mode": mode,
        "enabled": enabled,
        "floor": floor,
        "ceiling": ceiling,
        "scope": "campaign",
    }


def _datos() -> dict:
    return {
        "config_version_id": 70,
        "modo_global": "shadow",
        "advertencia_respaldo": "respaldo",
        "temporada_form": {
            "guardada": True,
            "fin_anticipado": None,
            "mantener_pausadas": [],
            "meses": [
                "baja",
                "baja",
                "alta",
                "alta",
                "baja",
                "baja",
                "normal",
                "normal",
                "normal",
                "alta",
                "alta",
                "normal",
            ],
            "reduccion_baja_pct": 30,
            "dias_preparacion": 21,
            "mult_cortes_baja": 2,
            "aumento_presupuesto_alta_pct": 25,
        },
        "campana_topada": {"pct": 90, "dias": 5},
        "temporada_estado": {"fase": "baja", "desde": "2026-10-01"},
        "precio_modo_global": "shadow",
        "precio_modo_universo": {"amazon_us/fba": "shadow"},
        "precio_universos": ["amazon_us/fba"],
        "resumen_acos_objetivo": {"amazon_us": "25"},
        "resumen_canales": ["amazon_mx", "amazon_us", "meli"],
        "plataformas": [
            _plataforma("amazon_us", "USD", "25.00", "goal_plataforma", "shadow"),
            _plataforma("amazon_mx", "MXN", "23.48", "margen_plataforma", "off"),
        ],
        "goals": [
            {
                "id": 7,
                "plataforma": "amazon_us",
                "ad_entity_id": 99,
                "nombre": None,
                "target": "25.00",
                "moneda": "USD",
                "pisa_a": None,
                "mode": "shadow",
                "enabled": True,
                "floor": "0.1",
                "ceiling": "2.5",
                "scope": "platform",
            },
            _goal(
                12,
                "amazon_us",
                nombre="Campaña A",
                target="22.00",
                floor="0.15",
                ceiling="2.00",
                mode="live",
                enabled=True,
                pisa_a="pisa a la meta de la plataforma",
                moneda="USD",
                ad_entity_id=1001,
            ),
            _goal(
                18,
                "amazon_us",
                nombre="Sábanas | Exacta",
                target="30.00",
                floor="0.10",
                ceiling="1.80",
                mode="shadow",
                enabled=False,
                pisa_a="pisa a la meta por margen de la plataforma",
                moneda="USD",
                ad_entity_id=1002,
            ),
            _goal(
                21,
                "amazon_mx",
                nombre=None,
                target=None,
                floor=None,
                ceiling=None,
                mode="off",
                enabled=False,
                pisa_a=None,
                moneda="MXN",
                ad_entity_id=1003,
            ),
        ],
    }


RUTAS = [
    ("/settings", "settings", "Configuración", "Plataformas"),
    ("/settings/temporadas", "temporadas", "Configuración", "Temporadas de venta"),
    ("/settings/goals", "goals", "Configuración", "Goals de campaña"),
]


@pytest.fixture
def cliente(monkeypatch):
    """Rutas HTML reales: la dependencia de lectura se sustituye y el lector
    de settings devuelve el mismo snapshot que usa produccion."""
    monkeypatch.setattr(ui.dash, "settings", lambda conn=None: _datos())
    app.dependency_overrides[_conexion_lectura] = lambda: None
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.pop(_conexion_lectura, None)


@pytest.mark.parametrize("ruta,pantalla,h1,_vista", RUTAS)
def test_las_tres_vistas_de_configuracion_responden_200(cliente, ruta, pantalla, h1, _vista):
    respuesta = cliente.get(ruta)
    assert respuesta.status_code == 200, respuesta.text
    assert f'data-pantalla="{pantalla}"' in respuesta.text
    assert f"<h1>{h1}</h1>" in respuesta.text
    csp = respuesta.headers.get("content-security-policy", "")
    assert "default-src 'self'" in csp


@pytest.mark.parametrize("ruta,pantalla,_h1,vista", RUTAS)
def test_subnavegacion_de_configuracion_en_escritorio_y_select_movil(
    cliente, ruta, pantalla, _h1, vista
):
    html = cliente.get(ruta).text
    nav = re.search(r'<nav class="subnavegacion"[^>]*>.*?</nav>', html, re.DOTALL)
    assert nav is not None, "falta la subnavegacion de Configuracion"
    bloque = nav.group(0)
    assert 'aria-label="Secciones de Configuración"' in bloque
    enlaces = re.findall(r'<a href="([^"]+)"([^>]*)>([^<]+)</a>', bloque)
    assert [(href, nombre) for href, _atributos, nombre in enlaces] == [
        ("/settings", "Plataformas"),
        ("/settings/temporadas", "Temporadas de venta"),
        ("/settings/goals", "Goals de campaña"),
    ]
    activos = [
        (href, nombre) for href, atributos, nombre in enlaces if 'aria-current="page"' in atributos
    ]
    assert activos == [(ruta, vista)]
    select = re.search(
        r'<select[^>]*id="subnavegacion-select"[^>]*>.*?</select>', bloque, re.DOTALL
    )
    assert select is not None, "falta el select nativo movil"
    opciones = re.findall(r'<option value="([^"]+)"([^>]*)>([^<]+)</option>', select.group(0))
    assert [(valor, nombre) for valor, _atributos, nombre in opciones] == [
        ("/settings", "Plataformas"),
        ("/settings/temporadas", "Temporadas de venta"),
        ("/settings/goals", "Goals de campaña"),
    ]
    seleccionada = [valor for valor, atributos, _nombre in opciones if "selected" in atributos]
    assert seleccionada == [ruta]


def test_las_tres_vistas_separan_sus_contenidos(cliente):
    settings = cliente.get("/settings").text
    temporadas = cliente.get("/settings/temporadas").text
    goals = cliente.get("/settings/goals").text

    assert "data-settings-config" in settings
    assert "data-temporada" not in settings
    assert "data-goal=" not in settings
    assert "Metas por campaña" not in settings
    assert "<h2>Settings</h2>" in settings

    assert "data-temporada" in temporadas
    assert "data-settings-config" not in temporadas
    assert "data-settings-goal" not in temporadas
    assert "data-mes=" in temporadas
    assert "data-guardar-temporada" in temporadas
    assert "<h2>Temporadas de venta</h2>" in temporadas

    assert "data-settings-goal" in goals
    assert "data-temporada" not in goals
    assert "data-settings-config" not in goals
    assert "data-mes=" not in goals
    assert "Metas por campaña" in goals
    assert 'data-settings-goal="7"' not in goals
    assert "<h2>Goals de campaña</h2>" in goals


def test_temporadas_una_plataforma_por_vista_con_rail_y_hoja(cliente):
    html = cliente.get("/settings/temporadas").text
    assert 'class="settings-layout selector-plataforma-layout temporadas-layout"' in html
    assert "data-selector-plataforma" in html
    assert 'class="selector-plataforma-rail"' in html
    assert "data-selector-trigger" in html
    hoja = re.search(r"<div[^>]*data-selector-hoja[^>]*>", html)
    assert hoja is not None and "hidden" in hoja.group(0)
    for plataforma in ("amazon_us", "amazon_mx"):
        assert f'href="#plataforma-{plataforma}"' in html
    us = re.search(r'<section[^>]*id="plataforma-amazon_us"[^>]*>', html)
    mx = re.search(r'<section[^>]*id="plataforma-amazon_mx"[^>]*>', html)
    assert us is not None and "hidden" not in us.group(0)
    assert mx is not None and "hidden" in mx.group(0)


def test_temporadas_conserva_calendario_reglas_y_edicion(cliente):
    html = cliente.get("/settings/temporadas").text
    assert html.count("data-mes=") == 12
    assert html.count("data-temporada-campo=") == 4
    assert html.count("data-topada-campo=") == 2
    assert 'data-temporada-campo="reduccion_baja_pct"' in html
    assert 'data-temporada-campo="dias_preparacion"' in html
    assert 'data-meta-alta="amazon_us"' in html
    assert 'data-meta-alta="amazon_mx"' in html
    assert html.count('name="modo_amazon_us"') == 3
    assert html.count('name="modo_amazon_mx"') == 3
    us = re.search(r'<section[^>]*id="plataforma-amazon_us"[^>]*>', html)
    mx = re.search(r'<section[^>]*id="plataforma-amazon_mx"[^>]*>', html)
    assert us is not None and 'data-temporada-plataforma="amazon_us"' in us.group(0)
    assert mx is not None and 'data-temporada-plataforma="amazon_mx"' in mx.group(0)
    assert "Calendario anual" in html
    assert "Reglas de inversión" in html
    assert "Criterio de presupuesto agotado" in html
    assert "Así queda tu año" in html
    assert "Guardar temporadas" in html
    assert "Temporada baja desde el" in html


def _payload_temporada(*, con_atributo: bool) -> dict:
    """Ejecuta el `settings.js` real y captura el cuerpo de «Guardar temporadas».

    Sin `data-temporada-plataforma` el selector no encuentra los paneles y el
    modo sale vacio; con el atributo lleva las dos plataformas. Es la prueba del
    cableado que un conteo de radios no cubre.
    """
    node = shutil.which("node")
    if not node:
        if "CI" in os.environ:
            pytest.fail("Node es obligatorio en CI para probar el payload de temporadas")
        pytest.skip("Node no disponible")
    guion = r"""
const fs = require("node:fs");
const vm = require("node:vm");

function coincideUno(nodo, sel) {
  let resto = sel.trim();
  let checked = false;
  if (resto.endsWith(":checked")) {
    checked = true;
    resto = resto.slice(0, -8);
  }
  const m = resto.match(/^([a-zA-Z0-9]*)((?:\[[^\]]+\])*)$/);
  if (!m) throw new Error("selector no soportado: " + sel);
  if (m[1] && nodo.tag !== m[1]) return false;
  if (checked && !nodo.checked) return false;
  const re = /\[([^\]=^]+)(?:([\^=])(?:'([^']*)'|"([^"]*)"))?\]/g;
  let a;
  while ((a = re.exec(m[2] || ""))) {
    const nombre = a[1].trim();
    if (!(nombre in nodo.attrs)) return false;
    const valor = a[3] !== undefined ? a[3] : a[4];
    if (a[2] === "=" && String(nodo.attrs[nombre]) !== valor) return false;
    if (a[2] === "^" && !String(nodo.attrs[nombre]).startsWith(valor)) return false;
  }
  return true;
}

class Nodo {
  constructor(tag, attrs = {}, valor = "") {
    this.tag = tag;
    this.attrs = Object.assign({}, attrs);
    this.value = valor;
    this.checked = !!attrs.checked;
    this.hijos = [];
    this.escuchas = {};
    this.textContent = "";
    this.hidden = false;
  }
  addEventListener(tipo, fn) { (this.escuchas[tipo] ||= []).push(fn); }
  getAttribute(nombre) { return nombre in this.attrs ? String(this.attrs[nombre]) : null; }
  setAttribute(nombre, valor) { this.attrs[nombre] = String(valor); }
  appendChild(hijo) { this.hijos.push(hijo); return hijo; }
  closest() { return null; }
  descendientes() {
    return this.hijos.flatMap((hijo) => [hijo, ...hijo.descendientes()]);
  }
  querySelectorAll(sel) {
    return this.descendientes().filter(
      (nodo) => sel.split(",").some((parte) => coincideUno(nodo, parte))
    );
  }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
}

const CON = process.argv[2] === "con";
const raiz = new Nodo("div", {
  "data-temporada": "",
  "data-config-id": "70",
  "data-guardada": "false",
  "data-fin-anticipado": "",
  "data-mantener-pausadas": "[]",
});
const meses = [
  "baja", "baja", "alta", "alta", "baja", "baja",
  "normal", "normal", "normal", "alta", "alta", "normal",
];
meses.forEach((valor, i) => {
  raiz.appendChild(new Nodo("select", {"data-mes": String(i + 1)}, valor));
});
const campos = {
  reduccion_baja_pct: "30",
  dias_preparacion: "21",
  mult_cortes_baja: "2",
  aumento_presupuesto_alta_pct: "25",
};
Object.entries(campos).forEach(([clave, valor]) => {
  raiz.appendChild(new Nodo("input", {"data-temporada-campo": clave}, valor));
});
const modos = {amazon_us: "shadow", amazon_mx: "live"};
["amazon_us", "amazon_mx"].forEach((plataforma) => {
  raiz.appendChild(new Nodo("input", {"data-meta-alta": plataforma}, "25"));
  const attrs = {"data-plataforma": plataforma};
  if (CON) attrs["data-temporada-plataforma"] = plataforma;
  const bloque = new Nodo("section", attrs);
  ["off", "shadow", "live"].forEach((modo) => {
    const attrsRadio = {
      name: "modo_" + plataforma,
      type: "radio",
      value: modo,
      checked: modo === modos[plataforma],
    };
    bloque.appendChild(new Nodo("input", attrsRadio, modo));
  });
  raiz.appendChild(bloque);
});
raiz.appendChild(new Nodo("input", {"data-topada-campo": "pct"}, "90"));
raiz.appendChild(new Nodo("input", {"data-topada-campo": "dias"}, "5"));
const boton = new Nodo("button", {"data-guardar-temporada": ""});
raiz.appendChild(boton);
raiz.appendChild(new Nodo("span", {"data-estado-temporada": ""}));
raiz.appendChild(new Nodo("p", {"data-error-previa": ""}));
raiz.appendChild(new Nodo("span", {"id": "settings-token"}));

let capturado = null;
global.document = {
  activeElement: null,
  escuchas: {},
  addEventListener(tipo, fn) { (this.escuchas[tipo] ||= []).push(fn); },
  getElementById(id) {
    return id === "settings-token" ? new Nodo("input", {}, "token") : null;
  },
  querySelector(sel) { return sel === "[data-temporada]" ? raiz : null; },
  querySelectorAll() { return []; },
};
global.window = {
  addEventListener() {},
  location: { hash: "", reload() {} },
  history: { replaceState() {} },
};
global.Orbit = {
  getJson() { return Promise.reject(new Error("sin red")); },
  postJson(url, cuerpo) {
    capturado = {url: url, cuerpo: cuerpo};
    return Promise.resolve({ok: true, data: {label: "ok", config_version_id: 70}});
  },
  enviarUnaVez(_opciones, enviar) { return enviar(); },
  errorTexto() { return ""; },
  fechaCorta(valor) { return String(valor); },
};
vm.runInThisContext(fs.readFileSync(process.argv[1], "utf8"));
document.escuchas.DOMContentLoaded[0]();
boton.escuchas.click[0]();
console.log(JSON.stringify({
  url: capturado && capturado.url,
  meses: capturado && capturado.cuerpo.temporada.meses,
  modo: capturado && capturado.cuerpo.temporada_modo,
}));
"""
    resultado = subprocess.run(
        [
            node,
            "-e",
            guion,
            str(RAIZ / "static" / "js" / "settings.js"),
            "con" if con_atributo else "sin",
        ],
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert resultado.returncode == 0, resultado.stdout + resultado.stderr
    return json.loads(resultado.stdout.strip().splitlines()[-1])


def test_temporadas_guardar_lleva_el_modo_de_ambas_plataformas():
    sin_atributo = _payload_temporada(con_atributo=False)
    con_atributo = _payload_temporada(con_atributo=True)
    assert sin_atributo["modo"] == {}, "sin el hook el payload pierde los modos"
    assert con_atributo["modo"] == {"amazon_us": "shadow", "amazon_mx": "live"}
    assert len(sin_atributo["meses"]) == len(con_atributo["meses"]) == 12
    assert con_atributo["url"] == "/api/ads-optimizer/settings/amazon_mx"


def _dentro_de_details(html: str, posicion: int) -> bool:
    antes = html[:posicion]
    return antes.count("<details") > antes.count("</details>")


def test_temporadas_token_y_guardado_bajo_divulgacion_progresiva(cliente):
    html = cliente.get("/settings/temporadas").text
    token = re.search(
        r'<details[^>]*class="[^"]*settings-token[^"]*"[^>]*>(.*?)</details>',
        html,
        re.DOTALL,
    )
    assert token is not None
    assert "open" not in token.group(0).split(">", 1)[0]
    assert 'id="settings-token"' in token.group(1)
    assert html.count('id="settings-token"') == 1
    guardar = re.search(r'<details[^>]*class="[^"]*temporadas-guardar[^"]*"[^>]*>', html)
    assert guardar is not None and "open" not in guardar.group(0)
    estado = html.index("data-estado-temporada")
    assert _dentro_de_details(html, estado)


def test_goals_una_plataforma_por_vista_y_filas_compactas(cliente):
    html = cliente.get("/settings/goals").text
    assert 'class="settings-layout selector-plataforma-layout goals-layout"' in html
    assert "data-selector-plataforma" in html
    assert 'class="selector-plataforma-rail"' in html
    assert "data-selector-trigger" in html
    assert 'href="#plataforma-amazon_us"' in html
    assert html.count("data-settings-goal=") == 3
    assert "Metas por campaña" in html
    assert "Prioridad:" in html
    assert "pisa a la meta de la plataforma" in html
    assert 'class="goals-fila"' in html
    assert "data-dato-libre" in html
    assert 'data-etiqueta="Target ACoS"' in html
    assert 'data-etiqueta="Precedencia"' in html
    assert "Sin target" in html
    assert "— / —" in html
    assert "campaña sin nombre" in html
    for formulario in re.finditer(r"<form[^>]*data-settings-goal[^>]*>", html):
        assert _dentro_de_details(html, formulario.start())


def test_goals_token_bajo_divulgacion_progresiva(cliente):
    html = cliente.get("/settings/goals").text
    token = re.search(
        r'<details[^>]*class="[^"]*settings-token[^"]*"[^>]*>(.*?)</details>',
        html,
        re.DOTALL,
    )
    assert token is not None
    assert "open" not in token.group(0).split(">", 1)[0]
    assert 'id="settings-token"' in token.group(1)
    assert html.count('id="settings-token"') == 1


def test_vistas_nuevas_sin_css_ni_js_inline():
    for nombre in ("settings.html", "temporadas.html", "goals.html"):
        fuente = (RAIZ / "templates" / nombre).read_text(encoding="utf-8")
        assert "<style" not in fuente
        assert "style=" not in fuente
        assert "onclick=" not in fuente
        for etiqueta in re.findall(r"<script\b[^>]*>", fuente):
            assert "src=" in etiqueta or 'type="application/json"' in etiqueta
        assert "/static/js/settings.js?v={{ asset_version }}" in fuente
        assert "/static/css/settings.css?v={{ asset_version }}" in fuente


def test_css_de_las_vistas_usa_rail_de_190_y_responsive_sin_scroll():
    css = (RAIZ / "static" / "css" / "settings.css").read_text(encoding="utf-8")
    dashboard = (RAIZ / "static" / "css" / "dashboard.css").read_text(encoding="utf-8")
    assert ".selector-plataforma-layout { display: grid; grid-template-columns: 190px" in dashboard
    assert "@media (max-width: 40rem)" in css
    assert "overflow-x: hidden" not in css
    for marca in ("var(--surface)", "var(--line)", "var(--muted)", "var(--accent)"):
        assert marca in css
    for clase in (".temporadas-calendario", ".temporadas-fold", ".goals-fila", ".goals-editor"):
        assert clase in css
