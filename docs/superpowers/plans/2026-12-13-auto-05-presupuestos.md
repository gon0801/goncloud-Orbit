# AUTO-05 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Redistribuir presupuesto diario entre campañas Amazon Sponsored Products del mismo grupo y moneda, con límites explícitos, modo práctica, cambio autorizado del total, recuperación de lotes parciales y reversa.

**Architecture:** Una política pura propone un solo par donante/receptora por grupo y evidencia. Un lote inmutable agrupa decisiones `kind='budget'`; `apply_attempt` y `decision_application` determinan su estado. El núcleo existente de `app/apply_ajustes.py` realiza todas las mutaciones de presupuesto, compartido entre ajustes manuales y automáticos. Pacing queda en una entrega `shadow` condicionada a una fuente real de gasto intradía.

**Tech Stack:** Python 3.12+, FastAPI, PostgreSQL 16, psycopg 3, Decimal, pytest, ruff, graphify, orbit-verify.

**Spec:** [2026-12-13-auto-05-presupuestos-design.md](../specs/2026-12-13-auto-05-presupuestos-design.md)

## Global Constraints

- No escribir código antes de cerrar AUTO05-00 con revisión del plan. La activación `live` requiere además el visto bueno de David sobre el grupo y los límites medidos en AUTO05-01.
- Rama base: `origin/master` actualizado al iniciar cada PR. Migraciones presentes al escribir este plan: `0001` a `0101`. AUTO-04 reserva `0104`; AUTO-05 usa `0105` solo después de comprobar que no existe otra migración con ese número.
- AUTO05-05 depende de AUTO-04 Task 4 integrada. `aplica_ajuste_motor` será la referencia de conexión dedicada y candado durante HTTP. Las demás entregas no dependen funcionalmente de AUTO-04.
- Dinero con `Decimal` y centavos. Base con `NUMERIC(14,4)` y `currency`. Nunca `float`, FX ni compensación MXN/USD.
- Dato faltante es `None` o fila ausente. Nunca cero inventado. Toda métrica nueva es append-only.
- Solo Amazon SP MX y US. MeLi queda fuera de escritura publicitaria.
- `app/optimizer/` no importa `httpx`, `psycopg`, `app.ads` ni `app.db`. No agregar dependencias.
- `app_decide` no usa el DSN de `app_admin`, no inserta en `campana_ajuste` para presupuestos y no envía `APLICAR AJUSTE`. AUTO-04 conserva sus permisos propios. `app_admin` solo configura, autoriza el total y opera ajustes manuales.
- `app/apply_ajustes.py` es el único núcleo que envía cambios de presupuesto a Amazon. La orden posterior se evalúa contra `campana_ajuste` y `decision(kind='budget')`.
- `ads_optimizer_mode` no acota presupuestos. Solo `ads_presupuesto_<plataforma>` y `ads_presupuesto_grupo_<grupo_id>` deciden el modo efectivo de esta política. Bids `off/shadow` no impide reconciliación ni reversa de presupuestos.
- `off` no crea lotes de política. Autorizaciones y reversas explícitas siguen disponibles. `shadow` persiste cálculos sin liberar aplicación ni hacer HTTP de escritura. `live` solo aplica un lote creado en `live`.
- Un lote abierto bloquea otro lote del mismo grupo, aunque cambie la evidencia. La evidencia se consume en el primer `apply_attempt`.
- Reducciones antes que aumentos. En reversa, reducción de receptoras antes que restauración de donantes. Apagar no revierte.
- Toda migración lleva sonda `-- sonda-aplicada:` y reversa. La reversa `0105` no revoca permisos ni altera triggers de AUTO-04. Toda prueba nueva se demuestra primero en rojo contra el código anterior.
- Toda medición de rendimiento registra consulta o escenario, snapshot, fechas/vintage, 30 repeticiones y resultado base en el PR. Se compara después sobre el mismo snapshot.
- Código, docstrings y comentarios en español sin acentos en el código. `ruff`, `pre-commit` y `graphify update .` al cerrar cada PR.
- No actualizar `plans/manifest.json`, `plans/ROADMAP.md` ni `plans/ORDEN-IMPLEMENTACION.md` hasta integrar la entrega correspondiente.

## Cola de PR y dependencias

| PR | Entrega | Depende de | Puede avanzar en paralelo con |
|---|---|---|---|
| AUTO05-00 | Revisión del plan y diseño | Ninguna | Ninguna |
| AUTO05-01 | Medición y replay histórico, todo read-only | AUTO05-00 | AUTO05-02 |
| AUTO05-02 | Política pura de redistribución | AUTO05-00 | AUTO05-01 |
| AUTO05-03 | Migración `0105`, persistencia y ciclo `shadow` | AUTO05-01 y AUTO05-02 | Ninguna |
| AUTO05-04 | Propuestas, alertas y autorización del total en pantalla | AUTO05-03 | AUTO05-05 hasta activar `live` |
| AUTO05-05 | Aplicador, reconciliación, reversa y piloto de un grupo | AUTO05-03 y AUTO-04 Task 4; AUTO05-04 antes del piloto | AUTO05-04 antes del piloto |
| AUTO05-06 | Pacing `shadow`, sin activación `live` | AUTO05-02 y evidencia de fuente de AUTO05-01 | Después de AUTO05-05 para no mezclar revisiones |

Secuencia de integración: `00 -> (01 || 02) -> 03 -> (04 || 05-sin-piloto) -> 05-piloto -> 06`. Ningún PR cambia de rama base sin integrar primero sus dependencias.

## Mapa de archivos

- Crear `tools/auto05_mide.py` y `tools/auto05_replay.py`: lectura `READ ONLY`, selección medida del piloto y replay histórico.
- Crear `app/optimizer/presupuesto.py`: dinero, evidencia, límites, transferencia única y pacing puro.
- Crear `app/presupuesto_io.py`: lectura congelada, lotes, evidencia consumida y estados derivados.
- Crear `app/apply_presupuestos.py`: aplicación por lote, reconciliación y reanudación con `apply_estados`.
- Crear `migrations/0105_auto05_presupuesto.sql` y `0105_reversa_auto05_presupuesto.sql`: lote, autorización, evaluación, referencia desde `decision`, vista de estado y permisos.
- Modificar `app/apply_ajustes.py`, `app/apply_reversa.py`, `app/cycle.py`, `app/cycle_grupos.py`, `app/cycle_recorrido.py`, `app/cycle_apply.py`, `app/config_write.py`: integración con el camino existente.
- Modificar `app/pantalla_dinero.py`, `app/api_write.py`, `app/templates/donde_poner_el_dinero.html`, `app/static/js/dinero.js`, `app/notifica.py`: propuestas, motivos y autorización del total.
- Crear pruebas `tests/test_auto05_*.py` y `tests/test_migracion_0105.py`. Actualizar `.cursor/skills/verify-orbit/features/dinero.md`, `docs/APPLY.md`, `docs/DATABASE.md` y la cola de planes al integrar.

---

### AUTO05-00: Revisión del plan antes de código

**Files:**
- Review: `docs/superpowers/plans/2026-12-13-auto-05-presupuestos.md`
- Review: `docs/superpowers/specs/2026-12-13-auto-05-presupuestos-design.md`
- Review: `docs/evidencia/auto-05/prototipo/SINTESIS.md`
- Review: `docs/evidencia/auto-05/prototipo/REVISION.md`

**Interfaces:**
- Consumes: diseño y prototipo aceptados como dirección, no como código productivo.
- Produces: plan revisado, sin P0/P1 abiertos, que autoriza únicamente AUTO05-01 y AUTO05-02.

- [ ] **Step 1: Revisar cobertura y matriz de fallos**

