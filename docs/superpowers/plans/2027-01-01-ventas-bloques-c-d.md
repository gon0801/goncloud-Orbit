# Ventas, costos y ganancias. Bloques C (pantallas) y D (construcción)

**Objetivo.** Que las pantallas digan cuánto gana cada campaña, con una sola meta de ACoS y en palabras llanas. Después, quitar del código lo duplicado y lo que nadie usa, sin cambiar la conducta.

**Alcance.** Puntos 10 a 16 del encargo. C parte del `master` con A y B en producción; D parte de C. Cada bloque va en su propio PR o más, con su despliegue.

**Reglas que no cambian.** Ninguna escritura a plataformas ni a contabilidad. El motor de pujas no cambia en estos dos bloques. No se tocan modos, topes, calendario ni otra configuración. Ningún archivo pasa de 900 líneas. El repo es público: aquí solo hay porcentajes, conteos e identificadores internos.

---

# Bloque C. Pantallas

## Hechos comprobados el 2027-01-01 (solo lectura)

| Regla de costo en `v_contribucion_entidad` | Campañas MX con cifra | Gasto MX cubierto | Campañas US con cifra | Gasto US cubierto |
|---|---|---|---|---|
| Hoy: costo de la fecha de cada día | 13 de 23 | 15.8 % | 1 de 11 | 0.2 % |
| Costo vigente hoy, como el margen del motor | 23 de 23 | 100 % | 11 de 11 | 100 % |

- La causa es la que dijo la auditoría: basta un producto sin costo un solo día para borrar la campaña entera.
- `resumen_acos_objetivo` está vacío en la configuración vigente: borrarlo no quita ningún dato de David.
- En la base no hay una meta de ACoS de canal para Mercado Libre. Sus metas son por campaña.

## C.1 Contribución (punto 10)

Migración que recrea `v_contribucion_entidad` y `v_contribucion_cobertura`, con su reversa. Ambas leen ya `v_ledger_vigente` (Bloque A).

- **Costo.** `costo_producto_dia` toma el costo vigente hoy del producto, la misma condición que usa `v_margen_linea` para `costo_vigente`. El tipo de cambio sigue siendo el de cada día.
- **Cobertura por monto.** La regla «todos los productos vivos, todos los días» se cambia por: los productos con precio, costo y tipo de cambio suman al menos 95 % del peso de venta del grupo ese día. La razón costo entre precio se calcula sobre ese peso cubierto. Un producto vivo sin ventas en la ventana pesa cero y no bloquea.
- **Motivos.** `v_contribucion_cobertura` da el motivo con la misma regla de 95 %, en la misma vista de peso. Hoy esa vista repite seis bloques de la otra; lo común queda en una vista base y las dos leen de ella.
- **Qué parte del gasto cubre.** Por mercado: gasto de las entidades con cifra entre el gasto de todas las entidades de la ventana. La pantalla lo escribe: «Esta ganancia cubre 98 % del gasto». Si una campaña tiene parte de su gasto sin cifra, la fila lo dice también, para que una suma parcial no parezca completa.
- **«Positiva» deja de sonar a ganancia final.** Las clases pasan a «Deja dinero antes de comisiones», «Puede ganar o perder», «Pierde dinero» y «Sin dato». Una nota fija dice que faltan comisiones, envío e impuestos retenidos.
- **Rango invertido.** `_fila` ordena los dos extremos antes de clasificar y dibujar. Es un solo lugar.
- El mensaje de Telegram usa la misma vista, el mismo texto y la misma moneda de la fila.

## C.2 Una sola meta de ACoS (punto 11)

- `target_margen_del_ciclo` ignora las reanudaciones: `AND resume_of IS NULL`.
- El contrato del Resumen llena `metas_acos` con esa función para `amazon_mx` y `amazon_us`, y con nada para `meli`. La tarjeta dice «Meta 31.84 %» o «Sin meta».
- Se borran `metas_resumen_desde_settings`, `_valida_resumen_acos_objetivo`, `_aplica_resumen_acos_objetivo`, la clave en `EntradaConfig`, el campo del API, su etiqueta, el bloque de `settings.html` y su parte de `settings.js`.
- **Páginas viejas.** Una pestaña de Ajustes abierta antes del despliegue todavía manda el campo. El API responde 422 con el texto que ya existe: «La pantalla mandó un dato que no se esperaba: recárgala». No se guarda nada a medias.
- Las versiones viejas de configuración conservan la clave si la tuvieron. Nadie la lee.

