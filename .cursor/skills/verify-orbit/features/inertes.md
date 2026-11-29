# Inertes

Inertes lista hojas (`keyword` / `product_target`) ENABLED cuya campana y ad group tambien estan ENABLED y que Amazon no sirve desde hace 14 dias o mas, contados desde el watermark de su plataforma (`v_entidad_inerte`). El motor ya no las ajusta. Revivirlas es decision humana. Sin JS: filas server-rendered.

Desde el bloque 8B la pantalla muestra **una plataforma por vista** con el selector compartido: rail de 190 px en escritorio y hoja inferior en movil, enlazado a `/inertes?plataforma=amazon_mx|amazon_us|meli`. El filtro se aplica al render (misma lectura `leer_inertes`, sin cambio de API) y los KPIs se recalculan para el canal elegido. El HTML posterior al shell no usa JavaScript.

## Sub-features

- `inertes-selector-plataforma` envuelve la pantalla en `.pi-pantalla.selector-plataforma-layout` y usa `{% include '_selector_plataforma.html' with context %}` con 3 canales (`Amazon MX`, `Amazon US`, `Mercado Libre`). La opcion elegida sale de `?plataforma=` real, luego del primer item con datos y si no de `amazon_mx`; el rail marca `aria-current="page"` y el disparador móvil abre la hoja. `data-selector-plataforma`, `.selector-plataforma-rail`, `.selector-plataforma-picker`.
- `inertes-filas` (bloque 8B) pinta cada hoja como `article.fila-compacta.pi-fila-inerte`: `.fila-compacta-entidad` (texto de la hoja) y `.fila-compacta-importe` (gasto 90 dias) en la primera linea; `.fila-compacta-contexto` con el `span.chip-dx` de clasificacion, el chip `en espera`, plataforma, campana y ad group en la segunda; y un `details.detalle-progresivo` `Detalle` con dias sin impresiones, ordenes, gasto, ultima impresion y `Archivable desde`. En escritorio se ve la misma lista compacta. `gasto_90d` se pinta `—` si no hay monto o no hay moneda; nunca un `0` inventado.
- `inertes-jerarquia` agrupa clasificación y antigüedad en `section.oportunidad-resumen.superficie`, los lotes en `section.oportunidad-contenido`, y las filas con sus criterios de archivado en `section.oportunidad-detalle`. «Antigüedad cumplida» sigue siendo solo una señal para revisar la clasificación, no una equivalencia con archivable.
- `inertes-nav` abre `/inertes` desde `Oportunidades`; el padre del sidebar usa `aria-current="true"` y `Inertes` en `nav.subnavegacion` usa `aria-current="page"`. En móvil, `Oportunidades` en la tab bar marca `aria-current="page"`.
- `inertes-vacio` sin filas en el canal muestra `Sin keywords ni productos inertes: todo lo activo tiene visitas recientes.` (el parrafo se pinta dos veces: lista y resumen por clasificacion).
- `inertes-kpis` pinta Sin visitas, Antigüedad cumplida, En espera y Gasto de 90 días sin visitas (cifras con miles), calculados sobre el canal elegido.
- `inertes-fila` si hay hoja, muestra la clasificacion («Vendió antes» / «Gastó sin vender» / «Sin gasto ni ventas»; el JSON sigue con `con_ventas_previas` / `gasto_sin_ventas` / `peso_muerto`), chip `en espera` si aplica, la plataforma legible («Amazon US») y el detalle. La clasificacion va en un chip semantico (`chip-dx-ok|aviso|neutro`); los importes NO se colorean.
- `inertes-lotes` tarjeta `#inertes-lotes` con `h3` `Lotes de archivado` (columnas Lote, Fecha, Planeado, Archivadas, Fallidas, Repuesto). Sin lotes muestra `Sin lotes de archivado todavía.`
- `inertes-resumen` tarjeta `#inertes-resumen` con `Resumen por clasificación` del canal (conteo por `clasificacion` + `en espera`).
- `inertes-api` `GET /api/dashboard/inertes` es el mismo snapshot (`totales` + `items` + `lotes`), sin filtrar por canal.

