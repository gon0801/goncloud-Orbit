# MELI ADS 01: redespliegue, corridas reales y propuestas en `shadow` (2026-11-29)

Bloque: despliegue de `69a06c1b` en `goncloud` (que incluye la correccion
`metrics=` de Product Ads v2), corridas reales de backfill y diaria, y el ciclo
de propuestas en modo `shadow`. **No se encendio `live`** (el modo vigente es
`shadow` y hay **0 filas con `live`**). No se activaron avisos de Telegram por
propuestas.

Resultado en una linea: **redespliegue y checklist en verde sobre `69a06c1b`,
backfill de 60 dias y corrida diaria `ok=true` con datos reales, `cost NULL = 0`,
conciliacion anuncio vs campana exacta, `79` anuncios y `4` campanas en la foto
actual, y `1` propuesta abierta de practica en `shadow` (pausar fuga 30d) mas
`4` ganadoras detenidas detectadas en el bloque informativo y bloqueadas por
`sin_stock`.**

## 0. Antecedente (intento previo, 2026-11-29)

- La corrida anterior desplego `33249889` y dejo el modo en `shadow`, pero el
  backfill y la corrida diaria **fallaron con HTTP 400** de la API real:
  `{"error":"BAD_REQUEST","message":"The [metrics] field is required if you request aggregation","status":400}`.
- Causa: `app/meli_ads/fuente.py` pedia `ads/search` y `campaigns/search` sin
  `metrics=`. Las dos corridas quedaron selladas `ok=false`, `rows_written=0`
  (ids `2054` backfill y `2055` diaria), sin metricas ni foto.
- Correccion en PR aparte (ya integrada en `master` = `69a06c1b`):
  `metrics=` real en `campanas()` y `anuncios()`, y `400` tratado como no
  transitorio. Este documento es la evidencia del redespliegue de esa correccion.

## 1. Despliegue de `69a06c1b`

| Dato | Valor |
|---|---|
| SHA desplegado | `69a06c1b6ec8057ce9b06683cf01902383fc955c` |
| SHA previo | `33249889bffdd2fda089849715b5ea4d8b615d9c` |
| Receta | `tools/despliegue/desplegar.sh` + `tools/despliegue/checklist.sh` con `MOTOR_SHA` |
| Respaldo | `despliegue/predeploy-20261129-121709` |
| Salida | `DESPLEGAR_RC=0`, `CHECKLIST_RC=0`, `== CHECKLIST VERDE 69a06c1b...` |
| Diario (`despliegue/ultimo.env`) | `ESTADO=desplegado` y luego `ESTADO=verificado` |
| Contenedor | `orbit-app-1` recreado (`Recreated`/`Started`), sano |
| `/health` | `200` |
| `despliegue/sha` | `69a06c1b6ec8057ce9b06683cf01902383fc955c` |
| Cron | `35 13 * * *` para `meli-ads:detalle` en el crontab de `gon` (linea 84), sin cambios |
| `refresh_estimacion.sh` | igual al de `tools/` del SHA |
| Interruptores | `ninguna clave cambia` |

Nota operativa (Git Bash en Windows): se ejecuto con `unset OPENCODE_CONFIG_CONTENT`
antes del script para evitar `xargs: environment is too large for exec`. El
redespliegue fue monotono: `33249889` no contenia `69a06c1b`, se respaldo, se
verificaron las migraciones `0076..0106` (todas `OK ... aplicada`, incluida
`0106_meli_ads_01.sql`), se reemplazo el codigo y se recreo el contenedor.

## 2. Migración `0106` y permisos reales

Sonda exacta de la cabecera de `migrations/0106_meli_ads_01.sql` (re-medida tras
`69a06c1b`):

```
t
```

Login real por rol en transaccion `READ ONLY` (sin mutar nada), con los datos ya
cargados por las corridas de la seccion 3:

| Rol | Consulta | Resultado |
|---|---|---|
| `orbit_ingest` | `SELECT count(*) FROM meli_ads_campana_obs` | 240 filas, sin error |
| `orbit_decide` | `SELECT count(*) FROM v_meli_ads_campana_latest` | 240 filas, sin error |
| `orbit_read` | `SELECT count(*) FROM v_meli_ads_anuncio_estado_actual` | 79 filas, sin error |
| `orbit_admin` | `SELECT count(*) FROM meli_ads_propuesta` | 1 fila, sin error |

Matriz `has_table_privilege` (mascara `S`=SELECT `I`=INSERT `U`=UPDATE
`D`=DELETE `T`=TRUNCATE, `-` = sin permiso), medida con los grupos `app_*`:

| Tabla / vista | `ingest` | `decide` | `read` | `admin` |
|---|---|---|---|---|
| `meli_ads_campana_obs` | `SI---` | `S----` | `S----` | `S----` |
| `meli_ads_anuncio_obs` | `SI---` | `S----` | `S----` | `S----` |
| `meli_ads_campana_estado_obs` | `SI---` | `S----` | `S----` | `S----` |
| `meli_ads_anuncio_estado_obs` | `SI---` | `S----` | `S----` | `S----` |
| `meli_ads_evaluacion` | `S----` | `SI---` | `S----` | `S----` |
| `meli_ads_propuesta` | `S----` | `SIU--` | `S----` | `S-U--` |
| `v_meli_ads_campana_latest` | `S----` | `S----` | `S----` | `S----` |
| `v_meli_ads_anuncio_latest` | `S----` | `S----` | `S----` | `S----` |
| `v_meli_ads_campana_estado_actual` | `S----` | `S----` | `S----` | `S----` |
| `v_meli_ads_anuncio_estado_actual` | `S----` | `S----` | `S----` | `S----` |

`UPDATE`/`DELETE`/`TRUNCATE` en las tablas append-only no aparecen en ningun
rol; `live` no arranca por esta via. Esta es la evidencia que el plan exige
archivar en esta carpeta antes de `live`.

## 3. Corridas reales en `shadow` (`orbit-app-1`)

Modo confirmado **antes** de las corridas: `config_version` `id=77`,
`meli_ads_propuestas_modo = shadow`.

### 3.1 Backfill de 60 dias

```
docker exec orbit-app-1 python -m app.cli ingest meli-ads-detalle --backfill-dias 60
== Ingesta de MeLi Ads (meli_ads_backfill) ==
run_id=2056 ok=True fecha_corte=2026-11-28 desde=2026-09-30
metricas: campana=240 anuncio=4740 escritas=4980 saltadas=0 foto=0
```

### 3.2 Corrida diaria

```
docker exec orbit-app-1 python -m app.cli ingest meli-ads-detalle
== Ingesta de MeLi Ads (meli_ads_detalle) ==
run_id=2057 ok=True fecha_corte=2026-11-28 desde=2026-11-22
metricas: campana=28 anuncio=553 escritas=83 saltadas=581 foto=83
```

`foto=83` = `4` campanas + `79` anuncios de la foto de estado actual.

### 3.3 Evaluacion de propuestas

```
docker exec orbit-app-1 python -m app.cli meli-ads-evaluar
== Propuestas de Mercado Libre Ads (modo shadow) ==
fecha_corte=2026-11-28 evaluacion_id=1
propuestas=1 cierres=0 mediciones_14d=0
```

### 3.4 `ingest_run` reales (solo lectura)

| id | source | ok | rows_written | rows_skipped | inicio UTC | seg | motivo |
|---|---|---|---|---|---|---|---|
| 2057 | `meli_ads_detalle` | true | 83 | 581 | 2026-11-29 12:23:24 | 4.9 | `581x huella igual a la vigente` |
| 2056 | `meli_ads_backfill` | true | 4980 | 0 | 2026-11-29 12:22:16 | 34.9 | — |
| 2055 | `meli_ads_detalle` | false | 0 | 0 | 2026-11-29 11:48:21 | 31.2 | `ads/search` 400 (previo a la correccion) |
| 2054 | `meli_ads_backfill` | false | 0 | 0 | 2026-11-29 11:43:52 | 31.2 | `ads/search` 400 (previo a la correccion) |

## 4. Datos reales escritos: filas, rango y `cost NULL`

| Tabla | Filas | Entidades | Desde | Hasta | `cost IS NULL` |
|---|---|---|---|---|---|
| `meli_ads_campana_obs` | 240 | 4 campanas | 2026-09-30 | 2026-11-28 | **0** |
| `meli_ads_anuncio_obs` | 4740 | 79 anuncios | 2026-09-30 | 2026-11-28 | **0** |

`240 = 4 campanas x 60 dias` y `4740 = 79 anuncios x 60 dias`: el backfill
cubre exactamente la ventana de 60 dias con **cero** `cost` nulo. Sonda 1 del
plan (antes no evaluable) queda **cerrada con datos reales**.

### 4.1 Conciliacion `SUM(anuncio)` vs `SUM(campana)` (vistas `*_latest`)

Dias recientes (diferencia exacta 0):

| Dia | `SUM(anuncio.cost)` | `SUM(campana.cost)` | Diferencia |
|---|---|---|---|
| 2026-11-28 | 932.90 | 932.90 | 0.0000 |
| 2026-11-27 | 875.09 | 875.09 | 0.0000 |
| 2026-11-26 | 877.03 | 877.03 | 0.0000 |
| 2026-11-25 | 802.13 | 802.13 | 0.0000 |
| 2026-11-24 | 676.10 | 676.10 | 0.0000 |
| 2026-11-23 | 707.31 | 707.31 | 0.0000 |

