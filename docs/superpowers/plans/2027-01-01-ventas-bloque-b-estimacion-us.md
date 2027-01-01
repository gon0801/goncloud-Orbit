# Ventas, costos y ganancias. Bloque B: ganancia estimada y precios de Estados Unidos

**Objetivo.** Que la ganancia estimada de Amazon US incluya el envío que paga el cliente y el costo de envío en dólares, sin que ningún precio objetivo se mueva por corregir la cuenta.

**Alcance.** Puntos 7, 8 y 9 del encargo. El código parte del `master` que ya tiene el Bloque A en producción, porque el envío cobrado sale de `ledger_venta_desglose`.

**Reglas que no cambian.** `precio_modo_global` sigue en `shadow`. No se tocan modos, topes, la banda de metas 0.10–0.60, la ventana de 180 días ni otra configuración. México y Mercado Libre no cambian de cuenta. Ninguna escritura a plataformas. El repo es público: aquí solo hay porcentajes, conteos e identificadores internos.

## Hechos comprobados el 2027-01-01 (solo lectura)

Repetí la comparación de la auditoría: pedidos de US de 30 a 120 días, sin devolución, de un solo producto; 84 pedidos.

| Cuenta | Sesgo contra lo cobrado |
|---|---|
| Hoy (reproduce la auditoría) | −31.0 % |
| Solo el costo de envío en dólares | −36.2 % |
| **Costo en dólares, envío cobrado y retención sobre los dos ingresos** | **+4.7 %** |
| La misma, sin un pedido que llevó doble etiqueta | +3.2 % |

- Lo que queda viene de ese pedido atípico y de la tasa de retención: la política usa 2.07 % y los depósitos dan cerca de 2.5 %. No se cambia la tasa aquí; va al issue de seguimiento.
- 273 pedidos de 47 productos tienen etiqueta y envío cobrado en la ventana de 180 días. Ninguno tiene cobro cero. En 2 se vendió más de una pieza.
- Las 105 estimaciones disponibles de US usan la fórmula S4 y hoy toman el envío en pesos y lo convierten con el tipo de cambio de la corrida.
- Hay 99 metas de ganancia vigentes en US, entre 10 % y 49.5 %. La base no admite una meta mayor a 60 % (`precio_goal_banda`).
- `precio_envio_muestra` ya tiene `cobrado_n`, `cobrado_mediana` y `cobrado_mediana_currency`, vacías en todas sus filas. **No hace falta migración.**

## Dos formas y cuál se elige

| | Envío neto | Envío cobrado como ingreso |
|---|---|---|
| Cuenta | `L` pasa a ser costo menos cobro; el porcentaje es sobre el artículo | `I = P / d + E`; el porcentaje es sobre lo que paga el cliente sin impuesto |
| Código | Cambia un solo lugar | Cambian la fórmula cerrada y quienes arman sus datos |
| Metas que conservan el precio objetivo | 90 de 99 pasan de 60 % | **0 de 99 pasan de 60 %**; quedan entre 35.3 % y 57.1 % |
| `L` negativa | Posible | Imposible |
| Punto 8 (costo en dólares) | Escondido en la resta | Se ve y se comprueba solo |

**Se elige el envío como ingreso.** La otra forma obligaría a subir la banda de metas, que es un tope compartido con México y Mercado Libre y el encargo no deja tocar.

El porcentaje de esta estimación no se compara con el ACoS: la meta del motor de pujas y la de Fábrica salen de `v_margen_linea`, que divide entre el precio del artículo (Bloque A). Quien en el futuro compare esta estimación con ACoS divide la ganancia entre `precio_bruto`. Se escribe en `docs/DATABASE.md`.

## Diseño

### 1. La muestra de envío de US, en dólares y con su cobro

`app/envio_muestras.py`, `app/precio/envio.py`, `Universo`.

