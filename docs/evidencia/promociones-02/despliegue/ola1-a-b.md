# PROMOCIONES 02 — Ola 1 (PR A + PR B): despliegue en goncloud

Bloque de despliegue de la Ola 1 sobre `origin/master`
`613a69007b27b9de05ecbeb5262a06b5bda8d1e4`. Todo lo de aqui es **solo lectura
contra produccion** salvo el despliegue del motor y la migracion `0111` (la
autorizo David). No hubo ninguna escritura a plataformas externas: ni MeLi ni
Amazon recibieron POST/PUT/PATCH/DELETE. No se disparo el motor de precios ni
se tocaron `promos_escritura`, `precio_modo_global`, `bridge` ni `accounting`.

- **SHA desplegado:** `613a69007b27b9de05ecbeb5262a06b5bda8d1e4` (`613a6900`)
- **SHA previo en produccion:** `f705e0cd6dbd11c162c48f3f4d8a49851cafc1bf`
- **Migracion aplicada:** `migrations/0111_promociones02_actor.sql`
- **Hora del despliegue (UTC):** inicio `2026-12-06T00:16:59Z`, fin
  `2026-12-06T00:20:20Z` (`/health` 200 y `sha` escrito).
- **Resultado:** desplegar `0`, checklist VERDE, a.sh `OK`, b.sh Parte 1 `OK`.

## 1. Respaldo del esquema antes de aplicar 0111

Ejecutado **antes** de desplegar, con `-U orbit`, a
`/mnt/data/appdata/orbit/backups/schema-pre-0111-2026-12-06.sql`
(2026-12-06T00:13:44Z):

```
-rw------- 1 root root 792830 Dec  6 00:13 /mnt/data/appdata/orbit/backups/schema-pre-0111-2026-12-06.sql
e1b6ad03709870727eb00c43d78b2c2c207e4f2a402358f85ec102a6ba0be2d8  /mnt/data/appdata/orbit/backups/schema-pre-0111-2026-12-06.sql
```

- **Bytes:** 792830
- **Modo:** `600` (`-rw-------`), dueno `root:root`
- **sha256:** `e1b6ad03709870727eb00c43d78b2c2c207e4f2a402358f85ec102a6ba0be2d8`
- Dump completo (`PostgreSQL database dump complete`) de PostgreSQL 16.15; no
  trae `promo_accion_actor_no_vacio` (confirma que es de **antes** de 0111).

## 2. Estado ANTES de desplegar (medido con `orbit_read`)

- `promo_accion`: **0 filas**.
- `promo_accion.actor` (sonda 0111): `f` (pendiente).
- `config_version.settings` vigente:
  ```json
  {
    "promos_escritura": { "meli": "live", "amazon_mx": "live", "amazon_us": "live" },
    "precio_modo_global": "shadow"
  }
  ```

El ensayo del motor (`desplegar.sh --ensayo`, solo lectura) confirmo: guardas
libres (`true|0|0|0|0`), unica migracion pendiente = `0111`, ninguna clave
cambia, bloque Orbit ya canonico y `refresh_estimacion.sh` ya del SHA.

## 3. Despliegue del motor (`desplegar.sh`, exit 0)

`MOTOR_SHA=613a69007b27b9de05ecbeb5262a06b5bda8d1e4 bash tools/despliegue/desplegar.sh`

Salida relevante (UTC 2026-12-06T00:16:59Z → 00:20:20Z):

```
MOTOR_SHA=613a69007b27b9de05ecbeb5262a06b5bda8d1e4 SHA_PREVIO=f705e0cd6dbd11c162c48f3f4d8a49851cafc1bf
== (1) guardas (plazo comun 600s)
guardas libres
== (2) monotonia
== (3) respaldo
respaldo /mnt/data/appdata/orbit/despliegue/predeploy-20261206-001728 completo
== (4) migraciones de la receta ...
ya aplicada: 0076_auto03_peldano_producto.sql
...
ya aplicada: 0110_promociones01_acciones.sql
aplicada: 0111_promociones02_actor.sql
== (5) codigo de 613a69007b27b9de05ecbeb5262a06b5bda8d1e4
md5 OK: 364 archivos
/mnt/data/appdata/orbit/refresh_estimacion.sh = tools/refresh_estimacion.sh de 613a69007b27b9de05ecbeb5262a06b5bda8d1e4
imagen construida (el contenedor vivo no se toco)
espero a que orbit-app-1 no tenga procesos app.cli (plazo 600s)
 Container orbit-app-1 Recreated
recreado; /health 200; /mnt/data/appdata/orbit/despliegue/sha = 613a69007b27b9de05ecbeb5262a06b5bda8d1e4
== (5b) bloque de cron de Orbit
bloque Orbit igual al canonico
== (6) interruptores frente a SHA_PREVIO
ninguna clave cambia
== DESPLEGADO 613a69007b27b9de05ecbeb5262a06b5bda8d1e4 (checklist.sh lo pasa a verificado)
DEPLOY_EXIT=0
```

