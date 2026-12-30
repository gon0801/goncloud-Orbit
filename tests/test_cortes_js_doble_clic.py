"""`cortes.js`: cada formulario de /cortes manda una sola peticion a la vez."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from app import ui
from tests.formato_js import con_formato

_GUION = r"""
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
function crearForm(selector, dataset) {
  const form = {
    selector,
    dataset,
    elements: { actor: { value: "a" }, dias: { value: "30" }, token: { value: "t" } },
    estado: { textContent: "" },
    boton: { disabled: false },
    addEventListener(ev, fn) { this.submit = () => fn({ preventDefault() {} }); },
    querySelector(sel) {
      if (sel === "[data-estado]") return this.estado;
      if (sel === "button[type=submit]") return this.boton;
      return null;
    },
  };
  return form;
}
const forms = [
  crearForm("form[data-veto]", { veto: "1" }),
  crearForm("form[data-descarte]", { descarte: "2" }),
  crearForm("form[data-descarte-meli]", { descarteMeli: "3" }),
  crearForm("form[data-bloqueo]", { bloqueo: "aprobar", senal: "s" }),
];
const docEvents = {};
global.document = {
  querySelectorAll(sel) { return forms.filter(f => f.selector === sel); },
  getElementById() { return null; },
  addEventListener(ev, fn) { docEvents[ev] = fn; },
};
Orbit.errorTexto = (data) => data.detail;
Orbit.etiqueta = (codigo) => codigo;
let envios = 0;
let responder;
Orbit.postJson = () => {
  envios += 1;
  return new Promise((ok, falla) => { responder = { ok, falla }; });
};
const esperar = () => new Promise(r => setImmediate(r));
vm.runInThisContext(fs.readFileSync(process.argv[2], "utf8"));
(async () => {
  docEvents.DOMContentLoaded();
  for (const form of forms) {
    const fallos = [
      () => responder.falla(new Error("sin red")),
      () => responder.ok({ ok: false, status: 409, data: { detail: "ya no esta" } }),
      () => responder.ok({ ok: false, status: 401, data: { detail: "Token invalido" } }),
    ];
    for (const fallar of fallos) {
      envios = 0;
      form.submit();
      form.submit();
      assert.equal(envios, 1, form.selector + ": dos clics, un envio");
      assert.equal(form.boton.disabled, true, form.selector + ": bloqueado al enviar");
      fallar();
      await esperar();
      assert.equal(form.boton.disabled, false, form.selector + ": libre tras fallar");
      assert.match(form.estado.textContent, /^Error/);
    }
    envios = 0;
    form.submit();
    responder.ok({ ok: true, status: 200, data: { id: 9, vence_el: "2026-12-30T00:00:00Z" } });
    await esperar();
    const exito = form.estado.textContent;
    form.submit();
    assert.equal(envios, 1, form.selector + ": tras el exito no se reenvia");
    assert.equal(form.boton.disabled, true, form.selector + ": sigue bloqueado");
    assert.equal(form.estado.textContent, exito);
    assert.doesNotMatch(exito, /Error/);
  }
})().catch(err => { console.error(err.message); process.exitCode = 1; });
"""


def test_doble_clic_manda_una_sola_peticion_en_los_cuatro_formularios(tmp_path):
    node = shutil.which("node")
    if not node:
        if "CI" in os.environ:
            pytest.fail("Node es obligatorio en CI para verificar cortes.js")
        pytest.skip("Node no disponible")
    archivo = Path(ui.__file__).resolve().parent / "static" / "js" / "cortes.js"
    arnes = tmp_path / "arnes.js"
    arnes.write_text(con_formato(_GUION), encoding="utf-8")
    resultado = subprocess.run(
        [node, str(arnes), str(archivo)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=15,
    )
    assert resultado.returncode == 0, resultado.stdout + resultado.stderr