- `Universo` gana `cobra_envio: bool`, verdadero solo en `amazon_us/fbm`. Es un dato del registro, no un `if` por plataforma.
- **Costo.** Cada cargo cuya moneda no es la de venta se convierte con el tipo de cambio de **su** `event_date`: la fila USD→MXN más reciente de `fx_rate` hasta ese día, con la antigüedad máxima que el universo ya declara (`fx_max_dias`, 3). Se resuelve en la misma consulta de cargos. La mediana se calcula en dólares. Sin tasa, el pedido no entra y se cuenta.
- **Cobro.** En un universo con `cobra_envio`, un pedido entra solo si todas sus ventas tienen fila en `ledger_venta_desglose` con `moneda_original` igual a la de venta. Su cobro es la suma de `envio_cobrado_original`. Un cobro de cero es un dato real y entra; una venta sin desglose no entra y se cuenta. Costo y cobro salen siempre de los mismos pedidos.
- La escalera propio, familia, mercado es la misma y se aplica igual al cobro: mediana de pedidos, o mediana de medianas por producto.
- Se guardan `valor` y demás columnas de costo en USD, `cobrado_mediana`, su moneda y `cobrado_n`. `REGLA_VERSION` pasa a `b1.0`, y `_igual` compara también el cobro.
- Solo se usan eventos de `v_ledger_vigente` y sin `es_reversa`, como deja el Bloque A.

### 2. La estimación suma el cobro

`app/estimacion_universo.py`, `app/estimacion_siembra.py`, `app/estimacion_venta.py`.

- `logistica_del_universo` acepta una muestra solo si está en la moneda de venta y, con `cobra_envio`, si trae cobro. Si no, `envio_sin_historia`: la estimación queda incompleta, nunca con cero.
- **Se borra toda la conversión de envío con el tipo de cambio de la corrida**: el parámetro `resolver_fx_envio`, las ramas de tasa, `Convertido`, `convertir`, `EnvioPropio.conversion`, `EnvioImputado.conversion` y los campos `logistica_original`, `logistica_moneda_original`, `logistica_tasa` y `logistica_tasa_fecha`. Nadie más los usa. Las filas viejas conservan esos datos en su JSON.
- `EntradaCalculo` gana `envio_cobrado: Decimal | None`. `None` quiere decir que el universo no cobra envío; un importe, cero incluido, viene de la muestra. En `calcular_contribucion`:
  - `ingreso = P / d + E`
  - la base de las retenciones es ese ingreso, porque la plataforma retiene sobre los dos conceptos
  - la comisión no cambia: `ReferralFee` ya se cobra sobre el artículo, y la comisión del envío (`ShippingHB`) ya viene dentro del costo
- Con un importe, **también si es cero**, sale el componente `envio_cobrado`. Con `None` no aparece: México y Mercado Libre dan un resultado idéntico byte por byte.

### 3. El precio objetivo usa la misma cuenta

`app/precio/objetivo.py`, con sus cuatro llamadores.

Con `I = P / d + E`, la forma cerrada queda:

    P* = (C + fijo + L − E · (1 − r − goal)) / ((1 − r − goal) / d − ref)

- `precio_estrella`, `margen_a_precio` y `paso` reciben `cobrado`. Es obligatorio, sin valor por omisión: un llamador que lo olvide falla en las pruebas y no en silencio.
- Numerador menor o igual a cero: `ErrorObjetivo("margen_imposible")`. Un precio objetivo de cero o negativo nunca sale.
- Tres lugares deducen `d` como `precio / ingreso`: `estimacion_reader.leer_cuenta`, `puerto.miembro_que_manda` y `siembra._referencia`. Pasan a `precio / (ingreso − E)`. `Componentes` y `Cuenta` ganan `envio_cobrado: Importe` en la misma moneda que el resto.
- `reglas.py`: la comprobación de coherencia pasa a `I = P / d + E`. `m_actual` no cambia, porque ya divide entre el ingreso.
- `leer_cuentas_para_promos`: la promoción cambia `P` pero no `E`. `CuentaBase` recibe `envio_cobrado` ya neto de su retención y `evaluar` lo resta de los cargos fijos. `proporcional` usa solo la retención del artículo.
- `precio_decision.i_valor` guarda el ingreso completo. No hay columna nueva.

