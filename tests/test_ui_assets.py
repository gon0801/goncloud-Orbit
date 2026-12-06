"""La recarga tras un deploy no reutiliza CSS/JS de una version anterior."""

import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from app import ui
from app.main import app


def test_promociones_usa_js_externo_y_no_script_en_linea():
    """La CSP default-src 'self' prohibe el JS en linea: el simulador vive en
    /static/js/promociones.js y el unico <script> sin src es el JSON inerte."""
    plantilla = (Path(ui.__file__).parent / "templates" / "promociones.html").read_text(
        encoding="utf-8"
    )
    assert 'src="/static/js/promociones.js?v={{ asset_version }}"' in plantilla
    assert 'type="application/json" id="datos-promociones"' in plantilla
    assert re.findall(r"<script(?![^>]*(?:src=|type=\"application/json\"))", plantilla) == []
    guion = (Path(ui.__file__).parent / "static" / "js" / "promociones.js").read_text(
        encoding="utf-8"
    )
    assert "Orbit.getJson" in guion
    assert "innerHTML" not in guion


def test_simulador_de_promociones_recalcula_y_pinta_sin_guardar():
    """El JS del simulador pide la cuenta al backend y pinta; no calcula dinero
    ni escribe. Se conduce con un DOM falso y `Orbit.getJson` espiado."""
    import os
    import shutil
    import subprocess

    node = shutil.which("node")
    if not node:
        if "CI" in os.environ:
            pytest.fail("Node es obligatorio en CI para verificar el simulador")
        pytest.skip("Node no disponible")
    guion = r"""
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

class Nodo {
  constructor(id) {
    this.id = id;
    this.value = "";
    this.textContent = "";
    this.hijos = [];
    this.escuchas = {};
  }
  addEventListener(tipo, fn) { (this.escuchas[tipo] ||= []).push(fn); }
  replaceChildren(...nodos) { this.hijos = nodos; }
  appendChild(nodo) { this.hijos.push(nodo); return nodo; }
  despachar(tipo, evento = {}) {
    evento.preventDefault ||= () => {};
    for (const fn of this.escuchas[tipo] || []) fn(evento);
  }
}

const datos = new Nodo("datos-promociones");
datos.textContent = JSON.stringify({
  plataforma: "amazon_mx",
  endpoint: "/api/promos/simulador",
  cargo_permitido: true,
});
const form = new Nodo("promos-simulador");
const producto = new Nodo("sim-producto");
const descuento = new Nodo("sim-descuento");
const cargo = new Nodo("sim-cargo");
const salida = new Nodo("sim-resultado");
producto.value = "7";
descuento.value = "18";
cargo.value = "15";
const nodos = {
  "datos-promociones": datos,
  "promos-simulador": form,
  "sim-producto": producto,
  "sim-descuento": descuento,
  "sim-cargo": cargo,
  "sim-resultado": salida,
};
global.document = { getElementById(id) { return nodos[id] || null; } };
const llamadas = [];
global.Orbit = {
  getJson(url) {
    llamadas.push(url);
    return Promise.resolve({
      ok: true,
      status: 200,
      data: {
        evaluacion: {
          veredicto: "pierdes_dinero",
          motivo: null,
          precio: "820.00",
          descuento: "0.18",
          ganancia_hoy: "100.00",
          ganancia_promo: "-200.00",
          venta_extra: null,
          cargo: null,
          supuesto_reembolso: false,
        },
      },
    });
  },
  etiqueta(codigo) { return String(codigo); },
  dinero(valor) { return "$" + valor; },
  fraccionPct(valor) { return valor + " %"; },
  el(tag, attrs, ...hijos) {
    const nodo = new Nodo(tag);
    nodo.className = (attrs || {}).class || "";
    for (const hijo of hijos) {
      if (hijo === null || hijo === undefined) continue;
      if (typeof hijo === "object") nodo.appendChild(hijo);
      else nodo.appendChild(hijo);
    }
    return nodo;
  },
};

function textoDe(nodo) {
  let texto = nodo.textContent || "";
  for (const hijo of nodo.hijos || []) {
    texto += typeof hijo === "string" ? hijo : textoDe(hijo);
  }
  return texto;
}

vm.runInThisContext(fs.readFileSync(process.argv[1], "utf8"));
form.despachar("submit");
setImmediate(() => {
  assert.equal(llamadas.length, 1, "el submit pide la cuenta al backend");
  assert.match(llamadas[0], /listing_id=7/);
  assert.match(llamadas[0], /descuento_pct=18/);
  assert.match(llamadas[0], /cargo=15/);
  assert.equal(salida.hijos.length, 1, "el resultado reemplaza el mensaje inicial");
  const bloque = salida.hijos[0];
  assert.equal(bloque.hijos.length > 0, true, "la cuenta se pinta dentro del bloque");
  const texto = textoDe(bloque);
  assert.match(texto, /pierdes dinero en cada pieza/, "pierdes_dinero se explica");
  assert.doesNotMatch(texto, /Necesitas vender/, "sin venta extra no se inventa la frase");
  assert.match(texto, /\$820\.00/, "los montos se pintan con $");
  assert.doesNotMatch(texto, /\$—/, "un monto nulo no se pinta como $—");
  assert.equal(llamadas.length, 1, "no hay escrituras: solo GET");
});
"""
    resultado = subprocess.run(
        [node, "-e", guion, str(Path(ui.__file__).parent / "static" / "js" / "promociones.js")],
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    assert resultado.returncode == 0, resultado.stdout + resultado.stderr


def test_html_versiona_todos_los_css_y_js():
    html = TestClient(app).get("/campanas/nuevas").text
    urls = re.findall(r'(?:src|href)="(/static/[^\"]+)"', html)
    activos = [url for url in urls if urlsplit(url).path.endswith((".css", ".js"))]
    assert len(activos) >= 6
    for url in activos:
        version = parse_qs(urlsplit(url).query).get("v", [])
        assert len(version) == 1 and re.fullmatch(r"[a-f0-9]{16}", version[0]), url
        response = TestClient(app).get(url)
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-cache"


def test_css_legacy_y_condicional_exigen_revalidacion():
    cliente = TestClient(app)
    ruta = "/static/css/dashboard.css"
    response = cliente.get(ruta)
    assert response.headers.get("cache-control") == "no-cache"
    condicional = cliente.get(ruta, headers={"If-None-Match": response.headers["etag"]})
    assert condicional.status_code == 304
    assert condicional.headers["cache-control"] == "no-cache"


def test_url_cambia_si_cambia_css_o_js_aunque_tamano_y_fecha_se_conserven(tmp_path):
    import os

    calcular = getattr(ui, "version_estaticos", None)
    assert callable(calcular), "Falta version automatica por contenido"
    archivo = tmp_path / "dashboard.css"
    archivo.write_text("body{color:red}")
    estado = archivo.stat()
    version = calcular(tmp_path)
    assert version == calcular(tmp_path)
    archivo.write_text("body{color:tan}")
    os.utime(archivo, ns=(estado.st_atime_ns, estado.st_mtime_ns))
    assert calcular(tmp_path) != version
    version_css = calcular(tmp_path)
    (tmp_path / "dashboard.js").write_text("const version = 1;")
    assert calcular(tmp_path) != version_css
    assert ui.templates.env.globals["asset_version"] == calcular(
        Path(ui.__file__).parent / "static"
    )
