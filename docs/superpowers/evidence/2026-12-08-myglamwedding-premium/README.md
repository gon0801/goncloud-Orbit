# Evidencia: The Glam Wedding premium (preview, sin publicar)

Tema de trabajo NO publicado: `TGW Premium 2026-12` (id 194219147562). Tema vivo intacto: 194147516714.
Vista previa: https://myglamwedding.com/?preview_theme_id=194219147562
Los archivos del tema que cambian están en `shopify/myglamwedding-theme/` (un commit base y un commit por tarea).

## Resultados medidos (preview, 360 / 390 / 1440 px)

| Comprobación | Base (tema vivo) | Preview |
|---|---|---|
| axe, 7 páginas × 3 anchos | 1 violación (`/collections` sin H1) × 3 anchos | 0 en los 21 casos (`axe-final.json`) |
| Primer producto de `/collections/arras` a 390 px | 1203 px (bajo la primera pantalla) | 517 px |
| `/collections` | H1 ausente, «Product Collections» | H1 «Colecciones», Arras con recuento, Accesorios «Próximamente» |
| Enlaces de portada | los 4 iban a `/collections` | «Ver catálogo» → `/collections/all`, Arras → `/collections/arras`; sin tarjetas Lazos/Cojines |
| Caoba, Centenario | botón habilitado | deshabilitado y «Agotado»; `?variant=<agotada>` explica en el HTML del servidor y bloquea CTA/«Comprar ahora»/barra |
| Barra fija móvil | visible siempre | oculta; aparece al pasar el CTA, se oculta en el pie, al volver arriba o con variante agotada |
| `personalizacion-placa` | formulario de compra | instrucción + «Elegir un estuche»; sin formulario, barra, relacionados ni resultados de búsqueda/catálogo |
| Tamaños (390 px) | menú 10 px, cuerpo 13 px | H1 portada 44, H2 30, cuerpo 16/1.6, menú 13 px sin mayúsculas ni tracking |
| Overflow horizontal | – | ninguno a 360/390/1280/1440 |
| Errores de consola, 404 en recursos | – | 0 / 0; Theme Check: 12 avisos igual que la base, 0 errores |

## Cómo se verificó lo que no se pudo con carrito real

`WebMCP` no existe en este navegador (`navigator.modelContext === undefined`) y el plan prohíbe `/cart.js` y controles de página para crear carritos. No se creó ningún carrito ni pedido. En su lugar:
- Las plantillas de carrito y de cajón se renderizaron fuera de línea con `liquidjs` y datos simulados (`scripts/cart-test.mjs`): MX/MXN con estuche + placa vinculada (1,889 + 100 = 1,989; la placa cuesta $100 MXN por unidad, el $199 es el envío Express), placa huérfana (sin estuche y con vínculo distinto), EE. UU./USD, envío sin configurar (sin «$0») y carrito vacío.
- Ese HTML se inyectó en la página real del preview y se pasó axe a 360/390/1440: 0 violaciones, 0 IDs duplicados, campo de cantidad de 44 px con etiqueta.
- El cajón con errores se probó con la red cortada: aparece «No pudimos actualizar tu carrito», se restauran cantidades y el pago queda bloqueado.
- **Pendiente para David antes de publicar:** una compra real con estuche + placa y el desglose en un carrito vivo.

## Desvíos del plan y decisiones (resueltas con el criterio de la spec)

