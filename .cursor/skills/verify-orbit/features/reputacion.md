# Reputación (`/reputacion`)

Presenta rating y reviews verificadas de MeLi, preguntas pendientes, alertas, listings y cuenta MeLi. Amazon aparece como `sin verificar`; la versión no responde preguntas ni importa reviews de Amazon.

## Sub-features

- `reputacion-nav` entra desde Resumen por `Catálogo` (`href="/precios"`) y después `Reputación` en `nav.subnavegacion`. El padre del sidebar usa `aria-current="true"`; `/reputacion` en la subnavegación y `Catálogo` dentro de `nav#nav-mas` usan `aria-current="page"`.
- `reputacion-plataforma` `div.selector-plataforma-layout` con el parcial `_selector_plataforma.html`: rail `.selector-plataforma-rail` de 190 px en escritorio y disparador `.selector-plataforma-picker` con hoja inferior en móvil. Opciones: «Todas» (vista completa, la de por defecto), Mercado Libre, Amazon MX y Amazon US; cada enlace conserva `q` y `tendencia` y usa `?plataforma=`. La plataforma activa lleva `.seleccionada` y `aria-current="page"`. El rail filtra los listings por el mismo parámetro GET; alertas, reviews, preguntas y cuenta MeLi son transversales o solo-MeLi y no se ocultan.
- `reputacion-resumen` conserva `section.catalogo-resumen.superficie`; el rating grande y las tres métricas (Reviews verificadas, Preguntas pendientes, Alertas abiertas) viven en `.rep-resumen-metricas`, con `.rep-estrellas`, los cuatro KPI, alertas y severidades.
- `reputacion-filtros` es `form.rep-toolbar[action="/reputacion"][method="get"]` con `input[name="q"]`, `input[type="hidden"][name="plataforma"]` (lo elige el rail), `select[name="tendencia"]` y Filtrar. La plataforma ya no es un `select` del formulario: el rail es el selector intencional. La tabla usa `.tabla-reputacion` dentro de `.tabla-scroll[tabindex="0"]`.
- `reputacion-movil` por debajo de 40rem oculta `.tabla-scroll` y `.tabla-reputacion` y muestra `.rep-lista-movil` con filas `.fila-compacta`: ID y rating en la primera línea, plataforma/reviews/tendencia/texto/Abrir en la segunda. Sin overflow horizontal a 390 px.
- `reputacion-listas` mantiene `.tarjeta-lista`, `.rep-fila`, `.rep-vacio`, reviews recientes, preguntas y cuenta MeLi. Sin observaciones, las regiones muestran `Sin datos`; es el estado baseline.
- `reputacion-texto-extensible` mensajes de alertas y reviews usan `details.texto-extensible` con tres líneas máximo en móvil y expansión nativa «Ver más/menos».
- `reputacion-css` el diseño vive en `static/css/reputacion.css` (incluido por `{% block estilos %}`) y usa los tokens de `dashboard.css`; no hay CSS ni JS inline.


## Driving it with curl

```bash
curl -sS "$BASE/"
curl -sS "$BASE/reputacion"
curl -sS "$BASE/reputacion?q=MLM&plataforma=meli&tendencia=estable"
curl -sS "$BASE/api/reputacion/resumen"
curl -sS "$BASE/api/reputacion/contador"
```

Con `doctor` verde responden 200. `GET /api/reputacion/resumen` es el JSON gemelo sin los filtros locales de la tabla; `/contador` alimenta el contador del shell. No afirmes que el JSON aplica `q`, `plataforma` o `tendencia`.

El rail de plataforma es navegación GET: `?plataforma=meli|amazon_mx|amazon_us` filtra los listings y `/reputacion` («Todas») muestra la vista completa. En móvil la tabla no se muestra: la lista compacta repite los mismos listings.

## Operaciones prohibidas en baseline

La pantalla es de lectura y no ofrece POST. No respondas preguntas ni escribas reviews, alertas o cuenta mediante APIs externas; `Responder en MeLi` es solo una indicación.
