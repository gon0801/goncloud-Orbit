# The Glam Wedding — especificación de diseño premium y compra

## Resultado buscado

Elevar `myglamwedding.com` a una experiencia premium completa sin borrar su identidad actual. La portada conserva su carácter editorial, católico y mexicano; catálogo, producto y carrito adquieren la misma calidad visual y una jerarquía de compra más clara.

Este documento cubre diseño y comportamiento. La ejecución se divide en correcciones de recorrido, sistema visual, plantillas de comercio y verificación. No se modifica el tema publicado ni se cambian productos, inventario, precios, pagos, envíos reales o políticas comerciales.

## Evaluación confirmada

La portada ya tiene una base visual cuidada: fotografía propia, serif editorial, paleta sobria y una composición asimétrica reconocible. No se considera todavía una experiencia premium completa porque:

- La página intermedia `/collections` conserva una salida genérica en inglés y sin el sistema visual del resto.
- La portada dirige Arras (y, cuando existan, Lazos y Cojines) a esa página intermedia; Accesorios de Boda tiene 0 productos.
- El catálogo móvil presenta demasiada interfaz antes del primer producto y títulos largos que compiten con las fotografías.
- En producto, todas las opciones se renderizan como botones habilitados aunque algunas variantes estén agotadas. En la ficha Caoba revisada, Shopify reporta 2 opciones disponibles de 8.
- La barra fija móvil de compra es intencional y útil; no es un botón roto duplicado. Debe dejar de competir con el CTA principal cuando este ya está visible.
- La personalización de placa, etiquetada `addon-placa`, puede comprarse sola aunque su descripción dice que se agrega desde otro producto.
- La promesa de entrega mezcla transporte de 1–3 días con preparación de 1–2 días sin explicar siempre la diferencia.
- El pie repite los mismos cuatro enlaces en tres columnas.
- El carrito tiene un campo de cantidad sin nombre accesible y no aprovecha el costo de envío ya conocido.

Corrección a la auditoría inicial: el pequeño botón `AGREGAR` visto en la captura completa de producto pertenece a `.stickyM`, una barra `position: fixed` de 65 px en móvil. No se elimina por considerarlo un duplicado; se mejora su momento de aparición.

## Referencias y límites de la investigación

Se revisaron imágenes reales devueltas por Mobbin. Las búsquedas de Cartier, Tiffany y Mejuri no devolvieron esas marcas; no se usan como referencias ni se describen de memoria.

Referencias aprovechables:

