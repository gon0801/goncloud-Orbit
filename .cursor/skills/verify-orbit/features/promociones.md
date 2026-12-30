# Promociones (`/promociones`)

Promociones muestra las invitaciones abiertas de Mercado Libre, Amazon MX y Amazon US, lo
que corre ahora y lo que costaría cada descuento, con un simulador que recalcula sin
guardar nada. En Mercado Libre suma los botones de escritura de P6: «Aplicar» una
invitación y «Salir» de una promoción; en Amazon (P7) suma el formulario de precio
rebajado con sus fechas y el botón «Salir», que quita también lo puesto en Seller Central.
El simulador pide su cuenta por `GET`.

## Sub-features

- `promociones-nav` abre `/promociones` desde la subnavegación de Oportunidades (la
  séptima opción, después de Inertes) y marca `aria-current="page"` en el enlace exacto.
  En móvil la sección activa es la pestaña Oportunidades.
- `promociones-aviso` `p#promos-aviso-lectura` arriba de todo cuando la última lectura
  `ok` de `promos_<plataforma>` tiene más de 36 h o no existe. Dice cuántas horas pasaron.
- `promociones-intro` `section.promos-intro`: explica que la cuenta no incluye el gasto en
  anuncios ni las devoluciones. Si hay una promoción compartida, agrega
  `p#promos-supuesto`: el reembolso se cuenta como si pagara comisión e impuestos como el
  precio (supuesto conservador hasta el primer pedido compartido real).
- `promociones-selector` `div.selector-plataforma-layout` con el parcial
  `_selector_plataforma.html`: Mercado Libre, Amazon MX y Amazon US. Cada enlace es
  `/promociones?plataforma=<canal>` y la plataforma activa lleva `.seleccionada` y
  `aria-current="page"`. Un valor ajeno da 422.
- `promociones-invitaciones` `section[aria-label="Invitaciones abiertas"]`: una
  `article.promo-grupo[data-promocion][data-estado="candidata"][data-ofertas]` por
  promoción, con nombre, quién paga («Tú pagas todo el descuento» o «Mercado Libre pone el
  N %»), la fecha límite en hora de México y el conteo de productos. Solo entran tipos con
  `es_invitacion` y ofertas `candidata`; `PRICE_DISCOUNT` no es una invitación.
- `promociones-producto` dentro de cada grupo: nombre y SKU, precio hoy, y una cuenta por
  precio («Al precio que sugiere …» y «Con el descuento mínimo que acepta …») con el
  veredicto («Te cuesta poco», «Te cuesta mucho», «Pierdes dinero», «Sin datos»), el
  motivo cuando falta un dato, la ganancia por pieza hoy y con la promoción, y la venta
  extra necesaria. La caja del descuento mínimo usa `max_discounted_price` (el 5 % del
  diseño), no `min_discounted_price` (el descuento más profundo, 60–80 %).
- `promociones-corriendo` `section[aria-label="Corriendo ahora"]`: ofertas `activa` y
  `pendiente` (una aceptada de Mercado Libre que aún no empieza también corre), incluido el
  descuento propio y el precio rebajado de Amazon, con su fecha de fin y la misma cuenta.
- `promociones-simulador` `form#promos-simulador`: `select#sim-producto` (productos con
  cuenta de hoy), `input#sim-descuento` (1 a 99 %) y, solo en Amazon,
  `input#sim-cargo` (cargo por canje del cupón, que David captura hasta que exista uno
  real). El botón `Calcular` y los cambios de los campos llaman a
  `GET /api/promos/simulador`; el resultado se pinta en `#sim-resultado`. No guarda nada;
  el evaluador del backend es el mismo de la pantalla. Los montos salen con `$` y el
  formato propio de la pantalla (`$1,070.10`); un monto nulo se pinta `—` sin el signo
  (nunca `$—`). Si la plataforma tiene más de 200 cuentas frescas, `p#promos-lista-limitada`
  dice «Mostrando 200 de N productos con cuenta de hoy.» y el selector conserva el tope.
- `promociones-pie` `footer.promos-pie`: «Leído hace X horas» y la última lectura, tomados
  de `ingest_run`.
