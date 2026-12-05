import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from app import ui


def _base(pantalla: str) -> str:
    return ui.templates.env.get_template("base.html").render(pantalla=pantalla)


def test_subnavegacion_agrupa_todas_las_rutas():
    esperado = {
        "cortes": ("Oportunidades", "/gasto-sin-venta", "/inertes"),
        "gasto-sin-venta": ("Oportunidades", "/cortes", "/busquedas-sin-venta"),
        "busquedas-sin-venta": ("Oportunidades", "/cortes", "/keywords-danadas"),
        "keywords-danadas": ("Oportunidades", "/cortes", "/productos-sin-clics"),
        "productos-sin-clics": ("Oportunidades", "/cortes", "/inertes"),
        "inertes": ("Oportunidades", "/cortes", "/promociones"),
        "promociones": ("Oportunidades", "/cortes", "/promociones"),
        "decisiones": ("Decisiones", "/ruido", "/decisiones"),
        "ruido": ("Decisiones", "/decisiones", "/ruido"),
        "contribucion": ("Rendimiento", "/donde-poner-el-dinero", "/contribucion"),
        "donde-poner-el-dinero": ("Rendimiento", "/contribucion", "/donde-poner-el-dinero"),
        "precios": ("Catálogo", "/reputacion", "/envios"),
        "reputacion": ("Catálogo", "/precios", "/envios"),
        "envios": ("Catálogo", "/reputacion", "/familias"),
        "familias": ("Catálogo", "/precios", "/envios"),
        "settings": ("Configuración", "/settings/temporadas", "/settings/goals"),
        "temporadas": ("Configuración", "/settings", "/settings/goals"),
        "goals": ("Configuración", "/settings", "/settings/temporadas"),
    }
    for pantalla, (grupo, primera, ultima) in esperado.items():
        html = _base(pantalla)
        assert f"Secciones de {grupo}" in html
        assert f'href="{primera}"' in html
        assert f'href="{ultima}"' in html
        assert 'class="subnavegacion"' in html


def test_el_shell_no_fija_dos_canales_ni_asume_amazon_o_meli():
    """El chrome ya no anuncia «Ads · Amazon y Mercado Libre» ni pinta las
    plataformas con un mapeo fijo de dos canales: el nombre sale del registro
    de etiquetas, que es extensible a N canales."""
    html = _base("resumen")
    assert "Ads · Amazon y Mercado Libre" not in html
    assert 'class="canal-actual"' not in html
    shell = (Path(ui.__file__).resolve().parent / "static" / "js" / "shell.js").read_text(
        encoding="utf-8"
    )
    assert 'plataforma === "amazon_mx" ? "MX" : "US"' not in shell
    assert 'Orbit.etiqueta(plataforma, "plataforma")' in shell


def test_promociones_entra_al_grupo_oportunidades():
    """PROMOCIONES 01 P5: el grupo pasa de 6 a 7 opciones y la pantalla nueva
    lleva el enlace exacto y la seccion activa."""
    html = _base("promociones")
    nav = re.search(r'<nav class="subnavegacion"[^>]*>.*?</nav>', html, re.DOTALL)
    assert nav is not None
    bloque = nav.group(0)
    enlaces = re.findall(r'<a href="([^"]+)"', bloque)
    assert enlaces[-1] == "/promociones"
    assert len(enlaces) == 7
    assert ">Promociones</a>" in bloque
    assert re.search(r'<a href="/promociones"[^>]*aria-current="page"', bloque)
    movil = re.search(r'<nav class="tab-bar"[^>]*>(.*)</nav>\s*<script', html, re.DOTALL)
    assert movil is not None
    assert re.search(
        r'<a class="tab tab-activo" href="/cortes" aria-current="page">', movil.group(1)
    )


def test_subnavegacion_movil_usa_select_nativo_y_conserva_enlaces():
    """En escritorio siguen los enlaces de `nav.subnavegacion`; en movil el
    mismo grupo se elige con un `<select>` nativo, sin pestañas con scroll."""
    html = _base("cortes")
    nav = re.search(r'<nav class="subnavegacion"[^>]*>.*?</nav>', html, re.DOTALL)
    assert nav is not None
    bloque = nav.group(0)
    assert 'class="subnavegacion-movil"' in bloque
    select = re.search(
        r'<select[^>]*id="subnavegacion-select"[^>]*>.*?</select>', bloque, re.DOTALL
    )
    assert select is not None, "falta el selector nativo de subnavegacion"
    assert 'aria-label="Secciones de Oportunidades"' in select.group(0)
    ir = re.search(r'<button[^>]*id="subnavegacion-ir"[^>]*>Ir</button>', bloque)
    assert ir is not None, "falta el boton Ir que confirma la seccion elegida"
    assert 'type="button"' in ir.group(0)
    opciones = re.findall(r'<option value="([^"]+)"([^>]*)>', select.group(0))
    enlaces = re.findall(r'<a href="([^"]+)"', bloque)
    assert [valor for valor, _ in opciones] == enlaces
    assert len(opciones) == 7
    elegida = {valor: atributos for valor, atributos in opciones}
    assert " selected" in elegida["/cortes"]
    assert 'aria-current="page"' in bloque