Total de la ventana 60 dias:

| Fuente | `cost` | `total_amount` |
|---|---|---|
| `SUM(anuncio)` | 41629.4500 | 180179.1700 |
| `SUM(campana)` | 41629.4500 | 180179.1700 |

Conciliacion exacta en `cost` y en `total_amount` sobre los 60 dias.

## 5. Foto de estado actual: `4` campanas y `79` anuncios reales

`v_meli_ads_campana_estado_actual` = **4** filas;
`v_meli_ads_anuncio_estado_actual` = **79** filas (confirma el total real de la
API).

### 5.1 Campanas

| `campaign_id` | `status` | `budget` | `acos_target` |
|---|---|---|---|
| 356150383 | active | 468.00 | 28.57 |
| 356150418 | active | 240.00 | 22.22 |
| 356150422 | paused | 216.00 | 44.44 |
| 357537065 | paused | 301.00 | 21.98 |

### 5.2 Anuncios por `ad_status` / `status_raw` (total 79)

| `ad_status` | `status_raw` | Anuncios |
|---|---|---|
| paused | P | 30 |
| idle | I | 21 |
| hold | S | 9 |
| hold | M | 8 |
| active | A | 5 |
| deleted | E | 3 |
| hold | G | 3 |
| **Total** | | **79** |

Los `3` `deleted` siguen llegando por `ads/search`, asi que la conciliacion por
anuncio los incluye y no se rompe por esa via (montos cuadran, ver 4.1).

## 6. Propuestas de practica generadas en `shadow`

`meli_ads_evaluacion` (modo `shadow`): **1** fila.

| id | fecha_corte | politica | decidida (UTC) |
|---|---|---|---|
| 1 | 2026-11-28 | `meli_ads_v1` | 2026-11-29 12:23:58 |

`meli_ads_propuesta` abiertas en `shadow`: **1**.

| tipo | nivel | entidad | dinero en juego | resumen |
|---|---|---|---|---|
| `pausar_fuga_30d` | item | `MLM2735443771` | $535.88 MXN | $535.88 MXN y 367 clics en 30 dias con $0 ventas confirmado contra el API (`ventas_60d = 2489.00`, `ad_status = active`). |

Por tipo/nivel/estado: solo `pausar_fuga_30d item abierta = 1`. Cero propuestas
`live` (solo existe `shadow = 1`).

### 6.1 Ganadoras detenidas detectadas (bloque informativo, no propuestas)

El `resultado` trae un bloque informativo aparte, `bloqueos`, que alimenta
`_ganadoras_detenidas`: anuncios en `hold` con ventas (`ventas_30d >= 1000`).
Registra **4** casos con `causa = sin_stock` (vendieron en el historico, catalogo
`paused`, `stock = 0`):

| item | ventas_30d | stock | titulo |
|---|---|---|---|
| `MLM1890605671` | 17590.54 | 0 | Arras Matrimoniales Plateadas Plata .999 13 Piezas Boda |
| `MLM5164542994` | 9008.88 | 0 | Arras Matrimoniales Baño Oro 24k Set 13 Piezas Boda Premium Sello Cristiano |
| `MLM3010335544` | 6923.00 | 0 | Arras Matrimoniales Plateadas Baño Plata .999 13 Piezas Set |
| `MLM5164542984` | 5884.55 | 0 | Arras Matrimoniales Baño Oro 24k Set 13 Piezas Boda Premium Centenario |

Estos 4 **no salen de `incluir_publicacion`**: esa regla solo mira anuncios en
`paused`/`idle` y descarta los `hold` con motivo `anuncio_no_detenido` (por eso
en `motivos` aparecen como `incluir_publicacion:... = anuncio_no_detenido`). El
bloque `_ganadoras_detenidas` es informativo: no se convierte en propuesta
porque reponer stock no es una accion de Ads. `cierres = 0` y `mediciones_14d = 0`.

### 6.2 Distribucion de motivos por regla (resumen)

| regla | motivo dominante | n |
|---|---|---|
| `pausar_fuga_30d` | `anuncio_no_activo` | 74 |
| `ajustar_acos_margen` | `anuncio_no_activo` | 74 |
| `incluir_publicacion` | `sin_ventas_90d` / `anuncio_no_detenido` | 33 / 28 |
| `subir_presupuesto` | `campana_no_activa` / `no_topa_presupuesto` | 2 / 1 |

El ciclo evaluo las 4 reglas sobre 79 anuncios y 4 campanas sin inventar
propuestas: solo `MLM2735443771` cumplio `pausar_fuga_30d` (anuncio `active`,
367 clics y gasto con `$0` ventas en 30 dias, confirmado con
`total_amount_30d_api = 0`). El `ventas_60d = 2489.00` es solo contexto para el
dueno (la publicacion vendio en el pasado); la regla no lo usa como requisito ni
como respaldo.

