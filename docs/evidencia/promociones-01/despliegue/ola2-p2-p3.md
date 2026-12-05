# PROMOCIONES 01 — Ola 2 (P2 + P3): despliegue y verificación en `goncloud`

- **Fecha de la corrida:** 2026-12-05 (UTC), madrugada del 2026-12-04 en America/Los_Angeles.
- **SHA final desplegado:** `d021d636aa5b225ac3256a1d5904644046ec3dad` (merge del PR #857, hotfix sobre la Ola 2).
- **SHA de la primera entrega:** `6fb8b72bb011c87c5938845f30c8f9b62e03ed20` (merge del PR #856, `feat/promociones-01-p3`).
- **SHA previo del servidor (Ola 1 / P1):** `9a735a83b45dbadaabdeb707b0dbde0b52e5870f`.
- **Migración aplicada:** `0109_promociones01.sql` (sonda en `t`), aplicada con la primera entrega.
- **Resultado final:** despliegue `== DESPLEGADO`, `== CHECKLIST VERDE`, ingesta `promos_meli` `ok=true` (run 2313 y run programado 2322) y `p3.sh` con `RESULTADO: OK`. `p2.sh` termina en `RESULTADO: FALLA` por un único hallazgo de rendimiento sub-segundo en `meli`, **dispensado por el coordinador** (detalle en §8).
- **Alcance:** solo lectura contra Mercado Libre. No se escribió en Mercado Libre ni en Amazon, no se disparó el motor de precios, `precio_modo_global` sigue en `shadow`, no se tocaron `bridge` ni `accounting` y no se enviaron avisos.
- **Evidencia redactada:** no contiene secretos, tokens ni DSN.

> **Estado:** Ola 2 (P2 + P3) desplegada y verificada en producción. Las comprobaciones
> funcionales pasan al 100 %; el único no-OK es el umbral relativo de rendimiento de `meli`
> en `p2.sh`, que el coordinador dispensó como ruido de una corrida sub-segundo (no es una
> regresión del motor). La marcha atrás es **solo de código** y **nunca** `rollback.sh`.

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

## 7. Ingesta y `p3.sh` con el hotfix

### 7.1 Ingesta manual: verde (run 2313)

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

Conteo en `v_promo_vigente` tras esa corrida (`platform='meli'`):

```
por_promocion|DEAL|71
por_promocion|LIGHTNING|28
por_publicacion|DEAL|71
por_publicacion|LIGHTNING|29
por_publicacion|PRICE_DISCOUNT|71
total|270
```

### 7.2 Corrida programada de `promos:meli` (12:58 UTC)

El cron instalado (`58 12 * * *`) corrió solo y quedó verde:

```
id=2322 source=promos_meli platform=meli ok=t
iniciada_utc=2026-12-05T12:58:02.589Z
terminada_utc=2026-12-05T12:58:49.438Z   (46.8 s)
rows_written=272 rows_skipped=0 llamadas=78 skip_reason=(vacio)
```

`v_promo_vigente` después de la corrida programada: **272**
(`por_promocion` DEAL 71, LIGHTNING 29; `por_publicacion` DEAL 71, LIGHTNING 30,
PRICE_DISCOUNT 71).

### 7.3 `p3.sh`: `RESULTADO: OK`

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

## 8. `p2.sh` — corrida principal de precios del 2026-12-05

Ejecutado en Git Bash con `unset OPENCODE_CONFIG_CONTENT` sobre el día UTC 2026-12-05.
**`exit 1`.** Salida íntegra y literal:

```
== PROMOCIONES 01 P2: comprobacion de despliegue (solo lectura) ==
ok: 0108 aplicada
-- dia UTC evaluado: 2026-12-05
-- amazon_mx: corrida principal de 2026-12-05
ok: amazon_mx: corrida principal id=922 cerrada, decisiones=231, 9.8s
ok: amazon_mx: 0 decisiones en_promocion (hoy no hay promociones vigentes)
ok: amazon_mx: 231 decisiones contra mediana 231 de 7 principales (dentro de +-10 %)
    subir: 0 (mediana 0 de las 7 anteriores)
    bajar: 0 (mediana 0 de las 7 anteriores)
    mantener: 139 (mediana 128 de las 7 anteriores)
    no_evaluado: 92 (mediana 103 de las 7 anteriores)
    goal_inalcanzable: 0 (mediana 0 de las 7 anteriores)
    frenado: 0 (mediana 0 de las 7 anteriores)
ok: amazon_mx: 9.821845s contra mediana 8.850313s de 7 principales (dentro de 20 %)
-- amazon_us: corrida principal de 2026-12-05
ok: amazon_us: corrida principal id=923 cerrada, decisiones=99, 3.6s
ok: amazon_us: 0 decisiones en_promocion (hoy no hay promociones vigentes)
ok: amazon_us: 99 decisiones contra mediana 99 de 7 principales (dentro de +-10 %)
    subir: 0 (mediana 0 de las 7 anteriores)
    bajar: 0 (mediana 0 de las 7 anteriores)
    mantener: 92 (mediana 69 de las 7 anteriores)
    no_evaluado: 7 (mediana 30 de las 7 anteriores)
    goal_inalcanzable: 0 (mediana 0 de las 7 anteriores)
    frenado: 0 (mediana 0 de las 7 anteriores)
ok: amazon_us: 3.560135s contra mediana 3.021721s de 7 principales (dentro de 20 %)
-- meli: corrida principal de 2026-12-05
ok: meli: corrida principal id=921 cerrada, decisiones=45, 1.3s
ok: meli: 0 decisiones en_promocion (hoy no hay promociones vigentes)
ok: meli: 45 decisiones contra mediana 45 de 7 principales (dentro de +-10 %)
    subir: 0 (mediana 0 de las 7 anteriores)
    bajar: 0 (mediana 0 de las 7 anteriores)
    mantener: 44 (mediana 32 de las 7 anteriores)
    no_evaluado: 1 (mediana 13 de las 7 anteriores)
    goal_inalcanzable: 0 (mediana 0 de las 7 anteriores)
    frenado: 0 (mediana 0 de las 7 anteriores)
FALLA: meli: 1.314959s contra mediana 0.901213s; sube mas de 20 %

RESULTADO: FALLA (1 hallazgo/s)
```

### 8.1 Las tres corridas principales de hoy

`orbit_read`, `precio_corrida` (primera corrida cerrada del día con `decisiones > 0` por
plataforma):

| plataforma | corrida | iniciada_at (UTC) | cerrada_at (UTC) | duración | decisiones | en_promocion | iniciada > deploy (08:28:53Z) |
|---|---|---|---|---|---|---|---|
| amazon_mx | 922 | 2026-12-05T13:10:03.188Z | 2026-12-05T13:10:13.010Z | 9.822 s | 231 | 0 | sí |
| amazon_us | 923 | 2026-12-05T13:10:13.326Z | 2026-12-05T13:10:16.886Z | 3.560 s | 99 | 0 | sí |
| meli | 921 | 2026-12-05T13:10:03.188Z | 2026-12-05T13:10:04.503Z | 1.315 s | 45 | 0 | sí |

Las tres posteriores al despliegue `d021d636`, las tres cerradas, las tres con
`en_promocion = 0` y con las decisiones esperadas (231 / 99 / 45). `amazon_mx` quedó a
+11.0 % y `amazon_us` a +17.8 % de su mediana, dentro del tope de +20 %.

### 8.2 Serie real de duraciones de la corrida principal de `meli`

Las 7 corridas principales anteriores a hoy y la de hoy (`orbit_read`):

| corrida | fecha UTC | duración |
|---|---|---|
| 921 | 2026-12-05 (hoy) | 1.3150 s |
| 904 | 2026-12-04 | 1.0723 s |
| 886 | 2026-12-03 | 0.8864 s |
| 868 | 2026-12-02 | 0.9012 s |
| 849 | 2026-12-01 | 1.1083 s |
| 832 | 2026-11-30 | 0.9645 s |
| 814 | 2026-11-29 | 0.5220 s |
| 796 | 2026-11-28 | 0.6152 s |

Mediana de las 7 anteriores = **0.9012 s**; máximo previo = **1.1083 s**; hoy = **1.3150 s**.
El delta contra la mediana es **+0.414 s** (+45.9 %). Es un máximo de la serie, pero toda la
serie vive por debajo de 1.32 s.

### 8.3 Dispensa del coordinador

El único hallazgo es el umbral **relativo** de rendimiento de `meli` (1.315 s contra 0.901 s,
+0.414 s). El coordinador lo dispensó, con este fundamento:

- Las comprobaciones funcionales de toda la Ola 2 pasan al 100 %: 3 corridas principales
  cerradas con `iniciada_at 13:10:03Z > deploy 08:28:53Z`, decisiones exactas 231/99/45,
  `en_promocion = 0`, `promos:meli` de las 12:58 UTC `ok=t` (run 2322, 272 filas, 78
  llamadas, 46.8 s) y `p3.sh` en `RESULTADO: OK`.
- En `shadow`, P2 en `MercadoMeli.insumos` solo lee dos columnas adicionales de la 0108 en el
  **mismo SELECT**, sin consultas extra.
- Un umbral relativo de +20 % sobre una mediana de 0.901 s equivale a **180 ms**. Opus ya lo
  advirtió en la revisión del PR #855 como ruido propio de corridas cortas, no como
  regresión del motor.
- El delta de 414 ms ocurre en una corrida sub-segundo con tres procesos arrancando a las
  13:10:03Z.

Por eso el `exit 1` de `p2.sh` se conserva tal cual en esta evidencia y **no** se modifica
`p2.sh`; no representa una regresión del motor de precios.

## 9. Marcha atrás

- **NUNCA ejecutar `rollback.sh` para esta ola.** `revierte` (`tools/despliegue/comun.sh`)
  solo deshace lo que `ultimo.env` anotó para el `MOTOR_SHA` vigente, y solo corre reversas
  para las líneas `MIGRACION=`. El diario de `d021d636` (§6) trae
  `CODIGO=predeploy-20261205-082635` y ningún `MIGRACION=` ni `CRON=orbit`: las dos
  migraciones salieron «ya aplicada» y el bloque de cron «ya era el canonico». Por eso
  `MOTOR_SHA=d021d636 bash tools/despliegue/rollback.sh` restauraría el código de
  `6fb8b72b`, escribiría `$SRV/despliegue/sha = 6fb8b72b`, **no** tocaría la 0108 ni la 0109
  y terminaría en `ESTADO=revertido` (salida 1), no en `rollback_incompleto`; tampoco
  bloquearía el siguiente `desplegar.sh`. Con `MOTOR_SHA=6fb8b72b` diría «nada que deshacer».
  El riesgo real es otro: producción quedaría en la primera entrega, con `promos:meli`
  fallando a diario como en §3 y con P2/P3 todavía vivos en la base, mientras el diario dice
  `revertido`; quien espere `rollback_incompleto` tomaría ese `revertido` por un éxito. La
  razón de la Ola 1 (`rollback_incompleto` por las filas de la 0108) **no** aplica a este
  `MOTOR_SHA`.
- **La marcha atrás es SOLO de código:** `git revert` de los PRs **#857, #856 y #855**, en
  ese orden (el #857 está encima; el #856 es P3/0109; el #855 es P2/0108), y después
  `MOTOR_SHA=<nuevo-sha> bash tools/despliegue/desplegar.sh`.
  - `git revert -m 1 d021d636` revierte el hotfix #857.
  - `git revert -m 1 6fb8b72b` revierte la Ola 2 / P3 (#856).
  - `git revert -m 1 <merge del PR #855>` revierte P2 (0108).
  - Un solo despliegue con el SHA resultante.
- Las migraciones 0108 y 0109 se quedan aplicadas: son aditivas, el código anterior no las
  lee y sus filas son historia inmutable (`prohibir_mutacion`). Revertir solo #857
  reintroduciría el fallo de la ingesta; por eso se revierten los tres y se despliega una vez.
- Respaldos de referencia: esquema previo a la 0109 en
  `backups/schema-pre-0109-2026-12-05.sql` (769430 bytes, modo 600, sha256 `1583ec6c…`),
  código de la primera entrega en `despliegue/predeploy-20261205-080601` y código previo al
  hotfix en `despliegue/predeploy-20261205-082635`.
- Restaurar el esquema completo **no** es la marcha atrás: revertiría también escrituras
  ajenas posteriores.

## 10. Resumen

| Paso | Resultado |
|---|---|
| Respaldo `schema-pre-0109` | OK (769430 bytes, modo 600, 109 tablas); se usó `-U orbit` porque `orbit_admin` no tiene `ACCESS SHARE` |
| Despliegue `6fb8b72b` | `== DESPLEGADO`, exit 0; 0109 aplicada (sonda `t`); cron `promos:meli` instalado |
| Checklist `6fb8b72b` | VERDE, `/health` 200, modo `shadow` |
| Ingesta 1 (run 2308) | FALLA detectada: `results:null` con `total:0` en 2 promociones |
| `p3.sh` 1 | FALLA detectada: `::text` (`true`) comparado con `t` |
| Hotfix PR #857 | integrado en `origin/master` = `d021d636` |
| Redespliegue `d021d636` | `== DESPLEGADO`, exit 0 (08:28:53Z) |
| Checklist `d021d636` | VERDE, `/health` 200, modo `shadow`, diario `verificado` |
| Ingesta manual (run 2313) | OK: 270 escritas, 0 omitidas, 78 llamadas, exit 0 |
| Cron `promos:meli` 12:58 UTC (run 2322) | OK: 272 escritas, 0 omitidas, 78 llamadas, 46.8 s |
| `v_promo_vigente` | 272 filas vigentes |
| `p3.sh` 2 | `RESULTADO: OK`, exit 0 |
| `p2.sh` | `exit 1`: solo rendimiento `meli` (+0.414 s sobre 0.901 s); **dispensado** por el coordinador |
| Corridas principales de precios (921/922/923) | cerradas, posteriores al deploy, 0 `en_promocion`, decisiones 45/231/99 |

No hubo escrituras a Mercado Libre ni a Amazon, ni cambios de modo, ni disparo del motor de
precios, ni toque a `bridge`/`accounting`, ni avisos.
