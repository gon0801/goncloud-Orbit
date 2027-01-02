# Temporadas de venta (`/settings/temporadas`)

Vista propia de Configuración (bloque 9) con el calendario anual global y las reglas de inversión, y una plataforma por vista para la meta de temporada alta y el modo. Reutiliza la subnavegación de Configuración y el selector `_selector_plataforma.html` (rail de 190 px / hoja inferior). La escritura es la misma de siempre: POST de `settings.js`, aquí solo se verifica la lectura.

## Sub-features

- `temporadas-nav` abre `/settings/temporadas` desde `nav.subnavegacion` (o el `<select>` móvil y «Ir») y marca `aria-current="page"`; el enlace `Configuración` del sidebar marca `aria-current="true"`.
- `temporadas-sesion`: `section.sistema-resumen.superficie.settings-sesion` con h2 «Temporadas de venta», `config_version_id`, modo global (solo lectura), «hora UTC» y el token bajo `details.detalle-progresivo.settings-token` cerrado.
- `temporadas-hero`: mes y temporada de hoy (`hoy.month` sobre `temporada_form.meses`), si el calendario está guardado o solo sugerido, y chips de config y modo global.
- `temporadas-calendario`: `div.temporadas-calendario` con 12 `select[data-mes="1..12"]` (Baja/Normal/Alta) prellenados; el mes de hoy lleva `mes-actual` y los meses de alta llevan `mes-alta` (el JS mantiene la clase al cambiar). Leyenda «Baja o normal / Alta».
- `temporadas-reglas`: cuatro `input[data-temporada-campo]`: `reduccion_baja_pct` (5-30), `dias_preparacion` (7-42), `mult_cortes_baja` (1-3) y `aumento_presupuesto_alta_pct` (0-100).
- `temporadas-plataforma`: `section.tarjeta.settings-plataforma[data-plataforma]` por `amazon_us` / `amazon_mx`, ocultas salvo la primera. Dentro: «Aplicación en <plataforma>», `data-frase-meta` («Hoy tu meta es <X> % (sale de tu margen; ajuste del <día>).»; si la meta es la manual de Ajustes o la propia de la plataforma dice solo «Hoy tu meta es <X> % (ajuste del <día>).», sin hablar del margen, y sin ningún ciclo dice «Hoy tu meta es <X> %.», sin fecha; si el motor no pudo medir el margen dice «el motor no pudo medir el margen y va acercando la meta a la de Ajustes»; si la meta propia de la plataforma se guardó después del ciclo, la frase dice «Hoy no se sabe qué meta fijó el último ajuste (último ciclo: <día>): la meta de la plataforma cambió después; la de <X> % entra en el siguiente ajuste.» cuando el ciclo no congeló el valor anterior; y si la config vigente se guardó después del ajuste cierra «La configuración vigente se guardó después del ajuste del <día>: entra en el siguiente ajuste.» o, con la meta propia pendiente, «La meta de la plataforma cambió después del ajuste del <día>: la de <X> % entra en el siguiente ajuste.»), `data-linea-equilibrio`, `data-razon-equilibrio` y `data-aviso-rojo` (siempre existen, ocultos cuando no aplican), «N campañas con meta propia no cambian.», meta de alta `input[data-meta-alta]` (10-45) y radios `name="modo_<plataforma>"` (Apagado/Práctica/En vivo). Durante una baja, cada bloque muestra `[data-temporada-estado]` con conteos y `[data-mantener-pausada]`.
- `temporadas-baja`: si la config vigente está en baja, el aviso global `[data-temporada-baja]` con «Terminar la baja hoy» (`[data-terminar-baja]`) bajo su propio `details`.
- `temporadas-topada`: `details` «Criterio de presupuesto agotado» con `input[data-topada-campo="pct"]` (50-100) y `[data-topada-campo="dias"]` (1-7).
- `temporadas-previa`: `details[data-vista-previa]` «Así queda tu año» con `[data-frase-hoy]`, `[data-aviso-cambio]`, `[data-proximos]` y `[data-error-previa]`; el JS las llena con GET `/api/ads-optimizer/temporada/vista-previa` (sin token).
- `temporadas-guardar`: `details.temporadas-guardar` cerrado con `[data-guardar-temporada]` y `[data-estado-temporada]`. Sin calendario guardado, guardar los valores sugeridos es el cambio.
- `temporadas-contrato`: el contenedor `[data-temporada]` conserva `data-config-id`, `data-guardada`, `data-fin-anticipado` y `data-mantener-pausadas`. El POST sigue yendo a `/api/ads-optimizer/settings/amazon_mx` (el path solo nombra el label) y a `/api/ads-optimizer/temporada/terminar-baja`, `/api/ads-optimizer/temporada/mantener-pausada`.

## How to get to it (user POV)

- `Configuración` en el sidebar, luego `Temporadas de venta` en la subnavegación (o el select móvil y «Ir»).
- Cambiar de plataforma en el rail (escritorio) o en la hoja del disparador (móvil).
- Abrir el token, los detalles de la baja, el criterio de presupuesto, «Así queda tu año» o «Guardar temporadas» para verlos.

## Driving it with curl

- Precondition: doctor en verde; la semilla trae `temporada_form` y un goal de plataforma amazon_us a 25 %.
- `curl -sS "$BASE/settings/temporadas"` → 200, `data-pantalla="temporadas"`, `data-selector-plataforma`, `data-temporada`, 12 `data-mes=`, 4 `data-temporada-campo=`, 2 `data-meta-alta=`, `Calendario anual`, `Reglas de inversión`, `Así queda tu año`, `Guardar temporadas`, `id="settings-token"` dentro de un `details` cerrado y `data-guardar-temporada` dentro de otro `details` cerrado.
- El JSON gemelo sigue siendo `GET /api/dashboard/settings`; `temporada_form` trae los 12 meses y `campana_topada`.
- `GET /api/ads-optimizer/temporada/vista-previa?...` es lectura sin token; un número con coma da 422 «Escribe solo el número, por ejemplo 30.».

## Gotchas

- No hay POST en el baseline: los botones de guardar y terminar baja escriben con `x-orbit-token`.
- El calendario y las reglas son globales; solo la meta de alta y el modo son por plataforma. Los paneles ocultos siguen en el DOM para que el POST lleve ambas plataformas.
- En `/settings` no existe `[data-temporada]`, así que `settings.js` no ejecuta la vista previa ni el guardado de temporadas.
