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
- `EntradaCalculo` gana `envio_cobrado: Decimal`, con cero por omisión. En `calcular_contribucion`:
  - `ingreso = P / d + E`
  - la base de las retenciones es ese ingreso, porque la plataforma retiene sobre los dos conceptos
  - la comisión no cambia: `ReferralFee` ya se cobra sobre el artículo, y la comisión del envío (`ShippingHB`) ya viene dentro del costo
- Si `E` es mayor que cero, sale el componente `envio_cobrado`. En México y Mercado Libre no aparece y su resultado es idéntico byte por byte.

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

1. Con los insumos de hoy (costo, comisión, retención), el envío de la última cuenta vieja y `E = 0`, se calcula `P*` con la meta vigente.
2. La meta nueva es `margen_a_precio(P*)` con el envío y el cobro nuevos, redondeada a cuatro decimales.

Así solo se corrige el efecto del envío. Un cambio de costo o de comisión del mismo día no se esconde en la meta.

- `tools/ventas_b_metas_us.py` recibe la foto del paso 1 (`listing_id,platform,goal_id,margen_goal_pct`) y escribe un CSV `listing_id,platform,goal_pct` con la comparación de `P*` antes y después. No escribe en la base. Usa `precio_estrella` y `margen_a_precio` del código, no una copia.
- La escritura es la de siempre: `tools/precio_goal.py --csv … --mode <el que ya tenía cada meta>` con huella. Cierra la meta vieja y abre la nueva en una sola transacción; el historial queda. En `live`, el `go` cita el punto 9 del encargo; en `shadow` `--go` se rechaza y `go_literal` queda NULL por `precio_goal_live_exige_go`, así que las convertidas se reconocen por el `goal_id` de la foto y no por una marca en la base.
- **Dos decimales de por ciento** es la escala de la base. Simulado con las 99 metas, el precio objetivo se mueve como máximo 0.021 USD.
- **Pendientes y convertidas se distinguen por el `goal_id` de la foto del paso 1**, comparado con la meta vigente de `v_precio_goal_vigente`: pendiente es la que conserva el `goal_id` de la foto; si su vigente es otra, se salta y se lista. Una vigente distinta de la foto que no salió del lote se lista para revisar y no se toca. Repetir la herramienta no encuentra pendientes y no escribe nada, en `shadow` o en `live`.
- **El lote es todo o nada y se comprueba antes de escribir.** La herramienta exige cuenta nueva (`disponible`, con `envio_cobrado`) para todas las pendientes de las 99. Si falta una, no escribe ninguna meta y pide la salida segura: revertir el despliegue antes de la siguiente corrida de precios. Así nunca convive una meta vieja con una cuenta nueva. Recuperadas las cuentas con `refresh_estimacion.sh`, se repite el paso 5 y las 99 se convierten una sola vez.
- El aviso de salto mayor a 25 % de `precio_goal.py` compara `P*` con el precio actual. Como `P*` no cambia, solo puede saltar en metas que ya estaban lejos; la herramienta las lista para `--confirmar-salto`.
- La herramienta se borra en el Bloque D.

## Despliegue

Un solo PR de código, sin migración. Ventana del día, fuera de las horas sin despliegue y **entre dos corridas de precios**: la diaria es a las 13:10 UTC y las demás a las 15:10, 17:10, 19:10, 21:10 y 23:10.

| Paso | Qué se hace | Si falla |
|---|---|---|
| 1 | Foto de las 105 cuentas, las 99 metas con su `goal_id` y su `P*` | No se sigue |
| 2 | `desplegar.sh` y `checklist.sh` | Reversa normal del código |
| 3 | `python -m app.envio_muestras --platform amazon_us --canal fbm`, el mismo comando del cron | Las cuentas de US quedan `envio_sin_historia`; se corrige o se revierte |
| 4 | `refresh_estimacion.sh`, el mismo del cron | Igual que el 3 |
| 5 | Herramienta de metas, revisión del CSV y `precio_goal.py` | Todo o nada; si falta una cuenta nueva o una vigente no es la de la foto, no se escribe ninguna meta y se reversa antes de la siguiente corrida |
| 6 | Comparar `P*` antes y después de las 99 | Diferencia mayor a 0.05 USD: se revierte |

Entre el paso 2 y el 5 el motor de precios no corre. Aunque corriera, está en `shadow` y no cambia precios. La corrida empareja la meta vigente con la cuenta que da `leer_cuenta` sin comprobar que sean de la misma fórmula: por eso, si el paso 5 no puede escribir las 99, se reversa antes de la siguiente corrida y no se deja meta vieja con cuenta nueva.

