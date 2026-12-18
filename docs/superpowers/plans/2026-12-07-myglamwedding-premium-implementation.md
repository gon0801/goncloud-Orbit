# The Glam Wedding Premium Storefront Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Convertir The Glam Wedding en una experiencia premium y coherente de compra móvil y escritorio, conservando su identidad y sin tocar el tema publicado hasta contar con aprobación expresa.

**Architecture:** Se trabaja sobre una copia local del tema activo y se sube únicamente a un tema nuevo no publicado. Se conserva el sistema Liquid y la personalización existente; se centralizan tokens y textos comerciales en ajustes/snippets, y cada plantilla se mejora sin cambiar productos, variantes, URLs, checkout ni aplicaciones.

**Tech Stack:** Shopify Online Store 2.0, Liquid, JSON de plantillas, CSS, JavaScript sin framework, Shopify CLI 4.7.0, Theme Check y `agent-browser` 0.36.0 con axe-core.

**Spec:** `docs/superpowers/specs/2026-12-07-myglamwedding-premium-design.md`

## Global Constraints

- No usar `shopify theme push --live`, `--allow-live` ni `--publish` durante las tareas de construcción.
- No modificar productos, handles, precios, variantes, inventario, mercados, perfiles de envío, checkout ni apps.
- No eliminar el tema activo, la copia de reversa ni temas de prueba sin autorización expresa.
- Toda escritura remota usa `tools/push-preview.sh`, que valida ID no vacío, rol `unpublished`, estructura local y `--path . --nodelete`. La única excepción previa es el `shopify theme push --unpublished` de la Tarea 0, Paso 5, que crea inicialmente el tema de trabajo antes de que existan `WORK_THEME_ID` y `tools/push-preview.sh`. Mientras `theme dev` hace hot reload, no ejecutar pushes manuales; el push final ocurre solo después de detenerlo.
- No migrar plantillas entre `.liquid` y `.json`: conservar el formato exportado. Crear una plantilla nueva solo si no existe equivalente y sin borrar la anterior.
- La lectura de línea base de solo lectura en `https://myglamwedding.com` de la Tarea 0, Paso 4 es la única excepción previa a crear el tema de trabajo. A partir de la Tarea 0, Paso 7, todas las pruebas automatizadas usan exclusivamente `WORK_PREVIEW_ORIGIN=http://127.0.0.1:9292` mientras `tools/push-preview.sh --dev` está corriendo con `--nodelete`, y comprueban `window.Shopify?.theme?.id === Number(WORK_THEME_ID)` en cada página. `WORK_SHARE_URL` se reserva para la revisión de David; nunca se mezclan orígenes ni se vuelve a navegar al dominio vivo antes de publicación.
- La publicación y la reversa son acciones separadas, aprobadas por David y ejecutadas por el coordinador.
- Mantener Cormorant Garamond, DM Sans y la paleta verificada en la especificación.
- Controles principales de al menos 44 × 44 px; solo el CTA de compra (`.cta-buy`) de 48 px; cuerpo de 16 px; botones de 13–14 px.
- Gris de texto secundario y estados inactivos: `#626262` (4.74:1 sobre Lino). No usar `#6B6B6B`.
- No añadir dependencias de JavaScript, frameworks, iconos, reseñas, urgencia o testimonios.
- Conservar el flujo de personalización `placa.js`; no sustituirlo ni rodear las herramientas WebMCP de Shopify.
- Las acciones de carrito de las pruebas se hacen con WebMCP en la misma sesión de navegador y se vacían al terminar. No se inicia checkout ni se crean pedidos. No usar `/cart.js`: las instrucciones públicas de la tienda exigen UCP/WebMCP para esas operaciones.
- La promesa comercial usada en la copia es la actual: preparación de 1–2 días hábiles, transporte Express de 1–3 días hábiles y $199 MXN en México. No se presenta como entrega total garantizada.
- Toda regresión nueva se demuestra primero contra el tema activo o la copia sin cambios y después contra el tema de trabajo.
- Commits pequeños en español, uno por tarea verificable. No commitear tokens, contraseñas, cookies, URLs con claves de carrito ni datos de compradores.

## Mapa de archivos

Los nombres de secciones y assets siguientes están confirmados por los IDs y URLs públicos del tema activo. La exportación de la Tarea 0 confirma sus rutas internas antes de editar:

- `layout/theme.liquid`: metadata, assets y estructura global.
- `config/settings_schema.json`: tokens editoriales y textos comerciales centralizados.
- `templates/index.json`: composición de portada.
- `templates/list-collections.json` o la plantilla Liquid existente: índice de colecciones.
- `templates/collection.json`: composición de catálogo.
- `templates/product.json`: composición de producto.
- `templates/cart.json` o `templates/cart.liquid`: composición de carrito.
- `sections/header.liquid`: navegación.
- `sections/footer.liquid`: enlaces y contacto.
- `sections/hero.liquid`: CTA principal, confirmado por `__hero`.
- `sections/categories.liquid`: tarjetas de categorías, confirmado por `__categories`.
- `sections/main-collection.liquid`: catálogo, confirmado por la sección `__main` de colección.
- `sections/main-product.liquid`: galería, variantes y compra, confirmado por la sección `__main` de producto.
- `sections/main-list-collections.liquid`: índice de colecciones; se crea solo si la exportación confirma que no existe una sección equivalente.
- `sections/main-cart.liquid` o la sección de carrito existente: resumen del pedido.
- `sections/cart-drawer.liquid`: consistencia con el carrito lateral confirmado públicamente.
- `sections/strip.liquid` y `sections/dual.liquid`: franja de envío y guía para padrinos, confirmados por `__strip` y `__dual`.
- Sección principal y snippet predictivo de búsqueda encontrados en la exportación: exclusión de `addon-placa`.
- `tools/push-preview.sh`: única entrada de escritura al tema no publicado tras su creación inicial en la Tarea 0, Paso 5.
- `snippets/product-card.liquid` o el snippet de tarjeta encontrado en la exportación: título, imagen y precio de producto.
- `snippets/shipping-promise.liquid`: única salida de preparación, transporte y devoluciones.
- `assets/theme.css`: tokens y sistema visual.
- `assets/theme.js`: comportamiento global y filtros.
- `assets/placa.css`: integración visual de personalización.
- `assets/placa.js`: flujo de personalización existente; cambios mínimos solo si el nuevo selector rompe su integración.
- `assets/zoom.js`: galería existente; no se reescribe.

Si la exportación usa otros nombres, la Tarea 0 actualiza este mapa con la ruta real antes de programar. No se crean archivos paralelos adivinando su nombre ni se reestructura el tema completo.

## Matriz de fallos y reversa

| Frontera | Nivel de medición | Respuesta obligatoria | Prueba |
|---|---|---|---|
| Autenticación y exportación Shopify | Tienda y tema activo | Timeout: reintentar una vez. 429: respetar `Retry-After`. 401/403: detener; no marcar exportación como válida. 500: conservar la copia anterior y reintentar solo si el servicio se recupera. Una exportación parcial no se edita. | `theme list` y estructura local completa; `git status` limpio tras commit base. |
| Preview | Origen local, ID de tema y sesión | Si `theme dev` se detiene, Shopify pide login o el ID no coincide, toda captura/prueba se descarta. No saltar al dominio vivo. | `Shopify.theme.id === Number(WORK_THEME_ID)` antes de cada recorrido en `127.0.0.1:9292`. |
| Lectura de inventario/variantes | Variante, producto y mercado | No sustituir faltantes por “disponible”. Si la lectura falla, conservar comportamiento anterior y detener la aceptación de variantes. | Caoba: Virgen Busto disponible y Centenario agotado; estados visibles y accesibles. |
| Escritura remota del tema | ID de tema no publicado | Si el ID no coincide con el registrado, abortar. Timeout: comparar archivos antes de reintentar. Nunca cambiar al tema activo para “probar”. | `tools/push-preview.sh` y `theme list` confirman ID y rol `unpublished` después de cada push. |
| Personalización y apps | Producto elegible, variante y navegador | Si `placa.js` falla o no devuelve propiedades válidas, no publicar. Si WebMCP/Shop Pay no admite el flujo requerido, no crear workaround ni declarar la prueba completa; conservar la vía nativa y dejar aceptación explícita. | Precio y propiedades sobreviven a variante, carrito y recarga; consola sin errores nuevos. |
| Carrito | Sesión de navegador y moneda | Crear/vaciar solo con WebMCP. Si falla el vaciado, repetir `get_cart` y vaciar antes de cerrar. No forzar checkout. | Carrito temporal empieza y termina en 0 artículos; no hay pedidos. |
| Filtros y estado | Colección, filtros y URL | Respuesta vacía válida muestra estado vacío y `Limpiar`; no se inventan productos. | Recarga conserva filtros; 0 resultados tiene salida accesible. |
| Reinicio a mitad | Commit local + ID de tema | Reanudar desde el último commit verificado; no sobrescribir cambios remotos ajenos. Volver a validar ID antes de push. | `git status`, `theme list` y diff de archivos antes de continuar. |
| Publicación | Tema candidato y tema activo previo | Requiere aprobación. Si una comprobación posterior falla, detener el despliegue y republicar el ID previo con autorización. | Portada, producto y carrito responden en el tema publicado; ID de reversa documentado fuera del repo. |
| Revisión | Diff completo contra tema base | Revisor distinto al implementador. P0/P1 bloquea; P2 queda anotado. Máximo 3 rondas y las reglas de relevo del proyecto. | Veredicto escrito y pruebas reales en el PR. |

