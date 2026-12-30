"""Cada formulario de escritura manda una sola peticion a la vez (MELI FIXES 03, 1.3).

Corre cada script real de `app/static/js` en Node sobre un DOM falso minimo, con
`formato.js` real (y su registro de etiquetas) y `Orbit.postJson` falso que deja
la peticion sin responder hasta que el arnes decide.
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from app import ui
from tests.formato_js import con_formato

_JS = Path(ui.__file__).resolve().parent / "static" / "js"

_DOM = r"""
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const creados = [];
function el(extra) {
  const nodo = {
    dataset: {}, elements: {}, attrs: {}, hijos: {}, listas: {}, escuchas: {},
    textContent: "", value: "", disabled: false, checked: false, hidden: false,
    nodos: [], parentNode: null, nextSibling: null, firstChild: null, className: "",
    addEventListener(ev, fn) { (this.escuchas[ev] ||= []).push(fn); },
    fire(ev) {
      (this.escuchas[ev] || []).forEach(f => f({ preventDefault() {}, target: this }));
    },
    querySelector(s) { return this.hijos[s] || null; },
    querySelectorAll(s) { return this.listas[s] || []; },
    setAttribute(n, v) { this.attrs[n] = String(v); },
    getAttribute(n) { return n in this.attrs ? this.attrs[n] : null; },
    removeAttribute(n) { delete this.attrs[n]; },
    appendChild(h) { this.nodos.push(h); return h; },
    append(...h) { this.nodos.push(...h); },
    insertBefore(h) { this.nodos.push(h); return h; },
    replaceChildren(...h) { this.nodos = h; },
    remove() {},
    focus() {},
    closest() { return null; },
    classList: { toggle() {}, add() {}, remove() {} },
    ...extra,
  };
  return nodo;
}
const ids = {};
const listas = {};
const uno = {};
global.document = {
  escuchas: {},
  addEventListener(ev, fn) { (this.escuchas[ev] ||= []).push(fn); },
  getElementById(id) { return ids[id] || null; },
  querySelector(s) { return uno[s] || null; },
  querySelectorAll(s) { return listas[s] || []; },
  createElement() { const n = el(); creados.push(n); return n; },
  createTextNode(t) { return el({ textContent: t }); },
};
global.window = { location: { hash: "", reload() {} }, addEventListener() {}, history: {} };
let envios = [];
const esperar = () => new Promise(r => setImmediate(r));
function preparar() {
  Orbit.postJson = (url, cuerpo) => new Promise((ok, falla) => {
    envios.push({ url, cuerpo, ok, falla });
  });
  Orbit.getJson = () => new Promise(() => {});
}
function cargar() {
  preparar();
  vm.runInThisContext(fs.readFileSync(process.argv[2], "utf8"));
  (document.escuchas.DOMContentLoaded || []).forEach(f => f());
}
const bien = (data) => ({ ok: true, status: 200, data: data || {} });
const mal = () => ({ ok: false, status: 409, data: { detail: "ya no esta" } });
/* Dos clics: una peticion. Con un fallo (HTTP o red) se libera. */
async function dosClics(nombre, clic, respuestaOk) {
  for (const fallo of ["http", "red"]) {
    envios = [];
    clic();
    clic();
    assert.equal(envios.length, 1, nombre + ": dos clics, un envio");
    if (fallo === "http") envios[0].ok(mal());
    else envios[0].falla(new Error("sin red"));
    await esperar(); await esperar();
  }
  envios = [];
  clic();
  clic();
  assert.equal(envios.length, 1, nombre + ": libre tras fallar, y un solo envio");
  envios[0].ok(bien(respuestaOk));
  await esperar(); await esperar();
  clic();
  assert.equal(envios.length, 1, nombre + ": tras el exito no se reenvia");
}
function formulario(campos, extra) {
  const elements = {};
  for (const [n, v] of Object.entries(campos)) elements[n] = el({ value: v, defaultValue: v });
  const form = el({ elements, ...extra });
  const estado = el();
  const boton = el();
  form.hijos["[data-estado]"] = estado;
  form.hijos["button[type=submit]"] = boton;
  return { form, estado, boton };
}
const enviar = (form) => () => form.fire("submit");
"""


@pytest.fixture
def corre(tmp_path):
    def _(script: str, guion: str) -> None:
        _corre(tmp_path, script, guion)

    return _


def _corre(tmp_path: Path, script: str, guion: str) -> None:
    node = shutil.which("node")
    if not node:
        if "CI" in os.environ:
            pytest.fail("Node es obligatorio en CI para verificar los formularios")
        pytest.skip("Node no disponible")
    codigo = con_formato(
        _DOM
        + "(async () => {\n"
        + guion
        + "\n})().catch(err => { console.error(err.message); process.exitCode = 1; });\n"
    )
    arnes = tmp_path / "arnes.js"
    arnes.write_text(codigo, encoding="utf-8")
    resultado = subprocess.run(
        [node, str(arnes), str(_JS / script)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=30,
    )
    assert resultado.returncode == 0, resultado.stdout + resultado.stderr


def test_keywords_danadas_regresar_y_regresar_todas(corre):
    corre(
        "danadas.js",
        r"""