## 4. Checklist de salud (`checklist.sh`, VERDE, exit 0)

`MOTOR_SHA=613a69007b27b9de05ecbeb5262a06b5bda8d1e4 bash tools/despliegue/checklist.sh`

```
OK    el SHA desplegado (613a69007b27b9de05ecbeb5262a06b5bda8d1e4) contiene 613a69007b27b9de05ecbeb5262a06b5bda8d1e4
OK    migracion 0076_auto03_peldano_producto.sql aplicada
...   (0077..0110 aplicadas)
OK    migracion 0111_promociones02_actor.sql aplicada
OK    bloque Orbit igual al canonico
OK    /mnt/data/appdata/orbit/refresh_estimacion.sh es el de tools/
OK    /health 200
== CHECKLIST VERDE 613a69007b27b9de05ecbeb5262a06b5bda8d1e4
CHECKLIST_EXIT=0
```

(La lista completa de migraciones 0076–0111 sale `OK` en la corrida real.)

## 5. Estado DESPUES de desplegar (medido con `orbit_read`, 2026-12-06T00:23Z)

- `promo_accion`: **0 filas** (sin cambio; el despliegue no escribe acciones).
- `promo_accion.actor` (sonda 0111): **`t`** (aplicada).
- `config_version.settings` vigente **intacto**:
  ```json
  {
    "promos_escritura": { "meli": "live", "amazon_mx": "live", "amazon_us": "live" },
    "precio_modo_global": "shadow"
  }
  ```
- `$SRV/despliegue/sha` = `613a69007b27b9de05ecbeb5262a06b5bda8d1e4`.

**Confirmado:** los botones siguen `live` en las 3 plataformas, el motor de
precios sigue en `shadow` y `promo_accion` no cambio de conteo.

## 6. `a.sh` (comprobacion en vivo, solo lectura) — `RESULTADO: OK`

`PROMO_ACCION_ANTES=0 bash docs/evidencia/promociones-02/despliegue/a.sh`
(2026-12-06T00:23:38Z, exit 0):

```
OK    0111 aplicada: promo_accion.actor existe
OK    promo_accion: 0 filas (el despliegue no escribe acciones)
tope ok
OK    valida_tope: rechaza 100 y 69, acepta 90 sobre 100
amazon_mx ZU-8248-Y5J2 1988.0000 MXN
meli MLM1890080447 1889.0000 MXN
OK    precio_de_referencia responde para Amazon MX y MeLi
OK    meli: la pantalla muestra el tope de 30 %
OK    meli: hay un DEAL con referencia y Aplicar
OK    meli: los tipos no aplicables remiten al panel
OK    amazon_mx: la pantalla muestra el tope de 30 %
AVISO amazon_mx: hoy no hay filas amazon_listings; lo cubre orbit-verify
AVISO amazon_mx: hoy no hay filas amazon_promociones; lo cubre orbit-verify

Todas las comprobaciones de a.sh pasaron.
A_SH_EXIT=0
```

Los dos `AVISO` son no bloqueantes por diseno (hoy no hay filas de Amazon MX;
lo cubre `orbit-verify`).

## 7. `b.sh` Parte 1 (solo lectura de MeLi dentro del contenedor)

### 7.1 Primer intento (2026-12-06T00:24:03Z) — FALLA por filtro incompleto

`B_SOLO_PARTE1=1 bash docs/evidencia/promociones-02/despliegue/b.sh` → `exit 1`:

```
-- Parte 1: estado_vivo con lector unico sobre una publicacion activa
FALLA: no hay ninguna publicacion activa fuera de v_promo_vigente
FALLA: Parte 1: estado_vivo con lector unico no cumplio
RESULTADO: FALLA (1 hallazgo/s)
```

Diagnostico (solo lectura): la ultima corrida `promos_meli` ok
(`2026-12-05T12:58:49Z`) tiene **272 filas, todas `estado = 'candidata'`
(71 externos)** y **0 ofertas `activa`/`pendiente`**. `v_promo_vigente` incluye
tambien las invitaciones `candidata`, asi que las **71/71** publicaciones MeLi
activas quedaban dentro del `NOT EXISTS` y no habia ningun candidato. No era un
defecto del codigo desplegado: `estado_vivo` sobre 3 activas (aunque dentro de la
vista) devolvio `en_promocion=False` con `/seller-promotions/items` **200 (solo
GET)**.

### 7.2 Ajuste (solo `b.sh`, 2 filtros + comentario de cabecera)

Filtro de candidatos de Parte 1: el `NOT EXISTS` sobre `v_promo_vigente` pasa a
contar solo ofertas activas/pendientes (las candidatas ya no excluyen):

```sql
   AND NOT EXISTS (SELECT 1 FROM v_promo_vigente v
                    WHERE v.platform = 'meli' AND v.externo = l.external_id
                      AND v.estado IN ('activa', 'pendiente'))
```