---

### Task 0: Acceso, copia de seguridad y línea base

**Files:**
- Create: repositorio local independiente para el tema Shopify; no mezclar sus archivos con el repo Orbit.
- Create: `.gitignore` y `tools/push-preview.sh` dentro del repo del tema.
- Modify: este plan solo si la exportación revela nombres de archivos distintos.
- Test: evidencia local no versionada bajo `artifacts/baseline/`.

**Interfaces:**
- Produces: `STORE=0uv3ny-cr.myshopify.com` (dominio permanente requerido por Shopify CLI 4.7.0; el dominio público sigue siendo `myglamwedding.com`), `BASE_THEME_ID`, `BASE_COMMIT`, `WORK_THEME_ID`, `WORK_PREVIEW_ORIGIN=http://127.0.0.1:9292` y `WORK_SHARE_URL` para David, guardados localmente; nunca en el repo. `BASE_COMMIT` es el hash del commit importado.
- Produces: commit `chore: importa tema activo sin cambios` como base de todos los diffs y `tools/push-preview.sh` como única entrada de pushes posteriores a la creación inicial del tema.
- Los documentos y sus revisiones viven en `goncloud-Orbit`; el tema y sus commits viven en `myglamwedding-theme`. Si el tema no tiene remoto, la entrega usa diff local y preview, sin inventar un PR remoto.

- [ ] **Step 1: Autenticar Shopify CLI y comprobar acceso y cupo**

El coordinador ejecuta `shopify auth login`, completa el acceso en el navegador con la cuenta autorizada y luego (usando el dominio permanente `0uv3ny-cr.myshopify.com`, ya que Shopify CLI 4.7.0 rechaza el dominio público `myglamwedding.com`):

```bash
shopify theme list --store=0uv3ny-cr.myshopify.com --json
```

Expected: lista de temas con el activo y su ID, y cupo disponible conforme al límite vigente de Shopify. Si no hay cupo, detener sin borrar temas. Actualmente el CLI está instalado pero no autenticado; si el acceso es insuficiente, detener y solicitar permisos de tema, nunca una contraseña por chat.

- [ ] **Step 2: Exportar el tema activo y crear la base Git**

Crear `.gitignore` antes del primer `git add`:

```gitignore
artifacts/
.DS_Store
```

Después:

```bash
mkdir -p artifacts/baseline
shopify theme pull --store=0uv3ny-cr.myshopify.com --live --path .
test -f layout/theme.liquid && test -f assets/theme.css && test -f assets/theme.js
shopify theme check --path . --output text
git add .gitignore layout assets config locales sections snippets templates
if [ -d blocks ]; then git add blocks; fi
git commit -m "chore: importa tema activo sin cambios"
git rev-parse HEAD
```

El comando se ejecuta dentro del nuevo repo `myglamwedding-theme`, creado por el coordinador antes de este paso. Expected: estructura completa y `BASE_COMMIT`. Los errores preexistentes de Theme Check se registran; no se corrigen como parte invisible de otro bloque.

- [ ] **Step 3: Auditar el código y los datos reales antes de fijar selectores**

```bash
ls sections assets templates snippets
```

Confirmar y registrar en el mapa:

- Plantillas y secciones reales de portada, `strip`, `dual`, colecciones, búsqueda, búsqueda predictiva, producto, carrito y drawer; no cambiar extensiones `.liquid`/`.json`.
- Cómo opera `placa.js`: propiedades en el mismo line item o segundo item `addon-placa`, vínculo con el estuche, selectores DOM, cambio de variantes y punto real de alta.
- Si hay segundo item, generar `_placa_pair_id` antes del alta y guardar el mismo valor oculto en estuche y placa; `item.key` no existe todavía al agregar ambos. Si el alta es secuencial y ya existe un vínculo equivalente, conservarlo sin duplicarlo.
- Colección real de Arras: listar su handle y recuento (`/collections.json` o el admin del tema) y confirmar que existe. Lazos y Cojines son colecciones futuras (confirmado por David el 2026-12-08): no se buscan ni se bloquea nada por ellas.
- Nombres reales de las variables CSS de salvia, gris y error, y qué hex usa cada botón y enlace (`#527773` frente a `#537E79`).
- URL real de devoluciones (`shop.refund_policy.url` y `pages['politica-de-devoluciones'].url`), los 31+ títulos, colecciones donde aparece `addon-placa` y el total actual de productos por colección.
- Mercados/monedas activos y el mecanismo nativo de país/localización disponible en preview para probar MX y no-MX.

Si una ruta difiere del mapa, actualizar solo ese mapa y commitear `docs: confirma mapa del tema exportado` antes de código.

- [ ] **Step 4: Reproducir los fallos de partida**

Única lectura de solo lectura sobre el dominio público `https://myglamwedding.com` previa a crear el tema de trabajo (a partir del Paso 7 todas las pruebas usan exclusivamente `WORK_PREVIEW_ORIGIN=http://127.0.0.1:9292`). Con `agent-browser` en el tema activo, a 390 × 844:

```bash
agent-browser --session tgw-base set viewport 390 844
agent-browser --session tgw-base open https://myglamwedding.com/collections
agent-browser --session tgw-base snapshot -c
agent-browser --session tgw-base open https://myglamwedding.com/
agent-browser --session tgw-base eval 'JSON.stringify([...document.querySelectorAll("a")].filter(a=>["VER CATÁLOGO","Arras","Lazos","Cojines"].includes(a.innerText.trim())).map(a=>({text:a.innerText.trim(),href:a.getAttribute("href")})))'
```

Capturar la salida completa de `a11y --json` de la línea base para todas las rutas que comparan las Tareas 1 a 6 (`home`, `collections`, `collection-all`, `collection-arras`, `product-caoba`, `placa-directa`, `cart` y, si la Tarea 0 confirma un producto con dos opciones para la Tarea 6, `TWO_OPT_PATH`) en los tres viewports (`360 800`, `390 844`, `1440 1000`), guardándolas en `artifacts/baseline/axe-<ruta>-<viewport>.json`:

```bash
BASE_ROUTES=(
  "home:/"
  "collections:/collections"
  "collection-all:/collections/all"
  "collection-arras:/collections/arras"
  "product-caoba:/products/arras-matrimoniales-bano-oro-24k-caoba-boda-wedding-unity-coins"
  "placa-directa:/products/personalizacion-placa"
  "cart:/cart"
)
# Si el Paso 3 identifica un producto con dos opciones para la Tarea 6, exportar TWO_OPT_PATH="/products/<handle>":
if [[ -n "${TWO_OPT_PATH:-}" ]]; then
  BASE_ROUTES+=("product-dos-opciones:${TWO_OPT_PATH}")
fi

for entry in "${BASE_ROUTES[@]}"; do
  IFS=':' read -r ruta path <<< "$entry"
  agent-browser --session tgw-base open "https://myglamwedding.com${path}"
  for vp in "360 800" "390 844" "1440 1000"; do
    IFS=' ' read -r w h <<< "$vp"
    agent-browser --session tgw-base set viewport "$w" "$h"
    agent-browser --session tgw-base a11y --json > "artifacts/baseline/axe-${ruta}-${w}.json"
  done
done
```

Las tareas 1 a 6 comparan los IDs de regla y los `target`/nodos afectados contra esos JSON y exigen **cero violaciones nuevas por regla+nodo**, nunca solo un conteo numérico total menor o igual:

```bash
python3 - "$BASE_AXE_JSON" "$CANDIDATE_AXE_JSON" <<'PY'
import json
import sys

def violation_pairs(path):
    data = json.load(open(path, encoding="utf-8"))
    violations = data["violations"] if "violations" in data else data["data"]["violations"]
    return {
        (v["id"], tuple(n.get("target", [])))
        for v in violations
        for n in v.get("nodes", [])
    }

new_issues = sorted(violation_pairs(sys.argv[2]) - violation_pairs(sys.argv[1]))
if new_issues:
    raise SystemExit(f"Violaciones axe nuevas por regla+nodo: {new_issues}")
print("OK: 0 violaciones axe nuevas por regla+nodo")
PY
```

Expected antes: `Product Collections`, falta de H1 y los cuatro enlaces en `/collections`. En Caoba, Centenario tiene `disabled=false`; la placa directa tiene `/cart/add`; el carrito tiene cantidad sin label. Guardar capturas de portada, catálogo, producto y carrito a 390 y 1440 px.

- [ ] **Step 5: Crear una sola vez el tema remoto no publicado**

Única excepción de escritura remota directa (`shopify theme push --unpublished`) previa a que existan `WORK_THEME_ID` y `tools/push-preview.sh` para crear inicialmente el tema de trabajo:

```bash
shopify theme push --store=0uv3ny-cr.myshopify.com --unpublished --theme "TGW Premium 2026-12" --path . --nodelete --json
shopify theme list --store=0uv3ny-cr.myshopify.com --json
```