const a = formulario({ actor: "a", token: "t" }, { dataset: { regreso: "1" } });
const b = formulario(
  { actor: "a", token: "t", confirmacion: "REGRESAR 2 KEYWORDS" },
  { dataset: { regresarTodas: "", esperada: "REGRESAR 2 KEYWORDS", plataforma: "amazon_mx" } });
listas["form[data-regreso]"] = [a.form];
listas["form[data-regresar-todas]"] = [b.form];
cargar();
await dosClics("regresar", enviar(a.form), { bid_ahora: "1.00", moneda: "MXN" });
await dosClics("regresar todas", enviar(b.form), { resultados: [{ ok: true }] });
""",
    )


def test_familias_crear_y_asignar(corre):
    corre(
        "familias.js",
        r"""
const c = formulario({ token: "t", nombre: "Cajas", padre_id: "" });
const a = formulario({ token: "t", familia_id: "3" });
ids["familias-crear"] = c.form;
ids["familias-asignar"] = a.form;
listas[".familias-check:checked"] = [el({ value: "7" })];
cargar();
await dosClics("crear familia", enviar(c.form), { nombre: "Cajas" });
await dosClics("asignar", enviar(a.form), { asignados: 1 });
""",
    )


def test_settings_config_goal_temporada_baja_y_mantener_pausada(corre):
    corre(
        "settings.js",
        r"""
const cfg = formulario({ token: "t" }, { attrs: { "data-settings-config": "amazon_mx",
  "data-config-id": "5" } });
const target = el({ value: "20", defaultValue: "25" });
cfg.form.elements = { target_manual_pct: target,
  margen_habilitado: el({ type: "checkbox", checked: false, defaultChecked: false }),
  fraccion: el() };
const goal = formulario({}, { attrs: { "data-settings-goal": "9" } });
goal.form.elements = { target_acos_pct: el({ value: "30", defaultValue: "25" }) };
listas["form[data-settings-config]"] = [cfg.form];
listas["form[data-settings-goal]"] = [goal.form];
const tarjeta = el({ attrs: { "data-config-id": "5", "data-guardada": "false",
  "data-mantener-pausadas": "[]" } });
const guardar = el(), baja = el(), pausada = el({ attrs: { "data-mantener-pausada": "4" } });
["[data-estado-temporada]", "[data-estado-baja]"].forEach(s => { tarjeta.hijos[s] = el(); });
tarjeta.hijos["[data-guardar-temporada]"] = guardar;
tarjeta.hijos["[data-terminar-baja]"] = baja;
tarjeta.listas["[data-mantener-pausada]"] = [pausada];
uno["[data-temporada]"] = tarjeta;
cargar();
await dosClics("config", enviar(cfg.form), { label: "v6" });
await dosClics("goal", enviar(goal.form), {});
await dosClics("temporada", () => guardar.fire("click"), { label: "v7" });
await dosClics("terminar baja", () => baja.fire("click"), {});
await dosClics("mantener pausada", () => pausada.fire("click"), {});
""",
    )


def test_precios_aplicar_goals_y_soltar_compuerta(corre):
    corre(
        "precios.js",
        r"""