## 7. Superficie (`/cortes` y `/api/dashboard/chrome`)

| Ruta | HTTP | Detalle |
|---|---|---|
| `GET /cortes` | 200 | pantalla responde |
| `GET /api/dashboard/chrome` | 200 | `propuestas = {"live": 11, "shadow": 0, "meli": null}` |

Amazon intacto: `plataformas` trae `amazon_us` y `amazon_mx`, ambos con ultimo
ciclo `live`/`done` (9 y 0 decisiones). `/api/dashboard/cortes` devuelve 11
items (10 `amazon_us` + 1 `amazon_mx`). `propuestas.meli` es `null`, que es lo
que exige `shadow` (la pantalla no inventa un cero que parezca "nada pendiente").

## 8. Modo y configuracion: `shadow`, cero `live`

| Comprobacion | Valor |
|---|---|
| Modo vigente (`config_version` ultima fila, id=77) | `shadow` |
| Filas con `meli_ads_propuestas_modo = 'live'` | **0** |
| Filas con `meli_ads_propuestas_modo = 'shadow'` | 1 |
| Propuestas en `meli_ads_propuesta` con `modo = 'live'` | **0** |
| Propuestas en `meli_ads_propuesta` con `modo = 'shadow'` | 1 |

`live` sigue apagado y sin encender: no se corrio `meli-ads-modo --modo live`.

## 9. Las 4 sondas obligatorias (actualizadas con datos reales)

### Sonda 1: permisos + eliminados + conciliacion + API real

- Permisos: la sonda `0106` y el login real de los 4 roles (`orbit_ingest`,
  `orbit_decide`, `orbit_read`, `orbit_admin`) con su matriz
  `has_table_privilege` estan en la **seccion 2** de este mismo archivo
  (re-medidos tras `69a06c1b`).
- **Anuncio eliminado en `ads/search`: si aparece.** Foto actual: `deleted = 3`
  (`status_raw E`), y `ads/search` devuelve los 79 con `active=5`, `deleted=3`,
  `hold=20` (S9/M8/G3), `idle=21`, `paused=30`.
- Conciliacion `SUM(anuncio)` vs `SUM(campana)`: **0.0000** de diferencia por
  dia y totales exactos en `cost` y `total_amount` sobre 60 dias (seccion 4.1).
- `cost NULL`: **0 filas** en ambas tablas (seccion 4).
- Anuncios en `v_meli_ads_anuncio_estado_actual`: **79** (real), campanas **4**.

### Sonda 2: huso horario de `date_from`/`date_to` para `MLM`

Sin cambios respecto al analisis del intento previo (la correccion no toca
fechas): `cost(D-1)+cost(D)` es aditivo, y la fraccion de gasto del dia en
curso a media manana cae del lado del cubo `America/Mexico_City` (no UTC). La
ingesta pide `date_from = date_to = D` con `D` en `America/Mexico_City`.

### Sonda 3: ventas 90d / `ledger_event_atribucion`

Sin cambios: 226 ventas MeLi en 90d, todas con atribucion `meli`; 51 candidatas
reales de `incluir_publicacion`. Con datos ya escritos, `incluir_publicacion`
evaluo 79 anuncios y no propuso ninguno (motivos: `sin_ventas_90d`,
`anuncio_no_detenido`, `margen_publicacion_no_disponible`, `stock_bajo`).

### Sonda 4: ganadoras detenidas / `status_raw` vs stock

De los **20** anuncios en `hold` (`status_raw` S9/M8/G3), el bloque informativo
`_ganadoras_detenidas` detecta **4** ganadoras con ventas y `stock = 0` como
`bloqueos` (`sin_stock`); `incluir_publicacion` no las propone (las descarta con
`anuncio_no_detenido`). El `hold` no es desfase horario entre la foto de catalogo
(`11:30 UTC`) y el cron de MeLi Ads (`13:35 UTC`): es restriccion real de
catalogo/stock.

## 10. Lo que falta para cerrar el bloque

1. Revisar con el dueno la propuesta de practica `pausar_fuga_30d` de
   `MLM2735443771` (y las 4 ganadoras bloqueadas por `sin_stock`) **antes** de
   cualquier `live`. Este PR no enciende `live`.
2. Dejar correr el cron diario `35 13 * * *` y comparar la siguiente corrida
   contra esta linea base.
3. Cualquier `shadow -> live` es decision explicita del dueno por
   `meli-ads-modo`; queda fuera de este bloque.

`live` sigue prohibido y sin encender: modo vigente `shadow`, **0 filas con
`live`**.
