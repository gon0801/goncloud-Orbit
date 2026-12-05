"use strict";
// Simulador de /promociones (PROMOCIONES 01 P5). La CSP default-src 'self'
// prohibe el JS en linea: este archivo es el unico que calcula en el navegador,
// y no calcula: pide la cuenta al backend (el mismo evaluador de la pantalla) y
// solo pinta. No guarda nada ni manda escrituras.
(function () {
  var datosNodo = document.getElementById("datos-promociones");
  var form = document.getElementById("promos-simulador");
  if (!datosNodo) return;

  var datos;
  try {
    datos = JSON.parse(datosNodo.textContent);
  } catch (_) {
    return;
  }

  var producto = document.getElementById("sim-producto");
  var descuento = document.getElementById("sim-descuento");
  var cargo = document.getElementById("sim-cargo");
  var salida = document.getElementById("sim-resultado");
  var turno = 0;

  function parrafo(clase, texto) {
    return Orbit.el("p", { class: clase }, texto);
  }

  function chip(veredicto) {
    var tono = "aviso";
    if (veredicto === "te_cuesta_poco") tono = "ok";
    else if (veredicto === "te_cuesta_mucho" || veredicto === "pierdes_dinero") tono = "alerta";
    return Orbit.el("span", { class: "chip " + tono }, Orbit.etiqueta(veredicto, "veredicto_promo"));
  }

  function pinta(dato) {
    var evaluacion = dato.evaluacion || {};
    var bloque = Orbit.el("div", { class: "promo-cuenta" });
    bloque.appendChild(parrafo("promo-cuenta-titulo", "Tu cuenta con el descuento"));
    bloque.appendChild(Orbit.el("p", null, chip(evaluacion.veredicto)));
    if (evaluacion.motivo) {
      bloque.appendChild(
        parrafo("leyenda promo-motivo", Orbit.etiqueta(evaluacion.motivo, "motivo_promo"))
      );
    }
    if (evaluacion.ganancia_hoy !== null && evaluacion.ganancia_hoy !== undefined) {
      bloque.appendChild(
        parrafo(
          "promo-datos",
          "Precio con la promoción: " + Orbit.dinero(evaluacion.precio) +
            (evaluacion.descuento
              ? " (" + Orbit.fraccionPct(evaluacion.descuento) + " menos)"
              : "")
        )
      );
      bloque.appendChild(
        parrafo(
          "promo-datos",
          "Ganas hoy " + Orbit.dinero(evaluacion.ganancia_hoy) + " por pieza y con la promoción " +
            Orbit.dinero(evaluacion.ganancia_promo) + "."
        )
      );
      if (evaluacion.venta_extra !== null && evaluacion.venta_extra !== undefined) {
        bloque.appendChild(
          parrafo(
            "promo-datos",
            "Necesitas vender " + Orbit.fraccionPct(evaluacion.venta_extra) +
              " más para ganar lo mismo."
          )
        );
      } else if (evaluacion.veredicto === "pierdes_dinero") {
        bloque.appendChild(parrafo("promo-datos", "Con la promoción pierdes dinero en cada pieza."));
      }
      if (evaluacion.cargo !== null && evaluacion.cargo !== undefined) {
        bloque.appendChild(
          parrafo("leyenda", "Incluye " + Orbit.dinero(evaluacion.cargo) + " de cargo por canje.")
        );
      }
      if (evaluacion.supuesto_reembolso) {
        bloque.appendChild(
          parrafo(
            "leyenda",
            "Suponemos que el reembolso de la plataforma paga comisión e impuestos como el precio."
          )
        );
      }
    }
    salida.replaceChildren(bloque);
  }

  function mensaje(texto) {
    salida.replaceChildren(parrafo("leyenda", texto));
  }

  function consulta() {
    var parametros = new URLSearchParams({
      plataforma: datos.plataforma,
      listing_id: producto.value,
      descuento_pct: descuento.value,
    });
    if (datos.cargo_permitido && cargo && cargo.value !== "") {
      parametros.set("cargo", cargo.value);
    }
    return datos.endpoint + "?" + parametros.toString();
  }

  function recalcula() {
    if (!producto.value) {
      mensaje("Elige un producto para ver la cuenta.");
      return;
    }
    var mio = ++turno;
    Orbit.getJson(consulta())
      .then(function (respuesta) {
        if (mio !== turno) return;
        if (!respuesta.ok || !respuesta.data) {
          mensaje("No se pudo calcular la cuenta. Inténtalo de nuevo.");
          return;
        }
        pinta(respuesta.data);
      })
      .catch(function () {
        if (mio !== turno) return;
        mensaje("No se pudo calcular la cuenta. Revisa la conexión e inténtalo de nuevo.");
      });
  }

  if (form) {
    form.addEventListener("submit", function (evento) {
      evento.preventDefault();
      recalcula();
    });
    [producto, descuento, cargo].forEach(function (nodo) {
      if (!nodo) return;
      nodo.addEventListener("change", recalcula);
    });
  }

  // PROMOCIONES 01 P6: "Aplicar" y "Salir" de Mercado Libre. El token va SOLO
  // en la cabecera x-orbit-token (la CSP no permite JS en linea). "Aplicar"
  // solo existe cuando el modo esta encendido y su precio cae en el rango;
  // "Salir" siempre puede mandarse.
  var token = document.getElementById("promos-token");
  var salidaEscritura = document.getElementById("promos-write-resultado");

  function avisoEscritura(texto) {
    if (salidaEscritura) salidaEscritura.textContent = texto;
  }

  function detalleError(respuesta) {
    if (respuesta && respuesta.data && respuesta.data.detail) return respuesta.data.detail;
    return "No se pudo mandar la acción (HTTP " + (respuesta ? respuesta.status : "?") + ").";
  }

  function enviaAccion(accion) {
    if (!token || !token.value.trim()) {
      avisoEscritura("Escribe el token de escritura para mandar la acción.");
      if (token) token.focus();
      return;
    }
    var cuerpo = {
      promo_ref: accion.dataset.promoRef,
      clave_oferta: accion.dataset.claveOferta || "",
      externo: accion.dataset.externo,
      tipo: accion.dataset.tipo,
      actor: "pantalla-promociones",
    };
    if (accion.dataset.accion === "aplicar") {
      var precio = accion.elements.precio;
      if (!precio || !precio.value) {
        avisoEscritura("Elige el precio que vas a pedir.");
        return;
      }
      cuerpo.precio = precio.value;
    }
    var estado = accion.querySelector("[data-estado-accion]");
    if (estado) estado.textContent = "Enviando…";
    Orbit.postJson(accion.dataset.endpoint, cuerpo, token.value)
      .then(function (respuesta) {
        if (respuesta.ok) {
          var final = (respuesta.data && respuesta.data.estado) || "pendiente";
          if (estado) estado.textContent = "Pedido enviado: " + final + ".";
          avisoEscritura("La plataforma respondió; la próxima lectura confirma el resultado.");
        } else if (estado) {
          estado.textContent = detalleError(respuesta);
        }
      })
      .catch(function () {
        if (estado) estado.textContent = "Error de red al mandar la acción.";
      });
  }

  if (typeof document.querySelectorAll === "function") {
    document.querySelectorAll("form.promo-accion-form").forEach(function (accion) {
      accion.addEventListener("submit", function (evento) {
        evento.preventDefault();
        enviaAccion(accion);
      });
    });
  }

  // PROMOCIONES 01 P7: precio rebajado de Amazon. El formulario comparte el
  // token de escritura. "Aplicar" manda precio rebajado, inicio y fin (en UTC);
  // "Salir" manda solo el SKU y quita todas las ventanas (tambien las de
  // Seller Central).
  var formAmazon = document.getElementById("promos-amazon-form");

  function isoDeLocal(valor) {
    if (!valor) return null;
    var fecha = new Date(valor);
    if (isNaN(fecha.getTime())) return null;
    return fecha.toISOString();
  }

  function enviaAmazon(modo) {
    if (!formAmazon) return;
    if (!token || !token.value.trim()) {
      avisoEscritura("Escribe el token de escritura para mandar la acción.");
      if (token) token.focus();
      return;
    }
    var producto = document.getElementById("promos-amazon-producto");
    if (!producto || !producto.value) {
      avisoEscritura("Elige un producto.");
      if (producto) producto.focus();
      return;
    }
    var cuerpo = { externo: producto.value, actor: "pantalla-promociones" };
    var url = formAmazon.dataset.endpointSalir;
    if (modo === "aplicar") {
      var precio = document.getElementById("promos-amazon-precio");
      var inicio = isoDeLocal(document.getElementById("promos-amazon-inicio").value);
      var fin = isoDeLocal(document.getElementById("promos-amazon-fin").value);
      if (!precio || !precio.value) {
        avisoEscritura("Escribe el precio rebajado.");
        if (precio) precio.focus();
        return;
      }
      if (!inicio || !fin) {
        avisoEscritura("Elige la fecha de inicio y la de fin.");
        return;
      }
      cuerpo.precio = precio.value;
      cuerpo.inicio = inicio;
      cuerpo.fin = fin;
      url = formAmazon.dataset.endpointAplicar;
    }
    avisoEscritura("Enviando…");
    Orbit.postJson(url, cuerpo, token.value)
      .then(function (respuesta) {
        if (respuesta.ok) {
          var final = (respuesta.data && respuesta.data.estado) || "pendiente";
          avisoEscritura("Amazon respondió: " + final + ". La próxima lectura confirma el resultado.");
        } else {
          avisoEscritura(detalleError(respuesta));
        }
      })
      .catch(function () {
        avisoEscritura("Error de red al mandar la acción.");
      });
  }

  if (formAmazon) {
    formAmazon.addEventListener("submit", function (evento) {
      evento.preventDefault();
      enviaAmazon("aplicar");
    });
    var salirAmazon = formAmazon.querySelector("[data-accion-salir]");
    if (salirAmazon) {
      salirAmazon.addEventListener("click", function (evento) {
        evento.preventDefault();
        enviaAmazon("salir");
      });
    }
  }
})();