const { form, estado } = formulario({ token: "t", actor: "david", go_literal: "",
  pedido: "hoy", mode: "shadow", sin_goal: "" });
form.attrs["data-platform"] = "amazon_mx";
form.elements.sin_goal.checked = true;
const aplicar = el();
form.hijos["[data-aplicar]"] = aplicar;
const vista = el();
form.parentNode = el({ hijos: { "[data-vista]": vista } });
const boton = el({ attrs: { "data-liberar-corrida": "12" } });
const caja = el();
boton.parentNode = caja;
listas["form[data-precios-bar]"] = [form];
listas["[data-liberar-corrida]"] = [boton];
cargar();
form.fire("submit");
envios[0].ok(bien({ huella: "h1", filas: [] }));
await esperar(); await esperar();
await dosClics("aplicar goals", () => aplicar.fire("click"),
  { sembrados: 1, cerrados: 0, lote: 1 });
boton.fire("click");
const soltar = creados.find(n => n.attrs["data-liberar-form"]);
const campo = (nombre) => creados.find(n => n.attrs.name === nombre);
campo("actor").value = "david";
campo("nota").value = "revisado";
await dosClics("soltar compuerta", () => soltar.fire("submit"), {});
""",
    )


_PRECIOS = r"""
const { form, estado } = formulario({ token: "t", actor: "david", go_literal: "",
  pedido: "hoy", mode: "shadow", sin_goal: "" });
form.attrs["data-platform"] = "amazon_mx";
form.elements.sin_goal.checked = true;
const aplicar = el();
form.hijos["[data-aplicar]"] = aplicar;
const vista = el();
form.parentNode = el({ hijos: { "[data-vista]": vista } });
listas["form[data-precios-bar]"] = [form];
cargar();
const aplicados = () => envios.filter(e => e.url.endsWith("/goals/aplicar"));
const marcar = (id) => {
  vista.listas["[data-confirmar]:checked"] = [el({ attrs: { "data-confirmar": id } })];
};
async function responder(envio, data) {
  envio.ok(bien(data));
  await esperar(); await esperar();
}
async function planear(huella) {
  form.fire("submit");
  await responder(envios[envios.length - 1], { huella, filas: [] });
}
const clic = () => aplicar.fire("click");
const nada = { sembrados: 0, cerrados: 0, lote: 1 };
const algo = { sembrados: 1, cerrados: 0, lote: 2 };
const textoVista = () => JSON.stringify(vista.nodos.map(n => n.textContent));
"""


def test_precios_sin_cambios_lo_dice_y_deja_confirmar(corre):
    corre(
        "precios.js",
        _PRECIOS
        + r"""
await planear("h1");
clic();
await responder(aplicados()[0], nada);
assert.match(estado.textContent, /No se puso ni se quitó ninguna meta/);
assert.doesNotMatch(estado.textContent + textoVista(), /Aplicado/);
assert.equal(aplicar.disabled, false, "se puede aplicar de nuevo");
marcar("7");
clic();
assert.equal(aplicados().length, 2, "marcar y aplicar el mismo plan envia");
assert.deepEqual(aplicados()[1].cuerpo.confirmados, [7]);
""",
    )


def test_precios_sin_cambios_y_replanear_la_misma_huella_envia(corre):
    corre(
        "precios.js",
        _PRECIOS
        + r"""
await planear("h1");
clic();
await responder(aplicados()[0], nada);
await planear("h1");
clic();
assert.equal(aplicados().length, 2);
""",
    )


def test_precios_en_vuelo_manda_una_sola_y_avisa(corre):
    corre(
        "precios.js",
        _PRECIOS
        + r"""
