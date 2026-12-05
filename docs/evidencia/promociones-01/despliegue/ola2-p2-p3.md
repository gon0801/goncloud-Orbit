# PROMOCIONES 01 — Ola 2 (P2 + P3): despliegue y verificación en `goncloud`

- **Fecha de la corrida:** 2026-12-05 (UTC), madrugada del 2026-12-04 en America/Los_Angeles.
- **SHA final desplegado:** `d021d636aa5b225ac3256a1d5904644046ec3dad` (merge del PR #857, hotfix sobre la Ola 2).
- **SHA de la primera entrega:** `6fb8b72bb011c87c5938845f30c8f9b62e03ed20` (merge del PR #856, `feat/promociones-01-p3`).
- **SHA previo del servidor (Ola 1 / P1):** `9a735a83b45dbadaabdeb707b0dbde0b52e5870f`.
- **Migración aplicada:** `0109_promociones01.sql` (sonda en `t`), aplicada con la primera entrega.
- **Resultado final:** `== DESPLEGADO`, `== CHECKLIST VERDE`, ingesta `promos_meli` `ok=true` (run 2313) y `p3.sh` con `RESULTADO: OK` (`exit 0`).
- **Alcance:** solo lectura contra Mercado Libre. No se escribió en Mercado Libre ni en Amazon, no se disparó el motor de precios, `precio_modo_global` sigue en `shadow`, no se tocaron `bridge` ni `accounting` y no se enviaron avisos.
- **Evidencia redactada:** no contiene secretos, tokens ni DSN.

> **Estado:** Ola 2 (P2 + P3) desplegada y P3 verificado en producción. `p2.sh` queda pendiente de la corrida principal del motor de precios de las `2026-12-05T13:10:00Z`; todavía **no** se abre el PR final de evidencia.

La primera entrega (`6fb8b72b`) desplegó bien pero dejó dos defectos que impedían la
aceptación de P3. El hotfix del PR #857 (`d021d636`) los corrigió y se redesplegó. Este
documento conserva la traza de ambos despliegues.

## 1. Punto de partida y respaldo del esquema

Antes del primer despliegue:

- `$SRV/despliegue/sha` = `9a735a83b45dbadaabdeb707b0dbde0b52e5870f` (Ola 1).
- `$SRV/despliegue/ultimo.env` con estado terminal `ESTADO=verificado`.
- Sonda 0108 = `t`; sonda 0109 = `f` (pendiente).
- Guardas libres: `ciclos_running=0`, `harvest_vivo=0`, `app.cli|promos=0`.

Respaldo previo a la 0109. El comando con `-U orbit_admin` **falló**: ese rol no tiene
`ACCESS SHARE` sobre `public.arreglos03_devoluciones_meli_ids`.

```
pg_dump: error: query failed: ERROR:  permission denied for table arreglos03_devoluciones_meli_ids
```

Se repitió con `-U orbit`, el mismo rol que usa `desplegar.sh` para su respaldo y que se usó
en la Ola 1 (mismo `pg_dump --schema-only`):

```console
$ docker exec orbit-db-1 pg_dump -U orbit -d orbit --schema-only \
    > /mnt/data/appdata/orbit/backups/schema-pre-0109-2026-12-05.sql \
  && chmod 600 /mnt/data/appdata/orbit/backups/schema-pre-0109-2026-12-05.sql
-rw------- 1 root root 769430 Dec  5 08:05 /mnt/data/appdata/orbit/backups/schema-pre-0109-2026-12-05.sql
```

Verificación: `769430` bytes, modo `600`, dueño `root:root`, `109` tablas
(`grep -c '^CREATE TABLE'`), sha256
`1583ec6c3af609900c197ffa20e51b9a7dbf98fbb73b954695ba610cc6fca172`.

## 2. Primer despliegue: `6fb8b72b`

Ejecutado en Git Bash (Windows) con `unset OPENCODE_CONFIG_CONTENT` y
`MOTOR_SHA=6fb8b72bb011c87c5938845f30c8f9b62e03ed20`. `exit 0`.

- Inicio (stamp del respaldo de código): `2026-12-05T08:06:01Z`.
- Contenedor recreado: `2026-12-05T08:08:23Z`.
- `$SRV/despliegue/sha` escrito: `2026-12-05T08:08:29Z`.
- Bloque de cron instalado (respaldo `crontab-gon.20261205-080847`): `2026-12-05T08:08:47Z`.

```
== (0) candado y diario
MOTOR_SHA=6fb8b72bb011c87c5938845f30c8f9b62e03ed20 SHA_PREVIO=9a735a83b45dbadaabdeb707b0dbde0b52e5870f
== (1) guardas (plazo comun 600s)
guardas libres
== (3) respaldo
respaldo /mnt/data/appdata/orbit/despliegue/predeploy-20261205-080601 completo
== (4) migraciones de la receta ...
ya aplicada: 0108_promociones01_lista.sql
aplicada: 0109_promociones01.sql
== (5) codigo de 6fb8b72bb011c87c5938845f30c8f9b62e03ed20
md5 OK: 351 archivos
/mnt/data/appdata/orbit/refresh_estimacion.sh = tools/refresh_estimacion.sh de 6fb8b72bb011c87c5938845f30c8f9b62e03ed20
imagen construida (el contenedor vivo no se toco)
espero a que orbit-app-1 no tenga procesos app.cli (plazo 600s)
 Container orbit-app-1 Recreated
recreado; /health 200; /mnt/data/appdata/orbit/despliegue/sha = 6fb8b72bb011c87c5938845f30c8f9b62e03ed20
== (5b) bloque de cron de Orbit
el bloque Orbit del crontab de gon no es el canonico
respaldo=/mnt/data/appdata/orbit/archive/crontab-gon.20261205-080847.cron-orbit-prepara
bloque Orbit instalado
== (6) interruptores frente a SHA_PREVIO
ninguna clave cambia
== DESPLEGADO 6fb8b72bb011c87c5938845f30c8f9b62e03ed20 (checklist.sh lo pasa a verificado)
```

El bloque de cron instaló la línea nueva `promos:meli` (`58 12 * * *`). Checklist de esa
entrega: `== CHECKLIST VERDE 6fb8b72b`, `/health` 200, sonda 0109 `t`,
`precio_modo_global=shadow` (intacto), `ultimo.env` en `verificado`.

## 3. Primera ingesta `promos_meli`: falla (run 2308)

```console
$ docker exec orbit-app-1 python -m app.promos ingest --platform meli
ingesta de promociones incompleta: contrato roto en /seller-promotions/promotions/P-MLM18011020/items: sin lista results
promos_meli: run=2308 ok=False escritos=0 omitidos=0 llamadas=4
$ echo $?
1
```

`ingest_run` 2308: `ok=f`, `rows_written=0`, `llamadas=4`,
`skip_reason=fallo la corrida: contrato roto en /seller-promotions/promotions/P-MLM18011020/items: sin lista results`.

### Causa raíz

Una lectura de solo lectura con `ClienteMeli` mostró que Mercado Libre responde **HTTP 200**
con `results: null` y `paging.total: 0` en dos promociones válidas sin artículos:

```
LGH-MLM1000   |type=LIGHTNING      |status=started|http=200|results_type=list    |n=28|paging={'total': 28, 'limit': 50}
P-MLM18011020 |type=SMART          |status=started|http=200|results_type=NoneType|n=None|paging={'total': 0, 'limit': 50}
P-MLM18013026 |type=PRICE_MATCHING |status=started|http=200|results_type=NoneType|n=None|paging={'total': 0, 'limit': 50}
P-MLM18117190 |type=DEAL           |status=started|http=200|results_type=list    |n=50|paging={'total': 71, 'limit': 50, 'searchAfter': '...'}
```

`_items_promocion()` exigía `isinstance(resultados, list)` y abortaba con `results: null`
aunque `paging.total` fuera `0`. Al haber dos promociones así, la corrida fallaba de forma
determinista.

## 4. Primer `p3.sh`: falla

```
== PROMOCIONES 01 P3: comprobacion de despliegue (solo lectura) ==
FALLA: la migracion 0109 no esta aplicada (faltan promo_observacion o v_promo_vigente)
RESULTADO: FALLA (1 hallazgo/s)
```

Causa: el paso 0 casteaba el booleano a `::text` y lo comparaba con `t`.

```
SELECT (... AND ...)        -> t
SELECT (... AND ...)::text  -> true
```

Aun corrigiendo eso, la comprobación 3 chocaba con el mismo defecto de `_items_promocion`
y la corrida 1 no podía quedar `ok`.

## 5. Hotfix: PR #857 → `d021d636`

El PR #857 (`fix/promociones-01-p3-results-null`) se integró en `origin/master` como
`d021d636aa5b225ac3256a1d5904644046ec3dad` (commit del arreglo `a08dae36`). Cambios:

- `app/promos/meli.py`: nuevo `_resultados()` que acepta `results: null` **solo** cuando
  `paging` es objeto y `paging.total` es exactamente `0` (no booleano); cualquier otra
  forma con `results` nulo, o de otro tipo, sigue siendo contrato roto. Lo usan las
  lecturas 1 y 2. Se añadieron pruebas de regresión en
  `tests/test_promociones01_p3_meli.py`.
- `docs/evidencia/promociones-01/despliegue/p3.sh`: se quitó el `::text` del paso 0 para
  comparar contra `t`.

## 6. Redespliegue: `d021d636`

La rama de trabajo se actualizó con `git fetch origin master` y
`git merge --no-edit origin/master` (merge `4facdab9`), conservando el borrador. Se
verificó `origin/master = d021d636` y que contiene `6fb8b72b`.

Ejecutado en Git Bash con `unset OPENCODE_CONFIG_CONTENT` y
`MOTOR_SHA=d021d636aa5b225ac3256a1d5904644046ec3dad`. **`exit 0`.**

- Inicio (stamp del respaldo de código): `2026-12-05T08:26:35Z`.
- Contenedor recreado: `2026-12-05T08:28:48Z`.
- `$SRV/despliegue/sha` escrito: `2026-12-05T08:28:53Z`.
- Checklist anotó `verificado`: `2026-12-05T08:31:36Z`.

```
== (0) candado y diario
MOTOR_SHA=d021d636aa5b225ac3256a1d5904644046ec3dad SHA_PREVIO=6fb8b72bb011c87c5938845f30c8f9b62e03ed20
== (1) guardas (plazo comun 600s)
guardas libres
== (2) monotonia
== (3) respaldo
respaldo /mnt/data/appdata/orbit/despliegue/predeploy-20261205-082635 completo
== (4) migraciones de la receta ...
ya aplicada: 0108_promociones01_lista.sql
ya aplicada: 0109_promociones01.sql
== (5) codigo de d021d636aa5b225ac3256a1d5904644046ec3dad
md5 OK: 351 archivos
/mnt/data/appdata/orbit/refresh_estimacion.sh = tools/refresh_estimacion.sh de d021d636aa5b225ac3256a1d5904644046ec3dad
imagen construida (el contenedor vivo no se toco)
espero a que orbit-app-1 no tenga procesos app.cli (plazo 600s)
 Container orbit-app-1 Recreated
recreado; /health 200; /mnt/data/appdata/orbit/despliegue/sha = d021d636aa5b225ac3256a1d5904644046ec3dad
== (5b) bloque de cron de Orbit
bloque Orbit igual al canonico
el bloque Orbit ya era el canonico
== (6) interruptores frente a SHA_PREVIO
ninguna clave cambia
== DESPLEGADO d021d636aa5b225ac3256a1d5904644046ec3dad (checklist.sh lo pasa a verificado)
```

Checklist (`MOTOR_SHA=d021d636…`, `exit 0`):

```
OK    el SHA desplegado (d021d636aa5b225ac3256a1d5904644046ec3dad) contiene d021d636aa5b225ac3256a1d5904644046ec3dad
OK    migracion 0076_auto03_peldano_producto.sql aplicada
...
OK    migracion 0108_promociones01_lista.sql aplicada
OK    migracion 0109_promociones01.sql aplicada
OK    bloque Orbit igual al canonico
OK    /mnt/data/appdata/orbit/refresh_estimacion.sh es el de tools/
OK    /health 200
== CHECKLIST VERDE d021d636aa5b225ac3256a1d5904644046ec3dad
```

Estado posterior:

```
MOTOR_SHA=d021d636aa5b225ac3256a1d5904644046ec3dad
ESTADO=guardas
SHA_PREVIO=6fb8b72bb011c87c5938845f30c8f9b62e03ed20
CODIGO=predeploy-20261205-082635
ESTADO=desplegado
ESTADO=verificado
```

- `$SRV/despliegue/sha` = `d021d636aa5b225ac3256a1d5904644046ec3dad`.
- `/health` → `{"status":"ok"} HTTP=200`.
- `precio_modo_global=shadow` (intacto) y `v_promo_vigente` presente.
- Cron `promos:meli` sigue instalado y sin cambios (`58 12 * * *`).
- Motor de precios sin cambios ni disparo manual: `10 13 * * *` (Amazon y MeLi) más
  repasos `10 15-23/2 * * *`.

**Próxima corrida principal del motor de precios: `2026-12-05T13:10:00Z`** (tick que
habilita `p2.sh`).

## 7. Ingesta `promos_meli` con el hotfix: verde (run 2313)

```console
$ docker exec orbit-app-1 python -m app.promos ingest --platform meli
promos_meli: run=2313 ok=True escritos=270 omitidos=0 llamadas=78
$ echo $?
0
```

`ingest_run` 2313 (`orbit_read`):

```
2313|promos_meli|meli|t|2026-12-05 08:31:56.163118+00|2026-12-05 08:32:41.351565+00|270|0|78|
```

Conteo en `v_promo_vigente` (`platform='meli'`):

```
por_fuente_tipo|por_promocion|DEAL|71
por_fuente_tipo|por_promocion|LIGHTNING|28
por_fuente_tipo|por_publicacion|DEAL|71
por_fuente_tipo|por_publicacion|LIGHTNING|29
por_fuente_tipo|por_publicacion|PRICE_DISCOUNT|71
total_vigente|270
total_observaciones|270
```

## 8. `p3.sh` con el hotfix: `RESULTADO: OK`

Ejecutado en Git Bash con `unset OPENCODE_CONFIG_CONTENT`. `exit 0`. Salida íntegra:

```
== PROMOCIONES 01 P3: comprobacion de despliegue (solo lectura) ==
ok: 0109 aplicada
-- Ultima corrida promos_meli
    corrida=2313 ok=t llamadas=78 duracion=45.188447s
ok: rendimiento: 45.188447s (tope 300s)
-- Llamadas contra publicaciones activas
    activas=71 llamadas=78 rango=[76, 101]
ok: llamadas dentro del rango
-- v_promo_vigente contra relectura de solo lectura con ClienteMeli
    activas=71 ofertas releidas=270 llamadas=78 saltos={}
ok: por_promocion: tipos y conteos cuadran {'DEAL': 71, 'LIGHTNING': 28}
ok: por_publicacion: tipos y conteos cuadran {'DEAL': 71, 'LIGHTNING': 29, 'PRICE_DISCOUNT': 71}
RESULTADO_PYTHON: ok

RESULTADO: OK
```

Se cumplen los tres criterios de P3:

1. La última corrida `promos_meli` quedó `ok` y duró 45.19 s (tope 300 s, antes de las 13:10 UTC).
2. `llamadas=78` cae en `[activas+5, activas+30] = [76, 101]` con `activas=71`.
3. Tipos y conteos de `v_promo_vigente` por fuente cuadran con la relectura en memoria; sin saltos.

## 9. `p2.sh` — pendiente de la corrida de las 13:10 UTC

<pendiente> Se corre **después de la corrida principal del motor de precios de las
`2026-12-05T13:10:00Z`** (primera corrida `cerrada` del día con `decisiones > 0`). No se
adelanta ni se dispara el motor a mano.

Comando previsto (Git Bash):

```bash
unset OPENCODE_CONFIG_CONTENT && bash docs/evidencia/promociones-01/despliegue/p2.sh
```

Aquí se pegará su salida íntegra y su `RESULTADO` antes de abrir el PR final de evidencia.

## 10. Marcha atrás

- **NUNCA ejecutar `rollback.sh`.** La 0108 (Ola 1) ya tiene filas en
  `meli_publicacion_observation` y `spapi_listing_estado_observation`, y la 0109 tiene ahora
  270 filas en `promo_observacion`. Sus reversas abortan a propósito con datos. `rollback.sh`
  restauraría el código pero terminaría en `ESTADO=rollback_incompleto`, y cada
  `desplegar.sh` posterior abortaría por «reversa pendiente». Eso bloquearía también la vía
  correcta de solo código.
- **La marcha atrás es solo de código:** `git revert` del PR #857 y del PR #856, en ese
  orden (el #857 está encima y toca los mismos archivos), y después
  `MOTOR_SHA=<nuevo-sha> bash tools/despliegue/desplegar.sh`.
  - `git revert -m 1 d021d636` revierte el hotfix #857.
  - `git revert -m 1 6fb8b72b` revierte la Ola 2 / P3 (#856).
  - Un solo despliegue con el SHA resultante.
- La 0109 se queda aplicada: sus tablas son aditivas, el código anterior no las lee y sus 270
  filas son historia inmutable (`prohibir_mutacion`). Revertir solo #857 reintroduciría el
  fallo de la ingesta; por eso se revierten ambos y se despliega una vez.
- Respaldos de referencia: esquema previo a la 0109 en
  `backups/schema-pre-0109-2026-12-05.sql` (769430 bytes, modo 600, sha256
  `1583ec6c…`), código de la primera entrega en `despliegue/predeploy-20261205-080601` y
  código previo al hotfix en `despliegue/predeploy-20261205-082635`.
- Restaurar el esquema completo **no** es la marcha atrás: revertiría también escrituras
  ajenas posteriores.

## 11. Resumen

| Paso | Resultado |
|---|---|
| Respaldo `schema-pre-0109` | OK (769430 bytes, modo 600, 109 tablas); se usó `-U orbit` porque `orbit_admin` no tiene `ACCESS SHARE` |
| Despliegue `6fb8b72b` | `== DESPLEGADO`, exit 0; 0109 aplicada (sonda `t`); cron `promos:meli` instalado |
| Checklist `6fb8b72b` | VERDE, `/health` 200, modo `shadow` |
| Ingesta 1 (run 2308) | **FALLA**: `results:null` con `total:0` en 2 promociones |
| `p3.sh` 1 | **FALLA**: `::text` (`true`) comparado con `t` |
| Hotfix PR #857 | integrado en `origin/master` = `d021d636` |
| Redespliegue `d021d636` | `== DESPLEGADO`, exit 0 (08:28:53Z) |
| Checklist `d021d636` | VERDE, `/health` 200, modo `shadow`, diario `verificado` |
| Ingesta 2 (run 2313) | **OK**: 270 escritas, 0 omitidas, 78 llamadas, exit 0 |
| `v_promo_vigente` | 270 filas vigentes (traza de conteos en §7) |
| `p3.sh` 2 | `RESULTADO: OK`, exit 0 |
| `p2.sh` | pendiente de las 13:10 UTC |

No hubo escrituras a Mercado Libre ni a Amazon, ni cambios de modo, ni disparo del motor de
precios, ni toque a `bridge`/`accounting`, ni avisos.
