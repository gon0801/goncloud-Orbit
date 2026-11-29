# Gasto sin venta (`/gasto-sin-venta`)

Agrupa búsquedas que gastan sin vender por lectura y, cuando aplica, por bandas. Las bandas solo ordenan la presentación; no se guardan ni alimentan decisiones.

## Sub-features

- `gasto-nav` entra desde Resumen por `Oportunidades` (`href="/cortes"`) y luego `Gasto sin venta` en `nav.subnavegacion`. El padre del sidebar usa `aria-current="true"`; el enlace `/gasto-sin-venta` de la subnavegación y `Oportunidades` en la tab bar móvil usan `aria-current="page"`.
- `gasto-mercado` usa una plataforma por vista: `section.selector-plataforma[data-selector-plataforma]` dentro de `.selector-plataforma-layout`, con enlaces GET reales `?plataforma=amazon_mx|amazon_us`. En escritorio manda `nav.selector-plataforma-rail` (190 px); en móvil, `button[data-selector-trigger]` abre `.selector-plataforma-hoja` y `shell.js` la cierra con un clic fuera o Escape. El mercado elegido marca `aria-current="page"` y `class="seleccionada"`. Un `<noscript>` conserva los enlaces directos de mercado cuando no hay JavaScript.
- `gasto-contenido` conserva `section.oportunidad-resumen.superficie`, `section.oportunidad-contenido`, `section.oportunidad-detalle` y las tarjetas por lectura (`article.detalle-panel`). Cada fila es `article.fila-dato` con `.fila-dato-entidad` (búsqueda y grupo), `.fila-dato-importe` (gasto y moneda juntos, `—` si falta), `.fila-dato-contexto` (clics y `span.chip-dx` de la lectura) y `.fila-dato-evidencia` (`details.detalle-fila`). En móvil la entidad/importe van en la primera línea y contexto/etiqueta en la segunda; la evidencia se despliega aparte.
- `gasto-banda` pinta cada banda con `h4.detalle-banda` y su conteo; la banda `sin_dato` conserva el texto «Sin dato».
- `gasto-texto-extensible` la evidencia de señales usa `details.texto-extensible` dentro de `details.detalle-fila`, limitada a tres líneas en móvil con expansión nativa.
- `gasto-vacio` sin cálculo vigente avisa `No hay cálculo vigente` y explica que la revisión no ha corrido. Con cálculo vigente y sin filas dice `Sin filas en este mercado: la revisión está apagada o nada gasta sin vender.` La semilla baseline usa el primer caso.

## Driving it with curl

Precondición: `doctor` en verde sobre la instancia desechable.

```bash
curl -sS "$BASE/"
curl -sS "$BASE/gasto-sin-venta?plataforma=amazon_us"
curl -sS "$BASE/api/dashboard/gasto-sin-venta?plataforma=amazon_us"
```

Las tres rutas responden 200. El JSON gemelo es `GET /api/dashboard/gasto-sin-venta`; contiene el mismo cálculo, secciones y bandas del mercado. En el HTML comprueba `data-selector-plataforma`, los enlaces GET del mercado, `article.fila-dato` y el importe con su moneda en el mismo nodo. Guarda HTML y JSON bajo `evidence/<run_id>/gasto-sin-venta/` cuando amplíes el drive específico.

## Operaciones prohibidas en baseline

La pantalla no tiene formularios de escritura. No conviertas sus filas en negatives ni ejecutes POST: la creación de bloqueos queda fuera del baseline de lectura.
