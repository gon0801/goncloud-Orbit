/* Módulo "Personalizar placa": interruptor, campos, vista previa en vivo y cargo. */
(function () {
  'use strict';
  var root = document.querySelector('[data-placa]');
  var cfgEl = document.querySelector('[data-placa-config]');
  var form = root && root.closest('form');
  if (!root || !cfgEl || !form) return;
  var cfg = JSON.parse(cfgEl.textContent);
  var $ = function (s) { return root.querySelector(s); };
  var toggle = $('[data-placa-toggle]'), body = $('[data-placa-body]');
  var inputs = Array.prototype.slice.call(root.querySelectorAll('[data-placa-input]'));
  var fontSel = $('[data-placa-font]'), img = $('[data-placa-img]');
  var world = $('[data-placa-world]'), stage = $('[data-placa-stage]');
  var plate = $('[data-placa-plate]'), textEl = $('[data-placa-text]');
  var noticeEl = $('[data-placa-notice]'), countEl = $('[data-placa-count]'), countN = $('[data-placa-count-n]');
  var zoomBtn = $('[data-placa-zoom]'), live = $('[data-placa-live]');
  var marcoProp = $('[data-placa-marco-prop]'), idProp = $('[data-placa-id]');
  var linea = root.getAttribute('data-linea');
  var zoomed = false, fontsLoaded = false, eligible = true, frameEl = null;

  root.hidden = false;

  function marcoNum() { var r = root.querySelector('[data-placa-marco]:checked'); return r && r.value === 'Marco 2' ? 2 : 1; }
  var colorDef = root.getAttribute('data-color') || '';
  /* Color: de la variante seleccionada (opción Color) o, si la ficha no la tiene, del producto. */
  function colorNow() {
    var g = Array.prototype.filter.call(form.querySelectorAll('.vgroup'), function (x) {
      var l = x.querySelector('.vlabel'); return l && /^\s*color/i.test(l.textContent);
    })[0];
    var chip = g && g.querySelector('.vchip-on');
    var v = chip ? (chip.getAttribute('data-value') || chip.textContent).trim().toLowerCase() : '';
    return v || colorDef;
  }
  var warned = {};
  function entry() {
    var m = marcoNum(), c = colorNow(), M = cfg.map;
    var want = linea + '-' + c + '-' + m, real = '';
    if (M[want]) real = want;
    else {
      /* sin render exacto: el primero del mismo modelo y marco; nunca otro marco */
      for (var k in M) if (k.indexOf(linea + '-') === 0 && k.slice(-2) === '-' + m) { real = k; break; }
      if (real) {
        var w = want + '>' + real;
        if (!warned[w]) { warned[w] = 1; console.warn('[placa] sin render "' + want + '"; fallback a "' + real + '"'); }
      } else {
        if (!warned[want]) { warned[want] = 1; console.error('[placa] sin render para "' + want + '" ni otro color del mismo modelo y marco'); }
        delete root.dataset.placaRender;
        return;
      }
    }
    root.dataset.placaRender = real;
    return M[real];
  }
  function active() { return eligible && toggle.checked; }

  /* Modelo de arras elegido (opción "Diseño"). */
  function designNow() {
    var g = Array.prototype.filter.call(form.querySelectorAll('.vgroup'), function (x) {
      var l = x.querySelector('.vlabel'); return l && /^\s*dise/i.test(l.textContent);
    })[0];
    var chip = g && g.querySelector('.vchip-on');
    return chip ? (chip.getAttribute('data-value') || chip.textContent).trim() : '';
  }
  /* Vista previa: foto del estuche+metal del producto con el modelo elegido (cfg.fotos) y marco dibujado encima; si falta, render viejo. */
  function view() {
    var f = cfg.fotos, d = designNow(), e = f && d && f[d], fr = cfg.marcos && cfg.marcos[linea + '-' + colorNow() + '-' + marcoNum()];
    var ph = e && (root.getAttribute('data-solo') ? e.solo : e.con);
    if (!(ph && fr)) return null;
    return { photo: ph, alt: e.alt || '', frame: fr };
  }

  /* Repujada no admite placa: se oculta la opción. */
  function checkEligible() {
    var rep = Array.prototype.some.call(form.querySelectorAll('.vchip-on'), function (c) {
      return /repujad/i.test(c.getAttribute('data-value') || c.textContent);
    });
    eligible = !rep;
    root.hidden = !eligible;
    if (!eligible && toggle.checked) { toggle.checked = false; apply(); }
  }
  form.addEventListener('click', function (e) { if (e.target.closest('.vchip')) setTimeout(function () { checkEligible(); if (active()) draw(); }, 0); });

  function loadFonts() {
    if (fontsLoaded) return; fontsLoaded = true;
    var l = document.createElement('link'); l.rel = 'stylesheet'; l.href = cfg.fonts; document.head.appendChild(l);
    if (document.fonts && document.fonts.ready) document.fonts.ready.then(draw);
    l.addEventListener('load', function () { setTimeout(draw, 50); });
  }

  /* Homografía rect(0,0,w,h) -> cuadrilátero, como matrix3d */
  function matrix(w, h, q) {
    var src = [[0, 0], [w, 0], [w, h], [0, h]], A = [], b = [];
    for (var i = 0; i < 4; i++) {
      var x = src[i][0], y = src[i][1], u = q[i][0], v = q[i][1];
      A.push([x, y, 1, 0, 0, 0, -x * u, -y * u]); b.push(u);
      A.push([0, 0, 0, x, y, 1, -x * v, -y * v]); b.push(v);
    }
    for (var c = 0; c < 8; c++) {
      var p = c; for (var r = c + 1; r < 8; r++) if (Math.abs(A[r][c]) > Math.abs(A[p][c])) p = r;
      var t = A[c]; A[c] = A[p]; A[p] = t; t = b[c]; b[c] = b[p]; b[p] = t;
      for (var r2 = 0; r2 < 8; r2++) if (r2 !== c) {
        var f = A[r2][c] / A[c][c];
        for (var k = c; k < 8; k++) A[r2][k] -= f * A[c][k];
        b[r2] -= f * b[c];
      }
    }
    var s = b.map(function (v, i) { return v / A[i][i]; });
    return 'matrix3d(' + [s[0], s[3], 0, s[6], s[1], s[4], 0, s[7], 0, 0, 1, 0, s[2], s[5], 0, 1].join(',') + ')';
  }

  function dist(a, b) { return Math.hypot(a[0] - b[0], a[1] - b[1]); }

  function layout() {
    var v = view(), e, c;
    if (v) {
      c = v.frame.corners; e = { w: 2048, h: 2048, corners: c };
      var base = v.photo + (v.photo.indexOf('?') < 0 ? '?' : '&') + 'width=' + (zoomed ? 2048 : 1400);
      if (img.getAttribute('src') !== base) img.src = base;
      img.alt = '';
      if (!frameEl) {
        frameEl = document.createElement('img'); frameEl.className = 'placa-frame'; frameEl.alt = ''; frameEl.setAttribute('aria-hidden', 'true'); frameEl.decoding = 'async';
        world.insertBefore(frameEl, plate);
      }
      var fu = v.frame.img;
      if (frameEl.getAttribute('src') !== fu) frameEl.src = fu;
      frameEl.style.left = v.frame.x + 'px'; frameEl.style.top = v.frame.y + 'px';
      frameEl.style.width = v.frame.w + 'px'; frameEl.style.height = v.frame.h + 'px'; frameEl.hidden = false;
      root.dataset.placaRender = 'foto:' + designNow() + ':' + linea + '-' + colorNow() + '-' + marcoNum();
    } else {
      e = entry(); if (!e) return; c = e.corners;
      if (frameEl) frameEl.hidden = true;
      if (img.getAttribute('src') !== e.img) img.src = e.img;
    }
    img.width = e.w; img.height = e.h;
    var w = Math.round((dist(c[0], c[1]) + dist(c[3], c[2])) / 2);
    var h = Math.round((dist(c[0], c[3]) + dist(c[1], c[2])) / 2);
    plate.style.width = w + 'px'; plate.style.height = h + 'px';
    plate.style.transform = matrix(w, h, c);
    world.style.width = e.w + 'px'; world.style.height = e.h + 'px';
    var cw = stage.clientWidth || 360, sc, tx, ty, ch;
    if (zoomed) {
      var xs = c.map(function (p) { return p[0]; }), ys = c.map(function (p) { return p[1]; });
      var x0 = Math.min.apply(0, xs), x1 = Math.max.apply(0, xs), y0 = Math.min.apply(0, ys), y1 = Math.max.apply(0, ys);
      var bw = (x1 - x0) * 1.3, bh = (y1 - y0) * 1.3;
      sc = cw / bw; ch = bh * sc;
      tx = -((x0 + x1) / 2 - bw / 2) * sc; ty = -((y0 + y1) / 2 - bh / 2) * sc;
    } else { sc = cw / e.w; ch = e.h * sc; tx = 0; ty = 0; }
    stage.style.height = Math.round(ch) + 'px';
    world.style.transform = 'translate(' + tx + 'px,' + ty + 'px) scale(' + sc + ')';
    return { w: w, h: h };
  }

  function draw() {
    var d = layout(), vals = {}, libreRaw = '';
    if (!d) { textEl.innerHTML = ''; if (noticeEl) noticeEl.hidden = true; return; }
    inputs.forEach(function (i) { if (i.getAttribute('data-placa-input') === 'libre') libreRaw = i.value.replace(/^\s+|\s+$/g, ''); });
    if (countN) { var ln = inputs.filter(function (i) { return i.getAttribute('data-placa-input') === 'libre'; })[0].value.length; countN.textContent = ln; countEl.classList.toggle('is-near', ln >= 450); }
    inputs.forEach(function (i) { vals[i.getAttribute('data-placa-input')] = i.value.trim(); });
    var any = vals.nombres || vals.fecha || vals.libre;
    var lines = any ? [['nombres', 1], ['fecha', .5], ['libre', .42]] : [['nombres', 1], ['fecha', .5], ['libre', .42]];
    var sample = { nombres: 'Tus nombres', fecha: 'Tu fecha', libre: '' };
    textEl.innerHTML = '';
    textEl.style.opacity = any ? '1' : '.4';
    lines.forEach(function (l) {
      var t = any ? (l[0] === 'libre' ? libreRaw : vals[l[0]]) : sample[l[0]];
      if (!t) return;
      var s = document.createElement('div'); s.className = 'placa-line'; s.setAttribute('data-r', l[1]); s.textContent = t;
      textEl.appendChild(s);
    });
    var opt = fontSel.options[fontSel.selectedIndex];
    textEl.style.fontFamily = opt.getAttribute('data-css');
    textEl.classList.toggle('placa-caps', opt.value.indexOf('Romana') === 0);
    var kids = Array.prototype.slice.call(textEl.children);
    textEl.style.width = d.w + 'px'; textEl.style.maxHeight = d.h + 'px';
    function fits() { return textEl.scrollHeight <= d.h + 1 && kids.every(function (k) { return k.scrollWidth <= d.w + 1; }); }
    function fit(wrap, min) {
      textEl.classList.toggle('placa-wrap', wrap);
      var F = d.h * .34;
      for (var n = 0; n < 60; n++) {
        kids.forEach(function (k) { k.style.fontSize = (F * k.getAttribute('data-r')) + 'px'; });
        if (fits()) return true;
        F *= .94; if (F < min) break;
      }
      return false;
    }
    /* Primero cada línea en una sola fila; si queda diminuta, se permite partir la línea. */
    var MIN = d.h * .075;
    var ok = fit(false, d.h * .1) || fit(true, MIN);
    if (!ok) {
      textEl.classList.add('placa-wrap');
      kids.forEach(function (k) { k.style.fontSize = (MIN * k.getAttribute('data-r')) + 'px'; });
    }
    if (noticeEl) noticeEl.hidden = ok || !any;
  }

  function apply() {
    var on = active();
    body.hidden = !toggle.checked;
    inputs.concat([fontSel, marcoProp, idProp]).forEach(function (el) { el.disabled = !on; });
    if (on) { loadFonts(); if (!idProp.value) idProp.value = Math.random().toString(36).slice(2, 10); draw(); }
    if (live) live.textContent = toggle.checked ? 'Personalización de placa activada.' : 'Personalización de placa desactivada.';
  }

  toggle.addEventListener('change', apply);
  inputs.forEach(function (i) { i.addEventListener('input', function () { i.removeAttribute('aria-invalid'); draw(); }); });
  fontSel.addEventListener('change', draw);
  root.querySelectorAll('[data-placa-marco]').forEach(function (r) {
    r.addEventListener('change', function () { marcoProp.value = r.value; draw(); });
  });
  zoomBtn.addEventListener('click', function () {
    zoomed = !zoomed; zoomBtn.setAttribute('aria-pressed', zoomed ? 'true' : 'false');
    zoomBtn.textContent = zoomed ? 'Ver estuche completo' : 'Acercar placa'; draw();
  });
  window.addEventListener('resize', function () { if (active()) draw(); });
  checkEligible();

  /* API para theme.js: agrega estuche + cargo en una sola llamada */
  window.__placa = {
    active: function (f) { return f === form && active(); },
    add: function (f, fd) {
      var props = {}, qty = parseInt(fd.get('quantity'), 10) || 1;
      fd.forEach(function (v, k) { var m = k.match(/^properties\[(.*)\]$/); if (m && v !== '') props[m[1]] = v; });
      var ref = props['_placa'];
      var payload = { items: [
        { id: cfg.addonVariantId, quantity: qty, properties: { '_placa': ref } },
        { id: parseInt(fd.get('id'), 10), quantity: qty, properties: props }
      ] };
      return fetch('/cart/add.js', { method: 'POST', headers: { 'Content-Type': 'application/json', 'Accept': 'application/json' }, body: JSON.stringify(payload) })
        .then(function (r) { if (r.ok) idProp.value = Math.random().toString(36).slice(2, 10); return r; });
    }
  };
})();