await planear("h1");
clic();
clic();
assert.equal(aplicados().length, 1, "doble clic: una peticion");
await planear("h1");
clic();
assert.equal(aplicados().length, 1, "replanear en vuelo no repite el envio");
assert.match(estado.textContent, /ya se está aplicando/);
""",
    )


def test_precios_con_cambios_no_se_repite_sin_planear(corre):
    corre(
        "precios.js",
        _PRECIOS
        + r"""
await planear("h1");
clic();
await responder(aplicados()[0], algo);
clic();
assert.equal(aplicados().length, 1);
""",
    )


def test_precios_con_cambios_y_la_misma_huella_replaneada_envia(corre):
    corre(
        "precios.js",
        _PRECIOS
        + r"""
await planear("h1");
clic();
await responder(aplicados()[0], algo);
await planear("h1");
clic();
assert.equal(aplicados().length, 2);
""",
    )


def test_precios_aplicar_una_parte_y_confirmar_el_resto(corre):
    corre(
        "precios.js",
        _PRECIOS
        + r"""
await planear("h1");
clic();
await responder(aplicados()[0], algo);
await planear("h2");
marcar("7");
clic();
assert.equal(aplicados().length, 2);
assert.deepEqual(aplicados()[1].cuerpo.confirmados, [7]);
""",
    )


def test_productos_guardar_limites(corre):
    corre(
        "productos_pausa.js",
        r"""
const campos = formulario({ clics: "5", gasto: "100" }).form;
campos.dataset.moneda = "MXN";
campos.elements.clics.defaultValue = "1";
const g = formulario({ token: "t" }, { dataset: { configId: "3", plataforma: "amazon_mx",
  guardados: "true" } });
ids["limites-simular"] = campos;
ids["limites-guardar"] = g.form;
ids["pausa-cancelar"] = el();
ids["pausa-confirmar-form"] = el();
cargar();
await dosClics("limites", enviar(g.form), { label: "v4" });
""",
    )


def test_productos_reponer_reponer_adoptados_y_recrear(corre):
    corre(
        "productos.js",
        r"""
const zona = el();
const r = formulario(
  { confirmacion: "REGRESAR 1 ANUNCIOS", actor: "david", token: "t" },
  { dataset: { retiros: "8", esperada: "REGRESAR 1 ANUNCIOS" } });
r.form.hijos["[data-resultado]"] = zona;
r.form.parentNode = el({ hijos: { "[data-resultado]": zona } });
r.form.closest = () => el({ hijos: { "[data-resultado]": zona } });
listas["form[data-reponer]"] = [r.form];
cargar();
await dosClics("reponer", enviar(r.form), { repuestos: 1, total: 1, anuncios: [],
  adoptados: [2], requieren_recreacion: [3] });
const botones = creados.filter(n => n.textContent.startsWith("Regresar también")
  || n.textContent === "Recrear los archivados");
assert.equal(botones.length, 2);
for (const boton of botones) {
  const caja = creados.filter(n => n.nodos.includes(boton))[0];
  const entrada = caja.nodos.find(n => n.placeholder);
  entrada.value = entrada.placeholder;
  await dosClics(boton.textContent, () => boton.fire("click"),
    { repuestos: 1, recreados: 1, total: 1, anuncios: [] });
}
""",
    )


_PROMOS = r"""
const token = el({ value: "tk" });
ids["datos-promociones"] = el({ textContent: "{\"plataforma\":\"meli\"}" });
ids["sim-producto"] = el();
ids["sim-descuento"] = el();
ids["sim-resultado"] = el();
ids["promos-token"] = token;
const aviso = el();
ids["promos-write-resultado"] = aviso;
function accionMeli(tipo, oferta) {
  const boton = el(), salida = el(), precio = el({ value: "900" }), tope = el();
  const form = el({
    dataset: { accion: tipo, promoRef: "P-1", claveOferta: "", externo: oferta,
      endpoint: "/api/promos/meli/" + tipo, precioReferencia: "1000", topePct: "30" },
    elements: tipo === "aplicar" ? { precio } : {},
  });
  form.hijos["[data-estado-accion]"] = salida;
  form.hijos[tipo === "aplicar" ? "[data-accion-aplicar]" : "[data-accion-salir]"] = boton;
  form.hijos["button[type=submit]"] = boton;
  form.hijos["[data-tope-precio]"] = tope;
  return { form, boton, salida, precio };
}
"""


def test_promos_meli_doble_clic_ni_editando_el_precio(corre):
    corre(
        "promociones.js",
        _PROMOS
        + r"""