Comprobar que cada regla de la spec tiene una entrega: monedas, grupos, roles, evidencia, modos, total autorizado, lotes parciales, concurrencia, reversa, alertas y pacing condicionado.

- [ ] **Step 2: Obtener veredicto independiente**

Un revisor distinto del autor del plan y de un modelo distinto al autor lee el plan y la spec. Registra el veredicto en el PR de documentación. Solo bloquean huecos capaces de causar pérdida de dinero/datos, escritura no autorizada o incumplimiento del objetivo. Si el entorno no ofrece otro modelo, AUTO05-00 permanece abierto y no se escribe código.

- [ ] **Step 3: Verificar enlaces y ausencia de placeholders**

Run: `pre-commit run --files docs/superpowers/plans/2026-12-13-auto-05-presupuestos.md docs/superpowers/specs/2026-12-13-auto-05-presupuestos-design.md docs/evidencia/auto-05/prototipo/SINTESIS.md`
Expected: secretos y conflictos en verde; ninguna tarea sin archivos, interfaz o verificación.

- [ ] **Step 4: Abrir el PR de documentación**

No contiene cambios en `app/`, `migrations/` o `tests/`. La implementación empieza solo tras integrarlo.

---

### AUTO05-01: Medición de producción y replay read-only

**Files:**
- Create: `tools/auto05_mide.py`
- Create: `tools/auto05_replay.py`
- Test: `tests/test_auto05_replay.py`
- Create: `docs/evidencia/auto-05/medicion/grupos.json`
- Create: `docs/evidencia/auto-05/medicion/cobertura.json`
- Create: `docs/evidencia/auto-05/medicion/replay.json`
- Create: `docs/evidencia/auto-05/medicion/piloto.json`
- Create: `docs/evidencia/auto-05/medicion/pacing_fuente.json`

**Interfaces:**
- Consumes: `ORBIT_DSN_READ`, `campana_grupo_rol`, `v_campana_config_vigente`, `ads_campana_config_observation`, `v_metric_latest`, `ads_metric_observation`, metas resueltas por la cascada actual.
- Produces: `mide_grupos(conn, *, hasta: dt.date) -> tuple[GrupoMedido, ...]`, `replay(conn, *, grupo_id: int | None, desde: dt.date, hasta: dt.date) -> ResumenReplay`, `piloto.json` con grupo, límites y razones de selección, `pacing_fuente.json` con fuente o `sin_fuente`.

- [ ] **Step 1: Escribir pruebas de agregación y replay**

```python
def test_replay_no_lectura_futura_y_conserva_moneda():
    # La observacion corregida despues del corte no cambia el replay.
    # Un grupo MXN nunca compensa uno USD.

def test_seleccion_exige_total_conocido_y_un_par_elegible():
    # Sin presupuesto de una campana activa el grupo queda fuera.
    # Sin receptora topada o donante subutilizada no hay piloto.
```

Run: `uv run --frozen python -m pytest tests/test_auto05_replay.py -v`
Expected: FAIL porque los módulos no existen.

- [ ] **Step 2: Implementar medición con transacción `READ ONLY`**

La herramienta usa `default_transaction_read_only=on`, no crea tablas y no lee secretos por sí misma. Reporta por grupo: plataforma, moneda, campañas activas, presupuesto total, cobertura de configuración, días topados, utilización, ACoS maduro, target vigente y cambios manuales. Una métrica `NULL` contamina solo su campo.

- [ ] **Step 3: Ejecutar medición real y elegir piloto**

Run: `uv run --frozen python -m tools.auto05_mide --salida docs/evidencia/auto-05/medicion` con `ORBIT_DSN_READ` ya cargado en el entorno del operador.
Expected: `grupos.json`, `cobertura.json`, `piloto.json` y `pacing_fuente.json` reproducibles. `piloto.json` contiene un grupo con total conocido, al menos una receptora y una donante, límites por campaña/cambio/grupo y explicación numérica. Si ninguno cumple, el archivo contiene `grupo_id: null` y AUTO05-03 se detiene sin pedir una excepción. `pacing_fuente.json` declara fuente, frecuencia, moneda, día y zona IANA del perfil, frescura medida y otros escritores, o `pacing_estado: sin_fuente`.

- [ ] **Step 4: Ejecutar replay y comparar reglas de donante**

Run: `uv run --frozen python -m tools.auto05_replay` con `ORBIT_DSN_READ` ya cargado. La herramienta lee `piloto.json`, calcula `hasta = D-10` y `desde = D-90` en UTC y escribe `docs/evidencia/auto-05/medicion/replay.json`.
Expected: `replay.json` separa subutilización y mal ACoS, muestra movimientos/abstenciones por día y no escribe en producción. Con `grupo_id: null` escribe `movimientos: []` y `motivo: sin_piloto`. La regla inicial es subutilización; mal ACoS no pasa a `live` sin evidencia favorable y revisión.

- [ ] **Step 5: Verificación unitaria, en vivo, rendimiento y PR**

Unit: `uv run --frozen python -m pytest tests/test_auto05_replay.py -q` debe pasar.
Live: repetir la medición y comparar totales/cobertura contra consultas `READ ONLY` independientes, mismas fechas y vintage.
Perf: medir cada consulta base antes del cambio. La medición completa no puede exceder 2 veces el tiempo de `presupuestos_campanas_hoy` para las mismas campañas ni superar 30 segundos por plataforma.
PR: abrir con `piloto.json` y la salida de replay. David aprueba grupo y límites antes de AUTO05-03.

---

### AUTO05-02: Política pura de redistribución

**Files:**
- Create: `app/optimizer/presupuesto.py`
- Test: `tests/test_optimizer_presupuesto.py`

**Interfaces:**
- Consumes: `CampanaTopada`, target resuelto por la cascada, `Decimal`, `ROUND_HALF_EVEN`.
- Produces: `Dinero`, `CampanaBase`, `EvidenciaMadura`, `CasoPresupuesto(base, evidencia)`, `CambioPresupuesto`, `LotePresupuesto` con casos y ventanas congeladas, `Abstencion`, `PoliticaPresupuesto`, `decide_redistribucion(casos: tuple[CasoPresupuesto, ...], politica: PoliticaPresupuesto, *, modo: str, evidencia_consumida: bool, lote_abierto: bool) -> LotePresupuesto | Abstencion`.

`PoliticaPresupuesto` declara `topada`, `min_pedidos_maduros`, `max_antiguedad_evidencia`, `ventana_utilizacion_dias`, `dias_subutilizacion_min`, `max_utilizacion_donante`, `max_cambio_pct`, `max_cambio_abs_por_moneda`, `piso_y_techo_por_campana`, `max_movimiento_grupo` y `max_total_grupo`. Las unidades son días, `timedelta`, entero de pedidos, proporción `Decimal` y `Dinero`. Los tipos se validan en AUTO05-02, pero los valores llegan de `piloto.json` en AUTO05-03. No hay defaults `live`.

- [ ] **Step 1: Escribir pruebas de comportamiento**

```python
def test_un_par_conserva_total_y_centavos():
    # MXN 100.05 topada + 200.03 subutilizada -> 110.05 y 190.03; total 300.08.

def test_monedas_y_grupos_no_se_compensan():
    # Una transferencia USD no cambia ningun presupuesto MXN.

def test_none_inmaduro_stale_o_total_desconocido_abstiene():
    # Ningun campo desconocido se reemplaza por cero.

def test_lote_abierto_bloquea_tambien_evidencia_nueva():
    # lote_abierto=True produce Abstencion('lote_abierto_requiere_reconciliacion').

def test_shadow_no_libera_y_live_crea_lote_nuevo():
    # modo='shadow' deja liberado_live=False; modo='live' deja liberado_live=True.
```

