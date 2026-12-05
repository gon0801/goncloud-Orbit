# PROMOCIONES 01 - Ola 3 (P4 + P5): despliegue y verificacion en `goncloud`

- **Fecha de la corrida:** 2026-12-05 (UTC); madrugada del 2026-12-04/05 en America/Vancouver.
- **SHA desplegado:** `c95941894f0d132b519dc0445ac4a3bd37c6415d` (merge del PR #859, P5, sobre
  `69f72b2f`, merge del PR #858, P4).
- **SHA previo del servidor (Ola 2 / P2 + P3):** `d021d636aa5b225ac3256a1d5904644046ec3dad`.
- **Migraciones:** ninguna nueva en esta ola. `0108_promociones01_lista.sql` y
  `0109_promociones01.sql` ya estaban aplicadas (sonda `t`; el checklist lo confirma).
- **Resultado final:** despliegue `== DESPLEGADO`, checklist `== CHECKLIST VERDE`,
  ingesta `promos_amazon_mx` (run 2327) `ok=t`, ingesta `promos_amazon_us` (run 2328) `ok=t`,
  `p4.sh` con `RESULTADO: OK` y `p5.sh` con `RESULTADO: OK`. Los cuatro `exit 0`.
- **Alcance:** solo lectura contra Amazon. No se escribio en Amazon ni en Mercado Libre, no se
  disparo el motor de precios, `precio_modo_global` sigue en `shadow`, no se tocaron `bridge`
  ni `accounting` y no se enviaron avisos.
- **Evidencia redactada:** no contiene secretos, tokens ni DSN.

## 1. Punto de partida

Antes del despliegue (`ssh goncloud`, solo lectura):

- `$SRV/despliegue/sha` = `d021d636aa5b225ac3256a1d5904644046ec3dad` (Ola 2, `ESTADO=verificado`).
- `curl http://127.0.0.1:8010/health` -> `200`.
- Solo existia la linea de cron `promos:meli` (`58 12 * * *`); las dos de Amazon (P4) aun no
  estaban instaladas.
- `c9594189` es descendiente de `d021d636` (`git merge-base --is-ancestor` en verde) e incluye
  los dos merges: `69f72b2f` (P4, PR #858) y `c9594189` (P5, PR #859).

## 2. Despliegue `c9594189`

Ejecutado en Git Bash (Windows) con `unset OPENCODE_CONFIG_CONTENT` y
`MOTOR_SHA=c95941894f0d132b519dc0445ac4a3bd37c6415d`. **`exit 0`.**

- Inicio: `2026-12-05T17:04:39Z`.
- Respaldo de codigo + esquema: `predeploy-20261205-170506` (`17:05:06Z`).
- Contenedor recreado: `2026-12-05T17:07:20.868Z` (`StartedAt`; imagen
  `sha256:f7ce1cdca6e8b12ff89ba7aa2f1378456daf43d0442417bfbeb8d87b962abdff`).
- `$SRV/despliegue/sha` escrito: `2026-12-05T17:07:26Z`.
- Bloque de cron instalado (respaldo del crontab de `gon`:
  `/mnt/data/appdata/orbit/archive/crontab-gon.20261205-170745.cron-orbit-prepara`):
  `2026-12-05T17:07:45Z`.
- Fin: `2026-12-05T17:08:09Z`.

Salida integra (las 13 capas de `docker compose build` se resumen: 2 en `CACHED` y 11 `COPY`
que regeneraron la imagen; el resto es literal):

```
== HOSTNAME: Gon-PC ==
== HEAD local: d92ccdd1cd856ab9f84a1eaaa99a48d426c5f0a2 ==
== SHA a desplegar: c95941894f0d132b519dc0445ac4a3bd37c6415d ==
== inicio UTC: 2026-12-05T17:04:39Z ==
== (0) candado y diario
MOTOR_SHA=c95941894f0d132b519dc0445ac4a3bd37c6415d SHA_PREVIO=d021d636aa5b225ac3256a1d5904644046ec3dad
== (1) guardas (plazo comun 600s)
guardas libres
== (2) monotonia
== (3) respaldo
respaldo /mnt/data/appdata/orbit/despliegue/predeploy-20261205-170506 completo
== (4) migraciones de la receta (*_auto03_*, *_orbit07_*, *_claridad01_*, *_arreglos01_*, *_arreglos02_*, *_arreglos03_*, *_temporada01_* y *_estimacion_s4_*)
ya aplicada: 0076_auto03_peldano_producto.sql
ya aplicada: 0077_auto03_evaluacion_producto.sql
ya aplicada: 0078_auto03_retiro_decision.sql
ya aplicada: 0079_auto03_vista_impulso.sql
ya aplicada: 0080_auto03_retiro_desde_ciclo.sql
ya aplicada: 0081_orbit07_proteccion_venta.sql
ya aplicada: 0082_claridad01_entidad_inerte.sql
ya aplicada: 0083_arreglos01_costos_sin_compuerta.sql
ya aplicada: 0084_arreglos01_impulso_desarmado.sql
ya aplicada: 0085_arreglos01_ledger_reatribucion.sql
ya aplicada: 0086_arreglos02_cargos.sql
ya aplicada: 0087_arreglos03_devoluciones_meli.sql
ya aplicada: 0088_arreglos03_ledger_original.sql
ya aplicada: 0089_arreglos03_reputacion_avisada.sql
ya aplicada: 0090_arreglos03_error_cierra_por_observacion.sql
ya aplicada: 0091_arreglos03_sin_precio_cap.sql
ya aplicada: 0092_temporada01_margen_vigente.sql
ya aplicada: 0093_estimacion_s4_caja_real_mx.sql
ya aplicada: 0093_temporada01_episodio.sql
ya aplicada: 0094_arreglos05_ciclo_origen.sql
ya aplicada: 0095_arreglos05_evidencia_previa.sql
ya aplicada: 0096_arreglos05_regreso_destino_efectivo.sql
ya aplicada: 0097_arreglos05_reposicion.sql
ya aplicada: 0098_arreglos05_indice_shadow.sql
ya aplicada: 0099_arreglos05_tope_ciclo.sql
ya aplicada: 0100_arreglos05_k_us_s4.sql
ya aplicada: 0101_adopta_grupos_legado.sql
ya aplicada: 0102_envios01_seguimiento.sql
ya aplicada: 0103_envios01_ventana_cierre.sql
ya aplicada: 0104_auto04_ubicacion.sql
ya aplicada: 0105_pausa_economica_v2.sql
ya aplicada: 0106_meli_ads_01.sql
ya aplicada: 0107_meli_campanas_01.sql
ya aplicada: 0108_promociones01_lista.sql
ya aplicada: 0109_promociones01.sql
== (5) codigo de c95941894f0d132b519dc0445ac4a3bd37c6415d
md5 OK: 358 archivos
/mnt/data/appdata/orbit/refresh_estimacion.sh = tools/refresh_estimacion.sh de c95941894f0d132b519dc0445ac4a3bd37c6415d
[build: 13 capas, 2 CACHED y 11 COPY; image orbit-app:latest
 sha256:f7ce1cdca6e8b12ff89ba7aa2f1378456daf43d0442417bfbeb8d87b962abdff]
imagen construida (el contenedor vivo no se toco)
espero a que orbit-app-1 no tenga procesos app.cli (plazo 600s)
 Container orbit-app-1 Recreate
 Container orbit-app-1 Recreated
 Container orbit-app-1 Starting
 Container orbit-app-1 Started
recreado; /health 200; /mnt/data/appdata/orbit/despliegue/sha = c95941894f0d132b519dc0445ac4a3bd37c6415d
== (5b) bloque de cron de Orbit
--- /tmp/tmp.W3MEeM7mmv	2026-12-05 17:07:34.715165997 +0000
+++ /tmp/cron-orbit-bloque.YMVk5Z	2026-12-05 17:07:31.947144577 +0000
@@ -31,3 +31,7 @@
 35 13 * * * /usr/local/bin/cron-avisa --nombre "Propuestas de Mercado Libre Ads" --cada 24 -- /bin/bash -c '/usr/bin/flock -n -E 75 /tmp/meli-ads-detalle.lock docker exec orbit-app-1 python -m app.cli ingest meli-ads-detalle && docker exec orbit-app-1 python -m app.cli meli-ads-evaluar' >> /mnt/data/appdata/orbit/logs/meli-ads.log 2>&1
 # job_key=promos:meli  PROMOCIONES 01 P3: solo lectura de promociones de MeLi; 12:58 UTC cae despues de la estimacion de MeLi (12:45) y antes de la corrida de precios (13:10)
 58 12 * * * /usr/local/bin/cron-avisa --nombre "Promociones de Mercado Libre" --cada 24 -- /bin/bash -c '/usr/bin/flock -n -E 75 /tmp/promos-meli.lock docker exec orbit-app-1 python -m app.promos ingest --platform meli' >> /mnt/data/appdata/orbit/logs/promos.log 2>&1
+# job_key=promos:amazon_mx  PROMOCIONES 01 P4: solo lectura de Amazon MX; 06:05 UTC cae despues de spapi-diario (05:00-05:47) y antes de ingest:structure (06:45)
+5 6 * * * /usr/local/bin/cron-avisa --nombre "Promociones de Amazon México" --cada 24 -- /bin/bash -c '/usr/bin/flock -n -E 75 /tmp/promos-amazon-mx.lock docker exec orbit-app-1 python -m app.promos ingest --platform amazon_mx' >> /mnt/data/appdata/orbit/logs/promos.log 2>&1
+# job_key=promos:amazon_us  PROMOCIONES 01 P4: solo lectura de Amazon US; 06:10 UTC deja 5 min entre MX y US y cae antes de ingest:structure (06:45)
+10 6 * * * /usr/local/bin/cron-avisa --nombre "Promociones de Amazon Estados Unidos" --cada 24 -- /bin/bash -c '/usr/bin/flock -n -E 75 /tmp/promos-amazon-us.lock docker exec orbit-app-1 python -m app.promos ingest --platform amazon_us' >> /mnt/data/appdata/orbit/logs/promos.log 2>&1
el bloque Orbit del crontab de gon no es el canonico
respaldo=/mnt/data/appdata/orbit/archive/crontab-gon.20261205-170745.cron-orbit-prepara
bloque Orbit instalado
== (6) interruptores frente a SHA_PREVIO
ninguna clave cambia
== DESPLEGADO c95941894f0d132b519dc0445ac4a3bd37c6415d (checklist.sh lo pasa a verificado)
== fin UTC: 2026-12-05T17:08:09Z ==
EXIT=0
```

Las dos lineas nuevas del crontab de `gon` quedaron instaladas y son las del bloque canonico:

```
5 6 * * * /usr/local/bin/cron-avisa --nombre "Promociones de Amazon México" --cada 24 -- /bin/bash -c '/usr/bin/flock -n -E 75 /tmp/promos-amazon-mx.lock docker exec orbit-app-1 python -m app.promos ingest --platform amazon_mx' >> /mnt/data/appdata/orbit/logs/promos.log 2>&1
10 6 * * * /usr/local/bin/cron-avisa --nombre "Promociones de Amazon Estados Unidos" --cada 24 -- /bin/bash -c '/usr/bin/flock -n -E 75 /tmp/promos-amazon-us.lock docker exec orbit-app-1 python -m app.promos ingest --platform amazon_us' >> /mnt/data/appdata/orbit/logs/promos.log 2>&1
```

## 3. Checklist de salud

Ejecutado en Git Bash con `unset OPENCODE_CONFIG_CONTENT` y `MOTOR_SHA=c9594189...`.
**`exit 0`.** Inicio `2026-12-05T17:08:20Z`.

```
OK    el SHA desplegado (c95941894f0d132b519dc0445ac4a3bd37c6415d) contiene c95941894f0d132b519dc0445ac4a3bd37c6415d
OK    migracion 0076_auto03_peldano_producto.sql aplicada
OK    migracion 0077_auto03_evaluacion_producto.sql aplicada
OK    migracion 0078_auto03_retiro_decision.sql aplicada
OK    migracion 0079_auto03_vista_impulso.sql aplicada
OK    migracion 0080_auto03_retiro_desde_ciclo.sql aplicada
OK    migracion 0081_orbit07_proteccion_venta.sql aplicada
OK    migracion 0082_claridad01_entidad_inerte.sql aplicada
OK    migracion 0083_arreglos01_costos_sin_compuerta.sql aplicada
OK    migracion 0084_arreglos01_impulso_desarmado.sql aplicada
OK    migracion 0085_arreglos01_ledger_reatribucion.sql aplicada
OK    migracion 0086_arreglos02_cargos.sql aplicada
OK    migracion 0087_arreglos03_devoluciones_meli.sql aplicada
OK    migracion 0088_arreglos03_ledger_original.sql aplicada
OK    migracion 0089_arreglos03_reputacion_avisada.sql aplicada
OK    migracion 0090_arreglos03_error_cierra_por_observacion.sql aplicada
OK    migracion 0091_arreglos03_sin_precio_cap.sql aplicada
OK    migracion 0092_temporada01_margen_vigente.sql aplicada
OK    migracion 0093_estimacion_s4_caja_real_mx.sql aplicada
OK    migracion 0093_temporada01_episodio.sql aplicada
OK    migracion 0094_arreglos05_ciclo_origen.sql aplicada
OK    migracion 0095_arreglos05_evidencia_previa.sql aplicada
OK    migracion 0096_arreglos05_regreso_destino_efectivo.sql aplicada
OK    migracion 0097_arreglos05_reposicion.sql aplicada
OK    migracion 0098_arreglos05_indice_shadow.sql aplicada
OK    migracion 0099_arreglos05_tope_ciclo.sql aplicada
OK    migracion 0100_arreglos05_k_us_s4.sql aplicada
OK    migracion 0101_adopta_grupos_legado.sql aplicada
OK    migracion 0102_envios01_seguimiento.sql aplicada
OK    migracion 0103_envios01_ventana_cierre.sql aplicada
OK    migracion 0104_auto04_ubicacion.sql aplicada
OK    migracion 0105_pausa_economica_v2.sql aplicada
OK    migracion 0106_meli_ads_01.sql aplicada
OK    migracion 0107_meli_campanas_01.sql aplicada
OK    migracion 0108_promociones01_lista.sql aplicada
OK    migracion 0109_promociones01.sql aplicada
OK    bloque Orbit igual al canonico
OK    /mnt/data/appdata/orbit/refresh_estimacion.sh es el de tools/
OK    /health 200
== CHECKLIST VERDE c95941894f0d132b519dc0445ac4a3bd37c6415d
```

Estado posterior (solo lectura):

- `/health` -> `{"status":"ok"}` HTTP `200`.
- `precio_modo_global` = `shadow` (intacto).
- Crontab de `gon`: las **3** lineas `promos:*` (`promos:meli` 12:58, `promos:amazon_mx` 06:05,
  `promos:amazon_us` 06:10) con sus comentarios `job_key`.
- Lineas de precio sin cambios: `10 13 * * *` y `10 15-23/2 * * *` de Amazon y de MeLi.
- `docker top orbit-app-1` sin procesos `app.cli`/`app.promos` (`0`).
- `$SRV/despliegue/sha` = `c95941894f0d132b519dc0445ac4a3bd37c6415d`.
- `ultimo.env`:

```
MOTOR_SHA=c95941894f0d132b519dc0445ac4a3bd37c6415d
ESTADO=guardas
SHA_PREVIO=d021d636aa5b225ac3256a1d5904644046ec3dad
CODIGO=predeploy-20261205-170506
CRON_ARCHIVO=/mnt/data/appdata/orbit/archive/crontab-gon.20261205-170745.cron-orbit-prepara
CRON=orbit
ESTADO=desplegado
ESTADO=verificado
```

## 4. Ingestas de solo lectura de Amazon

Ejecutadas en `goncloud`, una tras otra, con `docker exec orbit-app-1 python -m app.promos ingest`
(usan `ORBIT_DSN_INGEST`; sin DSN fallan en cerrado). Inicio `2026-12-05T17:10:58Z`.

### 4.1 `amazon_mx`

```
== inicio amazon_mx UTC: 2026-12-05T17:10:58Z ==
promos_amazon_mx: run=2327 ok=True escritos=0 omitidos=0 llamadas=2
== exit amazon_mx = 0 ==
== fin amazon_mx UTC: 2026-12-05T17:11:12Z ==
```

`ingest_run` 2327 (`orbit_read`):

```
2327|promos_amazon_mx|amazon_mx|t|2026-12-05 17:11:01.581249+00|2026-12-05 17:11:12.216159+00|0|0|2|10.634910|
```

(`id|source|platform|ok|started_at|finished_at|rows_written|rows_skipped|llamadas|duracion_s|skip_reason`)

### 4.2 `amazon_us`

```
== inicio amazon_us UTC: 2026-12-05T17:11:12Z ==
promos_amazon_us: run=2328 ok=True escritos=0 omitidos=0 llamadas=2
== exit amazon_us = 0 ==
== fin amazon_us UTC: 2026-12-05T17:11:26Z ==
```

`ingest_run` 2328:

```
2328|promos_amazon_us|amazon_us|t|2026-12-05 17:11:15.482998+00|2026-12-05 17:11:26.079214+00|0|0|2|10.596216|
```

### 4.3 Respuesta real de `searchPromotions`

`llamadas=2` es exactamente lo que hace la corrida sin promociones: la llamada de estados
abiertos (`PROCESSING,UPCOMING,RUNNING,CANCELLING`, sin `updateDateAfter`) y la de estados
cerrados (`EXPIRED,CANCELLED,FAILED`). En la **primera** corrida de cada plataforma no hay
corrida `ok` previa, asi que la llamada de cerradas va **tambien sin** `updateDateAfter`; no
se gastan llamadas a `getPromotion`/`getSelection` porque no hay ninguna promocion.

Sonda de solo lectura (`limit=100`, `revision=ANY`, mercado real de cada plataforma) con el
mismo `SpapiClient` del contenedor; solo imprime estado y forma del cuerpo:

```
amazon_mx abiertas: http=200 claves=['promotions', 'totalResults'] totalResults=0 promotions=lista n=0 pagination=None
amazon_mx cerradas_sin_filtro: http=200 claves=['promotions', 'totalResults'] totalResults=0 promotions=lista n=0 pagination=None
amazon_us abiertas: http=200 claves=['promotions', 'totalResults'] totalResults=0 promotions=lista n=0 pagination=None
amazon_us cerradas_sin_filtro: http=200 claves=['promotions', 'totalResults'] totalResults=0 promotions=lista n=0 pagination=None
SONDA_OK 2026-12-05T17:12:25.942704+00:00
```

Conclusion: Amazon responde **HTTP 200 con `promotions: []` y `totalResults: 0`** en las cuatro
consultas, incluida cerradas **sin** filtro de fecha. La cuenta no tiene promociones dadas de
alta, asi que `escritos=0` y `omitidos=0` son el resultado correcto, no un fallo del lector:
no hay filas que proyectar. `v_promo_vigente` no tiene filas de Amazon; las de MeLi siguen
intactas (`por_promocion` 100, `por_publicacion` 172).

## 5. `p4.sh` (solo lectura)

Ejecutado en Git Bash con `unset OPENCODE_CONFIG_CONTENT`. **`exit 0`.** Inicio
`2026-12-05T17:12:38Z`, fin `2026-12-05T17:13:10Z`.

```
== PROMOCIONES 01 P4: comprobacion de despliegue (solo lectura) ==
ok: 0109 aplicada
-- Ultima corrida promos_amazon_mx
    corrida=2327 ok=t llamadas=2 duracion=10.634910s
ok: promos_amazon_mx: rendimiento 10.634910s (tope 120s)
-- Ultima corrida promos_amazon_us
    corrida=2328 ok=t llamadas=2 duracion=10.596216s
ok: promos_amazon_us: rendimiento 10.596216s (tope 120s)
-- v_promo_vigente contra relectura de solo lectura (Amazon)
ok: amazon_mx: amazon_promociones cuadra con searchPromotions (0 promocion(es))
ok: amazon_mx: amazon_listings cuadra con las ventanas vigente_o_futuro (0 ventana(s))
ok: amazon_us: amazon_promociones cuadra con searchPromotions (0 promocion(es))
ok: amazon_us: amazon_listings cuadra con las ventanas vigente_o_futuro (0 ventana(s))
RESULTADO_PYTHON: ok

RESULTADO: OK
```

## 6. `p5.sh` (solo lectura)

Ejecutado en Git Bash con `unset OPENCODE_CONFIG_CONTENT`. **`exit 0`.** Inicio
`2026-12-05T17:13:18Z`, fin `2026-12-05T17:13:45Z`.

```
== PROMOCIONES 01 P5: comprobacion de despliegue (solo lectura) ==
ok: 0109 aplicada
-- meli
ok: GET /promociones?plataforma=meli -> 200
ok: meli: conteos por promocion cuadran con v_promo_vigente (2 promocion(es))
-- amazon_mx
ok: GET /promociones?plataforma=amazon_mx -> 200
ok: amazon_mx: conteos por promocion cuadran con v_promo_vigente (0 promocion(es))
-- amazon_us
ok: GET /promociones?plataforma=amazon_us -> 200
ok: amazon_us: conteos por promocion cuadran con v_promo_vigente (0 promocion(es))
-- tiempo de respuesta: /promociones=0.089784s /cortes=0.542741s (tope 1.5s)
ok: /promociones dentro del tope (0.089784s)

RESULTADO: OK
```

`/promociones` respondio en **0.0898 s** contra **0.5427 s** de `/cortes`, ambas en la misma
corrida y por debajo del tope de 1.5 s.

## 7. Marcha atras (solo codigo)

- **NUNCA `rollback.sh` para esta ola.** El diario de `c9594189` anota
  `CODIGO=predeploy-20261205-170506` y `CRON=orbit`, pero **ninguna** `MIGRACION=` (las dos
  salieron «ya aplicada»). Correr `rollback.sh` restauraria el codigo de `d021d636` y el
  crontab anterior desde `crontab-gon.20261205-170745.cron-orbit-prepara`, es decir, dejaria
  produccion como la Ola 2 mientras el diario dice `revertido`; no es la marcha atras de esta
  ola ni la que pidio el coordinador.
- **La marcha atras es SOLO de codigo:** `git revert` de los dos merges **en orden** y un solo
  `desplegar.sh` con el SHA resultante:
  - `git revert -m 1 c9594189` revierte P5 (PR #859: pantalla `/promociones`, lectura y
    evaluacion).
  - `git revert -m 1 69f72b2f` revierte P4 (PR #858: ingesta de Amazon y las dos lineas de
    cron).
  - `MOTOR_SHA=<nuevo-sha> bash tools/despliegue/desplegar.sh` con el commit del revert.
- **Ojo: el paso 5b por si solo NO puede quitar las dos lineas.** El
  `crontab-orbit.txt` del SHA revertido es el de `d021d636`, con dos lineas `cron-avisa`
  menos; `cron_orbit revisa` falla y `cron_orbit prepara` (`prepara_reemplazo` en
  `tools/despliegue/cron_orbit.sh`) cuenta las lineas `cron-avisa` antes y despues y sale con
  `ABORTA: el bloque canonico dejaria menos avisos (40 < 42); no escribo` (invariante de
  ARREGLOS 01 N: el instalador nunca baja avisos). Medido en el servidor: el crontab vigente
  tiene **42** lineas `cron-avisa` y el respaldo previo al despliegue **40**, y el diff del
  bloque es exactamente las dos lineas `promos:amazon_mx` y `promos:amazon_us`.
  `desplegar.sh` en ese caso sale **`exit 1` («no pude preparar el bloque Orbit del crontab»)
  DESPUES de cambiar el codigo, recrear `orbit-app-1` y escribir `$SRV/despliegue/sha`**: el
  diario queda en `ESTADO=guardas` con `CODIGO=`, que no es un estado terminal; el checklist no
  pasa, otro `desplegar.sh` aborta por ese diario y las dos lineas `promos:amazon_*` se quedan
  instaladas fallando a diario (en `d021d636` `PLATAFORMAS` solo tiene `meli`, asi que argparse
  sale 2 y `cron-avisa` avisa). Si lo corre el motor, ese `exit 1` dispara `rollback.sh`, que
  restaura el codigo de `c9594189` y deshace la marcha atras.
- **Orden correcto: primero se quita el bloque con `restaura` y despues se despliega el
  revert.** `cron_orbit.sh restaura` es la reversa del instalador y **no aplica la guarda de
  avisos**. El script no vive en `$SRV/tools` (el `Dockerfile` solo copia sus 7 tools), asi
  que se transmite desde un checkout del repo, igual que lo hace el motor:

  ```bash
  # 1) Devolver el bloque Orbit previo al despliegue. No aplica la guarda de avisos.
  git show c9594189:tools/despliegue/cron_orbit.sh \
    | ssh goncloud "ORBIT_CRON_ARCHIVO=/mnt/data/appdata/orbit/archive bash -s -- \
        restaura /mnt/data/appdata/orbit/archive/crontab-gon.20261205-170745.cron-orbit-prepara"
  #    -> "bloque Orbit restaurado" y deja respaldo nuevo en $SRV/archive

  # 2) Desplegar el revert. El paso 5b ahora dice "el bloque Orbit ya era el canonico"
  #    (revisa compara contra el crontab-orbit.txt del SHA revertido) y no pasa por prepara.
  MOTOR_SHA=<nuevo-sha> bash tools/despliegue/desplegar.sh
  ```

  Tras el paso 1 la app sigue siendo la de P4/P5 y ya no tiene las lineas de Amazon: una
  ventana sin ingesta de promociones de Amazon (que hoy escribe 0) y sin ningun otro efecto,
  porque nada mas lee esas lineas.
- **Si ya se corrio el `desplegar.sh` del revert y 5b aborto:** correr el paso 1 de arriba y
  volver a correr el mismo `desplegar.sh` con el mismo `MOTOR_SHA`. El diario no es terminal
  pero es del mismo SHA, asi que lo **reanuda** (`reanudo la corrida de <sha>`), reutiliza el
  respaldo de codigo ya anotado, reescribe el codigo y el `sha`, y en 5b encuentra el bloque ya
  canonico.
- **No hay migracion que revertir.** `0108` y `0109` se quedan aplicadas: son aditivas, el
  codigo de la Ola 1/2 no las necesita y el codigo anterior no las lee; sus filas son historia
  inmutable (`prohibir_mutacion`). Revertir tambien P2/P3 queda fuera de esta ola.
- Respaldos de referencia: codigo y esquema previos en
  `despliegue/predeploy-20261205-170506` (incluye `esquema.sql`), crontab previo en
  `archive/crontab-gon.20261205-170745.cron-orbit-prepara`.
- Restaurar el esquema completo **no** es la marcha atras: revertiria tambien escrituras ajenas
  posteriores.

## 8. Resumen

| Paso | Resultado |
|---|---|
| Verificacion del SHA | `c9594189` contiene `69f72b2f` (P4) y `c9594189` (P5); es descendiente de `d021d636` |
| Despliegue `c9594189` | `== DESPLEGADO`, exit 0 (17:07:26Z el `sha`, 17:08:09Z fin) |
| Cron | 2 lineas nuevas instaladas (`promos:amazon_mx` 06:05, `promos:amazon_us` 06:10); bloque canonico |
| Checklist | VERDE, `/health` 200, `precio_modo_global=shadow`, diario `verificado` |
| Ingesta `amazon_mx` | run 2327 `ok=t`, 0 escritos, 0 omitidos, 2 llamadas, 10.63 s |
| Ingesta `amazon_us` | run 2328 `ok=t`, 0 escritos, 0 omitidos, 2 llamadas, 10.60 s |
| `p4.sh` | `RESULTADO: OK`, exit 0 |
| `p5.sh` | `RESULTADO: OK`, exit 0 (`/promociones` 0.0898 s) |
| Escrituras a Amazon / MeLi | ninguna (solo GET) |
| Motor de precios | no se disparo; `precio_modo_global=shadow` |
| `bridge` / `accounting` | no se tocaron |
| Avisos | ninguno |
