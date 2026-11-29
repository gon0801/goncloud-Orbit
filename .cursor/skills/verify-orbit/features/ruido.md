# Detalle de ciclos (`/ruido`)

El H1 y el H2 visibles dicen «Detalle de ciclos». Detalla decisiones y abstenciones por ciclo, la reducción de pujas en 90 días y una comparación simple antes/después del encendido. La comparación no se presenta como causal.

## Sub-features

- `ruido-nav` entra desde Resumen por `Decisiones` y después `Detalle de ciclos` en `nav.subnavegacion`. El padre del sidebar usa `aria-current="true"`; `/ruido` en la subnavegación y `Decisiones` en la tab bar usan `aria-current="page"`.
- `ruido-mercado` conserva los enlaces GET `?plataforma=amazon_mx|amazon_us` con `aria-current="page"` en el elegido. El rediseño 8C los sirve con el parcial compartido `_selector_plataforma.html` dentro de `div.selector-plataforma-layout`: rail `nav.selector-plataforma-rail` de 190 px en escritorio, `button[data-selector-trigger]` y hoja `[data-selector-hoja]` en móvil. `section[data-selector-plataforma]` escala a N mercados y ambos enlaces llevan el mismo GET real.
- `ruido-contenido` agrupa los ciclos en `section.historial-resumen.superficie.analisis-resumen` y los paneles `.analisis-panel`. El resumen muestra el número de ciclos y el último; cada ciclo usa `article.analisis-grupo` con `header.analisis-grupo-cab`, filas `.analisis-fila` (`.analisis-entidad`, `.analisis-importe`, `.analisis-contexto`) y etiquetas `.chip-dx` para decisión, abstención y práctica. El encogimiento vive en `details.analisis-panel[open]`, visible por defecto y plegable, y dice explícitamente `Quedó en X %` (razón vigente/base); el porcentaje suelto nunca se presenta como el recorte. El antes/después vive en otro `details.analisis-panel` plegado. Ambos se abren sin JS. El nombre de campaña del encogimiento lleva `data-dato-libre`.
- `ruido-hoja` carga `/static/css/analisis_detalle.css` desde `{% block estilos %}`; no hay CSS ni JS inline. A 390 px no hay scroll horizontal: las filas compactas apilan entidad/importe y contexto.
- `ruido-vacio` puede mostrar `Sin ciclos del motor en este mercado.`, `Sin keywords ni productos con cambios de puja en los últimos 90 días.` y `Sin fecha de encendido: todavía no hay comparación de antes y después.` Son los estados baseline de Amazon MX.

## Driving it with curl

```bash
curl -sS "$BASE/"
curl -sS "$BASE/ruido?plataforma=amazon_mx"
curl -sS "$BASE/api/dashboard/ruido?plataforma=amazon_mx"
```

Con `doctor` verde responden 200. El JSON gemelo `GET /api/dashboard/ruido` entrega ciclos, encogimiento y `antes_y_despues` del mismo mercado; los huecos siguen siendo `null`.

## Operaciones prohibidas en baseline

Ruido no expone formularios POST. No ejecutes cambios de puja ni escrituras desde su historial; el recorrido común solo hace GET.