Run: `uv run --frozen python -m pytest tests/test_optimizer_presupuesto.py -v`
Expected: FAIL porque `app.optimizer.presupuesto` no existe.

- [ ] **Step 2: Implementar la política mínima**

Un solo par por grupo/evidencia. Receptora topada con desempeño maduro suficiente y ACoS no mayor que target. Donante por subutilización sostenida. El movimiento es un entero de centavos limitado por campaña, cambio y grupo. Sin reparto proporcional, pacing ni IO. Todos los casos comparten una ventana común; si no existe, hay abstención. Cada decisión congela `window_start`, `window_end` y `data_observed_at = min(config_observada_el, evidencia.observed_at)` de todos los insumos usados por esa decisión. `guarda_lote` no relee ni recomputa esos valores.

- [ ] **Step 3: Probar replay determinista y arquitectura**

Run: `uv run --frozen python -m pytest tests/test_optimizer_presupuesto.py tests/test_architecture.py -q`
Expected: PASS; la misma entrada produce el mismo lote y `app/optimizer/` no importa IO.

- [ ] **Step 4: Verificación en vivo y rendimiento**

Live: ejecutar el prototipo entregado y las pruebas unitarias con los mismos casos. Los totales y destinos deben coincidir.
Perf: medir 10,000 evaluaciones sobre un grupo de 100 campañas. La política no puede usar más de 1 segundo ni más de 100 MB en el entorno de prueba.
PR: abrir después de AUTO05-00; integrar antes de AUTO05-03.

---

### AUTO05-03: Migración 0105, lectura y ciclo shadow

**Files:**
- Create: `migrations/0105_auto05_presupuesto.sql`
- Create: `migrations/0105_reversa_auto05_presupuesto.sql`
- Create: `app/presupuesto_io.py`
- Create: `app/cycle_presupuesto.py`
- Modify: `app/cycle.py`
- Modify: `app/config_write.py`
- Modify: `app/apply_cuota.py`
- Modify: `app/cli.py`
- Modify: `app/cycle_grupos.py`
- Modify: `app/cycle_recorrido.py`
- Modify: `app/cycle_apply.py`
- Test: `tests/test_migracion_0105.py`
- Test: `tests/test_presupuesto_io.py`
- Test: `tests/test_cycle_presupuesto.py`

**Interfaces:**
- Consumes: `decide_redistribucion`, `piloto.json`, esquema `0101` y AUTO-04 `0104` si ya integró.
- Produces: `DecisionPresupuesto`, `EvaluacionPresupuesto`, `LoteEstado`, `presupuesto_lote`, `presupuesto_autorizacion_total`, `presupuesto_evaluacion`, `decision.presupuesto_lote_id`, `v_presupuesto_lote_estado`, `lee_casos(conn, *, grupo_id: int, decided_at: dt.datetime, politica: PoliticaPresupuesto) -> tuple[CasoPresupuesto, ...]`, `guarda_lote(conn, *, cycle_id: int, config_version_id: int, lote: LotePresupuesto) -> int`, `crea_lote_cambio_total(conn, *, autorizacion_total_id: int, cycle_id: int, config_version_id: int, politica: PoliticaPresupuesto, decided_at: dt.datetime) -> int`, `guarda_evaluaciones(conn, *, cycle_id: int, config_version_id: int, evaluaciones: Sequence[EvaluacionPresupuesto]) -> None`, `lote_abierto(conn, grupo_id: int, moneda: str) -> bool`, `evidencia_consumida(conn, grupo_id: int, moneda: str, evidencia_sha256: str) -> bool`, `estado_lotes(conn, *, plataforma: str) -> tuple[LoteEstado, ...]`, settings `ads_presupuesto_<plataforma>` y `ads_presupuesto_grupo_<grupo_id>`, `python -m app.cli presupuesto-modo --platform <plataforma> --grupo-id <id> --modo <modo> --base-config-version-id current`, `python -m app.cli presupuesto-ciclo --platform <plataforma> --grupo-id <id>`, que llama `app.cycle.atender_plataforma(..., forzar=False, solo_presupuestos=True)` conservando `metricas_listas.guarda` y permite un origen presupuestario nuevo sin reabrir bids, y `python -m app.cli presupuesto-recupera --platform <plataforma> --grupo-id <id>`, que llama `app.cycle.atender_plataforma(..., forzar=True, solo_presupuestos=True)` sin abrir decisiones de bids.

- [ ] **Step 1: Escribir pruebas de esquema, roles y estados**

```python
def test_0105_lote_append_only_y_decision_coherente(db_admin, db_decide):
    # app_decide inserta lote live y dos decision budget con moneda y lote correctos.
    # Moneda, grupo, plataforma, ciclo o config distintos entre lote y decision fallan.
    # apply_attempt budget sobre lote shadow falla; tipo reversa exige lote tipo reversa.
    # Dos lotes budget distintos aceptan la misma campana/ciclo; duplicar dentro de un lote falla.
    # UPDATE/DELETE del lote y de decision fallan.
    # Dos conexiones con evidencias distintas compiten por el grupo: solo una crea lote.
    # La otra vuelve a comprobar lote_abierto/evidencia_consumida dentro del candado y se abstiene.

def test_0105_estado_se_deriva_de_intentos(db_decide):
    # Sin apply_attempt: sin_intentos. Con uno abierto: incierto.
    # Con todas las decision_application verify_ok=true: confirmado.
    # app_decide inserta la observacion de configuracion y usa su secuencia al sellar.
    # La reversa revoca ese grant solo si ubicacion_evaluacion no existe.

def test_0105_autorizacion_total_es_de_admin_y_un_solo_uso(db_admin, db_decide):
    # app_admin inserta autorizacion con destinos, revisiones y vencimiento.
    # app_decide conserva SELECT: la seccion critica usa advisory lock, nunca SELECT FOR UPDATE.
    # Otro grupo/moneda, vencimiento, destinos o revisiones distintas no crea lote.
    # Dos conexiones concurrentes crean como maximo un lote live para la misma autorizacion.
    # Dos autorizaciones distintas y un cambio_total contra redistribucion se serializan por grupo.

def test_0105_reversa_separa_autorizacion_admin_de_ejecucion(db_admin, db_decide):
    # app_admin crea autorizacion pero no decision/apply_attempt.
    # La autorizacion no tiene columna mutable: el enlace 1:1 vive solo en presupuesto_lote.reversa_autorizacion_id UNIQUE.

def test_0105_evaluacion_conserva_abstencion_y_frescura(db_decide):
    # Un ciclo sin datos guarda motivo/evidencia/frescura sin crear lote.
    # La lectura posterior devuelve el motivo historico aunque lleguen datos nuevos.
    # base_invalida, cambio_externo, orden_posterior y autorizacion_vencida se insertan.
    # Todos los motivos anteriores siguen aceptados y vuelven al CHECK previo con la reversa.

def test_0105_reversa_restaura_esquema(db_tmp):
    # Aplicar 0105 y su reversa deja decision sin presupuesto_lote_id y sin tablas/vistas nuevas.
```

Run: `uv run --frozen python -m pytest tests/test_migracion_0105.py -v`
Expected: FAIL porque la migración no existe.

- [ ] **Step 2: Implementar migración y reversa**

`presupuesto_lote` guarda `id` BIGINT, `huella` TEXT UNIQUE, `cycle_id`, `config_version_id`, `grupo_id`, `platform`, `moneda`, `tipo`, `modo_origen`, `evidencia_sha256`, `total_antes`, `total_despues`, `autorizacion_total_id`, `reversa_de_lote_id`, `reversa_autorizacion_id`, `creado_el`. `tipo` admite `redistribucion`, `cambio_total`, `pacing` y `reversa`. `modo_origen` solo `shadow` o `live`. Todo `cambio_total` live exige `autorizacion_total_id`; un índice único parcial permite un solo lote live por autorización. Todo lote `reversa` exige `reversa_de_lote_id`, único por lote original.