1. `theme dev` (127.0.0.1:9292) devuelve 401 con el token de la app existente. La prueba va por `?preview_theme_id=` en una sesión propia, validando `Shopify.theme.id` en cada página (todas `true`). Se quita la barra de Shopify antes de axe.
2. El tema real es propio y más pequeño que el supuesto del plan: secciones `home-*`, sin plantilla ni sección de lista de colecciones y sin `main-cart`; se creó `main-list-collections` y `list-collections.json`, y se editaron `templates/cart.liquid` y `search.liquid`.
3. La colección Arras tiene 58 productos (el plan suponía 31): se mantiene paginación de 24 y la placa se omite en el bucle. `/collections/all` tiene 59 (con la placa): el recuento descuenta 1 sin filtros activos. Con filtros activos puede quedar +1 si la placa entra en el conjunto (P2).
4. La placa ya se vincula con la propiedad `_placa` en ambas líneas (`placa.js`); se usa como vínculo y no se añade `_placa_pair_id`.
5. No hay botón de pago acelerado ni `.shopify-payment-button` en el tema; el bloqueo cubre «Ir a pagar» (página y cajón).
6. WhatsApp unificado como «Atención por WhatsApp, lun–sáb 9:00–19:00 (CDMX)»; se retiraron «24/7» y «asistente virtual».
7. H1 de ficha de producto: 32 px móvil / 40 px escritorio (títulos largos); el resto de plantillas 40–48 / 48–64.
8. Filtros: panel lateral en escritorio (envía al cambiar) y panel modal en móvil con «Aplicar filtros». Chips conservan `sort_by`; los enlaces de orden conservan los filtros.
9. Se unificó la promesa de envío en `snippets/shipping-promise.liquid`; se retiraron el «todo México» de la ficha, la fila de entrega por defecto y la celda «Envío» de la franja de confianza, que repetían un texto distinto.
10. LCP/FCP de laboratorio no se reportan: este navegador sin pantalla no entrega pintura fiable. CLS = 0 en base y preview; sin 404 ni recursos duplicados nuevos.

## Correcciones de la revisión (placa, carrito, WhatsApp)

- La personalización de placa genera un código nuevo después de cada agregado correcto (antes, dos estuches seguidos compartían código y solo se cobraba una placa). El carrito bloquea el pago si, por cada código, los cargos de placa no igualan a los estuches. Probado con fixtures: dos estuches con placa (pasa), quitar uno (pasa), mismo código con un solo cargo (bloquea).
- La placa huérfana ahora tiene «quitar» en la página y en el cajón. El quitar de la página usa `CSS.escape` y avisa si falla la llamada.
- Texto de WhatsApp unificado a «Atención por WhatsApp, lun–sáb 9:00–19:00 (CDMX)»; `grep` de «24/7» y «asistente» en todo el tema: 0 resultados.
- **Seguimiento (función de Shopify):** el bloqueo de placa huérfana es solo de pantalla; entrar directo a `/checkout` con una placa huérfana no se bloquea sin una función de Shopify (validación de carrito).
- **Seguimiento:** el recuento de `/collections/all` con filtros activos puede quedar +1 si la placa entra en el conjunto (P2).
- axe en 360/390/1440 con fixtures de página y cajón: 0 violaciones.

## Correcciones posteriores a la revisión de Kimi

- Filtro de precio: la entrada se muestra en MXN y se convierte a centavos al enviar. Fixture de navegador: `1000` terminó como `100000` en `filter.v.price.gte`.
- Galería: `group` y `group_title` se reinician por imagen; las fotos generales vuelven a quedar con grupo vacío.
- Variantes con centavos: el formateo conserva dos decimales cuando hacen falta. Fixture de navegador: `$1,488.54` no se redondea a `$1,489`.
- Drawer: se conserva el foco por `data-line-key` o ID al repintar, sin abrir el panel antes de restaurarlo.
- «Comprar ahora»: agrega y navega a `/checkout`; los dos botones se bloquean durante el envío para evitar dobles altas.
- Recuento de `/collections/all`: descuenta la placa cuando entra en los resultados filtrados.
- Plan y evidencia usan el mismo horario de WhatsApp: `lun–sáb 9:00–19:00 (CDMX)`.

Comprobaciones locales: `node --check` para `theme.js` y `placa.js`, `git diff --check`, JSON válido y `pre-commit` (secretos y conflictos) en los archivos modificados.

**Pendiente de esta pasada:** repetir filtro, galería (52 imágenes visibles de 64), foco y «Comprar ahora» en el preview real. Esta sesión no tiene token ni OAuth de Shopify y el CLI no permite completar login en modo no interactivo. La validación real de placa huérfana en `/checkout` sigue requiriendo una Shopify Function o validación equivalente en servidor; el bloqueo visual del tema no la sustituye.