Expected: nuevo tema `unpublished`; guardar su ID fuera del repo. Tras timeout, no repetir a ciegas: consultar `theme list`, identificar el tema por nombre y rol, y comparar su contenido con una descarga temporal en `artifacts/recovered/`. Reutilizarlo solo si coincide; si hay ambigüedad, detener. No se pasa `--live`, `--allow-live` o `--publish`.

- [ ] **Step 6: Crear la entrada segura de pushes**

Crear `tools/push-preview.sh`:

```bash
#!/usr/bin/env bash
set -euo pipefail
: "${WORK_THEME_ID:?WORK_THEME_ID vacío}"
test -f layout/theme.liquid
python3 - "$WORK_THEME_ID" <<'PY'
import json
import subprocess
import sys

theme_id = int(sys.argv[1])
raw = subprocess.check_output([
    "shopify", "theme", "list", "--store=0uv3ny-cr.myshopify.com", "--json"
], text=True)
data = json.loads(raw)
themes = data if isinstance(data, list) else data.get("themes", [])
theme = next((item for item in themes if int(item["id"]) == theme_id), None)
if theme is None or theme.get("role") != "unpublished":
    raise SystemExit("Destino ausente o no unpublished; push abortado")
PY
if [[ "${1:-}" == "--dev" ]]; then
  exec shopify theme dev --store=0uv3ny-cr.myshopify.com --theme "$WORK_THEME_ID" --path . --nodelete --live-reload hot-reload --port 9292
fi
shopify theme push --store=0uv3ny-cr.myshopify.com --theme "$WORK_THEME_ID" --path . --nodelete --json
```

Dar permiso de ejecución con `chmod +x tools/push-preview.sh`. Todos los pasos posteriores llaman a este script, nunca a un push/dev manual con otro destino. Commitear el script con `git add tools/push-preview.sh && git commit -m "chore: agrega entrada segura de preview"` para dejar el árbol limpio.

- [ ] **Step 7: Mantener un único origen de preview para pruebas**

Ejecutar `tools/push-preview.sh --dev` como proceso en segundo plano durante todas las tareas. El script ya validó rol `unpublished` y pasa `--nodelete`. Registrar `WORK_PREVIEW_ORIGIN=http://127.0.0.1:9292`; guardar aparte la URL compartible que imprima el CLI o genere Shopify Admin como `WORK_SHARE_URL` solo para David.

```bash
agent-browser --session tgw-work open "$WORK_PREVIEW_ORIGIN/"
agent-browser --session tgw-work eval "window.Shopify?.theme?.id === Number('$WORK_THEME_ID')"
```

Expected: `true`. Si pide login, devuelve otro ID o no existe `Shopify.theme`, detener y corregir el preview. Todas las rutas posteriores usan `$WORK_PREVIEW_ORIGIN/<ruta>` en la misma sesión, nunca `https://myglamwedding.com`. El proceso `theme dev` se detiene al cerrar la Tarea 6.

---

### Task 1: Tokens, textos compartidos, header y footer

**Files:**
- Modify: `assets/theme.css`
- Modify: `layout/theme.liquid`
- Modify: `config/settings_schema.json`
- Create: `snippets/shipping-promise.liquid`
- Create: `snippets/breadcrumbs.liquid`
- Modify: `sections/header.liquid`
- Modify: `sections/footer.liquid`
- Test: comprobaciones de navegador en preview.

**Interfaces:**
- Produces: ajustes `shipping_preparation`, `shipping_mx_amount` y `returns_summary`.
- Produces: snippet `shipping-promise.liquid` usado por portada, producto y carrito (en `sections/main-cart.liquid` y `sections/cart-drawer.liquid` únicamente dentro de `{% if cart.item_count > 0 %}`).
- Produces: snippet `breadcrumbs.liquid` con `nav aria-label="Migas de pan"`, usado por colección y producto.
- Produces: clases `.button`, `.eyebrow`, `.section-heading` solamente si ya existen equivalentes; no crear una segunda convención paralela.

- [ ] **Step 1: Añadir los ajustes con los valores actuales**

En `config/settings_schema.json`, dentro de los ajustes del tema existentes:

```json
{
  "type": "text",
  "id": "shipping_preparation",
  "label": "Preparación del pedido",
  "default": "Preparación: 1–2 días hábiles"
},
{
  "type": "number",
  "id": "shipping_mx_amount",
  "label": "Envío Express México (MXN)",
  "default": 199
},
{
  "type": "text",
  "id": "returns_summary",
  "label": "Resumen de devoluciones",
  "default": "Devoluciones: 7 días naturales. Los productos personalizados no aplican."
}
```

Crear `snippets/shipping-promise.liquid`:

```liquid
{% assign shipping_mx = settings.shipping_mx_amount | plus: 0 %}
{% if shipping_mx > 0 %}
  <p>{{ settings.shipping_preparation }}. Envío Express: 1–3 días hábiles · ${{ shipping_mx }} MXN en México.</p>
{% else %}
  <p>{{ settings.shipping_preparation }}. El costo de envío se confirma antes de pagar.</p>
{% endif %}
{% assign refund_url = shop.refund_policy.url %}
{% if refund_url == blank %}
  {% assign refund_url = pages['politica-de-devoluciones'].url %}
{% endif %}
{% if refund_url != blank %}
  <p><a href="{{ refund_url }}">{{ settings.returns_summary }}</a></p>
{% else %}
  <p>{{ settings.returns_summary }}</p>
{% endif %}
```

El importe se imprime literalmente en MXN, nunca con el filtro `money` dependiente de la moneda activa. La Tarea 0 valida cuál de las dos URLs de devolución existe; si ninguna existe, se detiene sin publicar un enlace roto. En el carrito (`sections/main-cart.liquid` y `sections/cart-drawer.liquid`), `snippets/shipping-promise.liquid` se renderiza únicamente dentro de `{% if cart.item_count > 0 %}` para respetar la aceptación de que el carrito vacío no muestra texto de envío.

No cambiar perfiles reales de envío; este snippet presenta la política vigente y el checkout conserva su cálculo.

- [ ] **Step 2: Aplicar escala y foco sin sustituir la identidad**

En `assets/theme.css`, reutilizar las variables existentes y corregir las reglas de controles:

```css
.button,
.cta {
  min-height: 44px;
  font-size: 14px;
  line-height: 1.2;
}

.cta-buy {
  min-height: 48px;
}

:focus-visible {
  outline: 2px solid var(--sage-deep);
  outline-offset: 3px;
}

@media (prefers-reduced-motion: reduce) {
  *, *::before, *::after {
    scroll-behavior: auto !important;
    animation-duration: 0.01ms !important;
    animation-iteration-count: 1 !important;
    transition-duration: 0.01ms !important;
  }
}
```

Reemplazar cualquier uso de `#6B6B6B` por el gris `#626262` (usar la variable existente del tema si la hay; la Tarea 0 confirma su nombre real y el de la variable de salvia, y cuál de `#527773`/`#537E79` usa cada botón y enlace; si no hay razón para dos valores, unificar en `#527773`).

Definir `--error: #A43B35` solo si el tema no tiene un token de error existente. Eliminar `transition: all` solo en los componentes tocados y enumerar `color`, `background-color`, `border-color`, `opacity` o `transform` según corresponda.

- [ ] **Step 3: Aplicar la escala tipográfica de la especificación**

En `assets/theme.css`, sin cambiar familias:

```css
@media (max-width: 989px) { .hero h1 { font-size: 44px; } } /* móvil; escritorio conserva su escala actual */
.template-title { font-size: clamp(40px, 11vw, 48px); }
@media (min-width: 990px) { .template-title { font-size: clamp(48px, 5vw, 64px); } }
h2, .section-heading { font-size: clamp(30px, 4vw, 36px); }
body { font-size: 16px; line-height: 1.6; }
.price, .product-card__price, .cart-summary { font-variant-numeric: tabular-nums; }
```

(Los selectores `.hero h1` y `.template-title` son los equivalentes ya existentes que confirmó la Tarea 0; no crear convenciones paralelas.) Quitar `text-transform: uppercase`, `font-variant: small-caps` y `letter-spacing` de las etiquetas auxiliares, botones y menú. En `sections/header.liquid` (y su CSS) subir los enlaces del menú y el CTA del header de 9–10 px a 13–14 px, con altura táctil de 44 px.

Verificar en el preview a 390 px y 1440 px:

```bash
agent-browser --session tgw-work eval 'JSON.stringify({h1:getComputedStyle(document.querySelector("h1")).fontSize,h2:getComputedStyle(document.querySelector("h2")).fontSize,body:getComputedStyle(document.body).fontSize,lh:getComputedStyle(document.body).lineHeight,menu:getComputedStyle(document.querySelector("header nav a")).fontSize,ls:getComputedStyle(document.querySelector("header nav a")).letterSpacing,tt:getComputedStyle(document.querySelector("header nav a")).textTransform})'
```

Expected: titular de portada 44 px a 390 px; H1 de plantilla 40–48 px móvil y 48–64 px escritorio; H2 30–36 px; cuerpo 16 px con interlineado 1.55–1.7; menú de más de 10 px, `letter-spacing: normal` y sin mayúsculas forzadas; `font-variant-numeric: tabular-nums` en precios.

