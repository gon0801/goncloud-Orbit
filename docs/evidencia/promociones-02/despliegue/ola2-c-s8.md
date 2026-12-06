# PROMOCIONES 02 — Ola 2 (PR C + S8): despliegue en goncloud

Bloque de despliegue de la Ola 2 sobre `origin/master`
`9d8aee975af8c2c2345e0b88bc8d4a008fadac8d`. Todo lo de aqui es **solo lectura
contra produccion** salvo el despliegue del motor (autorizado por David). Esta
ola **no trae migraciones SQL nuevas**. No hubo ninguna escritura a plataformas
externas: ni MeLi ni Amazon recibieron POST/PUT/PATCH/DELETE. No se disparo el
motor de precios ni se tocaron `promos_escritura`, `precio_modo_global`,
`bridge` ni `accounting`, y no se envio ningun aviso de Telegram.

- **SHA desplegado:** `9d8aee975af8c2c2345e0b88bc8d4a008fadac8d` (`9d8aee97`)
- **SHA previo en produccion:** `613a69007b27b9de05ecbeb5262a06b5bda8d1e4`
  (`613a6900`, Ola 1)
- **Contenido de la ola:** merge `4e30156a` (PR C: lectura, simulador e ingesta
  de promociones) y merge `9d8aee97` (PR #873, S8: sonda de descuentos en
  pedidos de MeLi, solo `docs/evidencia`).
- **Migraciones aplicadas:** **ninguna**. El paso (4) del motor encontro
  `0111_promociones02_actor.sql` y todas las anteriores como “ya aplicada”.
- **Ventana del despliegue (UTC):** inicio `2026-12-06T01:19:13Z`, fin
  `2026-12-06T01:22:24Z` (`/health` 200 y `sha` escrito).
- **Instante de corte (`DESDE_UTC`):** `2026-12-06T01:22:24Z`.
- **Resultado:** `desplegar.sh` `0`, `checklist.sh` VERDE, las 3 ingestas
  `ok=True` (exit 0), `c.sh` `RESULTADO: OK` (exit 0).

## 1. Estado ANTES de desplegar (medido con `orbit_read`)

- `$SRV/despliegue/sha` = `613a69007b27b9de05ecbeb5262a06b5bda8d1e4`.
- `promo_accion`: **0 filas**.
- `config_version.settings` vigente, claves de interes:
  ```json
  {
    "promos_escritura": { "meli": "live", "amazon_mx": "live", "amazon_us": "live" },
    "precio_modo_global": "shadow"
  }
  ```
- Guardas libres: `docker top orbit-app-1` sin procesos `app.cli`/`app.promos`
  (conteo `0`).
- Ultimas corridas `promos_*` antes del despliegue: `promos_meli` run 2322
  (`ok=t`, `2026-12-05T12:58:49Z`), `promos_amazon_mx` run 2327 y
  `promos_amazon_us` run 2328 (`ok=t`, `2026-12-05T17:11Z`).
- Rango `613a6900..9d8aee97`: `git diff --name-only` sobre `migrations/` sale
  **vacio** (sin migraciones nuevas), como exige la ola.

## 2. Despliegue del motor (`desplegar.sh`, exit 0)

`MOTOR_SHA=9d8aee975af8c2c2345e0b88bc8d4a008fadac8d bash tools/despliegue/desplegar.sh`

Salida relevante (UTC `2026-12-06T01:19:13Z` → `01:22:24Z`):

```
UTC_INICIO=2026-12-06T01:19:13Z
== (0) candado y diario
MOTOR_SHA=9d8aee975af8c2c2345e0b88bc8d4a008fadac8d SHA_PREVIO=613a69007b27b9de05ecbeb5262a06b5bda8d1e4
== (1) guardas (plazo comun 600s)
guardas libres
== (2) monotonia
== (3) respaldo
respaldo /mnt/data/appdata/orbit/despliegue/predeploy-20261206-011941 completo
== (4) migraciones de la receta ...
ya aplicada: 0076_auto03_peldano_producto.sql
...
ya aplicada: 0111_promociones02_actor.sql
== (5) codigo de 9d8aee975af8c2c2345e0b88bc8d4a008fadac8d
md5 OK: 364 archivos
/mnt/data/appdata/orbit/refresh_estimacion.sh = tools/refresh_estimacion.sh de 9d8aee975af8c2c2345e0b88bc8d4a008fadac8d
imagen construida (el contenedor vivo no se toco)
espero a que orbit-app-1 no tenga procesos app.cli (plazo 600s)
 Container orbit-app-1 Recreated
recreado; /health 200; /mnt/data/appdata/orbit/despliegue/sha = 9d8aee975af8c2c2345e0b88bc8d4a008fadac8d
== (5b) bloque de cron de Orbit
bloque Orbit igual al canonico
el bloque Orbit ya era el canonico
== (6) interruptores frente a SHA_PREVIO
ninguna clave cambia
== DESPLEGADO 9d8aee975af8c2c2345e0b88bc8d4a008fadac8d (checklist.sh lo pasa a verificado)
UTC_FIN=2026-12-06T01:22:24Z
DEPLOY_EXIT=0
```

