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

// Un envío a la vez por formulario: el botón queda bloqueado mientras viaja y
// tras un éxito; solo un fallo lo libera. Recargar la página reinicia.
function enviarUnaVez(form, enviar) {
  var estado = form.querySelector("[data-estado]");
  var boton = form.querySelector("button[type=submit]");
  if (boton.disabled) return;
  boton.disabled = true;
  estado.textContent = "Enviando…";
  enviar(form).then(function (salida) {
    estado.textContent = salida.texto;
    boton.disabled = salida.ok;
  });
}

function resultado(peticion, textoExito, textoDeRed, textoError) {
  return peticion
    .then(function (r) {
      if (r.ok) return { ok: true, texto: textoExito(r.data) };
      var error = textoError ? textoError(r) : mensajeError(r.data, r.status);
      return { ok: false, texto: "Error: " + error + "." };
    })
    .catch(function () {
      return { ok: false, texto: textoDeRed };
    });
}

function vetar(form) {
  var cuerpo = {
    queue_id: Number(form.dataset.veto),
    actor: form.elements.actor.value,
    dias: Number(form.elements.dias.value),
  };
  return resultado(
    Orbit.postJson("/api/ads-optimizer/veto", cuerpo, form.elements.token.value),
    function (data) {
      return "Rechazado hasta el " + fechaLegible(data.vence_el) + ".";
    },
    "Error de red al rechazar."
  );
}

// C.5: descarte de propuesta de campana. El boton abre el mini-form de
// su fila y el submit hace fetch POST
// /api/ads-optimizer/propuestas-campana/<id>/descartar con el token en el
// header x-orbit-token (igual que el veto: la query string JAMAS autentica).
// El descarte NO toca Amazon: cierra el episodio en Orbit y la campana sigue
// ENABLED hasta la pausa manual.
function descartar(form) {
  var cuerpo = {
    actor: form.elements.actor.value,
  };
  return resultado(
    Orbit.postJson(
      "/api/ads-optimizer/propuestas-campana/" + form.dataset.descarte + "/descartar",
      cuerpo,
      form.elements.token.value
    ),
    function (data) {
      return "Descartada (propuesta " + (data.id || "?") + ").";
    },
    "Error de red al descartar."
  );
}

// MELI ADS 01 (M5): descarte de una propuesta de Mercado Libre. Mismo patron
// que el de campana: el token va en x-orbit-token y el descarte NO toca MeLi.
// El endpoint es POST /api/ads-optimizer/meli-ads/propuestas/<id>/descartar.
function descartarMeli(form) {
  var cuerpo = {
    actor: form.elements.actor.value,
    dias: Number(form.elements.dias.value),
  };
  return resultado(
    Orbit.postJson(
      "/api/ads-optimizer/meli-ads/propuestas/" + form.dataset.descarteMeli + "/descartar",
      cuerpo,
      form.elements.token.value
    ),
    function (data) {
      return "Descartada (propuesta " + (data.id || "?") + "). Mercado Libre no cambió.";
    },
    "Error de red al descartar."
  );
}

function motivoBloqueo(codigo) {
  var texto = Orbit.etiqueta(codigo, "motivo_bloqueo");
  if (String(codigo).indexOf("http_") === 0 && texto.indexOf("Http ") === 0) {
    return "Amazon respondió con error";
  }
  return texto;
}

function postBloqueo(form) {
  var cuerpo;
  if (form.dataset.bloqueo === "reanudar") {
    cuerpo = { plataforma: form.dataset.plataforma };
  } else if (form.dataset.bloqueo === "quitar") {
    cuerpo = { veredicto_id: form.dataset.veredicto };
  } else {
    cuerpo = { senal_id: form.dataset.senal };
  }
  return resultado(
    Orbit.postJson("/api/jev-bloqueo/" + form.dataset.bloqueo, cuerpo, form.elements.token.value),
    function (data) {
      var paso = data.paso ? Orbit.etiqueta(data.paso, "paso_bloqueo") : "Listo";
      var motivo = data.motivo ? " (" + motivoBloqueo(data.motivo) + ")" : "";
      return paso + motivo + ".";
    },
    "Error de red al enviar el bloqueo.",
    function (r) {
      var detalle = r.data && r.data.detail;
      return typeof detalle === "string" && /^[a-z_]+$/.test(detalle)
        ? motivoBloqueo(detalle)
        : mensajeError(r.data, r.status);
    }
  );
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
        enviarUnaVez(form, par[1]);
      });
    });
  });
});
})();
