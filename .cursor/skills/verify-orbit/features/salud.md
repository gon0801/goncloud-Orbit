# Salud

Salud muestra una plataforma por vista con rail de 190 px en escritorio y hoja inferior en movil, una tarjeta de estado con diagnostico, seis chequeos con punto verde, ambar o neutro, y el detalle de la plataforma activa: 14 ciclos, avisos de campana, lo que se salto, Ingesta Ads, SP-API, ultimo ciclo, cambios permitidos hoy y precios. Cierra con la tarjeta de Jev. Un ciclo `done` con Telegram caido debe verse en rojo, no "perfecto".

## Sub-features

- `salud-nav` abre `/salud` y marca `aria-current="page"`.
- `salud-plataformas`: `section.sistema-resumen.superficie` contiene `div.salud-plataformas.selector-plataforma-layout` con el parcial `_selector_plataforma.html`. En escritorio el rail de 190 px lista una plataforma por vista (`a[href="/salud?plataforma=<id>"]`) y la activa lleva `class="seleccionada"` y `aria-current="page"`; en movil el rail se oculta y `button[data-selector-trigger]` abre `div[data-selector-hoja]` (`role="dialog"`, nace `hidden`). El parcial escala a cualquier numero de plataformas sin nombres fijos en CSS ni JS.
- `salud-estado`: `section.salud-estado` sobre la plataforma activa con `h2` («Amazon US opera con N aviso(s)»), la ultima actualizacion, el modo y el chip de diagnostico `chip-dx` («Revisar» ambar o «Operando» verde). Debajo, `aside.salud-incidente` con el primer chequeo en aviso y un enlace a `#ingesta-<plataforma>`.
- `salud-checks`: `ul.salud-checks` con seis tarjetas (`li`) para Ingesta Ads, SP-API, Ultimo ciclo, Ultimos 14 ciclos, Avisos de campana y Avisos de propuesta. Cada una lleva `.salud-dot-ok`, `.salud-dot-aviso` o `.salud-dot-neutro` y su valor. El punto es ambar solo si hay filas saltadas no esperadas, avisos de "se queda sin presupuesto" o un estado distinto de Escrito, ok o Completo. En SP-API no son aviso los saltos `resumen_ya_cubierto` y `envio_sin_cambio` de cada corrida de pedidos (el numero mostrado si los incluye); un motivo ausente o ilegible si lo es.
- `salud-tabs`: `nav.salud-tabs` es la navegacion interna de la plataforma activa con enlaces `#detalle-<id>`, `#ciclos-<id>`, `#ingesta-<id>` y `#cuotas-<id>`. Ya no cambia de plataforma: eso lo hace el selector. El detalle de cada plataforma vive en `section#detalle-<plataforma>`; la inactiva lleva `hidden`, asi que todo el HTML trae los valores de las dos plataformas y solo una se ve. Sin `plataforma`, abre la primera.
- `salud-ciclos`: `section#ciclos-<plataforma>` con `details.salud-ciclos-tabla` y la tabla completa de los ultimos 14 ciclos (Ciclo, Fecha, Estado, Decisiones, Motivo). Arriba, `.salud-ciclos-barras` dibuja las decisiones por ciclo del mas antiguo al mas reciente, con el numero arriba y altura relativa al maximo (0 es una barra gris de 2 px). Sin ciclos muestra un estado vacio.
- `salud-avisos`: `section#bloque-avisos-campana-<plataforma>` agrupa por el inicio del texto en "Se queda sin presupuesto", "El presupuesto no limita" y "Otros avisos" (la alerta de ubicacion "Fuera de Amazon"). Cada item es una `li.fila-compacta` con `data-dato-libre`, campana en negrita y textos en dos lineas sin desbordar.
- `salud-skips` bajo el h3 `Lo que se salto en el ultimo ciclo`: dos columnas (`Keywords y productos` con la clave `entidad`, `Busquedas` con `termino`), cada motivo con su barra horizontal y el total de la columna. El mismo JSON sigue en `script#datos-skips-<plataforma>` con `{entidad, termino}` como listas `[{motivo, count, motivo_es}]`.
- `salud-ingesta`: `section#ingesta-<plataforma>` con la tabla completa de Ingesta Ads (Perfil, Reporte, Ultimo exito, Fecha de la metrica, Edad, Ultimo estado) y la tabla SP-API (Fuente, Ultima, Filas, Saltadas, Motivo, Ultimo limite de Amazon, Ultima falla de acceso). Sin datos muestra «Sin datos de ingesta para esta plataforma.» `Saltadas` va en ambar solo si queda algun salto no esperado (la regla de `salud-plataformas`); la celda muestra el total.
- `salud-quota` tabla `Cambios permitidos hoy` (Tipo / Usados / Tope / Estado; el tipo va en espanol, p. ej. `Puja` o `Ajuste de ubicación`). Tope nulo se pinta `— (sin tope)` o `— (configuracion ilegible)`; el chip de estado dice `Contado hoy`, `Tope de la configuracion`, `Sin tope configurado: no se aplica nada` o `Configuracion ilegible: revisar`. Con `used >= cap` y cap no nulo aparece el chip `saturada`.
- `salud-ubicaciones` (AUTO-04): con evaluaciones de ubicacion en el mercado, `div[data-ubicaciones-ciclo]` con el h3 `Ubicaciones del último ciclo` muestra Evaluadas, Para mover, En práctica y Aplicadas del ultimo ciclo que evaluo. Sin evaluaciones (o antes de la migracion 0104) la tarjeta no sale y el JSON trae `ubicaciones: null`.
- `salud-hechos`: tarjeta `Ultimo ciclo` con `decisiones: N` y `aplicadas: N` (el 0 de practica es dato), la linea de Avisos de propuesta, Destino de harvest y sus campanas sin destino; tarjeta Precios con la linea del dia.
- `salud-telegram`: si `notes.telegram` existe, sale `p.alerta` cuyo texto empieza `telegram: fallo del canal (` y lista las claves del dict (`digest`, ...) `sin entregar)`.
- `salud-jev`: tarjeta oscura `Jev: senal por busqueda en cada grupo` (si hay tablas de Jev) con `Ultimo calculo terminado: <8 nov, 11:58> (<hace>)`. Con Jev encendido y mas de 13 h sin `fin` (o ninguno), el parrafo es `p.alerta` y agrega `Pasaron mas de 13 horas: Gasto sin venta esta desactualizado.`
- `salud-api` `GET /api/dashboard/salud` no cambia: trae plataformas, ciclo, skips, quota, ubicaciones, historico, spapi, ads_ingest, precios, avisos y jev. El HTML solo presenta esos valores.

