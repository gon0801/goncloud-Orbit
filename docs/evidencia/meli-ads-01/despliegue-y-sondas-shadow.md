# MELI ADS 01: despliegue controlado y sondas en `shadow` (2026-11-29)

Bloque: despliegue de `33249889` en `goncloud`, migración `0106`, modo final
`shadow` y las 4 sondas obligatorias del plan. **No se encendió `live`** (el
modo vigente es `shadow`, nunca hubo una fila con `live`).

Resultado en una línea: **despliegue y migración en verde, modo `shadow`
sellado, 4 sondas con evidencia real; el backfill y la corrida diaria quedan
bloqueados por un `400` de la API real (`ads/search` exige `metrics=`).** No se
parcheó nada en el servidor: la corrección va en un PR aparte.

## 1. Despliegue

| Dato | Valor |
|---|---|
| SHA desplegado | `33249889bffdd2fda089849715b5ea4d8b615d9c` |
| SHA previo | `05c72d38cf8d90b872ecf4440d5ea72499117a25` |
| Receta | `tools/despliegue/desplegar.sh` + `tools/despliegue/checklist.sh` con `MOTOR_SHA` |
| Diario (`despliegue/ultimo.env`) | `MIGRACION=0106_meli_ads_01.sql`, `CRON=orbit`, `ESTADO=desplegado` y luego `ESTADO=verificado` |
| Checklist | `== CHECKLIST VERDE 33249889...` (36 OK, 0 fallas) |
| Contenedor | `orbit-app-1` recreado, `Up`, `/health` = `200` |
| Cron | `35 13 * * *` con `flock` + `cron-avisa` para `meli-ads:detalle`, instalado en el crontab de `gon` (líneas 83-84) |
| `refresh_estimacion.sh` | igual al de `tools/` del SHA |

El `md5` del código en el servidor coincidió con el `git archive` del SHA
(343 archivos) y `/mnt/data/appdata/orbit/despliegue/sha` quedó en
`33249889bffdd2fda089849715b5ea4d8b615d9c`.

### Nota operativa del primer intento

La primera corrida aplicó `0106` y abortó en el paso (5) **en el cliente
Windows, no en el servidor**:

```
== (5) codigo de 33249889bffdd2fda089849715b5ea4d8b615d9c
xargs: environment is too large for exec
DESPLEGAR_RC=1
```

Causa: el bloque de variables de entorno de Git Bash en Windows superaba el
límite de `exec` de Cygwin (`OPENCODE_CONFIG_CONTENT` solo pesa 27 KB de los
30.9 KB totales), y el paso de `md5` local usa `xargs -0 md5sum`. El diario
quedó con `MIGRACION=0106` anotada y `CODIGO=predeploy-20261129-113145`.

Se reanudó la **misma** corrida (`MOTOR_SHA` igual, `sha` de producción todavía
en el previo) después de quitar esa variable del entorno; el script reconoció
`reanudo la corrida`, saltó el respaldo ya hecho, vio `0106` aplicada y terminó
en `== DESPLEGADO ...`. Producción quedó consistente: no hubo código ni `sha`
a medias.

## 2. Migración `0106` y permisos reales

Sonda exacta de la cabecera de `migrations/0106_meli_ads_01.sql`:

```
t
```

Login real por rol (transacción `READ ONLY`, sin mutar nada):

| Rol | Consulta | Resultado |
|---|---|---|
| `orbit_ingest` | `SELECT count(*) FROM meli_ads_campana_obs` | 0 filas, sin error |
| `orbit_decide` | `SELECT count(*) FROM v_meli_ads_campana_latest` | 0 filas, sin error |
| `orbit_read` | `SELECT count(*) FROM v_meli_ads_anuncio_estado_actual` | 0 filas, sin error |
| `orbit_admin` | `SELECT count(*) FROM meli_ads_propuesta` | 0 filas, sin error |

Matriz `has_table_privilege` (máscara `S`=SELECT `I`=INSERT `U`=UPDATE
`D`=DELETE `T`=TRUNCATE, `-` = sin permiso), idéntica para el rol LOGIN y su
grupo `app_*`:

| Tabla / vista | `ingest` | `decide` | `read` | `admin` |
|---|---|---|---|---|
| `meli_ads_campana_obs` | `SI---` | `S----` | `S----` | `S----` |
| `meli_ads_anuncio_obs` | `SI---` | `S----` | `S----` | `S----` |
| `meli_ads_campana_estado_obs` | `SI---` | `S----` | `S----` | `S----` |
| `meli_ads_anuncio_estado_obs` | `SI---` | `S----` | `S----` | `S----` |
| `meli_ads_evaluacion` | `S----` | `SI---` | `S----` | `SI---` |
| `meli_ads_propuesta` | `S----` | `SIU--` | `S----` | `S-U--` |
| `v_meli_ads_campana_latest` | `S----` | `S----` | `S----` | `S----` |
| `v_meli_ads_anuncio_latest` | `S----` | `S----` | `S----` | `S----` |
| `v_meli_ads_campana_estado_actual` | `S----` | `S----` | `S----` | `S----` |
| `v_meli_ads_anuncio_estado_actual` | `S----` | `S----` | `S----` | `S----` |

`UPDATE`/`DELETE`/`TRUNCATE` en las tablas append-only no aparecen en ningún
rol; `live` no arranca por esta vía.

## 3. Backfill y corrida diaria: BLOQUEADOS por `400` de la API

```
docker exec orbit-app-1 python -m app.cli ingest meli-ads-detalle --backfill-dias 60
BACKFILL_RC=1
ingesta de MeLi Ads fallo (la ingest_run quedo sellada ok=false cuando fue posible):
Product Ads: agotados 5 intentos en /advertising/MLM/advertisers/103273/product_ads/ads/search
(ultimo estado 400): MeLi GET .../ads/search -> 400
```

La corrida diaria (`ingest meli-ads-detalle`) falla igual. Las dos corridas
quedaron selladas como `ok=false`, con `rows_written=0`, sin dejar métricas,
foto, evaluación ni propuestas:

| id | source | ok | written | motivo |
|---|---|---|---|---|
| 2054 | `meli_ads_backfill` | false | 0 | `ads/search` 400 tras 5 intentos |
| 2055 | `meli_ads_detalle` | false | 0 | `ads/search` 400 tras 5 intentos |

### Causa raíz (medida, solo `GET`)

El cuerpo del `400` que el cliente no expone:

```
{"error":"BAD_REQUEST","message":"The [metrics] field is required if you request aggregation","status":400}
```

Variantes ejecutadas el mismo día (`2026-11-27`, advertiser `103273`):

| Petición | HTTP | Resultado |
|---|---|---|
| `ads/search` `api-version=2` `+aggregation_type=ITEM`, sin `metrics` | **400** | `[metrics] field is required if you request aggregation` |
| `ads/search` `+aggregation_type=ITEM` `+metrics=cost,direct_amount,...` | **200** | `total=79`, `metrics` con `cost`, `direct_amount`, `indirect_amount`, `total_amount`, `clicks`, `prints`, `units_quantity`, `organic_units_quantity`, `sov` |
| `ads/search` sin `aggregation_type` | 200 | `total=79`, sin métricas agregadas |
| `ads/search` `api-version=1` `+ITEM` | 400 | mismo error |
| `campaigns/search` sin `metrics` | 200 | 4 campañas, **`cost` ausente (0)** |
| `campaigns/search` `+metrics=...` | 200 | `cost` = 240.0 + 635.09 + 0 + 0 = **875.09** |

Consecuencia: `app/meli_ads/fuente.py` arma `ads/search` con
`aggregation_type=ITEM` pero sin `metrics=`, y `campaigns/search` sin
`metrics=`. Aun corrigiendo solo `ads/search`, la conciliación
`SUM(anuncio) == SUM(campana)` se pondría en rojo (`875.09` contra `0`), así
que **la corrección tiene que tocar las dos rutas**.

