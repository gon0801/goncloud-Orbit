# PROMOCIONES 01 - Ola 4 (S5 + P6): despliegue, encendido de MeLi y verificacion en `goncloud`

- **Fecha de la corrida:** 2026-12-05 (UTC).
- **SHA desplegado:** `d904a40aa30fe27aaffe6c8f104a15d68934d45d` (merge del PR #863, P6, sobre
  `7b3869f9`, merge del PR #862, S5). Es tambien `origin/master` al iniciar la corrida.
- **SHA previo del servidor (Ola 3 / P4 + P5):** `c95941894f0d132b519dc0445ac4a3bd37c6415d`.
- **Migracion nueva:** `0110_promociones01_acciones.sql`, aplicada por el paso de migraciones del
  motor (`aplicada: 0110_promociones01_acciones.sql`). Su reversa
  `0110_reversa_promociones01_acciones.sql` existe en el SHA.
- **Resultado final:** despliegue `== DESPLEGADO` (exit 0), `== CHECKLIST VERDE` (exit 0),
  `p6.sh` con `RESULTADO: OK` (exit 0), encendido de MeLi `live` (exit 0) y
  `p6-encendido.sh` con `RESULTADO: OK` (exit 0).
- **Estado tras el encendido:** `promos_escritura.meli = live`, `promos_escritura.amazon_mx` y
  `promos_escritura.amazon_us` ausentes (equivalentes a `off`), `precio_modo_global = shadow`,
  `promo_accion` con **0 filas**.
- **Alcance:** el encendido solo habilita los botones de la pantalla de promociones; no escribe
  nada en Mercado Libre. No se disparo el motor de precios, no se cambio
  `precio_modo_global`, no se hizo ningun clic ni POST/DELETE real a MeLi ni a Amazon, no se
  tocaron `bridge` ni `accounting` y no se enviaron avisos.
- **Evidencia redactada:** no contiene secretos, tokens ni DSN.

## 1. Punto de partida

Antes de tocar produccion (`ssh goncloud`, solo lectura):

- `git rev-parse HEAD` en la copia de trabajo = `d904a40aa30fe27aaffe6c8f104a15d68934d45d`,
  igual a `origin/master`. Rama `docs/promociones-01-ola4-despliegue` sin cambios pendientes.
- `$SRV/despliegue/sha` = `c95941894f0d132b519dc0445ac4a3bd37c6415d` (Ola 3,
  `ESTADO=verificado`).
- Contenedores `orbit-db-1` y `orbit-app-1` arriba; `curl http://127.0.0.1:8010/health` -> `200`.
- Estado de la config vigente (`config_version` mas reciente, `19:31:07Z`):

  ```
  precio_modo_global|shadow
  promos_escritura.meli|<ausente/off>
  promo_accion_filas|0
  ```

  (`promo_accion` existe porque ya se corrio el despliegue del paso 2; la lectura de partida
  antes de desplegar se hizo contra `promo_observacion`, la unica tabla `promo%` de la 0109.)

## 2. Respaldo del esquema ANTES de la 0110

Ejecutado como `-U orbit` (no `orbit_admin`), sobre el host, redirigiendo la salida al disco del
servidor:

```
-rw------- 1 root root 778818 Dec  5 19:24 /mnt/data/appdata/orbit/backups/schema-pre-0110-2026-12-05.sql
90bd79e573b06e1b6689be1c86660740315ecd28e55bc39f3fa85badcaa3d826  /mnt/data/appdata/orbit/backups/schema-pre-0110-2026-12-05.sql
```

Comprobacion de que el respaldo es realmente **pre-0110**: el volcado no contiene
`promo_accion` (`grep -c promo_accion` -> `0`) y solo lista `CREATE TABLE public.promo_observacion`.
La base viva tampoco tenia `promo_accion` en ese momento.

## 3. Despliegue `d904a40a`

Ejecutado en Git Bash (Windows) con `unset OPENCODE_CONFIG_CONTENT` y
`MOTOR_SHA=d904a40aa30fe27aaffe6c8f104a15d68934d45d`. **`exit 0`.**

- Inicio: `2026-12-05T19:25:33Z` (`predeploy-20261205-192533`).
- Respaldo de codigo + esquema del motor: `/mnt/data/appdata/orbit/despliegue/predeploy-20261205-192533`.
- `md5 OK: 361 archivos`; `refresh_estimacion.sh` igual al del SHA.
- Imagen nueva: `sha256:f9f4c170420aed69289cbeb4d201e94293ee73814746263795aa9f06d1dc131e`.
- Contenedor recreado: `2026-12-05T19:27:57.824Z` (`StartedAt`).
- `$SRV/despliegue/sha` escrito: `2026-12-05T19:28Z`.
- Diario (`ultimo.env`): `ESTADO=guardas`, `MIGRACION=0110_promociones01_acciones.sql`,
  `ESTADO=desplegado`, `ESTADO=verificado`. `SHA_PREVIO=c9594189…`.
- Bloque de cron: `igual al canonico` (sin cambios). Interruptores: `ninguna clave cambia`.

Salida integra:

```
== (0) candado y diario
MOTOR_SHA=d904a40aa30fe27aaffe6c8f104a15d68934d45d SHA_PREVIO=c95941894f0d132b519dc0445ac4a3bd37c6415d
== (1) guardas (plazo comun 600s)
guardas libres
== (2) monotonia
== (3) respaldo
respaldo /mnt/data/appdata/orbit/despliegue/predeploy-20261205-192533 completo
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
aplicada: 0110_promociones01_acciones.sql
== (5) codigo de d904a40aa30fe27aaffe6c8f104a15d68934d45d
md5 OK: 361 archivos
/mnt/data/appdata/orbit/refresh_estimacion.sh = tools/refresh_estimacion.sh de d904a40aa30fe27aaffe6c8f104a15d68934d45d
```

El bloque de `docker compose build` (13 capas; `#9`–`#12` en `CACHED`, `#13`–`#20` en `COPY`
y `#21` exportando la imagen) se omite por ruido: termino con
`#21 naming to docker.io/library/orbit-app:latest done` y `Image orbit-app Built`.

```
imagen construida (el contenedor vivo no se toco)
espero a que orbit-app-1 no tenga procesos app.cli (plazo 600s)
 Container orbit-app-1 Recreate
 Container orbit-app-1 Recreated
 Container orbit-app-1 Starting
 Container orbit-app-1 Started
recreado; /health 200; /mnt/data/appdata/orbit/despliegue/sha = d904a40aa30fe27aaffe6c8f104a15d68934d45d
== (5b) bloque de cron de Orbit
bloque Orbit igual al canonico
el bloque Orbit ya era el canonico
== (6) interruptores frente a SHA_PREVIO
ninguna clave cambia
== DESPLEGADO d904a40aa30fe27aaffe6c8f104a15d68934d45d (checklist.sh lo pasa a verificado)
EXIT_CODE=0
```

## 4. Checklist de salud

`unset OPENCODE_CONFIG_CONTENT && MOTOR_SHA=d904a40a… bash tools/despliegue/checklist.sh`, exit 0.
Salida integra:

```
OK    el SHA desplegado (d904a40aa30fe27aaffe6c8f104a15d68934d45d) contiene d904a40aa30fe27aaffe6c8f104a15d68934d45d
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
== CHECKLIST VERDE d904a40aa30fe27aaffe6c8f104a15d68934d45d
EXIT_CODE=0
```

## 5. Comprobacion en modo `off` (`p6.sh`)

`unset OPENCODE_CONFIG_CONTENT && bash docs/evidencia/promociones-01/despliegue/p6.sh`, exit 0.
Salida integra:

```
== PROMOCIONES 01 P6: comprobacion de despliegue (solo lectura) ==
ok: 0110 aplicada (promo_accion con triggers e indices)
ok: promo_accion vacia
ok: modo efectivo de escritura de MeLi: off
ok: GET /promociones -> 200
ok: data-modo-escritura=off
ok: motivo «Modo apagado» presente
ok: Aplicar deshabilitado
nota: no hay filas en «Corriendo ahora»; Salir no se comprueba aqui

RESULTADO: OK
EXIT_CODE=0
```

Con `RESULTADO: OK` quedo autorizado el encendido.

## 6. Encendido de MeLi y su comprobacion

Comando (`19:31:12Z`):

```
ssh goncloud 'docker exec orbit-app-1 python -m app.promos modo --platform meli --modo live --actor coordinador'
```

```
escritura de promociones de meli: live (config_version=80)
EXIT_CODE=0
```

Es solo permiso de escritura en la config (`config_write.guarda_config`): no se hizo ninguna
llamada a Mercado Libre.

`unset OPENCODE_CONFIG_CONTENT && bash docs/evidencia/promociones-01/despliegue/p6-encendido.sh`,
exit 0. Salida integra:

```
== PROMOCIONES 01 P6: comprobacion del encendido (solo lectura) ==
ok: promos_escritura.meli = live
ok: GET /promociones -> 200
ok: data-modo-escritura=live
ok: texto «Modo encendido» presente
ok: Aplicar habilitado

RESULTADO: OK
EXIT_CODE=0
```

## 7. Invariantes finales (`orbit_read`, `19:31:29Z`)

```
precio_modo_global|shadow
promo_accion_filas|0
promos_escritura.meli|live
promos_escritura.amazon_mx|<ausente=off>
promos_escritura.amazon_us|<ausente=off>
config_version_max_id|80
```

- `precio_modo_global` sigue en `shadow`: el motor de precios no se toco ni se disparo.
- `promo_accion` con 0 filas: nadie escribio antes del encendido; los primeros clics son de
  David.
- Solo MeLi quedo en `live`; Amazon MX y US no tienen clave (la ausencia es `off` por diseno).

## 8. Marcha atras

### 8.1 Apagar los botones de MeLi (reversion rapida, sin tocar codigo ni base)

```bash
ssh goncloud 'docker exec orbit-app-1 python -m app.promos modo --platform meli --modo off --actor coordinador'
```

Es inmediato y no borra filas: el ledger `promo_accion` se conserva (regla 5) y la pantalla deja
de permitir clics.

**Como verificarlo sin un falso FALLA.** `p6.sh` mezcla dos familias de comprobaciones: la forma
de la 0110 y el modo `off`, mas una condicion propia del despliegue inicial,
`promo_accion` **vacia**. Esa ultima es la que deja de aplicar en cuanto David hace su primer
clic real. Con filas en el ledger, `p6.sh` imprime
`FALLA: promo_accion no esta vacia en el despliegue: alguien escribio antes del encendido` y sale
1 aunque el apagado haya funcionado. **Ese FALLA es esperado y no es una regresion**: solo es
valido en el arranque, antes de que exista cualquier accion, y hoy ya no es el caso una vez que
hay clics.

Tras apagar, cuenta unicamente el bloque de modo. En la salida de `p6.sh` deben seguir en `ok`:

```
ok: modo efectivo de escritura de MeLi: off
ok: GET /promociones -> 200
ok: data-modo-escritura=off
ok: motivo «Modo apagado» presente
ok: Aplicar deshabilitado
```

Si aparece `FALLA: promo_accion no esta vacia…` junto a esos cinco `ok`, el apagado esta bien y
no hay que escalar ni revertir codigo. `p6-encendido.sh` **no** sirve para esto: exige `live`.

Comprobacion directa que no depende del ledger (solo lectura). Tras apagar, la primera linea
imprime **`ausente`**, que **equivale a `off`**: `off` se guarda quitando la llave
(`config_write._aplica_promos_escritura` hace `pop` de la plataforma y, si no queda ninguna, quita
tambien `promos_escritura`; `modo_promos_escritura` trata la ausencia como `off`). La segunda
imprime `data-modo-escritura="off"`:

```bash
ssh goncloud "docker exec -i orbit-db-1 psql -U orbit_read -d orbit -X -A -t" <<'SQL'
select coalesce(settings->'promos_escritura'->>'meli', 'ausente')
  from config_version order by id desc limit 1;
SQL
ssh goncloud "curl -sS http://127.0.0.1:8010/promociones" \
  | grep -o 'data-modo-escritura="[a-z]*"' | head -n1
```

(Con MeLi encendido, el estado de esta corrida, imprime `live` y `data-modo-escritura="live"`);
eso si se ejecuto aqui. El caso apagado **no** se ejecuto en esta corrida y no se afirma medido:
se deduce del codigo (`off` quita la llave y la ausencia se lee como `off`) y es el mismo criterio
con el que `p6.sh` decide el modo.

### 8.2 Revertir el codigo

```bash
# d904a40a es un commit de merge: padres 7b3869f9 (master antes de P6) y 83b5bfe0
# (rama de P6). Sin `-m` git aborta con «is a merge but no -m option was given».
git revert -m 1 d904a40aa30fe27aaffe6c8f104a15d68934d45d
# luego, con el SHA de la reversa ya en master:
unset OPENCODE_CONFIG_CONTENT && MOTOR_SHA=<sha-de-la-reversa> bash tools/despliegue/desplegar.sh
```

`-m 1` toma el **padre 1** (`7b3869f9`, master antes de P6), asi que el revert quita P6 completo,
incluidos los archivos de la 0110. Es solo codigo: **no desaplica la migracion ya aplicada** (para
eso, `rollback.sh` y el limite de 8.3). Si mas adelante hay que volver a subir P6, hace falta un
revert del revert, no re-aplicar la 0110.

`rollback.sh` (`MOTOR_SHA=<el del diario> bash tools/despliegue/rollback.sh`) deshace **solo lo
anotado** en `ultimo.env` para ese SHA. En esta corrida lo anotado es
`MIGRACION=0110_promociones01_acciones.sql` y `CODIGO=predeploy-20261205-192533`; no hay lineas
`CLAVE=`, asi que la reversa del motor **no** apaga `promos_escritura.meli` por si sola: si se
quiere apagar, hacerlo primero con el comando de 8.1. `rollback.sh` ademas restaura `app/` y
`tools/` del respaldo, reconstruye la imagen, espera `/health` 200 y devuelve `sha` a
`c9594189…`; termina en `ESTADO=revertido` (sale 1) o `ESTADO=rollback_incompleto` con
`PENDIENTE=` (sale 2).

### 8.3 Limite importante de la reversa 0110

La reversa `0110_reversa_promociones01_acciones.sql` **solo** retira la migracion mientras
`promo_accion` este **vacia**: cuenta las filas y, si encuentra alguna, aborta con
`restrict_violation` («no se borra el ledger de escrituras de promociones»). Con el primer clic
real de David, `rollback.sh` que intente deshacer la 0110 quedara en
`rollback_incompleto`/`PENDIENTE` y produccion se quedaria con el codigo revertido y la
migracion aplicada.

Ese es el camino previsto: **adelante se revierte solo el codigo** (`git revert` + despliegue) y
la 0110 se queda aplicada; el codigo anterior no lee `promo_accion`. Retirar la tabla con datos
es decision del dueno, con respaldo verificado y procedimiento aparte (regla 7), no algo que se
ejecute desde este runbook.

### 8.4 Si hace falta restaurar el esquema del respaldo pre-0110

El volcado `schema-pre-0110-2026-12-05.sql` (sha256 `90bd79e5…`) es la foto del esquema antes de
la 0110. No se restaura un backup completo como rollback rutinario: revertiria tambien escrituras
ajenas posteriores. Solo aplica a una recuperacion excepcional decidida por el dueno.
