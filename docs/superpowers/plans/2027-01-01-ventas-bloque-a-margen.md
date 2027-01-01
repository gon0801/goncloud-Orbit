# Ventas, costos y ganancias. Bloque A: el margen que usa el motor de pujas

**Objetivo.** Que el margen y la meta de ACoS salgan de la misma venta, sin contar lo que contabilidad ya borró, con una sola cuenta para el motor y Fábrica. Metas aprobadas por David el 2027-01-01: México 31.6 % y Estados Unidos 38 %.

**Alcance.** Puntos 1 a 6 del encargo. Los bloques B (estimación y precios de US), C (pantallas) y D (construcción) van en su propio plan. Nada de este bloque se integra ni se despliega antes de que la Etapa 2 del motor (PR #990) esté en producción y comprobada; el código parte de ese `master`.

**Reglas que no cambian.** El libro es append-only. Nada de constantes inventadas. No se tocan calendario ni reducción de temporada, modos, topes ni otra configuración. Ninguna escritura a plataformas ni a contabilidad. El repo es público: aquí solo hay porcentajes, conteos e identificadores internos.

## Hechos comprobados el 2027-01-01 (solo lectura)

| Hecho | Medida |
|---|---|
| Filas que contabilidad borró y Orbit conserva | 670 de 19,206: 536 comisiones provisionales (`fee_estimate`), 121 guías provisionales (`LabmanLabelPurchase`, 116 US y 5 MX) y 13 ventas canceladas (9 MX y 4 US) |
| Llaves de la fuente | 18,793 filas, todas con `dedupe_key`, ninguna repetida. Su `id` va en 31 millones: la fuente borra y reinserta, así que la guarda contra copias parciales es obligatoria |
| Precio del artículo en US | 541 de 541 ventas desde el 2026-02-20 traen `ItemPrice` en `raw_payload`, en USD. Orbit lo deja en NULL porque `_money_from_payload` exige la moneda del importe (MXN) |
| Precio del artículo en MX | 1,429 de 1,429, en MXN |
| Cargos positivos rechazados | 257. Se identifican 247 como reversa; los otros 10 no tienen pedido |
| Cadencia de la fuente, sin publicidad | Hueco máximo entre días con filas nuevas: MX 2 días, US 8, MeLi 6. Con toda la publicidad incluida, MeLi 1 |

Margen vigente recalculado con esa fuente. La primera fila reproduce la vista actual con tres decimales.

| Cuenta | MX | US | MeLi |
|---|---|---|---|
| Actual | 54.595 | 38.691 | 46.649 |
| Sin lo que contabilidad borró | 54.385 | 47.054 | 46.649 |
| Más las reversas | 54.813 | 47.489 | 48.233 |
| Sobre venta sin impuesto ni envío | **63.688** | **64.211** | no aplica |
| Fracción | 0.5 | 0.60 | |
| **Meta** | **31.84** | **38.53** | |

La fila de las reversas usa solo las identificadas, las que tienen pedido. Las únicas ventas de la ventana sin precio del artículo son las canceladas.

**Un hecho del código que condiciona el despliegue.** Si el margen se abstiene, la cascada no se queda sin meta: cae a `ads_target_acos_pct_<plataforma>`, hoy 20 en los dos mercados. Una falsa alarma de frescura bajaría pujas. Además, una meta que sube aplica de una vez; solo las bajadas caminan a 0.5 por ciclo.

## Diseño

### 1. Lo que la fuente borra deja de contar

Tabla nueva, append-only:

```sql
CREATE TYPE ledger_presencia AS ENUM ('ausente', 'presente');
CREATE TABLE ledger_presencia_evento (
    id              BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    ledger_event_id BIGINT NOT NULL REFERENCES ledger_event (id),
    estado          ledger_presencia NOT NULL,
    ingest_run_id   BIGINT NOT NULL REFERENCES ingest_run (id),
    observed_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (ledger_event_id, ingest_run_id)
);
```

- Sin filas, el evento está presente. Manda la fila de mayor `id`. Solo se escribe cuando el estado cambia: `ausente` si la llave falta en la copia y `presente` si vuelve.
- Vista `v_ledger_vigente`: `ledger_event` menos los eventos cuya última fila dice `ausente`. Mismas columnas que la tabla.
- **Todos los lectores de ventas y cargos** pasan a `v_ledger_vigente`: `envio_muestras.py`, `familias.py`, `meli_ads/ciclo.py` (las ventas, no su `max(observed_at)`), `pantalla_productos.py`, `precio/fuentes.py`, `v_ledger_cargo`, `v_contribucion_cobertura`, `v_contribucion_entidad`, `v_precio_venta_unidad`, `v_tacos` y las vistas de margen. Solo la ingesta sigue leyendo la tabla.
- `v_ledger_cargo` pierde su filtro especial de `fee_estimate`: las 536 provisionales ya salen por el mecanismo general. Condición para quitarlo: la comparación demuestra que no queda viva ninguna comisión provisional junto a su definitiva. Si queda alguna, el filtro se conserva y se dice.
- No se agrega ningún filtro para la guía.

**Guarda.** La corrida es todo o nada y se cierra `ok=false` con su motivo, sin insertar ni retirar, si:
- la copia no existe, está dañada, no trae la tabla o trae cero filas;
- alguna plataforma que tenía eventos vivos trae cero filas;
- en alguna plataforma las ausencias nuevas pasan de `max(50, 1 % de sus eventos vivos)`.

Medida de referencia: 670 ausencias acumuladas desde agosto, unas 200 al mes en total. El límite deja pasar la operación normal y detiene una copia recortada. Para la primera carga, `sync-ledger --ausencias-hasta 700` sube el límite de esa corrida y nada más; el valor queda en `skip_reason`. Es la misma salida si contabilidad hace algún día una limpieza legítima grande.

### 2. Reversas de comisión e impuesto

- Un positivo entra solo si es **reversa identificada**: `raw_payload.source` está en la lista cerrada `refund`, `fee_reversal`, `audit_backfill_jun10`, trae `order_id`, y ese pedido tiene en la misma copia un `refund` negativo.
- `ledger_event` gana `es_reversa BOOLEAN NOT NULL DEFAULT false`. `ledger_convencion_signos` pasa a: venta mayor que cero, y cargo menor o igual que cero **o** `es_reversa`. Una venta nunca es reversa.
- Lo demás se rechaza y se cuenta en `skip_reason` con su propio motivo: `positivo no identificado`. Hoy serían 10.
- Lo histórico entra solo: cada corrida lee la fuente completa.
- **Lectores que toman el cargo sin signo.** `envio_muestras.py` usa `abs(monto)`: una devolución de envío (hoy 40 filas) se sumaría como costo. Sus consultas excluyen `es_reversa` desde A1, porque la muestra mide lo que costó mandar el paquete. El implementador revisa a todos los lectores de cargos y lista en el PR cuál quiere el neto y cuál el costo.

### 3. La base de la venta

Tabla lateral append-only, porque una fila del libro no se edita:

```sql
CREATE TABLE ledger_venta_desglose (
    ledger_event_id BIGINT PRIMARY KEY REFERENCES ledger_event (id),
    articulo        money_amount NOT NULL,  -- venta sin impuesto ni envio
    envio_cobrado   money_amount NOT NULL,  -- lo que pago el cliente, sin su impuesto
    moneda          currency NOT NULL,      -- la del importe de la venta
    articulo_original, envio_cobrado_original money_amount NOT NULL,
    moneda_original currency NOT NULL,
    ingest_run_id   BIGINT NOT NULL REFERENCES ingest_run (id)
);
```

- **Fuente elegida: contabilidad.** Es el `OrderItem` de SP-API que ya viaja en `raw_payload`, con cobertura de 100 % en los dos mercados. No hace falta Finances ni deducir de la comisión. Hoy ninguna venta trae promoción, así que restarla no está comprobado contra el ACoS de Amazon: se prueba en P6 y se revisa cuando aparezca la primera.
- `articulo = importe × (ItemPrice − PromotionDiscount) / total de los ocho bloques`. El total y las reglas de moneda son los de `_original_de`, que se reutiliza. En MX el factor de moneda es 1 y da `item_price` exacto. En US el cociente lleva el cambio que ya usó contabilidad para ese pedido: no entra otra tasa.
- Solo `amazon_mx` y `amazon_us`. MeLi no tiene fila y su base es el importe, como hoy.
- `ItemPrice` es obligatorio. Los otros siete bloques pueden faltar y valen cero, como ya hace `_original_de`: Amazon omite los de envío cuando no hubo cobro (1,264 de 1,429 ventas de MX).
- Un bloque presente pero ilegible, monedas mezcladas o un total que no es positivo: no hay fila y la venta cuenta como falta de cobertura. Cuando el importe y los bloques están en la misma moneda, el total debe igualar al importe con tolerancia de un centavo; si no, tampoco hay fila.
- `envio_cobrado` se guarda ahora porque sale del mismo registro; lo usa el Bloque B.

### 4. Una sola cuenta

`v_margen_linea`, una fila por línea de venta vigente, sin ventana:

| Columna | Qué es |
|---|---|
| `platform, product_id, order_id, event_date, moneda` | identidad |
| `venta` | importe del libro, lo que entra arriba en la ganancia |
| `base` | `articulo` en Amazon, `venta` en MeLi, NULL si no hay desglose |
| `costo_vigente`, `costo_historico` | NULL si no hay costo en la misma moneda |
| `cargos` | cargos del pedido prorrateados por `venta` entre sus líneas cubiertas |
| `cargos_sin_tipo`, `monedas` | guardas actuales de tipo y de moneda |

- **Ganancia**: `venta + cargos + cargos sin pedido prorrateados − costo`. No cambia su regla.
- **Margen** = ganancia / `base`. El mismo número alimenta la meta y el punto de equilibrio (`economia.plataforma.equilibrio_acos_pct`): los dos salen de la vista, así que `politica.py` no cambia.
- **Cobertura** = `venta` de las líneas con costo **y** base, entre la `venta` total. Con menos de 95 % no hay margen, como hoy.
- `v_target_margen_plataforma`, `v_margen_producto` y `v_margen_familia` quedan como agregados de esa vista, cada una con su ventana y sus mínimos actuales. `v_economia_producto` lee de `v_margen_producto`. Se conservan los nombres de columna que lee el código.
- `v_margen_plataforma` se borra: no tiene lectores en `app/` ni en `tools/`.
- Fábrica lee `margen_vigente_pct` y deja de usar el histórico (`fabrica_datos.py`, `fabrica_web.py`).
- Los tres traductores por posición (`cycle_target._lee_familias_ciclo`, `economia_revalidacion_io._medicion`, `productos_io`) usan `goals.medicion_desde_fila` con `dict_row`.

### 5. Cuenta y fracción entran juntas

La cuenta vive en vistas y la fracción en `config_version`, las dos en la misma base. **Una sola migración, en una sola transacción**, recrea las vistas e inserta la configuración nueva. `desplegar.sh` ya envuelve cada migración en una transacción, y la 0091 es precedente de insertar configuración desde ahí.

Dentro de esa transacción, en este orden:
1. Toma el candado `pg_advisory_xact_lock(hashtext('config_version'))`, el mismo de `guarda_config`, para no pisar una edición desde la pantalla.
2. Aborta si las fracciones vigentes no son 0.5 y 0.8.
3. Recrea las vistas con sus permisos y comentarios.
4. Lee las vistas nuevas y calcula las metas. **Aborta todo** si falta un margen, si MX queda fuera de 30 a 33 o si US queda fuera de 37 a 39 con su fracción.
5. Inserta la configuración vigente completa con `ads_target_fraccion_margen_amazon_us` en 0.60 y la etiqueta del cambio.

**Base nueva.** `tests/helpers/pg.py` y el arranque local aplican todas las migraciones sobre una base vacía, sin ventas ni márgenes. La 0118 distingue los dos casos con un hecho que producción nunca cumple: `ledger_event` sin ninguna fila. En ese caso solo instala las vistas: no exige fracciones previas ni márgenes y no inserta configuración. Con una sola fila en el libro rigen todas las guardas. Su reversa usa la misma regla.

| Momento de una caída | Qué lee el siguiente ciclo |
|---|---|
| Antes del commit | Cuenta vieja y 0.8 |
| Después del commit, con el código anterior | Cuenta nueva y 0.60: el código viejo lee los mismos nombres de columna |
| Después del commit, con el código nuevo | Cuenta nueva y 0.60 |

La fracción se calcula con los datos del día. Si US queda fuera de 38 ± 1 solo por datos nuevos, se ajusta a dos decimales entre 0.55 y 0.65. Si hace falta salir de ahí, o MX cae fuera de su rango, hay un error y no se despliega.

**Reversa.** Una transacción que devuelve las vistas anteriores e inserta otra configuración con 0.8. `rollback.sh` la corre sola. Las tablas de los pasos 1 a 3 se quedan: sin las vistas nuevas no cambian ningún margen. Si la fracción vigente ya no es la que puso este bloque, la reversa aborta en lugar de pisar una decisión de David.

### 6. Frescura del dato, no de la lectura

- `ledger_copia`, append-only: por corrida y grupo contable, filas leídas y `max(created_at)` de la fuente.
- Dos grupos: **Amazon** (MX y US juntos, sin publicidad) y **MeLi** (todas sus filas). Por plataforma suelta, US daría falsas alarmas: tuvo un hueco de 8 días y cuatro de 3. Con el grupo, el hueco máximo de Amazon fue de 2 días y el umbral actual es 3.
- `ledger_fresco_at` de las vistas pasa a ser el `max(created_at)` de la última corrida `ok` de su grupo. `MARGEN_RANCIO_DIAS` no cambia.
- `leer_origen` corre dentro de la corrida ya abierta: toda falla deja `ingest_run` con su motivo. Hoy la copia inexistente o dañada no deja rastro.
- Límite aceptado: si se detiene solo una de las dos cuentas de Amazon, la otra la mantiene fresca.

## Despliegue: un bloque en dos pasos seguidos

`desplegar.sh` aplica las migraciones antes que el código, y la cuenta nueva necesita datos que solo escribe el código nuevo. Por eso:

| Paso | PR | Contenido | Efecto en la meta |
|---|---|---|---|
| A1 | ingesta | Tablas, `es_reversa`, `v_ledger_vigente`, código de ingesta | Ninguno: las reversas entran con `es_reversa`, y `v_ledger_cargo` las excluye hasta A2 |
| Carga | | `sync-ledger --ausencias-hasta 700`, y comprobar 670 ausencias, 247 reversas y desglose de 100 % | Ninguno |
| A2 | cuenta | Vistas, lectores, traductores, Fábrica y fracción | Entra todo junto |

Los dos pasos van el mismo día, entre ventanas prohibidas y sin un ciclo en medio de A2. Si un ciclo cae entre A1 y A2, decide con la cuenta vieja completa.

## Matriz de fallos

| Frontera | Nivel de la medida | Timeout, 429/500, 401/403, vacío o incompleto | Pieza vecina apagada o con falla | Cambio de modo, cierre del día o reinicio a la mitad | Prueba |
|---|---|---|---|---|---|
| Copia de contabilidad a la ingesta | Plataforma: una fuente parcial suele faltar por cuenta | Es un archivo local, sin HTTP. Vacía, dañada, sin tabla o recortada: `ok=false` con motivo, nada escrito. El día siguiente reintenta | Si contabilidad se detiene, el grupo deja de avanzar y a los 3 días el margen se abstiene | Una transacción: cortada, no deja nada. La siguiente completa | P1, P2, P3 |
| Ausencias y reapariciones | Evento por llave | Ausencias por encima del límite: se detiene y avisa. No se marca nada como perdido | El libro sigue intacto; las vistas leen el último estado | Repetir la misma copia no escribe filas nuevas | P1, P4 |
| Reversas | Cargo con su pedido | Positivo sin identificar: se rechaza y se cuenta | Si el reembolso del pedido llega otro día, la reversa entra ese día | Idempotente por llave | P5 |
| Base de la venta | Línea de venta | Bloque ausente o monedas mezcladas: sin desglose, cuenta contra la cobertura | Bajo 95 %, el margen se abstiene y rige la cascada actual | La siguiente corrida llena lo que falte | P6 |
| Vistas de margen al motor | Plataforma y familia por ciclo, producto por producto | Consulta fallida: el ciclo cierra como hoy, sin decidir con un número parcial | Sin margen: cascada actual | El ciclo congela la meta al empezar; una migración a la mitad no lo toca | P7, P8 |
| Cuenta y fracción | Las dos juntas, por base de datos | No hay red | Si otra persona edita la configuración, el candado ordena las dos escrituras | Todo o nada en una transacción, igual en la reversa | P9, P10 |
| Cola de pausas ya en espera | Decisión | Sin cambio | La revalidación usa el margen vigente del momento | Una pausa que ya no procede se descarta con su motivo; no queda trabada | P8 |
| Regreso de temporada 2027-02-08 | Hoja | Sin cambio | Sin margen no se adelanta el regreso | La reducción y su techo no dependen de la meta; se mide con fecha simulada | P11 |

## Pruebas

Cada una se entrega con su salida en rojo antes y verde después. Las de punta a punta entran por `app.ledger.sync_ledger` y por `app.cycle` con PostgreSQL 16 propio.

- **P1.** Provisional que pasa a definitiva y venta que se cancela: el margen del segundo día es el de la fuente. La llave reaparece y vuelve a contar.
- **P2.** Copia vacía, dañada, sin tabla, con una plataforma en cero y recortada 2 %: cada una deja `ingest_run` con su motivo, cero filas nuevas y la frescura sin renovar.
- **P3.** Corte a la mitad: cero filas a medias y el reintento completa.
- **P4.** La misma copia dos veces: cero filas nuevas en las cuatro tablas.
- **P5.** Una devolución de envío no cambia la muestra de costo de envío. Las tres fuentes identificadas entran con su signo; sin pedido, sin reembolso o con fuente desconocida se rechazan y se cuentan. Una venta con `es_reversa` viola la base.
- **P6.** Sin bloques de envío (vale cero), sin `ItemPrice` (sin desglose), bloque ilegible, total distinto del importe en la misma moneda, US en dólares con importe en pesos, promoción, envío con descuento, moneda mezclada y total cero.
- **P7.** Cuenta a mano de un pedido de dos productos, con envío cobrado: margen de plataforma, producto y familia. Motor y Fábrica dan el mismo número para el mismo producto. MeLi solo cambia por las reversas.
- **P8.** Un ciclo real de prueba en MX y en US con la cuenta nueva: meta, equilibrio y decisiones esperadas.
- **P9.** Sobre una base vacía, la cadena completa de migraciones termina, deja las vistas y no inserta configuración; ida, reversa e ida también. Con datos, la migración aborta entera con fracción vigente distinta, con cobertura de base de 90 % y con meta fuera de rango: vistas y configuración quedan como estaban.
- **P10.** Ida, reversa e ida otra vez en una copia del esquema de producción: definición de vistas, permisos y configuración iguales byte por byte.
- **P11.** La comparación de abajo con fecha 2027-02-08.

**Comparación vieja contra nueva con datos de producción** (solo SELECT, sin cliente de Amazon). Se extiende `tests/identidad/`: la base corre con las vistas de hoy, y la nueva con las vistas y la fracción nuevas en una copia local de las tablas que lee el motor. Mismo reloj para las dos, hoy y 2027-02-08, MX y US. Entrega margen y meta por plataforma, familia y producto, y cada decisión que cambia con su motivo. Condiciones de paso:
- Plataforma: MX de 30 a 33 y US de 37 a 39.
- Ninguna hoja en temporada baja sube por encima del techo de su reducción.
- El regreso del 2027-02-08 no manda ninguna puja mayor que la que daría la cuenta vieja, salvo que la explique la meta nueva con su motivo.
- Cada decisión que cambia se explica por la meta o por el equilibrio. Una sin explicación detiene el bloque.

Antes de A2, un cálculo con SQL propio y distinto al de las vistas reproduce los márgenes con una diferencia menor que 0.01 puntos.

## Trabajo por partes

Cada parte es una tarea chica para el implementador, con su prueba.

| Parte | Archivos | Qué sale | Líneas netas estimadas |
|---|---|---|---|
| A1.1 | migración 0117 y su reversa | nada | +150 SQL |
| A1.2 | `ledger_plan.py`: reversas y desglose | rechazo general de positivos | +45 |
| A1.3 | `ledger.py`: copia, guarda, ausencias y frescura | dos de los tres `INSERT` y sus búsquedas, que ninguna fila usa: las 19,206 tienen llave | +20 |
| A2.1 | migración 0118 y su reversa: `v_margen_linea`, agregados, fracción | cuatro copias de la cuenta, `v_margen_plataforma`, el filtro de `fee_estimate` | −330 SQL en las vistas vigentes |
| A2.2 | lectores de `v_ledger_vigente`, traductores, Fábrica | tres traductores por posición | −35 |
| A2.3 | extensión de `tests/identidad/` | nada | pruebas |

La reversa de 0118 repite las vistas de hoy para poder volver; no cuenta como código vivo.

## Comprobación en producción

1. Después de la carga de A1: conteos de ausencias, reversas y desglose, y margen del motor sin cambio.
2. Después de A2: márgenes y metas de las vistas contra el SQL propio, `config_version` nueva y las 24 pantallas en 200.
3. Primer ciclo real de MX y US, cuando sus notas ya traen `apply`: meta guardada, decisiones y envíos confirmados, sin intentos repetidos ni huérfanas nuevas. El estado `done` se escribe antes de terminar los envíos y no basta.
4. Si algo no cuadra, `rollback.sh` devuelve cuenta y fracción juntas.

## Fuera de este bloque

Atribución por ASIN, metas de precios de US, envío en dólares, pantallas y la segunda regla de vigencia de la estimación: bloques B, C y D. El reparto del ISR que llega en bultos no cambia.
