# PROMOCIONES 01 - Ola 5 (S7 + P7): despliegue y encendido de Amazon en `goncloud`

- **Fecha de la corrida:** 2026-12-05 (UTC).
- **SHA desplegado:** `f705e0cd6dbd11c162c48f3f4d8a49851cafc1bf` (merge del PR #866,
  `feat/promociones-01-p7`, sobre `84c77500`). Es tambien `origin/master` al iniciar la corrida.
- **SHA previo del servidor (Ola 4 / S5 + P6):** `d904a40aa30fe27aaffe6c8f104a15d68934d45d`.
- **Migraciones nuevas:** **ninguna**. La ola reutiliza `promo_accion` de la
  `0110_promociones01_acciones.sql`, ya aplicada en la Ola 4. El paso de migraciones del motor
  reporto las 36 migraciones de la receta como `ya aplicada`.
- **Resultado final:** despliegue `== DESPLEGADO` (exit 0), `== CHECKLIST VERDE` (exit 0),
  `p7.sh` con `RESULTADO: OK` (exit 0), encendido de `amazon_mx` y `amazon_us` a `live` (exit 0)
  y `p7-encendido.sh` con `RESULTADO: OK` (exit 0).
- **Estado tras el encendido:** `promos_escritura` = `{"meli": "live", "amazon_mx": "live",
  "amazon_us": "live"}`; `precio_modo_global = shadow`; `promo_accion` con **0 filas**.
- **Alcance:** el encendido solo habilita los botones de la pantalla de promociones para que
  David haga clic; no escribe nada en Amazon. No se disparo el motor de precios, no se cambio
  `precio_modo_global`, no se hizo ningun POST/PATCH/DELETE real a Amazon ni a MeLi, no se
  tocaron `bridge` ni `accounting` y no se enviaron avisos.
- **Evidencia redactada:** no contiene secretos, tokens ni DSN.

## 1. Punto de partida

Antes de tocar produccion:

- `git rev-parse HEAD` en la copia de trabajo = `f705e0cd6dbd11c162c48f3f4d8a49851cafc1bf`,
  igual a `origin/master`. Rama `docs/promociones-01-ola5-despliegue`, arbol limpio.
- `$SRV/despliegue/sha` = `d904a40aa30fe27aaffe6c8f104a15d68934d45d` (Ola 4,
  `ESTADO=verificado`).
- Contenedores `orbit-db-1` y `orbit-app-1` arriba (`pg_isready` -> `accepting connections`).
- Config vigente (`config_version` 80, `2026-12-05T19:31:13.479618Z`):

  ```
  {"meli": "live"}|shadow      -- promos_escritura|precio_modo_global
  promo_accion=0
  ```

  Amazon estaba ausente de `promos_escritura` (ausencia = `off`), como dejo la Ola 4.

## 2. Despliegue `f705e0cd`

Ejecutado en Git Bash (Windows) con `unset OPENCODE_CONFIG_CONTENT` y
`MOTOR_SHA=f705e0cd6dbd11c162c48f3f4d8a49851cafc1bf`. **`exit 0`.**

- Inicio: `2026-12-05T21:01:31Z` (`predeploy-20261205-210131`).
- Respaldo de codigo + esquema del motor: `/mnt/data/appdata/orbit/despliegue/predeploy-20261205-210131`.
- `md5 OK: 362 archivos`; `refresh_estimacion.sh` igual al del SHA.
- Imagen nueva: manifest list `sha256:6a4b9d51f652a270a70b4bc1cf0abd94bb80e1f2c27c029140f41d2652f5ea3b`
  (config `sha256:603ab08c727b21a8196b0b66033dc617b96866f504b3fad5d848a4f317db7be7`).
- Contenedor recreado: `2026-12-05T21:03:48.16197481Z` (`StartedAt`).
- `$SRV/despliegue/sha` escrito: `f705e0cd6dbd11c162c48f3f4d8a49851cafc1bf`.
- Diario (`ultimo.env`): `ESTADO=guardas`, `SHA_PREVIO=d904a40a…`,
  `CODIGO=predeploy-20261205-210131`, `ESTADO=desplegado`, `ESTADO=verificado`. Sin lineas
  `MIGRACION=`.
- Bloque de cron: `igual al canonico` (sin cambios). Interruptores: `ninguna clave cambia`.

Salida integra (el ruido de `docker compose build` se condensa: las capas `#9`-`#12` salieron
`CACHED`, `#13`-`#20` `COPY` y `#21` exporto la imagen; termino con
`#21 naming to docker.io/library/orbit-app:latest done` e `Image orbit-app Built`):

