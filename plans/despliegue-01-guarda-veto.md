# DESPLIEGUE 01 — La guarda de despliegue no espera a un harvest en `pending_veto`

Estado: plan (sin código). Implementa DeepSeek V4.1 Flash por opencode go; revisa el plan otro modelo fuerte (veredicto abajo); el lead revisa el código.

## Problema

`tools/despliegue/comun.sh` (`estado_guardas`, ~línea 261) cuenta como «harvest en vuelo» toda fila de `apply_queue` con `kind = 'harvest'` y `estado NOT IN ('applied','failed','vetoed','discarded')`. Eso incluye `pending_veto`: una propuesta que solo espera su ventana de veto de 48 h y que nadie está aplicando.

Consecuencia real (2026-11-28): la propuesta #82 (harvest de «arras de boda personalizadas», Amazon MX) entró en `pending_veto` a las 09:41 UTC con `vence_el` 2026-11-30 09:41:02. `desplegar.sh` agotó dos veces su plazo de 600 s con guardas `true|0|1|0|0` y salió 75 sin cambiar nada. El PR #810 (Campañas) quedó sin desplegar. Como `libera_vencidos` solo corre dentro del ciclo diario (`cycle_apply.py:529`) y el ciclo MX corre ~09:40 UTC, la fila puede quedar en `pending_veto` hasta el ciclo del 1-dic: cada harvest propuesto frena todos los despliegues de 2 a 3 días. Eso contradice la decisión del dueño del 2026-09-28 (se despliega a cualquier hora; la única guarda es técnica: no recrear `orbit-app-1` con un ciclo `running` ni encima de un harvest a medias, `docs/DEPLOY.md` §2509).

## Cambio

En `estado_guardas`, el tercer campo cuenta solo las filas de harvest que de verdad están en ejecución o a punto de estarlo:

```sql
(SELECT count(*) FROM apply_queue WHERE kind = 'harvest' AND estado IN ('released', 'applying'))
```

- `pending_veto` deja de bloquear. Nada la toca fuera del ciclo: la libera `libera_vencidos` dentro del ciclo, y el ciclo ya está cubierto por el campo 2 (`optimizer_cycle.status = 'running'`) y por el campo 5 (`app.cli` vivo en `docker top`), además de la última mirada en el mismo shell que recrea (`desplegar.sh`, paso 5).
- `released` y `applying` siguen bloqueando (conservador: `released` fuera de un ciclo indica un barrido interrumpido, mejor inspeccionar antes de recrear).
- Lista **cerrada** (`IN`) en vez de abierta (`NOT IN`): un estado nuevo que se agregue al CHECK de `apply_queue.estado` no bloquea por accidente; si se agrega un estado de ejecución, este plan exige añadirlo aquí (lo nombra el comentario de la función).
- Campo 4 (`harvest_job` con `fase NOT IN ('done','failed')`) no cambia: cubre los jobs a medias (negative creado sin exacta, exacta sin readback, hermanas).
- `GUARDAS_LIBRES` sigue `true|0|0|0|0`. Solo `desplegar.sh` llama a `estado_guardas` (líneas 37 y 134); `checklist.sh` y `rollback.sh` cargan `comun.sh` pero no la usan (`rollback.sh` solo mira `docker top` en `recrea_contenedor --reversa`).
- `docs/DEPLOY.md` §2509 (consulta manual) se alinea con la misma condición y explica que una propuesta en `pending_veto` no es un harvest a medias.

## Matriz de fallos

| Frontera | (1) Nivel y por qué | (2) Timeout / 429-500 / 401-403 / vacío | (3) Pieza vecina apagada o falla su lectura | (4) Cambio de modo, cierre de día, reinicio a la mitad | (5) Prueba |
|---|---|---|---|---|---|
| Lectura de guardas (`q` por ssh a `orbit_read`) | Fila de `apply_queue` por estado: el estado es el único hecho que dice si alguien está escribiendo en Amazon | Si la consulta falla, `estado_guardas` devuelve 1 y `desplegar.sh` sale 1 sin cambiar nada (sin cambio) | Si `docker top` falla, sale 1 (sin cambio) | Sin estado intermedio nuevo: es una lectura | Prueba con base real: una fila `pending_veto` da campo 3 = 0; `released` y `applying` dan 1 |
| Recreación de `orbit-app-1` mientras hay `pending_veto` | Contenedor completo | No aplica | La fila sigue en la base; el contenedor nuevo la ve igual | El ciclo siguiente la libera con el código nuevo; sus `inputs` y su `request_payload` ya están guardados en la fila y en `decision`, no en memoria | Prueba: la fila `pending_veto` sobrevive intacta y el barrido la libera igual (prueba existente de `libera_vencidos` sigue verde) |
| Ciclo que arranca durante el despliegue | Ciclo por plataforma | No aplica | Campo 2 y campo 5 lo ven; la última mirada y la recreación comparten shell (sin cambio) | Si un ciclo libera la fila (`released`) entre la guarda y la recreación, el campo 5 (`app.cli` vivo) ya frena la recreación en el mismo shell | Prueba de la función de entrada `estado_guardas` con una fila `released`: bloquea |
| Veto del dueño durante la recreación | Petición HTTP | `POST /api/ads-optimizer/veto` puede fallar unos segundos; el dueño reintenta; la fila no cambia hasta que el POST entra | No aplica | Sin efecto en el estado | Manual, no requiere prueba |
| Migración del despliegue que toque `apply_queue` | Esquema | Igual que hoy: las migraciones corren en una transacción y la reversa del despliegue las deshace | No aplica | Una fila `pending_veto` cruza despliegues desde siempre (las ventanas duran 48 h): la migración debe ser compatible con filas vivas, como ya exige el procedimiento sellado | Sin cambio |