`presupuesto_autorizacion_total` guarda `id`, grupo, moneda, total, destinos JSONB, revisiones JSONB, `vence_el TIMESTAMPTZ`, actor y fecha de creación. Los importes JSON son strings decimales. `app_admin` escribe autorizaciones; `app_decide` conserva solo `SELECT`. `crea_lote_cambio_total` toma primero `presupuesto:<grupo_id>`, vuelve a comprobar modo, lote abierto y evidencia, y después toma `pg_advisory_xact_lock(hashtextextended('presupuesto_auth:' || autorizacion_total_id, 0))`, siempre en ese orden. El candado asesor evita exigir `UPDATE` y el índice único parcial garantiza un solo lote live por autorización. Dentro de esa sección crítica valida vencimiento, grupo, moneda, campañas activas, destinos, revisiones, límites y suma, y crea lote/decisiones en la misma transacción. Así queda serializado contra otra autorización y contra `guarda_lote`. El vencimiento se vuelve a exigir antes de cada nuevo PUT, no para reconciliación de lectura ni reversa.

`presupuesto_reversa_autorizacion` guarda `id`, `lote_id`, actor, literal y `creado_el`. Solo `app_admin` inserta; `app_decide` lee y ejecuta. Hay una sola autorización por lote original. No existe una columna mutable en la autorización. `presupuesto_lote.reversa_autorizacion_id UNIQUE` es el único enlace 1:1 entre autorización y ejecución. El endpoint admin registra autorización y actor; no recibe ni usa conexión del motor ni cliente Amazon.

`presupuesto_evaluacion` es append-only por ciclo/grupo/campaña y conserva modo, motivo, evidencia, frescura, ventana y detalle JSON. Las abstenciones se leen de esta tabla, no se recomputan con datos posteriores. La referencia `decision.presupuesto_lote_id` es obligatoria cuando `kind='budget'` y queda prohibida para los demás tipos. `decision_unica_entidad_ciclo` se acota a `WHERE kind IN ('bid', 'pause', 'resume')`, sin cambiar el candado de pujas/cortes. `decision_unica_budget_lote` exige una sola decisión budget por `(presupuesto_lote_id, ad_entity_id)`. Así, reversa, replan, cambio_total y pacing pueden tener lotes distintos en el mismo ciclo sin colisionar. La reversa `0105` restaura el índice original. Un trigger `presupuesto_decision_coherente` valida campaña/grupo/plataforma/moneda y `cycle_id/config_version_id` entre decisión y lote. Después de insertar todas, `guarda_lote` vuelve a comprobar en SQL la suma de deltas y los totales antes de commitear. Un trigger sobre `apply_attempt` exige lote `live` para decisiones budget y exige `tipo='reversa'` solo para lotes de tipo `reversa`; los demás tipos de decisión conservan su comportamiento. La migración amplía `decision_sin_aplicar_motivo_check` con `base_invalida`, `cambio_externo`, `orden_posterior` y `autorizacion_vencida`, conservando todos los motivos anteriores. `MOTIVOS_SIN_APLICAR` en `app/apply_cuota.py` cambia en la misma entrega y la reversa restaura el CHECK anterior. `0105` incluye `GRANT INSERT ON ads_campana_config_observation TO app_decide` y `GRANT USAGE, SELECT ON SEQUENCE ads_campana_config_observation_id_seq TO app_decide`, para que el sello posterior al readback no falle después del PUT. La reversa los revoca solo si `ubicacion_evaluacion` no existe, preservando los permisos de AUTO-04 cuando corresponda. Los demás permisos de escritura van a `app_decide`; `app_read` solo lee.

`v_presupuesto_lote_estado` usa estas condiciones completas:

| Estado | Condición | Terminal | Bloquea grupo | Evidencia consumida |
|---|---|---|---|---|
| `shadow` | Lote shadow sin intentos, con o sin invalidación | Terminal de práctica | No | No |
| `sin_intentos` | Lote live válido sin intentos ni invalidación | No, recuperable | Sí | No |
| `invalidado` | Sin intentos y una decisión `decision_sin_aplicar` por base inválida | Sí | No | No |
| `incierto` | Algún intento abierto o lectura ambigua pendiente | No | Sí | Sí |
| `rechazado` | Todo intento terminó sin efecto confirmado y hay rechazo | Sí | No, pero exige evidencia nueva | Sí |
| `reconciliado` | Duda resuelta y quedan decisiones sin intentar | No | Sí | Sí |
| `compensacion_pendiente` | Hay un efecto confirmado y falta confirmar, revertir o descartar el resto | No | Sí | Sí |
| `confirmado` | Todas las decisiones tienen `verify_ok=true` | Sí | No | Sí |
| `revertido` | La reversa confirmó todos los efectos posibles y no quedan efectos activos | Sí | No | Sí |

La precedencia es `shadow` para toda práctica, luego `invalidado` sobre `sin_intentos`, y después los estados con intentos. Un crash entre creación live y primer intento queda `sin_intentos` y se recupera sin crear otro lote. Una invalidación con efectos es `compensacion_pendiente`, no `invalidado`. Una campaña superada queda como detalle de la decisión; si impide reducir una receptora, bloquea la restauración de donantes. La evidencia se calcula con `EXISTS` sobre `apply_attempt` de lotes live e incluye rechazo y duda. `apply_estados.decidir` determina cada transición: destino leído confirma sin PUT; valor anterior concluyente permite solo otro intento del mismo lote con base aún vigente; lectura dudosa mantiene incierto; efecto previo más rechazo abre compensación. Un 401/403 no reanima el lote al recuperar credenciales. Sin efectos confirmados termina `rechazado` y exige evidencia nueva. Con efectos previos queda `compensacion_pendiente`; solo reconciliación o reversa explícita pueden continuar.

- [ ] **Step 3: Implementar lectura congelada y ciclo shadow**

`lee_casos` usa la misma conexión TX2, grupos reales, presupuesto vigente y métricas append-only. En TX3, `guarda_lote` toma `presupuesto:<grupo_id>` y, sin soltarlo, vuelve a comprobar modo efectivo, lote abierto y evidencia consumida. Después inserta lote y todas sus decisiones en esa transacción. La huella incluye modo, evidencia, bases y destinos; una repetición devuelve el `id` existente. El primer `apply_attempt` toma el mismo candado antes de nacer y lo libera al commitear, nunca durante HTTP. Así, dos ciclos con evidencias distintas no pueden crear dos lotes antes del primer intento. Un lote `shadow` nunca libera aplicación. Un lote abierto se detecta por decisiones sin desenlace terminal, no por una columna mutable.

`app/cycle_presupuesto.py` concentra las compuertas de presupuestos para no superar `app/cycle.py <= 1,148` líneas. `ads_optimizer_mode` no acota estas compuertas. Antes de devolver `skipped` por bids `off`, `_corre_fases` consulta lotes abiertos, reversas autorizadas, autorizaciones `cambio_total` pendientes y grupos presupuestarios activos en `shadow/live`. Si encuentra trabajo continúa, pero omite `_fase_lecturas` de bids/cortes cuando `modo.modo == "off"` para no evaluar pujas con bids apagado. La lectura presupuestaria sigue su propio camino.