**Reversa.** Código anterior con `rollback.sh`, luego las muestras de US con el código viejo (como la fila cambia, inserta otra en pesos), la estimación, y las metas viejas desde la foto del paso 1 con `precio_goal.py`. No se borra ninguna fila.

**Efecto esperado en la compuerta de precios.** El ingreso de US sube cerca de 25 % y el costo de envío cerca de 19 %. En la primera corrida, `medir_compuerta` puede retener los cambios de US por `insumo_sistemico`. Es lo correcto: nadie debe mover precios el día que cambia la cuenta. Al día siguiente compara contra las decisiones nuevas y se normaliza. No se libera a mano.

## Matriz de fallos

| Frontera | Nivel de medida | Falla de lectura o dato | Pieza vecina apagada | Cambio de día o reinicio | Prueba |
|---|---|---|---|---|---|
| Etiqueta y comisión de envío | Pedido, porque el costo es del paquete | Sin tasa de cambio en 3 días: el pedido no entra y se cuenta | Sin ingesta de `fx_rate`: no salen muestras nuevas y rige la última en dólares | La corrida es todo o nada; repetirla no duplica | B1, B2 |
| Envío cobrado | Pedido, del mismo registro de la venta | Sin desglose: el pedido no entra. Cero cobrado es un dato | Si contabilidad no actualiza, rige la última muestra | Igual | B1, B3 |
| Muestra hacia estimación | Producto, con la escalera actual | Muestra en pesos o sin cobro: `envio_sin_historia`, nunca cero | Si el job de muestras no corre, la última fila válida sirve, como hoy | Una cuenta vieja se reemplaza en la siguiente estimación | B4 |
| Cuenta hacia precio objetivo | Publicación | Componente ausente en una cuenta vieja de US: se lee como cobro cero y da el resultado viejo, coherente con la meta vieja | Estimación caída: la cuenta vence a las 48 h y el motor de precios no evalúa | Las metas cambian después de las cuentas, en una transacción | B5, B6 |
| Metas | Lote de las 99 | Sin cuenta nueva en alguna de las 99: no se escribe ninguna meta y se reversa antes de la siguiente corrida | `precio_goal.py` exige huella: si algo cambió entre mirar y aceptar, no escribe | Se puede repetir: pendiente es la que conserva el `goal_id` de la foto; la ya convertida se salta | B7 |
| Fees de Amazon | Publicación | Timeout, 429 o 500: `fee_no_disponible`, rige la cuenta anterior hasta 48 h. 401 o 403: igual y la corrida avisa. Sin cambio en este bloque | No aplica | No aplica | Las actuales |
| Promociones | Publicación | Sin cuenta: `sin_datos`, como hoy | No aplica | No aplica | B8 |

## Pruebas (rojo antes, verde después)

- **B1.** Muestra de punta a punta por `app.envio_muestras.main` con PostgreSQL: pedidos en pesos de días con tasas distintas dan la mediana en dólares con la tasa de cada día, no con la de hoy. Incluye fin de semana (usa la del viernes) y más de 3 días sin tasa (fuera y contado).
- **B2.** Una etiqueta que llega por dos caminos se cuenta una vez, y las reversas no cuentan.
- **B3.** Pedido sin desglose fuera; cobro cero dentro; varias líneas suman su cobro; costo y cobro salen de los mismos pedidos en las tres escalas.
- **B4.** Por `sembrar` real: muestra en pesos, sin cobro o ausente deja `envio_sin_historia`. Muestra completa da el ingreso con cobro y la retención sobre el total.
- **B5.** Propiedad sobre la fórmula: para una malla de costos, comisiones, metas, `d` y `E`, `margen_a_precio(precio_estrella(x)) = meta`. Numerador no positivo da `margen_imposible`.
- **B6.** Por `app.cli precio` con una cuenta de US con cobro: la decisión, su `m_actual` e `i_valor` coinciden con el cálculo a mano.
- **B7.** La herramienta conserva `P*` a menos de 0.05 USD, respeta la banda y se corre dos veces seguidas en `shadow`: la primera escribe las 99 (o ninguna si a alguna le falta cuenta nueva), la segunda no encuentra pendientes y no escribe nada, porque pendiente es la que conserva el `goal_id` de la foto y la marca no está en `go_literal`. Si falta una cuenta, no escribe ninguna meta; recuperada la cuenta antes del reintento, el reintento escribe las 99 una sola vez. Una vigente distinta de la foto que no salió del lote se lista y no se toca. Un cambio de costo del mismo día no se absorbe en la meta.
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