Nada en este cambio escribe en la base ni en Amazon: solo deja de esperar a una fila que no está en ejecución.

## Pruebas

- `tests/test_despliegue_motor.py` (o el archivo de pruebas de `comun.sh` que corresponda): la función `estado_guardas` (o la consulta que usa, extraída para probarla contra la base de pruebas) devuelve campo 3 = 0 con una fila harvest `pending_veto`, 1 con `released`, 1 con `applying` y 0 con las terminales. Salida antes (falla con `pending_veto`) y después (pasa).
- Comprobación real tras desplegar: `desplegar.sh --ensayo` imprime «guardas: libres» con la propuesta #82 todavía en `pending_veto`.

## Fuera de alcance

- Botón «Aplicar ya» en `/cortes` (otro encargo, con su propio plan).
- `pause`/`negative` en cola no se cuentan hoy y siguen sin contarse.

## Veredicto del revisor

Revisor: Gemini 4 Argon (`agy --print`, modo plan, solo lectura), 2026-11-28. Codex no pudo correr (modelo no disponible en su cuenta). El hallazgo 1 ya se corrigió en el texto del plan.

**APROBADO**

### Verificación contra `origin/master`

- **Estados de `apply_queue.estado` (`migrations/0002_apply.sql:68-70`, `184-264`):** el `CHECK (apply_queue_estado_valido)` admite exactamente 7 estados: `'pending_veto'`, `'released'`, `'applying'`, `'applied'`, `'failed'`, `'vetoed'`, `'discarded'`. Los únicos no terminales son `pending_veto`, `released` y `applying`. Cambiar `estado NOT IN ('applied', 'failed', 'vetoed', 'discarded')` por `estado IN ('released', 'applying')` en `tools/despliegue/comun.sh:266-267` deja fuera únicamente a `pending_veto`.
- **Caminos hacia Amazon para `harvest` en `pending_veto` o `released`:** **no existe ningún camino fuera del ciclo** (ni ruta HTTP, ni otro cron, ni script en `tools/`) que tome una fila `harvest` en `pending_veto` o `released` y escriba en Amazon:
  - `_SQL_VENCIDAS` (`app/apply_cola.py:163-170`), `_SQL_LIBERA` (`app/apply_cola.py:172-176`) y `_procesa_harvest_liberada` → `apply_harvest.aplica_harvest` (`app/apply_cola.py:598-619`, `app/apply_harvest.py:815-835`) solo corren dentro de `libera_vencidos` (`app/apply_cola.py:698-862`), invocada únicamente desde `_fase_apply` (`app/cycle_apply.py:529`) → `app/cycle.py:812`.
  - `reconcilia_harvest` (`app/apply_harvest_reconciliacion.py:616-750`), que puede retomar un `harvest_job` no terminal cuya cola siga en `released` (`app/apply_harvest_reconciliacion.py:690-720`), solo corre desde `_fase_reconciliacion` (`app/cycle_apply.py:384`, llamada en `app/cycle.py:1041` y `app/cycle_apply.py:483`). Además, ese caso ya tiene `harvest_job` en vuelo (campo 4) y fila en `released` (campo 3).
- **Cobertura de guardas y recreación (`tools/despliegue/`):**
  - En `tools/despliegue/crontab-orbit.txt:15-18` (instalado por `tools/despliegue/cron_orbit.sh:24`), los ciclos corren como `docker exec orbit-app-1 python -m app.cli cycle --platform amazon_{us,mx}`.
  - Un ciclo activo queda cubierto por el campo 2 (`optimizer_cycle.status = 'running'`, `comun.sh:265`), el campo 5 (`grep -c 'app\.cli'` sobre `docker top orbit-app-1`, `comun.sh:271-272`) en el paso 1 (`tools/despliegue/desplegar.sh:132-145`), y por la última mirada en `recrea_contenedor` (`tools/despliegue/comun.sh:82-108`, invocada en `desplegar.sh:217`), que comprueba cero procesos `app.cli` en el mismo shell remoto que ejecuta `docker compose ... up -d --no-deps --no-build app`.

### Hallazgos

1. **[P2 — Imprecisión menor en texto del plan] `tools/despliegue/checklist.sh:5` y `tools/despliegue/rollback.sh:6`:** el plan afirma que ambos usan `estado_guardas` y heredan el cambio. En realidad cargan `comun.sh`, pero solo `desplegar.sh:37,134` llama a `estado_guardas` (`rollback.sh` usa `recrea_contenedor --reversa` en `comun.sh:365`, que solo mira `docker top`). No afecta la seguridad ni el comportamiento del cambio.
2. **[P2 — Documentación alineada] `docs/DEPLOY.md:2513-2516`:** la consulta manual de `harvest_no_terminales` usa hoy el mismo `NOT IN`; el plan ya contempla actualizarla a `estado IN ('released', 'applying')`.
