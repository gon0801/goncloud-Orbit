# Campanas

Campanas agrupa las campañas de los últimos 30 días por su estado frente a la meta de ACoS. La pantalla adopta el patrón del bloque 1 de **una plataforma por vista**: `_selector_plataforma.html` dibuja el rail de 190 px en escritorio y el disparador con hoja inferior en móvil, y solo se pinta la tarjeta resumen de la plataforma actual. La lista de campañas conserva todas las filas salvo que se acote con `?plataforma=`; el rail también acota la lista al elegir un canal. Cada tarjeta (Amazon MX, Amazon US y Mercado Libre, o cualquier canal que llegue en los datos) suma solo sus filas y conserva su moneda. Mercado Libre entra sin meta ni pujas de Orbit: sus campañas con gasto y ventas caen en «Sin meta». Los grupos «Gasto sin venta», «Sobre la meta» y «Sin meta» abren; «En meta» y «Sin actividad» cierran. Buscador, filtros y vistas rápidas son GET: cero JavaScript inline (CSP). El JSON gemelo lista las mismas campañas con `?platform=` opcional (`amazon_mx`, `amazon_us`, `meli`).

## Sub-features

- `campanas-nav` abre `/campanas` desde el sidebar o la tab bar móvil y marca `aria-current="page"`. `Crear campañas` sigue siendo una acción del header, no una sección del nav.
- `campanas-crear` una sola acción primaria `Crear campañas` a `/campanas/nuevas` en el header (`a.btn-crear.accion-primaria`, lila del sistema). El texto va pegado al `>`. En `/campanas/nuevas`, Campañas queda activo en `nav#nav-secciones` con `aria-current="true"` y en la tab bar móvil con `aria-current="page"`.
- `campanas-selector` `div.selector-plataforma-layout` envuelve el include compartido y el contenido. El rail (`.selector-plataforma-rail`, 190 px) lista todas las plataformas de la vista (`vista.plataformas`, sin nombres fijos en CSS/JS); la opción actual lleva `aria-current="page"` y su enlace es `/campanas?plataforma=<clave>` conservando los demás filtros. En móvil (40rem) el rail se oculta y aparece `button[data-selector-trigger]` con la hoja `[data-selector-hoja]` (opciones >= 48 px). El detalle de cada opción sale de las tarjetas evaluadas: un canal sin campañas dice «sin campañas» solo cuando la lista no tiene filtros de fila; con un filtro activo las plataformas no consultadas omiten el detalle para no anunciar un conteo inventado.
- `campanas-aviso` `p.aviso-inmaduro`: «Los últimos 8 días todavía pueden cambiar: Amazon sigue sumando ventas a esos días.» Si hay campañas de Mercado Libre agrega «Mercado Libre cierra sus cifras uno o dos días después.».
- `campanas-tarjeta` `section.rejilla-plataformas` con **un** `article.tarjeta-plataforma[data-tarjeta]` para la plataforma actual (solo si tiene campañas). Cabecera: `h2` con nombre · moneda y el conteo «N campañas». Cuerpo: ACoS grande con su tono, «Meta de ACoS · <meta>», y Gasto, Ventas y Clics (números tabulares). Un None se pinta «—»; ACoS con ventas 0 conocidas se pinta «sin ventas».
- `campanas-barra` barra `.barra` y `ul.leyenda-estados` dentro de la tarjeta, solo con los estados que tienen campañas. Orden: En meta, Sobre la meta, Gasto sin venta, Sin meta, Sin actividad. Colores: en `#14B8A6`, sobre `#F59E0B`, gasto `#C2410C`, sin meta `#9CA3AF`, sin actividad `#D1D5DB`.
- `campanas-pujas` una sola `p.linea-pujas` por tarjeta con la regla de puja de la plataforma: «Pujas automáticas en vivo|en práctica · mínima X · máxima Y MONEDA»; «apagadas» si el goal está deshabilitado; «Varias reglas de puja» si las campañas tienen goals distintos; «Orbit no ajusta las pujas de Mercado Libre» en meli. En celular se oculta.
- `campanas-lista` `section.campanas-lista.superficie` con `h2#h-lista` «Campañas · N». A la derecha, `form.buscador-campanas` (campo `nombre`, Enter envía) y `details.filtros-campanas` (summary «Filtros», divulgación progresiva: cerrado salvo que haya filtros avanzados u orden). En celular bajan debajo del título.
- `campanas-vistas-rapidas` `nav.vistas-rapidas` con seis enlaces `a.vista-rapida` (`?vista=todas|gasto|sobre|sint|en|inactiva`) y su conteo. Conservan plataforma, filtros y orden; la activa lleva `aria-current="true"` y tono de tinta sobre `--accent-soft`. No usa `role="tablist"`.
- `campanas-grupos` un `details.grupo-campanas[data-grupo]` por estado con campañas, en orden: `gasto` «Gasto sin venta» abierto, `sobre` «Sobre la meta» abierto, `sint` «Sin meta» abierto, `en` «En meta» cerrado, `inactiva` «Sin actividad» cerrado. `summary` con cuadro de color, nombre, píldora de conteo, flecha y alto mínimo 44 px. Un grupo con 0 campañas no se pinta. Los conteos son solo de filas: nunca suman monedas.
- `campanas-fila` `li.fila-campana`. Computadora: rejilla Campaña · Gasto · Ventas · Clics · Meta · ACoS. El nombre en negrita con «Amazon MX · MXN · activa · meta 23.48 % (margen de la plataforma)» o «… · sin meta»; la columna Meta lleva el valor o «—»; el ACoS lleva debajo su chip de diagnóstico. Solo en «Sobre la meta», «+X.XX puntos sobre la meta».
- `campanas-fila-compacta` cuando la propia lista mide menos de 700 px (`@container lista-campanas`), la rejilla heredada se oculta (`display: none`) y manda `div.fila-compacta-movil`; así a 768 y 1024 px la identidad conserva ancho legible y no hay overflow. Primera línea `b.fila-compacta-entidad` + `span.fila-compacta-importe` (ACoS, o el gasto con «gastado» en «Gasto sin venta»); segunda línea `p.fila-compacta-contexto` con «Amazon MX · Gasto $X · Ventas $Y» (o «Ventas $0.00 · N clics») y el chip de diagnóstico. En tableta (más de 40rem) una tercera línea `p.fila-compacta-detalle` conserva estado, clics y meta, que la cuadrícula ya no muestra; en celular se oculta para mantener las dos líneas. Sin moneda suelta ni columnas heredadas.
- `campanas-diagnostico` el color semántico vive en `span.chip-dx` (`.chip-dx-ok`, `.chip-dx-aviso`, `.chip-dx-alerta`) con texto: «+X.XX puntos sobre la meta», «sin ventas», «sin meta», «en meta» o «sin actividad». Los importes van neutros: no se pintan ACoS, gasto ni ventas por grupo.
- `campanas-cifras` ACoS con ventas 0 conocidas: «sin ventas» (nunca «0 %»). `None` se pinta «—», nunca 0. Clics 0 es dato y se pinta `0`. Dinero con `$` y miles.
- `campanas-contador` «N de M campañas» discreto bajo las vistas rápidas. N son las filas visibles (vista), M la lista del formulario.
- `campanas-filtros` `form.filtros` dentro del details: `plataforma` (Amazon MX, Amazon US, Mercado Libre), `estado`, `nombre`, `procedencia` («De dónde sale la meta»), `cost` (Gasto), `revenue` (Ventas), `clicks`, `acos`, `target` (Meta de ACoS), `ordenar` + `dir`, botón `Filtrar` y enlace `Limpiar` → `/campanas` si hay filtro, orden o vista. Mismos nombres de parámetro; valor ajeno → 422. Vacío filtrado: `Ninguna campaña coincide con el filtro.`
- `campanas-vista` `?vista=` sigue aceptado (`todas`, `gasto`, `sobre`, `sint`, `en`, `inactiva`): con una vista distinta de `todas` se pinta solo ese grupo, abierto; valor ajeno → 422. El buscador y el form conservan la vista.
- `campanas-moneda` cada fila y tarjeta lleva su moneda; no existe total que sume MXN con USD.
- `campanas-api` el JSON `GET /api/dashboard/campanas` es la misma lista base (sin sort, filtros de UI ni `vista`); `?platform=meli` devuelve campañas `meli` con `moneda` `MXN`, `target_efectivo` null y `goal` null. La ventana de 30 días de Amazon no cambia por agregar meli.