- [ ] **Step 4: Corregir footer, metadata y migas de pan**

Hacer que las columnas sean Comprar, Ayuda y Marca con los enlaces definidos en la especificación. Conservar junto a WhatsApp la aclaración `con asistente virtual`. Añadir en `layout/theme.liquid` (el envío a México y Estados Unidos está confirmado por David el 2026-12-08), solo para la portada y si no existe ya una descripción:

```liquid
{% if request.page_type == 'index' and page_description == blank %}
  <meta name="description" content="Arras matrimoniales y accesorios para la ceremonia católica, presentados para regalar y conservar. Envíos a México y Estados Unidos.">
{% endif %}
```

Crear `snippets/breadcrumbs.liquid` para sustituir el `div.crumb` actual en las tareas siguientes. `current_collection` es opcional: en producto se pasa `collection` cuando el comprador llega desde una colección (`Inicio › Colección › Producto`); en colección y en producto directo no se pasa (`Inicio › Título`). Para un producto con `addon-placa` no se muestra el nivel de colección.

```liquid
<nav class="crumb" aria-label="Migas de pan">
  <a href="{{ routes.root_url }}">Inicio</a>
  {% if current_collection != blank and current_collection.url != blank %}
    <span aria-hidden="true">›</span>
    <a href="{{ current_collection.url }}">{{ current_collection.title }}</a>
  {% endif %}
  <span aria-hidden="true">›</span>
  <span class="crumb-active" aria-current="page">{{ current_title }}</span>
</nav>
```

- [ ] **Step 5: Verificar y subir al tema no publicado**

```bash
shopify theme check --path . --fail-level error
agent-browser --session tgw-work open "$WORK_PREVIEW_ORIGIN/"
agent-browser --session tgw-work eval "window.Shopify?.theme?.id === Number('$WORK_THEME_ID')"
agent-browser --session tgw-work set viewport 390 844
agent-browser --session tgw-work a11y --json > artifacts/task1-home-390.json
agent-browser --session tgw-work eval 'JSON.stringify({vp:document.querySelector("meta[name=viewport]")?.content,buttons:[...document.querySelectorAll(".button, .cta")].map(el=>({text:el.innerText.trim(),minHeight:getComputedStyle(el).minHeight,height:el.getBoundingClientRect().height}))})'
agent-browser --session tgw-work set viewport 360 800
agent-browser --session tgw-work a11y --json > artifacts/task1-home-360.json
agent-browser --session tgw-work set viewport 1440 1000
agent-browser --session tgw-work a11y --json > artifacts/task1-home-1440.json
agent-browser --session tgw-work open "$WORK_PREVIEW_ORIGIN/products/arras-matrimoniales-bano-oro-24k-caoba-boda-wedding-unity-coins"
agent-browser --session tgw-work eval "window.Shopify?.theme?.id === Number('$WORK_THEME_ID')"
agent-browser --session tgw-work set viewport 390 844
agent-browser --session tgw-work eval '(() => { const el = document.querySelector(".cta-buy"); if (!el) throw new Error(".cta-buy ausente"); return JSON.stringify({minHeight:getComputedStyle(el).minHeight,height:el.getBoundingClientRect().height}); })()'
```

Expected: footer sin enlaces duplicados; en `/` los botones `.button`/`.cta` miden al menos 44 px y en la ficha Caoba `.cta-buy` existe (sin fallback a `document.body`) y mide al menos 48 px; foco visible y gris `#626262` aplicado. La etiqueta `viewport` no contiene `user-scalable=no` ni `maximum-scale` menor que 5 (zoom permitido). Al comparar los IDs de regla y targets/nodos de `a11y --json` a 360, 390 y 1440 px contra `artifacts/baseline/axe-home-<viewport>.json` (con el comparador de la Tarea 0, Paso 4), hay cero violaciones nuevas por regla+nodo.

- [ ] **Step 6: Commit**

```bash
git add layout config sections assets snippets
git commit -m "feat: unifica tokens y contenido comercial"
```

---

### Task 2: Recorrido de portada e índice de colecciones

**Files:**
- Modify: `sections/hero.liquid`
- Modify: `sections/categories.liquid`
- Modify: `sections/strip.liquid` y `sections/dual.liquid`
- Modify: `templates/index.json`
- Modify: plantilla `list-collections` existente.
- Modify/Create: `sections/main-list-collections.liquid` solo si no existe equivalente.
- Modify: `assets/theme.css`
- Test: preview de `/` y `/collections`.

**Interfaces:**
- Consumes: tokens de la Tarea 1.
- Produces: tarjetas de portada que solo se renderizan cuando la colección asignada existe y tiene productos (`products_count > 0`); las tarjetas sin colección asignada o con colección vacía se omiten. En `/collections`, las colecciones vacías como Accesorios muestran `Próximamente` sin enlace.

- [ ] **Step 1: Mantener la regresión visible antes de editar**

En la copia sin cambios, el check de la Tarea 0 debe seguir mostrando `/collections` como destino de los cuatro enlaces y `Product Collections` en el índice. No aceptar el bloque si la línea base ya no reproduce el fallo por una causa distinta.

- [ ] **Step 2: Corregir destinos y estados vacíos**

En `hero.liquid`, usar `routes.all_products_collection_url` para el CTA. Las tarjetas de portada son bloques, cada uno con una colección elegible desde el editor del tema (setting de tipo `collection`; Shopify guarda handles, no IDs numéricos; no usar `"default"`, que no se admite). En `templates/index.json` solo se asigna Arras, con el handle confirmado en la Tarea 0. Una tarjeta sin colección asignada o con colección vacía no se renderiza: ni hueco ni enlace roto; la retícula se acomoda a 1, 2 o 3 tarjetas. Al publicar solo se ve la tarjeta de Arras; Lazos y Cojines quedan preparadas y se activan cuando David cree esas colecciones, asignándolas en el editor, sin tocar código.

Patrón Liquid para cada tarjeta:

```liquid
{% assign selected_collection = block.settings.collection %}
{% if selected_collection != blank and selected_collection.products_count > 0 %}
  <a class="category-card" href="{{ selected_collection.url }}">
    <span>{{ block.settings.title }}</span>
  </a>
{% endif %}
```

Conservar las imágenes actuales y sus dimensiones. En la foto principal de portada (la del hero) usar `loading="eager"` y `fetchpriority="high"`; el resto de imágenes conserva `loading="lazy"` sin prioridad alta. En portada no se renderiza tarjeta placeholder, texto `Próximamente` ni enlace `aria-disabled` falso cuando la colección falta o está vacía; `Próximamente` sin enlace se mantiene únicamente en `/collections` para colecciones vacías como Accesorios.

- [ ] **Step 3: Construir el índice dentro del sistema visual**

La sección de lista usa un solo H1 `Colecciones`, tarjetas con imagen, título, descripción y recuento real. Omitir colecciones vacías del grupo enlazable y mostrar Accesorios como `Próximamente` sin enlace. Ocultar del índice la colección «Página de inicio» (`frontpage`) si está vacía. No imprimir el texto suelto ` products`.

- [ ] **Step 4: Conectar franja de envío y guía para padrinos**

En `sections/strip.liquid`, renderizar `shipping-promise.liquid` para que portada, producto y carrito usen la misma fuente. En `sections/dual.liquid`, hacer visible la guía para padrinos con tres decisiones concretas: acabado, estuche y fecha de ceremonia. Añadir enlace a `/collections/arras` y el WhatsApp existente; no crear una página, cuestionario ni dato comercial nuevo.

- [ ] **Step 5: Verificar comportamiento antes/después**

```bash
agent-browser --session tgw-work open "$WORK_PREVIEW_ORIGIN/"
agent-browser --session tgw-work eval "window.Shopify?.theme?.id === Number('$WORK_THEME_ID')"
agent-browser --session tgw-work eval 'JSON.stringify([...document.querySelectorAll("a")].filter(a=>["VER CATÁLOGO","Arras","Lazos","Cojines"].includes(a.innerText.trim())).map(a=>({text:a.innerText.trim(),href:a.getAttribute("href")})))'
agent-browser --session tgw-work open "$WORK_PREVIEW_ORIGIN/collections"
agent-browser --session tgw-work eval "window.Shopify?.theme?.id === Number('$WORK_THEME_ID')"
agent-browser --session tgw-work set viewport 360 800
agent-browser --session tgw-work a11y --json > artifacts/task2-collections-360.json
agent-browser --session tgw-work set viewport 390 844
agent-browser --session tgw-work a11y --json > artifacts/task2-collections-390.json
agent-browser --session tgw-work set viewport 1440 1000
agent-browser --session tgw-work a11y --json > artifacts/task2-collections-1440.json
```

Comprobar además que la imagen del hero lleva `fetchpriority="high"` y que ninguna otra imagen de portada lo lleva.