const a = accionMeli("aplicar", "MLM1");
const s = accionMeli("salir", "MLM1");
const otra = accionMeli("salir", "MLM2");
listas["form.promo-accion-form"] = [a.form, s.form, otra.form];
cargar();
const editarPrecio = () => { a.precio.value = "950"; a.precio.fire("input"); };
envios = [];
a.form.fire("submit");
editarPrecio();
a.form.fire("submit");
assert.equal(envios.length, 1, "aplicar, editar precio, aplicar: un envio");
assert.equal(a.boton.disabled, true, "editar el precio no reabre Aplicar");
s.form.fire("submit");
assert.equal(envios.length, 1, "salir de la misma oferta comparte el candado");
otra.form.fire("submit");
assert.equal(envios.length, 2, "otra oferta no queda bloqueada");
envios[0].ok(bien({ estado: "aceptada" }));
await esperar(); await esperar();
editarPrecio();
a.form.fire("submit");
assert.equal(envios.length, 2, "tras el exito no se reenvia");
""",
    )


def test_promos_meli_fallo_o_rechazo_libera_y_respeta_el_tope(corre):
    corre(
        "promociones.js",
        _PROMOS
        + r"""
const a = accionMeli("aplicar", "MLM1");
listas["form.promo-accion-form"] = [a.form];
cargar();
for (const responder of [
  e => e.falla(new Error("sin red")),
  e => e.ok(mal()),
  e => e.ok(bien({ estado: "rechazada", motivo: "la plataforma rechazó la acción" })),
]) {
  envios = [];
  a.form.fire("submit");
  assert.equal(envios.length, 1);
  responder(envios[0]);
  await esperar(); await esperar();
  assert.equal(a.boton.disabled, false, "tras fallo o rechazo queda libre");
}
a.precio.value = "10";
a.precio.fire("input");
assert.equal(a.boton.disabled, true, "fuera del tope sigue deshabilitado");
""",
    )


def test_promos_amazon_bloquea_el_sku_enviado_y_no_los_demas(corre):
    corre(
        "promociones.js",
        _PROMOS
        + r"""
const aplicar = el(), salir = el(), precio = el({ value: "80" });
const producto = el({ value: "SKU-A" });
producto.selectedOptions = [el({ dataset: { precioReferencia: "100" } })];
const inicio = el({ value: "2026-12-30T10:00" }), fin = el({ value: "2026-12-31T10:00" });
const form = el({ dataset: { topePct: "30", modoEscritura: "live",
  endpointAplicar: "/aplicar", endpointSalir: "/salir" } });
form.hijos["[data-accion-aplicar]"] = aplicar;
form.hijos["[data-accion-salir]"] = salir;
ids["promos-amazon-form"] = form;
ids["promos-amazon-producto"] = producto;
ids["promos-amazon-precio"] = precio;
ids["promos-amazon-inicio"] = inicio;
ids["promos-amazon-fin"] = fin;
ids["promos-amazon-tope"] = el();
cargar();
const elegir = sku => { producto.value = sku; producto.fire("change"); };
form.fire("submit");
precio.fire("input");
form.fire("submit");
salir.fire("click");
assert.equal(envios.length, 1, "Aplicar, editar precio, Aplicar y Salir: un envio");
assert.equal(aplicar.disabled, true);
assert.equal(salir.disabled, true);
elegir("SKU-B");
assert.equal(salir.disabled, false, "otro SKU no queda bloqueado");
salir.fire("click");
assert.equal(envios.length, 2, "Salir en otro SKU sale");
assert.equal(envios[1].cuerpo.externo, "SKU-B");
envios[0].ok(bien({ estado: "aceptada" }));
await esperar(); await esperar();
elegir("SKU-A");
assert.equal(aplicar.disabled, true, "el SKU ya aplicado sigue bloqueado");
salir.fire("click");
assert.equal(envios.length, 2);
""",
    )


@pytest.mark.parametrize(
    "estado,frase",
    [
        ("aceptada", "Aceptada"),
        ("rechazada", "Rechazada"),
        (
            "enviada_sin_acuse",
            "Enviada, sin respuesta de la plataforma: la próxima lectura lo confirma",
        ),
        ("terminada_sin_observar", "Terminada sin poder confirmarla"),
    ],
)
def test_promos_no_muestran_codigos_internos(corre, estado, frase):
    corre(
        "promociones.js",
        _PROMOS
        + r"""