## How to get to it (user POV)

- Desde Resumen, elegir `Campañas` en el nav (`<a href="/campanas">`).
- Abrir `http://127.0.0.1:<puerto>/campanas`.
- Cambiar de plataforma con el rail (escritorio) o el disparador y la hoja (celular).
- Buscar por nombre (Enter), abrir «Filtros» y enviar, o cambiar de vista con las vistas rápidas.

## Driving it with curl

Preconditions:

- Doctor en verde.
- Semilla: fila `Campana A`, status ENABLED, goal de plataforma 25% (modo shadow), métrica D-15. `Campana B` con métrica y sin meta congelada.

- **Partir de Resumen.** Corre `curl -sS "$BASE/"`. Status 200 y `data-pantalla="resumen"`.
- **Seguir el nav.** Corre `curl -sS -D - "$BASE/campanas"`. Status 200. El HTML contiene `data-pantalla="campanas"`, `class="selector-plataforma-layout"`, `data-selector-plataforma`, `class="selector-plataforma-rail"`, `data-selector-trigger`, `data-selector-hoja`, una sola `class="tarjeta-plataforma"`, `class="buscador-campanas"`, `class="filtros-campanas"`, `class="vistas-rapidas"`, `name="nombre"`, `De dónde sale la meta`, `data-tarjeta="amazon_us"`, `Meta de ACoS`, `Pujas automáticas en práctica`, `href="/campanas"` junto a `aria-current="page"`, `href="/campanas/nuevas"`, `class="aviso-inmaduro"` y no contiene `role="tablist"` ni `Target efectivo`.
- **Una plataforma por vista.** El HTML de `/campanas` no contiene `data-tarjeta="amazon_mx"` (sin campañas) y el rail ofrece `plataforma=amazon_mx` y `plataforma=meli`.
- **Leer los grupos.** `data-grupo="sobre" open` (Campana A) y `data-grupo="sint" open` (Campana B). No se pintan `gasto`, `en` ni `inactiva` porque no tienen campañas.
- **Leer la fila sembrada.** El HTML contiene `Campana A`, `Amazon US · USD · activa · meta 25.00 % (meta de la plataforma)`, `$12.34`, `$45.67` (presentación a 2 decimales; el JSON gemelo sigue en 4; el ACoS sigue en el JSON), y en la fila móvil `Amazon US · Gasto $12.34 · Ventas $45.67`.
- **Filtrar.** Corre `curl -sS "$BASE/campanas?plataforma=amazon_mx"`. Status 200. El HTML contiene `Ninguna campaña coincide con el filtro.` y no contiene `Campana A`; el rail marca Amazon MX. Corre `curl -sS "$BASE/campanas?plataforma=amazon_us"`: vuelve `Campana A` y su tarjeta. Corre `curl -sS "$BASE/campanas?plataforma=meli"`: 200, vacío con la semilla. Corre `curl -sS "$BASE/campanas?estado=ENABLED&procedencia=goal_plataforma"`: sigue `Campana A`. Corre `curl -sS "$BASE/campanas?estado=PAUSED"`: `Ninguna campaña coincide con el filtro.`
- **Vista.** Corre `curl -sS "$BASE/campanas?vista=sobre"`. Status 200. Solo queda `data-grupo="sobre" open`; no aparece `data-grupo="sint"`. `vista=no-existe` → 422.
- **Ordenar.** Corre `curl -sS "$BASE/campanas?ordenar=cost&dir=desc"`. Status 200. El selector trae `value="cost" selected` y la fila `Campana A` sigue ahí.
- **Confirmar lado JSON.** Corre `curl -sS "$BASE/api/dashboard/campanas"`. Status 200. Un item tiene `nombre` `Campana A`, `status` `ENABLED`, `metricas_30d.cost` `12.3400`, `metricas_30d.clicks` `8`, `metricas_30d.acos` no nulo, `target_efectivo.peldano` `goal_plataforma`. `curl -sS "$BASE/api/dashboard/campanas?platform=meli"` responde 200 con `items` (vacío en la semilla).
- **Proof.** Artefactos en `evidence/<run_id>/campanas/`. O corre `.cursor/skills/verify-orbit/helpers/orbit-verify drive-campanas`.