Prueba de que con `metrics=` la conciliación cuadra exactamente:

| Día `2026-11-27` | Anuncios | Campañas | Diferencia |
|---|---|---|---|
| `cost` | 875.09 | 875.09 | 0.00 |
| `total_amount` | 2468.11 | 2468.11 | 0.00 |

No se parcheó `fuente.py` en el servidor. La corrección va en un PR limpio
(parámetro `metrics=` en `campanas()` y `anuncios()`, más la prueba que falle
antes y pase después).

## 4. Modo `shadow` y ciclo de propuestas

```
meli-ads-modo --modo shadow --actor david  -> modo de MeLi Ads: shadow (cerradas shadow=0)
meli-ads-evaluar                           -> modo shadow | propuestas=0 | abstiene: ingesta_desactualizada
```

| Comprobación | Valor |
|---|---|
| Modo vigente (`config_version` última fila) | `shadow` |
| Historial de la clave | 1 sola fila (`id=77`), `shadow` |
| Filas con `meli_ads_propuestas_modo = 'live'` | **0** |
| `meli_ads_evaluacion` | 0 filas |
| `meli_ads_propuesta` | 0 filas |

El ciclo se abstiene fail-closed (`ingesta_desactualizada`) porque la última
corrida `ok` de `meli_ads_detalle` no cubre `D-1`; no toca las abiertas ni
escribe propuestas. Es el comportamiento diseñado.

## 5. Superficie (`/cortes` y `/api/dashboard/chrome`)

| Ruta | HTTP | Detalle |
|---|---|---|
| `GET /cortes` | 200 | pantalla responde |
| `GET /api/dashboard/chrome` | 200 | `propuestas = {"live": 11, "shadow": 0, "meli": null}` |

Amazon intacto (11 propuestas `live` de Amazon MX/US y las dos plataformas en
`plataformas`). `propuestas.meli` es `null`, que es lo que exige `shadow`
(la pantalla no inventa un cero que parezca "nada pendiente").

## 6. Las 4 sondas obligatorias (datos reales)

### Sonda 1: permisos + anuncios eliminados + conciliación + API real

- Permisos: ver sección 2 (los 4 roles con login real y la matriz).
- **Anuncio eliminado en `ads/search`: sí aparece.** Día `2026-11-27`,
  `ads/search` devuelve **79** anuncios con `status`:
  `active=5`, `deleted=3`, `hold=20`, `idle=21`, `paused=30`.
  `status_raw`: `A=5`, `E=3`, `G=3`, `I=21`, `M=8`, `P=30`, `S=9`.
  Los 3 `deleted` siguen llegando por `ads/search`, así que la conciliación
  por anuncio los incluye y no se rompe por esa vía (los montos cuadran, ver
  arriba).
- Conciliación `SUM(anuncio)` vs `SUM(campana)`: ver sección 3 (0.00 de
  diferencia con `metrics=`; `875.09` contra `0` sin él).
- `cost NULL`: **no evaluable hoy** porque la ingesta no escribió filas
  (`meli_ads_campana_obs` y `meli_ads_anuncio_obs` en 0). Queda pendiente para
  la corrida posterior a la corrección.
- Anuncios en `v_meli_ads_anuncio_estado_actual`: **0** (la foto actual no se
  escribió; el total real de la API es **79** anuncios y **4** campañas).

### Sonda 2: huso horario de `date_from`/`date_to` para `MLM`

- Aditividad de días: `cost(D-1) + cost(D) = cost(rango D-1..D)` =
  `1752.12` exacto, es decir cada fecha es un cubo cerrado.
- Día en curso a las `11:50 UTC` = `05:50` en `America/Mexico_City`:
  `cost_hoy = 50.44` contra un promedio de `672.80` en 7 días cerrados, es
  decir **7.5 %** del día.
- Esperado si MeLi agrupara por `America/Mexico_City`: fracción de horas
  transcurridas `5.83/24 = 24.3 %`. Esperado si agrupara por UTC:
  `11.83/24 = 49.3 %`.
