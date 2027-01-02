# Metas de campaña (`/settings/goals`)

Vista propia de Configuración (bloque 9) con las metas por campaña, su prioridad y su edición, una plataforma por vista. Reutiliza la subnavegación de Configuración y el selector `_selector_plataforma.html` (rail de 190 px / hoja inferior). La escritura es el mismo `form[data-settings-goal]` de `settings.js`; aquí solo se verifica la lectura.

## Sub-features

- `goals-nav` abre `/settings/goals` desde `nav.subnavegacion` (o el `<select>` móvil y «Ir») y marca `aria-current="page"`; el enlace `Configuración` del sidebar marca `aria-current="true"`.
- `goals-sesion`: `section.sistema-resumen.superficie.settings-sesion` con h2 «Metas de campaña», `config_version_id`, modo global y el token bajo `details.detalle-progresivo.settings-token` cerrado.
- `goals-plataforma`: `section.tarjeta.settings-plataforma[data-plataforma]` por `amazon_us` / `amazon_mx`, ocultas salvo la primera. Cabecera con moneda, meta de plataforma y «Los modos se consultan aquí».
- `goals-hero`: número de goals de campaña de la plataforma, activas, apagadas/fuera del motor y, sin metas, «La meta de plataforma manda en todas las campañas.».
- `goals-prioridad`: aviso de prioridad: la meta de campaña manda sobre plataforma, margen y meta manual, aun apagada.
- `goals-panel`: `section.goals-panel` con «Metas por campaña» y filas `article.goals-fila[data-goal]`. Solo renderiza goals `scope=campaign` de esa plataforma (el goal de plataforma vive en `/settings`). La cabecera de tabla (`goals-tabla-cab`) se oculta en móvil.
- `goals-fila`: nombre con `data-dato-libre`, «Meta #id · campaña #id», meta (`—` y «Sin meta» cuando falta), pujas mín./máx. (`— / —` y «Sin límites» cuando faltan; moneda aparte), modo (lectura) y prioridad (`pisa_a` en llano: «manda sobre la meta...») con chip `Activa`/`Apagada`. No se colorean importes.
- `goals-editor`: `details.goals-editor` cerrado por fila con `form[data-settings-goal="<id>"]`, campos `target_acos_pct`, `bid_floor`, `bid_ceiling` y `enabled`, nota «Modo: <modo> · solo lectura» y el botón «Guardar meta de campaña».
- `goals-movil`: en 40rem la fila se apila en dos columnas (nombre a la izquierda, target a la derecha) y las etiquetas semánticas salen con `data-etiqueta` («Meta de ACoS», «Pujas mín. / máx.», «Modo», «Prioridad»; la etiqueta visible del editor es «Meta de ACoS (%)»), sin scroll horizontal.
- `goals-pie`: «Los datos ausentes se muestran como —, nunca como cero. Las metas de campaña no cambian en temporada alta.».
- `goals-contrato`: el POST es `POST /api/ads-optimizer/goals/<id>` con `x-orbit-token`; no cambia con el bloque 9.

## How to get to it (user POV)

- `Configuración` en el sidebar, luego `Metas de campaña` en la subnavegación (o el select móvil y «Ir»).
- Cambiar de plataforma en el rail (escritorio) o en la hoja del disparador (móvil).
- Abrir «Editar» de una fila para ver el formulario; el token está en su propio `details` arriba.

## Driving it with curl

- Precondition: doctor en verde; la semilla trae un goal `scope=platform` de amazon_us y ningún goal `scope=campaign`, así que la vista muestra «sin metas de campaña».
- `curl -sS "$BASE/settings/goals"` → 200, `data-pantalla="goals"`, `data-selector-plataforma`, `data-settings-goal` solo de plataforma en `/settings`; en `/settings/goals` la tabla «Metas por campaña», `sin metas de campaña`, `id="settings-token"` cerrado y ninguna `[data-temporada]`.
- Con metas de campaña sembradas, cada fila trae `data-goal`, `data-settings-goal` y las etiquetas `data-etiqueta`.
- El JSON gemelo sigue siendo `GET /api/dashboard/settings`; `goals` trae `scope` en cada entrada.

## Gotchas

- `/settings` conserva el editor del goal de plataforma (`data-settings-goal`); la separación es la tabla de goals `scope=campaign`, que solo vive aquí.
- Un goal apagado sigue sacando la campaña del motor; el chip «Apagada» es estado del goal, no del modo.
- Una meta ausente se pinta `—` con «Sin meta», nunca 0.
- No hay POST en el baseline: «Guardar meta de campaña» escribe con `x-orbit-token`.
