# Revisión de cierre acotada — AUTO05-00

**VEREDICTO: BLOQUEADO PARA AUTO05-00 (NO APROBADO)**

Se comprobaron únicamente los 5 hallazgos de [REVISION-NEON.md](file:///Users/dn/dev/goncloud-Orbit/docs/evidencia/auto-05/plan/REVISION-NEON.md) sobre [2026-12-13-auto-05-presupuestos.md](file:///Users/dn/dev/goncloud-Orbit/docs/superpowers/plans/2026-12-13-auto-05-presupuestos.md): **4 están resueltos de forma coherente (hallazgos 1, 2, 4 y 5)** y **1 sigue parcialmente abierto como P1 concreto (hallazgo 3)**. No se abrió ningún hallazgo fuera de esos cinco ni se modificó el repositorio.

---

## Estado de los 5 hallazgos

| # | Hallazgo | Estado | Evidencia en el plan |
|---|---|---|---|
| 1 | `FOR UPDATE` y enlace de reversa | **RESUELTO** | `crea_lote_cambio_total` usa `pg_advisory_xact_lock(hashtextextended('presupuesto_auth:' || autorizacion_total_id, 0))` tomado siempre tras `presupuesto:<grupo_id>`, respaldado por índice único parcial `live`, conservando solo `SELECT` para `app_decide`. Se eliminó la columna mutable de `presupuesto_reversa_autorizacion`; el único enlace 1:1 vive en `presupuesto_lote.reversa_autorizacion_id UNIQUE` ([líneas 237, 244, 261, 263, 265, 489](file:///Users/dn/dev/goncloud-Orbit/docs/superpowers/plans/2026-12-13-auto-05-presupuestos.md#L237-L265)). |
| 2 | Unicidad `budget` por lote | **RESUELTO** | `0105` acota `decision_unica_entidad_ciclo` a `WHERE kind IN ('bid', 'pause', 'resume')`, exige `decision.presupuesto_lote_id IS NOT NULL` solo en `kind='budget'` y crea `decision_unica_budget_lote` sobre `(presupuesto_lote_id, ad_entity_id)`; la reversa `0105` restaura el índice original ([líneas 224, 253, 267](file:///Users/dn/dev/goncloud-Orbit/docs/superpowers/plans/2026-12-13-auto-05-presupuestos.md#L224-L267)). |
| 3 | Recuperación/reversa tras ciclo cerrado y modo bids `off/shadow` | **ABIERTO (P1)** | Resuelve el techo de `app/cycle.py` (`cycle_presupuesto.py`), `_plan_de_hoy`/`_atiende` y la reversa autorizada en `off` vía `presupuesto-recupera`, pero deja dos huecos concretos en el runbook del piloto y en el camino `bids off/shadow` + `presupuestos live`/`cambio_total` nuevo (detalle abajo). |
| 4 | `GRANT` de `ads_campana_config_observation` | **RESUELTO** | `0105` agrega `GRANT INSERT ON ads_campana_config_observation TO app_decide` y `GRANT USAGE, SELECT ON SEQUENCE ads_campana_config_observation_id_seq TO app_decide`, verificado en `tests/test_migracion_0105.py`; la reversa `0105` solo los revoca si `ubicacion_evaluacion` no existe ([líneas 28, 232-233, 267, 496](file:///Users/dn/dev/goncloud-Orbit/docs/superpowers/plans/2026-12-13-auto-05-presupuestos.md#L232-L267)). |
| 5 | Invocador y precedencia de `cambio_total` | **RESUELTO** | `AUTO05-05` define `procesa_autorizaciones_pendientes(...)` al inicio de la fase de presupuestos, lee autorizaciones vigentes sin lote `live` ordenadas por `id`, invoca `crea_lote_cambio_total` antes de `redistribucion` (excluyendo al grupo si crea lote o falla por base/vencimiento/lote abierto), y `_plan_de_hoy` + `presupuesto-recupera` incluyen esas autorizaciones tras ciclo cerrado ([líneas 291, 295, 411, 433-435, 483](file:///Users/dn/dev/goncloud-Orbit/docs/superpowers/plans/2026-12-13-auto-05-presupuestos.md#L411-L483)). |

---

## Único bloqueante abierto (P1 — dentro del hallazgo 3)

### 3. [P1] Contradicción en el runbook del piloto tras `shadow` y brecha de cliente/compuerta cuando bids está en `off/shadow` y presupuestos crea lote nuevo `live`

- **Rutas y líneas:**
  - [2026-12-13-auto-05-presupuestos.md](file:///Users/dn/dev/goncloud-Orbit/docs/superpowers/plans/2026-12-13-auto-05-presupuestos.md#L24-L25)
  - [2026-12-13-auto-05-presupuestos.md](file:///Users/dn/dev/goncloud-Orbit/docs/superpowers/plans/2026-12-13-auto-05-presupuestos.md#L289-L295)
  - [2026-12-13-auto-05-presupuestos.md](file:///Users/dn/dev/goncloud-Orbit/docs/superpowers/plans/2026-12-13-auto-05-presupuestos.md#L317-L321)
  - [2026-12-13-auto-05-presupuestos.md](file:///Users/dn/dev/goncloud-Orbit/docs/superpowers/plans/2026-12-13-auto-05-presupuestos.md#L512-L530)
  - [cycle.py](file:///Users/dn/dev/goncloud-Orbit/app/cycle.py#L702-L716)
  - [cycle_apply.py](file:///Users/dn/dev/goncloud-Orbit/app/cycle_apply.py#L233-L270)
  - [cycle_apply.py](file:///Users/dn/dev/goncloud-Orbit/app/cycle_apply.py#L384-L404)

- **Escenarios concretos:**
  1. **La sonda `live` del piloto queda sin comando ejecutable el mismo día tras `shadow`:**
     - En `AUTO05-05` Step 5.2 ([líneas 512-518](file:///Users/dn/dev/goncloud-Orbit/docs/superpowers/plans/2026-12-13-auto-05-presupuestos.md#L512-L518)), el operador ejecuta `python -m app.cli cycle --platform "$PLAT"` en `shadow`, lo que cierra el ciclo de hoy (`decision_committed_at` de hoy) y crea solo un lote `shadow` (que nunca se aplica en `live`, [líneas 25 y 308](file:///Users/dn/dev/goncloud-Orbit/docs/superpowers/plans/2026-12-13-auto-05-presupuestos.md#L25)).
     - En Step 5.3 ([líneas 520-526](file:///Users/dn/dev/goncloud-Orbit/docs/superpowers/plans/2026-12-13-auto-05-presupuestos.md#L520-L526)), el operador cambia a `live` y ejecuta `python -m app.cli presupuesto-recupera --platform "$PLAT" --grupo-id "$GRUPO"`, seguido de Step 5.4 («Ejecutar la sonda real pequeña», sin comando).
     - Pero según la [línea 295](file:///Users/dn/dev/goncloud-Orbit/docs/superpowers/plans/2026-12-13-auto-05-presupuestos.md#L295) (y la prueba de [líneas 317-320](file:///Users/dn/dev/goncloud-Orbit/docs/superpowers/plans/2026-12-13-auto-05-presupuestos.md#L317-L320)), `presupuesto-recupera` **nunca abre un origen nuevo**, solo continúa lotes `live` abiertos, autorizaciones `cambio_total` pendientes o reversas autorizadas, y **sin trabajo pendiente devuelve `sin_trabajo` sin llamadas externas**.
     - Resultado: en Step 5.3 devuelve `sin_trabajo` (no crea ni aplica la sonda), `cycle --platform "$PLAT"` en Step 5.4 saldría por ciclo cerrado hoy, `cycle --forzar` no figura y re-ejecutaría bids/cortes el mismo día, y doblar `presupuesto-recupera` para crear redistribución violaría su invariante (omite `metricas_listas.guarda` y no debe decidir política nueva sin métricas frescas). La reversa en Step 5.5 sí funciona con `presupuesto-recupera`, pero la sonda de Step 5.3-5.4 no tiene camino coherente.
  2. **Desacoplamiento incompleto cuando `ads_optimizer_mode` es `off/shadow` y presupuestos crea un lote nuevo `live` o `cambio_total`:**
     - La [línea 24](file:///Users/dn/dev/goncloud-Orbit/docs/superpowers/plans/2026-12-13-auto-05-presupuestos.md#L24) establece que `ads_optimizer_mode` no acota presupuestos.
     - Sin embargo, la [línea 289](file:///Users/dn/dev/goncloud-Orbit/docs/superpowers/plans/2026-12-13-auto-05-presupuestos.md#L289) solo indica que `_fase_reconciliacion` construye el cliente «cuando hay lotes abiertos o reversa autorizada, aunque bids esté `off/shadow`». En [cycle_apply.py](file:///Users/dn/dev/goncloud-Orbit/app/cycle_apply.py#L233-L259), la rama `modo.modo != "live"` además devuelve `_Reconciliacion(aplicador=None, ...)`. Si bids está en `off` o `shadow` y no existía aún un lote abierto ni una reversa, al crearse en esa corrida un lote nuevo `live` de `redistribucion` o `cambio_total` (vía `procesa_autorizaciones_pendientes`), `_fase_apply` no recibe cliente Amazon para aplicarlo.
     - En paralelo, en [cycle.py](file:///Users/dn/dev/goncloud-Orbit/app/cycle.py#L702-L716), si bids está en `off`, `_corre_fases` debe continuar no solo ante «trabajo pendiente» sino también ante grupos activos en `ads_presupuesto_*` (`shadow`/`live`) o autorizaciones `cambio_total` pendientes, **saltando explícitamente `_fase_lecturas` de bids/cortes** cuando `modo.modo == "off"` para no evaluar pujas con bids apagado.

- **Corrección mínima requerida para aprobar AUTO05-00:**
  1. **Piloto en `AUTO05-05` Step 5 ([líneas 520-529](file:///Users/dn/dev/goncloud-Orbit/docs/superpowers/plans/2026-12-13-auto-05-presupuestos.md#L520-L529)) y CLI en `AUTO05-03` ([líneas 215, 295](file:///Users/dn/dev/goncloud-Orbit/docs/superpowers/plans/2026-12-13-auto-05-presupuestos.md#L215)):** mantener `presupuesto-recupera` estrictamente para recuperación/reconciliación/`cambio_total`/reversa (sin `metricas_listas.guarda` ni política nueva) y reemplazar el `presupuesto-recupera` de Step 5.3 por el comando explícito de Step 5.4 que ejecuta la sonda presupuestaria tras `shadow` sin re-correr bids y conservando `metricas_listas.guarda` (p. ej. `python -m app.cli presupuesto-ciclo --platform "$PLAT" --grupo-id "$GRUPO"` o `cycle --platform "$PLAT" --forzar --solo-presupuestos`, dejando claro que no decide bids ni pisa el origen diario de bids).
  2. **Compuertas `bids off/shadow` en `AUTO05-03` Step 3 ([línea 289](file:///Users/dn/dev/goncloud-Orbit/docs/superpowers/plans/2026-12-13-auto-05-presupuestos.md#L289)):** especificar que: (a) con `ads_optimizer_mode = 'off'`, `_corre_fases` continúa ante lotes abiertos, reversas autorizadas, autorizaciones `cambio_total` pendientes o grupos presupuestarios activos en `shadow`/`live`, omitiendo `_fase_lecturas` de bids/cortes; y (b) el cliente Amazon para presupuestos se construye y conserva para `_fase_apply` (separado del `aplicador` de bids o bajo demanda en `_fase_apply`) siempre que haya lotes abiertos, reversa autorizada, `cambio_total` pendiente o algún grupo en modo presupuestario efectivo `live`, aunque `ads_optimizer_mode` sea `off` o `shadow`.

---

## Cierre

**Estado de AUTO05-00:** **BLOQUEADO** únicamente por el P1 residual del hallazgo 3 arriba descrito. Los hallazgos 1, 2, 4 y 5 quedan cerrados y no requieren cambios adicionales.