`cycle_presupuesto.py` construye y conserva un `cliente_presupuesto` separado del `aplicador` de bids cuando haya lotes abiertos, reversa autorizada, `cambio_total` pendiente o algún grupo en modo presupuestario efectivo `live`, aunque `ads_optimizer_mode` sea `off` o `shadow`. Si no existía trabajo previo y la corrida crea un lote `live` nuevo o un `cambio_total`, `_fase_apply` recibe ese cliente bajo demanda y no queda `None`. `_fase_apply` aplica presupuestos solo con el modo `ads_presupuesto_*` efectivo `live`, no con `ads_optimizer_mode`. En `off` solo permite reconciliación y reversa explícita; en `shadow` no envía escrituras.

`_plan_de_hoy` y `_atiende` consultan `v_presupuesto_lote_estado` no terminal, autorizaciones `cambio_total` vigentes sin lote live y autorizaciones de reversa pendientes. Cualquiera de esos trabajos abre un ejecutor de conciliación/reversa aunque ya exista un ciclo cerrado hoy o bids esté `off/shadow`. No se abre política nueva ni se usa `v_decision_huerfana` para mezclar presupuestos con pujas. Antes de cada reanudación se relee el modo presupuestario: `off/shadow` solo reconcilia o revierte; `live` continúa únicamente el mismo lote live.

`app/cli.py` agrega `presupuesto-modo`, que escribe plataforma y grupo en una sola versión mediante `config_write.guarda_config`. Exige `--base-config-version-id current`, resuelve ese identificador en base y aborta si cambió antes del commit. Calcula el modo efectivo como el nivel más restrictivo. Con `--mostrar` solo imprime plataforma, grupo, modo configurado y modo efectivo, sin escribir.

También agrega `presupuesto-recupera`, que llama `atender_plataforma(..., forzar=True, solo_presupuestos=True)`. Ese camino omite `metricas_listas.guarda` y la compuerta de un ciclo ya cerrado, pero nunca abre un origen nuevo ni decisiones de bids. Solo continúa lotes live abiertos, autorizaciones `cambio_total` pendientes y reversas autorizadas. Sin trabajo pendiente devuelve `sin_trabajo` sin llamadas externas.

`presupuesto-ciclo` es el camino distinto para crear política presupuestaria. Llama `atender_plataforma(..., forzar=False, solo_presupuestos=True)`: conserva `metricas_listas.guarda`, permite un origen presupuestario nuevo incluso si el ciclo diario de bids ya cerró y nunca abre decisiones de bids. La sonda `live` usa este comando, no `presupuesto-recupera`, que seguiría devolviendo `sin_trabajo` tras un lote `shadow`.

La rama `solo_presupuestos=True` no hereda `plan_del_dia=not forzar` de bids: `forzar=False` abre origen presupuestario tras ciclo cerrado y `forzar=True` solo recupera sin origen nuevo. Un envelope `solo_presupuestos=True` no escribe `decision_committed_at` y queda excluido de `_SQL_ORIGEN_HOY`, para que una sonda presupuestaria anterior al horario de bids no suprima las pujas diarias.

- [ ] **Step 4: Probar ciclo real sin escritura externa**

```python
def test_ciclo_shadow_guarda_lote_y_no_hace_put():
    # atender_plataforma con ads_presupuesto_amazon_mx='shadow'.
    # Crea lote y decisiones budget; transporte registra cero PUT.

def test_presupuesto_modo_escribe_plataforma_y_grupo_atomicamente():
    # presupuesto-modo ... --base-config-version-id current crea una sola config_version.
    # Si current cambio antes del commit aborta. --mostrar refleja el modo efectivo sin escribir.

def test_shadow_a_live_no_aplica_el_lote_shadow():
    # Cambiar modo y ejecutar atender_plataforma crea otra liberacion live.
    # El lote shadow sigue sin intentos.

def test_recuperacion_presupuesto_no_depende_de_bids():
    # Bids off + presupuesto live abre recuperacion de un lote live incierto y construye cliente.
    # live->shadow y live->off impiden nuevos PUT pero permiten GET de conciliacion y reversa.
    # Al volver a live solo continua el mismo lote live; nunca uno shadow.

def test_recupera_abre_tras_ciclo_cerrado_sin_metricas_ni_origen_nuevo():
    # Ciclo shadow cerrado + sonda live + autorizacion de reversa pendiente: presupuesto-recupera abre ejecutor.
    # No llama metricas_listas.guarda, no abre origen y no decide bids.
    # Sin lote/autorizacion pendiente devuelve sin_trabajo y cero llamadas externas.
    # app/cycle.py conserva <= 1,148 lineas porque las compuertas viven en cycle_presupuesto.py.

def test_cliente_presupuesto_existe_para_lote_nuevo_live_con_bids_apagado():
    # ads_optimizer_mode='off' y grupo live: _corre_fases omite lecturas de bids pero conserva cliente_presupuesto.
    # El lote redistribucion o cambio_total nuevo se aplica con ese cliente, nunca con aplicador=None.
    # Con grupo shadow no hay escrituras externas.

def test_presupuesto_ciclo_crea_sonda_tras_ciclo_cerrado():
    # Tras lote shadow cerrado, presupuesto-ciclo conserva metricas_listas.guarda y crea una liberacion live nueva.
    # No llama presupuesto-recupera (que devolveria sin_trabajo) ni abre decisiones de bids.
    # El envelope solo_presupuestos no escribe decision_committed_at ni suprime las pujas diarias.

def test_estados_de_lectura_y_crash_tienen_desenlace():
    # Lectura confirma destino, confirma valor anterior, sigue ambigua y rechazo tras donante.
    # Crash antes/despues del ledger y antes/despues del PUT: recuperacion sin duplicar.
```

Run: `uv run --frozen python -m pytest tests/test_migracion_0105.py tests/test_presupuesto_io.py tests/test_cycle_presupuesto.py -q`
Expected: PASS.

- [ ] **Step 5: Verificación en vivo, rendimiento y PR**

Live: ejecutar `app.cycle.atender_plataforma` en `shadow` con datos sembrados. Debe producir el lote esperado y cero llamadas de escritura. Aplicar `0105` y su reversa sobre una copia desechable.
Perf: comparar la fase TX2 antes y después sobre el mismo snapshot. El incremento no puede superar 250 ms ni 20% del tiempo base. No se permiten consultas por campaña dentro de un loop.
PR: abrir con `piloto.json`, evidencia `shadow` y la sonda de migración. Despliegue inicial con todas las claves `off`.

---

### AUTO05-04: Propuestas, alertas y autorización del total

**Files:**
- Modify: `app/pantalla_dinero.py`
- Modify: `app/presupuesto_io.py`
- Modify: `app/api_write.py`
- Modify: `app/templates/donde_poner_el_dinero.html`
- Modify: `app/static/js/dinero.js`
- Modify: `app/notifica.py`
- Modify: `.cursor/skills/verify-orbit/features/dinero.md`
- Test: `tests/test_auto05_ui.py`

**Interfaces:**
- Consumes: `estado_lotes`, propuestas `shadow`, motivos de abstención, ajuste manual existente.
- Produces: `GET /api/ads-optimizer/presupuesto-lote/plan`, `POST /api/ads-optimizer/presupuesto-lote/autorizar-total` con respuesta `autorizacion_total_id`, campos visibles de propuesta/estado/motivo y alerta de fuente desactualizada.

- [ ] **Step 1: Escribir pruebas de pantalla y autorización**

```python
def test_propuesta_explica_movimiento_y_abstenciones(client):
    # La pantalla muestra donante, receptora, total y motivo por campana sin datos.

def test_autorizar_total_exige_misma_moneda_destinos_y_token(client):
    # 1000 MXN solo para un grupo MX; no crea ni compensa USD.
    # Sin token o con token invalido responde 401.
    # Actor, literal, revisiones, destinos o vencimiento invalidos responden 422.
    # Ningun fallo crea autorizacion, lote, intento ni llamada externa.

def test_fuente_stale_genera_alerta_y_bloquea_propuesta(client):
    # La pantalla y el digest dicen fuente desactualizada; no ofrecen aplicar.
```