- `promociones-escritura` `section.promos-escritura[data-modo-escritura]` solo en Mercado
  Libre: pide el token de escritura (`input#promos-token`, viaja en `x-orbit-token`) y
  muestra el modo efectivo de `promos_escritura.meli` (la ausencia es `off`).
  - Solo `DEAL` pinta botones (PROMOCIONES 02 A2). Los demás tipos muestran
    `p.promo-no-aplicable` con «este tipo de promoción todavía no se puede aplicar desde
    Orbit; hazlo desde el panel de Mercado Libre» y no tienen formulario.
  - Cada `form.promo-aplicar` lleva `data-precio-referencia` y `data-tope-pct`; mientras se
    escribe el precio, `[data-tope-precio]` muestra «X % de descuento sobre $referencia» y el
    tope de 30 %. Sin referencia el texto es «sin precio de referencia reciente: no se puede
    aplicar desde aquí» y el botón queda `disabled` (A1).
  - En `off`, cada `button[data-accion-aplicar]` sale `disabled` con
    `aria-describedby="promos-modo-apagado"` y el motivo «Modo apagado»; el botón
    `button[data-accion-salir]` sigue habilitado. En `live`, «Aplicar» se habilita con un
    `input[name="precio"]` cuyo `min`/`max` es el rango de la invitación y cuyo valor cae
    dentro del tope.
  - «Aplicar» manda `POST /api/promos/meli/aplicar` y «Salir»
    `POST /api/promos/meli/salir`; el cuerpo NO lleva `tipo` (el servidor lo resuelve de la
    observación). El resultado se pinta en `#promos-write-resultado` con el estado en español
    (`Orbit.etiqueta`, dominio `estado_accion_promo`); ningún código interno se muestra.
  - Un solo envío por vez (`Orbit.enviarUnaVez`): mientras viaja y tras un éxito los botones
    de ESA oferta quedan bloqueados aunque se edite el precio; fallo o rechazo los libera.
  - Si el servidor no puede leer la llave de la plataforma, las cuatro rutas responden 503
    «No se pudo leer la llave de la plataforma; no se envió nada» y no dejan fila en
    `promo_accion`.
  - Una invitación con un `aceptar` en `aceptada` o `enviada_sin_acuse` sin un `salir`
    posterior efectivo muestra «Aplicada, esperando confirmación.» y el botón «Salir» en
    lugar de «Aplicar» (A9). Si el último «Salir» quedó `enviada_sin_acuse`, sigue
    mostrando «Salir» para reintentarlo (A4); solo una `salir` sellada `aceptada` (que ya
    superó el `aceptar`) devuelve la invitación a «Aplicar».
- `promociones-escritura-amazon` `section.promos-escritura[data-modo-escritura]` solo en
  Amazon MX y US (P7): el mismo `input#promos-token` (`x-orbit-token`) y el formulario
  `form#promos-amazon-form` con `select#promos-amazon-producto` (la misma cuenta del
  simulador), `input[name="precio_rebajado"]`, `input[name="inicio"]`,
  `input[name="fin"]` y dos botones.
  - En `off`, `button[data-accion-aplicar]` sale `disabled` con
    `aria-describedby="promos-modo-apagado"` y «Modo apagado»; `button[data-accion-salir]`
    sigue habilitado. En `live`, «Aplicar» se habilita, sujeto al tope de 30 %.
  - Cada `option` del producto lleva `data-precio-referencia`; `#promos-amazon-tope` muestra
    el descuento y el tope mientras se escribe, y sin referencia dice «sin precio de
    referencia reciente: no se puede aplicar desde aquí» y deshabilita «Aplicar» (A1).
  - «Aplicar» manda `POST /api/promos/<plataforma>/precio-rebajado`; «Salir»
    `POST /api/promos/<plataforma>/precio-rebajado/salir`. `p#promos-salir-aviso` avisa que
    Salir quita también lo puesto en Seller Central.
  - El candado de envío de Amazon es por SKU: enviar uno no bloquea «Aplicar» ni «Salir» de
    los demás, y cambiar de producto recalcula los botones.
  - «Corriendo ahora» pinta «Salir» en Amazon SOLO en las filas con
    `fuente == "amazon_listings"` (precio rebajado), hacia
    `.../precio-rebajado/salir`; las filas de `amazon_promociones` (`COUPON`,
    `PERCENTAGE_OFF`) dicen «Cancélala desde Seller Central.» y no tienen botón (A8).
- `promociones-css-js` el diseño vive en `static/css/promociones.css` y el simulador en
  `static/js/promociones.js` (cargado con `asset_version`). La CSP `default-src 'self'`
  prohíbe el JS en línea: el único `<script>` sin `src` es el JSON inerte
  `#datos-promociones`.
- `promociones-api` `GET /api/promos?plataforma=meli` devuelve el mismo modelo que la
  pantalla; `GET /api/promos/simulador?plataforma=&listing_id=&descuento_pct=&cargo=`
  recalcula. El dinero viaja como cadena decimal, nunca como `float`.

## How to get to it (user POV)

