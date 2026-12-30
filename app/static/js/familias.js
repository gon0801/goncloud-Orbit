(function () {
"use strict";
// JS de /familias (A2). Vive en /static por la CSP default-src 'self'.
// Token SOLO en header x-orbit-token (mismo patron que settings.js): cada
// formulario de escritura lo pide en su campo `token`; `#familias-token`
// queda como respaldo historico.
// Bloque 6A: alterna las vistas Productos / Arbol y conserva la plataforma
// elegida en el selector compartido.

function tokenFamilias(form) {
  var local = form ? form.querySelector("[name=token]") : null;
  if (local) return local.value;
  var campo = document.getElementById("familias-token");
  return campo ? campo.value : "";
}

function plataformaActual() {
  var campo = document.querySelector("#familias-filtros [name=plataforma]");
  return campo && campo.value ? campo.value : "amazon_mx";
}

function postFamilias(form, url, cuerpo) {
  return Orbit.postJson(url, cuerpo, tokenFamilias(form));
}

function enviaFamilias(form, estado, errorRed, enviar) {
  Orbit.enviarUnaVez(
    {
      llave: form,
      botones: [form.querySelector("button[type=submit]")],
      estado: estado,
      errorRed: errorRed,
    },
    enviar
  );
}

function crearFamilia(form, plataforma) {
  var estado = form.querySelector("[data-estado]");
  var nombre = form.elements.nombre.value.trim();
  var padre = form.elements.padre_id.value;
  if (!nombre) {
    estado.textContent = "Escribe el nombre de la familia.";
    return;
  }
  var cuerpo = { platform: plataforma, nombre: nombre };
  if (padre) cuerpo.padre_id = Number(padre);
  enviaFamilias(form, estado, "Error de red al crear la familia.", function () {
    return postFamilias(form, "/api/familias", cuerpo).then(function (r) {
      if (!r.ok) return { ok: false, texto: "Error: " + Orbit.errorTexto(r.data, r.status) };
      window.location.reload();
      return { ok: true, texto: "Familia creada: " + r.data.nombre };
    });
  });
}

function asignarSeleccionados(form) {
  var estado = form.querySelector("[data-estado]");
  var familiaId = form.elements.familia_id.value;
  var ids = Array.prototype.map.call(
    document.querySelectorAll(".familias-check:checked"),
    function (c) { return Number(c.value); }
  );
  if (!familiaId) {
    estado.textContent = "Elige la familia destino.";
    return;
  }
  if (!ids.length) {
    estado.textContent = "Selecciona al menos un producto.";
    return;
  }
  var cuerpo = { familia_id: Number(familiaId), product_ids: ids };
  enviaFamilias(form, estado, "Error de red al asignar.", function () {
    return postFamilias(form, "/api/familias/asignar", cuerpo).then(function (r) {
      if (!r.ok) return { ok: false, texto: "Error: " + Orbit.errorTexto(r.data, r.status) };
      window.location.reload();
      return { ok: true, texto: "Asignados: " + r.data.asignados };
    });
  });
}

function cambiarVista(vista) {
  document.querySelectorAll("[data-vista-panel]").forEach(function (panel) {
    panel.hidden = panel.getAttribute("data-vista-panel") !== vista;
  });
  document.querySelectorAll("[data-vista-familias]").forEach(function (boton) {
    var activo = boton.getAttribute("data-vista-familias") === vista;
    boton.classList.toggle("activa", activo);
    boton.setAttribute("aria-pressed", activo ? "true" : "false");
  });
  var selector = document.querySelector("[data-vista-movil]");
  if (selector) selector.value = vista;
}

document.addEventListener("DOMContentLoaded", function () {
  var crear = document.getElementById("familias-crear");
  if (crear) {
    crear.addEventListener("submit", function (evento) {
      evento.preventDefault();
      crearFamilia(crear, plataformaActual());
    });
  }
  var asignar = document.getElementById("familias-asignar");
  if (asignar) {
    asignar.addEventListener("submit", function (evento) {
      evento.preventDefault();
      asignarSeleccionados(asignar);
    });
  }
  var selector = document.querySelector("[data-vista-movil]");
  if (selector) {
    selector.addEventListener("change", function () {
      cambiarVista(selector.value);
    });
  }
  document.querySelectorAll("[data-vista-familias]").forEach(function (boton) {
    boton.addEventListener("click", function () {
      cambiarVista(boton.getAttribute("data-vista-familias"));
    });
  });
});
})();