## How to get to it (user POV)

- Elegir `Salud` en el nav (`<a href="/salud">`).
- Elegir `Amazon US` o `Amazon MX` en el rail (escritorio) o en la hoja inferior del disparador (movil): `/salud?plataforma=amazon_us` / `/salud?plataforma=amazon_mx`.
- Moverse dentro de la plataforma con las pestanas internas (`Resumen`, `Ciclos`, `Ingesta`, `Cuotas y avisos`), que son anclas de la misma pagina.

## Driving it with curl

Preconditions:

- Doctor en verde.
- Semilla: ciclo `done` / `shadow` en amazon_us con `decisiones` 2, `applies` 0 y skip `estado_no_enabled`.

- **Abrir Salud.** Corre `curl -sS "$BASE/salud"`. Status 200. El HTML contiene `data-pantalla="salud"`, `class="sistema-resumen superficie"`, `class="salud-plataformas selector-plataforma-layout"`, `data-selector-plataforma`, `class="selector-plataforma-rail"`, `data-selector-trigger`, `data-selector-hoja`, `class="salud-tarjeta"`, `class="salud-estado`, `class="salud-checks"`, `class="salud-tabs"`, `id="detalle-amazon_us"`, `id="detalle-amazon_mx" hidden`, `id="datos-skips-amazon_us"` y `Cambios permitidos hoy`.
- **Leer el ultimo ciclo.** La tarjeta `Amazon US` tiene el chip `Completo` y el modo `Practica`; el detalle dice `decisiones: 2` y `aplicadas: 0` (no `—`).
- **Cambiar de plataforma.** Corre `curl -sS "$BASE/salud?plataforma=amazon_mx"`. Ahora `id="detalle-amazon_mx"` no lleva `hidden` y `id="detalle-amazon_us"` si; el rail marca `aria-current="page"` una sola vez.
- **Ver barras y compactas.** Existe `class="salud-ciclos-barras"`, al menos una `.salud-skip-barra`, el JSON `script#datos-skips-amazon_us` con `motivo_es` humano, y los avisos (si los hay) son `li.fila-compacta`.
- **Ver quota.** El HTML contiene `Cambios permitidos hoy` y `— (sin tope)` (la semilla no pone caps).
- **Confirmar lado JSON.** Corre `curl -sS "$BASE/api/dashboard/salud"`. Status 200. `plataformas.amazon_us.ultimo_ciclo.status` es `done`, `decisions_count` es `2` y `applied_count` es `0`.
- **Proof.** `.cursor/skills/verify-orbit/helpers/orbit-verify drive-salud` guarda HTML, JSON y las capturas de 1440 y 390 px bajo `evidence/<run_id>/salud/`.

## Gotchas

- El h3 dice `Ultimos 14 ciclos`. El SQL es `ORDER BY id DESC LIMIT 14` (ultimos 14 ciclos, no 14 dias de calendario). La tabla va del mas reciente al mas antiguo; las barras, del mas antiguo al mas reciente.
- `applied_count=0` en practica (shadow) es el caso normal; en pantalla es `aplicadas: 0`. Pintarlo como `—` fue un bug de presentacion.
- Quota con `cap` null se muestra `— (sin tope)` o `— (configuracion ilegible)`, nunca un tope 0 inventado.
- `jev.fin_viejo` es verdadero tambien sin ningun `fin`; con Jev apagado no se pinta en alerta. Gasto sin venta (`/gasto-sin-venta`) usa su propio umbral de 36 h.
- La nota `telegram` es la unica visibilidad del canal caido. Si el JSON trae `notes.telegram` y no hay `p.alerta`, es regresion.
- `Ultimos datos de metricas` (watermark, `v_metric_latest`) y `Estructura sincronizada` (`synced_at`) pueden ser `—` si no hay estado: eso es dato faltante, no fallo.
- Los avisos de campana se cortan por la frase conocida (`: se queda sin presupuesto`, `: este presupuesto no limita`), no por el primer `: `, porque el nombre puede traer dos puntos (`AD_READY: B0D9F4V1CC`). Lo que no empieza con esas frases va a `Otros avisos` y no se pierde.
- La CSP `default-src 'self'` prohibe JS y estilos inline: el selector y las pestanas son enlaces GET/anclas y las barras usan clases de ancho/alto.
- `details:not([open]) > *:not(summary)` se fuerza a `display: none` en `salud.css` para que una regla de layout no reviva contenido cerrado.
