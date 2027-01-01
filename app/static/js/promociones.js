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

  // PROMOCIONES 02 C: el simulador pinta sus montos con el signo `$` y un
  // formato propio de la pantalla. NO usa `Orbit.dinero` (lo comparten otras
  // seis pantallas y devuelve «—» en los nulos): aqui un monto nulo se queda en
  // «—» sin signo, nunca «$—». `Intl` formatea el texto decimal exacto sin
  // pasar por float; solo se usa en el DOM, jamas en un POST.
  var FORMATO_DINERO = new Intl.NumberFormat("es-MX", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
  var NUMERO = /^[-+]?(\d+\.?\d*|\.\d+)(e[-+]?\d+)?$/i;

  function dineroSimulador(valor) {
    if (valor === null || valor === undefined || valor === "") return "—";
    var texto = String(valor).trim();
    if (!NUMERO.test(texto)) return "$" + texto;
    return "$" + FORMATO_DINERO.format(texto);
  }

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
          "Precio con la promoción: " + dineroSimulador(evaluacion.precio) +
            (evaluacion.descuento
              ? " (" + Orbit.fraccionPct(evaluacion.descuento) + " menos)"
              : "")
        )
      );
      bloque.appendChild(
        parrafo(
          "promo-datos",
          "Ganas hoy " + dineroSimulador(evaluacion.ganancia_hoy) + " por pieza y con la promoción " +
            dineroSimulador(evaluacion.ganancia_promo) + "."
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
          parrafo("leyenda", "Incluye " + dineroSimulador(evaluacion.cargo) + " de cargo por canje.")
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
    if (respuesta && respuesta.data && respuesta.data.detail) {
      return Orbit.errorTexto(respuesta.data, respuesta.status);
    }
    return "No se pudo mandar la acción (HTTP " + (respuesta ? respuesta.status : "?") + ").";
  }

  function enviaAccion(accion) {
    if (!token || !token.value.trim()) {
      avisoEscritura("Escribe la clave para guardar cambios para mandar la acción.");
      if (token) token.focus();
      return;
    }
    var cuerpo = {
      promo_ref: accion.dataset.promoRef,
      clave_oferta: accion.dataset.claveOferta || "",
      externo: accion.dataset.externo,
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
    var aplica = accion.dataset.accion === "aplicar";
    var boton = accion.querySelector(aplica ? "[data-accion-aplicar]" : "[data-accion-salir]");
    Orbit.enviarUnaVez(
      {
        llave: llaveMeli(accion),
        botones: [boton],
        estado: estado,
        errorRed: "Error de red al mandar la acción.",
      },
      function () {
        return Orbit.postJson(accion.dataset.endpoint, cuerpo, token.value).then(function (r) {
          if (!r.ok) return { ok: false, texto: detalleError(r) };
          var resultado = leeResultado(r);
          avisoEscritura(resultado.motivo || resultado.cierre);
          return {
            ok: resultado.ok,
            texto: resultado.motivo
              ? resultado.etiqueta + ": " + resultado.motivo
              : resultado.etiqueta + ".",
          };
        });
      }
    ).then(function () {
      if (aplica) actualizaTopeMeli(accion);
    });
  }

  // Los estados internos se muestran con las frases de ESTADO_ACCION_PROMO; una
  // rechazada libera el boton.
  function leeResultado(respuesta) {
    var datos = respuesta.data || {};
    var estado = datos.estado || "pendiente";
    var etiqueta = Orbit.etiqueta(estado, "estado_accion_promo");
    // La etiqueta de sin acuse ya dice que hace la proxima lectura.
    var sinAcuse = estado === "enviada_sin_acuse";
    return {
      ok: estado !== "rechazada",
      etiqueta: etiqueta,
      sinAcuse: sinAcuse,
      cierre: sinAcuse ? etiqueta + "." : "La próxima lectura confirma el resultado.",
      motivo: datos.motivo,
    };
  }

  function llaveMeli(form) {
    var d = form.dataset;
    return ["meli", d.promoRef, d.claveOferta || "", d.externo].join("|");
  }

  // PROMOCIONES 02 A1: tope de descuento en el formulario de MeLi. Quien
  // manda es el servidor; aqui solo se muestra la cuenta y se deshabilita el
  // boton fuera del tope o sin referencia.
  function actualizaTopeMeli(form) {
    var campo = form.elements.precio;
    var boton = form.querySelector("[data-accion-aplicar]");
    var aviso = form.querySelector("[data-tope-precio]");
    if (!campo || !boton) return;
    function pon(bloqueado) {
      boton.disabled = bloqueado || Orbit.enviado(llaveMeli(form));
    }
    var referencia = parseFloat(form.dataset.precioReferencia || "");
    var tope = parseFloat(form.dataset.topePct || "30");
    if (!isFinite(referencia) || referencia <= 0) {
      if (aviso) {
        aviso.textContent = "sin precio de referencia reciente: no se puede aplicar desde aquí";
      }
      pon(true);
      return;
    }
    var valor = parseFloat(campo.value);
    if (!isFinite(valor) || valor <= 0) {
      if (aviso) {
        aviso.textContent =
          "Tope: " + tope + " % de descuento sobre $" + referencia + ".";
      }
      pon(campo.disabled);
      return;
    }
    var descuento = (1 - valor / referencia) * 100;
    if (aviso) {
      aviso.textContent =
        descuento.toFixed(1) +
        " % de descuento sobre $" +
        referencia +
        " (tope " +
        tope +
        " %).";
    }
    pon(campo.disabled || valor >= referencia || descuento > tope + 1e-9);
  }

  if (typeof document.querySelectorAll === "function") {
    document.querySelectorAll("form.promo-accion-form").forEach(function (accion) {
      accion.addEventListener("submit", function (evento) {
        evento.preventDefault();
        enviaAccion(accion);
      });
      if (accion.dataset.accion === "aplicar") {
        var campo = accion.elements.precio;
        if (campo) {
          campo.addEventListener("input", function () {
            actualizaTopeMeli(accion);
          });
        }
        actualizaTopeMeli(accion);
      }
    });
  }

  // PROMOCIONES 01 P7: precio rebajado de Amazon. El formulario comparte el
  // token de escritura. "Aplicar" manda precio rebajado, inicio y fin (en UTC);
  // "Salir" manda solo el SKU y quita todas las ventanas (tambien las de
  // Seller Central).
  var formAmazon = document.getElementById("promos-amazon-form");

  // PROMOCIONES 02 A1: el tope del precio rebajado de Amazon se calcula contra
  // la referencia del SKU elegido (la misma que valida el servidor).
  function actualizaTopeAmazon() {
    if (!formAmazon) return;
    var productoAmazon = document.getElementById("promos-amazon-producto");
    var precioAmazon = document.getElementById("promos-amazon-precio");
    var boton = formAmazon.querySelector("[data-accion-aplicar]");
    var aviso = document.getElementById("promos-amazon-tope");
    var salir = formAmazon.querySelector("[data-accion-salir]");
    if (!productoAmazon || !precioAmazon || !boton || !aviso) return;
    var enVuelo = Orbit.enviado(llaveAmazon(productoAmazon.value));
    if (salir) salir.disabled = enVuelo;
    function pon(bloqueado) {
      boton.disabled = bloqueado || enVuelo;
    }
    var tope = parseFloat(formAmazon.dataset.topePct || "30");
    var modoLive = formAmazon.dataset.modoEscritura === "live";
    var opcion =
      productoAmazon.selectedOptions && productoAmazon.selectedOptions[0];
    var referencia = opcion
      ? parseFloat(opcion.dataset.precioReferencia || "")
      : NaN;
    if (!isFinite(referencia) || referencia <= 0) {
      aviso.textContent =
        "sin precio de referencia reciente: no se puede aplicar desde aquí";
      pon(true);
      return;
    }
    var valor = parseFloat(precioAmazon.value);
    if (!isFinite(valor) || valor <= 0) {
      aviso.textContent =
        "Tope: " + tope + " % de descuento sobre $" + referencia + ".";
      pon(!modoLive);
      return;
    }
    var descuento = (1 - valor / referencia) * 100;
    aviso.textContent =
      descuento.toFixed(1) +
      " % de descuento sobre $" +
      referencia +
      " (tope " +
      tope +
      " %).";
    pon(!modoLive || valor >= referencia || descuento > tope + 1e-9);
  }

  function isoDeLocal(valor) {
    if (!valor) return null;
    var fecha = new Date(valor);
    if (isNaN(fecha.getTime())) return null;
    return fecha.toISOString();
  }

  function enviaAmazon(modo) {
    if (!formAmazon) return;
    if (!token || !token.value.trim()) {
      avisoEscritura("Escribe la clave para guardar cambios para mandar la acción.");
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
    Orbit.enviarUnaVez(
      {
        llave: llaveAmazon(producto.value),
        botones: [
          formAmazon.querySelector("[data-accion-aplicar]"),
          formAmazon.querySelector("[data-accion-salir]"),
        ],
        estado: salidaEscritura,
        errorRed: "Error de red al mandar la acción.",
      },
      function () {
        return Orbit.postJson(url, cuerpo, token.value).then(function (r) {
          if (!r.ok) return { ok: false, texto: detalleError(r) };
          var resultado = leeResultado(r);
          return {
            ok: resultado.ok,
            texto: resultado.motivo
              ? resultado.etiqueta + ": " + resultado.motivo
              : resultado.sinAcuse
                ? resultado.cierre
                : resultado.etiqueta + ". " + resultado.cierre,
          };
        });
      }
    ).then(actualizaTopeAmazon);
  }

  function llaveAmazon(sku) {
    return "amazon|" + sku;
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
    var productoAmazon = document.getElementById("promos-amazon-producto");
    var precioAmazon = document.getElementById("promos-amazon-precio");
    [productoAmazon, precioAmazon].forEach(function (nodo) {
      if (!nodo) return;
      nodo.addEventListener("change", actualizaTopeAmazon);
      nodo.addEventListener("input", actualizaTopeAmazon);
    });
    actualizaTopeAmazon();
  }
})();
