# Sintesis de ADS MOTOR FIXES 01

## Base y eleccion

Se eligio **Fable** como base por su tratamiento de replay, reversas y `decision.data_observed_at NOT NULL`. El juez le dio 28/30, frente a 27/30 para GPT y 20/30 para Grok. La lectura principal coincidio con esa eleccion.

Todos los candidatos convergieron en la forma A: costuras locales versionadas, reserva TX2 y estructura posterior por fases. Se rechazo la forma B (`PlanCiclo` inmutable) porque obligaba a rehacer orquestacion, replay y transacciones antes del primer fix.

Los tres slugs de modelos configurados fueron rechazados por el entorno. Los tres candidatos y el juez usaron el modelo disponible; la comprobacion de diversidad de proveedor quedo como **no ejecutada**. No hubo candidatos abandonados ni documentos faltantes.

## Grafts incorporados

- **De GPT:** separar soporte puro/codec v2 de la activacion/cableado; reevaluar todas las pausas `released` bajo v2 para que una espera no congele pujas ni deje una pausa vieja aplicandose.
- **De Grok:** migrar llamadores privados sin mantener dos firmas paralelas y afirmar que el calendario contiene exactamente una baja en `hoy.month - 1`.
- **Del juez:** reversas que conservan la rama 2 y el codec v2; un bid sin sello aborta TX3 en vez de tomar un fallback global o relajar `NOT NULL`.

## Revision final

La revision del paquete sintetizado encontro un P1: con un episodio vencido y fuente desconocida, v1 devolvia `proteccion_consumida` y pausaba, reintroduciendo un timeout incompatible con 5B.

Se corrigio el diseno: v2 queda indeterminada tambien con episodio vencido y sin ancla reciente, conserva ancla/vencimiento originales y no abre otro episodio. Se agrego la regresion al plan y al prototipo. El revisor confirmo el cierre con **PASS** y no dejo otro P0/P1.

## Verificacion del artefacto final

Comando ejecutado sobre el archivo entregado:

```bash
.venv/bin/ruff check docs/evidencia/ads-motor-fixes-01/prototipo/prototype.py
.venv/bin/ruff format --check docs/evidencia/ads-motor-fixes-01/prototipo/prototype.py
diff -u docs/evidencia/ads-motor-fixes-01/prototipo/observed.txt <(
  PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:tests .venv/bin/python \
    docs/evidencia/ads-motor-fixes-01/prototipo/prototype.py
)
```

Resultado: Ruff verde, formato verde y `diff` vacio. `observed.txt` coincide exactamente con una ejecucion nueva. `git diff --check` tambien paso.

El prototipo demuestra:

- R16 actual permite -25 %; la propuesta rev2 devuelve `dato_faltante` y rev1 conserva el resultado.
- Dos formas del mismo texto producen una sola reserva por destino; otro destino si cosecha.
- El sello global se reemplaza por sellos propios por hoja.
- v1 pausa con fuente desconocida; v2 no pausa; cero medido si pausa; ancla conocida espera; episodio vencido con fuente desconocida tampoco pausa; pausa economica conserva precedencia.
- Los doce meses del calendario quedan cubiertos.

No se modifico `app/`, `migrations/` ni `tests/`; no hubo red, Amazon, base productiva, activacion, despliegue ni encargo lanzado.