const a = accionMeli("aplicar", "MLM1");
listas["form.promo-accion-form"] = [a.form];
const form = el({ dataset: { topePct: "30", modoEscritura: "live",
  endpointAplicar: "/aplicar", endpointSalir: "/salir" } });
form.hijos["[data-accion-aplicar]"] = el();
form.hijos["[data-accion-salir]"] = el();
ids["promos-amazon-form"] = form;
ids["promos-amazon-producto"] = el({ value: "SKU-A" });
ids["promos-amazon-precio"] = el({ value: "80" });
ids["promos-amazon-inicio"] = el({ value: "2026-12-30T10:00" });
ids["promos-amazon-fin"] = el({ value: "2026-12-31T10:00" });
ids["promos-amazon-tope"] = el();
cargar();
const [frase, estado] = ["FRASE", "ESTADO"];
a.form.fire("submit");
const motivo = "la siguiente lectura confirma";
envios[0].ok(bien({ estado, motivo }));
await esperar(); await esperar();
assert.ok(a.salida.textContent.includes(motivo), "meli sin motivo");
assert.ok(a.salida.textContent.includes(frase), "meli: " + a.salida.textContent);
assert.ok(!a.salida.textContent.includes("_"), a.salida.textContent);
form.fire("submit");
envios[1].ok(bien({ estado, motivo }));
await esperar(); await esperar();
assert.ok(aviso.textContent.includes(motivo), "amazon sin motivo");
assert.ok(aviso.textContent.includes(frase), "amazon: " + aviso.textContent);
assert.ok(!aviso.textContent.includes("_"), aviso.textContent);
""".replace("FRASE", frase).replace("ESTADO", estado),
    )


def test_promos_sin_acuse_no_dicen_que_la_plataforma_respondio(corre):
    corre(
        "promociones.js",
        _PROMOS
        + r"""
const a = accionMeli("aplicar", "MLM1");
listas["form.promo-accion-form"] = [a.form];
const form = el({ dataset: { topePct: "30", modoEscritura: "live",
  endpointAplicar: "/aplicar", endpointSalir: "/salir" } });
form.hijos["[data-accion-aplicar]"] = el();
form.hijos["[data-accion-salir]"] = el();
ids["promos-amazon-form"] = form;
ids["promos-amazon-producto"] = el({ value: "SKU-A" });
ids["promos-amazon-precio"] = el({ value: "80" });
ids["promos-amazon-inicio"] = el({ value: "2026-12-30T10:00" });
ids["promos-amazon-fin"] = el({ value: "2026-12-31T10:00" });
ids["promos-amazon-tope"] = el();
cargar();
a.form.fire("submit");
envios[0].ok(bien({ estado: "enviada_sin_acuse" }));
await esperar(); await esperar();
assert.ok(!aviso.textContent.includes("respondió"), "meli: " + aviso.textContent);
form.fire("submit");
envios[1].ok(bien({ estado: "enviada_sin_acuse" }));
await esperar(); await esperar();
assert.equal(aviso.textContent.split("próxima lectura").length, 2, aviso.textContent);
""",
    )