### 4. Las 99 metas de US

Una meta es un porcentaje. Al cambiar la cuenta, el mismo porcentaje pediría otro precio. Cada meta nueva es la que pide **el mismo precio objetivo**:

1. Con los insumos de la última cuenta disponible de la publicación (costo, comisión, retención y envío viejo) y `E = 0`, se calcula `P*` con la meta vigente.
2. La meta nueva es `margen_a_precio(P*)` con esos mismos insumos, salvo el envío y el cobro, que salen de la muestra nueva. Se redondea a cuatro decimales.

Solo cambia el efecto del envío: costo y comisión son los mismos en los dos pasos.

**Cuenta y meta nunca se mezclan.** El estado seguro es «sin meta»: el motor de precios ya lo conoce (`sin_goal`) y no decide esa publicación. Por eso el cambio empieza cerrando las 99 metas y termina sembrando las nuevas.

- **Mientras dura el cambio no hay meta vigente de US.** Está escrito en la base, no en un candado: si el proceso muere, se reinicia la máquina o corre cualquier cron en medio, US sigue sin decidir hasta que alguien siembre. La foto permite terminar o volver atrás en cualquier momento.
- **Las 99 cierran juntas y abren juntas**, cada una en una transacción. Si falta el insumo de una sola, la herramienta aborta sin sembrar ninguna.
- **Una cuenta de US sin cobro no sirve.** En un universo con `cobra_envio`, una cuenta cuyo desglose no trae el componente `envio_cobrado` sale `envio_sin_historia` en `leer_cuenta` y en `leer_margenes_vigentes`, con una sola función. Una publicación que conserva su cuenta vieja no se decide con la meta nueva: espera a su cuenta nueva.

Cómo se hace:

- `tools/ventas_b_metas_us.py --foto` guarda, fuera del repo, las 99 metas con su `id`, modo, porcentaje e insumos, y el CSV para cerrarlas. `--calcula` lee la foto y las muestras nuevas y escribe el CSV para sembrar, con la comparación de `P*`. Nunca escribe en la base. Usa `precio_estrella` y `margen_a_precio` del código, no una copia.
- **No se convierte dos veces.** El cálculo parte siempre del porcentaje de la foto, no de la meta vigente. Además `--calcula` aborta si alguna de las 99 tiene una meta vigente, porque el lote ya se aplicó o porque David puso una.
- Las dos escrituras son las de siempre: `tools/precio_goal.py --csv … --cerrar` y `tools/precio_goal.py --csv … --mode <el que ya tenía>`, con huella. Cerrar y sembrar el mismo día está permitido desde la 0054. El historial queda. El `go` cita el punto 9 del encargo.
- Al sembrar ya existen las cuentas nuevas, así que el aviso de salto de `precio_goal.py` compara de verdad. Las publicaciones que aún no tengan cuenta nueva se confirman con `--confirmar-salto` solo si la herramienta demostró que su `P*` no se mueve más de 0.05 USD. Simulado hoy con las 99, se mueve como máximo 0.021 USD.
- La herramienta se borra en el Bloque D.

## Despliegue

Un solo PR de código, sin migración, fuera de las horas sin despliegue. No depende de caber entre dos crons: desde el paso 2 hasta el 6, US está sin meta.