def test_selector_plataforma_parcial_rail_y_hoja_sin_canales_fijos():
    """El parcial reutilizable dibuja rail, disparador y hoja inferior a partir
    de una lista de plataformas: no conoce nombres de canal."""
    opciones = [
        {
            "id": "canal_uno",
            "nombre": "Canal Uno",
            "detalle": "4 campañas · MXN",
            "href": "/vista?plataforma=canal_uno",
        },
        {
            "id": "canal_dos",
            "nombre": "Canal Dos",
            "detalle": "2 campañas · USD",
            "href": "/vista?plataforma=canal_dos",
        },
        {
            "id": "canal_tres",
            "nombre": "Canal Tres",
            "detalle": "1 campaña · MXN",
            "href": "/vista?plataforma=canal_tres",
        },
    ]
    html = ui.templates.env.get_template("_selector_plataforma.html").render(
        selector_plataformas=opciones, selector_actual="canal_dos"
    )
    assert "data-selector-plataforma" in html
    assert 'class="selector-plataforma-rail"' in html
    assert "data-selector-trigger" in html
    assert 'aria-expanded="false"' in html
    hoja = re.search(r"<div[^>]*data-selector-hoja[^>]*>", html)
    assert hoja is not None and "hidden" in hoja.group(0), "la hoja inferior nace oculta"
    assert 'role="dialog"' in hoja.group(0)
    for opcion in opciones:
        assert f'href="{opcion["href"]}"' in html
        assert opcion["nombre"] in html
    rail = html.split('class="selector-plataforma-rail"', 1)[1].split("</nav>", 1)[0]
    assert rail.count('aria-current="page"') == 1
    assert "Canal Dos" in rail
    assert "Amazon" not in html and "Mercado Libre" not in html
    assert "style=" not in html and "onclick=" not in html and "<script" not in html


def test_selector_plataforma_escala_a_cualquier_numero_de_canales():
    opciones = [
        {
            "id": f"canal_{indice}",
            "nombre": f"Canal {indice}",
            "detalle": f"{indice} campañas",
            "href": f"/vista?plataforma=canal_{indice}",
        }
        for indice in range(7)
    ]
    html = ui.templates.env.get_template("_selector_plataforma.html").render(
        selector_plataformas=opciones, selector_actual="canal_5"
    )
    for opcion in opciones:
        assert f'href="{opcion["href"]}"' in html
        assert opcion["nombre"] in html


