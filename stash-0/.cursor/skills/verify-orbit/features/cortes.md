# Propuestas (`/cortes`)

Cortes lista la cola de pause/negative/harvest en `pending_veto` o `released` (`items`), las propuestas de campana (`propuestas_campana`) y los bloqueos de Jev (`bloqueos_jev` + `div[data-tus-bloqueos]`). El usuario puede abrir el mini-form Rechazar (o Descartar en propuestas de campana). En el baseline de esta skill solo se verifica la lectura: los POST autentican con `x-orbit-token` y escriben.

## Sub-features

- `cortes-nav` abre `/cortes` y marca `aria-current="page"`.
- `cortes-tabla` parte la cola en `Crecen` y `Recortan`. Columnas: Tipo (chip Crece/Recorta + etiqueta), Entidad (`linea_entidad` + ids), Search term, Por que, Vence (`se aplica solo el …` + estado y encolado en detalle), Accion. Puede incluir filas opcionales `tr.senal-jev` y `tr.asesoria-jev`.
- `cortes-vacio` sin filas muestra `sin propuestas pendientes: la cola no tiene filas esperando decision.`
- `cortes-form` el boton `data-vetar="<id>"` revela `form[data-veto="<id>"]` (efecto del rechazo, dias, actor, token, `Confirmar rechazo`).
- `cortes-campana-y-bloqueos` tarjeta condicional `Campañas` (`propuestas_campana`, con `button[data-descartar]` y `form[data-descarte]`), tarjeta condicional `Búsquedas que Jev marca como ajenas` (`bloqueos_jev.interruptor`) y tarjeta `Tus bloqueos` (`div[data-tus-bloqueos]`, con `<p>sin bloqueos</p>` en vacio).
- `cortes-api` `GET /api/dashboard/cortes` expone `items`, `propuestas_campana`, `asesoria_disponible`, `senal_disponible`, `bloqueos_jev` y `bloqueos_disponibles`.

## How to get to it (user POV)

- Elegir `Propuestas` en el sidebar (`<a href="/cortes">`). `/propuestas` es el mismo HTML.
- Pulsar `Rechazar` en una fila para ver el form (el submit real queda fuera del baseline).

## Driving it with curl

Preconditions:

- Doctor en verde.
- Semilla: una fila `pending_veto` kind `negative`, search_term `zapato blanco`, plataforma `amazon_us`.
- Migraciones de esquema de `migrations/` aplicadas, incluida 0002 (`apply_queue`). Los parches de datos con `_reversa_` (hoy 0011) no van en esta base vacia.
- Si falta 0002, `apply_queue` no existe y `/cortes` devuelve 500; ese run no es valido.

- **Abrir Cortes.** Corre `curl -sS "$BASE/cortes"`. Status 200. El HTML contiene `data-pantalla="cortes"` y `h2` `Propuestas pendientes de decision`.
- **Leer la fila sembrada.** El HTML contiene bloques `Crecen` y `Recortan`, columnas `Tipo` / `Por que`, chip `Recorta`, `zapato blanco`, entidad `Campana A`, `pending_veto` en el detalle de Vence (no como chip), `button` con `data-vetar=`, y `form` con `data-veto=`, `Confirmar rechazo`, inputs `name="dias"` (value 30), `name="actor"`, `name="token"`.
- **Estado vacio (solo si dropeas la cola).** El HTML entonces contiene el parrafo `sin propuestas pendientes`. No lo afirmes contra la semilla baseline.
- **Confirmar lado JSON.** Corre `curl -sS "$BASE/api/dashboard/cortes"`. Status 200. Un item tiene `kind` `negative`, `search_term` `zapato blanco`, `estado` `pending_veto`.
- **Proof.** Guarda HTML y JSON bajo `evidence/<run_id>/cortes/`. No POSTees `/api/ads-optimizer/veto` salvo que el run tenga `ORBIT_SECRETS_DIR` y `ORBIT_DSN_ADMIN` desechables y lo declares.

## Gotchas

- El click de Rechazar lo cablea `/static/js/cortes.js`. Un `onclick=` inline lo bloquea la CSP.
- El token va en el header `x-orbit-token`, nunca en query string.
- `search_term` es texto del comprador: debe ir escapado en el HTML.
- Conducir el veto contra la base viva de goncloud esta fuera de esta skill.
