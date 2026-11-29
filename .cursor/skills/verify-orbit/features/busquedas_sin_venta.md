# Búsquedas que gastan sin vender (`/busquedas-sin-venta`)

Resume páginas de producto y palabras que superan el gasto mínimo sin vender en campañas encendidas. Usa 90 días maduros y deja fuera los últimos 10; no crea negatives en Amazon.

## Sub-features

- `busquedas-nav` entra desde Resumen por `Oportunidades` y después `Búsquedas sin vender` en `nav.subnavegacion`. El padre del sidebar usa `aria-current="true"`; `/busquedas-sin-venta` en la subnavegación y `Oportunidades` en la tab bar usan `aria-current="page"`.
- `busquedas-mercado` usa una plataforma por vista: `section.selector-plataforma[data-selector-plataforma]` dentro de `.selector-plataforma-layout`, con los enlaces GET reales `?plataforma=amazon_mx|amazon_us` y `aria-current="page"` en el mercado elegido. En móvil el disparador abre la hoja inferior; un `<noscript>` deja los enlaces directos como respaldo.
- `busquedas-contenido` conserva `section.oportunidad-resumen.superficie`, `section.oportunidad-contenido` y `section.oportunidad-detalle`. Las dos listas viven en `article.detalle-panel`; cada ASIN o palabra es `article.fila-dato` con `.fila-dato-entidad`, `.fila-dato-importe` (gasto y moneda juntos), `.fila-dato-contexto` (clics, campañas o búsquedas) y `.fila-dato-evidencia` con `details.detalle-fila` para campañas o ejemplos. No usa tablas ni añade botones/formularios a la plantilla.
- `busquedas-sello` marca el ASIN propio con un solo `chip-dx` «es un producto tuyo»; no lo esconde ni lo repite.
- `busquedas-azar` conserva la referencia de azar y los conteos `A medio camino` con sus textos literales.
- `busquedas-vacio` sin referencia dice `Sin pedidos o sin clics en estos 90 días: no hay referencia de azar.` Las listas vacías dicen `Ninguna página de producto pasó el mínimo sin vender.` y `Ninguna palabra pasó el mínimo sin vender.` Son los estados de la semilla baseline.

## Driving it with curl

```bash
curl -sS "$BASE/"
curl -sS "$BASE/busquedas-sin-venta?plataforma=amazon_us"
curl -sS "$BASE/api/dashboard/busquedas-sin-venta?plataforma=amazon_us"
```

Con `doctor` verde, las tres rutas responden 200. El JSON gemelo `GET /api/dashboard/busquedas-sin-venta` trae la referencia, ASIN, palabras y conteos a medio camino del mismo mercado. En el HTML comprueba `data-selector-plataforma`, los enlaces GET, `article.fila-dato`, «es un producto tuyo» una sola vez y que `details.detalle-fila` contiene los ejemplos.

## Operaciones prohibidas en baseline

No hay operación POST en esta pantalla. No agregues negatives ni ejecutes escrituras a partir de sus ejemplos: el baseline solo lee.
