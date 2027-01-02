# Ventas, costos y ganancias: arreglos de cierre (puntos 12, 1, 2, 3, 4 y 6)

Base: `master` `d6bc48e3`, ya en producción. David autorizó el encargo completo el 2027-01-01.
Este plan cubre solo los puntos con riesgo. Los textos de pantalla (5, 7, 8, 9, 10) y la limpieza (11) no llevan plan.

## Meta

EE. UU. conserva su margen y su meta en temporada baja. La evaluación de Fábrica, el catálogo y el motor enseñan el mismo margen. La ingesta nocturna no se detiene por reemplazos normales y liga las ventas cuyo producto ya se conoce. El retiro manual y las pantallas dicen la verdad sobre la edad de sus datos.

**No cambia:** la cuenta ni el valor de hoy del margen y la meta de plataforma, márgenes por producto y familia, fracciones, topes, modos, temporada ni `precio_modo_global`. Cero escrituras a plataformas o contabilidad.

## Lo que se comprobó (producción, solo lectura, 2027-01-02 UTC)

| Punto | Hecho |
|---|---|
| 12 | `amazon_us` tiene 64 días con venta el 2-ene, 59 el 11-ene y, sin contar ventas de enero, 40 el 7-feb y 37 el 13-feb. En todas esas fechas su margen queda entre 63.4 y 65.0 %, con cobertura de 100 %. `amazon_mx` no baja de 61 y `meli` de 52. |
| 1 | Los 12 productos con margen vigente (7 MX, 3 US, 2 MeLi) muestran otro número en `/evaluacion`. `v_economia_producto` solo la lee `app/economia_observada.py`. |
| 2 | De 670 ausencias históricas, 657 son cargos provisionales: 536 `fee_estimate` y 121 etiquetas `LabmanLabelPurchase`. 644 tienen su definitiva. Contabilidad borra exactamente esas dos parejas (`sync_amazon_fee_estimates.py`, `_reconcile`; `sync_amazon_shipping_labels.py`, `cleanup_orphan_label_adjustments`). |
| 3 | Desde junio, el mayor hueco entre altas de Amazon sin publicidad fue de 28.5 horas. El límite actual de 2 días no da falsos avisos. |
| 4 | Simulación con la copia viva: la siguiente ingesta ligaría 11 ventas (8 MX, 2 US, 1 MeLi), todas con la misma cantidad y el mismo producto que su publicación. Siguen sin mapeo 169 + 3 MX, 61 US y 532 MeLi. |
| 4 | La ventana de margen por producto y familia empieza el 2026-02-20, así que 7 de esas ventas sí caen dentro de ella. Ningún producto afectado tiene margen vigente ni familia: los márgenes publicados no cambian. |
| 6 | Los ciclos MX 216, 253 y 254 están `done`, sin `resume_of` y sin bloque `target`. |

## Diseño

### 12. El mínimo de días con venta, una sola vez (va primero)
Hoy el mínimo de plataforma vive en tres lugares: dos veces en `v_target_margen_plataforma` (0118) y en `goals.MARGEN_DIAS_MIN = 60`. Producto y familia piden 30.

**Regla elegida: 30 días con venta**, igual que producto y familia. Se midió con todas las ventanas desde mayo, comparando el margen de los últimos N días con venta contra el de la ventana completa de 90 días:

| Mínimo | EE. UU., error p95 / máx. | México, p95 / máx. | Pedidos en el peor caso, EE. UU. |
|---|---|---|---|
| 60 | 2.7 / 3.1 puntos | 1.6 / 2.2 | 104 |
| 45 | 4.3 / 5.0 | 2.6 / 2.8 | 76 |
| **30** | **5.3 / 9.0** | **3.4 / 4.4** | **43** |
| 20 | 7.0 / 10.6 | 5.8 / 6.6 | 24 |
| 10 | 9.1 / 15.5 | 7.9 / 10.8 | 11 |