**Confirmado:** exit `0`, `Container orbit-app-1 Recreated` (imagen nueva
`sha256:0e96bf20a9ea…`), `/health` 200, `sha = 9d8aee97`, **ninguna migracion
nueva aplicada** y ninguna clave de interruptores cambia.

## 3. Checklist de salud (`checklist.sh`, VERDE, exit 0)

`MOTOR_SHA=9d8aee975af8c2c2345e0b88bc8d4a008fadac8d bash tools/despliegue/checklist.sh`

```
OK    el SHA desplegado (9d8aee975af8c2c2345e0b88bc8d4a008fadac8d) contiene 9d8aee975af8c2c2345e0b88bc8d4a008fadac8d
OK    migracion 0076_auto03_peldano_producto.sql aplicada
...   (0077..0110 aplicadas)
OK    migracion 0111_promociones02_actor.sql aplicada
OK    bloque Orbit igual al canonico
OK    /mnt/data/appdata/orbit/refresh_estimacion.sh es el de tools/
OK    /health 200
== CHECKLIST VERDE 9d8aee975af8c2c2345e0b88bc8d4a008fadac8d
CHECKLIST_EXIT=0
```

Tras el checklist, `ultimo.env` queda con
`ESTADO=guardas` → `ESTADO=desplegado` → `ESTADO=verificado`.

## 4. Las 3 ingestas de solo lectura post-despliegue (exit 0)

Ejecutadas en `goncloud` despues de escribir `DESDE_UTC=2026-12-06T01:22:24Z`
(ventana `01:25:07Z` → `01:26:17Z`):

```
== INGESTA meli ==
promos_meli: run=2337 ok=True escritos=296 omitidos=0 llamadas=78
INGESTA_meli_EXIT=0
== INGESTA amazon_mx ==
promos_amazon_mx: run=2338 ok=True escritos=0 omitidos=0 llamadas=2
INGESTA_amazon_mx_EXIT=0
== INGESTA amazon_us ==
promos_amazon_us: run=2339 ok=True escritos=0 omitidos=0 llamadas=2
INGESTA_amazon_us_EXIT=0
```

`ingest_run` en la base confirma `ok=t` y hora de fin posterior al despliegue:

| run_id | source | ok | rows_written | rows_skipped | finished_at (UTC) |
|---|---|---|---|---|---|
| 2337 | `promos_meli` | `t` | 296 | 0 | `2026-12-06 01:25:48` |
| 2338 | `promos_amazon_mx` | `t` | 0 | 0 | `2026-12-06 01:26:02` |
| 2339 | `promos_amazon_us` | `t` | 0 | 0 | `2026-12-06 01:26:16` |

**Llamadas:** 78 a MeLi, 2 a Amazon MX y 2 a Amazon US. Todas son lecturas
(GET) del camino de ingesta; ninguna escritura a plataforma.

## 5. `c.sh` (comprobacion en vivo, solo lectura) — `RESULTADO: OK`

`C_DESDE_UTC=2026-12-06T01:22:24Z bash docs/evidencia/promociones-02/despliegue/c.sh`
(exit `0`):

```
-- corridas posteriores al despliegue (C_DESDE_UTC): 2026-12-06T01:22:24Z
OK    simulador: el listing de MeLi 1555 con amazon_us responde 422
OK    promos_meli: 1 corrida(s) ok despues de 2026-12-06T01:22:24Z
      promos_meli: ultima corrida ok 2026-12-06T01:25:48Z
OK    promos_amazon_mx: 1 corrida(s) ok despues de 2026-12-06T01:22:24Z
      promos_amazon_mx: ultima corrida ok 2026-12-06T01:26:02Z
OK    promos_amazon_us: 1 corrida(s) ok despues de 2026-12-06T01:22:24Z
      promos_amazon_us: ultima corrida ok 2026-12-06T01:26:16Z
OK    rows_skipped: toda corrida que cuenta filas saltadas explica su motivo

Todas las comprobaciones de c.sh pasaron.
C_SH_EXIT=0
```

