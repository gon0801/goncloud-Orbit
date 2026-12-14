# Síntesis de AUTO-05

## Decisión

Se eligió el candidato 2 como base. El juez le dio 25/30, frente a 23/30 del candidato 1 y 17/30 del candidato 3. El diseño final está en `docs/superpowers/specs/2026-12-13-auto-05-presupuestos-design.md`.

Los candidatos y el juez heredaron el modelo actual. El entorno no tiene un pool de modelos para subagentes, así que no hubo comparación entre proveedores. El juez ejecutó los tres prototipos y variantes dirigidas, no solo las descripciones. Su veredicto está en `REVISION.md`.

## Piezas incorporadas

- Del candidato 2: transferencias en centavos, autorización explícita del total, comparación ingenua real y alto ante 401/403.
- Del candidato 1: tipo `Dinero`, evidencia deficiente por campaña y bloqueo de lotes abiertos.
- Del candidato 3: presupuesto de apertura del día para pacing.
- Del juez: bloqueo de todo lote no terminal y rechazo de planes `shadow` al aplicar en `live`.
- De la revisión del código: `decision(kind='budget')` e `apply_attempt` para el motor, sin credenciales administrativas nuevas.

La primera versión mueve un solo par por grupo y evidencia. El estado del lote se deriva de decisiones e intentos. La evidencia se consume en el primer intento. La donante inicial se elige por subutilización sostenida, no solo por mal ACoS.

## Alternativas rechazadas

- Reparto proporcional y múltiples pares antes de medir su necesidad.
- Un trabajador automático con privilegios `app_admin`.
- Reutilizar un plan `shadow` al pasar a `live`.
- Abrir otro lote mientras el anterior sigue abierto, aunque cambie la evidencia.
- Pacing `live` sin una fuente real de gasto intradía y sin resolver dayparting.
- Elegir donantes solo por mal ACoS sin comparar la regla en `shadow`.

## Evidencia ejecutada

El comando `python3 docs/evidencia/auto-05/prototipo/prototype.py` terminó con estos resultados:

- MXN conserva 300.08 y USD conserva 30.02, con cuatro intentos en total.
- Una invalidación posterior al donante deja un intento y bloquea otro lote con evidencia igual o nueva.
- Un plan `shadow` es rechazado en `live`. Un plan nuevo `live` sí se aplica.
- El timeout de la receptora se reconcilia sin otro intento. El timeout del donante se reconcilia y reanuda con un intento adicional.
- La reversa parcial restaura 300.08 MXN y cierra el lote original.
- La reversa completa reduce primero a la receptora y luego restaura al donante.
- HTTP 401 y 403 bloquean el replay.
- El pacing reduce 100.00 a 80.00 MXN solo con gasto fresco y no aumenta al repetir la misma base.
- El cambio de total llega a 305.08 MXN con autorización vigente y rechaza una vencida.

La variante `python3 docs/evidencia/auto-05/prototipo/prototype.py --scenario dos_dias --policy naive` ejecuta dos lotes y cuatro intentos. Termina con 179.03 MXN en la donante y 121.05 MXN en la receptora. La política propuesta se detiene en dos intentos porque la evidencia ya fue consumida.

La salida está en `observed.txt`. Las ejecuciones repetidas con Python 3.12 no produjeron diferencias. `uv run --frozen --python 3.12 ruff check docs/evidencia/auto-05/prototipo/prototype.py` terminó sin errores. `pre-commit run --files` sobre los cuatro entregables pasó las revisiones de secretos y conflictos.

## Alcance de la prueba

El prototipo es desechable. Prueba reglas deterministas y estados observables en memoria. No prueba PostgreSQL, Amazon, concurrencia real, permisos, rentabilidad ni umbrales productivos. No se modificó `app/`, `migrations/`, `tests/` ni la configuración del sistema.