Con fracción 0.60, un error de 5.3 puntos de margen mueve la meta unos 3 puntos. Abstenerse la llevaría de 38 a 20 y apagaría el recorte por pérdida. Por debajo de 30 el salto diario p95 casi se duplica (2.4 a 4.2 puntos), así que no se baja más. Alcanza: el peor caso al 15-feb, sin una sola venta en enero, son 37 días y 59 pedidos; en enero de 2026 hubo 29 días con venta.

**Un solo lugar:** la vista de plataforma solo mide, como ya dice su contrato. La migración `0121` le quita las dos guardas de días y publica siempre `dias_con_venta`. Decide `goals.motivo_dato_invalido`, por donde ya pasan todos sus lectores en `app/` (`cycle_target` y `dashboard_temporada`). `MARGEN_DIAS_MIN = 30` queda como constante única: se borran `MARGEN_DIAS_MIN_FAMILIA`, el parámetro `dias_min` y `fabrica_plan.MARGEN_DIAS_MIN_PRODUCTO`, que solo lee una prueba. Las vistas de producto y familia conservan su 30 porque Fábrica las lee directo; una prueba de comportamiento exige que publiquen con `MARGEN_DIAS_MIN` días y callen con uno menos.

Las demás guardas (moneda, cargos sin tipo, cobertura de 95 %, libro rancio) no se tocan. Es la única regla del motor que cambia.

### 1. Una sola cuenta en la evaluación
Migración `0121`, parte A: `CREATE OR REPLACE VIEW v_economia_producto` con las mismas columnas, tipos y permisos, leyendo lo vigente de `v_margen_producto` y `v_margen_producto_cuenta`:

| Columna publicada | Sale de |
|---|---|
| `venta_cubierta` | `c.venta_cubierta_vigente` |
| `cargos_con_orden`, `cogs`, `cobertura` | sus columnas `_vigente` |
| `margen_neto_pct` | `m.margen_vigente_pct` |
| `integridad_ok` | `c.margen_vigente_sin_dias IS NOT NULL` |
| `muestra_*` | misma regla de 1 a 29 días, con `c.margen_vigente_sin_dias` |

El nombre `margen_neto_pct` se conserva: es el que ya usan catálogo, plan y motor para el margen vigente, y la sonda de la 0086 exige que la vista exista. Motivos y orden leen `economia.margen_neto_pct`, así que quedan corregidos sin tocarlos. Se borra `economia_observada.por_producto`, sin lectores.

**Cálculo histórico: se queda.** `v_margen_producto.margen_neto_pct`, el de familia y el de plataforma tienen lectores: `MedicionMargen.margen_historico_pct`, que el motor guarda en `notes` para auditar. Solo queda sin lector la columna `integridad_ok` de `v_margen_producto_cuenta`; quitarla obliga a recrear cuatro vistas, más líneas de las que resta. Se anota en #1004.

### 2. El tope cuenta solo lo que nadie reemplazó
En `_ausencias` (función pura) se separan dos preguntas: qué eventos se marcan ausentes (igual que hoy) y cuáles consumen el tope. No consume el tope un cargo provisional ausente cuya definitiva **viene en la copia de esta corrida**, mismo `platform`, `order_id`, `kind` y `fee_type`. Tabla cerrada de dos parejas:

| Provisional (llave) | Definitiva exigida |
|---|---|
| segunda parte `fee_estimate` | otra llave que no sea `fee_estimate` ni etiqueta provisional |
| último tramo `LabmanLabelPurchase` o `LabmanLabelChargeBack` | segunda parte `shipping_label` |

`EventoLibro` gana `fee_type`. El número 50, el 1 % y `ausencias_hasta` no cambian. Las guardas de copia vacía y de plataforma sin filas se evalúan igual y antes.

### 3. Edad real del dato en el retiro
`planea_retiro` lee `ledger_fresco_at` de `v_margen_fresco_plataforma` para su plataforma, en lugar de la hora de la corrida. Mismo límite `DIAS_LIBRO_AL_DIA = 2` y mismo día local. `ultimo_libro` y su SQL se borran. `ventas_al_dia_hasta` pasa a ser esa fecha, que el texto de la pantalla ya usa bien.