Run: `uv run --frozen python -m pytest tests/test_auto05_ui.py -v`
Expected: FAIL porque las rutas y campos no existen.

- [ ] **Step 2: Implementar propuestas y motivos visibles**

Cada grupo muestra total antes/después, donante, receptora, evidencia y estado. Las abstenciones se leen de `presupuesto_evaluacion` y distinguen `sin_datos`, `inmaduro`, `stale`, `sin_donante`, `sin_receptora`, `lote_abierto` y `cambio_manual`. `optimizer_cycle.notes['presupuesto']` contiene `evaluaciones`, `abstenciones`, `lotes_abiertos`, `compensaciones` y `auth_bloqueado`. `digest_ciclo` alerta fuente stale, incertidumbre que persiste al siguiente ciclo, efecto parcial, 401/403 y reversa incompleta. No se crea un canal nuevo.

- [ ] **Step 3: Implementar autorización separada del total**

La ruta usa `Depends(exige_token)` y `ConexionEscritura`. El formulario exige grupo, moneda, total exacto, destinos por campaña, revisiones, vencimiento, actor, token y `AUTORIZAR TOTAL`. El servidor vuelve a validar el literal y todos los campos. Solo registra una autorización en `presupuesto_autorizacion_total`; no crea un lote ni aplica cambios en esta entrega. AUTO05-05 validará la autorización y las revisiones antes de crear el lote `cambio_total` en `live`. No ofrece una bolsa común MX/US ni reparto proporcional automático.

- [ ] **Step 4: Verificación unitaria, visual y rendimiento**

Unit: `uv run --frozen python -m pytest tests/test_auto05_ui.py -q` debe pasar.
Live: ejecutar `orbit-verify launch`, `doctor`, recorrer **Dónde poner el dinero**, comprobar propuestas, motivos y validación del total; cerrar con `cleanup`. Ninguna acción envía PUT en esta entrega.
Perf: comparar el endpoint antes y después con el mismo mercado. El aumento no puede superar 100 ms ni 15% del tiempo base.
Review: David revisa la interacción antes de merge. La autorización `live` del piloto sigue bloqueada hasta AUTO05-05.

---

### AUTO05-05: Aplicador, reconciliación, reversa y piloto

**Files:**
- Create: `app/apply_presupuestos.py`
- Modify: `app/cycle_presupuesto.py`
- Modify: `app/cli.py`
- Modify: `app/apply_ajustes.py`
- Modify: `app/apply_reversa.py`
- Modify: `app/cycle_apply.py`
- Modify: `app/api_write.py`
- Modify: `app/templates/donde_poner_el_dinero.html`
- Modify: `app/static/js/dinero.js`
- Modify: `docs/APPLY.md`
- Modify: `docs/DATABASE.md`
- Test: `tests/test_apply_presupuestos.py`
- Test: `tests/test_aplica_ajuste.py`
- Test: `tests/test_cycle_presupuesto.py`

**Interfaces:**
- Consumes: `decision(kind='budget')`, `apply_attempt`, `decision_application`, `apply_estados.decidir`, `campana_ajuste`, AUTO-04 `aplica_ajuste_motor` integrado.
- Produces: `procesa_autorizaciones_pendientes(conn, *, cycle_id: int, config_version_id: int, politica: PoliticaPresupuesto, decided_at: dt.datetime) -> tuple[int, ...]`, `reconcilia_presupuestos(conn, cliente, platform: str, *, tick=None) -> ResumenReconciliacion`, `aplica_presupuestos(conn, *, dsn: str, cliente, platform: str, cycle_id: int, settings: Mapping, tick=None) -> ResumenAplica`, `aplica_presupuesto_decision(conn, cliente, *, platform: str, decision: DecisionPresupuesto, tick=None)`, `revierte_lote(conn, *, reversa_autorizacion_id: int, dsn: str, cliente, tick=None) -> ResumenAplica`, `POST /api/ads-optimizer/presupuesto-lote/{lote_id}/revertir`, orden posterior unificado manual/automático y resumen por lote.

- [ ] **Step 1: Escribir pruebas de fallos, orden y concurrencia**

```python
def test_donante_primero_y_replay_sin_doble_put():
    # Un lote 200.03 -> 190.03 y 100.05 -> 110.05 acumula exactamente dos PUT.

def test_timeout_reconcilia_y_reanuda_sin_reenvio():
    # Timeout donante: GET confirma; solo receptora recibe el siguiente PUT.
    # Timeout receptora: GET confirma; no hay otro PUT.

def test_lote_abierto_bloquea_evidencia_nueva():
    # Tras una reduccion, cambia la evidencia: cero lotes nuevos hasta estado terminal.

def test_401_403_no_reanima_lote_al_recuperar_acceso():
    # Sin efectos: rechazado terminal y exige evidencia nueva.
    # Con efecto previo: compensacion_pendiente; solo reconcilia o revierte, nunca reanuda el original.

def test_cambio_total_exige_autorizacion_vigente_y_un_solo_uso():
    # Sin autorizacion no hay lote. Reutilizarla falla. Vencerla antes del PUT frena nuevas escrituras.
    # Reconciliar lectura o revertir despues del vencimiento sigue permitido.
    # procesa_autorizaciones_pendientes llama crea_lote_cambio_total antes de redistribucion.
    # Con lote total creado o fallo de base, redistribucion no abre otro lote en ese grupo.
    # Una autorizacion pendiente abre ejecutor aunque el ciclo del dia ya cerro.

def test_orden_posterior_manual_o_automatica_invalida():
    # Una orden posterior en campana_ajuste o decision budget impide el PUT viejo.
    # Ubicacion, shadow y otra campana no invalidan.

def test_lectura_viva_y_candado_durante_http():
    # Receptora alterada antes de empezar: validacion conjunta produce cero PUT en todo el lote.
    # Amazon tiene otro presupuesto que la base en la lectura individual: cero PUT y cambio_externo.
    # Lectura ausente/ilegal: cero PUT. Durante PUT otra conexion no toma el candado campana/presupuesto.

def test_off_entre_donante_y_receptora_impide_siguiente_put():
    # Donante confirmada; modo cambia a off o shadow antes de la siguiente decision.
    # No nace otro intento ni PUT; solo se permite reconciliacion o reversa explicita.

def test_reversa_parcial_y_completa_respeta_cambio_posterior():
    # Reversa reduce receptora antes de restaurar donante.
    # Si receptora no puede reducirse, no restaura donante ni aumenta el total.
    # El total proyectado nunca supera el total anterior al lote original.

def test_reversa_autorizada_si_ejecuta_en_off_sin_abrir_politica():
    # Donante confirmada, receptora falla y grupo pasa a off.
    # La autorizacion admin permite PUT solo de reversa y restaura sin nuevos lotes de politica.
    # En shadow la misma autorizacion no produce escrituras externas.

def test_reversa_admin_autoriza_y_motor_ejecuta_con_roles_reales(client):
    # Sin token responde 401. Actor/literal invalidos responden 422.
    # POST /presupuesto-lote/<id>/revertir con REVERTIR LOTE solo crea autorizacion admin.
    # El ciclo app_decide crea una sola reversa enlazada; app_admin no escribe decision/apply_attempt.

def test_presupuesto_recupera_no_espera_ingesta_ni_ciclo_nuevo():
    # Tras shadow cerrado, live y autorizacion de reversa, presupuesto-recupera abre ejecutor sin metricas.
    # No abre origen ni bids. Reversa autorizada en off ejecuta con candado y readback.

def test_presupuesto_ciclo_y_cliente_nuevo_live_no_quedan_sin_trabajo():
    # Tras shadow cerrado, presupuesto-ciclo crea liberacion live con metricas_listas.guarda.
    # Con bids off, cliente_presupuesto aplica el lote nuevo sin pasar por aplicador de bids.
```