| Paso | Qué se hace | Si falla o se corta |
|---|---|---|
| 1 | Foto de las 99 metas, sus insumos y su `P*` | No se sigue |
| 2 | Cerrar las 99 metas en una transacción | O cierran todas o ninguna |
| 3 | `desplegar.sh` y `checklist.sh` | US sin decidir. Se reintenta o se revierte |
| 4 | `python -m app.envio_muestras --platform amazon_us --canal fbm`, el mismo comando del cron | Igual |
| 5 | `refresh_estimacion.sh`, el mismo del cron: aparecen las cuentas nuevas | Igual. El cron lo reintenta cada 6 horas |
| 6 | `--calcula`, revisión del CSV y siembra de las 99 en una transacción | No se escribió ninguna. Se corrige o se revierte |
| 7 | Comparar el `P*` de las cuentas nuevas contra la foto, separando lo que venga de un costo o una comisión distinta | Diferencia por envío mayor a 0.05 USD: reversa |

El motor de precios sigue en `shadow` todo el tiempo y no cambia precios.

**Reversa**, con la misma regla: cerrar las metas vigentes de US, `rollback.sh`, las muestras de US con el código viejo (como la fila cambia, inserta otra en pesos), la estimación, y sembrar los porcentajes de la foto. Una publicación se siembra solo cuando su cuenta es posterior a la reversa; las demás siguen sin meta hasta la siguiente estimación. Un corte en medio deja US sin decidir, nunca con una meta que no corresponde. No se borra ninguna fila.

**Efecto esperado en la compuerta de precios.** El ingreso de US sube cerca de 25 % y el costo de envío cerca de 19 %. En la primera corrida, `medir_compuerta` puede retener los cambios de US por `insumo_sistemico`. Es lo correcto: nadie debe mover precios el día que cambia la cuenta. Al día siguiente compara contra las decisiones nuevas y se normaliza. No se libera a mano.

## Matriz de fallos

| Frontera | Nivel de medida | Falla de lectura o dato | Pieza vecina apagada | Cambio de día o reinicio | Prueba |
|---|---|---|---|---|---|
| Etiqueta y comisión de envío | Pedido, porque el costo es del paquete | Sin tasa de cambio en 3 días: el pedido no entra y se cuenta | Sin ingesta de `fx_rate`: no salen muestras nuevas y rige la última en dólares | La corrida es todo o nada; repetirla no duplica | B1, B2 |
| Envío cobrado | Pedido, del mismo registro de la venta | Sin desglose: el pedido no entra. Cero cobrado es un dato | Si contabilidad no actualiza, rige la última muestra | Igual | B1, B3 |
| Muestra hacia estimación | Producto, con la escalera actual | Muestra en pesos o sin cobro: `envio_sin_historia`, nunca cero | Si el job de muestras no corre, la última fila válida sirve, como hoy | Una cuenta vieja se reemplaza en la siguiente estimación | B4 |
| Cuenta hacia precio objetivo | Publicación | Cuenta de US sin `envio_cobrado`: `envio_sin_historia`, no se evalúa | Estimación caída: no hay cuenta nueva y el motor de precios no evalúa esa publicación | Una cuenta vieja nunca se junta con una meta nueva, sin importar cuándo se reinicie | B5, B6, B7 |
| Metas | Las 99 juntas, porque la cuenta cambia para todas a la vez | Faltan insumos de una: no se siembra ninguna | `precio_goal.py` exige huella: si algo cambió entre mirar y aceptar, no escribe | Un corte en cualquier paso deja US sin meta y sin decidir, aunque corran los crons. Repetir parte de la foto | B7 |
| Fees de Amazon | Publicación | Timeout, 429 o 500: `fee_no_disponible`, rige la cuenta anterior hasta 48 h. 401 o 403: igual y la corrida avisa. Sin cambio en este bloque | No aplica | No aplica | Las actuales |
| Promociones | Publicación | Sin cuenta: `sin_datos`, como hoy | No aplica | No aplica | B8 |

## Pruebas (rojo antes, verde después)