- Conclusión: el 7.5 % está del lado de `America/Mexico_City` (aún por debajo
  del 24 % porque el gasto se concentra más tarde), y descarta el cubo UTC.
  La ingesta pide `date_from = date_to = D` con `D` calculado en
  `America/Mexico_City`, que es consistente con ese cubo.

### Sonda 3: ventas 90d / `ledger_event_atribucion`

Ventana `2026-08-30 .. 2026-11-28` (corte `D-1` en `America/Mexico_City`):

| Dato | Valor |
|---|---|
| Eventos de venta MeLi con atribución `platform='meli'` | 1032 |
| Eventos de venta MeLi sin ninguna atribución | 137 |
| Ventas MeLi en 90d (con atribución) | **226**, todas con atribución `meli` |
| Publicaciones MeLi en catálogo | 74 |

Top de órdenes 90d por publicación: `MLM1890605671`=47, `MLM2736115339`=34,
`MLM3249053848`=27, `MLM2735985645`=18, `MLM3010335544`=15,
`MLM5164542994`=15, `MLM5164542984`=11, `MLM5164542990`=10.

Candidatas reales de `incluir_publicacion` (anuncio `paused`/`idle` con
catálogo `active`): **51**. Las órdenes 90d por `listing_id`/`item_id` sí
existen y varían (0, 1, 2, 3 según la publicación), así que el "1 venta en
90d" del prototipo no es un filtro roto: es el valor real de esas
publicaciones concretas. Ejemplos medidos: `MLM4766746790`=1,
`MLM4761545076`=1, `MLM3249118014`=3, `MLM2158744542`=3, `MLM1890562805`=3,
`MLM6641406102`=0 (publicación creada `2026-11-24`, sin historial).

### Sonda 4: ganadoras detenidas / `status_raw` vs stock

De los **20** anuncios con `status=hold` en `ads/search` (`2026-11-27`):

| Causa (catálogo `meli_publicacion_observation`, foto `11:30 UTC`) | Anuncios |
|---|---|
| `catalogo_paused` con `stock=0` | 13 |
| `catalogo_under_review` **con stock** (17, 42 y 50) | 3 |
| sin fila en el catálogo | 4 |

- Los 3 casos con stock (`MLM4736345526` stock 17, `MLM4763554298` stock 42,
  `MLM2727437671` stock 50) están en `under_review`, no en `active`: el `hold`
  del anuncio no es un desfase de `11:30` vs `13:35`, es una restricción de la
  publicación.
- Los 4 sin catálogo (`MLM3845696533`, `MLM3845731475`, `MLM4734057258`,
  `MLM6641075328`) no tienen fila en `meli_publicacion_observation`; el
  `status_raw` del anuncio (`G`/`G`/`S`/`G`) no trae stock que lo contradiga.
- `status_raw` observados en `hold`: `S=9`, `M=8`, `G=3`. La foto de catálogo
  se tomó a las `11:30:02 UTC` (cron de catálogo), antes del `13:35 UTC` del
  cron de MeLi Ads; con ambos datos del mismo día no hay hueco horario que
  explique el `hold`.

## 7. Lo que falta para cerrar el bloque

1. PR de corrección de `app/meli_ads/fuente.py`: enviar `metrics=` en
   `campanas()` y `anuncios()` (sin `metrics`, `campaigns/search` devuelve
   `cost` ausente y la conciliación no cuadra), con prueba que falle contra el
   código actual y pase después.
2. Volver a correr, en este orden, `ingest meli-ads-detalle --backfill-dias 60`,
   `ingest meli-ads-detalle`, `meli-ads-modo --modo shadow --actor david` y
   `meli-ads-evaluar`.
3. Completar el `cost NULL` y el conteo de `v_meli_ads_anuncio_estado_actual`
   (79 esperados) con datos ya escritos.
4. Revisar las propuestas de `shadow` con el dueño antes de cualquier `live`.

`live` sigue prohibido y sin encender: el modo vigente es `shadow`.
