(function () {
"use strict";
// JS de /settings (DASHBOARD 01 3.1). Vive en /static por la CSP
// default-src 'self'. Token SOLO en header x-orbit-token (sellado 18).

function tokenSettings() {
  var campo = document.getElementById("settings-token");
  return campo ? campo.value : "";
}

function postJson(url, cuerpo) {
  return Orbit.postJson(url, cuerpo, tokenSettings());
}

// Solo viaja lo que el operador CAMBIO respecto a lo que el servidor pinto
// (defaultValue/defaultChecked): reenviar el form entero pediria el ack por
// un target que nadie toco y moveria updated_at de un goal sin edicion.
// Un campo vaciado no viaja (la API no des-configura; None = no tocar).
function cambio(el) {
  if (!el) return false;
  if (el.type === "checkbox") return el.checked !== el.defaultChecked;
  return el.value.trim() !== el.defaultValue.trim() && el.value.trim() !== "";
}

// A6: el select del motor de bids compara contra la opcion que el
// servidor pinto (defaultSelected); viaja si cambio (bandas_v1 o
// evidencia_v2 explicitos; la API jamas popea: ausente lee v1).
function cambioSelect(sel) {
  if (!sel) return false;
  var inicial = null;
  for (var i = 0; i < sel.options.length; i++) {
    if (sel.options[i].defaultSelected) inicial = sel.options[i].value;
  }
  return sel.value !== inicial;
}

function guardarConfig(form) {
  var estado = form.querySelector("[data-estado]");
  var plataforma = form.getAttribute("data-settings-config");
  var baseId = Number(form.getAttribute("data-config-id"));
  var target = form.elements.target_manual_pct;
  var toggle = form.elements.margen_habilitado;
  var fraccion = form.elements.fraccion;
  var margenOn = toggle.checked;
  var ack = form.elements.ack_respaldo && form.elements.ack_respaldo.checked;

  if (margenOn && cambio(target) && !ack) {
    estado.textContent =
      "Marca el ack: el target manual NO gobierna mientras el margen este encendido.";
    return;
  }

  // Una cuota viaja como entero o no viaja. `Number("1,000")` daria NaN y
  // JSON.stringify lo convertiria en null: el servidor lo ignoraria y la
  // pantalla diria Guardado. Se revisa el texto crudo antes de serializar y
  // el backend vuelve a validar con el lector canonico de cuotas.
  var cuotaMala = null;
  ["bid", "pause", "negative", "harvest"].forEach(function (kind) {
    var el = form.elements["cap_" + kind];
    if (!el || !cambio(el)) return;
    if (!/^[0-9]+$/.test(el.value.trim())) {
      cuotaMala = cuotaMala || { kind: kind, texto: el.value.trim() };
    }
  });
  if (cuotaMala) {
    estado.textContent =
      "Error: la cuota de " +
      cuotaMala.kind +
      " debe ser un numero entero sin comas ni decimales (llego " +
      cuotaMala.texto +
      ").";
    return;
  }

  var cuerpo = { base_config_version_id: baseId, ack_respaldo: !!ack };
  if (cambio(target)) cuerpo.target_manual_pct = target.value.trim();
  // A3: solo viaja lo cambiado (cambio), como texto (Decimal exacto).
  ["confianza_recorte", "confianza_subida"].forEach(function (nombre) {
    var el = form.elements[nombre];
    if (cambio(el)) cuerpo[nombre] = el.value.trim();
  });
  // A6: el motor viaja si el select cambio (bandas_v1 o evidencia_v2).
  var motor = form.elements.motor_bid;
  if (cambioSelect(motor)) cuerpo.motor_bid = motor.value;
  // S.2: apagador de precios (global + por universo): solo viaja lo cambiado.
  var precioGlobal = form.elements.precio_modo_global;
  if (cambioSelect(precioGlobal) && precioGlobal.value) cuerpo.precio_modo_global = precioGlobal.value;
  var modosUniverso = {};
  form.querySelectorAll("select[data-precio-universo]").forEach(function (sel) {
    if (cambioSelect(sel)) modosUniverso[sel.getAttribute("data-precio-universo")] = sel.value;
  });
  if (Object.keys(modosUniverso).length) cuerpo.precio_modo_universo = modosUniverso;
  var metasResumen = {};
  form.querySelectorAll("input[data-resumen-acos]").forEach(function (inp) {
    var actual = inp.value.trim();
    var previo = inp.defaultValue.trim();
    if (actual !== previo) {
      metasResumen[inp.getAttribute("data-resumen-acos")] = actual === "" ? null : actual;
    }
  });
  if (Object.keys(metasResumen).length) cuerpo.resumen_acos_objetivo = metasResumen;
  if (cambio(toggle) || (margenOn && cambio(fraccion))) {
    cuerpo.margen = margenOn
      ? { habilitado: true, fraccion: fraccion.value.trim() || null }
      : { habilitado: false };
  }

  var caps = {};
  ["bid", "pause", "negative", "harvest"].forEach(function (kind) {
    var el = form.elements["cap_" + kind];
    if (cambio(el)) caps[kind] = Number(el.value.trim());
  });
  if (Object.keys(caps).length) cuerpo.caps = caps;

  // TEMPORADA 01 A: subida rapida de bids (bloque «Subida rápida», bajo el
  // motor de bids). El modo compara contra el que el servidor pinto.
  var recuperacion = form.querySelector("input[name^='recuperacion_']:checked");
  var inicialRecuperacion = null;
  var bloqueRecuperacion = form.querySelector("[data-recuperacion]");
  if (bloqueRecuperacion) inicialRecuperacion = bloqueRecuperacion.getAttribute("data-recuperacion-inicial");
  if (recuperacion && recuperacion.value !== (inicialRecuperacion || "off")) {
    cuerpo.recuperacion_modo = recuperacion.value;
  }
  var memoria = form.elements.recuperacion_memoria_dias;
  if (cambio(memoria)) cuerpo.recuperacion_memoria_dias = Number(memoria.value);

  if (Object.keys(cuerpo).length <= 2) {
    estado.textContent = "Nada que cambiar.";
    return;
  }

  estado.textContent = "Enviando…";
  postJson("/api/ads-optimizer/settings/" + plataforma, cuerpo)
    .then(function (r) {
      if (r.ok) {
        estado.textContent = "Guardado: " + (r.data.label || r.data.config_version_id);
        window.location.reload();
      } else {
        estado.textContent = "Error: " + Orbit.errorTexto(r.data, r.status);
      }
    })
    .catch(function () {
      estado.textContent = "Error de red al guardar config.";
    });
}

function guardarGoal(form) {
  var estado = form.querySelector("[data-estado]");
  var goalId = form.getAttribute("data-settings-goal");
  var cuerpo = {};
  if (cambio(form.elements.enabled)) cuerpo.enabled = form.elements.enabled.checked;
  ["target_acos_pct", "bid_floor", "bid_ceiling"].forEach(function (nombre) {
    var el = form.elements[nombre];
    if (cambio(el)) cuerpo[nombre] = el.value.trim();
  });
  if (!Object.keys(cuerpo).length) {
    estado.textContent = "Nada que cambiar.";
    return;
  }

  estado.textContent = "Enviando…";
  postJson("/api/ads-optimizer/goals/" + goalId, cuerpo)
    .then(function (r) {
      if (r.ok) {
        estado.textContent = "Goal #" + goalId + " actualizado.";
        window.location.reload();
      } else {
        estado.textContent = "Error: " + Orbit.errorTexto(r.data, r.status);
      }
    })
    .catch(function () {
      estado.textContent = "Error de red al guardar goal.";
    });
}

// Una plataforma por vista (bloque 7): el rail y la hoja del selector movil
// muestran solo el panel elegido. Todo vive en el DOM para que cada formulario
// conserve sus contratos; el hash permite volver a la misma plataforma.
function configurarPlataformas() {
  var selector = document.querySelector("[data-selector-plataforma]");
  var paneles = document.querySelectorAll("[data-settings-plataforma-panel], .settings-plataforma");
  if (!selector || !paneles.length) return;

  function textoOpcion(enlace) {
    return enlace ? enlace.querySelector("span:nth-child(2)") : null;
  }

  function pintarTrigger(enlace, id) {
    var trigger = selector.querySelector("[data-selector-trigger]");
    if (!trigger) return;
    var icono = trigger.querySelector(".selector-plataforma-icono");
    var origenIcono = enlace ? enlace.querySelector(".selector-plataforma-icono") : null;
    if (icono) icono.textContent = origenIcono ? origenIcono.textContent : id.charAt(0).toUpperCase();
    var texto = trigger.querySelector(".selector-plataforma-trigger-texto");
    if (!texto) return;
    var origen = textoOpcion(enlace);
    var primerNodo = origen && origen.childNodes.length ? origen.childNodes[0] : null;
    var nombre = primerNodo ? String(primerNodo.textContent || "").trim() : id;
    var fuerte = document.createElement("strong");
    fuerte.textContent = nombre || id;
    texto.replaceChildren(fuerte);
    var detalle = origen ? origen.querySelector("small") : null;
    if (detalle) texto.appendChild(detalle.cloneNode(true));
  }

  function pintarSeleccion(id) {
    selector.querySelectorAll("a[href^='#plataforma-']").forEach(function (enlace) {
      var activa = enlace.getAttribute("href") === "#plataforma-" + id;
      enlace.classList.toggle("seleccionada", activa);
      if (activa) enlace.setAttribute("aria-current", "page");
      else enlace.removeAttribute("aria-current");
    });
    var enlace = selector.querySelector(".selector-plataforma-rail a[href='#plataforma-" + id + "']");
    pintarTrigger(enlace, id);
  }

  function mostrar(id, cambiarHash) {
    var existe = false;
    paneles.forEach(function (panel) {
      var propio = panel.getAttribute("data-plataforma") === id;
      panel.hidden = !propio;
      if (propio) existe = true;
    });
    if (!existe) return false;
    pintarSeleccion(id);
    if (cambiarHash && window.history && window.history.replaceState) {
      window.history.replaceState(null, "", "#plataforma-" + id);
    }
    return true;
  }

  function idDelHash() {
    var coincide = (window.location.hash || "").match(/^#plataforma-(.+)$/);
    return coincide ? coincide[1] : null;
  }

  selector.querySelectorAll("a[href^='#plataforma-']").forEach(function (enlace) {
    enlace.addEventListener("click", function (evento) {
      evento.preventDefault();
      var id = enlace.getAttribute("href").replace("#plataforma-", "");
      if (!mostrar(id, true)) return;
      var hoja = selector.querySelector("[data-selector-hoja]");
      var trigger = selector.querySelector("[data-selector-trigger]");
      if (hoja) hoja.hidden = true;
      if (trigger) trigger.setAttribute("aria-expanded", "false");
    });
  });

  var inicial = idDelHash() || paneles[0].getAttribute("data-plataforma");
  if (!mostrar(inicial, false)) {
    mostrar(paneles[0].getAttribute("data-plataforma"), false);
  }
  window.addEventListener("hashchange", function () {
    var id = idDelHash();
    if (id) mostrar(id, false);
  });
}

document.addEventListener("DOMContentLoaded", function () {
  configurarPlataformas();
  document.querySelectorAll("form[data-settings-config]").forEach(function (form) {
    form.addEventListener("submit", function (evento) {
      evento.preventDefault();
      guardarConfig(form);
    });
  });
  document.querySelectorAll("form[data-settings-goal]").forEach(function (form) {
    form.addEventListener("submit", function (evento) {
      evento.preventDefault();
      guardarGoal(form);
    });
  });
  prepararTemporada();
});

// ---------------------------------------------------------------------------
// TEMPORADA 01 A: tarjeta «Temporadas de venta» (global: se guarda igual
// desde cualquier plataforma; el POST va por amazon_mx solo para el label).
// El JS no repite ninguna regla: los rangos y los mensajes viven en el
// servidor (temporada.valida) y la vista previa en temporada.resumen.
// ---------------------------------------------------------------------------

var tarjetaTemporada = null;
var temporadaInicial = null;
var finGuardado = null;
var pausadasGuardadas = [];

function valorCampo(nombre) {
  var el = tarjetaTemporada.querySelector("[data-temporada-campo='" + nombre + "']");
  return el ? el.value.trim() : "";
}

function temporadaDesdeFormulario() {
  var meses = [];
  tarjetaTemporada.querySelectorAll("select[data-mes]").forEach(function (sel) {
    meses.push(sel.value);
  });
  var modos = {};
  tarjetaTemporada.querySelectorAll("[data-temporada-plataforma]").forEach(function (bloque) {
    var plataforma = bloque.getAttribute("data-temporada-plataforma");
    var marcado = bloque.querySelector("input[name='modo_" + plataforma + "']:checked");
    modos[plataforma] = marcado ? marcado.value : "off";
  });
  var metas = {};
  tarjetaTemporada.querySelectorAll("input[data-meta-alta]").forEach(function (inp) {
    var valor = inp.value.trim();
    if (valor !== "") metas[inp.getAttribute("data-meta-alta")] = valor;
  });
  var pctTopada = tarjetaTemporada.querySelector("[data-topada-campo='pct']");
  var diasTopada = tarjetaTemporada.querySelector("[data-topada-campo='dias']");
  return {
    base_config_version_id: Number(tarjetaTemporada.getAttribute("data-config-id")),
    temporada: {
      version: "temporada_v1",
      meses: meses,
      reduccion_baja_pct: valorCampo("reduccion_baja_pct"),
      dias_preparacion: valorCampo("dias_preparacion"),
      mult_cortes_baja: valorCampo("mult_cortes_baja"),
      aumento_presupuesto_alta_pct: valorCampo("aumento_presupuesto_alta_pct"),
      fin_anticipado: finGuardado,
      mantener_pausadas: pausadasGuardadas,
    },
    campana_topada: {
      pct: pctTopada ? pctTopada.value.trim() : "",
      dias: diasTopada ? Number(diasTopada.value) : 0,
    },
    temporada_modo: modos,
    meta_alta: metas,
  };
}

function temporadaCuerpoComparable() {
  var cuerpo = temporadaDesdeFormulario();
  var t = cuerpo.temporada;
  return JSON.stringify({
    meses: t.meses,
    reduccion_baja_pct: t.reduccion_baja_pct,
    dias_preparacion: t.dias_preparacion,
    mult_cortes_baja: t.mult_cortes_baja,
    aumento_presupuesto_alta_pct: t.aumento_presupuesto_alta_pct,
    campana_topada: cuerpo.campana_topada,
    temporada_modo: cuerpo.temporada_modo,
    meta_alta: cuerpo.meta_alta,
  });
}

function pintaPlataformas(plataformas) {
  Object.keys(plataformas || {}).forEach(function (plataforma) {
    var dato = plataformas[plataforma];
    var frase = tarjetaTemporada.querySelector("[data-frase-meta='" + plataforma + "']");
    if (frase) {
      var partes = [];
      if (dato.frase_meta_hoy) partes.push(dato.frase_meta_hoy);
      if (dato.meta_alta_frase) partes.push(dato.meta_alta_frase);
      frase.textContent = partes.join(" ");
    }
    var linea = tarjetaTemporada.querySelector("[data-linea-equilibrio='" + plataforma + "']");
    if (linea) {
      linea.textContent = dato.linea || "";
      linea.hidden = !dato.linea;
    }
    var razon = tarjetaTemporada.querySelector("[data-razon-equilibrio='" + plataforma + "']");
    if (razon) {
      razon.textContent = dato.razon || "";
      razon.hidden = !dato.razon;
    }
    var aviso = tarjetaTemporada.querySelector("[data-aviso-rojo='" + plataforma + "']");
    if (aviso) {
      aviso.textContent = dato.aviso || "";
      aviso.hidden = !dato.aviso;
    }
  });
}

function pintaVistaPrevia(data) {
  var fraseHoy = tarjetaTemporada.querySelector("[data-frase-hoy]");
  fraseHoy.textContent = (data.resumen && data.resumen.frase_hoy) || "";
  fraseHoy.hidden = !fraseHoy.textContent;
  var aviso = tarjetaTemporada.querySelector("[data-aviso-cambio]");
  aviso.textContent = (data.resumen && data.resumen.aviso_cambio) || "";
  aviso.hidden = !aviso.textContent;
  var lista = tarjetaTemporada.querySelector("[data-proximos]");
  lista.replaceChildren();
  (data.resumen ? data.resumen.proximos : []).forEach(function (evento) {
    var li = document.createElement("li");
    li.textContent = Orbit.fechaCorta(evento.fecha) + " — " + evento.frase;
    lista.appendChild(li);
  });
  pintaPlataformas(data.plataformas);
}

function consultaVistaPrevia() {
  var params = new URLSearchParams();
  var meses = [];
  tarjetaTemporada.querySelectorAll("select[data-mes]").forEach(function (sel) {
    meses.push(sel.value);
  });
  params.set("meses", meses.join(","));
  ["reduccion_baja_pct", "dias_preparacion", "mult_cortes_baja", "aumento_presupuesto_alta_pct"].forEach(
    function (nombre) {
      params.set(nombre, valorCampo(nombre));
    }
  );
  tarjetaTemporada.querySelectorAll("input[data-meta-alta]").forEach(function (inp) {
    var valor = inp.value.trim();
    if (valor !== "") params.set("meta_alta_" + inp.getAttribute("data-meta-alta"), valor);
  });
  Orbit.getJson("/api/ads-optimizer/temporada/vista-previa?" + params.toString())
    .then(function (r) {
      var error = tarjetaTemporada.querySelector("[data-error-previa]");
      if (r.ok) {
        error.hidden = true;
        pintaVistaPrevia(r.data);
      } else {
        error.textContent = "Error: " + Orbit.errorTexto(r.data, r.status);
        error.hidden = false;
      }
    })
    .catch(function () {
      var error = tarjetaTemporada.querySelector("[data-error-previa]");
      error.textContent = "Error de red con la vista previa.";
      error.hidden = false;
    });
}

function guardarTemporada() {
  var estado = tarjetaTemporada.querySelector("[data-estado-temporada]");
  // Sin calendario guardado, guardar los valores sugeridos ES el cambio
  // (hallazgo de revision: la comparacion solo aplica con config guardada).
  var guardada = tarjetaTemporada.getAttribute("data-guardada") === "true";
  if (guardada && temporadaCuerpoComparable() === temporadaInicial) {
    estado.textContent = "Nada que cambiar.";
    return;
  }
  estado.textContent = "Enviando…";
  postJson("/api/ads-optimizer/settings/amazon_mx", temporadaDesdeFormulario())
    .then(function (r) {
      if (r.ok) {
        estado.textContent = r.data.mensaje || "Guardado: " + (r.data.label || r.data.config_version_id);
        window.location.reload();
      } else {
        estado.textContent = "Error: " + Orbit.errorTexto(r.data, r.status);
      }
    })
    .catch(function () {
      estado.textContent = "Error de red al guardar temporadas.";
    });
}

function terminarBaja() {
  var estado = tarjetaTemporada.querySelector("[data-estado-baja]");
  estado.textContent = "Enviando…";
  postJson("/api/ads-optimizer/temporada/terminar-baja", {
    base_config_version_id: Number(tarjetaTemporada.getAttribute("data-config-id")),
  })
    .then(function (r) {
      if (r.ok) {
        estado.textContent = "La baja termina hoy: los bids regresan en el siguiente ciclo.";
        window.location.reload();
      } else {
        estado.textContent = "Error: " + Orbit.errorTexto(r.data, r.status);
      }
    })
    .catch(function () {
      estado.textContent = "Error de red al terminar la baja.";
    });
}

function pintarMesAlta(sel) {
  var mes = sel.closest(".temporadas-mes");
  if (mes) mes.classList.toggle("mes-alta", sel.value === "alta");
}

function prepararTemporada() {
  tarjetaTemporada = document.querySelector("[data-temporada]");
  if (!tarjetaTemporada) return;
  finGuardado = tarjetaTemporada.getAttribute("data-fin-anticipado") || null;
  try {
    pausadasGuardadas = JSON.parse(tarjetaTemporada.getAttribute("data-mantener-pausadas")) || [];
  } catch (e) {
    pausadasGuardadas = [];
  }
  temporadaInicial = temporadaCuerpoComparable();
  tarjetaTemporada
    .querySelectorAll("select[data-mes], input[data-temporada-campo], input[data-meta-alta], input[data-topada-campo]")
    .forEach(function (el) {
      el.addEventListener("change", consultaVistaPrevia);
    });
  tarjetaTemporada.querySelectorAll("select[data-mes]").forEach(function (sel) {
    pintarMesAlta(sel);
    sel.addEventListener("change", function () {
      pintarMesAlta(sel);
    });
  });
  tarjetaTemporada.querySelectorAll("input[name^='modo_']").forEach(function (radio) {
    radio.addEventListener("change", consultaVistaPrevia);
  });
  var botonGuardar = tarjetaTemporada.querySelector("[data-guardar-temporada]");
  if (botonGuardar) botonGuardar.addEventListener("click", guardarTemporada);
  var botonBaja = tarjetaTemporada.querySelector("[data-terminar-baja]");
  if (botonBaja) botonBaja.addEventListener("click", terminarBaja);
  tarjetaTemporada.querySelectorAll("[data-mantener-pausada]").forEach(function (boton) {
    boton.addEventListener("click", function () {
      mantenerPausada(boton.getAttribute("data-mantener-pausada"), boton);
    });
  });
  var desde = tarjetaTemporada.querySelector("[data-temporada-desde]");
  if (desde && desde.textContent.trim()) {
    desde.textContent = Orbit.fechaCorta(desde.textContent.trim());
  }
  tarjetaTemporada.querySelectorAll("[data-estado-desde]").forEach(function (el) {
    if (el.textContent.trim()) el.textContent = Orbit.fechaCorta(el.textContent.trim());
  });
  consultaVistaPrevia();
}

function mantenerPausada(adEntityId, boton) {
  var bloque = boton.closest("[data-temporada-estado]");
  var estado = bloque ? bloque.querySelector("[data-estado-conteo]") : null;
  if (estado) estado.textContent = "Enviando…";
  postJson("/api/ads-optimizer/temporada/mantener-pausada", {
    ad_entity_id: Number(adEntityId),
    base_config_version_id: Number(tarjetaTemporada.getAttribute("data-config-id")),
  })
    .then(function (r) {
      if (r.ok) {
        window.location.reload();
      } else if (estado) {
        estado.textContent = "Error: " + Orbit.errorTexto(r.data, r.status);
      }
    })
    .catch(function () {
      if (estado) estado.textContent = "Error de red al guardar.";
    });
}
})();