Expected: `VER CATÁLOGO` apunta a todos los productos; Arras a `/collections/arras`; con solo Arras asignada se ve una tarjeta bien acomodada a 360, 390 y 1440 px y ningún enlace a colección inexistente (0 respuestas 404); Lazos/Cojines no aparecen; `/collections` tiene H1, español y cero violaciones axe confirmadas; la franja usa el mismo texto de envío y la guía para padrinos queda visible. `/collections` no lista «Página de inicio» si está vacía. Al comparar IDs de regla y targets/nodos de `a11y --json` a 360, 390 y 1440 px contra `artifacts/baseline/axe-<ruta>-<viewport>.json`, hay cero violaciones nuevas por regla+nodo. Mismo orden de comprobación a 1440 px.

- [ ] **Step 6: Commit**

```bash
git add sections templates assets
git commit -m "fix: corrige recorrido de colecciones"
```

---

### Task 3: Catálogo móvil y tarjetas de producto

**Files:**
- Modify: `sections/main-collection.liquid`
- Modify: snippet de tarjeta identificado en la Tarea 0.
- Modify: `assets/theme.css`
- Modify: `assets/theme.js`
- Test: `/collections/all` y `/collections/arras` en preview.

**Interfaces:**
- Consumes: colecciones y tokens anteriores.
- Produces: `.collection-toolbar`, `.filter-panel`, `.product-card__title`, `.product-card__meta`.
- Preserves: parámetros nativos `filter.*`, `sort_by` y `page`; no crear un backend de filtros. Con el catálogo actual de 31 productos, una página de 50 permite excluir addons y calcular el recuento sin desincronizar páginas; si una colección supera 50, se requiere una colección nativa que ya excluya addons antes de mantener este patrón.

- [ ] **Step 1: Comprobar el problema de jerarquía inicial**

A 390 × 844, medir en la copia base:

```javascript
JSON.stringify({
  firstProductTop: document.querySelector('.product-card')?.getBoundingClientRect().top,
  viewport: innerWidth,
  scrollWidth: document.documentElement.scrollWidth
})
```

Expected antes: el primer producto queda por debajo de la primera pantalla útil con los filtros abiertos; `scrollWidth === 390`.

- [ ] **Step 2: Hacer filtros compactos sin romper URLs**

Sustituir el `div.crumb` por `{% render 'breadcrumbs', current_title: collection.title %}` y mantener un solo H1.

Reutilizar el formulario nativo. En móvil, mostrar botones `Filtrar` y `Ordenar`; el panel contiene los filtros existentes, `Limpiar` y `Aplicar filtros`. Como el envío es GET estático, no prometer un recuento `Ver N modelos` antes de recargar. Mantener los parámetros actuales en la URL.

Mostrar cada filtro activo como chip removible usando `url_to_remove` de su objeto `filter_value` o `filter` nativo; precio y disponibilidad conservan sus parámetros al quitar otros chips. El panel debe usar `<dialog>` si el tema ya lo utiliza; en caso contrario, un contenedor con `role="dialog"`, `aria-modal="true"`, foco atrapado, Escape y retorno de foco al botón. No añadir una librería.

- [ ] **Step 3: Simplificar tarjetas sin cambiar catálogo**

Para los títulos actuales, separar el descriptor de acabado del nombre principal:

```liquid
{% assign title_parts = product.title | split: ' · ' %}
{% assign card_title = title_parts[0] | remove: 'Arras Matrimoniales ' | remove: 'Estuche ' %}
{% if card_title == blank %}{% assign card_title = product.title %}{% endif %}
<h2 class="product-card__title">{{ card_title }}</h2>
{% if title_parts[1] != blank %}
  <p class="product-card__meta">{{ title_parts[1] }}</p>
{% endif %}
```

Mantener el título completo en el nombre accesible del enlace. La Tarea 0 valida que todos los títulos siguen el patrón o que el fallback conserva el original.

Usar `paginate collection.products by 50` para el total actual verificado de 31. Dentro de esa página, omitir `addon-placa` y calcular `visible_count` incrementando solo por tarjetas efectivamente renderizadas. Hacer ese preconteo antes de imprimir el encabezado y usar `visible_count == 0` para el estado vacío del catálogo. Así el recuento y la retícula no se desincronizan. Si una colección supera 50, detener este patrón y crear/configurar primero una colección nativa sin addons; no ocultar tarjetas de forma parcial por página. (La exclusión de `addon-placa` y el estado vacío en búsqueda se implementan y verifican únicamente en la Tarea 4, Pasos 5 y 7.)

Estado de carga de filtros: al enviar `Aplicar filtros` o `Limpiar`, marcar el panel con `aria-busy="true"`, deshabilitar los botones y mostrar `Aplicando filtros…` hasta que la página recargue; los chips se quitan con enlace normal y el mismo estado.

- [ ] **Step 4: Aplicar retícula y legibilidad**

Dos columnas móviles, imágenes con proporción consistente, título de 14–15 px y precio visible. Escritorio de tres columnas si la imagen conserva suficiente detalle; no cuatro si obliga a reducir el texto. En escritorio añadir contenido breve del set y disponibilidad; no ocultar agotados. Mantener `loading="lazy"` bajo el primer viewport y dimensiones explícitas; ninguna imagen del catálogo lleva `fetchpriority="high"`.

- [ ] **Step 5: Verificar filtros, vacío, addon y responsive**

```bash
shopify theme check --path . --fail-level error
agent-browser --session tgw-work open "$WORK_PREVIEW_ORIGIN/collections/all"
agent-browser --session tgw-work eval "window.Shopify?.theme?.id === Number('$WORK_THEME_ID')"
agent-browser --session tgw-work set viewport 360 800
agent-browser --session tgw-work a11y --json > artifacts/task3-collection-all-360.json
agent-browser --session tgw-work set viewport 390 844
agent-browser --session tgw-work a11y --json > artifacts/task3-collection-all-390.json
agent-browser --session tgw-work set viewport 1440 1000
agent-browser --session tgw-work a11y --json > artifacts/task3-collection-all-1440.json
```

Expected: primer producto más alto que en la línea base; no aparece `Personalización de placa` ni huecos en la retícula; `visible_count` coincide con las tarjetas; filtros sobreviven recarga y cada chip se quita individualmente; una combinación sin resultados muestra vacío + `Limpiar`; 360/390 px sin overflow; teclado abre/cierra panel y devuelve foco; al aplicar filtros el panel muestra `Aplicando filtros…` con `aria-busy`; cero violaciones axe nuevas por regla+nodo a 360, 390 y 1440 px al comparar IDs de regla y targets/nodos contra `artifacts/baseline/axe-collection-all-<viewport>.json`.

- [ ] **Step 6: Commit**

```bash
git add sections snippets assets
git commit -m "feat: simplifica catalogo movil"
```

---

### Task 4: Ficha de producto y variantes

**Files:**
- Modify: `sections/main-product.liquid`
- Modify: secciones/snippets de búsqueda, predictivo y recomendaciones identificados en la Tarea 0.
- Modify: `assets/theme.css`
- Modify: `assets/theme.js` o el script de variantes encontrado dentro de `main-product.liquid`
- Modify: `assets/placa.css`
- Modify: `assets/placa.js` solo si cambia un selector que consume o falta el vínculo `_placa_pair_id`.
- Modify: `snippets/shipping-promise.liquid` solo si hace falta contexto de producto.
- Test: ficha Caoba, una ficha con dos opciones, búsqueda y `/products/personalizacion-placa`.

**Interfaces:**
- Consumes: JSON de variantes ya presente con `options`, `available`, `price` y `media`.
- Consumes: `shipping-promise.liquid` y el modelo de personalización auditado en la Tarea 0.
- Produces: `optionValueAvailable(variants, optionIndex, value)` y `syncStickyBuyVisibility()`.
- Preserves: formulario `/cart/add`, botón dinámico de pago, galería, zoom y propiedades de personalización.

- [ ] **Step 1: Reproducir disponibilidad incorrecta y sticky simultáneo**

En Caoba sin cambios:

```javascript
JSON.stringify({
  centenarioDisabled: [...document.querySelectorAll('.vchip')].find(b=>b.innerText==='Centenario')?.disabled,
  stickyPosition: getComputedStyle(document.querySelector('.stickyM')).position,
  mainCtaTop: document.querySelector('.cta-buy').getBoundingClientRect().top
})
```

Expected antes: Centenario `false`, sticky `fixed`, barra visible aunque el CTA principal esté en pantalla.

- [ ] **Step 2: Evitar deadlock en productos multi-opción**

Un valor solo se deshabilita si está agotado en **todas** las combinaciones, sin fijar las otras opciones seleccionadas:

```javascript
function optionValueAvailable(variants, optionIndex, value) {
  return variants.some(variant =>
    variant.available && variant.options[optionIndex] === value
  );
}
```

Al sincronizar cada opción, asignar `button.disabled = !available`, clase `vchip--sold-out` y nombre accesible `${value} — agotado` **solo cuando `!available`**; no etiquetar como agotado un valor disponible. La selección de dos valores que no forman una variante disponible muestra `Esta combinación no está disponible` y deshabilita compra, sin cambiar silenciosamente a otra variante. Así, en un producto con dos opciones donde existan `Virgen+Madera` y `Centenario+Vidrio` disponibles, estar en `Virgen+Madera` no impide navegar a `Centenario+Vidrio` (mientras que en un producto de 1 opción como Caoba, donde `Centenario` no tiene variantes disponibles, `Centenario` sí queda deshabilitado/agotado).

