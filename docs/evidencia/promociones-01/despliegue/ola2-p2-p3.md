# PROMOCIONES 01 — Ola 2 (P2 + P3): despliegue y verificación en `goncloud`

- **Fecha de la corrida:** 2026-12-05 (UTC), madrugada del 2026-12-04 en America/Los_Angeles.
- **SHA desplegado:** `6fb8b72bb011c87c5938845f30c8f9b62e03ed20` (merge del PR #856, `feat/promociones-01-p3`).
- **SHA previo en el servidor:** `9a735a83b45dbadaabdeb707b0dbde0b52e5870f` (Ola 1 / P1).
- **Migración aplicada:** `0109_promociones01.sql` (sonda en `t`).
- **Resultado del despliegue:** `== DESPLEGADO` y `== CHECKLIST VERDE`, `exit 0`.
- **Resultado de la ingesta `promos_meli`:** **FALLA** (`run=2308`, `ok=false`, `exit 1`). Causa raíz: un defecto de código en `app/promos/meli.py`, no del despliegue.
- **Resultado de `p3.sh`:** **FALLA** (`RESULTADO: FALLA`, `exit 1`). Dos causas: (a) el defecto de la ingesta deja la última corrida en `ok=false`; (b) el propio `p3.sh` compara `true` contra `t` en su paso 0 y no puede pasar nunca.
- **Alcance:** solo lectura contra Mercado Libre. No se escribió en Mercado Libre ni en Amazon, no se disparó el motor de precios, `precio_modo_global` sigue en `shadow`, no se tocaron `bridge` ni `accounting` y no se enviaron avisos.
- **Evidencia redactada:** no contiene secretos, tokens ni DSN.

> **Estado:** despliegue de infraestructura completo y verificado. La aceptación de P3 **no** se cumple todavía: hace falta corregir la ingesta y `p3.sh`, volver a desplegar y repetir la ingesta y `p3.sh`. `p2.sh` queda pendiente de la corrida principal de precios de las 13:10 UTC.

## 1. Punto de partida

- `git rev-parse HEAD` = `6fb8b72bb011c87c5938845f30c8f9b62e03ed20`, rama de trabajo `docs/promociones-01-ola2-despliegue`, árbol limpio.
- Servidor antes de desplegar:
  - `$SRV/despliegue/sha` = `9a735a83b45dbadaabdeb707b0dbde0b52e5870f`.
  - `$SRV/despliegue/ultimo.env` con estado terminal `ESTADO=verificado` (Ola 1).
  - Sonda de la 0108: `t`. Sonda de la 0109: `f` (pendiente).
  - Guardas libres: `ciclos_running=0`, `harvest_vivo=0`, `app.cli|promos=0`.

## 2. Respaldo del esquema previo a la 0109

El comando pedido con `-U orbit_admin` **falló**: ese rol no tiene `ACCESS SHARE` sobre
`public.arreglos03_devoluciones_meli_ids`.

```
pg_dump: error: query failed: ERROR:  permission denied for table arreglos03_devoluciones_meli_ids
```

Se repitió con `-U orbit`, el mismo rol que usa `desplegar.sh` para su propio respaldo y
que se usó en el respaldo de la Ola 1 (mismo dump `--schema-only`):

```console
$ docker exec orbit-db-1 pg_dump -U orbit -d orbit --schema-only \
    > /mnt/data/appdata/orbit/backups/schema-pre-0109-2026-12-05.sql \
  && chmod 600 /mnt/data/appdata/orbit/backups/schema-pre-0109-2026-12-05.sql \
  && ls -la /mnt/data/appdata/orbit/backups/schema-pre-0109-2026-12-05.sql
-rw------- 1 root root 769430 Dec  5 08:05 /mnt/data/appdata/orbit/backups/schema-pre-0109-2026-12-05.sql
```

Verificación posterior:

```console
bytes   = 769430
modo    = 600
dueño   = root:root
tablas  = 109   (grep -c '^CREATE TABLE')
sha256  = 1583ec6c3af609900c197ffa20e51b9a7dbf98fbb73b954695ba610cc6fca172
```

## 3. Despliegue (`desplegar.sh`)

Ejecutado en Git Bash (Windows) con `unset OPENCODE_CONFIG_CONTENT` y
`MOTOR_SHA=6fb8b72bb011c87c5938845f30c8f9b62e03ed20`. `exit 0`.

- Inicio (stamp del respaldo de código): `2026-12-05T08:06:01Z`.
- Contenedor recreado (`StartedAt`): `2026-12-05T08:08:23Z`.
- `$SRV/despliegue/sha` escrito: `2026-12-05T08:08:29Z`.
- Bloque de cron instalado (respaldo `crontab-gon.20261205-080847`): `2026-12-05T08:08:47Z`.

```
== (0) candado y diario
MOTOR_SHA=6fb8b72bb011c87c5938845f30c8f9b62e03ed20 SHA_PREVIO=9a735a83b45dbadaabdeb707b0dbde0b52e5870f
== (1) guardas (plazo comun 600s)
guardas libres
== (2) monotonia
== (3) respaldo
respaldo /mnt/data/appdata/orbit/despliegue/predeploy-20261205-080601 completo
== (4) migraciones de la receta ...
ya aplicada: 0076_auto03_peldano_producto.sql
...
ya aplicada: 0107_meli_campanas_01.sql
ya aplicada: 0108_promociones01_lista.sql
aplicada: 0109_promociones01.sql
== (5) codigo de 6fb8b72bb011c87c5938845f30c8f9b62e03ed20
md5 OK: 351 archivos
/mnt/data/appdata/orbit/refresh_estimacion.sh = tools/refresh_estimacion.sh de 6fb8b72bb011c87c5938845f30c8f9b62e03ed20
 Image orbit-app Building
 [... build de la imagen: COPY app, tools/*, export ... DONE ...]
 Image orbit-app Built
imagen construida (el contenedor vivo no se toco)
espero a que orbit-app-1 no tenga procesos app.cli (plazo 600s)
 Container orbit-app-1 Recreate
 Container orbit-app-1 Recreated
 Container orbit-app-1 Starting
 Container orbit-app-1 Started
recreado; /health 200; /mnt/data/appdata/orbit/despliegue/sha = 6fb8b72bb011c87c5938845f30c8f9b62e03ed20
== (5b) bloque de cron de Orbit
--- /tmp/tmp.GqanZ5b7s7    2026-12-05 08:08:37 ...
+++ /tmp/cron-orbit-bloque.QgWNet  2026-12-05 08:08:34 ...
@@ -29,3 +29,5 @@
 35 13 * * * ... meli-ads-detalle ...
+# job_key=promos:meli  PROMOCIONES 01 P3 ...
+58 12 * * * ... python -m app.promos ingest --platform meli ...
el bloque Orbit del crontab de gon no es el canonico
respaldo=/mnt/data/appdata/orbit/archive/crontab-gon.20261205-080847.cron-orbit-prepara
bloque Orbit instalado
== (6) interruptores frente a SHA_PREVIO
ninguna clave cambia
== DESPLEGADO 6fb8b72bb011c87c5938845f30c8f9b62e03ed20 (checklist.sh lo pasa a verificado)
```

## 4. Checklist (`checklist.sh`)

Ejecutado en Git Bash con `MOTOR_SHA=6fb8b72b…`. `exit 0`.

```
OK    el SHA desplegado (6fb8b72bb011c87c5938845f30c8f9b62e03ed20) contiene 6fb8b72bb011c87c5938845f30c8f9b62e03ed20
OK    migracion 0076_auto03_peldano_producto.sql aplicada
...
OK    migracion 0108_promociones01_lista.sql aplicada
OK    migracion 0109_promociones01.sql aplicada
OK    bloque Orbit igual al canonico
OK    /mnt/data/appdata/orbit/refresh_estimacion.sh es el de tools/
OK    /health 200
== CHECKLIST VERDE 6fb8b72bb011c87c5938845f30c8f9b62e03ed20
```

## 5. Estado posterior al despliegue

Diario `$SRV/despliegue/ultimo.env` (mtime `2026-12-05T08:11:39Z`, al anotar `verificado`):

```
MOTOR_SHA=6fb8b72bb011c87c5938845f30c8f9b62e03ed20
ESTADO=guardas
SHA_PREVIO=9a735a83b45dbadaabdeb707b0dbde0b52e5870f
CODIGO=predeploy-20261205-080601
MIGRACION=0109_promociones01.sql
CRON_ARCHIVO=/mnt/data/appdata/orbit/archive/crontab-gon.20261205-080847.cron-orbit-prepara
CRON=orbit
ESTADO=desplegado
ESTADO=verificado
```

- `$SRV/despliegue/sha` = `6fb8b72bb011c87c5938845f30c8f9b62e03ed20`.
- `/health` → `{"status":"ok"} HTTP=200`.
- Sonda de la 0109 → `t` (`promo_observacion` y `v_promo_vigente` existen).
- **Modo global del motor de precios intacto:** `precio_modo_global=shadow`.
- Crontab de `gon` (`crontab -u gon -l`), línea nueva:

```
# job_key=promos:meli  PROMOCIONES 01 P3: solo lectura de promociones de MeLi; 12:58 UTC cae despues de la estimacion de MeLi (12:45) y antes de la corrida de precios (13:10)
58 12 * * * /usr/local/bin/cron-avisa --nombre "Promociones de Mercado Libre" --cada 24 -- /bin/bash -c '/usr/bin/flock -n -E 75 /tmp/promos-meli.lock docker exec orbit-app-1 python -m app.promos ingest --platform meli' >> /mnt/data/appdata/orbit/logs/promos.log 2>&1
```

- Horario del motor de precios (mismas líneas de antes, sin cambios):

```
10 13 * * *  ... python -m app.cli precio --platform amazon_mx --platform amazon_us ...  (precio-spapi.lock)
10 15-23/2 * * * ... (repasos Amazon)
10 13 * * *  ... python -m app.cli precio --platform meli ...                          (precio-meli.lock)
10 15-23/2 * * * ... (repasos MeLi)
```

**Próxima corrida principal del motor de precios: `2026-12-05T13:10:00Z`.** Es el tick que
habilita la comprobación de `p2.sh`.

## 6. Ingesta de solo lectura de promociones de Mercado Libre

Comando:

```console
$ docker exec orbit-app-1 python -m app.promos ingest --platform meli
ingesta de promociones incompleta: contrato roto en /seller-promotions/promotions/P-MLM18011020/items: sin lista results
promos_meli: run=2308 ok=False escritos=0 omitidos=0 llamadas=4
$ echo $?
1
```

`ingest_run` 2308 (`orbit_read`):

```
2308|promos_meli|meli|f|2026-12-05 08:12:19.212188+00|2026-12-05 08:12:19.967703+00|0|0|4|fallo la corrida: contrato roto en /seller-promotions/promotions/P-MLM18011020/items: sin lista results
```

No se escribió ninguna fila en `promo_observacion` (`escritos=0`).

### 6.1 Causa raíz (diagnóstico de solo lectura)

Una lectura de solo lectura con `ClienteMeli` dentro del contenedor (sin escribir y sin
llamar a Amazon) muestra que Mercado Libre responde **HTTP 200** con `results: null` y
`paging.total: 0` para dos promociones válidas sin artículos:

```
LGH-MLM1000   |type=LIGHTNING      |status=started|http=200|results_type=list  |n=28|paging={'total': 28, 'limit': 50}
P-MLM18011020 |type=SMART          |status=started|http=200|results_type=NoneType|n=None|paging={'total': 0, 'limit': 50}
P-MLM18013026 |type=PRICE_MATCHING |status=started|http=200|results_type=NoneType|n=None|paging={'total': 0, 'limit': 50}
P-MLM18117190 |type=DEAL           |status=started|http=200|results_type=list  |n=50|paging={'total': 71, 'limit': 50, 'searchAfter': '...'}
```

`app/promos/meli.py:_items_promocion()` (líneas 350-353) exige `isinstance(resultados, list)`
y aborta cuando `results` es `null`, aunque `paging.total` sea `0`. Un `results: null` con
`total: 0` es una promoción vacía, no un contrato roto. Como hay dos promociones así, la
corrida falla de forma determinista en cada ejecución (y el cron de las 12:58 UTC fallará
todos los días hasta corregirlo).

## 7. `p3.sh` — comprobación de P3 (salida íntegra)

Ejecutado en Git Bash con `unset OPENCODE_CONFIG_CONTENT`. `exit 1`.

```
== PROMOCIONES 01 P3: comprobacion de despliegue (solo lectura) ==
FALLA: la migracion 0109 no esta aplicada (faltan promo_observacion o v_promo_vigente)
RESULTADO: FALLA (1 hallazgo/s)
```

### 7.1 Causa raíz del paso 0 de `p3.sh`

La consulta no falla: devuelve `true` porque el script castea el booleano a `::text` y luego
lo compara con `t`.

```
SELECT (... AND ...)        -> t
SELECT (... AND ...)::text  -> true
```

`p3.sh` líneas 40-45 hacen `::text` y comparan `!= "t"`, así que **siempre** entra en la
rama de fallo, incluso con la 0109 aplicada y su sonda en `t`. Es un defecto del script de
evidencia, no de la migración (la sonda real y el `checklist.sh` dan `t`).

Además, aunque se corrigiera el paso 0, la comprobación 3 (relectura con `LectorMeli`) choca
con el mismo defecto de `_items_promocion` de la sección 6.1 y la corrida 1 no puede estar
`ok` hasta corregir la ingesta.

## 8. `p2.sh` — comprobación de P2 (pendiente)

<pendiente> Se corre **después de la corrida principal del motor de precios de las
`2026-12-05T13:10:00Z`** (primera corrida `cerrada` del día con `decisiones > 0`), como pide
el propio script. No se adelanta ni se dispara el motor a mano.

Comando previsto (Git Bash):

```bash
unset OPENCODE_CONFIG_CONTENT && bash docs/evidencia/promociones-01/despliegue/p2.sh
```

Aquí se pegará su salida íntegra y su `RESULTADO` antes de abrir el PR final de evidencia.

## 9. Marcha atrás

- **NUNCA ejecutar `rollback.sh`.** La 0108 (Ola 1) ya tiene filas en
  `meli_publicacion_observation` y `spapi_listing_estado_observation`, y su reversa aborta
  con `restrict_violation`. `rollback.sh` restauraría el código pero terminaría en
  `ESTADO=rollback_incompleto`, y cada `desplegar.sh` posterior abortaría por «reversa
  pendiente». Eso bloquearía también la vía correcta de solo código.
- **La marcha atrás es solo de código:** `git revert` del merge `6fb8b72b` (PR #856) y
  después `MOTOR_SHA=<nuevo-sha> bash tools/despliegue/desplegar.sh`. La 0109 se queda
  aplicada; sus tablas son aditivas y vacías (`promo_observacion` sin filas) y el código
  anterior no las lee, así que es compatible.
- Respaldos de referencia: esquema previo a la 0109 en
  `backups/schema-pre-0109-2026-12-05.sql` (769430 bytes, modo 600, sha256
  `1583ec6c…`) y código en `despliegue/predeploy-20261205-080601`.
- Restaurar el esquema completo **no** es la marcha atrás: revertiría también escrituras
  ajenas posteriores.

## 10. Resumen y pendientes

| Paso | Resultado |
|---|---|
| Respaldo `schema-pre-0109` | OK (769430 bytes, modo 600, 109 tablas) — se usó `-U orbit` porque `orbit_admin` no tiene `ACCESS SHARE` |
| `desplegar.sh` | `== DESPLEGADO 6fb8b72b`, exit 0 |
| Migración 0109 + sonda | aplicada, sonda `t` |
| `checklist.sh` | `== CHECKLIST VERDE 6fb8b72b`, exit 0 |
| `/health` | 200 |
| `precio_modo_global` | `shadow` (intacto) |
| Cron `promos:meli` | instalado, `58 12 * * *` |
| Ingesta `promos_meli` | **FALLA**, run 2308, `ok=false`, exit 1 |
| `p3.sh` | **FALLA**, exit 1 (dos causas) |
| `p2.sh` | pendiente de las 13:10 UTC |

Pendientes para cerrar la Ola 2:

1. **`app/promos/meli.py` (`_items_promocion`, ~350-353):** aceptar `results: null` cuando
   `paging.total == 0` como lista vacía; seguir rechazando `null` con `total > 0`, un
   `results` que no sea lista, o ausencia de `paging`. Añadir prueba de regresión con la
   respuesta real `{"results": null, "paging": {"total": 0, "limit": 50}}`.
2. **`docs/evidencia/promociones-01/despliegue/p3.sh` (líneas 40-45):** quitar el `::text`
   (comparar `t`) o comparar contra `true`. Añadir la prueba correspondiente.
3. Volver a desplegar el SHA corregido (`desplegar.sh` + `checklist.sh`), repetir la ingesta
   `promos_meli` (debe quedar `ok=true`) y `p3.sh` (debe dar `RESULTADO: OK`).
4. Completar este documento con `p2.sh` tras la corrida de las 13:10 UTC y entonces abrir el
   PR final de evidencia (todavía no).

No hubo escrituras a Mercado Libre ni a Amazon, ni cambios de modo, ni disparo del motor de
precios, ni toque a `bridge`/`accounting`, ni avisos.
