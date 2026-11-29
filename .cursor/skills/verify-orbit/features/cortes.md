# Propuestas (`/cortes`)

Cortes lista la cola de pause/negative/harvest en `pending_veto` o `released`. El usuario puede abrir el mini-form Rechazar. En el baseline de esta skill solo se verifica la lectura: el POST autentica con `x-orbit-token` y escribe. Desde el bloque 4 la pantalla usa el rediseno v3: panel con conteo, filas que se apilan en movil y divulgacion progresiva del veto y del token.

## Sub-features

- `cortes-jerarquia` agrupa la explicación en `section.oportunidad-resumen.superficie`, las propuestas y acciones en `section.oportunidad-contenido`, y los bloqueos y su evidencia en `section.oportunidad-detalle`. Las regiones no ocultan contenido ni sustituyen los selectores funcionales. El `h2` `Propuestas pendientes de decisión` sigue siendo el nombre accesible (visualmente oculto); el titulo visible es el `h1` Propuestas del shell.
- `cortes-nav` abre `/cortes` desde el destino padre `Oportunidades`; el padre del sidebar usa `aria-current="true"` y `Propuestas` en `nav.subnavegacion` usa `aria-current="page"`. En móvil, el enlace `Oportunidades` de la tab bar marca `aria-current="page"`. La pantalla **no** agrega una segunda tira de pestañas: la subnavegación (enlaces + `<select>` nativo con `#subnavegacion-ir`) la entrega `base.html`.
- `cortes-panel` la cola vive en `[data-propuestas-panel]` con cabecera `Pendientes · <n>` y el conteo `<vivas> en vivo · <practicas> de práctica`. En escritorio dibuja `.propuestas-cabecera` (Acción, Término y entidad, Evidencia, Aplicación) y en móvil la oculta.
- `cortes-grupos` la lista se parte en `[data-grupo="crece"]` (Crecen) y `[data-grupo="recorta"]` (Recortan), siempre en ese orden, con `data-cuenta`. Un grupo vacío muestra `Sin propuestas por ahora`.
- `cortes-fila` cada propuesta es `article.propuesta-fila[data-propuesta][data-plataforma][data-modo]` (no una tabla ancha). Desktop ancho (`>75rem`): cinco columnas con la cabecera alineada (acción, término y entidad, evidencia, aplicación, acciones). Desde `75rem` hacia abajo: dos columnas; primera linea entidad + importe (`.fila-compacta-entidad` / `.fila-compacta-importe`), segunda linea contexto + chips de diagnóstico (`.propuesta-chips`), después la etiqueta de la acción, la aplicación y el botón. A `40rem` solo se aprieta el relleno. El corte es `75rem` porque la cuadricula ancha exige ~1182 px contando sidebar, main y panel; por debajo, el panel recortaba el botón Rechazar (visto a 1050 px). El importe no se colorea: el color semántico vive en `.chip-dx` (`chip-dx-ok` Crece, `chip-dx-aviso` Recorta, `chip-dx-info` Práctica).
- `cortes-etiqueta` la etiqueta de `pause` sale por la entidad: keyword `Apagar palabra`, product_target `Apagar segmentación de producto`, product_ad `Pausar anuncio del producto`. `negative` es `Bloquear busqueda` y `harvest` `Capturar termino que vende`. El chip dice `Crece` / `Recorta`.
- `cortes-entidad` la fila pinta el `search_term` (texto libre, escapado) o el nombre, y debajo `nombre` (cuando hay término), `#<ad_entity_id>`, `propuesta #<id>`, la plataforma como «Amazon US» y el estado en español. Nunca el `external_id` de Amazon.
- `cortes-evidencia` el harvest muestra `ingreso moneda` en `.fila-compacta-importe` y `N ordenes · M clics` debajo; sin indicador, `—`. El chip del destino trae `motivo_es`; las hermanas se listan como `se negara tambien en: …`.
- `cortes-vence` filas `live`: `se aplica solo el <8 nov, 11:58>` + `propuesta el <fecha>`; filas `shadow`: `No se aplica: es práctica` + `El rechazo sí bloquea futuras propuestas`.
- `cortes-vacio` sin filas muestra `Sin propuestas pendientes: no hay nada esperando tu decisión.` dentro de `[data-propuestas-panel]`.
- `cortes-form` el boton `button[data-vetar="<id>"][aria-expanded="false"][aria-controls="form-<id>"]` revela `div.propuesta-detalle#form-<id>` (nace con `hidden`). El panel contiene `form[data-veto="<id>"]`: el efecto del rechazo, o en una fila `shadow` el aviso `Es de práctica: no se aplica aunque no la rechaces. El rechazo sí bloquea esta propuesta de verdad…`; la frase `Bloquea la propuesta durante los días que pongas abajo, contados desde hoy.`; `Días` (`name="dias"`), actor, token (placeholder «Token de escritura»), `Confirmar rechazo`. El token solo existe dentro del panel oculto. Tras el POST, `cortes.js` escribe `Rechazado hasta el <fecha larga> (hora del centro de México).` y un 422 sale como `Error: Días: <mensaje>.`. `cortes.js` sincroniza `aria-expanded` y enfoca el primer campo al abrir.
- `cortes-senal` bajo la fila de la propuesta puede ir `div.senal-jev` con la señal Jev guardada (origen y, en harvest, destino). `.senal-bloque .action-row` usa una sola columna para que `.action-body` ocupe todo el ancho disponible. Sin señal guardada no se pinta nada; si la lectura falla sale el chip `Señal Jev no disponible por ahora…`. La semilla baseline no trae señal; cuando el run la siembra, el drive mide por CDP el ancho calculado del contenido y guarda `04-senal-390.png` / `04-senal.json`.
- Ya no hay asesoría Jev por propuesta (se quitó en ARREGLOS 03 D-C): ni fila `tr.asesoria-jev`, ni chip `Asesoria Jev`, ni claves `asesoria` / `asesoria_disponible` en el JSON.
- `cortes-api` `GET /api/dashboard/cortes` es la misma cola; cada item trae `modo` (`live` o `shadow`) y `senal`. El contrato no cambia con el rediseno.
- `cortes-plataforma` la vista muestra plataformas mezcladas por fila (el mockup v3 no tiene rail) y la ruta no acepta filtro `plataforma`: NO se usa `_selector_plataforma.html` en esta pantalla. Si un bloque futuro agrega el filtro en `app/ui.py`, se envuelve el contenido en `.selector-plataforma-layout`.
- `cortes-bloqueos` en «Tus bloqueos» (`[data-tus-bloqueos]`) y tras enviar `form[data-bloqueo]`, el paso y el motivo se muestran en español mediante `Orbit.etiqueta` (`paso_bloqueo`: `Por aplicar`, `Aplicado`, `No se aplicó`, `Quitándose`, `Quitado`, `No se pudo quitar`, `Rechazado`, `Reanudado`; `motivo_bloqueo`: `por confirmar en Amazon`, `Amazon lo rechazó`, `Amazon no lo confirmó`, `Amazon todavía lo muestra`, `la señal cambió`, `ya estaba bloqueado`, `el motor ya lo está cortando`, `Amazon no respondió`, `no se pudo leer la lista de Amazon`, `Amazon no entregó la lista completa`, `Orbit no tiene los datos del grupo de anuncios en Amazon`, y `Amazon respondió con error` para cualquier `http_*`); un error del `fetch` cuyo `detail` es un código (`/^[a-z_]+$/`, como `candado`, `reconciliacion_pendiente`, `senal_ausente` o `no_vive`) se traduce con `motivo_bloqueo` (`Error: otro cambio de este término está en curso; vuelve a intentar en un minuto.`, `Error: Orbit todavía está confirmando en Amazon un cambio anterior de este término; vuelve a intentar en una hora.`, `Error: esa propuesta ya no existe; recarga la página.`, `Error: ese bloqueo ya no está activo; recarga la página.`). Los formularios de bloqueo, quitar y reanudar tambien nacen ocultos y su boton lleva `aria-expanded` / `aria-controls`.
- `cortes-contador` el numero del menu (`#propuestas-contador`, lo pinta `shell.js`) cuenta solo los items `live`; su `aria-label` es `N pendientes (M de práctica)`.
- `cortes-css` la pantalla carga `app/static/css/cortes.css` desde `{% block estilos %}` (no toca `dashboard.css`). Solo usa tokens (`--surface`, `--ink`, `--muted`, `--line`, `--good`, `--warn`, `--bad`), de modo que dia y noche salen del tema. La fila compacta y los paneles reutilizan los componentes compartidos del bloque 1 (`.fila-compacta-*`, `.chip-dx-*`, `.panel-edicion`-style, `.form-campo`, `.form-acciones`). Cero `style=`, `<style>` y `onclick=` por la CSP `default-src 'self'`.

