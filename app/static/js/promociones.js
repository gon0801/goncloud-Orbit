"use strict";
// Simulador de /promociones (PROMOCIONES 01 P5). La CSP default-src 'self'
// prohibe el JS en linea: este archivo es el unico que calcula en el navegador,
// y no calcula: pide la cuenta al backend (el mismo evaluador de la pantalla) y
// solo pinta. No guarda nada ni manda escrituras.
(function () {
  var datosNodo = document.getElementById("datos-promociones");
  var form = document.getElementById("promos-simulador");
  if (!datosNodo || !form) return;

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

  form.addEventListener("submit", function (evento) {
    evento.preventDefault();
    recalcula();
  });
  [producto, descuento, cargo].forEach(function (nodo) {
    if (!nodo) return;
    nodo.addEventListener("change", recalcula);
  });
})();
