"use strict";
// Arnes de Node para la estimacion de Fabrica: carga fabrica_vistas.js y pinta
// el bloque de una publicacion como lo ve la persona. Se corre con
// `node <este archivo> <ruta fabrica_vistas.js> <json con {est}>` y devuelve
// {principal, detalle} ya en texto. `Orbit` y el registro de etiquetas los
// antepone el guion que lo arma (tests/formato_js.con_formato).
const fs = require("node:fs");
const vm = require("node:vm");

class Elemento {
  constructor(tag) {
    this.tagName = tag;
    this.children = [];
    this.className = "";
    this.textContent = "";
    this.attributes = {};
    this.hidden = false;
    this.title = "";
  }
  append(...items) { this.children.push(...items); }
  appendChild(item) { this.children.push(item); return item; }
  setAttribute(name, value) { this.attributes[name] = String(value); }
  addEventListener() {}
  querySelectorAll() { return []; }
}

global.document = {
  createElement: (tag) => new Elemento(tag),
  createTextNode: (texto) => ({ tagName: "#text", textContent: String(texto), children: [] }),
  getElementById: () => null,
};

vm.runInThisContext(fs.readFileSync(process.argv[2], "utf8"), { filename: "fabrica_vistas.js" });

function texto(nodo) {
  if (!nodo) return "";
  const partes = [];
  if (nodo.textContent !== undefined && nodo.textContent !== "") partes.push(String(nodo.textContent));
  (nodo.children || []).forEach((hijo) => partes.push(texto(hijo)));
  return partes.join(" ");
}

const datos = JSON.parse(fs.readFileSync(process.argv[3], "utf8"));
const piezas = Orbit._fabricaVistas.piezasEstimacion(datos.est);
console.log(JSON.stringify({
  principal: piezas ? texto(piezas.principal).replace(/\s+/g, " ").trim() : null,
  detalle: piezas ? texto(piezas.detalle).replace(/\s+/g, " ").trim() : null,
}));
