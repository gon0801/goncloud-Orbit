/* ============================================================
   Velá — Theme JS
   Vanilla, sin framework. Implementa:
   - Variant picker (chips)
   - Quantity buttons
   - Accordion (significado)
   - Cart drawer (open/close, fetch cart, render, remove line)
   - Sticky mobile (CSS-only; aquí solo cableamos el botón add)
   - Toast
   - Sort menu (collection)
   ============================================================ */

(function () {
  'use strict';

  const $  = (sel, root) => (root || document).querySelector(sel);
  const $$ = (sel, root) => Array.from((root || document).querySelectorAll(sel));

  document.addEventListener('DOMContentLoaded', init);

  function init() {
    $$('[data-product-form]').forEach(initProductForm);
    initAccordion();
    initCartDrawer();
    initMobileMenu();
    initSortMenu();
    initCollectionFilters();
    initGalleryScroll();
  }

  // ── Currency formatting ────────────────────────────────────
  function shopCurrency() {
    return (window.Shopify && window.Shopify.currency && window.Shopify.currency.active) || 'MXN';
  }

  function formatMoneyCents(cents) {
    const currency = shopCurrency();
    const locale = currency === 'USD' ? 'en-US' : 'es-MX';
    const value = (cents || 0) / 100;
    const hasDecimals = (cents || 0) % 100 !== 0;
    return new Intl.NumberFormat(locale, {
      style: 'currency',
      currency,
      minimumFractionDigits: hasDecimals ? 2 : 0,
      maximumFractionDigits: hasDecimals ? 2 : 0,
    }).format(value);
  }

  function formatMoneyWithCurrency(cents) {
    const amount = ((cents || 0) / 100).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    return '$' + amount + ' ' + shopCurrency();
  }

  // ── Variant picker ─────────────────────────────────────────
  // Un valor solo se deshabilita si está agotado en TODAS sus combinaciones; elegir dos valores que no forman
  // una variante disponible lo explica y bloquea la compra, sin cambiar en silencio a otra variante.
  function optionValueAvailable(variants, optionIndex, value) {
    return variants.some(variant => variant.available && variant.options[optionIndex] === value);
  }

  function initProductForm(form) {
    const variantsScript = $('[data-product-variants]', form);
    if (!variantsScript) return;

    let variants;
    try { variants = JSON.parse(variantsScript.textContent); } catch (e) { return; }

    const variantIdInput = $('[data-variant-id]', form);
    const submitBtn      = $('[data-submit-btn]', form);
    const buyNowBtn      = $('[data-buy-now]', form);
    const statusEl       = $('[data-variant-status]', form);
    const priceTarget    = $('[data-price-mxn]', form.parentElement) || $('[data-price-mxn]');

    const section   = form.closest('.product') || document;
    const priceUsd  = $('.price-usd', section);
    const sticky    = $('[data-sticky-mobile]');
    const stickyBtn = sticky && $('[data-sticky-add]', sticky);
    const stickyMxn = sticky && $('.stickyM-prices strong', sticky);
    const stickyUsd = sticky && $('.stickyM-prices em', sticky);

    // Tres estados independientes; la barra fija solo se ve si el CTA ya salió por arriba,
    // el pie no está a la vista y la variante está disponible.
    const initial = variants.find(v => String(v.id) === variantIdInput.value);
    let ctaPassed = false;
    let footerVisible = false;
    let variantAvailable = !!(initial && initial.available);

    function syncStickyBuyVisibility() {
      if (!sticky) return;
      sticky.hidden = !ctaPassed || footerVisible || !variantAvailable;
    }

    // Se mide la posición real en cada scroll: un IntersectionObserver no avisa cuando el CTA
    // pasa de «arriba, fuera de pantalla» a «abajo, fuera de pantalla» (al volver al inicio).
    if (sticky) {
      const footer = $('footer');
      const measure = () => {
        ctaPassed = !!submitBtn && submitBtn.getBoundingClientRect().bottom < 0;
        footerVisible = !!footer && footer.getBoundingClientRect().top < window.innerHeight;
        syncStickyBuyVisibility();
      };
      window.addEventListener('scroll', measure, { passive: true });
      window.addEventListener('resize', measure);
      measure();
    }
    if (stickyBtn) stickyBtn.addEventListener('click', () => form.requestSubmit());

    function selectedVariant() {
      const chips = $$('.vchip-on', form);
      if (!chips.length) return variants.find(v => String(v.id) === variantIdInput.value);
      const selected = chips.map(c => c.dataset.value);
      return variants.find(v =>
        v.options.length === selected.length &&
        v.options.every((opt, i) => opt === selected[i])
      );
    }

    // Botones: disponible / Agotado / No disponible (la combinación no existe)
    function renderButtons(match) {
      const ok = !!(match && match.available);
      variantAvailable = ok;
      [submitBtn, buyNowBtn, stickyBtn].forEach(btn => {
        if (!btn) return;
        btn.disabled = !ok;
        btn.textContent = ok ? btn.dataset.labelAdd
          : (submitBtn.dataset[match ? 'labelSold' : 'labelNone']);
      });
      if (statusEl) {
        statusEl.textContent = ok ? ''
          : match ? 'Esta opción está agotada. Elige otro diseño.'
          : 'Esta combinación no está disponible.';
      }
      syncStickyBuyVisibility();
    }

    // Estado de cada valor: deshabilitado solo si ninguna variante disponible lo contiene.
    function syncOptionStates() {
      $$('.vgroup', form).forEach((group, optionIndex) => {
        $$('.vchip', group).forEach(chip => {
          const value = chip.dataset.value;
          const available = optionValueAvailable(variants, optionIndex, value);
          chip.disabled = !available;
          chip.classList.toggle('vchip--sold-out', !available);
          if (available) chip.removeAttribute('aria-label');
          else chip.setAttribute('aria-label', value + ' — agotado');
        });
      });
    }

    function syncUrl(match) {
      const url = new URL(location.href);
      if (match) url.searchParams.set('variant', match.id);
      else url.searchParams.delete('variant');
      history.replaceState(null, '', url);
    }

    function showPhotos(mediaId) {
      const shots = $$('[data-media-group]', section);
      if (!mediaId || !shots.some(el => el.dataset.mediaGroup === String(mediaId))) return;
      shots.forEach(el => {
        const group = el.dataset.mediaGroup;
        el.hidden = group !== '' && group !== String(mediaId);
      });
      const gallery = shots[0].parentElement;
      gallery.scrollLeft = 0;
    }

    $$('.vchip', form).forEach(chip => {
      chip.addEventListener('click', () => {
        if (chip.disabled) return;
        const group = chip.closest('.vgroup');
        $$('.vchip', group).forEach(c => {
          c.classList.remove('vchip-on');
          c.setAttribute('aria-pressed', 'false');
        });
        chip.classList.add('vchip-on');
        chip.setAttribute('aria-pressed', 'true');

        const labelValue = $('[data-vlabel-value]', group);
        if (labelValue) labelValue.textContent = '— ' + chip.dataset.label;

        const match = selectedVariant();
        const priceText = match ? formatMoneyCents(match.price) : submitBtn.dataset.labelNone;

        variantIdInput.value = match ? match.id : '';
        if (priceTarget) priceTarget.textContent = priceText;
        if (stickyMxn) stickyMxn.textContent = priceText;
        [priceUsd, stickyUsd].forEach(el => {
          if (!el) return;
          el.hidden = !match;
          if (match) el.textContent = '≈ ' + formatMoneyWithCurrency(match.price);
        });
        syncUrl(match);
        renderButtons(match);
        if (match) showPhotos(match.media);
      });
    });

    syncOptionStates();
    syncStickyBuyVisibility();

    // Quantity buttons
    const qtyInput = $('[data-qty-input]', form);
    if (qtyInput) {
      const minus = $('[data-qty-minus]', form);
      const plus  = $('[data-qty-plus]', form);
      if (minus) minus.addEventListener('click', () => {
        qtyInput.value = Math.max(1, parseInt(qtyInput.value, 10) - 1);
      });
      if (plus) plus.addEventListener('click', () => {
        qtyInput.value = parseInt(qtyInput.value, 10) + 1;
      });
    }

    // Add to cart (fetch, no redirect)
    form.addEventListener('submit', (e) => {
      e.preventDefault();
      const current = selectedVariant();
      if (!current || !current.available) { renderButtons(current); return; }
      const fd = new FormData(form);
      if (submitBtn) submitBtn.disabled = true;
      if (buyNowBtn) buyNowBtn.disabled = true;

      addToCart(form, fd)
        .then(r => r.json())
        .then(data => {
          if (data.status) {
            showToast(data.description || 'No se pudo agregar');
            return;
          }
          showToast('Añadido al carrito');
          refreshCart({ open: false }).catch(() => {});
        })
        .catch(() => showToast('Error de conexión'))
        .finally(() => renderButtons(selectedVariant()));
    });

    if (buyNowBtn) {
      buyNowBtn.addEventListener('click', (e) => {
        e.preventDefault();
        const current = selectedVariant();
        if (!current || !current.available) { renderButtons(current); return; }
        const fd = new FormData(form);
        if (submitBtn) submitBtn.disabled = true;
        if (buyNowBtn) buyNowBtn.disabled = true;
        addToCart(form, fd)
          .then(r => r.json())
          .then(data => {
            if (data.status) { showToast(data.description || 'No se pudo agregar'); return; }
            window.location.assign('/checkout');
          })
          .catch(() => showToast('Error de conexión'))
          .finally(() => renderButtons(selectedVariant()));
      });
    }
  }

  // ── Accordion (significado) ────────────────────────────────
  function initAccordion() {
    $$('[data-accordion-toggle]').forEach(btn => {
      btn.addEventListener('click', () => {
        const target = document.getElementById(btn.dataset.accordionToggle);
        if (!target) return;
        const open = target.classList.toggle('acc-open');
        btn.setAttribute('aria-expanded', open ? 'true' : 'false');
        const caret = $('[data-acc-caret]', btn);
        if (caret) caret.textContent = open ? '↑' : '›';
      });
    });
  }

  // ── Paneles que se abren y cierran (menú móvil y carrito) ─────
  // Cerrados: `inert` + aria-hidden (sin foco ni lector de pantalla; el CSS también los pone en visibility:hidden).
  // Abiertos: el foco entra al panel, Tab no se sale de él y Escape lo cierra; al cerrar, el foco vuelve al botón que lo abrió.
  const FOCUSABLE = 'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

  function setPanelOpen(panel, open) {
    panel.toggleAttribute('inert', !open);
    panel.setAttribute('aria-hidden', open ? 'false' : 'true');
  }

  function trapTab(panel, e) {
    if (e.key !== 'Tab') return;
    const items = $$(FOCUSABLE, panel).filter(el => el.offsetParent !== null || el === document.activeElement);
    if (!items.length) { e.preventDefault(); return; }
    const first = items[0], last = items[items.length - 1];
    if (e.shiftKey && (document.activeElement === first || !panel.contains(document.activeElement))) { e.preventDefault(); last.focus(); }
    else if (!e.shiftKey && (document.activeElement === last || !panel.contains(document.activeElement))) { e.preventDefault(); first.focus(); }
  }

  // ── Menú móvil ───────────────────────────────────────────
  function initMobileMenu() {
    const getDrawer = () => $('[data-menu-drawer]');
    if (!getDrawer()) return;
    const scrim  = $('[data-menu-scrim]');
    const burger = $('[data-menu-open]');
    let lastTrigger = null;

    function open(trigger) {
      const drawer = getDrawer();
      lastTrigger = trigger || document.activeElement;
      drawer.classList.add('mnav-open');
      setPanelOpen(drawer, true);
      if (scrim) scrim.classList.add('mnav-scrim-on');
      if (burger) burger.setAttribute('aria-expanded', 'true');
      document.documentElement.style.overflow = 'hidden';
      const first = $('[data-menu-close]', drawer);
      if (first) first.focus();
    }
    function close(returnFocus) {
      const drawer = getDrawer();
      drawer.classList.remove('mnav-open');
      setPanelOpen(drawer, false);
      if (scrim) scrim.classList.remove('mnav-scrim-on');
      if (burger) burger.setAttribute('aria-expanded', 'false');
      document.documentElement.style.overflow = '';
      if (returnFocus !== false) {
        const back = (lastTrigger && document.contains(lastTrigger)) ? lastTrigger : burger;
        if (back) back.focus();
      }
    }

    document.addEventListener('click', (e) => {
      const opener = e.target.closest('[data-menu-open]');
      if (opener) { e.preventDefault(); open(opener); return; }
      if (e.target.closest('[data-menu-close]')) { e.preventDefault(); close(); return; }
      if (e.target.closest('.mnav-link')) close(false);
    });

    document.addEventListener('keydown', (e) => {
      const drawer = getDrawer();
      if (!drawer.classList.contains('mnav-open')) return;
      if (e.key === 'Escape') { close(); return; }
      trapTab(drawer, e);
    });
  }

  // ── Carrito lateral ──────────────────────────────────────
  function initCartDrawer() {
    // El panel se vuelve a pintar desde el servidor (refreshCart), así que se busca cada vez.
    const getDrawer = () => $('[data-cart-drawer]');
    if (!getDrawer()) return;
    const scrim = $('[data-cart-scrim]');
    let lastTrigger = null;

    function open(trigger, moveFocus = true) {
      const drawer = getDrawer();
      if (!drawer) return;
      if (trigger !== false) lastTrigger = trigger || document.activeElement;
      drawer.classList.add('cd-open');
      setPanelOpen(drawer, true);
      if (scrim) scrim.classList.add('cd-scrim-on');
      document.documentElement.style.overflow = 'hidden';
      if (moveFocus) {
        const first = $('.cd-x', drawer) || $(FOCUSABLE, drawer);
        if (first) first.focus();
      }
    }
    function close(returnFocus) {
      const drawer = getDrawer();
      if (drawer) { drawer.classList.remove('cd-open'); setPanelOpen(drawer, false); }
      if (scrim) scrim.classList.remove('cd-scrim-on');
      document.documentElement.style.overflow = '';
      if (returnFocus !== false) {
        const back = (lastTrigger && document.contains(lastTrigger)) ? lastTrigger : $('[data-cart-open]');
        if (back) back.focus();
      }
    }

    document.addEventListener('click', (e) => {
      const opener = e.target.closest('[data-cart-open]');
      if (opener) { e.preventDefault(); open(opener); return; }
      const closer = e.target.closest('[data-cart-close]');
      if (closer) { e.preventDefault(); close(); return; }
      const remove = e.target.closest('[data-cart-remove]');
      if (remove) {
        e.preventDefault();
        setLineQuantity(remove.dataset.cartRemove, 0);
        return;
      }
      const step = e.target.closest('[data-cart-qty-step]');
      if (step) {
        e.preventDefault();
        const input = $('[data-cart-qty]', step.parentElement);
        if (input) {
          input.value = Math.max(0, (parseInt(input.value, 10) || 0) + Number(step.dataset.cartQtyStep));
          setLineQuantity(input.dataset.lineKey, Number(input.value), input);
        }
        return;
      }
      if (e.target.closest('[data-cart-retry]')) {
        e.preventDefault();
        Promise.resolve(lastCartAction ? lastCartAction() : refreshCart({ open: false })).catch(() => {});
        return;
      }
      const checkout = e.target.closest('[data-cart-checkout]');
      if (checkout && checkout.getAttribute('aria-disabled') === 'true') e.preventDefault();
    });

    document.addEventListener('change', (e) => {
      const input = e.target.closest('[data-cart-qty]');
      if (input) setLineQuantity(input.dataset.lineKey, Math.max(0, parseInt(input.value, 10) || 0), input);
    });

    document.addEventListener('keydown', (e) => {
      const drawer = getDrawer();
      if (!drawer || !drawer.classList.contains('cd-open')) return;
      if (e.key === 'Escape') { close(); return; }
      trapTab(drawer, e);
    });

    window.__velaCart = { open, close, isOpen: () => { const d = getDrawer(); return !!(d && d.classList.contains('cd-open')); } };
  }

  function addToCart(form, fd) {
    if (window.__placa && window.__placa.active(form)) return window.__placa.add(form, fd);
    return fetch(form.action, {
      method: 'POST',
      body: fd,
      headers: { 'Accept': 'application/javascript', 'X-Requested-With': 'XMLHttpRequest' },
    });
  }

  // ── Actualizaciones del carrito lateral ──────────────────────
  // El DOM actual no se toca hasta que el servidor confirma: si algo falla, se muestra el error,
  // se restauran las cantidades y el pago queda bloqueado hasta un repintado correcto.
  let lastCartAction = null;

  function setCartError(on) {
    const drawer = $('[data-cart-drawer]');
    if (!drawer) return;
    const err = $('[data-cart-error]', drawer);
    if (err) err.hidden = !on;
    $$('[data-cart-checkout]', drawer).forEach(c => c.setAttribute('aria-disabled', on ? 'true' : 'false'));
  }

  // Una línea con placa arrastra su cargo (misma propiedad _placa).
  function setLineQuantity(key, quantity, input) {
    const drawer = $('[data-cart-drawer]');
    const updates = {};
    updates[key] = quantity;
    const main = drawer && $$('[data-line-key]', drawer).find(el => el.dataset.lineKey === key);
    const row = main && main.closest('[data-placa-main]');
    const ref = row && row.getAttribute('data-placa-main');
    if (ref) {
      const addon = $$('[data-placa-addon]', drawer).find(el => el.getAttribute('data-placa-addon') === ref);
      if (addon) updates[addon.getAttribute('data-key')] = quantity;
    }
    const run = () => fetch('/cart/update.js', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'Accept': 'application/json' },
      body: JSON.stringify({ updates }),
    })
      .then(r => { if (!r.ok) throw new Error('update ' + r.status); return r.json(); })
      .then(() => refreshCart({ open: false }))
      .then(() => { lastCartAction = null; })
      .catch(() => {
        if (input) input.value = input.defaultValue;
        lastCartAction = run;
        setCartError(true);
      });
    run();
  }

  // Devuelve una promesa que falla si el servidor no devuelve un carrito pintable.
  function refreshCart(opts) {
    const open = opts && opts.open;
    return fetch('/?section_id=cart-drawer', { headers: { 'X-Requested-With': 'XMLHttpRequest' }})
      .then(r => { if (!r.ok) throw new Error('section ' + r.status); return r.text(); })
      .then(html => {
        const active = document.activeElement;
        const focusKey = active && active.dataset ? active.dataset.lineKey : null;
        const focusId = active && active.id ? active.id : '';
        const selectionStart = active && typeof active.selectionStart === 'number' ? active.selectionStart : null;
        const tmp = document.createElement('div');
        tmp.innerHTML = html;
        const next = tmp.querySelector('[data-cart-drawer]');
        const current = $('[data-cart-drawer]');
        if (!next || !current) throw new Error('section vacía');
        const wasOpen = !!(window.__velaCart && window.__velaCart.isOpen());
        current.replaceWith(next);
        let restored = null;
        if (focusKey) restored = next.querySelector(`[data-line-key="${CSS.escape(focusKey)}"]`);
        if (!restored && focusId) restored = next.querySelector(`#${CSS.escape(focusId)}`);
        updateCartCount();
        if (window.__velaCart) {
          if (open) window.__velaCart.open();
          else if (wasOpen) window.__velaCart.open(false, !restored);
        }
        if (restored) {
          restored.focus({ preventScroll: true });
          if (selectionStart !== null && restored.setSelectionRange) {
            restored.setSelectionRange(selectionStart, selectionStart);
          }
        }
      })
      .catch(err => {
        if (open) window.__velaCart && window.__velaCart.open();
        lastCartAction = () => refreshCart({ open });
        setCartError(true);
        throw err;
      });
  }

  function updateCartCount() {
    fetch('/cart.js', { headers: { 'X-Requested-With': 'XMLHttpRequest' }})
      .then(r => r.json())
      .then(cart => {
        const count = cart.item_count || 0;
        $$('[data-cart-count]').forEach(el => {
          const prev = parseInt((el.textContent || '').replace(/[^\d]/g, ''), 10) || 0;
          if (count > 0) {
            el.textContent = ' · ' + count;
            el.style.display = '';
            if (count !== prev) {
              el.classList.remove('cart-count-bump');
              void el.offsetWidth; // restart animation
              el.classList.add('cart-count-bump');
              setTimeout(() => el.classList.remove('cart-count-bump'), 420);
            }
          } else {
            el.textContent = '';
            el.style.display = 'none';
          }
        });
      })
      .catch(() => {});
  }

  // ── Toast ──────────────────────────────────────────────────
  let toastTimer = null;
  function showToast(message) {
    let toast = $('[data-toast]');
    if (!toast) {
      toast = document.createElement('div');
      toast.className = 'toast';
      toast.setAttribute('data-toast', '');
      toast.setAttribute('role', 'status');
      document.body.appendChild(toast);
    }
    toast.textContent = '— ' + message;
    toast.style.display = 'block';
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { toast.style.display = 'none'; }, 1800);
  }
  window.__velaToast = showToast;

  // ── Sort disclosure (collection) ────────────────────────────
  function initSortMenu() {
    const btn = $('[data-sort-toggle]');
    const menu = $('[data-sort-menu]');
    const caret = btn ? $('.caret', btn) : null;
    if (!btn || !menu) return;

    function setOpen(open) {
      menu.classList.toggle('cl-sort-menu-open', open);
      btn.setAttribute('aria-expanded', open ? 'true' : 'false');
      if (caret) caret.classList.toggle('caret-up', open);
    }

    btn.addEventListener('click', (e) => {
      e.stopPropagation();
      setOpen(btn.getAttribute('aria-expanded') !== 'true');
    });
    document.addEventListener('click', (e) => {
      if (!menu.contains(e.target) && !btn.contains(e.target)) setOpen(false);
    });
    document.addEventListener('keydown', (e) => {
      if (e.key !== 'Escape' || btn.getAttribute('aria-expanded') !== 'true') return;
      e.preventDefault();
      setOpen(false);
      btn.focus();
    });
  }

  // ── Galería con scroll: foco de teclado solo si desborda ───
  function initGalleryScroll() {
    $$('[data-gallery-scroll]').forEach(g => {
      function update() {
        const scrolls = g.scrollWidth > g.clientWidth + 1;
        if (scrolls) {
          g.setAttribute('tabindex', '0');
          g.setAttribute('role', 'region');
          g.setAttribute('aria-label', 'Fotos del producto');
        } else {
          g.removeAttribute('tabindex');
          g.removeAttribute('role');
          g.removeAttribute('aria-label');
        }
      }
      update();
      window.addEventListener('resize', update);
    });
  }

  // ── Filtros de colección ───────────────────────────────────
  // Escritorio: barra lateral que envía al cambiar. Móvil: panel modal con «Aplicar filtros».
  // Los chips, «Limpiar» y los enlaces de orden son enlaces normales (la URL conserva todo).
  function initCollectionFilters() {
    const form = $('[data-filter-form]');
    if (!form) return;
    const panel = $('[data-filter-panel]');
    const openBtn = $('[data-filter-open]');
    const closeBtn = $('[data-filter-close]', panel);
    const status = $('[data-filter-status]');
    const results = $('[data-filter-results]');
    const mq = window.matchMedia('(max-width: 880px)');

    function setBusy() {
      panel.setAttribute('aria-busy', 'true');
      if (results) results.setAttribute('aria-busy', 'true');
      if (status) status.textContent = 'Aplicando filtros…';
      $$('button', form).forEach(b => { b.disabled = true; });
    }
    function clearBusy() {
      panel.removeAttribute('aria-busy');
      if (results) results.removeAttribute('aria-busy');
      if (status) status.textContent = '';
      $$('button', form).forEach(b => { b.disabled = false; });
    }
    function openPanel() {
      panel.classList.add('is-open');
      panel.setAttribute('role', 'dialog');
      panel.setAttribute('aria-modal', 'true');
      if (openBtn) openBtn.setAttribute('aria-expanded', 'true');
      document.documentElement.style.overflow = 'hidden';
      (closeBtn || $(FOCUSABLE, panel)).focus();
    }
    function closePanel(returnFocus) {
      panel.classList.remove('is-open');
      panel.removeAttribute('role');
      panel.removeAttribute('aria-modal');
      if (openBtn) openBtn.setAttribute('aria-expanded', 'false');
      document.documentElement.style.overflow = '';
      if (returnFocus !== false && openBtn) openBtn.focus();
    }

    if (openBtn) openBtn.addEventListener('click', openPanel);
    if (closeBtn) closeBtn.addEventListener('click', () => closePanel());
    document.addEventListener('keydown', (e) => {
      if (!panel.classList.contains('is-open')) return;
      if (e.key === 'Escape') { e.preventDefault(); closePanel(); return; }
      trapTab(panel, e);
    });
    const onMq = () => { if (!mq.matches && panel.classList.contains('is-open')) closePanel(false); };
    if (mq.addEventListener) mq.addEventListener('change', onMq);

    function normalizePriceInputs() {
      let valid = true;
      $$('.cl-price-input', form).forEach(input => {
        const raw = input.value.trim();
        if (!raw) return;
        const amount = Number(raw);
        if (!Number.isFinite(amount) || amount < 0) {
          input.setCustomValidity('Escribe un precio válido en MXN');
          valid = false;
          return;
        }
        input.setCustomValidity('');
        input.value = String(Math.round(amount * 100));
      });
      return valid;
    }

    form.addEventListener('change', () => {
      if (mq.matches) return; // en móvil se aplica con el botón
      if (!normalizePriceInputs()) { form.reportValidity(); return; }
      setBusy();
      form.submit();
    });
    form.addEventListener('submit', (event) => {
      if (!normalizePriceInputs()) {
        event.preventDefault();
        form.reportValidity();
        return;
      }
      setBusy();
    });
    $$('[data-filter-link]').forEach(a => a.addEventListener('click', setBusy));
    window.addEventListener('pageshow', clearBusy); // volver atrás no debe dejar el panel bloqueado
  }
})();
