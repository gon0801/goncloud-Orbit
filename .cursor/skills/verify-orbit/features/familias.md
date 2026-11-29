# Familias (`/familias`)

Organiza productos en familias y subfamilias de dos niveles. La fábrica usa esa clasificación; crear y asignar exige token de escritura.

Desde el bloque 6A la pantalla usa el selector de plataforma compartido del bloque 1 (**una plataforma por vista**: rail de 190 px en escritorio, hoja inferior en móvil) y dos vistas conmutables como el mockup: `Productos` (por omisión) y `Árbol de familias` (`?vista=arbol`). El estilo propio vive en `/static/css/familias.css` (incluido por `{% block estilos %}`); cero CSS/JS inline por la CSP `default-src 'self'`.

## Sub-features

- `familias-nav` entra desde Resumen por `Catálogo` y después `Familias` en `nav.subnavegacion`. El padre del sidebar usa `aria-current="true"`; `/familias` en la subnavegación y `Catálogo` dentro de `nav#nav-mas` usan `aria-current="page"`.
- `familias-selector` `section.selector-plataforma`: cada opción enlaza a `/familias?plataforma=<id>` conservando `q` y `sin_familia`; la plataforma visible marca `aria-current="page"`.
- `familias-resumen` conserva `section.catalogo-resumen.superficie[aria-labelledby="h-familias"]` y muestra el conteo de productos de la vista, las familias y subfamilias, y el recordatorio de que la fábrica toma el tipo de producto de aquí.
- `familias-vistas` alterna `#vista-productos` y `#vista-arbol` con `nav.familias-vistas button[data-vista-familias]` (escritorio) y `select[data-vista-movil]` (móvil). El servidor decide la vista inicial con `?vista=`; el JS solo conmuta `hidden` y `aria-pressed`.
- `familias-arbol` usa `table#familias-arbol` y `tr[data-familia-id]`; las subfamilias llevan el chip de nivel y el nombre del padre. Sin filas dice `Sin familias en esta plataforma. Crea la primera abajo.`
- `familias-productos` conserva `form#familias-filtros` (búsqueda y `sin_familia`, con `plataforma` como campo oculto para conservar la vista), `table#familias-productos`, `tr[data-producto-id]` y `.familias-check`. Sin coincidencias dice `Sin productos para este filtro.`
- `familias-movil`: a 390 px las filas de productos muestran nombre y ventas en la primera línea y SKU/familia en la segunda; el árbol muestra nombre y productos arriba, ventas y meta abajo y el origen en una tercera línea. No hay overflow horizontal del documento.
- `familias-escritura` mantiene `#familias-token` (en el formulario de asignación), `form#familias-crear`, `form#familias-asignar` y `/static/js/familias.js`; ambos formularios viven bajo `details.detalle-progresivo` y piden su token de escritura dentro del propio formulario. El formulario de creación usa `#familias-token-crear`. No se envían en el baseline.

## Driving it with curl

```bash
curl -sS "$BASE/"
curl -sS "$BASE/familias?plataforma=amazon_mx"
curl -sS "$BASE/familias?plataforma=amazon_us&vista=arbol"
curl -sS "$BASE/familias?plataforma=amazon_mx&sin_familia=1&q=collar"
```

Con `doctor` verde responden 200. No existe un JSON gemelo de lectura: el HTML se alimenta directamente de `app/familias.py` (`arbol` y `productos`). Las rutas `/api/familias` son de escritura, no sustitutos de esa lectura. `?vista=arbol` abre la vista del árbol y `?plataforma=` elige el canal sin perder `q` ni `sin_familia`.

## Operaciones prohibidas en baseline

No envíes `POST /api/familias` ni `POST /api/familias/asignar`: crean familias o cambian productos y exigen `x-orbit-token`. Los filtros GET sí forman parte del recorrido de lectura.
