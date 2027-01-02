(function () {
"use strict";
// JS de productos sin clics — filtro de decisiones, simulacion/guardado de
// limites y encendido/vuelta de la pausa (AUTO-03 E.1 / H.9 / I.8).
// Vive en /static por la CSP `default-src 'self'`. Token SOLO en header
// x-orbit-token (nunca query string).

function mensajeError(data, status) {
  var base = Orbit.errorTexto(data, status);
  if (base === "la respuesta no trae detalle") return "No se pudo completar la solicitud";
  return base.replace(/\.$/, "");
}

function parrafo(texto) {
  var p = document.createElement("p");
  p.textContent = texto;
  return p;
}

function nodo(tag, texto, clase) {
  var el = document.createElement(tag);
  if (texto !== undefined && texto !== null) el.textContent = texto;
  if (clase) el.className = clase;
  return el;
}

function dineroTexto(d) {
  return Orbit.dinero(d.valor) + " " + d.moneda;
}

function cuentaProductos(n) {
  return n + (n === 1 ? " producto" : " productos");
}

function cuentaAnuncios(n) {
  return n + (n === 1 ? " anuncio" : " anuncios");
}

function filtraDecisiones(valor) {
  document.querySelectorAll("tr[data-decision-producto]").forEach(function (fila) {
    var motivos = fila.dataset.motivos ? fila.dataset.motivos.split(" ") : [];
    var visible = true;
    if (valor === "con-meta") visible = fila.dataset.conMeta === "si";
    else if (valor === "sin-meta") visible = fila.dataset.conMeta === "no";
    else if (valor.indexOf("motivo:") === 0) visible = motivos.indexOf(valor.slice(7)) !== -1;
    fila.hidden = !visible;
  });
}

function nombreProducto(productId) {
  var fila = document.querySelector('tr[data-pausa-producto="' + productId + '"]');
  return fila && fila.dataset.nombre ? fila.dataset.nombre : "producto " + productId;
}

function tablaSimulacion(sim) {
  var envoltura = nodo("div", null, "tabla-scroll");
  envoltura.setAttribute("role", "region");
  envoltura.setAttribute("aria-label", "Productos que pausaría");
  envoltura.tabIndex = 0;
  var tabla = nodo("table");
  tabla.id = "limites-tabla";
  var cabeza = nodo("tr");
  ["Producto", "Gasto en la ventana", "Clics", "Anuncios"].forEach(function (t) {
    cabeza.appendChild(nodo("th", t));
  });
  tabla.appendChild(nodo("thead")).appendChild(cabeza);
  var cuerpo = tabla.appendChild(nodo("tbody"));
  sim.productos.forEach(function (x) {
    var fila = nodo("tr");
    fila.dataset.simulado = String(x.producto.product_id);
    fila.appendChild(nodo("td", nombreProducto(x.producto.product_id)));
    fila.appendChild(nodo("td", dineroTexto(x.gasto)));
    fila.appendChild(nodo("td", Orbit.numero(x.clics)));
    fila.appendChild(nodo("td", Orbit.numero(x.anuncios)));
    cuerpo.appendChild(fila);
  });
  var total = nodo("tr");
  total.appendChild(nodo("th", "Total"));
  total.appendChild(nodo("td", dineroTexto(sim.gasto_total)));
  total.appendChild(nodo("td", ""));
  total.appendChild(nodo("td", Orbit.numero(sim.anuncios_total)));
  tabla.appendChild(nodo("tfoot")).appendChild(total);
  envoltura.appendChild(tabla);
  return envoltura;
}

function cajaCosto(titulo, dato, marca, sim) {
  var caja = nodo("div", null, "limites-costo");
  caja.dataset[marca] = "";
  caja.appendChild(nodo("p", titulo, "kpi-etiqueta"));
  if (dato && dato.tipo === "SinDato") {
    caja.appendChild(nodo("p", "sin dato", "kpi-valor"));
    var porque = (dato.motivos || []).indexOf("sin_historia") !== -1
      ? sim.primer_dato
        ? "Sin historia: el reporte de productos empieza el " + sim.primer_dato +
          ", después del " + sim.ventana_anterior.desde + "."
        : "Sin historia: todavía no hay datos del reporte de productos."
      : "Sin dato: " + (dato.motivos || []).map(function (m) {
        return Orbit.etiqueta(m, "motivo_producto");
      }).join(", ") + ".";
    caja.appendChild(nodo("p", porque, "kpi-contexto"));
  } else {
    caja.appendChild(nodo("p", dineroTexto(dato), "kpi-valor"));
  }
  return caja;
}

function ventanaTexto(ventana) {
  var fin = new Date(Date.parse(ventana.hasta_exclusivo + "T00:00:00Z") - 86400000);
  return "del " + ventana.desde + " al " + fin.toISOString().slice(0, 10);
}

function pintaSimulacion(zona, sim) {
  zona.replaceChildren();
  var lim = sim.limites;
  zona.appendChild(
    parrafo(
      "Con " + Orbit.numero(lim.clics_min) + " clics y " + dineroTexto(lim.gasto_min) +
        " como mínimos, en la ventana " + ventanaTexto(sim.ventana) + " se pausaría:"
    )
  );
  if (sim.productos.length) {
    zona.appendChild(tablaSimulacion(sim));
  } else {
    var vacio = parrafo("Ningún producto con datos completos llegaría a la pausa con estos límites.");
    vacio.dataset.simulacionVacia = "";
    zona.appendChild(vacio);
  }
  if (sim.sin_cobertura_d7 > 0) {
    var cobertura = nodo(
      "p",
      cuentaProductos(sim.sin_cobertura_d7) + (sim.sin_cobertura_d7 === 1 ? " no se puede" : " no se pueden") +
        " juzgar: alguna fecha de la ventana no tiene datos del reporte." +
        " No es cero: falta el dato.",
      "aviso"
    );
    cobertura.dataset.sinCobertura = String(sim.sin_cobertura_d7);
    zona.appendChild(cobertura);
  }
  var costos = nodo("div", null, "limites-costos");
  costos.appendChild(
    cajaCosto("Gasto que se habría evitado", sim.gasto_evitado, "gastoEvitado", sim)
  );
  costos.appendChild(
    cajaCosto("Ventas que se habrían perdido", sim.ventas_perdidas, "ventasPerdidas", sim)
  );
  zona.appendChild(costos);
  var anterior =
    "Con estos límites, la ventana " + ventanaTexto(sim.ventana_anterior) + " habría pausado " +
    cuentaProductos(sim.productos_anteriores.length) + "; arriba, lo que esos productos gastaron y " +
    "vendieron después, " + ventanaTexto(sim.ventana) + ".";
  if (sim.sin_cobertura_d7_anterior > 0) {
    anterior += " " + cuentaProductos(sim.sin_cobertura_d7_anterior) + " de aquella ventana sin cobertura.";
  }
  if (sim.sin_dato_despues > 0) {
    anterior +=
      " " + sim.sin_dato_despues + " de los pausados no tienen dato completo después: no suman.";
  }
  zona.appendChild(nodo("p", anterior, "mutado"));
  var frase = nodo(
    "p",
    "El gasto pasado no es ahorro seguro: es lo que esos productos gastaron, no lo que dejarán de gastar."
  );
  frase.dataset.fraseAhorro = "";
  zona.appendChild(frase);
  var desde = nodo(
    "p",
    sim.primer_dato
      ? "Hay datos del reporte de productos desde el " + sim.primer_dato + "."
      : "Todavía no hay datos del reporte de productos.",
    "mutado"
  );
  desde.dataset.primerDato = sim.primer_dato || "";
  zona.appendChild(desde);
  zona.appendChild(nodo("p", "Sin guardar: los límites vigentes no cambiaron.", "mutado"));
}

var simulacionEnCurso = 0;

function simularLimites(form) {
  var zona = document.getElementById("limites-simulacion");
  var estado = document.getElementById("limites-sim-estado");
  var clics = form.elements.clics.value.trim();
  var gasto = form.elements.gasto.value.trim();
  var url =
    "/api/dashboard/productos/simula-pausa?platform=" + encodeURIComponent(form.dataset.plataforma) +
    "&clics=" + encodeURIComponent(clics) + "&gasto=" + encodeURIComponent(gasto);
  var turno = ++simulacionEnCurso;
  estado.textContent = "Simulando sin guardar…";
  Orbit.getJson(url)
    .then(function (r) {
      if (turno !== simulacionEnCurso) return;
      if (!r.ok) {
        var error = nodo(
          "p",
          (r.status === 422 ? "No se puede simular: " : "Error: ") + mensajeError(r.data, r.status) + ".",
          "alerta"
        );
        error.dataset.limitesRechazo = String(r.status);
        zona.replaceChildren(error);
        estado.textContent =
          r.status === 422 ? "La simulación no corrió: " + mensajeError(r.data, r.status) + "." : "La simulación falló.";
        return;
      }
      pintaSimulacion(zona, r.data);
      estado.textContent = "Simulación lista: pausaría " + cuentaProductos(r.data.productos.length) + ".";
    })
    .catch(function () {
      if (turno !== simulacionEnCurso) return;
      estado.textContent = "Error de red al simular.";
    });
}

function guardarLimites(form, campos) {
  var estado = form.querySelector("[data-estado]");
  var clics = campos.elements.clics;
  var gasto = campos.elements.gasto;
  if (!/^\d+$/.test(clics.value.trim())) {
    estado.textContent = "Clics mínimos: escribe un número entero.";
    return;
  }
  if (
    form.dataset.guardados === "true" &&
    clics.value.trim() === clics.defaultValue.trim() &&
    gasto.value.trim() === gasto.defaultValue.trim()
  ) {
    estado.textContent = "Nada que cambiar.";
    return;
  }
  var cuerpo = {
    base_config_version_id: Number(form.dataset.configId),
    limites_pausa: {
      clics: Number(clics.value.trim()),
      gasto: { valor: gasto.value.trim(), moneda: campos.dataset.moneda },
    },
  };
  Orbit.enviarUnaVez(
    {
      llave: form,
      botones: [form.querySelector("button[type=submit]")],
      estado: estado,
      errorRed: "Error de red al guardar los límites.",
    },
    function () {
      return Orbit.postJson(
        "/api/ads-optimizer/settings/" + form.dataset.plataforma,
        cuerpo,
        form.elements.token.value
      ).then(function (r) {
        if (r.ok) {
          form.elements.token.value = "";
          window.location.reload();
          return {
            ok: true,
            texto: "Guardado: " + (r.data.label || r.data.config_version_id) + ".",
          };
        }
        if (r.status === 409) {
          return {
            ok: false,
            texto:
              "No se guardó: la configuración cambió mientras editabas (" +
              mensajeError(r.data, r.status) +
              "). Recarga la página.",
          };
        }
        return {
          ok: false,
          texto: (r.status === 422 ? "No se guardó: " : "Error: ") + mensajeError(r.data, r.status) + ".",
        };
      });
    }
  );
}

var pasoPausa = null;

function cajaPausa() {
  var caja = document.getElementById("pausa-vivo");
  return {
    caja: caja,
    confirmar: document.getElementById("pausa-confirmar"),
    titulo: document.querySelector("#pausa-confirmar-titulo strong"),
    detalle: document.getElementById("pausa-confirmar-detalle"),
    form: document.getElementById("pausa-confirmar-form"),
    estado: document.getElementById("pausa-vivo-estado"),
  };
}

function resumenEncender(sim) {
  var lim = sim.limites;
  var partes = [
    parrafo(
      "Con tus límites guardados (" + Orbit.numero(lim.clics_min) + " clics y " + dineroTexto(lim.gasto_min) +
        "), Orbit pausaría " + cuentaAnuncios(sim.anuncios_total) + " de " +
        cuentaProductos(sim.productos.length) + ", que gastaron " + dineroTexto(sim.gasto_total) +
        " en la ventana " + ventanaTexto(sim.ventana) + "."
    ),
  ];
  partes[0].dataset.resumenEncender = "";
  if (sim.sin_cobertura_d7 > 0) {
    var cobertura = nodo(
      "p",
      cuentaProductos(sim.sin_cobertura_d7) + (sim.sin_cobertura_d7 === 1 ? " no se puede" : " no se pueden") +
        " juzgar todavía: falta cobertura del reporte. No se pausan hasta tener el dato.",
      "aviso"
    );
    cobertura.dataset.sinCobertura = String(sim.sin_cobertura_d7);
    partes.push(cobertura);
  }
  partes.push(
    parrafo(
      "Encendida, Orbit pausa los anuncios propuestos cuando pasan 48 horas sin que los rechaces y puedes regresar cualquier anuncio " +
        "desde esta pantalla. Las propuestas de práctica abiertas se descartan y el ciclo siguiente " +
        "propone las reales."
    )
  );
  return partes;
}

function abrePasoPausa(modo, disparador) {
  var p = cajaPausa();
  pasoPausa = { modo: modo, disparador: disparador };
  p.confirmar.hidden = false;
  p.form.hidden = true;
  p.form.elements.token.value = "";
  p.estado.textContent = "";
  if (modo === "shadow") {
    p.titulo.textContent = "¿Volver a práctica?";
    p.detalle.replaceChildren(
      parrafo(
        "La pausa vuelve a práctica: Orbit deja de pausar anuncios y las propuestas quedan " +
          "registradas sin efecto. Los anuncios que Orbit ya pausó siguen pausados."
      )
    );
    p.form.hidden = false;
    p.form.elements.token.focus();
    return;
  }
  p.titulo.textContent = "¿Encender la pausa?";
  p.detalle.replaceChildren(parrafo("Simulando con tus límites guardados…"));
  p.confirmar.focus();
  var paso = pasoPausa;
  Orbit.getJson(
    "/api/dashboard/productos/simula-pausa?platform=" + encodeURIComponent(p.caja.dataset.plataforma)
  )
    .then(function (r) {
      if (pasoPausa !== paso) return;
      if (!r.ok) {
        var error = nodo(
          "p",
          "No se puede encender sin ver la simulación: " + mensajeError(r.data, r.status) + ".",
          "alerta"
        );
        error.dataset.simulacionFallo = String(r.status);
        p.detalle.replaceChildren(error);
        return;
      }
      p.detalle.replaceChildren.apply(p.detalle, resumenEncender(r.data));
      p.form.hidden = false;
      p.form.elements.token.focus();
    })
    .catch(function () {
      if (pasoPausa !== paso) return;
      p.detalle.replaceChildren(nodo("p", "Error de red al simular: no se puede encender.", "alerta"));
    });
}

function cancelaPasoPausa() {
  var p = cajaPausa();
  var disparador = pasoPausa && pasoPausa.disparador;
  pasoPausa = null;
  p.confirmar.hidden = true;
  p.form.hidden = true;
  p.form.elements.token.value = "";
  p.detalle.replaceChildren();
  p.estado.textContent = "Cancelado: no se cambió nada.";
  if (disparador) disparador.focus();
}

function confirmaPasoPausa() {
  var p = cajaPausa();
  if (!pasoPausa || pasoPausa.enviando) return;
  var paso = pasoPausa;
  var modo = paso.modo;
  paso.enviando = true;
  var cuerpo = { modo: modo, base_config_version_id: Number(p.caja.dataset.configId) };
  p.estado.textContent = "Enviando…";
  Orbit.postJson("/api/ads-optimizer/productos/pausa/" + p.caja.dataset.plataforma, cuerpo, p.form.elements.token.value)
    .then(function (r) {
      if (r.ok) {
        p.form.elements.token.value = "";
        p.estado.textContent =
          modo === "live" ? "Pausa en vivo. Recargando…" : "La pausa volvió a práctica. Recargando…";
        window.location.reload();
        return;
      }
      paso.enviando = false;
      if (r.status === 409) {
        p.estado.textContent =
          "No se cambió: la configuración cambió mientras mirabas (" + mensajeError(r.data, r.status) +
          "). Recarga la página.";
        return;
      }
      p.estado.textContent =
        (r.status === 422 ? "No se cambió: " : "Error: ") + mensajeError(r.data, r.status) + ".";
    })
    .catch(function () {
      paso.enviando = false;
      p.estado.textContent = "Error de red: no se cambió la pausa.";
    });
}

function cableaPausa() {
  var caja = document.getElementById("pausa-vivo");
  if (!caja) return;
  var encender = document.getElementById("pausa-encender");
  if (encender) {
    encender.addEventListener("click", function () {
      if (encender.disabled) return;
      abrePasoPausa("live", encender);
    });
  }
  var volver = document.getElementById("pausa-volver");
  if (volver) {
    volver.addEventListener("click", function () {
      abrePasoPausa("shadow", volver);
    });
  }
  document.getElementById("pausa-cancelar").addEventListener("click", cancelaPasoPausa);
  var form = document.getElementById("pausa-confirmar-form");
  form.addEventListener("submit", function (evento) {
    evento.preventDefault();
    confirmaPasoPausa();
  });
}

document.addEventListener("DOMContentLoaded", function () {
  cableaPausa();
  var campos = document.getElementById("limites-simular");
  if (campos) {
    campos.addEventListener("submit", function (evento) {
      evento.preventDefault();
      simularLimites(campos);
    });
    [campos.elements.clics, campos.elements.gasto].forEach(function (campo) {
      campo.addEventListener("change", function () {
        simularLimites(campos);
      });
    });
    var guardar = document.getElementById("limites-guardar");
    if (guardar) {
      guardar.addEventListener("submit", function (evento) {
        evento.preventDefault();
        guardarLimites(guardar, campos);
      });
    }
  }
  var filtro = document.getElementById("decisiones-filtro");
  if (filtro) {
    filtro.addEventListener("change", function () {
      filtraDecisiones(filtro.value);
    });
  }
});
})();