Repetir la misma comprobación en Liquid para el primer render: un valor solo recibe `disabled` si ninguna variante disponible lo contiene. No depender de JS para mostrar el estado inicial ni aceptar un flash de opciones agotadas.

Si la primera carga llega con `?variant=<id>` y esa variante está agotada (`product.selected_variant.available == false`), Liquid renderiza en el servidor el mensaje `Esta opción está agotada. Elige otro diseño.` junto al selector, con `role="status"`, el CTA y `.shopify-payment-button` deshabilitados y `.stickyM` sin renderizar; no se cambia a otra variante.

- [ ] **Step 3: Convertir opciones en decisiones visuales y completar el layout**

Sustituir el `div.crumb` condicionando `current_collection` para no pasarlo cuando el producto tiene el tag `addon-placa`:

```liquid
{% assign breadcrumb_collection = nil %}
{% unless product.tags contains 'addon-placa' %}
  {% assign breadcrumb_collection = collection %}
{% endunless %}
{% render 'breadcrumbs', current_title: product.title, current_collection: breadcrumb_collection %}
```

(`collection` solo existe cuando se llega desde una colección y el producto no contiene `addon-placa`; si no, el snippet muestra `Inicio › Producto`) y mantener un solo H1. La foto principal de producto lleva `loading="eager"` y `fetchpriority="high"`; las demás imágenes de la galería y las relacionadas no.

Usar la imagen de la variante cuando exista, con nombre y estado. Al elegir una combinación disponible, actualizar foto, precio, variante oculta, URL y disponibilidad usando la lógica actual. Si `matchingVariant == null`, no leer sus campos, no escribir `?variant=undefined` ni conservar el ID anterior: ocultar/deshabilitar también `.shopify-payment-button` hasta que exista una combinación disponible. En escritorio, galería 60% y compra 40% sticky dentro de su columna; `Comprar ahora` queda secundario y `Contenido del set` conserva sus especificaciones. En tarjetas relacionadas mostrar disponibilidad y contenido breve del set.

- [ ] **Step 4: Mostrar sticky solo después de superar el CTA y nunca sobre footer o agotados**

Mantener tres estados: `ctaPassed`, `footerVisible` y `variantAvailable`. El CTA solo cuenta como superado cuando no intersecta y su `boundingClientRect.top < 0`:

Renderizar `.stickyM` con atributo `hidden` en Liquid. Inicializar disponibilidad desde la variante seleccionada, no asumir `true`:

```javascript
const productVariants = JSON.parse(document.querySelector('[data-product-variants]').textContent);
const currentVariant = productVariants.find(variant =>
  variant.id === Number(document.querySelector('input[name="id"]').value)
);
let ctaPassed = false;
let footerVisible = false;
let variantAvailable = currentVariant?.available === true;

function syncStickyBuyVisibility() {
  const sticky = document.querySelector('.stickyM');
  if (!sticky) return;
  sticky.hidden = !ctaPassed || footerVisible || !variantAvailable;
}
```

`data-product-variants` identifica el JSON existente auditado en la Tarea 0; si el tema usa otro ID, se conserva ese en lugar de duplicar el JSON. Un `IntersectionObserver` para `.cta-buy` actualiza `ctaPassed`; otro para `footer` actualiza `footerVisible`; ambos llaman a `syncStickyBuyVisibility()`. Al cambiar variante, actualizar `variantAvailable`, texto `Agotado`, `disabled` y visibilidad de `.shopify-payment-button`, CTA principal y sticky. Añadir `.stickyM[hidden] { display: none; }`, espacio inferior y `env(safe-area-inset-bottom)`. La barra llama a `form.requestSubmit()` para ejecutar los listeners de `placa.js`; no usa `form.submit()` ni se renderiza para `addon-placa`.

- [ ] **Step 5: Impedir compra independiente de placa en todas las entradas**

En la plantilla de producto, antes del formulario:

```liquid
{% if product.tags contains 'addon-placa' %}
  <p>La placa se personaliza desde la ficha de un estuche compatible.</p>
  <a href="{{ routes.all_products_collection_url }}">Elegir un estuche</a>
{% else %}
  <!-- Formulario y personalización existentes, sin duplicar su marcado -->
{% endif %}
```

Esta tarea es el único lugar donde se implementa la exclusión de `addon-placa` en resultados de búsqueda, búsqueda predictiva y recomendaciones identificados en la Tarea 0 (la Tarea 3 solo la aplica en la retícula de catálogo). En la lista de resultados de búsqueda aplicar el mismo preconteo de resultados visibles excluyendo `addon-placa` antes de imprimir el encabezado. Para búsqueda sin resultados (`search.performed` y 0 resultados visibles, incluido el caso en que solo coincide `addon-placa`), mostrar `No encontramos resultados para «{{ search.terms }}»`, sugerir revisar la ortografía y enlazar a `routes.all_products_collection_url`. No renderizar `.stickyM`, compra dinámica ni recomendaciones de compra para el addon. No desactivar el producto en Shopify ni romper su alta desde productos compatibles. La prevención de placa huérfana en carrito se implementa en la Tarea 5.

- [ ] **Step 6: Integrar envío, devoluciones y personalización sin rodear WebMCP**

Renderizar `shipping-promise.liquid` junto al CTA. Aplicar tokens a `placa.css` sin cambiar campos, precio ni reglas salvo el vínculo `_placa_pair_id` necesario. Probar configuración, cambio de variante y payload local de personalización.

Las acciones de carrito se ejecutan solo si WebMCP soporta las propiedades requeridas. Si no las soporta, no automatizar el alta con controles de página ni declarar la prueba completa: dejar evidencia del payload y de la compra personalizada pendiente para la aceptación de David antes de publicar. Vaciar cualquier carrito de prueba con WebMCP en la misma sesión.

- [ ] **Step 7: Verificar todos los estados**

```bash
shopify theme check --path . --fail-level error
# 1) Verificación de HTML crudo del servidor (sin ejecutar JavaScript) para variante agotada:
curl -sS "$WORK_PREVIEW_ORIGIN/products/arras-matrimoniales-bano-oro-24k-caoba-boda-wedding-unity-coins?variant=<ID_CENTENARIO_AGOTADO>" -o artifacts/task4-soldout.html && python3 - artifacts/task4-soldout.html <<'PY'
import re
import sys

html = open(sys.argv[1], encoding="utf-8").read()
assert re.search(r'role=["\']status["\']', html) and "Esta opción está agotada" in html, (
    "falta mensaje de variante agotada o role=status en el HTML del servidor"
)
assert re.search(
    r'<(?:button|input)[^>]*(?:class=["\'][^"\']*\bcta-buy\b[^"\']*["\'][^>]*\bdisabled\b|\bdisabled\b[^>]*class=["\'][^"\']*\bcta-buy\b)',
    html,
), "CTA .cta-buy no viene deshabilitado en el HTML del servidor"
assert not re.search(r'class=["\'][^"\']*\bstickyM\b', html), (
    ".stickyM no debe renderizarse en el HTML del servidor para variante agotada"
)
print("OK: variante agotada renderizada desde HTML del servidor sin JS")
PY
# 2) Verificación interactiva, búsqueda y accesibilidad en navegador:
agent-browser --session tgw-work open "$WORK_PREVIEW_ORIGIN/"
agent-browser --session tgw-work eval "window.Shopify?.theme?.id === Number('$WORK_THEME_ID')"
agent-browser --session tgw-work open "$WORK_PREVIEW_ORIGIN/products/arras-matrimoniales-bano-oro-24k-caoba-boda-wedding-unity-coins"
agent-browser --session tgw-work eval "window.Shopify?.theme?.id === Number('$WORK_THEME_ID')"
agent-browser --session tgw-work set viewport 360 800
agent-browser --session tgw-work a11y --json > artifacts/task4-product-caoba-360.json
agent-browser --session tgw-work set viewport 390 844
agent-browser --session tgw-work a11y --json > artifacts/task4-product-caoba-390.json
agent-browser --session tgw-work set viewport 1440 1000
agent-browser --session tgw-work a11y --json > artifacts/task4-product-caoba-1440.json
agent-browser --session tgw-work open "$WORK_PREVIEW_ORIGIN/products/arras-matrimoniales-bano-oro-24k-caoba-boda-wedding-unity-coins?variant=<ID_CENTENARIO_AGOTADO>"
agent-browser --session tgw-work eval "window.Shopify?.theme?.id === Number('$WORK_THEME_ID')"
agent-browser --session tgw-work eval 'JSON.stringify({msg:document.querySelector("[role=status]")?.innerText,cta:document.querySelector(".cta-buy")?.disabled,sticky:!!document.querySelector(".stickyM"),hi:document.querySelector("img[fetchpriority=high]")?.currentSrc})'
agent-browser --session tgw-work open "$WORK_PREVIEW_ORIGIN/search?q=zzzzzz"
agent-browser --session tgw-work eval "window.Shopify?.theme?.id === Number('$WORK_THEME_ID')"
agent-browser --session tgw-work snapshot -c
agent-browser --session tgw-work open "$WORK_PREVIEW_ORIGIN/search?q=placa"
agent-browser --session tgw-work eval "window.Shopify?.theme?.id === Number('$WORK_THEME_ID')"
agent-browser --session tgw-work snapshot -c
```

