(function () {
"use strict";
// JS de donde-poner-el-dinero (BIDS 02, P.2b). Vive en /static por la CSP
// `default-src 'self'`: los <script> inline y los handlers on*= quedan
// BLOQUEADOS por esa politica. Sin el literal `APLICAR AJUSTE` exacto no sale el POST
// campana-ajuste/aplicar. El boton Regresar manda POST
// campana-ajuste/{ajuste_id}/regresar con actor y token en x-orbit-token
// (la query string JAMAS autentica). El plan jamas se calcula en JS: todo
// numero lo resuelve la API.

function paramsAjuste(form) {
  var params = "campana_id=" + encodeURIComponent(form.dataset.campanaId)
    + "&clase=" + encodeURIComponent(form.dataset.clase);
  if (form.dataset.clase === "presupuesto" && form.elements.presupuesto) {
    params += "&presupuesto=" + encodeURIComponent(form.elements.presupuesto.value);
  }
  if (form.dataset.clase === "ajuste_ubicacion") {
    params += "&ubicacion=" + encodeURIComponent(form.elements.ubicacion.value)
      + "&porcentaje=" + encodeURIComponent(form.elements.porcentaje.value);
  }
  return params;
}

function pintaAvisoPresupuesto(form, data) {
  // W-N: cada previa nueva deja la casilla sin marcar, y sin aviso no se ve.
  var aviso = form.querySelector("[data-aviso-presupuesto]");
  var casilla = form.querySelector("[data-acepto-presupuesto-alto]");
  var caja = form.querySelector("[data-casilla-presupuesto]");
  var texto = data && data.aviso_presupuesto;
  if (casilla) casilla.checked = false;
  if (aviso) {
    aviso.textContent = texto || "";
    aviso.hidden = !texto;
  }
  if (caja) caja.hidden = !texto;
}

function verPlan(form) {
  var frase = form.querySelector("[data-frase]");
  var estado = form.querySelector("[data-estado]");
  var aplicar = form.querySelector('button[type="submit"]');
  estado.textContent = "Consultando…";
  Orbit.getJson("/api/ads-optimizer/campana-ajuste/plan?" + paramsAjuste(form))
    .then(function (r) {
      if (!r.ok) {
        estado.textContent = "Error: " + Orbit.errorTexto(r.data, r.status) + ".";
        return;
      }
      frase.textContent = r.data.frase;
      form.dataset.huella = r.data.huella;
      pintaAvisoPresupuesto(form, r.data);
      if (!form.dataset.enviando) {
        aplicar.disabled = false;
      }
      estado.textContent = "";
    })
    .catch(function () {
      estado.textContent = "Error de red al pedir el plan.";
    });
}

function aplicar(form) {
  var estado = form.querySelector("[data-estado]");
  if (!form.dataset.huella) {
    estado.textContent = "Pide el plan primero.";
    return;
  }
  if (form.elements.confirmacion.value !== "APLICAR AJUSTE") {
    estado.textContent = "Escribe APLICAR AJUSTE para confirmar.";
    return;
  }
  var aviso = form.querySelector("[data-aviso-presupuesto]");
  var casilla = form.querySelector("[data-acepto-presupuesto-alto]");
  if (aviso && !aviso.hidden && !(casilla && casilla.checked)) {
    estado.textContent = "Marca «Sí, quiero ese presupuesto» para continuar";
    return;
  }
  if (form.dataset.enviando) {
    return;
  }
  form.dataset.enviando = "1";
  var aplicarBtn = form.querySelector('button[type="submit"]');
  aplicarBtn.disabled = true;
  estado.textContent = "Enviando…";
  var cuerpo = {
    campana_id: Number(form.dataset.campanaId),
    clase: form.dataset.clase,
    huella: form.dataset.huella,
    confirmacion: form.elements.confirmacion.value,
    actor: form.elements.actor.value,
  };
  if (form.dataset.clase === "presupuesto") {
    cuerpo.presupuesto = form.elements.presupuesto.value.trim();
  }
  if (form.dataset.clase === "ajuste_ubicacion") {
    cuerpo.ubicacion = form.elements.ubicacion.value;
    cuerpo.porcentaje = Number(form.elements.porcentaje.value);
  }
  if (casilla && casilla.checked) {
    cuerpo.acepto_presupuesto_alto = true;
  }
  Orbit.postJson("/api/ads-optimizer/campana-ajuste/aplicar", cuerpo, form.elements.token.value)
    .then(function (r) {
      if (r.ok) {
        estado.textContent = "Ajuste aplicado.";
        return;
      }
      estado.textContent = "Error: " + Orbit.errorTexto(r.data, r.status) + ".";
      aplicarBtn.disabled = false;
    })
    .catch(function () {
      estado.textContent = "Error de red al aplicar.";
      aplicarBtn.disabled = false;
    })
    .finally(function () {
      delete form.dataset.enviando;
    });
}

function regresar(form) {
  var estado = form.querySelector("[data-estado]");
  if (form.dataset.enviando) {
    return;
  }
  form.dataset.enviando = "1";
  var boton = form.querySelector('button[type="submit"]');
  boton.disabled = true;
  estado.textContent = "Enviando…";
  Orbit.postJson(
    "/api/ads-optimizer/campana-ajuste/" + form.dataset.ajusteId + "/regresar",
    { actor: form.elements.actor.value },
    form.elements.token.value
  )
    .then(function (r) {
      if (r.ok) {
        estado.textContent = "Ajuste regresado.";
      } else {
        estado.textContent = "Error: " + Orbit.errorTexto(r.data, r.status) + ".";
        boton.disabled = false;
      }
    })
    .catch(function () {
      estado.textContent = "Error de red al regresar.";
      boton.disabled = false;
    })
    .finally(function () {
      delete form.dataset.enviando;
    });
}

function revertirLote(form) {
  var estado = form.querySelector("[data-estado]");
  if (form.elements.confirmacion.value !== "REVERTIR LOTE") {
    estado.textContent = "Escribe REVERTIR LOTE para confirmar.";
    return;
  }
  if (form.dataset.enviando) {
    return;
  }
  form.dataset.enviando = "1";
  var boton = form.querySelector('button[type="submit"]');
  boton.disabled = true;
  estado.textContent = "Enviando…";
  Orbit.postJson(
    "/api/ads-optimizer/presupuesto-lote/" + form.dataset.loteId + "/revertir",
    {
      actor: form.elements.actor.value,
      confirmacion: form.elements.confirmacion.value,
    },
    form.elements.token.value
  )
    .then(function (r) {
      if (r.ok) {
        estado.textContent =
          "Reversa autorizada (#" + r.data.reversa_autorizacion_id + ").";
      } else {
        estado.textContent = "Error: " + Orbit.errorTexto(r.data, r.status) + ".";
        boton.disabled = false;
      }
    })
    .catch(function () {
      estado.textContent = "Error de red al autorizar la reversa.";
      boton.disabled = false;
    })
    .finally(function () {
      delete form.dataset.enviando;
    });
}

function refrescarPlanGrupo(form) {
  var estado = form.querySelector("[data-estado-autorizar]");
  var url = "/api/ads-optimizer/presupuesto-lote/plan?plataforma="
    + encodeURIComponent(form.dataset.plataforma)
    + "&grupo_id=" + encodeURIComponent(form.dataset.grupoId);
  estado.textContent = "Actualizando los montos de hoy…";
  Orbit.getJson(url)
    .then(function (r) {
      if (!r.ok) {
        estado.textContent = "Error: " + Orbit.errorTexto(r.data, r.status) + ".";
        return;
      }
      var data = r.data || {};
      var revs = data.revisiones || {};
      var moneda = data.moneda || form.dataset.moneda || "";
      var porCampana = {};
      var activas = Array.isArray(data.campanas_activas) ? data.campanas_activas : null;
      if (activas) {
        activas.forEach(function (c) {
          porCampana[String(c.campana_id)] = c;
        });
      }
      var inputs = Array.prototype.slice.call(
        form.querySelectorAll("input[data-destino-campana]")
      );
      if (activas) {
        var idsForm = inputs.map(function (inp) { return inp.dataset.destinoCampana; }).sort();
        var idsPlan = Object.keys(porCampana).sort();
        if (idsForm.join(",") !== idsPlan.join(",")) {
          if (form.elements.confirmacion) form.elements.confirmacion.value = "";
          estado.textContent = "Cambió la lista de campañas activas del grupo:"
            + " recarga la página antes de autorizar.";
          return;
        }
      }
      var articulo = typeof form.closest === "function"
        ? form.closest("[data-presupuesto-grupo]")
        : null;
      var totalEl = articulo ? articulo.querySelector("[data-grupo-total-actual]") : null;
      if (totalEl && Object.prototype.hasOwnProperty.call(data, "total_actual")) {
        totalEl.textContent = data.total_actual !== null
          ? "Presupuesto diario actual: " + Orbit.dinero(data.total_actual) + " " + moneda
          : "Presupuesto diario actual: desconocido";
      }
      var cambiadas = 0;
      inputs.forEach(function (inp) {
        var cid = inp.dataset.destinoCampana;
        var camp = porCampana[cid];
        var hoyEl = form.querySelector('[data-hoy-campana="' + cid + '"]');
        if (hoyEl && camp && camp.presupuesto_diario !== null && camp.presupuesto_diario !== undefined) {
          hoyEl.textContent = "(hoy " + Orbit.dinero(camp.presupuesto_diario) + " " + moneda + ")";
        }
        var revAnterior = inp.dataset.revisionCampana || "";
        var revNueva = (camp && camp.revision) || revs[cid];
        if (revNueva && revNueva !== revAnterior) {
          inp.dataset.revisionCampana = revNueva;
          inp.value = "";
          inp.dataset.revisionCambio = "1";
          cambiadas += 1;
        } else if (revNueva) {
          delete inp.dataset.revisionCambio;
        }
      });
      if (cambiadas > 0) {
        if (form.elements.total_nuevo) form.elements.total_nuevo.value = "";
        if (form.elements.confirmacion) form.elements.confirmacion.value = "";
        estado.textContent = "Cambió el presupuesto vigente en " + cambiadas
          + " campaña(s): revisa los montos «hoy» actualizados y vuelve a escribir"
          + " destino, total y AUTORIZAR TOTAL.";
      } else {
        estado.textContent = "Los montos de hoy siguen igual.";
      }
    })
    .catch(function () {
      estado.textContent = "Error de red al consultar el plan del grupo.";
    });
}

function autorizarTotal(form) {
  var estado = form.querySelector("[data-estado-autorizar]");
  if (form.elements.confirmacion.value !== "AUTORIZAR TOTAL") {
    estado.textContent = "Escribe AUTORIZAR TOTAL para confirmar.";
    return;
  }
  if (form.dataset.enviando) {
    return;
  }
  var destinos = {};
  var revisiones = {};
  form.querySelectorAll("input[data-destino-campana]").forEach(function (inp) {
    var cid = inp.dataset.destinoCampana;
    destinos[cid] = inp.value.trim();
    revisiones[cid] = inp.dataset.revisionCampana || "";
  });
  form.dataset.enviando = "1";
  var boton = form.querySelector('button[type="submit"]');
  boton.disabled = true;
  estado.textContent = "Registrando autorización…";
  var cuerpo = {
    grupo_id: Number(form.dataset.grupoId),
    moneda: form.dataset.moneda,
    total_nuevo: form.elements.total_nuevo.value.trim(),
    destinos: destinos,
    revisiones: revisiones,
    vence_el: new Date(form.elements.vence_el.value).toISOString(),
    actor: form.elements.actor.value,
    confirmacion: form.elements.confirmacion.value,
  };
  Orbit.postJson(
    "/api/ads-optimizer/presupuesto-lote/autorizar-total",
    cuerpo,
    form.elements.token.value
  )
    .then(function (r) {
      if (r.ok) {
        estado.textContent = "Autorización registrada (#" + r.data.autorizacion_total_id + ").";
      } else {
        estado.textContent = "Error: " + Orbit.errorTexto(r.data, r.status) + ".";
        boton.disabled = false;
      }
    })
    .catch(function () {
      estado.textContent = "Error de red al registrar la autorización.";
      boton.disabled = false;
    })
    .finally(function () {
      delete form.dataset.enviando;
    });
}

document.addEventListener("DOMContentLoaded", function () {
  document.querySelectorAll("button[data-ajuste-clase]").forEach(function (boton) {
    boton.addEventListener("click", function () {
      var form = document.getElementById(
        "ajuste-" + boton.dataset.campanaId + "-" + boton.dataset.ajusteClase
      );
      if (!form) return;
      form.hidden = !form.hidden;
      // Fuera de Amazon no pide parametros: el boton pide el plan directo.
      if (!form.hidden && boton.dataset.ajusteClase === "fuera_de_amazon") {
        verPlan(form);
      }
    });
  });
  document.querySelectorAll("button[data-propuesta-presupuesto]").forEach(function (boton) {
    boton.addEventListener("click", function () {
      var form = document.getElementById(
        "ajuste-" + boton.dataset.campanaId + "-presupuesto"
      );
      if (!form) return;
      form.hidden = false;
      var input = form.querySelector('input[name="presupuesto"]');
      if (input) input.value = boton.dataset.propuestaPresupuesto;
      verPlan(form);
    });
  });
  document.querySelectorAll("button[data-regresar-ajuste]").forEach(function (boton) {
    boton.addEventListener("click", function () {
      var form = document.getElementById("regreso-ajuste-" + boton.dataset.regresarAjuste);
      if (form) form.hidden = !form.hidden;
    });
  });
  document.querySelectorAll("form[data-ajuste-form]").forEach(function (form) {
    form.querySelector("[data-ver-plan]").addEventListener("click", function () {
      verPlan(form);
    });
    form.addEventListener("submit", function (evento) {
      evento.preventDefault();
      aplicar(form);
    });
  });
  document.querySelectorAll("form[data-regresar-form]").forEach(function (form) {
    form.addEventListener("submit", function (evento) {
      evento.preventDefault();
      regresar(form);
    });
  });
  document.querySelectorAll("button[data-revertir-lote]").forEach(function (boton) {
    boton.addEventListener("click", function () {
      var form = document.getElementById("revertir-lote-" + boton.dataset.revertirLote);
      if (form) form.hidden = !form.hidden;
    });
  });
  document.querySelectorAll("form[data-revertir-lote-form]").forEach(function (form) {
    form.addEventListener("submit", function (evento) {
      evento.preventDefault();
      revertirLote(form);
    });
  });
  document.querySelectorAll("button[data-abrir-autorizar-total]").forEach(function (boton) {
    boton.addEventListener("click", function () {
      var form = document.getElementById("autorizar-total-" + boton.dataset.abrirAutorizarTotal);
      if (form) form.hidden = !form.hidden;
    });
  });
  document.querySelectorAll("form[data-autorizar-total-form]").forEach(function (form) {
    var btnRefrescar = form.querySelector("[data-refrescar-plan-grupo]");
    if (btnRefrescar) {
      btnRefrescar.addEventListener("click", function () {
        refrescarPlanGrupo(form);
      });
    }
    form.addEventListener("submit", function (evento) {
      evento.preventDefault();
      autorizarTotal(form);
    });
  });
});
})();