Run: `uv run --frozen python -m pytest tests/test_apply_presupuestos.py tests/test_aplica_ajuste.py -v`
Expected: FAIL porque el aplicador no existe.

- [ ] **Step 2: Extraer el núcleo común sin romper manual ni AUTO-04**

`app/apply_ajustes.py` conserva PUT de presupuesto, candado campaña/campo y readback. La entrada automática acepta `decision(kind='budget')`; no exige literal humano. `aplica_presupuestos` abre una conexión dedicada `autocommit=False`.

Antes del primer PUT, una fase de GET valida conjuntamente todas las bases en Amazon: presupuesto, moneda, grupo, plataforma, estado y propiedad del campo. Si una receptora fue alterada antes de empezar, todo el lote hace cero PUT. Después, cada decisión commitea su intención, toma el candado campaña/presupuesto y vuelve a resolver el modo efectivo dentro del candado. `off/shadow` impide cualquier nuevo intento ordinario, incluso entre donante y receptora de la ejecución inicial. La única excepción es una reversa explícita autorizada en `off`: el motor crea o reutiliza su único lote de reversa liberado y permite intentos/PUT de reversa con los mismos candados, lecturas y límites. `shadow` sigue sin escrituras externas. Con modo `live`, otra lectura individual justo antes del PUT exige presupuesto y moneda exactamente iguales a `antes`. Lectura ausente, ilegible o distinta aborta sin PUT. El candado se conserva hasta el sello final. AUTO-04 conserva su comportamiento y todas sus pruebas.

La orden posterior solo incluye `campana_ajuste.clase='presupuesto'` que cambie ese campo y decisiones budget de lotes live pendientes o confirmadas. Excluye ubicación, shadow y campañas distintas. La clave cronológica es `creado_el` para manual y `decided_at` para automática. El desempate es `(timestamp, prioridad, id)`; manual tiene prioridad mayor para que gane cualquier lectura simultánea ambigua.

- [ ] **Step 3: Implementar lote, reconciliación y reversa**

Al iniciar la fase de presupuestos, `procesa_autorizaciones_pendientes` lee las autorizaciones vigentes sin lote live ordenadas por `id` y ejecuta `crea_lote_cambio_total` antes de evaluar `redistribucion` para ese grupo. Si crea el lote o falla por base inválida, vencimiento o lote abierto, el grupo queda fuera de `redistribucion` durante esa fase. Solo si no hay autorización pendiente puede evaluar `redistribucion`. `_plan_de_hoy` incluye esas autorizaciones en la condición de apertura del ejecutor, también tras un ciclo cerrado.

Todas las intenciones nacen antes del primer HTTP. El primer `apply_attempt` consume evidencia. Un intento ambiguo detiene el lote. La reconciliación solo lee y sella lo observado. La reanudación aplica lo pendiente con base vigente y autorización no vencida cuando sea `cambio_total`.

`cycle_presupuesto.py` abre la recuperación aunque el ciclo del día esté cerrado o bids esté `off/shadow`. También construye y conserva `cliente_presupuesto` para un lote `live` nuevo o un `cambio_total`, separado del `aplicador` de bids. `presupuesto-ciclo` crea política nueva con `forzar=False, solo_presupuestos=True` y conserva `metricas_listas.guarda`; `presupuesto-recupera` ejecuta recuperación con `forzar=True, solo_presupuestos=True`, sin esa guarda, sin origen nuevo y sin decisiones de bids. En `off` solo continúa lotes abiertos o reversas autorizadas. `app/cycle.py` delega las compuertas para no superar su techo de 1,148 líneas.

El endpoint admin exige token, actor y `REVERTIR LOTE`, pero solo inserta `presupuesto_reversa_autorizacion` y devuelve `reversa_autorizacion_id`. No recibe DSN del motor ni cliente Amazon. El ciclo lee esa autorización y `revierte_lote` la ejecuta con `app_decide`, conexión dedicada y cliente de la plataforma obtenida del lote original. La reversa es otro lote con `reversa_de_lote_id` y `reversa_autorizacion_id`, único por original.

Primero reduce todas las receptoras confirmadas. Si una no puede reducirse, aborta antes de restaurar donantes. Antes de cada PUT calcula el total proyectado y exige que no supere `original.total_antes` ni el límite autorizado vigente. Una donante superada queda fuera y se reporta. Reintentar la autorización ejecuta la misma reversa sin duplicarla. Ninguna reversa toca un valor posterior.

- [ ] **Step 4: Verificación unitaria, integración y rendimiento**

Run: `uv run --frozen python -m pytest tests/test_apply_presupuestos.py tests/test_aplica_ajuste.py tests/test_cycle_presupuesto.py tests/test_architecture.py -q`
Expected: PASS, incluida la suite de AUTO-04. Aplicar la reversa `0105` sobre una copia y comprobar que conserva grants y triggers de AUTO-04.
Live: ejecutar `app.cycle.atender_plataforma` con transporte simulado para cada fila de la matriz de fallos. La sonda real y su reversa ocurren en Step 5 después de habilitar el grupo.
Perf: cada campaña modificada genera como máximo un PUT y una confirmación por intento. Reconciliación no genera PUT. No hay lecturas N+1 adicionales fuera del aplicador.

- [ ] **Step 5: Desplegar, practicar, activar y revertir en orden**

1. Aplicar migración y código con todo `off`. Verificar `/health` y ausencia de lotes nuevos. Leer `grupo_id` y `plataforma` desde `piloto.json` y comprobar que existen:

```bash
GRUPO=$(python3 -c 'import json; print(json.load(open("docs/evidencia/auto-05/medicion/piloto.json"))["grupo_id"])')
PLAT=$(python3 -c 'import json; print(json.load(open("docs/evidencia/auto-05/medicion/piloto.json"))["plataforma"])')
test "$GRUPO" != "None" && test -n "$PLAT"
docker exec orbit-app-1 python -m app.cli presupuesto-modo --platform "$PLAT" --grupo-id "$GRUPO" --modo off --base-config-version-id current
docker exec orbit-app-1 python -m app.cli presupuesto-modo --platform "$PLAT" --grupo-id "$GRUPO" --mostrar
```

2. Cambiar a `shadow`, comprobar el modo efectivo y ejecutar `app.cycle.atender_plataforma`. Debe crear evaluaciones/lote `shadow`, cero PUT y alertas visibles:

```bash
docker exec orbit-app-1 python -m app.cli presupuesto-modo --platform "$PLAT" --grupo-id "$GRUPO" --modo shadow --base-config-version-id current
docker exec orbit-app-1 python -m app.cli presupuesto-modo --platform "$PLAT" --grupo-id "$GRUPO" --mostrar
docker exec orbit-app-1 python -m app.cli presupuesto-ciclo --platform "$PLAT" --grupo-id "$GRUPO"
```

3. David confirma `grupo_id` y límites. Cambiar solo ese grupo y plataforma a `live`, comprobar el modo efectivo y dejar los demás grupos `off`:

```bash
docker exec orbit-app-1 python -m app.cli presupuesto-modo --platform "$PLAT" --grupo-id "$GRUPO" --modo live --base-config-version-id current
docker exec orbit-app-1 python -m app.cli presupuesto-modo --platform "$PLAT" --grupo-id "$GRUPO" --mostrar
docker exec orbit-app-1 python -m app.cli presupuesto-ciclo --platform "$PLAT" --grupo-id "$GRUPO"
```