## Gotchas

- El texto del nav es `Campañas` (tilde); el path es `/campanas`.
- Solo entran campañas con observación en `[D-30, D-1]`. Una campaña sin métrica en la ventana no aparece.
- El JSON no acepta `vista` ni el resto de filtros del form, salvo `platform`.
- La lista muestra todas las plataformas salvo que `?plataforma=` la acote; el rail elige la tarjeta resumen y, al navegar, acota la lista.
- Bajo 700 px de lista (tabletas incluidas) manda la fila compacta; la cuadrícula de 6 columnas necesita más ancho para no dejar la identidad en cero.
- Clicks `0` es dato y se pinta `0`, no «—». Solo `None` es hueco.
- ACoS con revenue 0 conocido muestra «sin ventas», no «0 %».
- Un grupo sin campañas no se pinta; la tarjeta de Mercado Libre tampoco se pinta si no hay campañas `meli`.
- La suma de la tarjeta es la de las filas de esa plataforma, no el total del Resumen. No se «corrige» para que cuadren.
- Orden de estado: cost 0, luego cost > 0 con revenue 0, luego sin meta con gasto, luego ACoS contra la meta.
- Una campaña con una meta que no es un número único (rango o «mixto») o con un dato incompleto cae en «Sin meta»: la fila conserva su dato («28.00–29.50 %», «—») y nunca se compara contra una meta inventada.
- Mercado Libre no tiene meta ni goal: `target_efectivo` y `goal` viajan en `null`, y el `status` puede ser `null` (no se pinta «activa» ni «pausada»).
- Un 503 aquí es DSN, no «lista vacía».
- Filtros, orden, grupos y estado de fila viven en `app/ui.py` y `app/ui_campanas.py`. No reimplementes el SQL.
