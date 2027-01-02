# Settings (`/settings`)

Configuración es un grupo con tres vistas: **Plataformas** (`/settings`), **Temporadas de venta** (`/settings/temporadas`) y **Metas de campaña** (`/settings/goals`). Las tres comparten la subnavegación del bloque 1 (enlaces en escritorio y `<select>` nativo con «Ir» en móvil) y el selector de una plataforma por vista (`_selector_plataforma.html`: rail de 190 px en escritorio y hoja inferior en móvil).

Esta ficha cubre **Plataformas**. La cascada de metas, topes, interruptor de margen, clave de guardado, subida rápida de pujas y motores se editan aquí; el modo global y la captura de búsquedas solo se consultan. Temporadas y Metas viven en [temporadas.md](./temporadas.md) y [goals.md](./goals.md). En el baseline de esta skill solo se verifica la lectura: POST `/api/ads-optimizer/settings/{platform}` y los POST de goals piden `x-orbit-token` y escriben.

## Sub-features

- `settings-nav` abre `/settings` desde el pie del sidebar y marca `aria-current="page"`. En las vistas hermanas el enlace del sidebar marca `aria-current="true"` y la subnavegación marca el destino exacto con `aria-current="page"`.
- `settings-subnavegacion`: `nav.subnavegacion` con `Plataformas`, `Temporadas de venta` y `Metas de campaña`; en móvil el mismo grupo se elige con `#subnavegacion-select` y se confirma con `#subnavegacion-ir` (`shell.js`).
- `settings-sesion`: `section.sistema-resumen.superficie.settings-sesion` muestra el alcance, `config_version_id`, modo global («Modo global (solo lectura): Práctica») y el token dentro de `details.detalle-progresivo.settings-token` (cerrado al cargar). El campo `#settings-token` (placeholder «Clave para guardar cambios») es único por vista. Cada formulario conserva un solo `button.accion-primaria[type="submit"]`.
- `settings-plataforma-selector`: `div.settings-layout.selector-plataforma-layout` con el parcial `_selector_plataforma.html`. El rail lista `a[href="#plataforma-<id>"]`; la hoja móvil nace `hidden`. Al cargar solo el primer panel (`section.settings-plataforma[data-plataforma]`) está visible; los demás llevan `hidden`. `settings.js` cambia el panel visible, actualiza `seleccionada`/`aria-current`, el texto del disparador y el hash `#plataforma-<id>` sin recargar. El parcial escala a N canales.
- `settings-plataforma` una `section.tarjeta.settings-plataforma` por `amazon_us` / `amazon_mx` (h3 «Amazon US (USD)») con una cabecera `settings-hero` (meta vigente, margen, pujas, subida rápida y precios), la línea «Meta vigente: `25.00 %` · viene de: <procedencia en español>» (con un ciclo que guardó bloque `target`, el « · ajuste del <día>» va en CUALQUIER meta: la del margen, la manual de Ajustes y la propia de la plataforma; sin ningún ciclo no hay fecha; si el motor no pudo medir el margen dice «viene de: Ajustes (el motor no pudo medir el margen y va acercando la meta a la de Ajustes) · ajuste del <día>»; si la meta propia de la plataforma se guardó después del ciclo, la línea muestra la meta que ese ajuste aplicó —la que el ciclo congeló en `target_acos_ciclo`— y si no hay evidencia dice «sin dato · último ciclo: <día>»; debajo va `p[data-meta-config-nueva]` con «La configuración vigente se guardó después del ajuste del <día>: entra en el siguiente ajuste.» o, cuando lo pendiente es la meta propia, «La meta de la plataforma cambió después del ajuste del <día>: la de <X> % entra en el siguiente ajuste.») y el editor bajo `details.settings-editor`. Dentro del `form[data-settings-config]` siguen meta manual, margen, confianza, motor de pujas, subida rápida de pujas (fieldset `[data-recuperacion]`, radios Apagada/Práctica/En vivo y memoria de la puja más alta 90-730), motor de precios y caps. Los caps (`input[name="cap_<kind>"]`) son `type="text"` con `inputmode="numeric"`: conservan el texto crudo para poder rechazar `1,000`. El botón dice «Guardar configuración de Amazon US». La meta de plataforma vive en `details.settings-goal-editor` (`form[data-settings-goal]`) y muestra «Esta meta no cambia en temporada alta.».
- `settings-cuotas` una cuota modificada que no sea un entero no negativo (`1,000`, `1.5`, `-1`, `abc`) pinta en `[data-estado]` «Error: el tope diario de <nombre> debe ser un número entero, sin comas ni decimales (llegó <texto>).» y no hace POST; una cuota omitida conserva su valor. El backend decide con `apply_cuota.cap_desde_settings`: `null` explícito, booleanos y fracciones ilegibles dan 422 sin crear `config_version`; un entero válido guarda una fila nueva.
- `settings-separacion`: `/settings` no renderiza el calendario de temporadas (`data-temporada`) ni la tabla de metas de campaña (`Metas por campaña`); solo la meta de plataforma. La tabla de metas de campaña vive en `/settings/goals`.
- `settings-api` `GET /api/dashboard/settings` sigue siendo el mismo snapshot que alimenta las tres vistas; no cambia con el bloque 9.
- `settings-css-js`: `settings.html` carga `app/static/css/settings.css` en `{% block estilos %}` (no pisa `dashboard.css`) y `settings.js` en `{% block scripts %}`. La CSP `default-src 'self'` se mantiene: cero `<style>`, cero `style=`, cero `onclick=` y cero JS inline.