- **B1.** Muestra de punta a punta por `app.envio_muestras.main` con PostgreSQL: pedidos en pesos de días con tasas distintas dan la mediana en dólares con la tasa de cada día, no con la de hoy. Incluye fin de semana (usa la del viernes) y más de 3 días sin tasa (fuera y contado).
- **B2.** Una etiqueta que llega por dos caminos se cuenta una vez, y las reversas no cuentan.
- **B3.** Pedido sin desglose fuera; cobro cero dentro; varias líneas suman su cobro; costo y cobro salen de los mismos pedidos en las tres escalas.
- **B4.** Por `sembrar` real: muestra en pesos, sin cobro o ausente deja `envio_sin_historia`. Muestra completa da el ingreso con cobro y la retención sobre el total. Una muestra con cobro de cero da una cuenta disponible con su componente en cero.
- **B5.** Propiedad sobre la fórmula: para una malla de costos, comisiones, metas, `d` y `E`, `margen_a_precio(precio_estrella(x)) = meta`. Numerador no positivo da `margen_imposible`.
- **B6.** Por `app.cli precio` con una cuenta de US con cobro: la decisión, su `m_actual` e `i_valor` coinciden con el cálculo a mano. Lo mismo con cobro de cero: la publicación se evalúa.
- **B7.** La herramienta conserva `P*` a menos de 0.05 USD y respeta la banda. Repetirla después de sembrar aborta y las metas quedan iguales, en `shadow` y en `live`. Si falta un insumo de una sola, no se siembra ninguna. **Corte después de cada paso, del 2 al 6, y en la reversa, seguido de muestras, estimación y `app.cli precio` en ese orden: ninguna publicación de US se decide.** Una publicación con cuenta vieja y meta nueva tampoco; en cuanto aparece su cuenta nueva, se decide con el `P*` de la foto.
- **B8.** Promociones: ganancia de hoy y con promoción con cobro fijo, contra el cálculo a mano.
- **Identidad.** Los goldens de estimación y de precio de México y Mercado Libre salen sin una sola diferencia. Además, con la base de producción en solo lectura, las cuentas de MX y MeLi recalculadas con el código nuevo son iguales a las guardadas.

## Líneas por tarea

| Tarea | Archivos | Se borra | Neto de la app |
|---|---|---|---|
| B.1 | `envio_muestras.py`, `precio/envio.py`, `estimacion_universo.py` (campo) | — | +55 |
| B.2 | `estimacion_universo.py`, `estimacion_siembra.py`, `estimacion_venta.py`, `precio/tipos.py` | Conversión de envío con la tasa de la corrida | −65 |
| B.3 | `objetivo.py`, `puerto.py`, `siembra.py`, `reglas.py`, `estimacion_reader.py`, `promos/evaluacion.py` | — | +45 |
| B.4 | `tools/ventas_b_metas_us.py`, que se borra en el Bloque D | — | 0 |
| **Total** | | | **+35** |

Crece porque aparece un dato que no existía. El Bloque D deja el conjunto en negativo. Ningún archivo pasa de 900 líneas.

## Aceptación

1. Repetida la comparación con las cuentas nuevas de producción, US queda dentro de ±5 %. MX y Mercado Libre quedan igual que antes del cambio.
2. El costo de envío mediano de US en dólares coincide con el recalculado por SQL aparte, pedido por pedido.
3. Las 99 metas con `P*` antes y después, diferencia máxima de 0.05 USD, y ninguna fuera de la banda.
4. `precio_modo_global` en `shadow` y `config_version` sin cambio por este bloque.
5. La siguiente corrida de precios termina sin error.

## Al issue de seguimiento

- Tasa de retención de US: 2.07 % en la política y cerca de 2.5 % en los depósitos.
- México cobra envío en una minoría de pedidos (165 de 1,429). Hoy acierta dentro de ±1 % y no se toca.
- La mediana de 180 días va detrás de la etiqueta, que subió en el otoño. La ventana es configuración y no se cambia.
- Una muestra de envío no caduca.