Mensaje de error cuando no hay candidatos: «no hay ninguna publicacion activa
sin promocion activa/pendiente en v_promo_vigente».

Evidencia de Parte 2: la cuenta de publicaciones vigentes ahora compara peras
con peras contra `en_promocion`:

```sql
SELECT count(DISTINCT externo) FROM v_promo_vigente
 WHERE platform = 'meli' AND estado IN ('activa', 'pendiente');
```

`bash -n docs/evidencia/promociones-02/despliegue/b.sh` → `SYNTAX_OK` (portable
GNU/BSD, sin cambios de dependencias).

### 7.3 Segundo intento (2026-12-06T00:27:18Z) — `RESULTADO: OK (Parte 1)`

`B_SOLO_PARTE1=1 bash docs/evidencia/promociones-02/despliegue/b.sh` → `exit 0`:

```
== PROMOCIONES 02 PR B: comprobacion de despliegue (solo lectura) ==
ok: 0108 y 0109 aplicadas (v_promo_vigente y precio_original_estado)
-- dia UTC evaluado: 2026-12-06
-- despliegue (B_DESDE_UTC) considerado desde: 2026-12-06T00:00:00Z

-- Parte 1: estado_vivo con lector unico sobre una publicacion activa
    MLM2158744542: en_promocion=False precio=1989.0/MXN promos_leidas=1 promos_estado=200
ok: MLM2158744542: en_promocion=False y /seller-promotions/items respondio (solo GET)

-- Para la Parte 2 (tras las 13:10 UTC) corre:
   B_DESDE_UTC=2026-12-06T00:27:30Z bash docs/evidencia/promociones-02/despliegue/b.sh
RESULTADO: OK (Parte 1)
B_SH_P1_RETRY_EXIT=0
```

## 8. Parte 2 de `b.sh` (paralela, no bloquea la Ola 2)

La Parte 2 **no** se corre en este bloque. Se evalua en paralelo sobre la corrida
programada principal de MeLi de las **2026-12-06T13:10Z**, con:

```
B_FECHA=2026-12-06 B_DESDE_UTC=2026-12-06T00:20:20Z \
  bash docs/evidencia/promociones-02/despliegue/b.sh
```

`B_DESDE_UTC` = instante del despliegue (`/health` 200 + `sha` escrito). Esta
Parte 2 **no frena la Ola 2**. Si fallara, se revierte **solo PR B** (ver
marcha atras).

Nota de riesgo medida: la ultima foto `promos_meli` tiene 0 ofertas
`activa`/`pendiente`, asi que el motor **no congela** ninguna publicacion por
promocion hoy (solo frena con `activa`/`pendiente`; ver
`app/meli/precio_mercado.py::_ofertas_vigentes_del_dia`), y el conteo de
decisiones de la corrida principal no deberia caer por este motivo.

## 9. Marcha atras (precisa)

### 9.1 PR A (migracion `0111` + codigo)

La `0111` agrega `promo_accion.actor` (opcional) y ajusta el trigger de
inmutabilidad. Es **aditiva**: el codigo anterior corre con ella aplicada.

- **Antes de la primera fila con `actor`** (es decir, con
  `SELECT count(*) FROM promo_accion WHERE actor IS NOT NULL = 0`) se puede
  deshacer la migracion con el motor:

  ```bash
  # confirmar que no hay filas con actor
  SELECT count(*) FROM promo_accion WHERE actor IS NOT NULL;   -- debe ser 0
  MOTOR_SHA=613a69007b27b9de05ecbeb5262a06b5bda8d1e4 bash tools/despliegue/rollback.sh
  ```

  `rollback.sh` corre la reversa `0111_reversa_promociones02_actor.sql`; si ya
  hubiera filas con `actor`, la reversa queda bloqueada a proposito (no se
  pierde el dato).

- **Despues de la primera fila con `actor`**: marcha atras **solo de codigo**,
  dejando la `0111` aplicada (columna opcional):

  ```bash
  git revert -m 1 9552b7614241d589442bc55872ab6ac366da5d72   # PR A
  # y 613a6900 si aplica (merge del ajuste de a.sh)
  MOTOR_SHA=<sha-del-revert> bash tools/despliegue/desplegar.sh
  ```

### 9.2 PR B (independiente)

Si la Parte 2 de `b.sh` fallara, se revierte **solo PR B** (sin tocar PR A ni la
`0111`):

```bash
git revert -m 1 57486fb001656ce6ff1458ca29d22740d0dcfbb2   # PR B
MOTOR_SHA=<sha-del-revert> bash tools/despliegue/desplegar.sh
```

## 10. Verificacion local

- `bash -n docs/evidencia/promociones-02/despliegue/b.sh` → OK.
- `pre-commit run --all-files` → ver notas del PR (gitleaks y conflictos).
- Este PR solo toca `docs/evidencia/promociones-02/despliegue/{b.sh,ola1-a-b.md}`.