Expected: en Caoba (1 opción), `Centenario` aparece deshabilitado/agotado y `Virgen Busto` seleccionable; aparte, en un producto con dos opciones donde exista una combinación disponible con `Centenario` (p. ej. `Centenario+Vidrio` disponible y `Virgen+Madera` disponible), pasar de `Virgen+Madera` a `Centenario+Vidrio` sigue siendo navegable sin deadlock; una combinación inexistente explica y bloquea CTA, sticky y `.shopify-payment-button` sin conservar variante anterior; sticky empieza oculto, aparece solo después de superar el CTA y se oculta junto al footer o con variante agotada; `requestSubmit()` ejecuta el flujo auditado de `placa.js`; placa directa sin formulario, sticky, miga de colección ni resultados de búsqueda; `/search?q=zzzzzz` y una búsqueda donde solo coincida `addon-placa` muestran el estado vacío `No encontramos resultados para «…»` con sugerencia de ortografía y enlace al catálogo; el `curl` previo al navegador demuestra que con `?variant=<ID_CENTENARIO_AGOTADO>` el mensaje `Esta opción está agotada` con `role="status"`, el CTA deshabilitado y la ausencia de `.stickyM` vienen en el HTML crudo del servidor sin ejecutar JavaScript, y el navegador confirma CTA y pago rápido bloqueados sin cambiar de variante; solo la foto principal lleva `fetchpriority=high`; migas `Inicio › Colección › Producto` al llegar desde una colección (salvo `addon-placa`) e `Inicio › Producto` en acceso directo; 360/390/1440 sin overflow y cero violaciones axe nuevas por regla+nodo al comparar IDs de regla y targets/nodos contra `artifacts/baseline/axe-product-caoba-<viewport>.json`.

- [ ] **Step 8: Commit**

```bash
git add sections snippets assets
git commit -m "feat: clarifica variantes y compra de producto"
```

---

### Task 5: Carrito coherente y accesible

**Files:**
- Modify: sección principal de carrito identificada en la Tarea 0.
- Modify: `sections/cart-drawer.liquid`
- Modify: `assets/theme.css`
- Modify: `assets/theme.js` si el drawer comparte actualizaciones.
- Modify: `assets/placa.js` solo si la Tarea 0 confirma que falta el vínculo `_placa_pair_id`.
- Test: `/cart` y drawer en preview, mercado MX y un mercado no MX mediante el selector nativo documentado en la Tarea 0.

**Interfaces:**
- Consumes: `shipping_mx_amount`, `shipping-promise.liquid` y el vínculo de personalización definido en la Tarea 0.
- Produces: `.cart-summary__total-estimate` solo para MXN/MX; IDs `cart-quantity-*` y `drawer-quantity-*` sin colisiones.
- Produces: estado `orphan_addon` que bloquea compra si la placa no tiene estuche padre.

- [ ] **Step 1: Mantener la regresión de cantidad**

En un carrito temporal con una variante disponible, ejecutar `agent-browser a11y --json`. Expected antes: violación `label` en el input de cantidad. Vaciar con WebMCP en esa misma sesión antes de seguir y confirmar `get_cart` en 0.

- [ ] **Step 2: Etiquetar cantidad en página y drawer sin duplicar IDs**

En la página principal, conservar el formato del campo de cantidad (`name`, `data-*`) que ya usa el tema exportado en lugar de forzar `updates[key]`; `{{ existing_quantity_name }}` representa ese valor existente que la Tarea 0 registra:

```liquid
<label class="visually-hidden" for="cart-quantity-{{ item.key }}">
  Cantidad para {{ item.product.title }}{% if item.variant.title != 'Default Title' %}, {{ item.variant.title }}{% endif %}
</label>
<input id="cart-quantity-{{ item.key }}" type="number" name="{{ existing_quantity_name }}" value="{{ item.quantity }}" min="0">
```

En el drawer usar el mismo marcado con prefijo `drawer-quantity-`, y conservar igualmente el `name` que ya espere su JavaScript exportado (`updates[]` o `updates[key]`); no forzar ningún formato. En JavaScript usar `document.getElementById(inputId)`, nunca `querySelector` con `item.key` sin escapar. Los botones de suma/resta y el input tienen objetivos táctiles de al menos 44 × 44 px. Mostrar propiedades de placa junto al producto sin exponer claves internas.

- [ ] **Step 3: Impedir placa huérfana cuando sea un segundo line item**

Si la Tarea 0 confirma que `addon-placa` es un segundo item, extraer el identificador iterando las propiedades, no con acceso por punto:

```liquid
{% assign orphan_addon = false %}
{% for item in cart.items %}
  {% if item.product.tags contains 'addon-placa' %}
    {% assign pair_id = '' %}
    {% for property in item.properties %}
      {% if property.first == '_placa_pair_id' %}
        {% assign pair_id = property.last %}
      {% endif %}
    {% endfor %}
    {% assign parent_found = false %}
    {% if pair_id != blank %}
      {% for parent in cart.items %}
        {% unless parent.product.tags contains 'addon-placa' %}
          {% for parent_property in parent.properties %}
            {% if parent_property.first == '_placa_pair_id' and parent_property.last == pair_id %}
              {% assign parent_found = true %}
            {% endif %}
          {% endfor %}
        {% endunless %}
      {% endfor %}
    {% endif %}
    {% unless parent_found %}
      {% assign orphan_addon = true %}
    {% endunless %}
  {% endif %}
{% endfor %}
```

Si `orphan_addon`, mostrar `La placa necesita un estuche compatible`, deshabilitar el checkout normal y **no renderizar `content_for_additional_checkout_buttons`** (omitir el bloque `{% if additional_checkout_buttons %}{{ content_for_additional_checkout_buttons }}{% endif %}`) en página o drawer. Si la personalización vive como propiedades del mismo item, no crear esta validación. Estado de error del drawer: si la petición falla (red caída) o el repintado de la sección devuelve error o respuesta vacía, no tocar el DOM actual; mostrar `No pudimos actualizar tu carrito. Intenta de nuevo.` con `role="alert"` y botón `Reintentar`, restaurar las cantidades previas y dejar el checkout deshabilitado hasta que un repintado correcto confirme el estado. Cada actualización AJAX del drawer vuelve a renderizar esta comprobación y el desglose MX/MXN mediante Section Rendering API o la ruta de secciones ya existente; no basta con actualizar cantidades en el cliente.

- [ ] **Step 4: Mostrar desglose solo con país, moneda y carrito compatibles**

Normalizar primero `shipping_mx` para evitar comparaciones con `nil`. La condición completa es `localization.country.iso_code == 'MX' and cart.currency.iso_code == 'MXN' and cart.item_count > 0 and cart.requires_shipping and shipping_mx > 0`. Tanto este desglose como `{% render 'shipping-promise' %}` en `sections/main-cart.liquid` y `sections/cart-drawer.liquid` se renderizan únicamente dentro de `{% if cart.item_count > 0 %}` para que el carrito vacío nunca muestre texto de envío:

```liquid
{% assign shipping_mx = settings.shipping_mx_amount | plus: 0 %}
{% if cart.item_count > 0 %}
  {% if localization.country.iso_code == 'MX' and cart.currency.iso_code == 'MXN' and cart.requires_shipping and shipping_mx > 0 %}
    {% assign shipping_cents = shipping_mx | times: 100 %}
    {% assign estimated_total = cart.total_price | plus: shipping_cents %}
    <p>Subtotal: {{ cart.total_price | money }}</p>
    <p>Envío Express: ${{ shipping_mx }} MXN</p>
    <p>Total estimado: {{ estimated_total | money }}</p>
    <p>El importe final se confirma antes de pagar.</p>
  {% else %}
    <p>El envío se calcula según el destino antes de pagar.</p>
  {% endif %}
  {% render 'shipping-promise' %}
{% endif %}
```

Como carrito y subtotal ya están en MXN dentro de la condición, el total puede usar `money`; el envío permanece literal en MXN. No usar $199 para EE. UU. ni convertir moneda manualmente. Aplicar la misma condición al drawer o enlazar a `/cart` para el desglose completo.

- [ ] **Step 5: Ajustar jerarquía visual de página y drawer**

`Ir a pagar` domina; `Actualizar` es secundario. Añadir `Seguir viendo arras` a `/collections/arras`. Mantener el botón de checkout como acción del comprador; las pruebas no lo pulsan. El drawer recibe foco, cierra con Escape, devuelve foco y no tapa los controles de cantidad.

- [ ] **Step 6: Verificar página, drawer, moneda y vaciado**

Antes de abrir `/cart`, poblar un carrito temporal en esta misma sesión `tgw-work` mediante WebMCP con una variante disponible (p. ej. Caoba — Virgen Busto) para que `/cart` y el drawer muestren el input de cantidad, su `label` y el desglose de envío MX/MXN:

