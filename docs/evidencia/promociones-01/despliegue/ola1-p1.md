# PROMOCIONES 01 — Ola 1 (P1): despliegue y verificación en `goncloud`

- **Fecha de la corrida:** 2026-12-05 (UTC), madrugada del 2026-12-04 en America/Los_Angeles.
- **SHA desplegado:** `9a735a83b45dbadaabdeb707b0dbde0b52e5870f` (merge del PR #853).
- **SHA previo en el servidor:** `a4b05f5d85b15204576043323f45a1b128a72be8`.
- **Migración aplicada:** `0108_promociones01_lista.sql` (sonda en `t`).
- **Resultado:** `== DESPLEGADO`, `== CHECKLIST VERDE`, las tres ingestas `exit=0`, `p1.sh` con `RESULTADO: OK`.
- **Alcance:** solo lectura contra Amazon y Mercado Libre. No se escribió en ninguna plataforma, no se cambió el modo global del motor de precios (`precio_modo_global=shadow`, intacto), no se tocaron `bridge` ni `accounting` y no se enviaron avisos.
- **Evidencia redactada:** no contiene secretos, tokens ni DSN.

## 1. Punto de partida y auditoría del PR #853

- La rama `chore/promociones-01-ola1-evidencia` partía exactamente de `origin/master` = `9a735a83b45dbadaabdeb707b0dbde0b52e5870f`.
- PR #853 «feat(promociones-01): P1 migracion 0108 y observaciones de precio de lista»:
  - `state=MERGED`, `mergedAt=2026-12-05T04:36:08Z`, `mergeCommit=9a735a83b45dbadaabdeb707b0dbde0b52e5870f`, `headRefOid=fe26c517c3fca817255ace589d3a7d81ec88ed36` (base `22f1a376`).
  - Revisión de Opus (Ronda 1), review id `6200511037`, sobre `fe26c517`: «**Veredicto: aprobado, listo para integrar.** No encontré hallazgos P0/P1/P2 que requieran cambio.» → **0 P0/P1**.

## 2. Respaldo del esquema previo a la 0108

```
$ docker exec orbit-db-1 pg_dump -U orbit -d orbit --schema-only \
    > /mnt/data/appdata/orbit/backups/schema-pre-0108-2026-12-04.sql \
  && chmod 600 /mnt/data/appdata/orbit/backups/schema-pre-0108-2026-12-04.sql
== RESPALDO ==
-rw------- 1 root root 766242 Dec  5 04:38 /mnt/data/appdata/orbit/backups/schema-pre-0108-2026-12-04.sql
== BYTES ==
766242
== TABLAS ==
109
```

Verificación posterior: `766242 bytes modo=600 dueño=root:root`.

## 3. Ensayo (solo lectura) previo al despliegue

`MOTOR_SHA=9a735a83… bash tools/despliegue/desplegar.sh --ensayo` → `== ENSAYO OK`:

```
guardas (alias|ciclos running|harvest en cola|harvest jobs|app.cli): true|0|0|0|0
guardas: libres
monotonia: hay que desplegar
...
migracion pendiente: 0108_promociones01_lista.sql
claves: ninguna cambia
bloque Orbit igual al canonico
/mnt/data/appdata/orbit/refresh_estimacion.sh ya es el de 9a735a83b45dbadaabdeb707b0dbde0b52e5870f
```

## 4. Despliegue (`desplegar.sh`)

Se ejecutó en Git Bash (Windows) con `unset OPENCODE_CONFIG_CONTENT` y `MOTOR_SHA=9a735a83b45dbadaabdeb707b0dbde0b52e5870f`.

```
== (0) candado y diario
MOTOR_SHA=9a735a83b45dbadaabdeb707b0dbde0b52e5870f SHA_PREVIO=a4b05f5d85b15204576043323f45a1b128a72be8
== (1) guardas (plazo comun 600s)
guardas libres
== (2) monotonia
== (3) respaldo
respaldo /mnt/data/appdata/orbit/despliegue/predeploy-20261205-044106 completo
== (4) migraciones de la receta ...
ya aplicada: 0076_auto03_peldano_producto.sql
...
ya aplicada: 0107_meli_campanas_01.sql
aplicada: 0108_promociones01_lista.sql
== (5) codigo de 9a735a83b45dbadaabdeb707b0dbde0b52e5870f
md5 OK: 346 archivos
/mnt/data/appdata/orbit/refresh_estimacion.sh = tools/refresh_estimacion.sh de 9a735a83b45dbadaabdeb707b0dbde0b52e5870f
 Image orbit-app Building
[... build de la imagen: COPY app, tools/*, export ... DONE ...]
 Image orbit-app Built
imagen construida (el contenedor vivo no se toco)
espero a que orbit-app-1 no tenga procesos app.cli (plazo 600s)
 Container orbit-app-1 Recreate
 Container orbit-app-1 Recreated
 Container orbit-app-1 Starting
 Container orbit-app-1 Started
recreado; /health 200; /mnt/data/appdata/orbit/despliegue/sha = 9a735a83b45dbadaabdeb707b0dbde0b52e5870f
== (5b) bloque de cron de Orbit
bloque Orbit igual al canonico
el bloque Orbit ya era el canonico
== (6) interruptores frente a SHA_PREVIO
ninguna clave cambia
== DESPLEGADO 9a735a83b45dbadaabdeb707b0dbde0b52e5870f (checklist.sh lo pasa a verificado)
```

## 5. Checklist (`checklist.sh`)

```
OK    el SHA desplegado (9a735a83b45dbadaabdeb707b0dbde0b52e5870f) contiene 9a735a83b45dbadaabdeb707b0dbde0b52e5870f
OK    migracion 0076_auto03_peldano_producto.sql aplicada
...
OK    migracion 0107_meli_campanas_01.sql aplicada
OK    migracion 0108_promociones01_lista.sql aplicada
OK    bloque Orbit igual al canonico
OK    /mnt/data/appdata/orbit/refresh_estimacion.sh es el de tools/
OK    /health 200
== CHECKLIST VERDE 9a735a83b45dbadaabdeb707b0dbde0b52e5870f
```

## 6. Estado posterior al despliegue

Diario `$SRV/despliegue/ultimo.env`:

```
MOTOR_SHA=9a735a83b45dbadaabdeb707b0dbde0b52e5870f
ESTADO=guardas
SHA_PREVIO=a4b05f5d85b15204576043323f45a1b128a72be8
CODIGO=predeploy-20261205-044106
MIGRACION=0108_promociones01_lista.sql
ESTADO=desplegado
ESTADO=verificado
```

- `$SRV/despliegue/sha` = `9a735a83b45dbadaabdeb707b0dbde0b52e5870f`.
- `/health` → `{"status":"ok"} HTTP=200`.
- Sonda de la 0108: columnas `precio_original_estado` (MeLi) y `descuento_estado` (Listings) presentes (conteo = 1 cada una). Estructura nueva: `meli_publicacion_observation.precio_original numeric`, `precio_original_estado text`; `spapi_listing_estado_observation.our_price numeric`, `our_price_currency` (enum), `descuentos jsonb`, `descuento_estado text`.
- **Modo global del motor de precios intacto:** `precio_modo_global=shadow`.

## 7. Ingestas de solo lectura de P1

```
=== INICIO 2026-12-05T04:46:33Z ===
--- 1) spapi_listings amazon_mx ---
spapi_listings amazon_mx: run=2289 escritas=281 omitidas=61 skus=342 llamadas=342 segundos=93.1
EXIT_MX=0
--- 2) spapi_listings amazon_us ---
spapi_listings amazon_us: run=2290 escritas=127 omitidas=49 skus=176 llamadas=176 segundos=45.9
EXIT_US=0
--- 3) meli catalogo ---
catalogo meli: observadas=74 nuevos=0 actualizados=0 miembros=290 todos=73 alguno=1 ninguno=0 reconciliados=0 run=2291 skips={}
EXIT_MELI=0
=== FIN 2026-12-05T04:49:21Z ===
```

`ingest_run` de esas corridas:

```
id|source|platform|ok|started_at|finished_at|segundos|rows_written|rows_skipped
2289|spapi_listings|amazon_mx|t|2026-12-05 04:46:35.156609+00|2026-12-05 04:48:08.231679+00|93.08|281|61
2290|spapi_listings|amazon_us|t|2026-12-05 04:48:09.482335+00|2026-12-05 04:48:55.356436+00|45.87|127|49
2291|meli_catalogo||t|2026-12-05 04:49:20.797621+00|2026-12-05 04:49:20.81426+00|0.02|74|0
```

Filas escritas por esas corridas:

```
-- meli_catalogo (run 2291): filas | ninguno | con_original | ilegible | estado_nulo
2291|74|74|0|0|0

-- spapi_listings, ultima corrida ok por plataforma: platform|run|filas|ninguno|solo_vencidos|vigente_o_futuro|ilegible|estado_nulo|con_our_price
amazon_mx|2289|281|273|8|0|0|0|273
amazon_us|2290|127|114|13|0|0|0|127
```

Las 8 filas de MX y las 13 de US con ventanas están en `solo_vencidos` (ventanas vencidas), no en `vigente_o_futuro`: hoy no hay descuento vigente, como anticipaba la base del plan.

## 8. `p1.sh` — verificación contra producción (salida íntegra)

```
== PROMOCIONES 01 P1: comprobacion de despliegue (solo lectura) ==
ok: 0108 aplicada
-- MeLi: ultima corrida ok de meli_catalogo
    corrida: filas=74 sin_estado=0 ilegibles=0 con_original=0
ok: MeLi: precio_original_estado completo y sin ilegibles (74 filas, 0 con original)
-- Amazon: relectura de Listings y comparacion SKU por SKU
    amazon_mx: corrida=2289 filas=281
    amazon_mx status=BUYABLE con_precio=13
    amazon_mx status=BUYABLE,DISCOVERABLE con_precio=174
    amazon_mx status=BUYABLE,DISCOVERABLE sin_precio=1
    amazon_mx status=DISCOVERABLE con_precio=86
    amazon_mx status=DISCOVERABLE sin_precio=7
    amazon_mx: SKUs 'comprables' sin our_price en la API (Amazon no lo manda; la columna queda NULL): 8
      2F-SLPW-KLHJ status=DISCOVERABLE
      9O-8F1H-F6BJ status=DISCOVERABLE
      EE-ZBFM-K7SA status=DISCOVERABLE
      IJ-L6WR-HSNY status=DISCOVERABLE
      NF-Q037-UXP2 status=DISCOVERABLE
      T6-OF1W-1N6J status=DISCOVERABLE
      Y1-TG1F-AGVA status=BUYABLE,DISCOVERABLE
      Z1-A7V3-AVC3 status=DISCOVERABLE
ok: amazon_mx: our_price, moneda, ventanas y estado cuadran SKU por SKU
    amazon_us: corrida=2290 filas=127
    amazon_us status=BUYABLE,DISCOVERABLE con_precio=102
    amazon_us status=DISCOVERABLE con_precio=25
ok: amazon_us: our_price, moneda, ventanas y estado cuadran SKU por SKU
RESULTADO_AMAZON: ok
-- Rendimiento de spapi_listings por plataforma
ok: amazon_mx: 93.075070s contra mediana 77.861671s de 7 corridas (dentro de 20 %)
ok: amazon_us: 45.874101s contra mediana 40.168328s de 7 corridas (dentro de 20 %)

RESULTADO: OK
```

`exit=0`. Se leen los cuatro criterios del plan:

1. **MeLi:** 74 filas, `precio_original_estado` sin nulos y 0 `ilegible`.
2. **Amazon:** 0 `ilegible`, `descuento_estado` sin nulos, y `our_price`/moneda/ventanas/estado cuadran SKU por SKU contra una relectura en memoria de Listings (MX 281 y US 127 SKUs). Los 8 SKUs de MX sin `our_price` son los que Amazon no lo manda; la columna queda NULL y la comprobación lo documenta, sin inventar monto (regla 3).
3. **Rendimiento:** MX 93.08 s contra mediana 77.86 s (+19.5 %), US 45.87 s contra 40.17 s (+14.2 %); ambos dentro del +20 %.
4. `p1.sh` no ejecutó `extraer.sh` ni `listings_descuentos.sh` (no se sobrescribió ninguna salida versionada).

## 9. Marcha atrás

- **Las ingestas del despliegue ya escribieron en las columnas de la 0108**, así que la vía «código + reversa» **ya no está disponible**: la última corrida de MeLi dejó 74 filas con `precio_original_estado='ninguno'` (no nulo) y las de Amazon 408 filas con `descuento_estado` no nulo, 400 de ellas con `our_price`. `migrations/0108_reversa_promociones01_lista.sql` cuenta exactamente esas columnas (`precio_original`/`precio_original_estado` y `our_price`/`our_price_currency`/`descuentos`/`descuento_estado`), así que hoy aborta con `restrict_violation`. No es un defecto: la historia de las observaciones es inmutable (`prohibir_mutacion`) y no se borra.
- **No usar `rollback.sh` con este `MOTOR_SHA`.** Si se corre, `revierte` (`tools/despliegue/comun.sh:384-406`) restaura el código pero deja `ESTADO=rollback_incompleto`; cada `desplegar.sh` posterior abortaría en `desplegar.sh:110-112` («reversa pendiente»), y esa reversa nunca puede terminar porque las observaciones son inmutables. Eso bloquearía también la vía correcta de solo código, y con ella P2 y P3.
- **La marcha atrás es solo de código**, como fija el plan («Marcha atrás», `docs/superpowers/plans/2026-12-04-promociones01.md:91-94`): `git revert` del PR #853 y después `desplegar.sh`. La 0108 se queda aplicada; sus columnas son nulables y el código anterior no las lee, así que es compatible.
- Respaldos disponibles por si hicieran falta como referencia: esquema previo a la 0108 en `backups/schema-pre-0108-2026-12-04.sql` y código en `despliegue/predeploy-20261205-044106`. Restaurar el esquema completo no es la marcha atrás de la 0108 (revertiría escrituras ajenas posteriores).

## 10. Resumen

| Paso | Resultado |
|---|---|
| Respaldo `schema-pre-0108` | OK (766242 bytes, modo 600, 109 tablas) |
| `desplegar.sh` | `== DESPLEGADO 9a735a83` |
| Migración 0108 + sonda | aplicada, sonda `t` |
| `checklist.sh` | `== CHECKLIST VERDE 9a735a83` |
| `/health` | 200 |
| Modo global motor de precios | `shadow` (intacto) |
| Ingesta `spapi_listings amazon_mx` | exit 0, run 2289 |
| Ingesta `spapi_listings amazon_us` | exit 0, run 2290 |
| Ingesta `meli_catalogo` | exit 0, run 2291 |
| `p1.sh` | `RESULTADO: OK`, exit 0 |

No hubo escrituras a Mercado Libre ni a Amazon, ni cambios de modo, ni toque a `bridge`/`accounting`, ni avisos. La ola 1 (P1) queda desplegada y verificada; P2 y P3 pueden salir de `master` después de este punto.
