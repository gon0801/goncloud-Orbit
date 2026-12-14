# Revisión del plan AUTO-06 con Gemini 4 Neon (xhigh)

Plan: `docs/superpowers/plans/2026-12-14-auto-06-gracia-reactivacion.md`.
Revisor: `agy --print --model gemini-4-neon-xhigh --mode plan`, solo lectura,
contra el código de `origin/master`. Implementador del plan: Claude Opus 5.5.

## Ronda 1: CAMBIOS (3 P0/P1, todos corregidos)

1. El código anterior a AUTO-06 no es seguro con la PK compuesta (agregaría
   detecciones falsas que temporada leería como mano del dueño), y
   `comun.sh` restaura código antes que migraciones. Corregido: «Contrato de
   vuelta atrás» en el plan; el mensaje de la reversa ya no dice que el
   código viejo funciona con la PK nueva.
2. `SELECT max(detectada_en)` sin filas devuelve `(NULL)`; la guarda debía
   ser `ultima is not None`. Corregido en el plan (el código ya lo hacía).
3. Los arneses `_db_temporal` no aplicaban 0113, así que T3 pasaría en falso.
   Corregido: 0113 en `test_apply_cola.py`, `test_apply_harvest.py` y
   `test_cycle_apply.py`.

P2 de la ronda 1 atendidos: lista completa de llamadores a migrar, el test
actual de 0 a 1 detección se conserva, T4 en bases propias con la sonda
`f → t → f`, reversa sin `BEGIN`/`COMMIT`, `docs/APPLY.md` y
`docs/DATABASE.md` en el alcance del PR de código.

## Ronda 2: APROBADO, P0/P1 ninguno

Salida textual:

> VEREDICTO: APROBADO
> P0/P1: ninguno.
> 
> Las tres correcciones de la ronda 1 quedaron cerradas en [2026-12-14-auto-06-gracia-reactivacion.md] y verificadas contra el código:
> - **Contrato de vuelta atrás** ([2026-12-14-auto-06-gracia-reactivacion.md]): reconoce que el código anterior no es seguro sobre la PK compuesta, fija `restrict_violation` en la reversa si hay `count(*) > 1` sin borrar historia, y exige la consulta previa antes de `rollback.sh` (ir hacia adelante si ya hay 2+ detecciones).
> - **Guarda de `max()` sin filas** ([2026-12-14-auto-06-gracia-reactivacion.md]): especifica `ultima is not None` en `_gracia_activa`, evitando `TypeError` cuando `reactivacion_manual` está vacía.
> - **Llamadores y arneses con 0113** ([2026-12-14-auto-06-gracia-reactivacion.md], [L217-L220]): cubre todos los usos reales en el repo (`apply_cola._revalida_pause` y re-exportaciones, `test_pause_economica.py`, `test_temporada01_d.py`, `test_temporada01_f.py`) y aplica 0113 en los `_db_temporal` de `test_apply_cola.py`, `test_apply_harvest.py` y `test_cycle_apply.py` (mientras `db_desde_template` la toma automáticamente).
> 
> Verificación de los puntos clave: (a) la PK `(ad_entity_id, detectada_en)` + `da.confirmed_at > COALESCE(max(detectada_en), '-infinity')` en el mismo reloj `now()` de PostgreSQL termina la gracia a los 7 días y habilita una segunda reactivación; (b) la cláusula `NOT EXISTS` de temporada en `_SQL_PAUSE_PROPIO` se conserva intacta y sigue validada en [test_temporada01_f.py]; (c) ningún lector (`sql_pausas_de_baja` en [temporada_io.py], [lecturas_historia.py], [recuperacion.py], [temporada_hoja.py], [caso.py]) asume una sola fila por entidad; (d) la matriz de fallos coincide con [apply_cola.py], [apply_harvest_reconciliacion.py], [desplegar.sh] y [comun.sh]; (e) S17 ([0079_auto03_vista_impulso.sql], [productos_io.py], [test_apply_producto.py]) efectivamente no comparte el defecto; (f) T1–T4 ejercitan las funciones reales de entrada y prueban el comportamiento, y los cambios en [ORDEN-IMPLEMENTACION.md], [ROADMAP.md] y [manifest.json] son coherentes.
> 
> P2:
> - En el contrato de vuelta atrás ([2026-12-14-auto-06-gracia-reactivacion.md]), conviene notar que si se llegara a correr `rollback.sh` con `count(*) > 1`, el estado `rollback_incompleto` impide correr `desplegar.sh` ([desplegar.sh]) hasta destrabar `ultimo.env` según [DEPLOY.md], lo cual refuerza correr primero la consulta previa.
> - En T4 ([2026-12-14-auto-06-gracia-reactivacion.md]), ejecutar la sonda con `SET ROLE app_read` (el rol real de [comun.sh]) y el `INSERT` múltiple con `SET ROLE app_decide` daría cobertura directa de privilegios tras 0113.
> - Listar explícitamente en el plan la actualización documental de [APPLY.md] §3.3 y [DATABASE.md] (que el PR de código ya incluye).
> - Añadir un caso de lectura en temporada con 2 filas en `reactivacion_manual` para la misma entidad dejaría comprobado explícitamente lo que hoy se deduce por inspección de SQL.

P2 de la ronda 2: el aviso sobre `rollback_incompleto` se agregó al plan; la
sonda bajo `app_read` y el `INSERT` bajo `app_decide` se cubren en T4 del PR
de código; la prueba de lectura de temporada con dos filas queda como
seguimiento (los lectores ya tratan cada fila como evento).

## ai-review (DeepSeek) en este PR

F1 (max sin filas) y F2 (llamadores) coinciden con la ronda 1 de Neon y están
corregidos. F3: `plans/manifest.json`, `plans/bids-01.md` y una nota en el
acta de P07 ahora dicen 189. F4: los documentos del PR de código quedaron en
el plan.

F5 (ronda 2 de ai-review, Medium): `comun.sh` revierte código antes que
migraciones, así que una reversa de 0113 que se niega deja el código viejo
sobre la PK compuesta. Se clasifica P2: exige desplegar AUTO-06, que una
entidad acumule dos detecciones (siete días o más) y correr `rollback.sh` de
ese mismo SHA contra el contrato del plan, antes de otro despliegue. La base
ya tiene el mismo orden con 0111. Seguimiento: issue #903.