```
== (0) candado y diario
MOTOR_SHA=f705e0cd6dbd11c162c48f3f4d8a49851cafc1bf SHA_PREVIO=d904a40aa30fe27aaffe6c8f104a15d68934d45d
== (1) guardas (plazo comun 600s)
guardas libres
== (2) monotonia
== (3) respaldo
respaldo /mnt/data/appdata/orbit/despliegue/predeploy-20261205-210131 completo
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
ya aplicada: 0110_promociones01_acciones.sql
== (5) codigo de f705e0cd6dbd11c162c48f3f4d8a49851cafc1bf
md5 OK: 362 archivos
/mnt/data/appdata/orbit/refresh_estimacion.sh = tools/refresh_estimacion.sh de f705e0cd6dbd11c162c48f3f4d8a49851cafc1bf
imagen construida (el contenedor vivo no se toco)
espero a que orbit-app-1 no tenga procesos app.cli (plazo 600s)
 Container orbit-app-1 Recreate
 Container orbit-app-1 Recreated
 Container orbit-app-1 Starting
 Container orbit-app-1 Started
recreado; /health 200; /mnt/data/appdata/orbit/despliegue/sha = f705e0cd6dbd11c162c48f3f4d8a49851cafc1bf
== (5b) bloque de cron de Orbit
bloque Orbit igual al canonico
el bloque Orbit ya era el canonico
== (6) interruptores frente a SHA_PREVIO
ninguna clave cambia
== DESPLEGADO f705e0cd6dbd11c162c48f3f4d8a49851cafc1bf (checklist.sh lo pasa a verificado)
EXIT=0
```

## 3. Checklist de salud

`unset OPENCODE_CONFIG_CONTENT && MOTOR_SHA=f705e0cd… bash tools/despliegue/checklist.sh`,
**exit 0**, entre las `21:03:48Z` (recreacion) y las `21:07:05Z` (primer encendido). Salida
integra:

```
OK    el SHA desplegado (f705e0cd6dbd11c162c48f3f4d8a49851cafc1bf) contiene f705e0cd6dbd11c162c48f3f4d8a49851cafc1bf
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
OK    migracion 0110_promociones01_acciones.sql aplicada
OK    bloque Orbit igual al canonico
OK    /mnt/data/appdata/orbit/refresh_estimacion.sh es el de tools/
OK    /health 200
== CHECKLIST VERDE f705e0cd6dbd11c162c48f3f4d8a49851cafc1bf
EXIT=0
```

`/health` respondio 200 y `precio_modo_global` siguio en `shadow` (lo comprueba ademas
`p7-encendido.sh`). Ninguna migracion se aplico en esta corrida.

## 4. Comprobacion en modo `off` (`p7.sh`)

`unset OPENCODE_CONFIG_CONTENT && bash docs/evidencia/promociones-01/despliegue/p7.sh`,
**exit 0**, antes de encender. Salida integra:

```
== PROMOCIONES 01 P7: comprobacion de despliegue (solo lectura) ==
ok: 0110 con ventana_inicio y ventana_fin
ok: modo efectivo de Amazon: off en amazon_mx y amazon_us
ok: GET /promociones?plataforma=amazon_mx -> 200
ok: formulario: id="promos-amazon-form"
ok: formulario: name="precio_rebajado"
ok: formulario: name="inicio"
ok: formulario: name="fin"
ok: data-modo-escritura=off
ok: motivo «Modo apagado» presente
ok: Aplicar deshabilitado
ok: Salir habilitado con el modo apagado
ok: aviso de Seller Central presente
ok: modo efectivo de MeLi: live (P6 intacto)
ok: MeLi declara su modo guardado (data-modo-escritura=live)

RESULTADO: OK
EXIT=0
```

Esto confirma los cuatro puntos de P7: la 0110 trae `ventana_inicio`/`ventana_fin` (sin
migracion propia), Amazon en `off` en ambas plataformas, la pantalla de Amazon con formulario y
«Aplicar» deshabilitado, y MeLi intacto en `live` (P6).

## 5. Encendido de Amazon MX y US

Solo despues de `RESULTADO: OK` en `p7.sh`. En Git Bash con `unset OPENCODE_CONFIG_CONTENT`:

```
ssh goncloud 'docker exec orbit-app-1 python -m app.promos modo --platform amazon_mx --modo live --actor coordinador'
escritura de promociones de amazon_mx: live (config_version=81)
EXIT_MX=0

ssh goncloud 'docker exec orbit-app-1 python -m app.promos modo --platform amazon_us --modo live --actor coordinador'
escritura de promociones de amazon_us: live (config_version=82)
EXIT_US=0
```

`config_version` 81 se creo a las `2026-12-05T21:07:05.665318Z` y la 82 a las
`2026-12-05T21:07:09.187152Z`, ambas con `precio_modo_global = shadow`.

## 6. Comprobacion del encendido (`p7-encendido.sh`)

`unset OPENCODE_CONFIG_CONTENT && bash docs/evidencia/promociones-01/despliegue/p7-encendido.sh`,
**exit 0**. Salida integra:

```
== PROMOCIONES 01 P7: comprobacion del encendido (solo lectura) ==
ok: promos_escritura.amazon_mx = live y promos_escritura.amazon_us = live
ok: precio_modo_global = shadow (intacto)
ok: GET /promociones?plataforma=amazon_mx -> 200
ok: data-modo-escritura=live
ok: texto «Modo encendido» presente
ok: Aplicar habilitado

RESULTADO: OK
EXIT=0
```

## 7. Verificacion explicita (orbit_read y curl)

Lectura final a las `2026-12-05T21:08:10Z` (hora del servidor al consultar):

```
== promos_escritura y precio_modo_global (config_version vigente) ==
{"meli": "live", "amazon_mx": "live", "amazon_us": "live"}|shadow
== promo_accion filas ==
0
== GET /promociones por plataforma ==
meli | HTTP=200 | data-modo-escritura="live"
amazon_mx | HTTP=200 | data-modo-escritura="live"
amazon_us | HTTP=200 | data-modo-escritura="live"
```

Resumen:

| Comprobacion | Resultado |
| --- | --- |
| `promos_escritura.meli` | `live` |
| `promos_escritura.amazon_mx` | `live` |
| `promos_escritura.amazon_us` | `live` |
| `precio_modo_global` | `shadow` (intacto) |
| `promo_accion` filas | `0` |
| `GET /promociones` (meli) | 200 |
| `GET /promociones?plataforma=amazon_mx` | 200 |
| `GET /promociones?plataforma=amazon_us` | 200 |

## 8. Marcha atras

### 8.1 Apagado rapido (sin tocar codigo)

Apaga los botones de Amazon en el momento, sin desplegar ni tocar migraciones:

```bash
ssh goncloud 'docker exec orbit-app-1 python -m app.promos modo --platform amazon_mx --modo off --actor coordinador'
ssh goncloud 'docker exec orbit-app-1 python -m app.promos modo --platform amazon_us --modo off --actor coordinador'
```

`config_write` **borra la llave** al poner `off` (`_aplica_promos_escritura`: `off` quita la
llave y la ausencia es el apagado). Por eso el SQL mostrara `amazon_mx`/`amazon_us` ausentes,
que equivalen a `off`; no es un error. `promos_escritura.meli = live` no se toca (el mapa
conserva `meli`) y `promo_accion` no se modifica (sigue con las filas que tenga; hoy 0). La
pantalla vuelve a «Modo apagado» con «Aplicar» deshabilitado y «Salir» habilitado.

### 8.2 Revertir el codigo

Deshace el merge de la Ola 5 y despliega el resultado. **No se toca la 0110**, que la Ola 4
aplico y P6 sigue usando (es aditiva y el codigo anterior corre con ella aplicada):

```bash
git revert -m 1 f705e0cd6dbd11c162c48f3f4d8a49851cafc1bf
# con el SHA del commit de revert ya en master:
MOTOR_SHA=<sha-del-revert> bash tools/despliegue/desplegar.sh
```

El motor respalda, reconstruye la imagen y recrea `orbit-app-1`; su diario no anotara
`MIGRACION=`, asi que la 0110 queda intacta. Si solo se quiere volver al codigo de la Ola 4,
`MOTOR_SHA=f705e0cd… bash tools/despliegue/rollback.sh` restaura el codigo de
`SHA_PREVIO=d904a40a` y las claves anotadas (esta corrida no anoto ninguna), y tampoco toca la
0110.

## 9. Redaccion

Este documento no incluye secretos, tokens, credenciales ni DSN. Las lecturas usaron
`orbit_read` y `curl` por loopback; el encendido uso el unico camino de escritura de config
(`python -m app.promos modo`). No se ejecuto ningun POST/PATCH/DELETE contra Amazon ni MeLi, no
se disparo el motor de precios y no se enviaron avisos.