Esto aplica la nota P2 #1 de la auditoria: `C_DESDE_UTC` fija el corte en el
instante del despliegue, asi que `c.sh` exige corridas **posteriores** y no
puede pasar con fotos viejas.

## 6. Estado DESPUES de desplegar (medido con `orbit_read`)

- `$SRV/despliegue/sha` = `9d8aee975af8c2c2345e0b88bc8d4a008fadac8d`.
- `promo_accion`: **0 filas** (sin cambio; el despliegue no escribe acciones).
- `config_version.settings` vigente **intacto**:
  ```json
  {
    "promos_escritura": { "meli": "live", "amazon_mx": "live", "amazon_us": "live" },
    "precio_modo_global": "shadow"
  }
  ```

**Confirmado:** los botones siguen `live` en las 3 plataformas, el motor de
precios sigue en `shadow` y `promo_accion` no cambio de conteo.

## 7. Resultado de S8 (sonda de descuentos en pedidos de MeLi)

S8 no es codigo de producto: es una sonda de solo lectura documentada en
`docs/evidencia/promociones-02/sonda-descuentos-meli.{py,out.txt}`. Su salida
sellada concluye:

- **Conclusion (B) — descuentos sin compartidos.** Hay descuentos en pedidos,
  pero **ninguno co-fondeado** entre vendedor y plataforma.
- **37/37 descuentos son 100 % plataforma** (`vendedor=0`,
  `pedidos_con_aporte_plataforma_mayor_0 = 37`,
  `pedidos_con_aporte_vendedor_mayor_0 = 0`).
- **0 pedidos co-fondeados**
  (`pedidos_con_descuento_compartido_vendedor_y_plataforma_mayor_0 = 0`).
- **Forma de la API sellada** (respuestas 200): `1x` con
  `details=[cashback, counter_currency, coupon, items, supplier, type]`; `12x`
  con `details=[cashback, counter_currency, items, supplier, type]`; `24x` con
  `details=[coupon, items, supplier, type]`. Las respuestas 404 (219) traen
  `[cause, error, message, status]`.
- **Base fiscal sobre `sale` del ledger:** la tasa redonda de `referral_fee`,
  `isr_withheld` y `tax_withheld` cae en `sale` (no en `sale - plataforma` ni
  en `sale + plataforma`), lo que **confirma el supuesto conservador**.
- **PR D queda fuera del encargo** de esta ola.

Universo de la sonda: 256 pedidos de venta MeLi (ultimos 120 dias en
`ledger_event`), 37 con descuento, 219 sin descuento por 404, 0 fallidos y 0
accesos rechazados (`401/403 = 0`).

## 8. Marcha atras (precisa)

Esta ola **no aplico migraciones** y **no cambio claves**, asi que la marcha
atras es **solo de codigo**:

```bash
# 1) Deshacer el merge de PR C (el unico cambio de codigo de la ola).
git revert -m 1 4e30156a15f002795a1d5712abaefd4732950b22
# 2) Desplegar el SHA del revert con el motor.
MOTOR_SHA=<sha-del-revert> bash tools/despliegue/desplegar.sh
```

- **S8 es solo `docs/evidencia`** (sonda y su salida); no se despliega ni corre
  en produccion, por lo que **no requiere revert** para restaurar el runtime.
- No hace falta `rollback.sh` de la ola anterior: no hay `MIGRACION=` en el
  diario. Si se prefiere la reversa mecanica del motor, `MOTOR_SHA=9d8aee97… bash
  tools/despliegue/rollback.sh` restaura el codigo del respaldo
  `predeploy-20261206-011941` y el `sha` a `613a6900`, pero la via indicada por
  el encargo es el `git revert` de PR C.
- Las claves `promos_escritura` (live x3) y `precio_modo_global` (shadow) no se
  tocan en ningun caso, ni al desplegar ni al revertir.

## 9. Verificacion local

- `git rev-parse HEAD` = `9d8aee975af8c2c2345e0b88bc8d4a008fadac8d`.
- `git diff --name-only 613a6900..9d8aee97 -- migrations/` → vacio.
- `pre-commit run --all-files` → gitleaks y conflictos (ver notas del PR).
- Este PR solo agrega `docs/evidencia/promociones-02/despliegue/ola2-c-s8.md`.