def test_shell_cablea_select_movil_y_hoja_de_plataforma():
    """El JS abre y cierra la hoja inferior con boton, clic fuera, Escape y
    devuelve el foco; el select movil solo navega al confirmar con «Ir»."""
    node = shutil.which("node")
    if not node:
        if "CI" in os.environ:
            pytest.fail("Node es obligatorio en CI para verificar el shell")
        pytest.skip("Node no disponible")
    shell = Path(ui.__file__).resolve().parent / "static" / "js" / "shell.js"
    guion = r"""
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

class Nodo {
  constructor(id) {
    this.id = id;
    this.hidden = true;
    this.value = "";
    this.atributos = {};
    this.escuchas = {};
    this.hijos = [];
    this.textContent = "";
  }
  addEventListener(tipo, fn) { (this.escuchas[tipo] ||= []).push(fn); }
  setAttribute(nombre, valor) { this.atributos[nombre] = String(valor); }
  getAttribute(nombre) { return this.atributos[nombre]; }
  focus() { document.activeElement = this; }
  contains(otro) { return otro === this || this.hijos.includes(otro); }
  querySelector(selector) {
    if (selector === "[data-selector-trigger]") return this.trigger || null;
    if (selector === "[data-selector-hoja]") return this.hoja || null;
    if (selector === "a, button") return this.primerEnlace || null;
    if (selector === "option[selected]") return this.opcionActual || null;
    return null;
  }
  despachar(tipo, evento = {}) {
    evento.target ||= this;
    for (const fn of this.escuchas[tipo] || []) fn(evento);
    if (tipo === "click") document.despachar(tipo, evento);
  }
}

const fuera = new Nodo("fuera");
const enlace = new Nodo("opcion");
const boton = new Nodo("disparador");
const hoja = new Nodo("hoja");
const selector = new Nodo("selector");
const select = new Nodo("subnavegacion-select");
const ir = new Nodo("subnavegacion-ir");
select.opcionActual = new Nodo("seccion-actual");
select.opcionActual.value = "/cortes";
selector.trigger = boton;
selector.hoja = hoja;
hoja.primerEnlace = enlace;
const navegado = [];
global.window = {
  location: { assign(destino) { navegado.push(destino); } },
  escuchas: {},
  addEventListener(tipo, fn) { (this.escuchas[tipo] ||= []).push(fn); },
  despachar(tipo) { for (const fn of this.escuchas[tipo] || []) fn(); },
};
global.document = {
  activeElement: null,
  escuchas: {},
  addEventListener(tipo, fn) { (this.escuchas[tipo] ||= []).push(fn); },
  despachar(tipo, evento) {
    for (const fn of this.escuchas[tipo] || []) fn(evento);
  },
  getElementById(id) {
    if (id === "subnavegacion-select") return select;
    if (id === "subnavegacion-ir") return ir;
    return null;
  },
  querySelectorAll(sel) { return sel === "[data-selector-plataforma]" ? [selector] : []; },
};
global.Orbit = { getJson() { return Promise.reject(new Error("API caida")); } };
vm.runInThisContext(fs.readFileSync(process.argv[1], "utf8"));
document.escuchas.DOMContentLoaded[0]();

select.value = "/campanas";
select.despachar("change");
assert.deepEqual(navegado, [], "el select no navega al cambiar: las flechas no deben cargar");
ir.despachar("click");
assert.deepEqual(navegado, ["/campanas"], "el boton Ir navega al value elegido");
assert.equal(select.value, "/cortes", "antes de navegar el select vuelve a la seccion actual");

select.value = "/gasto-sin-venta";
window.despachar("pageshow");
assert.equal(select.value, "/cortes", "al volver por historial el select vuelve a la actual");

boton.despachar("click");
assert.equal(hoja.hidden, false, "el disparador abre la hoja inferior");
assert.equal(boton.getAttribute("aria-expanded"), "true");
assert.equal(document.activeElement, enlace, "el foco entra a la primera opcion");

document.despachar("click", { target: fuera });
assert.equal(hoja.hidden, true, "un clic fuera cierra la hoja");
assert.equal(boton.getAttribute("aria-expanded"), "false");

boton.despachar("click");
hoja.despachar("keydown", { key: "Escape", target: enlace });
assert.equal(hoja.hidden, true, "Escape cierra la hoja");
assert.equal(document.activeElement, boton, "Escape devuelve el foco al disparador");
"""
    resultado = subprocess.run(
        [node, "-e", guion, str(shell)],
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    assert resultado.returncode == 0, resultado.stdout + resultado.stderr


def test_crear_campana_es_accion_y_configuracion_es_destino():
    campanas = _base("campanas")
    settings = _base("settings")
    assert 'href="/campanas/nuevas"' in campanas
    assert 'aria-label="Secciones de Campañas"' not in campanas
    assert 'href="/settings"' in settings
    assert 'aria-current="page"' in settings


def test_configuracion_agrupa_sus_tres_vistas_y_marca_el_padre():
    """Bloque 9: Configuración es un grupo con Plataformas, Temporadas y Goals.
    El enlace del sidebar apunta a /settings; en la vista exacta lleva
    aria-current="page" y en sus hermanas aria-current="true"."""
    for pantalla, destino in (
        ("settings", "/settings"),
        ("temporadas", "/settings/temporadas"),
        ("goals", "/settings/goals"),
    ):
        html = _base(pantalla)
        sidebar = re.search(r'<nav id="nav-secciones"[^>]*>(.*?)</nav>', html, re.DOTALL)
        assert sidebar is not None
        enlace = re.search(r'<a href="/settings"[^>]*>Configuración</a>', sidebar.group(1))
        assert enlace is not None
        if pantalla == "settings":
            assert 'aria-current="page"' in enlace.group(0)
        else:
            assert 'aria-current="true"' in enlace.group(0)
        assert 'class="subnavegacion"' in html
        assert f'href="{destino}"' in html


def test_encabezado_sin_rectangulos_de_contexto():
    """El header deja solo la accion principal y el boton de tema; los
    contadores del menu se siguen pintando desde shell.js."""
    for pantalla in ("resumen", "campanas", "envios"):
        html = _base(pantalla)
        assert 'class="leyenda-zona"' not in html
        assert 'id="watermark-resumen"' not in html
        assert 'class="alcance"' not in html
        assert "Horas del centro de México" not in html
        assert "Cifras hasta" not in html
        assert 'id="propuestas-contador"' in html
        assert 'id="reputacion-contador"' in html
        assert 'id="envios-contador"' in html
        assert 'id="ciclo-resumen"' in html
        assert 'id="btn-tema"' in html


def test_fabrica_marca_campanas_en_el_sidebar_no_solo_en_movil():
    html = _base("fabrica")
    sidebar = re.search(r'<nav id="nav-secciones"[^>]*>(.*?)</nav>', html, re.DOTALL)
    assert sidebar is not None
    campanas = re.search(r'<a href="/campanas"[^>]*>', sidebar.group(1))
    assert campanas is not None
    assert 'class="nav-activo"' in campanas.group(0)
    assert 'aria-current="true"' in campanas.group(0)
    movil = re.search(r'<nav class="tab-bar"[^>]*>(.*)</nav>\s*<script', html, re.DOTALL)
    assert movil is not None
    assert re.search(
        r'<a class="tab tab-activo" href="/campanas" aria-current="page">', movil.group(1)
    )


def test_menu_mas_funciona_sin_badges_y_con_apis_caidas():
    node = shutil.which("node")
    if not node:
        if "CI" in os.environ:
            pytest.fail("Node es obligatorio en CI para verificar el menu movil")
        pytest.skip("Node no disponible")
    shell = Path(ui.__file__).resolve().parent / "static" / "js" / "shell.js"
    guion = r"""
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

class Nodo {
  constructor(id) {
    this.id = id;
    this.hidden = true;
    this.atributos = {};
    this.escuchas = {};
    this.hijos = [];
    this.textContent = "";
  }
  addEventListener(tipo, fn) {
    (this.escuchas[tipo] ||= []).push(fn);
  }
  setAttribute(nombre, valor) {
    this.atributos[nombre] = String(valor);
  }
  getAttribute(nombre) {
    return this.atributos[nombre];
  }
  focus() {
    document.activeElement = this;
  }
  querySelector(selector) {
    return selector === "a" ? this.enlace : null;
  }
  contains(otro) {
    return otro === this || this.hijos.includes(otro);
  }
  replaceChildren() {}
  append() {}
  despachar(tipo, evento = {}) {
    evento.target ||= this;
    for (const fn of this.escuchas[tipo] || []) fn(evento);
    if (tipo === "click") document.despachar(tipo, evento);
  }
}

async function probar(conBadges) {
  const boton = new Nodo("nav-mas-toggle");
  const menu = new Nodo("nav-mas");
  const enlace = new Nodo("rendimiento");
  const etiqueta = new Nodo("etiqueta");
  menu.enlace = enlace;
  boton.hijos.push(etiqueta);
  const nodos = {"nav-mas-toggle": boton, "nav-mas": menu};
  if (conBadges) {
    for (const id of ["propuestas-contador", "ciclo-resumen"]) {
      nodos[id] = new Nodo(id);
    }
  }
  global.document = {
    activeElement: null,
    escuchas: {},
    addEventListener(tipo, fn) {
      (this.escuchas[tipo] ||= []).push(fn);
    },
    despachar(tipo, evento) {
      for (const fn of this.escuchas[tipo] || []) fn(evento);
    },
    getElementById(id) {
      return nodos[id] || null;
    },
    querySelectorAll() {
      return [];
    },
    createElement() {
      return new Nodo("creado");
    },
  };
  global.Orbit = {
    getJson() {
      return Promise.reject(new Error("API caida"));
    },
  };
  vm.runInThisContext(fs.readFileSync(process.argv[1], "utf8"));
  document.escuchas.DOMContentLoaded[0]();

  boton.despachar("click", {target: etiqueta});
  assert.equal(menu.hidden, false, "el menu abre aunque el click venga del contenido del boton");
  assert.equal(boton.getAttribute("aria-expanded"), "true");
  assert.equal(document.activeElement, enlace, "el foco entra al primer destino");

  menu.despachar("keydown", {key: "Escape", target: enlace});
  assert.equal(menu.hidden, true, "Escape cierra el menu");
  assert.equal(boton.getAttribute("aria-expanded"), "false");
  assert.equal(document.activeElement, boton, "Escape devuelve el foco al boton");

  boton.despachar("click");
  document.despachar("click", {target: new Nodo("fuera")});
  assert.equal(menu.hidden, true, "un click fuera cierra el menu");
  await new Promise(resolve => setImmediate(resolve));
}

(async () => {
  await probar(false);
  await probar(true);
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
"""
    resultado = subprocess.run(
        [node, "-e", guion, str(shell)],
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    assert resultado.returncode == 0, resultado.stdout + resultado.stderr