## C.3 Detalles de las pantallas (punto 12)

| P2 | Cambio | Archivo |
|---|---|---|
| 1 | Cubierto en C.1 | `ui_contribucion.py` |
| 2 | Dinero dice cuántos días tienen datos («87 de 90 días con datos») y marca los recientes, con la misma función de cobertura del Resumen | `pantalla_dinero.py`, plantilla |
| 3 | La ventana es de 90 días: `inicio = fin − (dias − 1)`, y el mismo corte en las consultas por ubicación y campaña | `pantalla_dinero.py` |
| 6 | Sin asterisco: se escribe el motivo («antes …, con 6 de 7 días») | `ui_metricas._delta_mini` |
| 7 | La media de órdenes de 7 días lleva un decimal | plantilla del Resumen y `formato` |
| 8 | Cubierto en C.1 | |
| 9 | Una página con «No se pudieron leer los datos. Intenta de nuevo en un minuto.» y estado 503 si cae la base, o 500 si falla una consulta. Solo para páginas; el API sigue en JSON. El detalle va al registro, nunca a la página | `main.py`, una plantilla |
| 10 | «Ayer» sale de una sola función para «Todos» y para un canal. Si los canales difieren, manda el menor día cerrado | `dashboard_resumen.py` |
| 11 | «Última semana» se ordena por cambio porcentual del gasto, no por monto entre monedas | `ui_metricas._item_ultima_semana` |

**Jerga (P2 13), texto viejo y nuevo:**

| Hoy | Queda |
|---|---|
| pre-cargos · no decisoria | Antes de comisiones, envío e impuestos. Solo informa; el motor no la usa |
| sin halo → con halo | Solo el producto anunciado → todo lo que compró ese cliente |
| precio min multilisting | Se usó el precio más bajo porque el producto tiene varias publicaciones |
| catálogo incompleto | Falta el costo o el precio de algún producto |
| Totales del contrato | Totales del periodo |
| Equivalente textual de la serie | Datos de la gráfica en tabla |
| Maduración | Días que aún pueden cambiar |
| cobertura distinta entre periodos | Los dos periodos no tienen los mismos días con datos |
| pp | puntos |
| bajaron -18.92% | bajaron 18.92 % |
| Vencimiento (UTC ISO…) | Vence el (fecha y hora) |
| Actor | Quién lo hizo |
| Token | Clave para guardar cambios |
| Sin campaña receptora topada | Ninguna campaña necesita más presupuesto hoy |

Las etiquetas viven en `app/etiquetas.py`; la de contribución, hoy copiada en tres archivos, queda una vez. Se actualizan las fichas de `.cursor/skills/verify-orbit/features/` de las pantallas tocadas.

## Matriz de fallos de C

| Frontera | Nivel | Falla de lectura o dato | Pieza vecina apagada | Cambio de día o reinicio | Prueba |
|---|---|---|---|---|---|
| Costo de contribución | Producto y día | Sin costo vigente: su peso no cuenta; bajo 95 % la entidad sale sin cifra y con motivo | Si no corre la carga de costos, rige el último vigente | La ventana se mueve igual que hoy | C1, C2 |
| Gasto cubierto | Mercado y campaña | Gasto total nulo o cero: «sin dato», no 0 % ni 100 % | Sin métricas: la pantalla lo dice | No aplica | C2 |
| Meta del ciclo | Mercado | Ciclo sin meta o notas ilegibles: «Sin meta», nunca la de otro día | Motor apagado: muestra la del último ciclo propio, con su fecha | Una reanudación no la borra | C3 |
| Ajustes guardados | Formulario | Campo viejo: 422 y nada guardado | No aplica | La configuración vigente no cambia con el despliegue | C4 |
| Página con la base caída | Petición | 503 con página; consulta fallida, 500 con página | Salud y API siguen en JSON | Se recupera sola en la siguiente petición | C5 |

Estas pantallas no llaman a plataformas: no hay 429 ni 401 que tratar.

## Pruebas de C (rojo antes, verde después)

