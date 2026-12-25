# Cross review ORBIT19 PR195 — adjudicacion

Veredicto principal: **REQUEST_CHANGES**.

HEAD: 87fd9d6511c1e49b91d95b9a670e328d79472420. Base: 58576e4a26eb698df733d79ed49ffa7ad6ed6c37.
Revisiones independientes via CLI Grok y Kimi, sobre worktrees aislados del mismo SHA; sin conocer el veredicto del lead. No se modifico codigo ni produccion, no se integro el PR.

- Grok: **APPROVE**, con un P2 y un P3. Su umbral declaraba bloqueantes solo P1; el lead evalua la consecuencia de cada hallazgo.
- Kimi: **REQUEST_CHANGES**, con un P2 y dos P3.
- CI existente del SHA: [34170324515](https://github.com/gon0801/goncloud-Orbit/actions/runs/34170324515), 1571 passed, 1 skipped, 2 warnings; Ruff y pre-commit verdes. No se repitio la bateria.

## Hallazgos aceptados

### P2 — Fila retirada no contabilizada (Kimi)

app/ads/reports.py:1152-1155, _envenenar_clave_producto. Al retirar del plan el aporte valido anterior, falta contarlo en skips. El descarte de los datos incompletos funciona; los contadores de auditoria dependen del orden del reporte.

Reproduccion del lead con el modulo real y dependencias instaladas, sin stubs ni DB:

- Valida y luego invalida: 2 filas, 0 para insertar, 1 descartada; descuadre 1.
- Invalida y luego valida: 2 filas, 0 para insertar, 2 descartadas; descuadre 0.

Correccion minima: contar la fila anterior cuando se retira; no contar dos veces las filas ya absorbidas por fusion. Regresion para ambas ordenaciones, varias filas fusionadas y variantes de invalidez. Debe cumplirse rows_written + rows_skipped == filas.

### P2 — Fallo atrasado borra comparacion vigente (Grok)

app/static/js/fabrica.js:446-448. El catch limita el mensaje por version pero pone comparadorDatos=null incondicionalmente. Una respuesta vieja fallida puede borrar el payload de la consulta nueva exitosa. Al filtrar, el panel queda vacio con un estado que aun anuncia publicaciones.

Reproduccion del lead con cargarComparador extraida del JS REAL y promesas controladas, sin archivos ni red:

    {"respuestaNuevaCorrecta":true,"datosTrasFalloAntiguo":null}

Correccion minima: salir del catch si version !== versionComparador antes de tocar estado o datos. Regresion con respuesta nueva exitosa y fallo viejo posterior; comprobar tambien que el filtro conserva los datos.

### P3 — Dos debounces para la misma consulta (ambos revisores)

app/static/js/fabrica.js:122-132 y 717-724. Con preview vigente, un cambio del ACoS manual puede programar dos GET mediante temporizadores distintos; cambiar origen puede disparar una consulta inmediata y otra diferida. Unificar el debounce. Mejora menor; no se eleva a bloqueante.

## Observacion no elevada a hallazgo obligatorio

Kimi: coberturas numericamente iguales con diferente formato (1 vs 1.0000) podrian mostrarse como distintas. No hay evidencia de ese payload heterogeneo en la vista productiva; queda como observacion de baja confianza, sin condicionar este cierre.

## Alcance y pendientes

Los defectos anteriores de moneda Ads, subtotal monetario incompleto, stock null/cero y objetivo derivado se consideran corregidos en este SHA. La revision nueva detecta los dos casos anteriores adicionales; el APPROVE previo del lead queda sustituido por este REQUEST_CHANGES.

El PR195 sigue sin integrar/desplegar. Stock con carga manual y Featured Offer sin verificar siguen declarados. Tras corregir los dos P2: demostrar regresiones, CI del nuevo SHA y revision focal antes de integrar/desplegar. No se requiere otra ronda completa con ambos proveedores para validar cambios puntuales salvo hallazgos nuevos.

## Informes

- [Grok](grok.md)
- [Kimi](kimi.md)