## How to get to it (user POV)

- Elegir `Oportunidades` en el sidebar o la tab bar (`<a href="/cortes">`) y después `Propuestas` en la subnavegación. `/propuestas` es el mismo HTML.
- Pulsar `Rechazar` en una fila para ver el panel con días/actor/token (el submit real queda fuera del baseline).

## Driving it with curl

Preconditions:

- Doctor en verde.
- Semilla: una fila `pending_veto` kind `negative`, search_term `zapato blanco`, plataforma `amazon_us`.
- Migraciones de esquema de `migrations/` aplicadas, incluida 0002 (`apply_queue`). Los parches de datos con `_reversa_` (hoy 0011) no van en esta base vacia.
- Si falta 0002, `apply_queue` no existe y `/cortes` devuelve 500; ese run no es valido.

- **Abrir Cortes.** Corre `curl -sS "$BASE/cortes"`. Status 200. El HTML contiene `data-pantalla="cortes"`, el `h2` `Propuestas pendientes de decisión`, `[data-propuestas-panel]`, `Pendientes · <n>`, `<n> en vivo · <m> de práctica`, `data-grupo="crece"` y `data-grupo="recorta"` (Crecen antes que Recortan).
- **Leer la fila sembrada.** El HTML contiene `article.propuesta-fila[data-propuesta]`, el chip `Recorta`, `zapato blanco`, entidad `Campana A`, la columna `Evidencia`, `se aplica solo el` (la semilla es `live`), `propuesta el`, `button` con `data-vetar=` y `aria-expanded="false"`, y `div.propuesta-detalle#form-<id>` con `hidden` que envuelve `form` con `data-veto=`, `durante los días que pongas abajo`, `Confirmar rechazo`, inputs `name="dias"` (value 30, label `Días`), `name="actor"`, `name="token"` (placeholder `Token de escritura`). Una fila sembrada con `modo='shadow'` muestra el chip `Práctica` y `No se aplica: es práctica`. El HTML no contiene `asesoria-jev` ni `Asesoria Jev` (check `sin_asesoria_jev`).
- **Estado vacio (solo si dropeas la cola).** El HTML entonces contiene el parrafo `Sin propuestas pendientes`. No lo afirmes contra la semilla baseline.
- **Confirmar lado JSON.** Corre `curl -sS "$BASE/api/dashboard/cortes"`. Status 200. Un item tiene `kind` `negative`, `search_term` `zapato blanco`, `estado` `pending_veto`, `modo` `live`. Ni la respuesta trae `asesoria_disponible` ni ningún item trae `asesoria` (check `api_sin_asesoria`).
- **Proof.** Guarda HTML y JSON bajo `evidence/<run_id>/cortes/`. No POSTees `/api/ads-optimizer/veto` salvo que el run tenga `ORBIT_SECRETS_DIR` y `ORBIT_DSN_ADMIN` desechables y lo declares.

- `cortes-texto-extensible` la evidencia de señales usa `details.texto-extensible`, limitada a tres líneas en móvil con expansión nativa y sin JavaScript.

## Gotchas

- El click de Rechazar lo cablea `/static/js/cortes.js`. Un `onclick=` inline lo bloquea la CSP.
- El token va en el header `x-orbit-token`, nunca en query string.
- `search_term` es texto del comprador: debe ir escapado en el HTML.
- Una fila `shadow` nunca vence ni se aplica (trigger de `migrations/0002_apply.sql`), pero vetarla sí bloquea la clave: `apply_cola._SQL_CLAVES_BLOQUEADAS` no filtra por `modo`.
- Conducir el veto contra la base viva de goncloud esta fuera de esta skill.
- El chequeo `columna_evidencia` del helper acepta `Evidencia` (rediseno) o el histórico `Por que` del fixture.
- No bajes el corte compacto de `75rem`: entre 1025 y ~1180 px la cuadricula de cinco columnas no cabe y `.propuestas-panel` recorta el botón Rechazar (queda fuera del panel y sin hit de puntero). A 1440 px la cabecera de cinco columnas debe seguir visible.
