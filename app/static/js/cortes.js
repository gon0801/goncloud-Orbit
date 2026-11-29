(function () {
"use strict";
// JS de la pantalla de propuestas (ORBIT 04 3.1; CORTES UI 01: el boton dice
// Rechazar). Vive en /static por la CSP `default-src 'self'`: los <script>
// inline y los handlers on*= quedan BLOQUEADOS por esa politica. El boton
// abre el mini-form de su fila y el submit hace fetch POST
// /api/ads-optimizer/veto con el token en el header x-orbit-token (la query
// string JAMAS autentica, sellado 18). El fetch y el payload NO cambian.

// CLARIDAD 01 C.3: el 422 de FastAPI trae detail como lista de
// {loc, msg}; un 401/409 lo trae como texto. Sin esto se pinta
// "[object Object]".
var CAMPOS = { dias: "Días", actor: "Actor", queue_id: "Propuesta" };

function mensajeError(data, status) {
  return Orbit.errorTexto(data, status, CAMPOS);
}

function fechaLegible(iso) {
  var fecha = new Date(iso);
  if (!iso || isNaN(fecha.getTime())) return "?";
  return (
    fecha.toLocaleString("es-MX", {
      dateStyle: "long",
      timeStyle: "short",
      timeZone: "America/Mexico_City",
    }) + " (hora del centro de México)"
  );
}

function vetar(form) {
  var estado = form.querySelector("[data-estado]");
  estado.textContent = "Enviando…";
  var cuerpo = {
    queue_id: Number(form.dataset.veto),
    actor: form.elements.actor.value,
    dias: Number(form.elements.dias.value),
  };
  Orbit.postJson("/api/ads-optimizer/veto", cuerpo, form.elements.token.value)
    .then(function (r) {
      if (r.ok) {
        estado.textContent = "Rechazado hasta el " + fechaLegible(r.data.vence_el) + ".";
      } else {
        estado.textContent = "Error: " + mensajeError(r.data, r.status) + ".";
      }
    })
    .catch(function () {
      estado.textContent = "Error de red al rechazar.";
    });
}

// C.5: descarte de propuesta de campana. El boton abre el mini-form de
// su fila y el submit hace fetch POST
// /api/ads-optimizer/propuestas-campana/<id>/descartar con el token en el
// header x-orbit-token (igual que el veto: la query string JAMAS autentica).
// El descarte NO toca Amazon: cierra el episodio en Orbit y la campana sigue
// ENABLED hasta la pausa manual.
function descartar(form) {
  var estado = form.querySelector("[data-estado]");
  estado.textContent = "Enviando…";
  var cuerpo = {
    actor: form.elements.actor.value,
  };
  Orbit.postJson(
    "/api/ads-optimizer/propuestas-campana/" + form.dataset.descarte + "/descartar",
    cuerpo,
    form.elements.token.value
  )
    .then(function (r) {
      if (r.ok) {
        estado.textContent = "Descartada (propuesta " + (r.data.id || "?") + ").";
      } else {
        estado.textContent = "Error: " + mensajeError(r.data, r.status) + ".";
      }
    })
    .catch(function () {
      estado.textContent = "Error de red al descartar.";
    });
}

// MELI ADS 01 (M5): descarte de una propuesta de Mercado Libre. Mismo patron
// que el de campana: el token va en x-orbit-token y el descarte NO toca MeLi.
// El endpoint es POST /api/ads-optimizer/meli-ads/propuestas/<id>/descartar.
function descartarMeli(form) {
  var estado = form.querySelector("[data-estado]");
  estado.textContent = "Enviando…";
  var cuerpo = {
    actor: form.elements.actor.value,
    dias: Number(form.elements.dias.value),
  };
  Orbit.postJson(
    "/api/ads-optimizer/meli-ads/propuestas/" + form.dataset.descarteMeli + "/descartar",
    cuerpo,
    form.elements.token.value
  )
    .then(function (r) {
      if (r.ok) {
        estado.textContent =
          "Descartada (propuesta " + (r.data.id || "?") + "). Mercado Libre no cambió.";
      } else {
        estado.textContent = "Error: " + mensajeError(r.data, r.status) + ".";
      }
    })
    .catch(function () {
      estado.textContent = "Error de red al descartar.";
    });
}

function motivoBloqueo(codigo) {
  var texto = Orbit.etiqueta(codigo, "motivo_bloqueo");
  if (String(codigo).indexOf("http_") === 0 && texto.indexOf("Http ") === 0) {
    return "Amazon respondió con error";
  }
  return texto;
}

function postBloqueo(form) {
  var estado = form.querySelector("[data-estado]");
  var boton = form.querySelector("button[type=submit]");
  if (boton) boton.disabled = true;
  estado.textContent = "Enviando…";
  var cuerpo;
  if (form.dataset.bloqueo === "reanudar") {
    cuerpo = { plataforma: form.dataset.plataforma };
  } else if (form.dataset.bloqueo === "quitar") {
    cuerpo = { veredicto_id: form.dataset.veredicto };
  } else {
    cuerpo = { senal_id: form.dataset.senal };
  }
  Orbit.postJson("/api/jev-bloqueo/" + form.dataset.bloqueo, cuerpo, form.elements.token.value)
    .then(function (r) {
      if (r.ok) {
        var paso = r.data.paso ? Orbit.etiqueta(r.data.paso, "paso_bloqueo") : "ok";
        var motivo = r.data.motivo ? " (" + motivoBloqueo(r.data.motivo) + ")" : "";
        estado.textContent = paso + motivo + ".";
      } else {
        var detalle = r.data && r.data.detail;
        var error =
          typeof detalle === "string" && /^[a-z_]+$/.test(detalle)
            ? motivoBloqueo(detalle)
            : mensajeError(r.data, r.status);
        estado.textContent = "Error: " + error + ".";
        if (boton) boton.disabled = false;
      }
    })
    .catch(function () {
      estado.textContent = "Error de red al enviar el bloqueo.";
      if (boton) boton.disabled = false;
    });
}

document.addEventListener("DOMContentLoaded", function () {
  // Divulgacion progresiva: el boton abre y cierra su panel. El panel nace
  // con `hidden` en el servidor (nada de formularios ni tokens a la vista) y
  // aqui solo se alterna; `aria-expanded` mantiene el estado anunciado.
  function alternar(boton, panel) {
    var abrir = panel.hidden;
    panel.hidden = !abrir;
    boton.setAttribute("aria-expanded", abrir ? "true" : "false");
    if (abrir) {
      var campo = panel.querySelector("input, select, textarea, button");
      if (campo) campo.focus({ preventScroll: true });
    }
  }

  [
    ["data-vetar", "form-"],
    ["data-descartar", "descarte-"],
    ["data-bloquear", "bloquear-"],
    ["data-rechazar", "rechazar-"],
    ["data-quitar", "quitar-"],
    ["data-reanudar", "reanudar-"],
    ["data-descartar-meli", "descarte-meli-"],
  ].forEach(function (par) {
    document.querySelectorAll("button[" + par[0] + "]").forEach(function (boton) {
      boton.setAttribute("aria-expanded", "false");
      boton.addEventListener("click", function () {
        var panel = document.getElementById(par[1] + boton.getAttribute(par[0]));
        if (panel) alternar(boton, panel);
      });
    });
  });
  [
    ["form[data-veto]", vetar],
    ["form[data-descarte]", descartar],
    ["form[data-descarte-meli]", descartarMeli],
    ["form[data-bloqueo]", postBloqueo],
  ].forEach(function (par) {
    document.querySelectorAll(par[0]).forEach(function (form) {
      form.addEventListener("submit", function (evento) {
        evento.preventDefault();
        par[1](form);
      });
    });
  });
});
})();