## How to get to it (user POV)

- Elegir `Configuración` al pie del sidebar (`<a href="/settings">`).
- Cambiar de vista con `Plataformas`, `Temporadas de venta` o `Metas de campaña` en la subnavegación (o el `<select>` móvil y «Ir»).
- Elegir la plataforma en el rail (escritorio) o en la hoja del disparador (móvil).
- Abrir `Clave para guardar cambios` y `Editar configuración de …` para editar; los formularios no se muestran hasta abrirlos.

## Driving it with curl

Preconditions:

- Doctor en verde.
- Semilla: `config_version` con `ads_optimizer_mode=shadow` y un goal de plataforma amazon_us a 25%. Para ver el equilibrio con margen vigente hace falta la cadena de vistas de margen (0015+0016+0086+0092, como `test_api_dashboard._db_temporal`) y ventas con costo (`test_temporada01_i._siembra`); sin ellas la linea de equilibrio muestra la razon en llano («sin margen medido en la ventana»).

- **Partir de Resumen.** Corre `curl -sS "$BASE/"`. Status 200 y `data-pantalla="resumen"`.
- **Seguir el nav.** Corre `curl -sS "$BASE/settings"`. Status 200. El HTML contiene `data-pantalla="settings"`, `h1` `Configuración`, `h2` `Configuración`, `href="/settings"` junto a `aria-current="page"`, `id="settings-token"`, `class="subnavegacion"` con los enlaces `/settings/temporadas` y `/settings/goals`, `class="settings-layout selector-plataforma-layout"`, `data-selector-plataforma`, `id="plataforma-amazon_us"` visible, `id="plataforma-amazon_mx" hidden`, `Meta de la plataforma` y `25.00`.
- **Separación.** `/settings` NO contiene `data-temporada` ni `Metas por campaña`; `/settings/temporadas` contiene `data-temporada` y 12 `data-mes=`; `/settings/goals` contiene `Metas por campaña` y `form[data-settings-goal]`, y no contiene `data-temporada`.
- **Divulgacion progresiva.** `#settings-token` vive dentro de un `details.settings-token` cerrado; `form[data-settings-config]` y `form[data-settings-goal]` viven dentro de `details` cerrados. El HTML conserva `data-settings-config`, `data-settings-goal` y todos los nombres de campo.
- **Confirmar lado JSON.** Corre `curl -sS "$BASE/api/dashboard/settings"`. Status 200. `modo_global` es `shadow`. `temporada_form` trae los 12 meses prellenados y los defaults del formulario (30/21/2/25 y topada 90/5). `plataformas` trae amazon_us con `target_vigente.valor` `25.00`, `peldano` `goal_plataforma`, `target_ajuste` (`fecha`, `config_despues`, `sin_medir`), `meta_alta` `25` y `temporada.linea` (o `temporada.razon` sin dato). Hay un goal `scope=platform` de amazon_us. No hay goal `scope=campaign`.
- **Proof.** Guarda HTML de `/`, `/settings`, `/settings/temporadas` y `/settings/goals` mas el JSON bajo `evidence/<run_id>/settings/`. O corre `.cursor/skills/verify-orbit/helpers/orbit-verify drive-settings`.

## Gotchas

- El submit lo cablea `/static/js/settings.js` con header `x-orbit-token`. No POSTees escritura en el baseline.
- `settings.js` cambia de plataforma sin recargar: oculta los paneles no elegidos, actualiza `seleccionada`/`aria-current`, el `<strong>` del disparador y el hash. Si el hash apunta a una plataforma, esa abre al cargar.
- `settings.js` solo activa la tarjeta de temporadas cuando existe `[data-temporada]`; en `/settings` y `/settings/goals` no hay tarjeta y el JS no toca nada de temporadas.
- Los textos de error de la tarjeta son los de `temporada.valida` y llegan tal cual en el `detail` del 422 («Error: Escribe un número, no sí o no.» con true/false en un campo de número).
- amazon_mx puede mostrar un peldano `default` si no hay goal sembrado (sin etiqueta propia: sale humanizado, «Default»). Eso es la cascada del motor, no un hueco de template.
- `margen_habilitado` es "clave presente", no un booleano inventado. La semilla no prende margen.
- Mode global ausente se pinta `—`. La semilla trae `shadow`.
- Los caps del formulario son `input[type="text"][inputmode="numeric"]`, no `type=number`: `1,000` se ve tal cual, pinta el error de `settings-cuotas` y no hay POST. En el wire, `caps` con `null` explícito, booleano o fracción ilegible responde 422 sin crear `config_version`; omitir la llave conserva la cuota.
- `details:not([open]) > *:not(summary)` se fuerza a `display: none` en `settings.css` para que las reglas de layout no revivan token, editores ni metas cerrados.