## How to get to it (user POV)

- Elegir `Oportunidades` en el sidebar o la tab bar y después `Inertes` en la subnavegación (`<a href="/inertes">`).
- Abrir `http://127.0.0.1:<puerto>/inertes`; el rail `Plataformas` (escritorio) o `Cambiar` de la hoja (móvil) lleva a `/inertes?plataforma=amazon_mx|amazon_us|meli`.
- Usar las anclas `Sin visitas`, `Por clasificación` y `Lotes de archivado` de `nav.pi-tabs`; abrir `Detalle` en cada fila para ver días, órdenes, última impresión y `Archivable desde`.

## Driving it with curl

Preconditions:

- Doctor en verde.
- Semilla baseline: campana + ad_group, **sin** hoja keyword/product_target ENABLED. La vista no devuelve filas.

- **Partir de Resumen.** Corre `curl -sS "$BASE/"`. Status 200 y `data-pantalla="resumen"`.
- **Seguir el nav.** Corre `curl -sS "$BASE/inertes"`. Status 200. El HTML contiene `data-pantalla="inertes"`, `h2` `Keywords y productos sin visitas`, `href="/inertes"` junto a `aria-current="page"`.
- **Selector de plataforma.** El HTML trae `class="pi-pantalla selector-plataforma-layout"`, `data-selector-plataforma`, `.selector-plataforma-rail` con `href="/inertes?plataforma=amazon_mx"`, `...amazon_us` y `...meli`, y `.selector-plataforma-picker`/[data-selector-trigger]. `curl -sS "$BASE/inertes?plataforma=amazon_us"` solo pinta hojas de `amazon_us`.
- **Leer el vacio de la semilla.** El HTML contiene `Sin keywords ni productos inertes: todo lo activo tiene visitas recientes.`, KPIs `Sin visitas` y `h3` `Lotes de archivado` con `Sin lotes de archivado todavía.` No afirma una clasificacion contra esta semilla.
- **Filas con datos (si el run siembra hojas).** Cada hoja sale como `article.fila-compacta` con `.fila-compacta-entidad`, `.fila-compacta-importe` y `.fila-compacta-contexto` (chip `chip-dx` de clasificacion) y un `details` `Detalle`. La regresion de estructura es `tests/test_ui_productos_inertes_rediseno.py`.
- **Confirmar lado JSON.** Corre `curl -sS "$BASE/api/dashboard/inertes"`. Status 200. `items` es `[]` y `totales` es `{}`.
- **Proof.** Guarda HTML de `/` y `/inertes` mas el JSON bajo `evidence/<run_id>/inertes/`. O corre `.cursor/skills/verify-orbit/helpers/orbit-verify drive-inertes`.

## Gotchas

- Una fila con numeros exige hoja ENABLED + 14d sin impresiones desde el watermark. Eso no va en este fixture (regla 3). Reportalo `verified-unreachable` si el run no siembra esa hoja.
- El texto de la hoja es libre (`keyword_text`): el HTML servido no puede contener `<script>` crudo.
- El filtro por canal es de la vista (Jinja `selectattr` sobre el snapshot); `GET /api/dashboard/inertes` sigue devolviendo todos los canales. Sin `?plataforma=` la vista elige el primer canal con datos y, si no hay, `amazon_mx`.
- `gasto_90d` NULL (mezcla de moneda) o sin moneda se pinta `—`, nunca un 0 inventado.
- El CSS nuevo del bloque 8B es `/static/css/productos_inertes.css` (enlazado con `{% block estilos %}`); no hay `<style>` ni estilos inline por la CSP.
- Ads modularization (`app/ads/structure_*.py`) no cambia esta pantalla: la fuente es `v_entidad_inerte`.
