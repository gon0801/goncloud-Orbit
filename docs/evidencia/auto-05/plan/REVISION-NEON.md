# Veredicto de revisión independiente — AUTO05-00

**VEREDICTO: BLOQUEADO PARA AUTO05-00 (NO APROBADO)**

Se encontraron **5 hallazgos reales (3 P0 y 2 P1)** al contrastar [2026-12-13-auto-05-presupuestos.md](file:///Users/dn/dev/goncloud-Orbit/docs/superpowers/plans/2026-12-13-auto-05-presupuestos.md) y [2026-12-13-auto-05-presupuestos-design.md](file:///Users/dn/dev/goncloud-Orbit/docs/superpowers/specs/2026-12-13-auto-05-presupuestos-design.md) contra el esquema y el código reales de `goncloud-Orbit`. Deben corregirse en el plan antes de cerrar AUTO05-00 y empezar código.

---

## Hallazgos P0 / P1

### 1. [P0] Permisos imposibles: `app_decide` intenta `FOR UPDATE` en `presupuesto_autorizacion_total` y existe columna mutable sin permiso en `presupuesto_reversa_autorizacion`

- **Ruta y líneas:**
  - [2026-12-13-auto-05-presupuestos.md](file:///Users/dn/dev/goncloud-Orbit/docs/superpowers/plans/2026-12-13-auto-05-presupuestos.md#L230-L239)
  - [2026-12-13-auto-05-presupuestos.md](file:///Users/dn/dev/goncloud-Orbit/docs/superpowers/plans/2026-12-13-auto-05-presupuestos.md#L258-L260)
- **Escenario concreto:**
  1. El plan declara que `app_admin` escribe `presupuesto_autorizacion_total` y que `app_decide` «solo las lee» («no puede insertarla ni cambiarla», líneas 232 y 258), pero a continuación ordena que `crea_lote_cambio_total` (ejecutada por `app_decide`) bloquee la fila con `SELECT ... FOR UPDATE` (línea 258). En PostgreSQL 16, `SELECT ... FOR UPDATE` exige privilegio `UPDATE` sobre la tabla; con solo `SELECT`, toda ejecución de `cambio_total` falla con `InsufficientPrivilege: permission denied for table presupuesto_autorizacion_total` (o fuerza a conceder `UPDATE` a `app_decide` sobre autorizaciones administrativas).
  2. En la línea 260, `presupuesto_reversa_autorizacion` incluye `reversa_lote_id` nullable con la regla «Solo `app_admin` inserta; `app_decide` lee y ejecuta». Al insertar el endpoint admin antes de que el motor cree el lote de reversa, `reversa_lote_id` nace `NULL` y `app_decide` no tiene `UPDATE` para rellenarla (si intenta actualizarla falla por permisos; si no, contradice el esquema mientras `presupuesto_lote.reversa_autorizacion_id` ya modela el enlace).
- **Corrección mínima:**
  - En `crea_lote_cambio_total` (línea 258), reemplazar `SELECT ... FOR UPDATE` sobre `presupuesto_autorizacion_total` por un candado asesor transaccional `pg_advisory_xact_lock(hashtextextended('presupuesto_auth:' || autorizacion_total_id, 0))` tomado siempre después de `presupuesto:<grupo_id>`, respaldado por el índice único parcial en `presupuesto_lote (autorizacion_total_id) WHERE modo_origen = 'live'`. Así `app_decide` conserva solo `SELECT`.
  - En `presupuesto_reversa_autorizacion` (línea 260), eliminar la columna `reversa_lote_id` y mantener únicamente `presupuesto_lote.reversa_autorizacion_id UNIQUE` como enlace inmutable 1:1.

---

### 2. [P0] Colisión de esquema: `decision_unica_entidad_ciclo` impide más de una decisión `budget` por `(cycle_id, ad_entity_id)`

- **Ruta y líneas:**
  - [0001_initial.sql](file:///Users/dn/dev/goncloud-Orbit/migrations/0001_initial.sql#L898-L900)
  - [2026-12-13-auto-05-presupuestos.md](file:///Users/dn/dev/goncloud-Orbit/docs/superpowers/plans/2026-12-13-auto-05-presupuestos.md#L256-L262)
  - [2026-12-13-auto-05-presupuestos.md](file:///Users/dn/dev/goncloud-Orbit/docs/superpowers/plans/2026-12-13-auto-05-presupuestos.md#L461)
  - [2026-12-13-auto-05-presupuestos.md](file:///Users/dn/dev/goncloud-Orbit/docs/superpowers/plans/2026-12-13-auto-05-presupuestos.md#L523)
- **Escenario concreto:**
  - En el esquema actual ([0001_initial.sql](file:///Users/dn/dev/goncloud-Orbit/migrations/0001_initial.sql#L898-L900)), sin cambios en migraciones posteriores hasta `0101`, existe:
    ```sql
    CREATE UNIQUE INDEX decision_unica_entidad_ciclo
        ON decision (cycle_id, ad_entity_id)
        WHERE kind IN ('bid', 'budget', 'pause', 'resume');
    ```
  - El plan crea un `presupuesto_lote` nuevo con sus propias filas `decision(kind='budget')` para cada `reversa` (líneas 256 y 461), para un replan tras `invalidado` sin intentos (línea 270), para `cambio_total` (línea 258) y para `pacing` en `shadow` (línea 523). Si en un mismo `cycle_id` una campaña recibe más de un lote (p. ej., lote `shadow` de redistribución + `reversa` autorizada, o `redistribucion` + `pacing`, o un lote `invalidado` + replan), el `INSERT INTO decision` revienta con `UniqueViolation` y bloquea la reversa o el cierre de TX3.
- **Corrección mínima:**
  - En `migrations/0105_auto05_presupuesto.sql` (y restaurar en `0105_reversa`):
    1. Acotar `decision_unica_entidad_ciclo` a `WHERE kind IN ('bid', 'pause', 'resume')` (sin alterar el candado de pujas/cortes).
    2. Exigir `presupuesto_lote_id IS NOT NULL` cuando `kind = 'budget'` y crear `CREATE UNIQUE INDEX decision_unica_budget_lote ON decision (presupuesto_lote_id, ad_entity_id) WHERE kind = 'budget'`.

---

### 3. [P0] `app/cycle.py`, `app/cycle_apply.py` y `app/cli.py` bloquean la recuperación, la reversa autorizada en `off`/mismo día y la secuencia del piloto

- **Ruta y líneas:**
  - [2026-12-13-auto-05-presupuestos.md](file:///Users/dn/dev/goncloud-Orbit/docs/superpowers/plans/2026-12-13-auto-05-presupuestos.md#L284)
  - [2026-12-13-auto-05-presupuestos.md](file:///Users/dn/dev/goncloud-Orbit/docs/superpowers/plans/2026-12-13-auto-05-presupuestos.md#L435-L439)
  - [2026-12-13-auto-05-presupuestos.md](file:///Users/dn/dev/goncloud-Orbit/docs/superpowers/plans/2026-12-13-auto-05-presupuestos.md#L484-L506)
  - [cycle.py](file:///Users/dn/dev/goncloud-Orbit/app/cycle.py#L212-L238)
  - [cycle.py](file:///Users/dn/dev/goncloud-Orbit/app/cycle.py#L702-L708)
  - [cycle.py](file:///Users/dn/dev/goncloud-Orbit/app/cycle.py#L1015-L1056)
  - [cycle_apply.py](file:///Users/dn/dev/goncloud-Orbit/app/cycle_apply.py#L233-L270)
  - [cycle_apply.py](file:///Users/dn/dev/goncloud-Orbit/app/cycle_apply.py#L404)
  - [cli.py](file:///Users/dn/dev/goncloud-Orbit/app/cli.py#L125-L134)
  - [0044_decision_sin_aplicar.sql](file:///Users/dn/dev/goncloud-Orbit/migrations/0044_decision_sin_aplicar.sql#L79)
  - [test_architecture.py](file:///Users/dn/dev/goncloud-Orbit/tests/test_architecture.py#L75)
- **Escenario concreto:**
  1. **Desacoplamiento incompleto de `ads_optimizer_mode`:** En [cycle.py](file:///Users/dn/dev/goncloud-Orbit/app/cycle.py#L702-L708), si `ads_optimizer_mode = 'off'`, `_corre_fases` cierra el ciclo como `skipped` antes de TX2/TX3/`_fase_apply`. Si está en `shadow`, `_fase_reconciliacion` ([cycle_apply.py](file:///Users/dn/dev/goncloud-Orbit/app/cycle_apply.py#L233-L270)) solo lee reversas de `pause` y devuelve `aplicador=None`, y `_fase_apply` ([cycle_apply.py](file:///Users/dn/dev/goncloud-Orbit/app/cycle_apply.py#L404)) exige `modo.modo == "live"`. Aunque el plan y la spec exigen que presupuestos (y su recuperación/reversa en `off`) no dependan del modo de bids, el plan no especifica el camino en `cycle.py`/`cycle_apply.py` para abrir cliente y ejecutar reconciliación/aplicación/reversa cuando `ads_optimizer_mode` es `off` o `shadow` (ni fija si `ads_optimizer_mode` acota o no a `ads_presupuesto_*`).
  2. **Reversa y pasos del piloto bloqueados el mismo día:** En `AUTO05-05` Step 5 (líneas 489-500), el operador corre `cycle --platform "$PLAT"` en `shadow`, pasa a `live` para la sonda real, autoriza `POST .../revertir` y vuelve a ejecutar `atender_plataforma`. Pero `_plan_de_hoy` ([cycle.py](file:///Users/dn/dev/goncloud-Orbit/app/cycle.py#L212-L238)) solo reabre un ejecutor cuando `mode == "live"` y hay pendientes de bids/cortes en `v_decision_huerfana` (vista que excluye `kind='budget'`, [0044_decision_sin_aplicar.sql](file:///Users/dn/dev/goncloud-Orbit/migrations/0044_decision_sin_aplicar.sql#L79)) o `apply.completo = false`. Por tanto, tanto la sonda tras `shadow` como la reversa autorizada el mismo día salen sin hacer nada (`ResultadoAtencion(None, motivo)`).
  3. **Reversa de emergencia frenada por guarda de métricas:** Si una reversa autorizada en `off` se ejecuta vía `python -m app.cli cycle` antes de que llegue la ingesta diaria de métricas, [cli.py](file:///Users/dn/dev/goncloud-Orbit/app/cli.py#L125-L126) (`metricas_listas.guarda`) aborta con código `75` sin llamar a `atender_plataforma`.
  4. **Techo de archivo:** `app/cycle.py` tiene hoy 1,146 líneas y su techo congelado en [test_architecture.py](file:///Users/dn/dev/goncloud-Orbit/tests/test_architecture.py#L75) es 1,148 líneas; agregar lógica inline en `app/cycle.py` romperá `test_allowlist_de_tamano_no_crece`.
- **Corrección mínima:**
  - Especificar en `AUTO05-03` y `AUTO05-05`:
    1. La relación exacta entre `ads_optimizer_mode` y `ads_presupuesto_*`, y cómo `_fase_reconciliacion` / `_fase_apply` (en `app/cycle_apply.py`, manteniendo `app/cycle.py <= 1,148` líneas delegando en un helper) construyen el cliente de escritura y ejecutan reconciliación, aplicación `live` y reversa autorizada en `off` aunque bids/`ads_optimizer_mode` estén en `off` o `shadow`.
    2. Que `_plan_de_hoy` y `_atiende` consulten también lotes `live` no terminales en `v_presupuesto_lote_estado` y autorizaciones pendientes en `presupuesto_reversa_autorizacion` para abrir un ejecutor de conciliación/reversa aunque ya exista un ciclo cerrado hoy o el modo esté en `off`/`shadow` (sin abrir política nueva).
    3. Corregir los comandos del runbook de `AUTO05-05` Step 5 (líneas 489-500) y el camino CLI para que una reversa autorizada o conciliación pendiente no quede bloqueada por `metricas_listas.guarda` ni por el ciclo `shadow` previo del mismo día (p. ej. subcomando dedicado de reconciliación/reversa o `--forzar` documentado donde corresponda).

---

### 4. [P1] Falta `GRANT INSERT` de `app_decide` sobre `ads_campana_config_observation` en la migración `0105` (fallo post-PUT con Amazon ya mutado)

- **Ruta y líneas:**
  - [0061_bids02_campana_config.sql](file:///Users/dn/dev/goncloud-Orbit/migrations/0061_bids02_campana_config.sql#L138-L142)
  - [0061_bids02_campana_config.sql](file:///Users/dn/dev/goncloud-Orbit/migrations/0061_bids02_campana_config.sql#L158)
  - [0067_bids02_campana_ajuste.sql](file:///Users/dn/dev/goncloud-Orbit/migrations/0067_bids02_campana_ajuste.sql#L117-L119)
  - [apply_ajustes.py](file:///Users/dn/dev/goncloud-Orbit/app/apply_ajustes.py#L358-L361)
  - [2026-12-13-auto-05-presupuestos.md](file:///Users/dn/dev/goncloud-Orbit/docs/superpowers/plans/2026-12-13-auto-05-presupuestos.md#L17)
  - [2026-12-13-auto-05-presupuestos.md](file:///Users/dn/dev/goncloud-Orbit/docs/superpowers/plans/2026-12-13-auto-05-presupuestos.md#L27)
  - [2026-12-13-auto-05-presupuestos.md](file:///Users/dn/dev/goncloud-Orbit/docs/superpowers/plans/2026-12-13-auto-05-presupuestos.md#L262)
  - [2026-11-26-auto-04-ubicaciones-design.md](file:///Users/dn/dev/goncloud-Orbit/docs/superpowers/specs/2026-11-26-auto-04-ubicaciones-design.md#L110)
- **Escenario concreto:**
  - En `origin/master`, solo `app_ingest` y `app_admin` tienen `INSERT` en `ads_campana_config_observation` y `USAGE/SELECT` en `ads_campana_config_observation_id_seq`; `app_decide` no tiene esos privilegios.
  - Al confirmar un presupuesto en Amazon, el núcleo común ([apply_ajustes.py](file:///Users/dn/dev/goncloud-Orbit/app/apply_ajustes.py#L358-L361)) ejecuta `guarda_config(...)` dentro de la transacción de sello tras el PUT y el readback.
  - El plan no incluye este `GRANT` en `0105` (depende tácitamente de que `0104` de AUTO-04 lo otorgue y nunca se revierta). Si `0104` no está aplicada o se revierte en producción, `aplica_presupuesto_decision` (corriendo como `app_decide`) ejecuta el PUT en Amazon, confirma el readback y luego revienta con `InsufficientPrivilege` al insertar la observación, haciendo `rollback` del sello en DB después de haber cambiado dinero real en Amazon.
- **Corrección mínima:**
  - Agregar explícitamente en `migrations/0105_auto05_presupuesto.sql`:
    - `GRANT INSERT ON ads_campana_config_observation TO app_decide;`
    - `GRANT USAGE, SELECT ON SEQUENCE ads_campana_config_observation_id_seq TO app_decide;`
  - Verificándolo en `tests/test_migracion_0105.py`, y en `0105_reversa` revocar ese privilegio solo si `ubicacion_evaluacion` (de `0104`) no existe (evitando romper AUTO-04), documentando la simetría inversa al integrar `0104`.

---

### 5. [P1] Contrato roto en `cambio_total`: `crea_lote_cambio_total` no tiene invocador ni precedencia definidos en `AUTO05-05`

- **Ruta y líneas:**
  - [2026-12-13-auto-05-presupuestos.md](file:///Users/dn/dev/goncloud-Orbit/docs/superpowers/plans/2026-12-13-auto-05-presupuestos.md#L213)
  - [2026-12-13-auto-05-presupuestos.md](file:///Users/dn/dev/goncloud-Orbit/docs/superpowers/plans/2026-12-13-auto-05-presupuestos.md#L258)
  - [2026-12-13-auto-05-presupuestos.md](file:///Users/dn/dev/goncloud-Orbit/docs/superpowers/plans/2026-12-13-auto-05-presupuestos.md#L365)
  - [2026-12-13-auto-05-presupuestos.md](file:///Users/dn/dev/goncloud-Orbit/docs/superpowers/plans/2026-12-13-auto-05-presupuestos.md#L394)
  - [2026-12-13-auto-05-presupuestos.md](file:///Users/dn/dev/goncloud-Orbit/docs/superpowers/plans/2026-12-13-auto-05-presupuestos.md#L451-L464)
- **Escenario concreto:**
  - `AUTO05-04` (línea 365) solo registra filas en `presupuesto_autorizacion_total` y delega en `AUTO05-05` validar la autorización y crear el lote `cambio_total` en `live`.
  - Sin embargo, `AUTO05-05` (líneas 394 y 451-464) no define qué parte del ciclo consulta autorizaciones vigentes pendientes para invocar `crea_lote_cambio_total`, qué precedencia tiene un `cambio_total` autorizado frente a una `redistribucion` del mismo grupo en el mismo ciclo, ni cómo se dispara si hoy ya hubo un ciclo cerrado. Un ejecutor sin contexto puede dejar `cambio_total` inoperante en producción o dejar que una redistribución ocupe el grupo antes de consumir la autorización del operador.
- **Corrección mínima:**
  - Añadir explícitamente en `AUTO05-05` (interfaz y Step 3) el paso del ciclo que lee autorizaciones vigentes sin lote `live` en `presupuesto_autorizacion_total` (ordenadas por `id`), ejecuta `crea_lote_cambio_total` **antes** de evaluar `redistribucion` para ese grupo (saltando `redistribucion` si el grupo recibió lote `cambio_total` o falló por base/lote abierto), e incluir autorizaciones vigentes pendientes en la condición de apertura del ejecutor en `_plan_de_hoy`.

---

## Cierre

**Estado de AUTO05-00:** **BLOQUEADO** hasta incorporar en el plan las 5 correcciones mínimas anteriores. No se abrieron P2 ni se modificó ningún archivo del repositorio.
