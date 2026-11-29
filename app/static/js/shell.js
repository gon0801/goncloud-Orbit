(function () {
"use strict";
// El chrome lee las mismas APIs que Propuestas y Salud; no replica consultas.
document.addEventListener("DOMContentLoaded", function () {
  function configurarMas() {
    const boton = document.getElementById("nav-mas-toggle");
    const menu = document.getElementById("nav-mas");
    if (!boton || !menu) return;
    function cerrar() {
      menu.hidden = true;
      boton.setAttribute("aria-expanded", "false");
    }
    boton.addEventListener("click", function () {
      const abrir = menu.hidden;
      menu.hidden = !abrir;
      boton.setAttribute("aria-expanded", abrir ? "true" : "false");
      if (abrir) menu.querySelector("a").focus();
    });
    menu.addEventListener("keydown", function (event) {
      if (event.key === "Escape") {
        cerrar();
        boton.focus();
      }
    });
    document.addEventListener("click", function (event) {
      if (!menu.hidden && !menu.contains(event.target) && !boton.contains(event.target)) cerrar();
    });
  }
  configurarMas();

  // Subnavegacion movil: en escritorio mandan los enlaces del nav; en movil el
  // mismo grupo se elige con un select nativo. No se navega al cambiar el
  // value: en Chrome las flechas sobre el select cerrado lo cambian y
  // disparan change sin que el usuario confirme. Se navega solo con «Ir».
  function configurarSubnavegacion() {
    const select = document.getElementById("subnavegacion-select");
    const ir = document.getElementById("subnavegacion-ir");
    if (!select || !ir) return;
    // Chrome restaura el value del select al volver por el historial. Se
    // restablece la opcion que el servidor marco para la pantalla actual,
    // para que el control no muestre la seccion de la que se salio.
    function volverAlaActual() {
      const actual = select.querySelector("option[selected]");
      if (actual) select.value = actual.value;
    }
    window.addEventListener("pageshow", volverAlaActual);
    ir.addEventListener("click", function () {
      const destino = select.value;
      volverAlaActual();
      if (destino) window.location.assign(destino);
    });
  }
  configurarSubnavegacion();

  // Una plataforma por vista: el disparador abre la hoja inferior movil; se
  // cierra con el mismo boton, un clic fuera o Escape, devolviendo el foco.
  function configurarSelectorPlataforma() {
    document.querySelectorAll("[data-selector-plataforma]").forEach(function (selector) {
      const boton = selector.querySelector("[data-selector-trigger]");
      const hoja = selector.querySelector("[data-selector-hoja]");
      if (!boton || !hoja) return;
      function cerrar(devolverFoco) {
        hoja.hidden = true;
        boton.setAttribute("aria-expanded", "false");
        if (devolverFoco) boton.focus();
      }
      boton.addEventListener("click", function () {
        if (!hoja.hidden) {
          cerrar(false);
          return;
        }
        hoja.hidden = false;
        boton.setAttribute("aria-expanded", "true");
        const primera = hoja.querySelector("a, button");
        if (primera) primera.focus();
      });
      hoja.addEventListener("keydown", function (evento) {
        if (evento.key === "Escape") cerrar(true);
      });
      document.addEventListener("click", function (evento) {
        if (hoja.hidden) return;
        if (hoja.contains(evento.target) || boton.contains(evento.target)) return;
        cerrar(false);
      });
    });
  }
  configurarSelectorPlataforma();

  const contador = document.getElementById("propuestas-contador");
  const repContador = document.getElementById("reputacion-contador");
  const enviosContador = document.getElementById("envios-contador");
  const ciclo = document.getElementById("ciclo-resumen");
  if (!contador || !ciclo) return;

  function pintarBadge(nodo, texto, etiqueta) {
    if (!nodo) return;
    nodo.textContent = String(texto);
    nodo.setAttribute("aria-label", etiqueta);
    nodo.hidden = false;
  }
  function badges(rol) {
    return document.querySelectorAll('[data-rol="' + rol + '"]');
  }

  async function leer(url) {
    const r = await Orbit.getJson(url);
    if (!r.ok || !r.jsonOk) throw new Error("Lectura no disponible");
    return r.data;
  }

  // Endpoint liviano (/chrome): evita disparar /cortes + /salud completos en cada pagina.
  leer("/api/dashboard/chrome").then(datos => {
    const prop = datos.propuestas || {};
    // MELI ADS 01 (M5): el contador de Oportunidades suma las propuestas de
    // Mercado Libre. `null` es "no visible / no se pudo leer", nunca un cero.
    const meli = prop.meli == null ? 0 : Number(prop.meli) || 0;
    const n = (Number(prop.live) || 0) + meli;
    const practica = Number(prop.shadow) || 0;
    const etiqueta = n + " pendientes (" + practica + " de práctica)";
    pintarBadge(contador, n, etiqueta);
    badges("propuestas").forEach(function (nodo) { pintarBadge(nodo, n, etiqueta); });

    ciclo.replaceChildren();
    Object.entries(datos.plataformas || {}).forEach(([plataforma, salud]) => {
      const nombre = Orbit.etiqueta(plataforma, "plataforma");
      const linea = document.createElement("div");
      const ultimo = salud.ultimo_ciclo;
      if (!ultimo) linea.textContent = nombre + " · sin ciclo";
      else {
        const estado = document.createElement("span");
        estado.className = "chip " + (ultimo.status === "done" ? "ok" : ["failed", "degraded"].includes(ultimo.status) ? "alerta" : "");
        estado.textContent = nombre + " · " + Orbit.etiqueta(ultimo.status, "estado_ciclo") + " · " + Orbit.etiqueta(ultimo.mode, "modo");
        estado.title = ultimo.status + " · " + ultimo.mode;
        const detalle = document.createElement("small");
        detalle.className = "mutado";
        detalle.textContent = Orbit.fechaHora(ultimo.started_at) + " · " + Orbit.numero(ultimo.decisions_count) + " decisiones";
        linea.append(estado, detalle);
      }
      ciclo.append(linea);
    });
  }).catch(() => {
    const etiqueta = "Propuestas: no se pudo consultar";
    pintarBadge(contador, "—", etiqueta);
    badges("propuestas").forEach(function (nodo) { pintarBadge(nodo, "—", etiqueta); });
    ciclo.textContent = "No se pudo consultar";
  });

  // Contador de alertas de reputacion: el badge es aviso de accion, solo
  // se muestra cuando hay abiertas; en cero o error queda oculto.
  if (repContador) {
    leer("/api/reputacion/contador").then(datos => {
      const total = Number(datos.total_alertas) || 0;
      const etiqueta = total + " alertas abiertas";
      if (total > 0) {
        pintarBadge(repContador, total, etiqueta);
        badges("reputacion").forEach(function (nodo) { pintarBadge(nodo, total, etiqueta); });
      }
    }).catch(() => {});
  }

  // Envios que requieren atencion: mismo trato que el contador de reputacion.
  if (enviosContador) {
    leer("/api/envios/contador").then(datos => {
      const total = Number(datos.atencion) || 0;
      const etiqueta = "Envíos que requieren atención: " + total;
      if (total > 0) {
        pintarBadge(enviosContador, total, etiqueta);
        badges("envios").forEach(function (nodo) { pintarBadge(nodo, total, etiqueta); });
      }
    }).catch(() => {});
  }
});
})();