## Validación de placa en servidor añadida

El módulo `shopify/myglamwedding-validation/` implementa `cart.validations.generate.run` con la misma relación `_placa` del tema. Rechaza placa sin código, placa sin estuche, estuche sin cargo y cantidades distintas por par. No está desplegado ni activo.

Prueba real ejecutada en esta sesión: `npm test` en `shopify/myglamwedding-validation/extensions/placa-validation` terminó con **12/12 pruebas pasando** (8 unitarias + 4 de integración con el runner oficial de Shopify). La configuración de app usada para compilar la integración es temporal y se elimina al finalizar; no hay credenciales en el PR.

Antes de publicar siguen pendientes: app real y elegibilidad de tienda para Functions, activación con `blockOnFailure: true`, y prueba real de placa en `/checkout`. El preview del tema no pudo actualizarse en esta sesión por falta de OAuth.

## Verificación en preview con OAuth autorizado

Tras autorizar Shopify, el preview `194219147562` se actualizó con `shopify theme push --nodelete`; el tema activo `194147516714` sigue intacto y no se publicó nada.

- Filtro de precio: `1000` se envía como `100000` en `filter.v.price.gte`. Confirmado en preview a 390 px.
- Galería: 49 de 64 imágenes visibles, el resultado correcto para esta ficha: 48 generales + la principal de la variante. Antes había solo 4.
- `Shopify.theme.id === 194219147562` en todas las comprobaciones.
- Producto sin violaciones axe después de retirar la barra externa de preview de Shopify.

No se usaron controles de página para crear carritos ni se inició checkout. La prueba real de foco y «Comprar ahora» debe hacerse respetando WebMCP, y la validación de placa en checkout real requiere activar primero la app real de Functions.

## Ajustes visuales pedidos por David

- Variantes de producto solo con texto, sin miniaturas.
- Galería limitada a las 4 fotos de la variante elegida, no a las 64 imágenes de todas las variantes.
- Footer compacto: enlaces con `padding: 4px 0` y `gap: 12px`.
- Portada recupera «Tres piezas, una sola ceremonia.» y las categorías Arras, Lazos y Cojines; las dos últimas muestran `Próximamente`.
- WhatsApp unificado como `Atención 24/7 por WhatsApp`.
- Portada y producto usan `Envío Express: 1–3 días hábiles en México`, sin preparación ni precio de envío. El desglose del carrito conserva el costo real.
- Verificado en preview: 4 imágenes visibles de 64, 0 miniaturas de variante, 3 categorías, sin texto `Preparación` ni `$199` en portada, `24/7` presente y 0 violaciones axe después de retirar la barra externa de Shopify.

El tema activo sigue intacto y el preview `194219147562` no se publicó.

## Restauración del selector visual

Después de la revisión visual de David, se restauraron las miniaturas de las variantes. El selector conserva nombre, disponibilidad y borde de selección. La galería sigue limitada a las 4 fotos de la variante elegida. Verificado en Caoba: 8 miniaturas de opción y 4 fotos visibles en la galería. El tema activo no se publicó.

## Réplica del selector del tema activo

David aclaró que la referencia era el diseño activo, no las miniaturas. Se eliminaron las sobrescrituras de tarjetas grandes y se restauró el chip original: texto serif de 12 px, padding 10×14, borde lino y selección salvia. Las opciones agotadas conservan `disabled` y su nombre accesible, sin repetir «Agotado» en cada chip. La galería sigue mostrando solo las 4 fotos de la variante elegida.

## Tipografía del tema activo restaurada

Se retiraron las sobrescrituras de escala y estilo posteriores. La familia sigue siendo Cormorant Garamond + DM Sans, pero ahora también coinciden tamaño, peso, mayúsculas y tracking del tema activo: botones 9 px uppercase, logo 30 px, H2 28 px, producto 28 px móvil/36 px escritorio, cuerpo 17 px, retícula 18 px y enlaces de footer 12 px. Las etiquetas pequeñas recuperan sus 9 px y tracking original.