- **C1.** PostgreSQL con un producto cuyo costo empieza a media ventana: hoy la campaña sale vacía; después da la cifra calculada a mano.
- **C2.** Cobertura de 94.9 % sin cifra y 95 % con cifra; producto sin ventas que no bloquea; porcentaje de gasto cubierto contra SQL aparte; rango invertido ordenado.
- **C3.** Por la ruta `/api/resumen` y la página de Dinero, la misma meta con un ciclo propio seguido de una reanudación. Mercado Libre «Sin meta».
- **C4.** Guardar Ajustes sin el campo viejo crea versión; con el campo viejo, 422 y ninguna versión.
- **C5.** Página con la base caída y con una consulta fallida: HTML en español sin detalle interno. La API sigue en JSON.
- Una prueba por fila de la tabla de detalles, y otra que busca en las páginas servidas los catorce textos viejos y exige cero.
- **A la vista.** `verify-orbit` en escritorio y a 390 px de cada pantalla tocada, con capturas revisadas. Cero errores de consola y nada cortado.

## Líneas de C

| Tarea | Neto de la app |
|---|---|
| C.1 | +25, más la migración |
| C.2 | −110 |
| C.3 | +70 |
| **Total** | **−15** |

## Aceptación de C

1. Contribución cubre al menos 95 % del gasto de cada mercado, recalculado con SQL aparte, y las nueve campañas que la auditoría recalculó desde tablas crudas cuadran con la cuenta nueva.
2. Resumen, Dinero y el último ciclo propio dicen la misma meta en MX y US.
3. Las 24 pantallas responden 200 y su tiempo no empeora. Contribución no pasa de su medida de hoy.

---

# Bloque D. Construcción

**Regla del bloque.** Conducta idéntica y menos líneas. Si una tarea termina agregando más de lo que quita, no se hace y se dice en el PR. El único cambio de conducta es D.1, más el de Fábrica en D.2, y los dos se reportan con sus filas.

## D.1 La publicación vendida sale del ASIN (punto 13)

- La venta trae su ASIN y `listing` es única por plataforma y ASIN: 361 de 361 en MX y 179 de 179 en US. La ingesta ya busca por ASIN para saber el producto; de esa misma búsqueda sale `listing_id`.
- Se borran de `ledger_atribucion.py` el canal del pedido, la consulta de inventario, los mapas en memoria, la conexión propia y `AtribuidorAmazon`. De `ledger.py`, `_ATRIBUIDORES`. `AtribuidorMeli` recibe la conexión de la ingesta.
- **Las ya escritas.** `ledger_event_atribucion` es append-only y tiene una fila por evento. Las ventas sin fila se llenan solas: la ingesta recorre la fuente completa. Las 13 mal asignadas necesitan corregirse. Se usa el patrón que ya existe para `product_id`: el disparador permite cambiar solo `listing_id` y `resuelto_por`, y guarda el valor anterior en `ledger_reatribucion`. Migración con su reversa. El evento del libro no se toca.
- `resuelto_por` gana el valor `asin`. Los viejos se conservan para las filas existentes.
- **Reporte:** ventas que cambian, por mercado y motivo. Se esperan 68 sin publicación y 13 corregidas en los últimos 75 días, más la historia anterior. Toda diferencia con ese número se explica.

| Falla | Qué pasa |
|---|---|
| Venta sin ASIN, o ASIN sin publicación | Sin fila, se cuenta y se reintenta en la siguiente ingesta, como hoy |
| El ASIN cambió de publicación | Se corrige con su auditoría; una segunda corrida no escribe nada |
| La ingesta se corta a la mitad | Todo o nada, como hoy |

## D.2 Una sola regla de vigencia del margen estimado (punto 14)

- Fábrica (`estimacion_proyeccion.adjuntar_estimaciones`) y `leer_cuenta` leen `leer_margenes_vigentes`. `leer_escenarios` y su regla de mismo día y 6 horas se borran de las pantallas.
- **Cuidado con el motor de precios.** Hoy exige datos del mismo día y oferta de menos de 6 horas antes de decidir. Esa exigencia es una protección de dinero y se conserva tal cual: queda en la compuerta del motor de precios, no en el lector. Una prueba fija que con una cuenta de 20 horas Fábrica muestra el margen y el motor de precios no decide.
- **El fallo de la última cotización también detiene al motor.** `leer_margenes_vigentes` salta el aviso `fee_no_disponible` y recupera la cuenta anterior; hoy `leer_cuenta` devuelve ese motivo y la unidad sale sin evaluar. Si la cuenta anterior es del mismo día y la oferta tiene menos de 6 horas, pasaría la compuerta y el motor decidiría donde hoy se detiene. La compuerta del motor de precios exige que el último escenario sea `disponible`, no solo que el efectivo pase el mismo día y las 6 horas. La recuperación del anterior queda para pantalla.
- Cambio esperado: Fábrica deja de quedarse sin margen de 00:45 a 12:45 UTC.
- En US, el porcentaje de la estimación es sobre artículo más envío (Bloque B). Donde Fábrica lo muestre junto a un ACoS, usa ganancia entre precio del artículo.