- Elegir `Oportunidades` en el sidebar (o la pestaña Oportunidades en móvil) y después
  `Promociones` en `nav.subnavegacion`.
- Elegir la plataforma en el rail (escritorio) o en el disparador con hoja inferior (móvil).
- En el simulador, elegir un producto, mover el descuento y pulsar `Calcular`; en Amazon,
  capturar también el cargo por canje.

## Driving it with curl

Preconditions:

- `orbit-verify doctor` en verde. La semilla siembra dos publicaciones de MeLi y una de
  Amazon con cuenta S4 disponible, una invitación DEAL de dos productos, un relámpago
  `pendiente`, un descuento propio y la corrida `promos_meli` de hace 2 h.
- Sin la semilla, `/promociones` responde 200 con los estados vacíos y el aviso de que no
  hay lectura.

- **Abrir Promociones.** `curl -sS "$BASE/promociones"` → 200, `data-pantalla="promociones"`,
  `article.promo-grupo[data-promocion="P-VERIFY-DEAL"]` con `data-ofertas="2"`, los textos
  «Te cuesta mucho» y «Te cuesta poco», y «Corriendo ahora» con «Aceptada, por empezar».
- **Botones en modo apagado.** La misma respuesta trae `data-modo-escritura="off"`, el
  motivo «Modo apagado», un `button[data-accion-aplicar]` con `disabled` y un
  `button[data-accion-salir]` sin `disabled` en la promoción que corre.
- **Formulario de Amazon.** `curl -sS "$BASE/promociones?plataforma=amazon_mx"` → 200 con
  `#promos-amazon-form`, los campos `precio_rebajado`, `inicio` y `fin`, «Aplicar»
  deshabilitado con el motivo «Modo apagado», «Salir» habilitado y el aviso de Seller
  Central.
- **Elegir plataforma.** `curl -sS "$BASE/promociones?plataforma=amazon_mx"` → 200 con el
  campo del cargo del cupón (`#sim-cargo`) y «Hoy no hay invitaciones abiertas en Amazon MX».
  `?plataforma=ebay` → 422.
- **Lado JSON.** `curl -sS "$BASE/api/promos?plataforma=meli"` lista el mismo grupo y el
  mismo número de ofertas que la página.
- **Simulador.** `curl -sS "$BASE/api/promos/simulador?plataforma=meli&listing_id=<id>&descuento_pct=10"`
  y con `30`: el veredicto y la venta extra cambian, y el conteo de `promo_observacion` no.
  En el navegador (`drive-promociones`), elegir el producto pinta `#sim-resultado` con `$`
  (por ejemplo `$1,070.10`) y sin `$—`; si la semilla supera 200 cuentas, se exige el aviso
  `#promos-lista-limitada` «Mostrando 200 de N productos con cuenta de hoy.».
- **Producto de otra plataforma.** `curl -sS -o /dev/null -w '%{http_code}'
  "$BASE/api/promos/simulador?plataforma=amazon_us&listing_id=<id de MeLi>&descuento_pct=10"`
  → `422` (el simulador exige que el producto y su moneda sean de la plataforma pedida).
- **Proof.** Guarda HTML, JSON y capturas (1440 y 390 px) en `evidence/<run_id>/promociones/`.

## Gotchas

- La pantalla no aplica en `off`: el botón «Aplicar» sale deshabilitado con su motivo y
  «Salir» sigue habilitado (la reversa de la Regla 7). Sin token, el JS no manda nada.
- «Invitaciones abiertas» solo muestra tipos con `es_invitacion`; el descuento propio vive
  en el simulador y en «Corriendo ahora» cuando está activo.
- Una cuenta de más de 48 h da «Sin datos» con el motivo; no se inventa una ganancia.
- Con «Pierdes dinero» no hay venta extra que iguale la ganancia: la tarjeta dice «Con la
  promoción pierdes dinero en cada pieza» en lugar de «Necesitas vender …».
- En Mercado Libre, un precio promocional debajo de $299 da «Sin datos»: cambian el cargo
  fijo y el envío, hay que recotizar.
- El simulador de Amazon usa el cupón cuando el cargo capturado es mayor que cero y el
  precio rebajado cuando es cero o vacío.
- `/promociones` es la ficha de escritura de P6 para Mercado Libre y de P7 para el precio
  rebajado de Amazon. «Salir» de Amazon quita todas las ventanas del producto, también las
  de Seller Central; en «Corriendo ahora» solo aparece en las filas `amazon_listings`.
- Mercado Libre solo aplica y sale de `DEAL`; los demás tipos remiten al panel. El tope es
  30 % sobre la referencia y lo manda el servidor, no el navegador.