### 4. Ligar la venta cuando aparece su producto
- **Mapeo:** el `product_id` que `plan_eventos` resuelve hoy (ASIN en Amazon, SKU en MeLi). Nada nuevo que adivine: la venta de MeLi con publicación pero sin SKU mapeado sigue contada.
- **Regla:** sin producto → producto, en las tres plataformas. Producto → otro producto, solo Amazon, como hoy. Nunca producto → sin producto.
- **Ingesta:** `_SQL_REATRIBUIR` pasa a `product_id IS DISTINCT FROM`, con la condición de Amazon solo cuando ya había producto, y **exige `quantity > 0` en la fila destino**: `ledger_venta_con_cantidad` (0001) obliga a que una venta con producto tenga cantidad, y una venta guardada sin cantidad no se liga aunque la copia nueva la traiga con cantidad y ASIN mapeado. Esas quedan sin producto, se cuentan como hueco y el resto de la corrida se ingiere igual. Lo ya correcto no se reescribe.
- **Migración `0121`, parte B:** `ledger_solo_reatribuye` admite `OLD.product_id IS NULL` en una venta de cualquier plataforma. Todo lo demás sigue inmutable, comparado por `to_jsonb`. El CHECK `ledger_reatribucion_un_cambio` gana un tercer caso: `product_antes` nulo, `product_despues` no nulo y las publicaciones nulas. De paso la función queda como su hermana de la 0120: `TG_RELID` atado a `ledger_event` y `REVOKE ALL ... FROM PUBLIC` (pendiente de #1004).
- **Conteo:** las que siguen sin mapeo quedan en los contadores que la corrida ya imprime.

### 6. La meta que usó el motor
`target_margen_del_ciclo` lee el último ciclo **que guardó un bloque `target`** y devuelve su `target_aplicado`, sin mirar la procedencia. Cuenta un ciclo `done` o con `decision_committed_at`, la misma regla del ancla del motor, y no una reanudación.

**Matiz que corrige el encargo:** si ese bloque trae `target_aplicado` nulo (por ejemplo, fracción apagada), el motor usó la meta de Ajustes. Las pantallas deben hacer lo mismo y no buscar hacia atrás una meta que ya no se usa. Por eso el filtro es «tiene bloque», no «tiene meta».

La función devuelve también la fecha del ciclo, que usa el punto 7. Resumen, Dinero, Ajustes y Temporadas leen de ahí. MeLi no tiene ciclos y sigue en «Sin meta».

## Matriz de fallos

| Frontera | 1. Nivel de medida | 2. Fallo o respuesta incompleta | 3. Pieza vecina apagada | 4. Cambio de modo, cierre de día o corte | 5. Prueba |
|---|---|---|---|---|---|
| **P12** vista de plataforma → motor | Plataforma y ventana de 90 días: es el grano de la meta | Cobertura menor de 95 %, moneda mezclada o cargo sin tipo: margen nulo y el motor se abstiene, como hoy | Libro rancio: se abstiene, como hoy | Menos de 30 días: `ventana_corta` y converge a Ajustes a 0.5 por ciclo. Vista nueva con código viejo: sigue exigiendo 60. Vista vieja con código nuevo: margen nulo y se abstiene. Ninguna mezcla inventa una meta | `_resuelve_target_ciclo` contra PostgreSQL con 59, 30 y 29 días con venta, y con cobertura de 94 %; las fechas futuras, sobre una copia real |
| **P1** vista → `/evaluacion` | Producto y plataforma: es el grano del motor y del catálogo | Error de base: 500 como hoy, sin número inventado. Producto sin costo vigente: margen nulo y «Margen sin medir.» | Libro congelado: mismo valor que el catálogo y su `ledger_fresco_at` | Es lectura; `REPLACE VIEW` es atómico y el código viejo funciona con la vista nueva | `GET /evaluacion` con el costo cambiado: margen, cobertura, muestra, motivos y orden iguales a `/catalogo`, en las tres plataformas |
| **P2** copia → tope | Plataforma y corrida, como hoy; el reemplazo se decide por pedido, tipo y categoría | Copia vacía, plataforma sin filas o recortada: la definitiva tampoco viene, así que consume el tope y se rechaza entera | Contabilidad borra sin definitiva: consume el tope | Todo en una transacción; un corte no deja marcas y la siguiente corrida decide igual | `sync_ledger`: 60 reemplazos con definitiva pasan; los mismos 60 sin definitiva, 60 ventas o 60 cargos reales ausentes se rechazan; también copia vacía y plataforma en cero |
| **P3** frescura → retiro | Plataforma, por grupo contable: Amazon MX y US comparten fuente | Sin fila o sin fecha: no está al día y no se retira nada | La ingesta corre y contabilidad está parada: la edad crece y el retiro se niega | Día local de la plataforma, como hoy. La confirmación vuelve a planear | Endpoint de la previa del retiro: corrida de hoy con dato de hace 5 días se niega y dice la fecha del dato; dato de ayer pasa |
| **P4** mapeo → libro | Evento: cada venta se liga sola | Sin ASIN, sin SKU, sin mapeo o sin cantidad: no se toca y queda contada | Mapa vacío: no cambia nada y nunca borra un producto | `UPDATE` y auditoría en la transacción de la ingesta. La segunda corrida no escribe. Código nuevo con base vieja: el candado rechaza y la corrida se revierte entera; por eso la migración va antes que el código, y al revertir, el código antes que la base | `sync_ledger` con rol `app_ingest`: primera corrida sin mapeo, se crea, segunda liga con una fila de auditoría, tercera no escribe; una venta guardada sin cantidad que llega con cantidad y ASIN mapeado queda sin producto, se cuenta el hueco y el resto se ingiere en las dos corridas; las demás columnas idénticas; `UPDATE` de monto, a nulo, en un cargo y de producto a producto en MeLi fallan |
| **P6** ciclo → pantallas | Plataforma y ciclo | `notes` nulo o que no es JSON: se salta, sin 500 | Motor sin medir con meta converge: se muestra la aplicada. Sin ningún bloque: meta de Ajustes o «Sin meta», como hoy | Ciclo en marcha: se muestra el anterior hasta que comprometa. Solo presupuesto, aprobación manual y reanudación no borran la meta | Las tres rutas con un ciclo normal seguido de uno de cada tipo; abstención con meta; bloque con meta nula |

## Migración y reversa
Una sola, `0121`, en una transacción. Reversa: devuelve las dos vistas y la función a su texto anterior, y conserva el CHECK ampliado, las ventas ligadas y su auditoría (mismo criterio que la 0120). Se prueba ida, reversa e ida en una copia con datos, y se comprueba con `SET ROLE` que `app_ingest` liga y que no puede escribir la auditoría directamente.

## Comprobación con fechas futuras (antes de desplegar, sobre una copia real)
Fechas 11-ene, 31-ene, 8-feb y 15-feb, con las ventas ya conocidas: margen, equilibrio y meta de las tres plataformas, antes y después. En EE. UU. se recorren además las decisiones simuladas de temporada baja con la regla vieja y la nueva, y se lista cuáles cambian y por qué. Esperado: EE. UU. conserva una meta cercana a 38, y MX y MeLi no cambian.

## Aceptación en producción
1. Antes y justo después del despliegue, sobre los mismos datos: `v_target_margen_plataforma`, `v_margen_producto` y `v_margen_familia` idénticas.
2. Evaluación = catálogo = motor en los 12 productos.
3. La siguiente ingesta liga las 11 ventas (o las que haya entonces) con una fila de auditoría cada una; la posterior, cero. Los márgenes que existían antes de ligar no cambian por ello.
4. Resumen, Dinero, Ajustes y Temporadas dicen la meta y la fecha del último ajuste.

## Entrega
Dos PR: A+B (puntos 12 y 1 a 4, migración `0121`) y C+D (puntos 5 a 11). Auditoría del conjunto antes de desplegar.

El PR de A+B también corrige `docs/CONTEXTO.md` (mínimo de días y fracción vigente de EE. UU.) y anota en `docs/DEPLOY.md` que, tras revertir la 0118, la meta de EE. UU. baja 0.5 por ciclo, unos 15 ciclos, y no vuelve de golpe a 31.