## D.3 Estimación sin piezas repetidas ni muertas (punto 15)

- Se borran `CotizadorAmazon`, `Universo.cotizador`, `plataformas_con_cotizador`, `con_cotizador` y los imports escondidos dentro de funciones. `fee_cotizable` se escribe verdadero, porque la base lo exige en una cuenta disponible y hoy siempre lo es.
- `partir_fees` queda una vez, con el tipo de comisión como dato (`ReferralFee` o `SaleFee`). Igual las funciones que arman la identidad de la oferta y de la comisión: una, con prefijo y campos como datos. **Los `source_event_id` salen idénticos**; una prueba los compara con los guardados en producción. Si uno cambia, la ingesta duplicaría observaciones.
- **Fórmula S3.** Las cuatro políticas vigentes son S4. En 30 días no hay ninguna cuenta S3 disponible; las 7,984 filas S3 son avisos sin cifra que el código rotula así por omisión. Se quitan `es_s4` y sus ramas; esos avisos pasan a S4. Una política que no sea S4 da `politica_invalida`. Los lectores siguen aceptando filas viejas como historia, sin cálculo.

## D.4 Totales, código muerto y una función de dinero (punto 16)

- `_totales_filas` desaparece; `ui_metricas` llama a la función de totales del cálculo del Resumen.
- Se borran `_spark_paths`, `spark_linea`, `spark_area` y `color_spark`, que ninguna plantilla usa, y el reexporte de nombres privados de `dashboard_resumen.py`.
- `dinero_de_real(valor, decimales=4)` reemplaza la regla copiada en `costs`, `listings`, `ledger_plan`, `estimacion_insumos` y `fx` (con 8 decimales). Devuelve el `Decimal` o el motivo. Cada llamador conserva su texto de motivo.
- Se borran `costs._sellar_run`, `costs._formato_skip_reason`, el alias de `listings`, y `tools/ventas_b_metas_us.py` del Bloque B.

## Pruebas de D

- **Identidad.** Las herramientas de `tests/identidad` en sus cinco pasos contra el `master` anterior: cero diferencias en el motor de pujas.
- **Ingestas.** Con la misma copia de contabilidad y de ofertas, las filas que escriben el código viejo y el nuevo son iguales, salvo `ledger_event_atribucion` (D.1) y el rótulo de los avisos (D.3).
- **Dinero.** Propiedad sobre `dinero_de_real` contra las seis reglas viejas, con medios centavos, negativos, notación científica, infinitos, no números y límites de la columna.
- **Pantallas.** El HTML de las 24 pantallas, antes y después con la misma base, es igual byte por byte salvo Fábrica.
- **D.1** por la entrada real de la ingesta: producto con dos publicaciones, venta mal asignada que se corrige con auditoría, segunda corrida sin escrituras.
- **D.2.** Una cuenta de 20 horas: Fábrica muestra el margen y el motor de precios no decide. `tests/test_meli_fixes02_vigencia.py::test_fallo_pasajero_al_cotizar_conserva_el_margen` se amplía hasta la entrada del motor (`app/precio/corrida.py::correr`): la pantalla sigue mostrando el margen recuperado y el motor no evalúa la unidad, con el motivo `fee_no_disponible`.

## Líneas de D

| Tarea | Neto de la app |
|---|---|
| D.1 | −150 |
| D.2 | −60 |
| D.3 | −300 |
| D.4 | −170 |
| **Total** | **−680** |

Con A (+30), B (+35) y C (−15), el encargo termina cerca de **−630** líneas de aplicación.

---

# Orden y despliegue

| Paso | Contenido | Antes de seguir |
|---|---|---|
| C | Un PR con C.2 y C.3 y otro con C.1, que lleva migración. Un despliegue | Aceptación de C en producción |
| D | Cuatro PR, de D.1 a D.4, sobre una rama del bloque | Identidad y filas iguales |
| Auditoría | Todo el diff de A, B, C y D contra la base, con el skill completo y SQL propio | PASA en funcionamiento y en construcción |
| Despliegue de D | `desplegar.sh`, `checklist.sh` y la siguiente corrida de cada ingesta | Cierre |

Reversa: `rollback.sh`. Las migraciones de C.1 y D.1 traen la suya, probada en una copia. La de D.1 conserva las correcciones y su auditoría.