4. Ejecutar la sonda real pequeña con `presupuesto-ciclo`, que conserva `metricas_listas.guarda` y crea una liberación `live` nueva aunque el ciclo de `shadow` ya haya cerrado. No usar `presupuesto-recupera`, que devolvería `sin_trabajo`. Leer Amazon y exigir total conservado, cero decisiones fuera del grupo y todas las decisiones confirmadas.
5. Ejecutar `POST /api/ads-optimizer/presupuesto-lote/{lote_id}/revertir` con token, actor y `REVERTIR LOTE`. Después ejecutar `docker exec orbit-app-1 python -m app.cli presupuesto-recupera --platform "$PLAT" --grupo-id "$GRUPO"` para que el motor cree y aplique la reversa autorizada aunque el ciclo ya haya cerrado. Leer Amazon y exigir restauración sin pisar cambios posteriores.
6. Si cualquier paso falla, dejar el grupo `off` y comprobarlo. Conservar evidencia y lote abierto para diagnóstico, sin abrir otro lote compensatorio:

```bash
docker exec orbit-app-1 python -m app.cli presupuesto-modo --platform "$PLAT" --grupo-id "$GRUPO" --modo off --base-config-version-id current
docker exec orbit-app-1 python -m app.cli presupuesto-modo --platform "$PLAT" --grupo-id "$GRUPO" --mostrar
```

El criterio de salida exige la sonda y la reversa reales confirmadas. El estado final de activación queda documentado; no se infiere por el despliegue.

---

### AUTO05-06: Pacing shadow condicionado a fuente real

**Files:**
- Modify: `app/optimizer/presupuesto.py`
- Modify: `app/presupuesto_io.py`
- Modify: `app/cycle_apply.py`
- Modify: `app/pantalla_dinero.py`
- Test: `tests/test_auto05_pacing.py`

**Interfaces:**
- Consumes: una fuente medida en AUTO05-01 con `campana_id`, `dia_perfil`, `gasto`, `moneda`, `observed_at` y frescura demostrada.
- Produces: `GastoIntradia`, `PoliticaPacing`, `decide_pacing(campana, apertura, gasto, ahora, politica: PoliticaPacing) -> LotePresupuesto | Abstencion`, propuestas `shadow` de freno sin liberación `live`.

`PoliticaPacing` declara `holgura: Decimal`, `max_antiguedad: timedelta`, `fraccion_minima: Decimal`, `piso: Dinero` y `redondeo: Literal['CEILING_CENT']`. `minuto_del_perfil = 0` produce abstención antes de calcular. La proyección es `gasto * 1440 / minuto_del_perfil`; actúa solo si supera `apertura * (1 + holgura)`. El destino es `max(gasto_observado, piso)` sin superar apertura. Los valores salen de `pacing_fuente.json`, no del prototipo.

- [ ] **Step 1: Comprobar la puerta de fuente**

Si AUTO05-01 no encontró una fuente real y fresca, esta entrega no abre PR. Se documenta `pacing_estado: sin_fuente` y AUTO-05 cierra con redistribución. No se fabrica gasto desde métricas diarias ni se activa AMS por arrastre.

- [ ] **Step 2: Escribir pruebas de pacing**

```python
def test_pacing_solo_gasto_y_apertura_no_compone():
    # Gasto 80 MXN a las 12:00 y apertura 100 -> freno 80.
    # Misma observacion repetida: cero efecto. Observacion nueva con gasto mayor: nuevo freno desde apertura.
    # Una lectura menor nunca aumenta el presupuesto ya reducido.

def test_pacing_none_stale_otro_dia_o_dayparting_abstiene():
    # Ningun caso produce lote live ni PUT. Minuto cero abstiene sin dividir.
    # Cambio DST y medianoche del perfil usan su zona IANA.
```

Run: `uv run --frozen python -m pytest tests/test_auto05_pacing.py -v`
Expected: FAIL porque `decide_pacing` no existe.

- [ ] **Step 3: Implementar pacing shadow y verificar**

No recibe ventas ni ACoS. Solo reduce desde el presupuesto de apertura. La misma observación es idempotente; una observación nueva con más gasto calcula desde apertura sin aumentar una reducción anterior. El destino nunca baja del gasto observado ni del piso. Restaurar requiere otra autorización. La pantalla marca todas las propuestas como práctica.

Unit: `uv run --frozen python -m pytest tests/test_auto05_pacing.py -q` debe pasar.
Live: alimentar la función con una lectura real de la fuente y comprobar `shadow`, cero PUT y ausencia de compensación entre campañas.
Perf: una lectura agregada por plataforma y tick; ninguna consulta por campaña dentro del loop.

## Registro de revisión del plan

- Ronda 1: 16 hallazgos sobre autorización, concurrencia, lectura viva, reversa, evidencia, estados, ciclo, permisos, alertas, umbrales, activación, HTTP y pacing. Todos quedaron incorporados.
- Ronda 2: 9 hallazgos sobre candado de cambio total, coherencia del esquema, modo por PUT, validación conjunta, reversa admin/motor, motivos CHECK, estados sin intentos, 401/403 y cambio de modos. Todos quedaron incorporados.
- Ronda 3: 1 hallazgo sobre reversa en `off`. Se agregó la excepción solo para reversa explícita autorizada y su prueba en `off`/`shadow`.
- Las tres revisiones usaron agentes independientes con el mismo modelo del autor por falta de pool de modelos.
- Revisión Neon (`gemini-4-neon-xhigh`): **BLOQUEADO**, con 3 P0 y 2 P1 sobre permisos `FOR UPDATE`, unicidad de decisiones budget, recuperación/reversa, grants de configuración y llamada de cambio total. Veredicto completo en `docs/evidencia/auto-05/plan/REVISION-NEON.md`.
- Cierre acotado de Neon: hallazgos 1, 2, 4 y 5 resueltos; quedó un P1 residual sobre sonda tras `shadow` y cliente para lotes nuevos `live` con bids apagado (`docs/evidencia/auto-05/plan/REVISION-NEON-CIERRE.md`). Se corrigió con `presupuesto-ciclo` para política nueva y `cliente_presupuesto` independiente del aplicador de bids. Sin otra ronda por tope del relevo.
- Revisión final Neon (`gemini-4-neon-xhigh`): **APROBADO PARA AUTO05-00**, sin P0/P1 abiertos (`docs/evidencia/auto-05/plan/REVISION-NEON-FINAL.md`). Sus notas P2 sobre `solo_presupuestos`/`decision_committed_at` y archivos quedaron incorporadas en AUTO05-03.

## Cierre y documentación posterior

- [ ] Actualizar `graphify update .` después de cada entrega de código.
- [ ] Actualizar `docs/APPLY.md` y `docs/DATABASE.md` con roles, lotes, estados y reversa antes de AUTO05-05.
- [ ] Actualizar `plans/ROADMAP.md`, `plans/ORDEN-IMPLEMENTACION.md` y `plans/manifest.json` solo después de integrar y desplegar AUTO05-05. Registrar pacing como pendiente si AUTO05-06 no tiene fuente.
- [ ] Ejecutar la suite dirigida completa de AUTO-05 y las suites vecinas de ajustes, ciclo, configuración y AUTO-04.
- [ ] Ejecutar `ruff check app tests tools`, `ruff format --check app tests tools` y `pre-commit run --all-files` antes del PR final.
- [ ] Dejar evidencia del piloto y de la reversa en `docs/evidencia/auto-05/piloto/`. No declarar mejora económica sin comparación posterior contra una referencia explícita.