```bash
shopify theme check --path . --fail-level error
agent-browser --session tgw-work open "$WORK_PREVIEW_ORIGIN/"
agent-browser --session tgw-work eval "window.Shopify?.theme?.id === Number('$WORK_THEME_ID')"
# Poblar carrito temporal mediante WebMCP en la sesión tgw-work con una variante disponible antes de abrir /cart
agent-browser --session tgw-work open "$WORK_PREVIEW_ORIGIN/cart"
agent-browser --session tgw-work eval "window.Shopify?.theme?.id === Number('$WORK_THEME_ID')"
agent-browser --session tgw-work set viewport 360 800
agent-browser --session tgw-work a11y --json > artifacts/task5-cart-360.json
agent-browser --session tgw-work set viewport 390 844
agent-browser --session tgw-work a11y --json > artifacts/task5-cart-390.json
agent-browser --session tgw-work set viewport 1440 1000
agent-browser --session tgw-work a11y --json > artifacts/task5-cart-1440.json
agent-browser --session tgw-work set offline on
```

Con el carrito temporal aún poblado y la red cortada (`set offline on`), cambiar una cantidad en el drawer y comprobar el mensaje de error (`No pudimos actualizar tu carrito. Intenta de nuevo.`), cantidades conservadas y checkout bloqueado; después ejecutar `agent-browser --session tgw-work set offline off`. Al terminar, vaciar el carrito temporal mediante WebMCP en esa misma sesión, confirmar con `get_cart` que quedan `0` artículos y comprobar en `/cart` vacío que no aparece texto de envío ni `shipping-promise.liquid`.

Expected: cero violaciones `label` ni IDs duplicados; MX/MXN muestra subtotal + envío + total estimado; el mercado no-MX seleccionado con el mecanismo nativo no muestra cifra inventada; un ajuste de envío vacío no imprime `$0` ni error Liquid; carrito vacío no muestra texto de envío (tampoco `shipping-promise.liquid`); quitar el estuche recalcula drawer y marca la placa huérfana, bloqueando checkout normal y acelerado; la placa vinculada conserva `_placa_pair_id`; con la red cortada el drawer muestra `No pudimos actualizar tu carrito`, conserva las cantidades y bloquea el checkout; el mismo mensaje aparece si el repintado de la sección falla; cero violaciones axe nuevas por regla+nodo a 360, 390 y 1440 px al comparar IDs de regla y targets/nodos contra `artifacts/baseline/axe-cart-<viewport>.json`; carrito vaciado mediante `get_cart`/WebMCP en la misma sesión y confirmado en 0.

Seguimiento de bajo riesgo: los carritos ya existentes con una placa sin `_placa_pair_id` quedarán marcados como incompletos (placa huérfana) al publicar. No se migran; se anota para vigilar tras la publicación.

- [ ] **Step 7: Commit**

```bash
git add sections assets
git commit -m "fix: aclara resumen y cantidad del carrito"
```

---

### Task 6: Revisión integral, aceptación y entrega para publicación

**Files:**
- Modify: solo regresiones demostradas en las tareas anteriores.
- Test: `artifacts/final/` local, no versionado.

**Interfaces:**
- Produces: diff completo, matriz de aceptación, capturas antes/después, resultados de Theme Check/axe y enlace de preview para David.

- [ ] **Step 1: Ejecutar controles estáticos y diff**

```bash
shopify theme check --path . --fail-level error
git diff --check "$BASE_COMMIT"..HEAD
git status --short
```

Expected: Theme Check sin errores introducidos, diff sin whitespace errors y árbol limpio tras commit. Los errores preexistentes registrados en la Tarea 0 quedan visibles en el PR; no se ocultan ni se corrigen como trabajo fuera del alcance.

- [ ] **Step 2: Ejecutar recorrido real completo en preview**

Con `agent-browser set viewport 360 800`, `390 844`, `1280 800` y `1440 1000`, validando `Shopify.theme.id === Number(WORK_THEME_ID)` antes de cada página:

1. Portada → Ver catálogo → filtro → producto disponible.
2. Variante agotada → variante disponible → personalización compatible → carrito solo si WebMCP soporta sus propiedades; si no, evidencia de UI/payload y aceptación manual de David antes de publicar.
3. Cantidad y total estimado MX → vaciar con WebMCP.
4. `/collections` → Arras; Accesorios permanece `Próximamente`.
5. Placa directa → CTA a elegir estuche, sin compra.
6. Menú, galería, zoom, filtros y drawer con teclado.

Expected: todos los pasos soportados funcionan en las URLs reales de preview, no solo en archivos locales. Una limitación de WebMCP queda explícita y nunca se sustituye por formularios o llamadas AJAX prohibidas.

- [ ] **Step 3: Ejecutar accesibilidad y regresión visual**

```bash
agent-browser --session tgw-work a11y --json
agent-browser --session tgw-work errors
agent-browser --session tgw-work console
```

Repetir a 360, 390 y 1440 px (`set viewport`), comparando los IDs de regla y targets/nodos de `a11y --json` contra `artifacts/baseline/axe-<ruta>-<viewport>.json` (con el comparador por `regla + nodo` de la Tarea 0, Paso 4, nunca solo por conteo numérico), en `/`, `/collections`, `/collections/all`, `/collections/arras`, Caoba, producto con dos opciones, placa directa y carrito. Expected: cero violaciones confirmadas nuevas por regla+nodo; el carrito corrige `label`; consola sin errores nuevos. Comparar capturas antes/después y revisar que no haya texto tapado por sticky.

- [ ] **Step 4: Comparar rendimiento bajo las mismas condiciones**

Usar el mismo navegador, viewport y perfil de red para base y candidato. Registrar LCP, CLS, FCP y TTFB con `agent-browser vitals --json`; no presentar la corrida local sin throttling como dato de campo. Expected: CLS no empeora y no hay recursos duplicados nuevos.

- [ ] **Step 5: Revisión independiente y aceptación de David**

Entregar al revisor el diff completo, especificación, matriz de fallos, salidas reales y capturas. Atender P0/P1 según la política del proyecto; anotar P2. Después entregar a David el preview y esta aceptación resumida:

- Identidad conservada.
- Enlaces y colecciones corregidos.
- Catálogo móvil simplificado.
- Variantes/agotados y sticky verificados.
- Personalización independiente bloqueada y flujo compatible intacto.
- Carrito accesible y desglose MX correcto.
- Sin cambios en productos, precios, stock, checkout ni tema activo.

- [ ] **Step 6: Publicar solo con autorización separada**

Con el visto bueno explícito, el coordinador registra el tema activo actual como `ROLLBACK_THEME_ID`. Antes de publicar, valida variables y árbol limpio, extrae todo el tema base y compara recursivamente contra una descarga nueva del vivo:

```bash
: "${BASE_COMMIT:?BASE_COMMIT vacío}"
: "${WORK_THEME_ID:?WORK_THEME_ID vacío}"
: "${ROLLBACK_THEME_ID:?ROLLBACK_THEME_ID vacío}"
test "$WORK_THEME_ID" != "$ROLLBACK_THEME_ID"
test -z "$(git status --porcelain)"
ARTIFACT_RUN="artifacts/publish-$(date +%Y%m%d%H%M%S)"
mkdir -p "$ARTIFACT_RUN/base" "$ARTIFACT_RUN/live"
git archive "$BASE_COMMIT" layout assets config locales sections snippets templates | tar -x -C "$ARTIFACT_RUN/base"
if git cat-file -e "$BASE_COMMIT:blocks" 2>/dev/null; then
  git archive "$BASE_COMMIT" blocks | tar -x -C "$ARTIFACT_RUN/base"
fi
shopify theme pull --store=0uv3ny-cr.myshopify.com --live --path "$ARTIFACT_RUN/live"
diff -ru "$ARTIFACT_RUN/base" "$ARTIFACT_RUN/live"
```

Expected: el diff recursivo no muestra cambios externos, incluidos archivos nuevos en vivo, secciones, layout, locales, snippets, assets y blocks. Si aparece una diferencia, detener antes de publicar y reconciliarla; no sobrescribirla. Detener el proceso `tools/push-preview.sh --dev`, ejecutar una última vez `tools/push-preview.sh` y después publicar:

```bash
shopify theme publish --store=0uv3ny-cr.myshopify.com --theme "$WORK_THEME_ID" --force
shopify theme list --store=0uv3ny-cr.myshopify.com --json
```

Expected: `WORK_THEME_ID` queda como tema activo. Inmediatamente verifica portada, producto y carrito publicados en `https://myglamwedding.com`. Si una comprobación falla, detiene y ejecuta la reversa autorizada:

```bash
shopify theme publish --store=0uv3ny-cr.myshopify.com --theme "$ROLLBACK_THEME_ID" --force
```

No esperar horas ni dejar watchers; las comprobaciones posteriores son la compuerta.

## Encargo operativo posterior al plan

1. Coordinador: obtiene acceso, crea rama/worktree independiente y ejecuta la Tarea 0.
2. Revisor del plan: modelo distinto al implementador revisa este plan y la especificación antes del código; máximo 3 rondas y solo P0/P1 bloquea.
3. Implementador: ejecuta una tarea por vez, muestra fallo antes/pase después y no salta compuertas.
4. Revisor de bloques: revisa comportamiento y diff; cada tarea queda en estado verificable.
5. Auditor final: modelo distinto revisa todo el diff contra el commit base.
6. David: aprueba diseño y publicación. Sin esa aprobación, el resultado permanece como preview no publicado.
