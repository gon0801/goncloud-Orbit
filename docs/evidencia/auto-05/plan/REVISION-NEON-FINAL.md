# Revisión final acotada — AUTO05-00

**VEREDICTO: APROBADO PARA AUTO05-00**

Se comprobó exclusivamente el hallazgo residual P1 de [REVISION-NEON-CIERRE.md](file:///Users/dn/dev/goncloud-Orbit/docs/evidencia/auto-05/plan/REVISION-NEON-CIERRE.md) sobre [2026-12-13-auto-05-presupuestos.md](file:///Users/dn/dev/goncloud-Orbit/docs/superpowers/plans/2026-12-13-auto-05-presupuestos.md), contrastando las interfaces actuales en [cycle.py](file:///Users/dn/dev/goncloud-Orbit/app/cycle.py) y [cycle_apply.py](file:///Users/dn/dev/goncloud-Orbit/app/cycle_apply.py). Ambos puntos del residual están resueltos de forma coherente y no se introdujeron contradicciones con los cuatro hallazgos cerrados previamente ni nuevos P0/P1. No se modificó ningún archivo del repositorio.

---

## Comprobación del residual (hallazgo 3)

| Punto | Estado | Evidencia verificada en el plan |
|---|---|---|
| **(a) Sonda `live` tras `shadow` con `presupuesto-ciclo` (no `presupuesto-recupera`), `metricas_listas.guarda` y sin reabrir bids** | **RESUELTO** | `AUTO05-03` separa `presupuesto-ciclo` (`atender_plataforma(..., forzar=False, solo_presupuestos=True)`, conserva `metricas_listas.guarda`, permite origen presupuestario nuevo tras ciclo cerrado y nunca abre decisiones de bids) de `presupuesto-recupera` (`atender_plataforma(..., forzar=True, solo_presupuestos=True)`, omite `metricas_listas.guarda`, nunca abre origen nuevo ni bids y devuelve `sin_trabajo` sin trabajo pendiente) ([líneas 215, 297, 299](file:///Users/dn/dev/goncloud-Orbit/docs/superpowers/plans/2026-12-13-auto-05-presupuestos.md#L215-L299)). `AUTO05-05` Step 3 ([línea 504](file:///Users/dn/dev/goncloud-Orbit/docs/superpowers/plans/2026-12-13-auto-05-presupuestos.md#L504)) y el runbook del piloto Step 5.2–5.5 ([líneas 529-546](file:///Users/dn/dev/goncloud-Orbit/docs/superpowers/plans/2026-12-13-auto-05-presupuestos.md#L529-L546)) ejecutan la corrida `shadow` y la sonda `live` con `presupuesto-ciclo`, prohíben explícitamente `presupuesto-recupera` para la sonda y reservan `presupuesto-recupera` para la reversa autorizada en Step 5.5. Cubierto en pruebas de `AUTO05-03` y `AUTO05-05` ([líneas 321-335, 478-485](file:///Users/dn/dev/goncloud-Orbit/docs/superpowers/plans/2026-12-13-auto-05-presupuestos.md#L321-L335)). |
| **(b) `cliente_presupuesto` para lotes `live` nuevos o `cambio_total` con `ads_optimizer_mode` en `off/shadow` y sin trabajo previo** | **RESUELTO** | `AUTO05-03` Step 3 establece que antes de devolver `skipped` por bids `off`, `_corre_fases` consulta lotes abiertos, reversas autorizadas, autorizaciones `cambio_total` pendientes y grupos presupuestarios activos en `shadow/live`, omitiendo `_fase_lecturas` de bids/cortes cuando `modo.modo == "off"` ([línea 289](file:///Users/dn/dev/goncloud-Orbit/docs/superpowers/plans/2026-12-13-auto-05-presupuestos.md#L289)). `cycle_presupuesto.py` construye y conserva `cliente_presupuesto` separado del `aplicador` de bids cuando hay lotes abiertos, reversa autorizada, `cambio_total` pendiente o algún grupo en modo efectivo `live` aunque `ads_optimizer_mode` sea `off` o `shadow`; si no existía trabajo previo y la corrida crea un lote `live` nuevo o un `cambio_total`, `_fase_apply` recibe ese cliente bajo demanda sin quedar `None` y gobierna la aplicación únicamente por `ads_presupuesto_*` ([líneas 291, 504](file:///Users/dn/dev/goncloud-Orbit/docs/superpowers/plans/2026-12-13-auto-05-presupuestos.md#L291-L291)). Cubierto en `test_cliente_presupuesto_existe_para_lote_nuevo_live_con_bids_apagado` y `test_presupuesto_ciclo_y_cliente_nuevo_live_no_quedan_sin_trabajo` ([líneas 327-330, 482-485](file:///Users/dn/dev/goncloud-Orbit/docs/superpowers/plans/2026-12-13-auto-05-presupuestos.md#L327-L330)). |

---

## Verificación de no regresión sobre hallazgos 1, 2, 4 y 5

- **Hallazgo 1 (`FOR UPDATE` y enlace de reversa):** intacto ([líneas 237, 244, 261-265, 506](file:///Users/dn/dev/goncloud-Orbit/docs/superpowers/plans/2026-12-13-auto-05-presupuestos.md#L237-L265)).
- **Hallazgo 2 (unicidad `budget` por lote):** intacto ([líneas 224, 253, 267](file:///Users/dn/dev/goncloud-Orbit/docs/superpowers/plans/2026-12-13-auto-05-presupuestos.md#L224-L267)).
- **Hallazgo 4 (`GRANT` de `ads_campana_config_observation`):** intacto ([líneas 28, 232-233, 267](file:///Users/dn/dev/goncloud-Orbit/docs/superpowers/plans/2026-12-13-auto-05-presupuestos.md#L232-L267)).
- **Hallazgo 5 (invocador y precedencia de `cambio_total`):** intacto y reforzado por la disponibilidad de `cliente_presupuesto` para `cambio_total` nuevo con bids `off/shadow` ([líneas 291, 293, 446-448, 500, 504](file:///Users/dn/dev/goncloud-Orbit/docs/superpowers/plans/2026-12-13-auto-05-presupuestos.md#L500-L504)).

---

## Notas P2 no bloqueantes para implementación (`AUTO05-03` / `AUTO05-05`)

1. **Semántica de `solo_presupuestos` y sello `decision_committed_at` en `AUTO05-03`:** al integrar `solo_presupuestos=True` en [cycle.py](file:///Users/dn/dev/goncloud-Orbit/app/cycle.py#L1086-L1122) y `cycle_presupuesto.py`, (i) ramificar explícitamente `solo_presupuestos=True` sin heredar `plan_del_dia=not forzar` de bids (pues en `solo_presupuestos=True`, `forzar=False` abre origen presupuestario tras ciclo cerrado y `forzar=True` es solo recuperación sin origen nuevo), y (ii) evitar que un envelope `solo_presupuestos=True` selle `decision_committed_at` en `_SQL_ORIGEN_HOY` ([cycle.py](file:///Users/dn/dev/goncloud-Orbit/app/cycle.py#L172-L185)) o excluirlo de esa consulta, para que ejecutar `presupuesto-ciclo` antes del horario diario de bids no suprima las pujas del día.
2. **Detalles editoriales menores:** `app/cycle.py` aparece en el `Mapa de archivos` ([línea 54](file:///Users/dn/dev/goncloud-Orbit/docs/superpowers/plans/2026-12-13-auto-05-presupuestos.md#L54)) y en la interfaz/Step 3 de `AUTO05-03`, aunque faltó listarlo en la viñeta `Files:` de `AUTO05-03` ([líneas 198-211](file:///Users/dn/dev/goncloud-Orbit/docs/superpowers/plans/2026-12-13-auto-05-presupuestos.md#L198-L211)). En el piloto, Step 5.3 ([línea 542](file:///Users/dn/dev/goncloud-Orbit/docs/superpowers/plans/2026-12-13-auto-05-presupuestos.md#L542)) ya ejecuta `presupuesto-ciclo` en `live`, por lo que Step 5.4 ([línea 545](file:///Users/dn/dev/goncloud-Orbit/docs/superpowers/plans/2026-12-13-auto-05-presupuestos.md#L545)) verifica esa misma sonda (una segunda invocación es igualmente segura por evidencia consumida).

---

## Cierre

**VEREDICTO: APROBADO PARA AUTO05-00** — El hallazgo residual P1 queda cerrado; no hay bloqueantes P0/P1 abiertos y el plan queda listo para autorizar `AUTO05-01` y `AUTO05-02`.
