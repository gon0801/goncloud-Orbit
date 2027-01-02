The following 1 unresolved review comment(s) are on PR #1009 "docs(precios): plan fase 0 de arreglos para pasar la auditoria" (docs/precios-arreglos-plan → master) as of just now. You should not need to re-fetch this data unless you need additional context. Newest comment posted at 2027-01-02T09:16:58Z.

1. docs/superpowers/plans/2027-01-02-precios-arreglos-plan.md:256 (@gon0801):
[P1] El CSV exige una decisión de hoy, pero _decidir_pendientes (corrida.py:346-353) excluye toda publicación ya decidida hoy incluso si cambia el goal_id. En la copia del mismo día y en el repaso de producción no se evaluará ninguna meta nueva. Preparad en copia un día sin decisiones previas con insumos equivalentes y exigid en producción decisiones nuevas vinculadas a cada goal_id sembrado antes de validar en_tolerancia.
   https://github.com/gon0801/goncloud-Orbit/pull/1009#discussion_r5121662713
   Thread ID: PRRT_kwDOUANqbs7LTn4w

Address each comment and push fixes. Use the thread ID to resolve each thread directly after pushing when available. You should not need to re-fetch review data unless you need additional context beyond what is provided here.
PR: https://github.com/gon0801/goncloud-Orbit/pull/1009

---

The following 1 unresolved review comment(s) are on PR #1009 "docs(precios): plan fase 0 de arreglos para pasar la auditoria" (docs/precios-arreglos-plan → master) as of just now. You should not need to re-fetch this data unless you need additional context. Newest comment posted at 2027-01-02T09:16:58Z.

1. docs/superpowers/plans/2027-01-02-precios-arreglos-plan.md:142 (@gon0801):
[P1] B.5 conserva el filtro por precio_retencion de compuerta_io.py:54-60. En el caso de la línea 146 el día del salto tiene m_actual y está dentro de los 30 días, pero sin movimientos no hay retenciones por decisión. Al día siguiente se usa ese coste como base y se abre la compuerta. Excluid también los días con medición con causa sin liberar por plataforma, fecha y canal, consultando precio_compuerta_medicion y precio_compuerta_liberacion.
   https://github.com/gon0801/goncloud-Orbit/pull/1009#discussion_r5121662705
   Thread ID: PRRT_kwDOUANqbs7LTn4p

Address each comment and push fixes. Use the thread ID to resolve each thread directly after pushing when available. You should not need to re-fetch review data unless you need additional context beyond what is provided here.
PR: https://github.com/gon0801/goncloud-Orbit/pull/1009

---

The following 1 unresolved review comment(s) are on PR #1009 "docs(precios): plan fase 0 de arreglos para pasar la auditoria" (docs/precios-arreglos-plan → master) as of just now. You should not need to re-fetch this data unless you need additional context. Newest comment posted at 2027-01-02T09:16:58Z.

1. docs/superpowers/plans/2027-01-02-precios-arreglos-plan.md:187 (@gon0801):
[P1] El primer 403 corta sin crear retenciones según B.4. Si el repaso recibe otro 403 en la siguiente publicación, no hay retención previa para deduplicar el aviso. A la inversa, si el corte normal dejó retenciones pero Telegram falló, esas filas impiden reintentar. Usad un sello de envío exitoso por plataforma y día para ambos cortes y probad los dos escenarios.
   https://github.com/gon0801/goncloud-Orbit/pull/1009#discussion_r5121662708
   Thread ID: PRRT_kwDOUANqbs7LTn4s

Address each comment and push fixes. Use the thread ID to resolve each thread directly after pushing when available. You should not need to re-fetch review data unless you need additional context beyond what is provided here.
PR: https://github.com/gon0801/goncloud-Orbit/pull/1009

---

The following 1 unresolved review comment(s) are on PR #1009 "docs(precios): plan fase 0 de arreglos para pasar la auditoria" (docs/precios-arreglos-plan → master) as of just now. You should not need to re-fetch this data unless you need additional context. Newest comment posted at 2027-01-02T09:16:58Z.

1. docs/superpowers/plans/2027-01-02-precios-arreglos-plan.md:195 (@gon0801):
[P1] En cambios.py:455-471 y test_revertir_flujo_enviado, la reversa de una subida de 100 a 110 guarda antes=110 y después=100. Si muere antes del PATCH, ver 110 confirmaría falsamente la reversa y ver 100 marcaría error tras aplicarla. Comparad el vivo con precio_despues de la fila de reversa para confirmar y con precio_antes para detectar que no se aplicó. Ajustad también la prueba de la línea 200.
   https://github.com/gon0801/goncloud-Orbit/pull/1009#discussion_r5121662709
   Thread ID: PRRT_kwDOUANqbs7LTn4t

Address each comment and push fixes. Use the thread ID to resolve each thread directly after pushing when available. You should not need to re-fetch review data unless you need additional context beyond what is provided here.
PR: https://github.com/gon0801/goncloud-Orbit/pull/1009

---

The following 1 unresolved review comment(s) are on PR #1009 "docs(precios): plan fase 0 de arreglos para pasar la auditoria" (docs/precios-arreglos-plan → master) as of just now. You should not need to re-fetch this data unless you need additional context. Newest comment posted at 2027-01-02T09:16:58Z.

1. docs/superpowers/plans/2027-01-02-precios-arreglos-plan.md:258 (@gon0801):
[P1] La foto de la línea 252 no sirve directamente como CSV de regreso. _filas_csv (tools/precio_goal.py:137-140) exige goal_pct y fraccion_desde_porcentaje rechaza la fracción almacenada, por ejemplo 0.3000. Generad y probad antes de la mutación los CSV de retorno por modo para las filas afectadas, con cabecera listing_id,platform,goal_pct y el margen multiplicado por 100 con dos decimales (30.00).
   https://github.com/gon0801/goncloud-Orbit/pull/1009#discussion_r5121662716
   Thread ID: PRRT_kwDOUANqbs7LTn4z

Address each comment and push fixes. Use the thread ID to resolve each thread directly after pushing when available. You should not need to re-fetch review data unless you need additional context beyond what is provided here.
PR: https://github.com/gon0801/goncloud-Orbit/pull/1009