- [ZARA — producto](https://mobbin.com/screens/7b9b6878-e8e8-45a2-83d1-a48a7cf63240?utm_source=other&utm_medium=ai-assistant&utm_source_platform=mcp): fotografía dominante y ausencia de decoración innecesaria.
- [H&M — producto](https://mobbin.com/screens/04a043d7-321e-4e84-af8a-3498f0222d11?utm_source=other&utm_medium=ai-assistant&utm_source_platform=mcp): selección visual de variantes.
- [H&M — filtros](https://mobbin.com/screens/ee2c9387-72a4-4eff-a7e5-b697631fd1f8?utm_source=other&utm_medium=ai-assistant&utm_source_platform=mcp): panel de filtros con recuento y acción final explícita.
- [lululemon — producto](https://mobbin.com/screens/2b3678db-33e7-4ce4-8bad-d194206c337e?utm_source=other&utm_medium=ai-assistant&utm_source_platform=mcp): entrega y compra dentro de una misma zona de decisión.
- [Urban Outfitters — colección](https://mobbin.com/screens/0a35c71e-de65-4963-b8d7-7b84d8aa6bd0?utm_source=other&utm_medium=ai-assistant&utm_source_platform=mcp): filtros compactos y estado de filtros visible.
- [Urban Outfitters — producto](https://mobbin.com/screens/c9875f34-1f13-434b-890f-071679af53dc?utm_source=other&utm_medium=ai-assistant&utm_source_platform=mcp): inventario, envío y CTA próximos.
- [Etsy — colección](https://mobbin.com/screens/eb6cef55-447c-4d6b-9893-cf5e5921772e?utm_source=other&utm_medium=ai-assistant&utm_source_platform=mcp): fotografías como protagonistas de una retícula densa.
- [Square — configuración](https://mobbin.com/screens/e0191088-c2d8-407f-8a72-2b9a6c472c15?utm_source=other&utm_medium=ai-assistant&utm_source_platform=mcp): extras con precio explícito; se toma solo el patrón de configuración, no su estética ni su dominio.

Estas referencias guían estructura e interacción. No se copia identidad visual, composición literal, textos o componentes completos.

## Dirección de diseño: “marco ceremonial”

La idea distintiva ya existe en la portada: una pieza principal enmarcada por una segunda imagen y líneas finas, como un objeto ceremonial presentado con cuidado. Se extiende ese lenguaje con restricción:

- La fotografía es el elemento memorable; la interfaz permanece quieta.
- El verde salvia identifica acciones, no adornos.
- Las líneas finas separan decisiones y contenido, no rodean cada bloque.
- El detalle religioso se comunica con producto, significado y fotografía; no con iconografía ornamental añadida.
- No se introducen dorados digitales, degradados, sombras suaves generalizadas, esquinas redondeadas ni animaciones de entrada.
- Se reduce el uso de versalitas y tracking. Las etiquetas auxiliares pasan a sentence case cuando no aportan jerarquía.

Autocrítica de la dirección: crema + serif + palabra en cursiva + etiquetas en mayúsculas puede convertirse en una plantilla genérica de lujo. Por eso se conservan los recursos ya propios de la marca, pero se eliminan etiquetas redundantes y se evita aplicar ese tratamiento a cada sección. El sistema se distingue por el encuadre fotográfico y el contexto ceremonial, no por acumular códigos visuales de lujo.

## Tokens verificados y escala

No se sustituyen las familias tipográficas ni la paleta actual.

### Color

- Blanco: `#FFFFFF`, fondo principal.
- Marfil: `#F7F4F0`, bandas editoriales y resumen secundario.
- Lino: `#E8E2D9`, separadores y estados inactivos.
- Tinta: `#1C1C1C`, texto y acciones principales.
- Salvia profundo: `#527773` (4.95:1 sobre blanco), texto, enlaces, foco y acentos.
- Salvia de acción: `#537E79` (4.54:1 con texto blanco), solo como relleno de botón; hover `#46706B` (5.54:1). Los dos valores existen en el tema por usos distintos (texto frente a relleno de botón). La Tarea 0 confirma el nombre real de cada variable y su uso; si el tema no usa `#537E79` en ningún botón, se unifica todo en `#527773` y se elimina el segundo valor.
- Gris: `#626262`, texto secundario y estados inactivos. Contraste calculado (WCAG): 4.74:1 sobre Lino, 5.56:1 sobre Marfil y 6.10:1 sobre Blanco. `#6B6B6B` queda descartado: sobre Lino da 4.14:1 y no llega a 4.5:1.
- Error: se usa el color de error existente del tema; si no existe, `#A43B35` como token nuevo único.

### Tipografía

- Display y titulares: `Cormorant Garamond`, con fallback Georgia/serif.
- Interfaz y cuerpo: `DM Sans`, con fallback system-ui/sans-serif.
- Titular de portada: 44 px en móvil; escritorio: se conserva la escala actual si no reduce legibilidad.
- Título de producto (H1): 28 px móvil, 36 px escritorio. Otras plantillas conservan su escala original.
- Subtítulos (H2): 28–36 px.
- Cuerpo: 17 px, con el interlineado original del tema.
- Texto de producto en retícula: 18 px con el peso original.
- Botones: 9 px en mayúsculas, tracking del tema activo, peso 500.
- Metadatos y etiquetas: 9 px en mayúsculas con tracking original.
- Precios y comparaciones: cifras tabulares (`font-variant-numeric: tabular-nums`).
- Versalitas y `letter-spacing` se conservan del tema activo; no se aumentan artificialmente.
- La Tarea 1 implementa esta escala y la verifica con `getComputedStyle` en el preview.

### Layout e interacción

- Contenedor máximo: 1280 px, verificado en `--maxw`.
- Controles principales: mínimo 44 × 44 px; 48 px de alto solo para el CTA de compra (`.cta-buy`). Los demás botones y controles usan 44 px.
- Móvil objetivo obligatorio: 390 × 844; también se verifica 360 × 800.
- Escritorio objetivo obligatorio: 1440 × 1000; también se verifica 1280 × 800.
- Espacio inferior en barras fijas: `env(safe-area-inset-bottom)`.
- Foco visible con contraste y sin depender solo del color.
- Sin desplazamiento horizontal a 360 o 390 px.
- Movimiento solo para respuestas de usuario y desactivado con `prefers-reduced-motion`.

## Especificación por pantalla

### Portada

Cambios limitados; no se rediseña el hero.

1. `Ver catálogo` usa la ruta real de todos los productos.
2. Las tarjetas son bloques con colección elegible desde el editor. Arras usa Arras Matrimoniales, confirmada en la Tarea 0. Lazos y Cojines son colecciones futuras, confirmado por David el 2026-12-08: una tarjeta sin colección o con colección vacía no se muestra y la retícula se acomoda a 1, 2 o 3 tarjetas. Al publicar solo se ve Arras; las otras se activan al crear sus colecciones, sin tocar código.
3. Una tarjeta cuya colección esté vacía deja de funcionar como enlace y muestra `Próximamente` sin simular que existe catálogo.
4. Se conserva el encuadre asimétrico y el mensaje principal.
5. La franja de envío distingue preparación y transporte con el mismo texto fuente usado en producto y carrito.
6. El bloque editorial para padrinos se convierte en una guía de elección visible, sin añadir un cuestionario nuevo en esta fase.

### Índice de colecciones

Se reemplaza la salida genérica por una página en español dentro del sistema visual:

- H1 `Colecciones`.
- Tarjetas con imagen, nombre, descripción breve y recuento real.
- Arras enlaza a su colección.
- Accesorios vacíos aparecen como `Próximamente`, sin enlace.
- La colección «Página de inicio» no aparece en el índice si está vacía.
- No hay recuentos incompletos como ` products`.

### Catálogo

Escritorio:

```text
Migas de pan
Arras matrimoniales                         31 modelos
Descripción breve
[Filtros compactos]                         [Ordenar]
[Foto]                 [Foto]                 [Foto]
Nombre corto             Nombre corto           Nombre corto
Contenido del set        Contenido del set      Contenido del set
Precio / disponibilidad  Precio / disponibilidad Precio / disponibilidad
```

Móvil:

```text
Arras matrimoniales
31 modelos
Descripción de 2–3 líneas
[Filtrar]                                  [Ordenar]
[Foto]                         [Foto]
Nombre corto                   Nombre corto
Precio                         Precio
```

Reglas:

- Los primeros productos aparecen dentro de la primera pantalla útil tras el encabezado, sin mostrar todos los filtros abiertos.
- Filtros móviles en panel con `Aplicar filtros`, `Limpiar` y cierre accesible. El envío GET no promete un recuento nuevo antes de recargar.
- Estado activo reflejado en URL y chips removibles.
- Dos columnas en móvil, imágenes con proporción consistente y recorte que no oculte el producto.
- Nombre corto derivado de datos existentes: estuche + acabado. El nombre completo permanece en `aria-label`, title SEO y ficha.
- No se fusionan productos ni se cambian URLs en este encargo.
- Estado de carga de filtros: al aplicar o limpiar, el panel muestra `Aplicando filtros…` (`aria-busy`, botón deshabilitado) hasta que la página recarga; no se muestra una retícula vieja como si fuera la nueva.
- Búsqueda sin resultados: mensaje en español con el término buscado, enlace a catálogo y sugerencia de revisar la ortografía; también cuando solo coincide `addon-placa`.
- `addon-placa` no produce tarjeta de catálogo, búsqueda, recomendaciones ni compra independiente. Con el catálogo actual, la exclusión y el recuento se calculan sobre una sola página de 50; nunca se dejan huecos ni totales distintos por página.

### Producto

Escritorio:

```text
Galería 60%                         Compra 40%, sticky dentro de su columna
Foto principal                      Migas de pan
Detalle / cenital                   Nombre completo
                                    Precio
                                    Diseño: Virgen Busto
                                    [diseños en texto]
                                    Disponibilidad
                                    Personalización cuando aplique
                                    Cantidad
                                    [Agregar al carrito]
                                    [Comprar ahora, secundario]
                                    Envío + devoluciones
                                    Devoluciones resumidas
Contenido del set / significado / especificaciones
```

Móvil:

```text
Galería
Nombre
Precio
Diseño seleccionado
[diseños en texto con agotados identificados]
Personalización cuando aplique
Cantidad
[Agregar al carrito]
Envío + devoluciones
Contenido del set
```

Comportamiento:

- Un solo precio por contexto visual; la barra fija puede repetirlo solo cuando el CTA principal ya no es visible.
- `.stickyM` se renderiza oculta y aparece solo cuando el CTA principal ya salió por arriba del viewport; se oculta al volver, al acercarse al footer y cuando la variante está agotada. Su disponibilidad inicial proviene de la variante seleccionada.
- Cada opción usa el chip de texto del tema activo, sin miniaturas. Un valor solo se deshabilita si está agotado en todas sus combinaciones; una combinación seleccionada inexistente explica el estado y bloquea compra sin cambiarla silenciosamente.
- La galería muestra solo las fotos de la variante elegida y no una lista de todas las variantes.
- Si una opción agotada llega por URL, se explica y se permite elegir otra; nunca se cambia silenciosamente a otra variante. Esto incluye la primera carga con `?variant=<agotada>`: el mensaje sale desde Liquid, sin esperar a JavaScript.
- Migas de pan en producto: `Inicio › Colección › Producto` cuando se llega desde una colección (`collection` en contexto); `Inicio › Producto` si se llega directo.
- Cambiar diseño actualiza foto, variante, disponibilidad y URL sin perder la personalización válida.
- La personalización conserva su flujo actual y su precio explícito. `addon-placa` directo muestra instrucciones para elegir un estuche y no formulario, sticky, búsqueda ni recomendaciones de compra. Si se agrega como segundo line item, queda vinculado al estuche mediante `_placa_pair_id` y una placa huérfana bloquea también los botones acelerados de checkout.
- Junto al CTA y en la franja de portada: `Envío Express: 1–3 días hábiles en México.` Sin tiempo de preparación ni precio de envío. El precio de envío solo se desglosa en el carrito.
- Resumen visible: `Devoluciones: 7 días naturales. Los productos personalizados no aplican.` con enlace a la política.

### Carrito

- Tarjeta de producto con foto, variante, personalización y precio.
- Cantidad con `aria-label` específico por producto y controles táctiles de al menos 44 × 44 px. Página y drawer usan prefijos de ID distintos y reciben la misma validación de placa y desglose.
- Error del carrito lateral: si falla la red o el repintado de la sección al actualizar, el drawer muestra `No pudimos actualizar tu carrito. Intenta de nuevo.` con botón de reintento, conserva las cantidades previas y nunca deja el checkout habilitado con datos desactualizados.
- Subtotal, envío conocido y total estimado solo cuando país sea MX, moneda sea MXN, el carrito tenga artículos y requiera envío; no se inventa un total para otros países o monedas.
- Texto para México: `Subtotal`, `Envío Express`, `Total estimado`. Si el cálculo real de Shopify difiere, prevalece el checkout y se indica antes de pagar.
- `Ir a pagar` como CTA dominante; `Actualizar` solo cuando sea necesario y no con el mismo peso visual.
- Enlace discreto `Seguir viendo arras`.
- No se automatiza el checkout ni se rellenan datos del comprador.

### Header, footer y contenido global

- Navegación y CTA dejan de usar 9–10 px.
- Footer con columnas no repetidas:
  - Comprar: Catálogo, Arras.
  - Ayuda: Envíos, Devoluciones, Contacto.
  - Marca: Sobre nosotros, Privacidad.
- WhatsApp: `Atención 24/7 por WhatsApp`, sin mencionar asistente virtual (decisión de David, 2026-12-08).
- Se añade meta description en portada con el posicionamiento real; no se cambian titles de producto ni URLs.
- Envío a México y Estados Unidos: hecho confirmado por David el 2026-12-08. La meta description puede decirlo; no es una promesa nueva sin respaldo. El costo de $199 MXN sigue siendo solo para México.

## Dirección fotográfica

La primera implementación usa los activos existentes. No se bloquea por una producción nueva.

Para elevar la percepción premium con los activos actuales:

- Misma proporción y encuadre por tarjeta.
- Priorizar frontal, detalle de moneda, cenital y escala en mano.
- Recortes centrados en el objeto; no ampliar imágenes más allá de su resolución útil.
- Mantener fondos limpios; no aplicar filtros de color que alteren dorado, plata o estuche.

Como mejora posterior, no incluida como dependencia: una serie común de detalle macro, estuche en mano y contexto de ceremonia con luz y dirección consistentes.

## Accesibilidad y rendimiento

- Axe sin violaciones confirmadas en portada, colecciones, catálogo, producto y carrito.
- Breadcrumbs con `nav aria-label="Migas de pan"` y un solo H1 por plantilla.
- Teclado completo para menú, galería, variantes, personalización, filtros y carrito.
- Foco visible y retorno de foco al cerrar paneles.
- Zoom del navegador no bloqueado: la etiqueta `viewport` no incluye `user-scalable=no` ni `maximum-scale` menor que 5; se verifica leyendo la etiqueta en el preview.
- Imágenes con dimensiones, lazy load bajo el primer viewport y prioridad solo para LCP: `fetchpriority="high"` y `loading="eager"` únicamente en la foto principal de portada y en la foto principal de producto; el resto no lleva prioridad alta.
- Sin `transition: all` en componentes tocados.
- Sin overflow horizontal ni CLS introducido por sticky, fuentes o imágenes.
- Se comparan Core Web Vitals de laboratorio con la misma red y navegador antes/después; una corrida local sin throttling no se reporta como evidencia de campo.

## Seguimiento de bajo riesgo

- Los carritos ya existentes con una placa sin `_placa_pair_id` quedarán marcados como incompletos al publicar. Es de bajo riesgo (solo pide elegir un estuche) y no se migran carritos; se anota para vigilar tras publicar.

## Fuera de alcance

- Cambiar logo, nombre, paleta o familias tipográficas.
- Fusionar productos dorados/plateados, cambiar handles o migrar inventario.
- Sustituir checkout, Shop Pay, apps o motor de personalización.
- Crear reseñas, sellos, urgencia o testimonios no verificados.
- Modificar precios, políticas, stock o promesas comerciales reales.
- Publicar el tema sin aprobación expresa de David.

## Aceptación del diseño

1. La portada conserva su reconocimiento visual y todos sus CTA llegan a contenido útil.
2. No existe una página genérica en inglés dentro del recorrido principal.
3. El primer producto del catálogo aparece antes en móvil y los filtros no dominan la pantalla.
4. Una persona puede identificar diseño, disponibilidad, precio, personalización, preparación, transporte y devoluciones sin interpretar controles contradictorios.
5. Ninguna variante agotada parece disponible.
6. La placa no puede comprarse sola desde su ficha directa ni aparece como producto independiente en el catálogo.
7. La compra móvil mantiene un CTA accesible sin duplicar visualmente el que ya está en pantalla.
8. Carrito muestra cantidad accesible y desglose coherente para México.
9. Footer no repite enlaces.
10. Las capturas antes/después a 390 y 1440 px muestran una mejora visible de jerarquía sin cambiar la identidad de marca.
