# DEPLOY — Orbit en goncloud (Postgres 16 + app)

> Runbook de operación de la base viva y del servicio `app` (API + CLI).
> Responde la pregunta de reconstrucción: **¿cómo levanto esto desde
> cero?** (ver "Reconstruir desde cero" y "Recuperación desde backups"
> al final — el de la base se verificó en vivo; el de la app se verificó
> en 4.1 con `curl /health` y `ss -lntp`).

## Dónde vive

- **Servidor:** `goncloud` (acceso por `ssh goncloud`), junto a `bridge` y
  `accounting`, como manda `docs/CONTEXTO.md`.
- **Dir de deploy:** `/mnt/data/appdata/orbit/`
  - `docker-compose.yml` — copia del repo (fuente de verdad: el repo).
  - `Dockerfile`, `pyproject.toml`, `uv.lock`, `app/`,
    `tools/fabrica_campanas.py` — contexto de build
    de la imagen `app` (se copian del repo; ver "Servicio app").
  - `.env` — `POSTGRES_USER=orbit` + `POSTGRES_PASSWORD` + los DSN por
    servicio (incluido `ORBIT_DSN_TEST`). Permisos `600`, **nunca se
    commitea** (está en `.gitignore`).
  - `secrets/` — credenciales (LWA, etc.). Dir `700`, archivos `600`,
    dueño **uid 10001** (4.1: ya no root — el contenedor `app` corre como
    `user: "10001:10001"` y los lee sin relajar permisos). **Jamás relajar
    estos permisos.**
  - `backups/` — dumps diarios (`700`; dumps `600`).
  - `backup.sh` + cron — ver "Backups".
  - `logs/` — stdout de los crons de Orbit (escribible por `gon`).
- **Contenedores:** `orbit-db-1` (imagen `postgres:16`, volumen
  `orbit_pgdata`) y `orbit-app-1` (imagen construida del repo con
  `uv sync --frozen`).
- **Red:** bind `127.0.0.1:5432` (Postgres) y `127.0.0.1:8010` +
  `10.13.13.1:8010` (app; la segunda es la IP de la interfaz WireGuard
  `wg0` — DASHBOARD 01 / 2.1: el dashboard se ve del cel/compu por VPN).
  Nunca `0.0.0.0` (lección de los puertos 8055/8056, 7 semanas
  expuestos); la allowlist EXACTA de hosts la sella
  `tests/test_compose_deploy.py`. `10.13.13.1` es RFC1918 point-to-point:
  solo el host y los peers cifrados del túnel llegan (INPUT policy DROP +
  CrowdSec, cero DNAT — evidencia en ORBIT 16). El acceso remoto a la
  base sigue siendo por túnel SSH.

## Levantar / parar

```bash
ssh goncloud
cd /mnt/data/appdata/orbit
docker compose up -d        # levanta db+app (o nada si ya están)
docker compose ps           # db: 127.0.0.1:5432->5432 ; app: 127.0.0.1:8010->8000 y 10.13.13.1:8010->8000
docker exec orbit-db-1 pg_isready -U orbit   # accepting connections
curl -sS http://127.0.0.1:8010/health        # {"status":"ok"}
```

`docker compose up -d --no-deps --build app` construye/recrea SOLO la
app. **`--no-deps` es obligatorio:** un `up --build app` sin él recreó
`orbit-db-1` en 4.1 (el volumen `orbit_pgdata` persistió — 5,897
entidades intactas — pero hubo ~1 s de downtime). Verificar después
que el container id de `orbit-db-1` no cambió. El compose en el server
debe ser LF (CRLF de un scp desde Windows cuenta como cambio de
config y dispara recreate).

## Despliegue por el motor

Desde AUTO-03 el motor despliega Orbit solo con la receta de
`tools/despliegue/`. Corre cada script con `bash <script>`, sin
argumentos, desde una copia del commit mergeado y con `MOTOR_SHA` en el
entorno. Las tres piezas comparten `tools/despliegue/comun.sh`:

```bash
MOTOR_SHA=<sha> bash tools/despliegue/desplegar.sh --ensayo   # solo lectura contra produccion
MOTOR_SHA=<sha> bash tools/despliegue/desplegar.sh            # despliega
MOTOR_SHA=<sha> bash tools/despliegue/checklist.sh            # verifica; anota ESTADO=verificado
MOTOR_SHA=<sha> bash tools/despliegue/rollback.sh             # deshace lo anotado por ese sha
bash tools/auto03/sonda.sh <nombre>                           # sonda de lectura (t|/f| por hecho)
```

`desplegar.sh` hace, en orden: (0) toma el candado `$SRV/despliegue/.lock`
(un `flock` en goncloud que sostiene una sola sesión `ssh` viva toda la
corrida; si esa sesión muere, la corrida aborta antes de su siguiente
cambio) y abre el diario; (1) espera las guardas: `meli_sku_alias`
existe, ningún ciclo `running`, ningún `app.cli` en `docker top
orbit-app-1` y ningún harvest en vuelo; (2) monotonía; (3) respaldo
`$SRV/despliegue/predeploy-<stamp>` (dump del esquema y copia de `app/`,
`tools/`, `Dockerfile`, `.dockerignore`, `pyproject.toml`, `uv.lock`,
`docs/evidencia/auto-05/medicion/piloto.json` cuando existe y
`refresh_estimacion.sh`, o la marca `refresh_estimacion.sh.ausente` si no estaba,
comprobada por md5 antes de renombrar el `.parcial`); (4) migraciones de la
receta; (5) código del SHA por `git archive`, md5 contra el SHA; si el SHA trae
`tools/refresh_estimacion.sh` lo instala con `install -m 755` en
`$SRV/refresh_estimacion.sh`, que corre el cron de root (CLARIDAD 01 F; antes se
copiaba a mano), y la reversa restaura la copia del respaldo o la borra si estaba la
marca; construye la imagen aparte (`docker compose -p orbit
--project-directory $SRV -f $SRV/docker-compose.yml build app`, sin tocar
el contenedor vivo) y en **un solo comando remoto** espera a que `docker top
orbit-app-1` no tenga procesos `app.cli` y recién entonces recrea (`up -d
--no-deps --no-build app`): la última mirada y la recreación comparten shell,
así un ciclo que arranque durante el build no se corta. Si el plazo agota con
procesos vivos sale 75 y revierte (`AVISO` y recreación forzada en la reversa);
después, `/health` 200 y `$SRV/despliegue/sha`. El paquete incluye `piloto.json`
dentro de la imagen cuando el SHA lo trae: AUTO-05 lo lee ahí para cargar los
límites aprobados y se abstiene con `sin_limites_politica` si falta. Al sustituir
código se borra una copia que el nuevo SHA no incluya; la reversa restaura la
anterior o la retira. (5b) si el SHA trae `tools/despliegue/cron_orbit.sh` y
`tools/despliegue/crontab-orbit.txt`, converge
el bloque `# === Orbit (` del crontab de `gon` (que incluye `jev-vigia` y
`ads-salud`, y elimina cualquier línea `jev-vigia` huérfana fuera del bloque para
no duplicarla): `prepara` deja respaldo en `$SRV/archive/`, anota
`CRON_ARCHIVO=<respaldo>` y `CRON=orbit`, e `instala` escribe el bloque; (6)
interruptores. `checklist.sh` exige `cron_orbit revisa` en verde (bloque igual al
canónico y sin `jev-vigia` fuera del bloque). Con
`tools/refresh_estimacion.sh` en el SHA, falla si `$SRV/refresh_estimacion.sh` no es
igual a `$SRV/tools/refresh_estimacion.sh`. `AUTO03_ESPERA_S` (600 por omisión) es el plazo del
candado y de las guardas, y el tope de la espera de `app.cli` antes de recrear; esa espera se acota
además al presupuesto que queda del tope de despliegue del motor (`AUTO03_TOPE_MOTOR_S`, 900), para
que el propio paso 5 no provoque el corte `124`. `AUTO03_ESPERA_REVERSA_S` (300) es el de la
reversa, que espera ese plazo y recrea de todos modos con `AVISO`.

**Cabecera de sonda.** Toda migración de la receta (numerada `>= 0076`,
excluyendo `*_reversa_*`) lleva en sus primeras 10
líneas `-- sonda-aplicada: <SELECT booleano>`, que da `t` si ya está aplicada
y `f` si falta, y trae su `NNNN_reversa_*`. `desplegar.sh` aborta antes de
tocar nada si una no trae cabecera o reversa, o si trae
`BEGIN`/`COMMIT`/`ROLLBACK` propios: cada migración pendiente corre entera en
una transacción (`psql -1 -f -`), y su sonda debe dar `t` después. La sonda de
`0081_orbit07_proteccion_venta.sql` comprueba tabla, permisos (`INSERT` de
`app_decide`, `SELECT` de `app_read`), constraints, trigger y el CHECK
`decision_sin_aplicar_motivo_check` con `espera_proteccion`: la existencia de
la tabla sola no acredita la migración completa.

**Estado deseado de los interruptores.** `tools/despliegue/interruptores.env`
lista `ads_producto_meta_<plataforma>` y `ads_producto_pausa_<plataforma>`
(`amazon_mx`, `amazon_us`) con `shadow` o `live`; ausente es apagado.
Cada despliegue converge solo las claves cuyo valor cambió frente al
archivo de `SHA_PREVIO` (quitar una clave la apaga); con `SHA_PREVIO`
vacío cuentan todas las del archivo. Por cada clave anota primero
`CLAVE=<clave>:<valor vigente>` y luego llama `python -m app.cli
productos-modo` dentro del contenedor, el único camino de escritura
(`config_write.guarda_config`). Si no puede leer el valor vigente,
aborta sin anotar ni escribir. Antes de subir una clave a `live` corre
en el contenedor `tools.auto03_verifica evalua` y `replay` de esa
plataforma. `desplegar.sh` rechaza el archivo si pone la pausa en
`live`: la pausa solo la enciende David desde la pantalla de productos.

**Apagado manual.** `docker exec orbit-app-1 python -m app.cli
productos-modo --platform amazon_mx --meta off` (o el botón de la
pantalla) apaga en el momento. El checklist solo compara las claves que
convergió ese despliegue, así que no revierte un apagado posterior, y un
despliegue siguiente solo vuelve a escribir una clave si cambia en el
archivo.

**Qué significa cada salida de `desplegar.sh`.**

- `0` con `ESTADO=desplegado` (y `verificado` tras el checklist):
  desplegado. `0` con `ESTADO=sin_cambios`: `SHA_PREVIO` ya contenía
  `MOTOR_SHA`; no tocó código, migraciones ni claves.
- `75` sin diario nuevo: el candado siguió ocupado todo el plazo.
- `75` con `ESTADO=abortado_sin_cambios`: las guardas no se liberaron y
  no cambió nada.
- `75` con `ESTADO=guardas_con_cambios`, o `124` (tope de despliegue del
  motor): una corrida anterior del mismo `MOTOR_SHA` ya cambió algo, o el
  `app.cli` siguió vivo hasta agotar la espera de recrear (mismo camino), y se
  deshace lo anotado. Con `124` lo deshace el `rollback.sh` que corre el
  motor. Con `75` el motor no corre rollback (lo trata como "reintenta
  luego"), así que `desplegar.sh`, antes de salir y sin soltar el
  candado, corre la misma reversa de `rollback.sh` (`revierte` en
  `comun.sh`): el diario queda en `guardas_con_cambios`, `revirtiendo`,
  `revertido`, y producción como antes de la primera corrida. Si esa
  reversa no termina (`rollback_incompleto`, o se pierde el candado),
  sale `1` en lugar de `75` para que el motor corra `rollback.sh`, que la
  continúa. Si no cabe en el tope del motor, el motor la corta (`124`) y
  su `rollback.sh` la continúa igual.
- En los tres casos de `75`/`124`, para reintentar con otra entrega, el
  agente agrega una línea con hora UTC y motivo en
  `docs/evidencia/auto-03/ejecucion/<bloque>/reintentos.txt`, porque el
  motor rechaza la misma punta.
- `1`: falla (cabecera, reversa, sonda, md5, `/health`, verificación
  previa a `live`) o reversa pendiente; el motor corre `rollback.sh`.
  `2`: uso incorrecto.

**Cómo leer `ultimo.env`.** `$SRV/despliegue/ultimo.env` es el diario de
la última corrida: `MOTOR_SHA`, `SHA_PREVIO` (el contenido de
`$SRV/despliegue/sha` al empezar; una reanudación del mismo `MOTOR_SHA`
conserva el de la primera corrida), una línea por cambio anotada antes
de hacerlo (`MIGRACION=<archivo>`, `CLAVE=<clave>:<valor previo>`,
`CRON_ARCHIVO=<respaldo>` y `CRON=orbit`) y
`CODIGO=predeploy-<stamp>`, que se anota solo con el respaldo completo y
sin la cual no corre ninguna migración ni sustitución de código. Las
líneas `ESTADO=` se agregan en orden; vale la última. Terminales:
`verificado`, `sin_cambios`, `abortado_sin_cambios` y `revertido`. Al
abrir un diario nuevo, el anterior se agrega a
`$SRV/despliegue/historial.env`.

**Reversa.** `rollback.sh` toma el mismo candado y no hace nada (sale 0)
si el diario falta, es de otro `MOTOR_SHA`, terminó en
`abortado_sin_cambios` o `revertido`, o no trae cambios. Si no, anota
`ESTADO=revirtiendo` y deshace, en orden y siguiendo aunque un paso
falle (pero antes de cada cambio comprueba que su sesión sigue
sosteniendo el candado; si la perdió, sale 1 sin hacer el siguiente
cambio, el diario queda en `revirtiendo` y la próxima corrida continúa):
las claves anotadas a su valor previo (vía `productos-modo`), el bloque
`# === Orbit (` si se anotó `CRON=orbit` (`cron_orbit.sh restaura
<CRON_ARCHIVO>`, que también devuelve `jev-vigia` si el respaldo lo tenía fuera
del bloque), los
archivos de `predeploy-<stamp>` (borra `app/` y `tools/` y los copia del
respaldo) con rebuild y `/health` 200, `$SRV/despliegue/sha` a
`SHA_PREVIO` (lo borra si venía vacío) y, en orden inverso, la reversa
de cada migración anotada cuya sonda siga en `t`. Termina con
`ESTADO=revertido` (sale 1) o `ESTADO=rollback_incompleto` más
`PENDIENTE=<lo que no pudo>` (sale 2). Mientras el último estado sea
`revirtiendo` o `rollback_incompleto`, `desplegar.sh` se niega a
cualquier `MOTOR_SHA` (sale 1). Para terminarla: leer `PENDIENTE=`,
corregir la causa (servidor caído, `/health`, una reversa que aborta
porque ya hay filas, regla 7) y volver a correr `MOTOR_SHA=<el del
diario> bash tools/despliegue/rollback.sh`, que repite solo lo que falta.
Si una reversa queda bloqueada a propósito porque sus filas deben
conservarse, el dueño decide; las migraciones de AUTO-03 son aditivas y
el código anterior corre con ellas aplicadas.

La prueba de instalar y deshacer es `tests/test_despliegue_motor.py`
(escenarios de `docs/evidencia/auto-03/plan/modelo-despliegue/modelo.py`
contra los scripts reales, con `ORBIT_SIMULACION=1`).

## Servicio app (API + CLI)

Imagen construida **en el server** desde el repo, con el lockfile
pinneado. Uvicorn sirve `app.main:app` en el puerto 8000 *dentro* del
contenedor; compose publica `127.0.0.1:8010:8000` (8010 se verificó
libre con `ss -lntp` el 2026-08-23; si un día está ocupado, elegir otro
loopback y documentarlo aquí — jamás caer a `0.0.0.0`).

**Por qué `ORBIT_PG_HOST=db`:** los DSN del `.env` apuntan a
`127.0.0.1:5432` (bind del host, para psql/túnel/backup). Dentro del
contenedor ese address es el propio `app`, no Postgres. El rewrite en
`app.db.connect` (`aplicar_host_override`) sustituye el loopback por el
nombre del servicio compose `db`. En el host y en CI la var no existe y
el DSN no se toca. El `.env` no se duplica ni se reescribe.

**Por qué `user: "10001:10001"` (4.1, non-root):** antes la app corría como
`0:0` porque `secrets/` era `root:root 0600`. Resuelto en el server SIN
relajar permisos: los archivos pasaron a uid **10001** (mismos `600`, dir
`700`) y el contenedor corre con ese uid. Ceremonia (una vez, como root):

```bash
chown -R 10001:10001 /mnt/data/appdata/orbit/secrets
stat -c '%a %u:%g %n' /mnt/data/appdata/orbit/secrets \
  /mnt/data/appdata/orbit/secrets/*   # dir 700, archivos 600, todo 10001
```

Si un secret NUEVO se crea como root (p. ej. al rotar el token), hay que
darle el uid: `chown 10001:10001 secrets/<archivo>` tras escribirlo (el
chmod 600 se mantiene). El mount es `:ro`: el contenedor no puede escribir
ni relajar permisos. Entre REPUTACION 01/A.7 (2026-09-08) y P12
(2026-12-13) fue `:rw` para el refresh OAuth de MeLi. Desde el 2026-10-16
Orbit ya no refresca MeLi: Bridge renueva el acceso y
`/usr/local/bin/orbit_meli_pase_copy.sh` (cron del host, cada 6 h) deja en
`meli_tokens.json` solo `access_token`, `user_id` y `scope`. El host
escribe el archivo y el contenedor lo ve al instante porque el montaje es
de la carpeta, no del archivo (ver `docs/evidencia/p12/`). El invariante
"jamás relajar permisos de archivos" sigue intacto (700/600, uid 10001).

**Env por servicio (4.1):** ni `db` ni `app` declaran `env_file: .env`
(heredaban TODO). `db` recibe solo `POSTGRES_USER` / `POSTGRES_PASSWORD` /
`POSTGRES_DB` y `app` recibe solo los 4 DSN de servicio
(`INGEST`/`DECIDE`/`READ`/`ADMIN`), todo por interpolación del `.env`
(compose lo lee al parsear; el archivo sigue `600` root). `ORBIT_DSN_TEST`
NO entra a ningún contenedor: su rol tiene `ADMIN OPTION` sobre `app_*`
(escritura en prod) y solo lo usa la suite local por túnel.

**Qué se monta:** SOLO `secrets/`, de solo lectura (`:ro`) desde P12. Ni backups, ni `.env`
como archivo (los DSN llegan por interpolación). `.dockerignore`
excluye `.env` y `secrets/` del contexto de build: no entran a la imagen.
El mismo contenedor corre API (`ORBIT_DSN_READ` + `ORBIT_DSN_ADMIN` para
veto/reversas con token) y CLI (`INGEST`/`DECIDE`); el bind es loopback.

> **RESUELTO (ORBIT 04 4.1):** el camino `/reversa/*` escribe filas en el
> ledger `apply_attempt`, cuyo `GRANT INSERT` en 0002 es SOLO de
> `app_decide`. El `orbit_admin` original (solo `app_admin`) podía VETAR
> pero NO revertir. Wiring cerrado en vivo 2026-08-27:
> `GRANT app_decide TO orbit_admin;` (el admin hereda el INSERT del ledger;
> verificado con `pg_has_role`). El GRANT además quedó DENTRO del script de
> creación de usuarios de abajo (P1 Greptile PR #36: si solo existe como
> operación viva, una instalación reconstruida vetaría pero no revertiría).

Reconstruir/actualizar **solo la app** (Postgres intacto):

```bash
ssh goncloud
cd /mnt/data/appdata/orbit
# 1) COPIAR EL CODIGO PRIMERO — el paso que se olvida y falla EN SILENCIO.
#    El server NO es un checkout de git: `--build` construye lo que hay en
#    /mnt/data/appdata/orbit/app, no lo que hay en master. Sin copiar,
#    reconstruye el codigo VIEJO y no avisa. Desde el repo, en la maquina
#    del lead (git archive, no scp: garantiza finales de linea LF):
#
#      git archive --format=tar origin/master app Dockerfile .dockerignore \
#        pyproject.toml uv.lock docs/evidencia/auto-05/medicion/piloto.json \
#        tools/fabrica_campanas.py tools/jev_ads.py tools/jev_fichas.py \
#        | ssh goncloud "cd /mnt/data/appdata/orbit && tar -xf -"
#
#    Los tools/ que se copian son EXACTAMENTE los `COPY tools/...` del
#    Dockerfile (tests/test_compose_deploy.py los fija).
#
#    OJO: `origin/master`, NO `master` — con el checkout en otra rama el ref
#    local queda viejo (paso el 2026-08-30: se copio un master de 12 h antes).
#    Antes de construir, verificar que los .py del server son IDENTICOS a
#    origin/master por md5, y respaldar el app/ anterior (app.bak-predeploy-<fecha>).
# 2) Construir y recrear:
docker compose up -d --no-deps --build app
# COMO SABER SI EL DEPLOY HIZO ALGO (2026-08-30): si el paso `COPY app ./app`
# sale `CACHED` y el contenedor dice `Running` en vez de `Recreated`, la
# imagen NO cambio: te falto copiar el codigo. Un deploy real dice
# `Recreated` y el digest de la imagen es distinto al anterior.
curl -sS http://127.0.0.1:8010/health
ss -lntp | grep 8010    # debe decir 127.0.0.1:8010, NUNCA *:8010
# secrets/ sin tocar:
stat -c '%a %U:%G %n' /mnt/data/appdata/orbit/secrets \
  /mnt/data/appdata/orbit/secrets/*
```

### Crear campanas desde el dashboard

En **Campañas → Crear campañas** (`/campanas/nuevas`) se elige Amazon MX o US,
los productos elegibles y los presupuestos y pujas de las cinco campanas del grupo.
**Pujas sugeridas por Amazon** hace un POST de lectura al endpoint v4 de
recomendaciones y rellena solo los roles con respuesta completa. Si Amazon
omite un target, ese rol queda para captura manual; no hay fallback inventado.
**Revisar plan** consulta los datos de Orbit sin escribir en Amazon y firma la
fuente y las ternas de recomendacion junto con el resto del plan.
La revision muestra el target calculado, su procedencia, semillas y presupuesto
diario total en la moneda de la plataforma.

Crear exige el mismo token de escritura de Settings y la confirmacion literal
`CREAR 5 CAMPAÑAS`. El token viaja solo en `x-orbit-token` y no se guarda en el
navegador. Las campanas nacen **activas** y pueden gastar: `shadow` significa que
el optimizador observa sus ajustes, no que la campana de Amazon esta pausada.

El historial permite consultar el lote despues de recargar o perder la conexion.
Un segundo envio del mismo plan devuelve el lote ya registrado sin repetir POSTs
de creacion. Si hubo un resultado incierto, revisar el detalle y reconciliar antes
de completar el registro; **Pausar grupo** pausa las campanas con ID conocido.
Los resultados inciertos sin ID requieren verificar la consola de Amazon.

La API web reutiliza `tools/fabrica_campanas.py`, incluido en la imagen: al copiar
el build se debe incluir ese archivo, ademas de `app/`. No requiere nuevas
credenciales ni migracion. La validacion de deploy puede usar health, paginas,
catalogo y previsualizacion; nunca crear campanas automaticamente como smoke test.
La sonda real del motor de fabrica sigue pendiente por decision del dueno.

CLI (el mismo camino que el cron; `exec` hereda el env del contenedor,
incluido `ORBIT_PG_HOST` y los DSN):

```bash
cd /mnt/data/appdata/orbit
docker compose exec -T app python -m app.cli ingest structure
docker compose exec -T app python -m app.cli ingest diario \
  --fecha "$(date -u -d '31 days ago' +%F)" \
  --fecha-fin "$(date -u -d '1 day ago' +%F)"
docker compose exec -T app python -m app.cli cycle --platform amazon_us
docker compose exec -T app python -m app.cli cycle --platform amazon_mx
```

`up --build` se corre como **root** (`.env` es `600` root, y **se queda
así**). El crontab de `gon` no puede `docker compose exec` porque compose
abre el `.env` al parsear el proyecto (interpolación de los DSN y de
`POSTGRES_*`) y `gon` no puede leerlo. `gon` está en el grupo `docker`: el
cron usa `docker exec orbit-app-1`, el mismo contenedor, el mismo env. Un
`compose exec` manual como root sí funciona.

## Ingesta de costos desde contabilidad (ORBIT 06 0.1)

El contenedor NO monta la base de contabilidad (contrato: SOLO `secrets/`) y
la base está en modo WAL: el pipeline lee un **snapshot** producido con la API
`.backup()` de SQLite (consistente con WAL; un `cp` directo deja fuera el WAL —
lección pagada). Acceso a contabilidad **read-only por construcción**: el
pipeline abre el snapshot con `mode=ro` y solo hace SELECT. Decisiones y
mediciones: `plans/orbit-06.md` §Decisiones de la 0.1.

```bash
ssh goncloud
# 1) snapshot de la SQLite de contabilidad (host, stdlib, no toca la original).
#    chmod 644: la app corre como UID 10001 y docker cp conserva el uid del
#    archivo; un 600 de root dejaria el snapshot ilegible dentro (codex, ronda 1).
python3 -c "import sqlite3; src=sqlite3.connect('file:/mnt/data/appdata/accounting/data/accounting.db?mode=ro', uri=True); dst=sqlite3.connect('/tmp/accounting-snapshot.db'); src.backup(dst); dst.close(); src.close()" \
  && chmod 644 /tmp/accounting-snapshot.db
# 2) meter el snapshot al contenedor y correr la ingesta (mismo camino que el
#    cron: docker exec, no compose exec — el .env del proyecto es 600 root)
docker cp /tmp/accounting-snapshot.db orbit-app-1:/tmp/accounting-snapshot.db
docker exec orbit-app-1 python -m app.cli ingest costs --sqlite /tmp/accounting-snapshot.db
# 3) limpieza del snapshot (host y contenedor). En el contenedor con -u 0:
#    /tmp tiene sticky bit y el archivo llega owner=root (docker cp conserva
#    el uid numerico), asi que el 10001 de la app no puede borrarlo.
rm /tmp/accounting-snapshot.db
docker exec -u 0 orbit-app-1 rm /tmp/accounting-snapshot.db
```

**Cadencia: DIARIA, decidida por el dueño el 2026-08-30 y ya agendada.** El
runbook de arriba vive en `/mnt/data/appdata/orbit/refresh_costos.sh` (los 4
pasos con `trap` de limpieza) y corre por el crontab de `gon`:

```
15 8 * * * /mnt/data/appdata/orbit/refresh_costos.sh >> /mnt/data/appdata/orbit/logs/costos.log 2>&1
```

Las **08:15 UTC** caen después de los dos syncs de accounting
(`sync_ads_to_ledger.py` 06:30, `sync_fx_rates.py` 08:00) y 1 h 25 min antes de
los ciclos (09:40/09:41): costos, FX y ledger llegan frescos —del MISMO
día— antes de que el motor decida. Hasta la review del PR #144 corría a las
07:30, media hora ANTES del sync de FX: ver §Refresco diario contable.

Por qué diaria y no semanal, **medido**: los costos rotan poco —15 días con
cambios en 6.5 meses, casi siempre de 1 a 6 SKUs— pero el **2026-08-18
cambiaron 937 de golpe**. Con cadencia semanal, un evento así deja cada
número de margen mal hasta 6 días. Y correr la ingesta sin cambios es
**no-op** (verificado: corridas 30-34 con `rows_written=0`), así que el costo
de correrla a diario es despreciable. Contabilidad ya se sincroniza con Odoo
cada hora, así que el snapshot siempre trae el dato fresco.

## Ingesta de listings desde el bridge (ORBIT 06 0.2)

Mismo patrón de snapshot que los costos, contra la SQLite del **bridge**
(tercera fuente; el contenedor tampoco la ve). Fuente:
`amazon_listing_prices` + `amazon_sku_mapping`; el puente SKU↔Odoo es
`amazon_sku_mapping` — unir por texto de SKU está PROHIBIDO (ver
`plans/orbit-06.md` §Obstáculos de la 0.2 y §Decisiones de la 0.2).

`tools/refresh_listings.sh` hace las tres partes (snapshot único por corrida con
`mktemp`, 600 en el host y 644 solo dentro del contenedor; ingesta; limpieza en
host y contenedor). Para una corrida a mano se usa la copia del servidor:

```bash
ssh goncloud '/mnt/data/appdata/orbit/refresh_listings.sh'
```

Corrida diaria (desde 2026-12-14): cron del usuario `gon`, **fuera** del bloque
`# === Orbit (` para que instalar ese bloque no la quite:

```
30 6 * * * /usr/local/bin/cron-avisa --nombre "Publicaciones de Amazon en Orbit" --cada 24 -- /bin/bash -c '/mnt/data/appdata/orbit/refresh_listings.sh' >> /mnt/data/appdata/orbit/logs/listings.log 2>&1
```

06:30 UTC va antes de `ingest:structure` (06:45), el único que escribe
`ad_entity.listing_id`: una publicación nueva queda ligada a su anuncio el mismo
día.

`desplegar.sh` solo instala `refresh_estimacion.sh`, así que un cambio a
`tools/refresh_listings.sh` se copia a mano (guardando la copia anterior), con
permiso de ejecución porque el cron la llama directo, y se comprueba que quedó
igual:

```bash
D=/mnt/data/appdata/orbit
ssh goncloud "cp -a $D/refresh_listings.sh $D/refresh_listings.sh.anterior"
git show HEAD:tools/refresh_listings.sh | ssh goncloud "cat > /tmp/refresh_listings.sh && install -m 0755 /tmp/refresh_listings.sh $D/refresh_listings.sh && rm /tmp/refresh_listings.sh"
git show HEAD:tools/refresh_listings.sh | ssh goncloud "cmp - $D/refresh_listings.sh && test -x $D/refresh_listings.sh && echo igual"
# reversa
ssh goncloud "install -m 0755 $D/refresh_listings.sh.anterior $D/refresh_listings.sh"
```

Sin la corrida diaria el mapa se congela: del 2026-09-02 al 2026-12-13 Orbit
siguió con los `NH-` que el bridge ya había pasado a `SET-` (321 publicaciones).

## Ingesta de estimación (MARGEN ESTIMADO A.3)

Snapshot **del bridge** (mismo patrón `.backup()` que listings). Fuente:
`amazon_listing_prices`; destino: `estimacion_oferta_observation` +
`estimacion_fee_observation` vía Product Fees SP-API (consulta, universo FBA MX).
No toca bridge ni accounting.

```bash
ssh goncloud
# 1) snapshot del bridge (consistente con WAL)
python3 -c "import sqlite3; src=sqlite3.connect('file:/mnt/data/appdata/bridge/data/bridge.db?mode=ro', uri=True); dst=sqlite3.connect('/tmp/bridge-estimacion-snapshot.db'); src.backup(dst); dst.close(); src.close()" \
  && chmod 644 /tmp/bridge-estimacion-snapshot.db
# 2) al contenedor y correr
docker cp /tmp/bridge-estimacion-snapshot.db orbit-app-1:/tmp/bridge-estimacion-snapshot.db
docker exec orbit-app-1 python -m app.cli ingest estimacion --sqlite /tmp/bridge-estimacion-snapshot.db
# 3) limpieza
rm /tmp/bridge-estimacion-snapshot.db
docker exec -u 0 orbit-app-1 rm /tmp/bridge-estimacion-snapshot.db
```

Cadencia: **`refresh_estimacion.sh`** cada 6 h (:45), después del refresco del
bridge (`amazon-prices-sync.timer`, :35), con snapshot único por corrida. Antes de copiar
espera hasta 20 min a que `amazon-prices-sync.service` deje de estar `activating`
(CLARIDAD 01 F: a las 12:35 Estados Unidos terminaba entre 12:45:38 y 12:51:45 y la copia
de las 12:45 salía sin US; el motor de precios de las 13:10 no evaluaba ninguna
publicación de US). Si a los 20 min sigue `activating`, o su estado no se puede leer, copia
lo que hay y sale 1 con la causa en `estimacion.log` («sigue corriendo tras 20 min» o «sin
estado legible»). La ingesta sale 1 y nombra la plataforma si una plataforma Amazon con
listings queda sin oferta fresca (más de 6 h) en la copia; cron-avisa avisa por Telegram.
Copia desplegada: `/mnt/data/appdata/orbit/refresh_estimacion.sh`, que instala
`tools/despliegue/desplegar.sh` desde `tools/refresh_estimacion.sh`.

Cron de root:

```cron
45 */6 * * * /usr/local/bin/cron-avisa --nombre "Actualización de estimaciones de Orbit" --cada 6 -- /bin/bash -c '/mnt/data/appdata/orbit/refresh_estimacion.sh' >> /mnt/data/appdata/orbit/logs/estimacion.log 2>&1
```

Re-correr con el mismo evento fuente es no-op (dedupe por `source_event_id`).
Cada listing falla aislado; la corrida sella `ingest_run` con filas/errores.

## Ingesta de tipos de cambio (ORBIT 06 0.5)

Misma SQLite de contabilidad y mismo runbook de snapshot que los costos.
Fuente: `currency_rates`. Destino: `fx_rate` (append-only). **Las etiquetas
de la fuente están invertidas** respecto al valor: `(MXN, USD, ~17)` significa
pesos por dólar; la ingesta escribe `(USD, MXN, ~17)` para que
`fx_resolve(fecha,'USD','MXN')` multiplique bien. Decisiones:
`plans/orbit-06.md` §Decisiones de la 0.5. `fx_resolve` no se toca.

```bash
ssh goncloud
# 1) snapshot de contabilidad (idéntico al de costos; se puede reutilizar
#    /tmp/accounting-snapshot.db si acaba de generarse)
python3 -c "import sqlite3; src=sqlite3.connect('file:/mnt/data/appdata/accounting/data/accounting.db?mode=ro', uri=True); dst=sqlite3.connect('/tmp/accounting-snapshot.db'); src.backup(dst); dst.close(); src.close()" \
  && chmod 644 /tmp/accounting-snapshot.db
# 2) al contenedor y correr
docker cp /tmp/accounting-snapshot.db orbit-app-1:/tmp/accounting-snapshot.db
docker exec orbit-app-1 python -m app.cli ingest fx --sqlite /tmp/accounting-snapshot.db
# 3) limpieza
rm /tmp/accounting-snapshot.db
docker exec -u 0 orbit-app-1 rm /tmp/accounting-snapshot.db
```

Cadencia: **DIARIA desde ORBIT 06 2.2 (2026-09-04)** para `costs` + `fx` +
`ledger`. `meli-ads` se suma con RESUMEN-ADS-01 y corre en la misma cadencia
desde **su activación**, no desde septiembre. Corre los cuatro del MISMO
snapshot (08:15 UTC), cada uno a su log (`costos.log`/`fx.log`/`ledger.log`/
`meli_ads.log`), sin tumbarse entre si. Re-correr es no-op por PK (y por
`source_report_id` en `meli-ads`); en `meli-ads` un reintento exacto se
reconoce además por el as-of y la huella del snapshot completo.

## Ingesta del ledger desde contabilidad (ORBIT 06 0.6)

Misma SQLite de contabilidad y mismo runbook de snapshot que los costos.
Fuente: `ledger_events`. Destino: `ledger_event` (append-only, tres índices
de dedupe). MeLi se excluye contada; `amazon` se renombra a `amazon_mx`.
El ISR sin `order_id` **entra** (no se prorratea en 0.6). Un fee positivo
(reversa) **no se voltea**: se salta por `ledger_convencion_signos`.
Decisiones: `plans/orbit-06.md` §Decisiones de la 0.6.

```bash
ssh goncloud
# 1) snapshot de contabilidad (idéntico al de costos; se puede reutilizar
#    /tmp/accounting-snapshot.db si acaba de generarse)
python3 -c "import sqlite3; src=sqlite3.connect('file:/mnt/data/appdata/accounting/data/accounting.db?mode=ro', uri=True); dst=sqlite3.connect('/tmp/accounting-snapshot.db'); src.backup(dst); dst.close(); src.close()" \
  && chmod 644 /tmp/accounting-snapshot.db
# 2) al contenedor y correr
#    ORBIT_DSN_INGEST del contenedor apunta a 127.0.0.1 (bind del host);
#    dentro de la red compose el host de Postgres es `db`. Reescribirlo
#    al vuelo (mismo truco que cualquier ingest vía docker exec).
docker cp /tmp/accounting-snapshot.db orbit-app-1:/tmp/accounting-snapshot.db
docker exec -e ORBIT_DSN_INGEST="$(docker exec orbit-app-1 printenv ORBIT_DSN_INGEST | sed 's/@127.0.0.1:/@db:/')" \
  orbit-app-1 python -m app.cli ingest ledger --sqlite /tmp/accounting-snapshot.db
# 3) limpieza
rm /tmp/accounting-snapshot.db
docker exec -u 0 orbit-app-1 rm /tmp/accounting-snapshot.db
```

Cadencia: **DIARIA desde ORBIT 06 2.2 (2026-09-04)** para `costs` + `fx` +
`ledger`. `meli-ads` se suma con RESUMEN-ADS-01 y corre en la misma cadencia
desde **su activación**. Corre los cuatro del MISMO snapshot (08:15 UTC), cada
uno a su log (`costos.log`/`fx.log`/`ledger.log`/`meli_ads.log`), sin tumbarse
entre si. Re-correr es no-op por los índices de dedupe (`rows_written=0`,
conflictos contados en `rows_skipped`). En el cron NO se reescribe el DSN:
`app/db.py` ya mapea `@127.0.0.1:` → `@db:` con `ORBIT_PG_HOST`; el truco
`-e ORBIT_DSN_INGEST=...` de arriba queda como alternativa manual.
Alternativa sin reescribir DSN: correr desde el host contra el puerto publicado
(`127.0.0.1:5432`) con `ORBIT_DSN_INGEST` del `.env`.

## Ingesta de métricas de Mercado Libre Ads (RESUMEN-ADS-01)

Snapshot **de contabilidad** (mismo patrón `.backup()` que costos/FX/ledger).
Fuente: `meli_ads_campaigns_daily` (grano campaña/día, PK
`(date, campaign_id)`), la tabla que escribe `sync_meli_ads.py`. Destino:
`ad_entity` (`platform='meli'`, `kind='campaign'`) +
`ads_metric_observation` (append-only). **No hay migración**: se reutilizan
el esquema, el índice `metric_dedupe_reporte` y `v_metric_latest`.

```bash
ssh goncloud
# 1) snapshot UNICO por corrida. mktemp ya nace 0600 en el host: no se relaja.
SNAP=$(mktemp /tmp/accounting-snapshot.XXXXXXXX.db)
limpiar() {
  rm -f "$SNAP" "$SNAP-wal" "$SNAP-shm" 2>/dev/null || true
  docker exec -u 0 orbit-app-1 rm -f "$SNAP" "$SNAP-wal" "$SNAP-shm" 2>/dev/null || true
}
trap limpiar EXIT
python3 -c "import sqlite3; src=sqlite3.connect('file:/mnt/data/appdata/accounting/data/accounting.db?mode=ro', uri=True); dst=sqlite3.connect('$SNAP'); src.backup(dst); dst.close(); src.close()"
# 2) al contenedor. El 644 se aplica SOLO dentro, para el UID 10001 de la app.
docker cp "$SNAP" orbit-app-1:"$SNAP"
docker exec -u 0 orbit-app-1 chmod 644 "$SNAP"
# 3) DSN: el del contenedor. app/db.py reescribe @127.0.0.1: -> @db: con
#    ORBIT_PG_HOST=db. NO se expande el DSN como argumento de docker exec.
docker exec orbit-app-1 python -m app.cli ingest meli-ads --sqlite "$SNAP"
# 4) conservar la ruta para copiar el MISMO snapshot a la máquina del lead.
printf 'SNAP_REMOTO=%s\n' "$SNAP"
# 5) limpieza por trap (host y contenedor), incluidos -wal y -shm.
```

Antes de cerrar la sesión remota, copiar el snapshot a una terminal de la
máquina del lead. Usar la ruta impresa por el paso anterior. No crear otro
snapshot para la conciliación.

```bash
SNAP_REMOTO=/tmp/accounting-snapshot.REEMPLAZAR.db
SNAPSHOT_LOCAL=$(mktemp /tmp/accounting-snapshot.XXXXXXXX.db)
scp "goncloud:$SNAP_REMOTO" "$SNAPSHOT_LOCAL"
chmod 600 "$SNAPSHOT_LOCAL"
unset SNAP_REMOTO
```

### Contrato comprobado (2026-10-29, solo lectura)

Evidencia: `docs/evidencia/resumen-ads-multicanal/01-ingesta/`.

- **Grano**: campaña/día. Cada fila es una campaña en un día; el snapshot
  real trae 4 filas por día, 784 filas, 4 campañas, 2026-04-16..2026-10-28.
- **Identidad**: `campaign_id` numérico estable (4 IDs, 196 días contiguos
  cada uno, un solo `campaign_name` por ID). La entidad de Orbit es
  `(platform='meli', kind='campaign', external_id=campaign_id)`.
- **Moneda**: la tabla no guarda moneda. El site es `MLM`, los 255 cargos de
  ads en `ledger_events` son MXN y el trigger `metric_moneda_de_plataforma`
  sella `meli→MXN`. El adaptador acepta una columna opcional `currency` y
  rechaza todo lo que no sea MXN.
- **Significado**: `spend` = costo de ads (`cost` de la API); `ad_sales` =
  revenue atribuido (`total_amount`). **No se derivan del ledger ni de ventas
  totales de Mercado Libre**. `orders` no existe en el origen: se escribe NULL.
- **Ceros y faltantes**: `spend=0`/`ad_sales=0` son filas reales (257 y 573
  en el snapshot) y se conservan en cero. Un valor NULL se conserva NULL.
  Un día sin filas es un hueco, no un cero.
- **Correcciones**: el sync pisa el valor en el origen
  (`ON CONFLICT DO UPDATE`) y `updated_at` se reescribe en cada corrida. El
  origen no tiene revisión. Por eso `source_version` es el SHA-256 de la fila
  canónica (campaña, fecha, moneda y todas las métricas; **sin** nombre); si
  un snapshot futuro trae una columna `revision`, esa manda sobre el hash.
  `source_report_id = meli-ads|<campaign_id>|<fecha>|<version>|<as_of_epoch>`:
  el as-of (`max(updated_at)` del snapshot, UTC) viaja en el id para ordenar
  snapshots sin una columna nueva.
- **Snapshot atrasado y reintento exacto**: hay DOS marcas globales
  independientes en el `skip_reason` de las corridas exitosas, porque el
  esquema no tiene columna de watermark: `as_of=<epoch>` para los snapshots
  aceptados como reales y `futuro=<epoch>` para los aceptados como futuros.
  Cada corrida escribe solo la marca del reloj al que pertenece; la otra sigue
  viva en su propia corrida. Por eso ambas pueden estar ausentes y una primera
  corrida exclusivamente futura no escribe `as_of=`. Una aceptación futura
  guarda además `piso=<epoch>` con el piso real heredado, para que una base
  legada sin marca real no pierda su orden. El máximo de cada reloj se
  toma entre **todas** las corridas exitosas, bajo el candado; el id de
  `ingest_run` no ordena porque los runs nacen antes del candado. Un as-of
  aceptado como futuro queda en **cuarentena permanente**: el avance del reloj
  no lo reclasifica como real y no bloquea una corrección real válida. Un
  snapshot real se compara solo contra el reloj real; uno futuro, contra el
  reloj futuro (y contra el real si ya quedó detrás de él). Sin marca real ni
  piso, el piso se calcula con las observaciones cuyo as-of no pertenece a una
  aceptación futura; una observación con el mismo as-of del snapshot entrante
  no cuenta como piso anterior.
  Cada aceptación guarda además `snap=<sha256>`: la huella del snapshot
  COMPLETO en JSON, con campaña, fecha, moneda, todas las métricas y la
  versión/revisión de cada fila. Un reintento exacto
  se reconoce por as-of + huella contra la aceptación anterior, **no** contra
  `v_metric_latest`; es un no-op completo aunque otra corrida haya cambiado
  después la observación vigente (no escribe entidades, no toca nombres, no
  agrega observaciones y no crea otra aceptación). Un snapshot con el mismo
  as-of pero otra huella se rechaza completo. Un snapshot atrasado que nunca
  fue aceptado también se rechaza completo, aunque sus métricas coincidan. La
  recopia real sin cambios **sí avanza el reloj real**, aunque no inserte
  observaciones, y bloquea snapshots intermedios. Una aceptación anterior sin
  `snap=` reconoce su primer reintento exacto solo si el snapshot coincide con
  TODA la observación vigente; si hubo una corrección intermedia, se rechaza
  fail-closed. Un snapshot vacío es un no-op exitoso y no crea aceptación
  temporal. Si el operador ve `snapshot atrasado`, vuelve a
  copiar después del último sync de accounting y repite; la corrida rechazada
  no escribió nada. El mismo hecho re-observado con un as-of nuevo (recopia
  sin cambios) no agrega observaciones: manda la versión (hash). Límite
  declarado: el orden depende de que `updated_at` sea el reloj de escritura
  del origen; un snapshot que declare un `updated_at` más nuevo pero traiga
  contenido viejo es indistinguible de una corrección y se acepta (el origen
  estaría mintiendo sobre su propio orden).
- **Validación**: el timestamp de origen debe existir en cada fila no
  vacía (`updated_at`); una fila ilegible, con fracción de segundo, con un
  año fuera de 2000-2100 o con un offset que desborda `datetime` al
  normalizar a UTC rechaza el snapshot completo. Un as-of más de **24 h**
  adelante del reloj de ingesta se rechaza. Las
  claves `(campaign_id, metric_date)` deben ser únicas; un snapshot sin PK que
  las repita se rechaza, no se deduplica. Dinero: se tolera solo ruido binario
  (< 1e-5); más de 4 decimales se rechaza; el rango NUMERIC(14,4) se valida
  después de cuantizar; un positivo que cuantiza a cero se rechaza;
  `impressions`/`clicks` respetan BIGINT y `orders` INTEGER. El `ON CONFLICT`
  apunta solo al índice parcial `metric_dedupe_reporte`; una colisión de PK
  aborta la corrida. Los motivos separan "misma version canonica (recopia o
  reintento)" de "source_report_id ya ingerido". `campaign_id`,
  `campaign_name` y `revision` con NUL se rechazan en la frontera de
  `ads_source.py` antes de tocar PostgreSQL. Todo motivo que se persiste
  en `ingest_run.skip_reason` escapa NUL y caracteres de control C0/C1 antes de
  llegar a PostgreSQL: una moneda o un `campaign_id` con NUL deja la corrida
  `ok=false`, con `finished_at`, sin datos parciales y con un motivo legible.
- **Renombre**: cambia `ad_entity.name` del nombre de la fecha más reciente;
  no crea observaciones. Un nombre ausente en el origen no borra el publicado.
  El nombre solo se aplica desde un snapshot **estrictamente posterior** al
  as-of de esa campaña: con el mismo as-of se conserva el publicado, y un
  snapshot atrasado se rechaza antes de tocar el catálogo. Una copia editada
  (mismas métricas, nombre viejo) no puede restaurar el nombre anterior.
- **Madurez**: MeLi **no** hereda el D-8 de Amazon. Se ingesta lo que el
  origen publica (T+0 parcial incluido). El sync de accounting finaliza
  T+1/T+2 y esa corrección llega como observación nueva.

### Programación

`tools/refresh_costos.sh` corre el comando al final, con su propio `corre` y
su log `meli_ads.log`; un fallo suyo no toca `costs`/`fx`/`ledger` y el exit
final sigue siendo distinto de 0. La línea del cron **no cambia**:

```cron
15 8 * * * /mnt/data/appdata/orbit/refresh_costos.sh >> /mnt/data/appdata/orbit/logs/costos.log 2>&1
```

Por qué 08:15 UTC alcanza (medido, no supuesto):

- `sync_meli_ads.py` no está en crontab: lo corre `goncloud-dashboard.service`
  cada 2 h (`INTERVAL_ADS = 2*3600`) y al arrancar. La última corrida
  exitosa fue `2026-10-29T01:29:22Z` y duró ~20 s (loop de 90 días).
- Con la fase observada (corridas a los :29 cada 2 h), a las 08:15 la última
  sincronización cae ~07:29 (46 min antes). Si el dashboard se reinicia, la
  fase cambia y el dato puede tener hasta 2 h: en ambos casos es el mismo día
  UTC y el día anterior ya tuvo al menos una pasada T+1. MeLi puede corregir
  hasta T+2; esa corrección entra como observación nueva, no se pisa.
- La siguiente corrida de accounting es ~09:29: no hay carrera con la copia.

### Activación (orden completo, sin desplegar desde este runbook)

1. Copiar el código y reconstruir la app con el CLI nuevo, usando el **SHA
   aprobado** en el `git archive` de la sección de rebuild (no `origin/master`,
   que puede no incluir esta fase). Verificar dentro del contenedor:
   `docker exec orbit-app-1 python -m app.cli ingest meli-ads --help`.
2. Ejecutar la **carga inicial manual** con el procedimiento de arriba, antes
   de instalar o habilitar el script que activa MeLi en cron. Comprobar
   `ingest_run` (`ok`, `rows_written`, `skip_reason` con `as_of=` o
   `futuro=`).
3. Ejecutar la **conciliación** de la sección siguiente contra ese snapshot.
   Debe salir con código 0 y `CONCILIACION OK`. Si falta o sobra una
   campaña/día, un día completo, un NULL se convirtió en cero, una métrica
   difiere o la moneda no es MXN, **detener la activación** y explicar la
   diferencia antes de seguir. La conciliación no es un smoke opcional.

   El comando exacto, desde la máquina del lead, con el snapshot local y un
   DSN de **solo lectura** de Orbit (nunca el de escritura) o un Postgres
   desechable con la misma ingesta. El DSN va por **entorno**, nunca como
   argumento: un argumento queda visible en `ps`. La ventana `--desde/--hasta`
   es explícita y no se deriva del snapshot: así un día perdido no desplaza el
   inicio. `DESDE` es el primer día declarado al activar (no `min(date)` del
   snapshot); `HASTA` es el último día conciliable: la ventana **cierra en
   AYER**, porque el desglose de campañas del día en curso todavía no existe.

   Abrir el túnel en una terminal de la máquina del lead. Ejecutar la carga del
   DSN y la conciliación en otra. El DSN remoto se captura sin imprimirlo y se
   reescribe al puerto local del túnel, nunca por `argv`.

   ```bash
   # Terminal A: dejar este proceso abierto durante la conciliación.
   ssh -N -L 5433:127.0.0.1:5432 goncloud

   # Terminal B: el snapshot ya fue copiado por el procedimiento anterior.
   test -f "$SNAPSHOT_LOCAL"
   DSN_REMOTO=$(ssh goncloud 'docker exec orbit-app-1 printenv ORBIT_DSN_READ')
   export CONCILIAR_DSN="$(DSN_REMOTO="$DSN_REMOTO" python3 -c 'import os; from urllib.parse import urlsplit, urlunsplit; p=urlsplit(os.environ["DSN_REMOTO"]); partes=p.netloc.rsplit("@", 1); auth=partes[0]+"@" if len(partes)==2 else ""; print(urlunsplit((p.scheme, auth+"127.0.0.1:5433", p.path, p.query, p.fragment)))')"
   unset DSN_REMOTO
   test -n "$CONCILIAR_DSN"
   DESDE=2026-04-16
   # Portable GNU/BSD (precedente: repricing-02 desplegar.sh): el bloque corre
   # en la máquina del lead (macOS), donde `date -d` de GNU no existe.
   HASTA=$(date -u -d yesterday +%F 2>/dev/null || date -u -v-1d +%F)
   uv run --frozen python \
     docs/evidencia/resumen-ads-multicanal/01-ingesta/30-revision-10266d91/scripts/conciliar.py \
     "$SNAPSHOT_LOCAL" --desde "$DESDE" --hasta "$HASTA"
   # Solo continuar si imprime CONCILIACION OK y sale 0.
   unset CONCILIAR_DSN
   ```

   Al terminar, cerrar el túnel con Ctrl-C y borrar `$SNAPSHOT_LOCAL` con sus
   posibles archivos `-wal` y `-shm`.

   La actividad del control anterior a `DESDE` se excluye y se reporta. Una
   campaña histórica o futura fuera de la ventana, un NULL o un error de
   conexión hacen fallar la conciliación. Si origen y Orbit traen desglose de
   HOY, ese desglose y su control diario también se concilian. Si ninguno trae
   campañas de HOY, el control T+0 se excluye y se reporta, incluso cuando
   está en ceros. Los errores de conexión se redactan con
   `app.redaction.scrub`.

4. Solo después de que la carga y la conciliación pasen, transferir el script
   de host **desde el SHA aprobado**. El servidor no es un checkout y el
   `git archive` de la app no copia este archivo. El archivo se materializa y
   valida LOCALMENTE antes de transferirlo: un SHA inválido no puede producir
   un archivo vacío que pase los checksums.

   ```bash
   set -euo pipefail
   SHA_APROBADO=<sha aprobado>
   ARCHIVO_LOCAL=$(mktemp /tmp/refresh_costos.XXXXXX)
   trap 'rm -f "$ARCHIVO_LOCAL"' EXIT
   git show "$SHA_APROBADO":tools/refresh_costos.sh > "$ARCHIVO_LOCAL"
   test -s "$ARCHIVO_LOCAL"                    # falla si vino vacio
   grep -q 'corre meli-ads meli_ads.log' "$ARCHIVO_LOCAL"
   bash -n "$ARCHIVO_LOCAL"
   SUM_LOCAL=$(sha256sum "$ARCHIVO_LOCAL" | awk '{print $1}')
   test -n "$SUM_LOCAL"
   scp "$ARCHIVO_LOCAL" goncloud:/tmp/refresh_costos.sh
   SUM_REMOTO=$(ssh goncloud 'sha256sum /tmp/refresh_costos.sh' | awk '{print $1}')
   test -n "$SUM_REMOTO" && test "$SUM_LOCAL" = "$SUM_REMOTO"
   ssh goncloud 'test -s /tmp/refresh_costos.sh && install -m 0755 /tmp/refresh_costos.sh /mnt/data/appdata/orbit/refresh_costos.sh'
   ```

   El bloque se copia completo. `set -euo pipefail` es obligatorio: si `git
   show`, `grep`, `bash -n`, `scp`, el checksum o el `install` fallan, el
   procedimiento se detiene antes de reemplazar el script operativo. Un
   archivo no vacío de un SHA viejo que no ejecute `meli-ads` tampoco pasa el
   `grep`. `mktemp` termina en `XXXXXX` y el `trap` borra el temporal aunque
   el bloque falle a mitad; así el reintento no choca con un archivo fijo.

5. Verificar sintaxis en el servidor:
   `ssh goncloud 'bash -n /mnt/data/appdata/orbit/refresh_costos.sh'`.
6. Mantener la línea del cron sin cambios. La primera corrida del cron ya
   incluye `meli-ads` porque el script instalado en el paso 4 lo ejecuta al
   final, aislado y con su propio log `meli_ads.log`.

### Conciliación

Ventana 2026-10-01..2026-10-28: suma de campañas contra
`meli_ads_metrics_daily`, **28/28 días idénticos** (spend 19,648.01 MXN,
ad_sales 85,950.09 MXN en ambas). La conciliación completa del snapshot
(196 días) contra Orbit en un Postgres desechable dio **784/784 filas y
196/196 días sin diferencias**. Consulta de control:

```sql
-- En el snapshot: la suma de campañas debe igualar el total diario.
WITH c AS (
  SELECT date, sum(clicks) clicks, sum(impressions) impressions,
         round(sum(spend),4) spend, round(sum(ad_sales),4) ad_sales
    FROM meli_ads_campaigns_daily GROUP BY date
)
SELECT m.date, m.spend, c.spend, m.ad_sales, c.ad_sales
  FROM meli_ads_metrics_daily m JOIN c ON c.date = m.date
 WHERE m.date BETWEEN '2026-10-01' AND '2026-10-28'
 ORDER BY m.date;
-- Ninguna fila debe diferir.
```

En Orbit, la observación vigente por campaña/día:

```sql
SELECT e.external_id, l.metric_date, l.cost, l.ad_revenue,
       l.impressions, l.clicks, l.orders, l.metric_currency
  FROM v_metric_latest l JOIN ad_entity e ON e.id = l.ad_entity_id
 WHERE e.platform = 'meli' AND e.kind = 'campaign'
 ORDER BY l.metric_date DESC, e.external_id;
```

### Rollback

No hay migración que revertir. Para **detener** la ingesta: quitar la línea
`corre meli-ads meli_ads.log || rc=1` de `refresh_costos.sh` (y su copia en
`/mnt/data/appdata/orbit/`), o dejar de desplegar el comando. Las filas ya
ingeridas quedan como historia y **no se borran en caliente**:
`ads_metric_observation` es append-only por trigger y `prohibir_mutacion`
rechaza UPDATE/DELETE. Las entidades `meli` se identifican con
`platform='meli' AND kind='campaign'`.

**No se restaura el backup completo de PostgreSQL como rollback rutinario.**
Ese backup revierte también escrituras ajenas posteriores. Si una recuperación
excepcional exige eliminar el histórico de MeLi, va en un procedimiento
separado, con backup verificado, alcance limitado a las filas de MeLi, pérdida
explícita de todo lo escrito después de ese backup (de cualquier fuente) y
aprobación del operador. No se ejecuta desde este runbook.

No borres corridas exitosas de MeLi. La marca de as-of vive en su
`skip_reason`. `ingest_run` no tiene purga (D7), pero **no es append-only**:
nace abierta y se sella con UPDATE por columna. Borrar una corrida
deduplicada pierde la marca y permite que un snapshot anterior vuelva a
entrar.

## Propuestas de Mercado Libre Ads (MELI ADS 01, solo lectura)

MELI ADS 01 suma un subsistema propio (`app/meli_ads/`) que **solo lee** Product
Ads y **solo propone**: no escribe campañas ni anuncios en Mercado Libre, no
toca `ads_metric_observation` ni `apply_queue`, no manda avisos de Telegram por
propuestas y **nunca enciende `live` solo**. Sus tablas nacen en
`migrations/0106_meli_ads_01.sql` (con su reversa
`migrations/0106_reversa_meli_ads_01.sql`) y las aplica el paso de migraciones
del motor, con su cabecera `-- sonda-aplicada:` en verde.

### Cron

`tools/despliegue/crontab-orbit.txt` trae el job `meli-ads:detalle`:

```
35 13,17,21 * * * cron-avisa --nombre "Propuestas de Mercado Libre Ads" --cada 24 -- \
  /bin/bash -c '/usr/bin/flock -n -E 75 /tmp/meli-ads-detalle.lock \
  docker exec orbit-app-1 python -m app.cli ingest meli-ads-detalle && \
  docker exec orbit-app-1 python -m app.cli meli-ads-evaluar'
```

Las **13:35 UTC** caen después de costos/ledger (08:15), el catálogo de MeLi
(11:30) y la estimación de MeLi (13:10): el ciclo de propuestas necesita esas
tres fuentes frescas. El `flock` comparte candado entre la ingesta y el ciclo, y
`cron-avisa` solo reporta fallos técnicos del cron (cero avisos por propuestas).
El bloque converge con el paso 5b del motor, igual que el resto del crontab.

Las corridas de las 17:35 y 21:35 repiten la lectura el mismo día. Mercado Libre
a veces entrega totales por anuncio que no cuadran con los de la campaña y horas
después sí cuadran. Un día viejo que no cuadra conserva lo guardado y queda en
`skip_reason`; si no cuadra el día de corte, la corrida falla y la siguiente
reintenta.

### Gasto único por campaña y día (`0114`)

El Resumen y la tabla de campañas leen `v_meli_campana_dia`: la fila de la API
cuando existe y, si no, la de contabilidad. Por eso un día nuevo puede verse con
contabilidad entre las 08:15 y las 13:35 UTC y cambiar a la API después. Si la
ingesta de la API falla o se apaga, los días nuevos salen de contabilidad.

`0114` solo crea la vista y su permiso de lectura; `desplegar.sh` la aplica antes
que el código. La reversa (`0114_reversa_meli_gasto_unico.sql`, `DROP VIEW`) se
corre **solo después** de regresar el código, o el Resumen deja de cargar.

`0115` redefine la vista con las mismas filas: en `0114` el Resumen de meli
tardaba 6.6 s porque recorría todas las observaciones de Amazon. Su reversa
(`0115_reversa_meli_gasto_unico_plan.sql`) devuelve la definición de `0114`, no
quita la vista y se puede correr con el código actual.

### Encendido controlado (`shadow` → `live`)

El despliegue llega hasta `shadow`. `live` lo enciende el dueño, después de
revisar las propuestas de práctica.

```bash
# 1) Migracion 0106: el paso de migraciones del motor; la sonda debe dar t.
# 2) Backfill de 60 dias (source='meli_ads_backfill': no mueve la foto actual).
docker exec orbit-app-1 python -m app.cli ingest meli-ads-detalle --backfill-dias 60
# 3) Corrida diaria normal + modo shadow + ciclo de propuestas.
docker exec orbit-app-1 python -m app.cli ingest meli-ads-detalle
docker exec orbit-app-1 python -m app.cli meli-ads-modo --modo shadow --actor david
docker exec orbit-app-1 python -m app.cli meli-ads-evaluar
# 4) Revisar /cortes (seccion Mercado Libre) y /api/dashboard/chrome (propuestas.meli).
```

Sondas obligatorias antes de `live` (se archivan en
`docs/evidencia/meli-ads-01/`):

Primero, `0106` aplicada y permisos reales probados con `orbit_ingest`,
`orbit_decide`, `orbit_read` y `orbit_admin`.
Después, que un anuncio eliminado siga apareciendo en `ads/search`: la
conciliación anuncios vs campañas no se pone en rojo.
Luego, el huso horario con el que MeLi agrupa `date_from`/`date_to` para `MLM`
frente a `America/Mexico_City`.
Por último, la causa del desfase de las ganadoras detenidas con stock en el
catálogo (`11:30` vs `13:35`).

```bash
# 5) Encendido (solo tras revisar shadow con el dueno; NUNCA automatico).
docker exec orbit-app-1 python -m app.cli meli-ads-modo --modo live --actor david
docker exec orbit-app-1 python -m app.cli meli-ads-evaluar
```

Al pasar `shadow -> live` las abiertas de práctica se cierran como `obsoleta`
(`cierre_motivo='cambio_modo'`), nunca como `descartada`: `live` arranca limpio
el mismo día. Bajar de `live` a `shadow`/`off` no toca las filas `live`.

### Reversa

Para apagar la superficie: `meli-ads-modo --modo off`; `/cortes` y `/chrome`
dejan de consultar las tablas de MeLi Ads. Para retirar el subsistema: quitar la
línea del crontab (converge en el siguiente despliegue) y aplicar
`0106_reversa_meli_ads_01.sql` (antes, `0114_reversa_meli_gasto_unico.sql` con el
código ya regresado: la vista `v_meli_campana_dia` depende de las de `0106`). La historia de propuestas se pierde con la
tabla, así que va con backup verificado y aprobación del operador.

## Promociones de Mercado Libre (PROMOCIONES 01 P3, solo lectura)

`app/promos/` observa las promociones de MeLi sin escribir nada en la
plataforma: invitaciones candidatas y pendientes por promocion, mas el descuento
propio y los relampagos de cada publicacion activa. Cada corrida guarda una foto
append-only en `promo_observacion` (migracion `0109`) y la vista
`v_promo_vigente` muestra solo la ultima corrida `ok = true` por plataforma.

- **Cron:** `58 12 * * *` con `# job_key=promos:meli`, `cron-avisa` y
  `flock -n -E 75 /tmp/promos-meli.lock` en el bloque canonico
  `tools/despliegue/crontab-orbit.txt`. Comando:
  `docker exec orbit-app-1 python -m app.promos ingest --platform meli`.
  Cae despues de la estimacion de las 12:45 y antes de la corrida de precios de
  las 13:10 (solo lee; no toca precios).
- **Comprobacion de despliegue:** `docs/evidencia/promociones-01/despliegue/p3.sh`
  (solo lectura contra produccion). Pasa si la ultima corrida quedo `ok`, si sus
  `llamadas` caen entre `activas + 5` y `activas + 30`, si los tipos y conteos de
  `v_promo_vigente` por fuente (`por_promocion` y `por_publicacion`) cuadran con
  una relectura en memoria de `ClienteMeli` y si la corrida duro 5 minutos o
  menos.
- **Correr a mano:** `docker exec orbit-app-1 python -m app.promos ingest --platform meli`
  (usa `ORBIT_DSN_INGEST`; sin DSN falla en cerrado). La corrida queda en
  `ingest_run` con `source = 'promos_meli'`.
- **Reversa:** antes de la primera fila, `rollback.sh` revierte codigo + `0109`.
  Despues de la primera corrida, `git revert` del PR y desplegar: la migracion se
  queda aplicada porque la reversa se niega con filas (la historia no se borra).
  Las tablas nuevas no las lee el codigo anterior.

## Promociones de Amazon (PROMOCIONES 01 P4, solo lectura)

`app/promos/amazon.py` lee la Promotions API v2025-12-01 y proyecta los precios
rebajados de Listings a `promo_observacion`, sin escribir nada en Amazon. Cada
corrida deja una foto append-only con `source = 'promos_amazon_mx'` o
`'promos_amazon_us'` y la vista `v_promo_vigente` muestra solo la ultima corrida
`ok = true` por plataforma.

- **Cron:** `5 6 * * *` con `# job_key=promos:amazon_mx` y `10 6 * * *` con
  `# job_key=promos:amazon_us`, las dos con `cron-avisa` y
  `flock -n -E 75 /tmp/promos-amazon-{mx,us}.lock` en el bloque canonico
  `tools/despliegue/crontab-orbit.txt`. Comandos:
  `docker exec orbit-app-1 python -m app.promos ingest --platform amazon_mx` y
  `... --platform amazon_us`. Caen despues de `spapi-diario` (05:00–05:47) y
  antes de `ingest:structure` (06:45).
- **Que lee:** `searchPromotions` en dos llamadas (estados abiertos sin filtro
  de fecha y estados cerrados desde la ultima corrida `ok`), `getPromotion` y
  `getSelection` para mapear cada SKU a su `listing`, y las ventanas
  `vigente_o_futuro` de la ultima observacion de `spapi_listing_estado_observation`.
  Su cubo es propio a 0.1 consultas por segundo (1 cada 10 s).
- **Frescura:** si la ultima lectura de Listings de esa plataforma tiene mas de
  36 h, la corrida queda `ok = false` con motivo «Listings sin leer» y no se
  gasta cuota de Promotions API. Un 403 de Promotions API es fatal con motivo
  «falta rol».
- **Comprobacion de despliegue:** `docs/evidencia/promociones-01/despliegue/p4.sh`
  (solo lectura contra produccion). Pasa si la 0109 esta aplicada, si las dos
  ultimas corridas quedaron `ok` en 120 s o menos, si `v_promo_vigente` de
  `amazon_promociones` cuadra con una relectura de `searchPromotions` y si
  `amazon_listings` cuadra con las ventanas `vigente_o_futuro` de la ultima
  observacion de Listings.
- **Correr a mano:** `docker exec orbit-app-1 python -m app.promos ingest --platform amazon_mx`
  (o `amazon_us`; usa `ORBIT_DSN_INGEST`; sin DSN falla en cerrado).

## Crons de Orbit (crontab de `gon`, ADITIVO)

Tres jobs NUEVOS en el crontab de `gon`. Los de accounting (y el resto:
EHV, heartbeat, etc.) **no se tocan**. El backup de Postgres sigue en el
crontab de **root** (`30 3 * * * backup.sh`) — tampoco se toca.

El server está en UTC: estas horas SON UTC.

| UTC   | job_key | comando |
|-------|---------|---------|
| 06:05 | `promos:amazon_mx` | `python -m app.promos ingest --platform amazon_mx` (PROMOCIONES 01 P4: solo lectura de Promotions API y proyeccion de Listings de Amazon MX; cae despues de `spapi-diario` (05:00–05:47) y antes de `ingest:structure` (06:45); flock + log, ver «Promociones de Amazon») |
| 06:10 | `promos:amazon_us` | `python -m app.promos ingest --platform amazon_us` (PROMOCIONES 01 P4: igual que MX, con 5 min de separacion y antes de `ingest:structure`; flock + log, ver «Promociones de Amazon») |
| 06:45 | `ingest:structure` | `python -m app.cli ingest structure` |
| 08:10, 10:40, 13:15 | `ingest:diario` | `python -m app.cli ingest diario` (ingesta-01 A.2: métricas + productos + placements en UNA descarga; rango de 31 días que termina en el último día ya cerrado en MX y en US: con ARREGLOS 03 D-E el «ayer» de US se guarda cuando termina en Los Ángeles, a las 08:00 UTC en invierno y 07:00 UTC en verano, por eso la primera corrida es a las 08:10; los tres horarios salen de `HORARIOS_INGESTA` en `app/ads/diario.py` y cada corrida reintenta lo que faltó: `--solo-faltantes` salta los grupos ya al día) |
| 09:05, 10:05, 13:05, 16:05 | `avisos-campana` | `python -m app.cli avisos-campana` (BIDS 02 V.4; reintenta si la ingesta llega tarde; en el bloque canónico `tools/despliegue/crontab-orbit.txt`) |
| 09:20, 10:20, 13:20, 16:20 | `impulso-vigia` | `python -m app.cli impulso-vigia` (BIDS 02 I.3; reintenta si la ingesta llega tarde; en el bloque canónico `tools/despliegue/crontab-orbit.txt`) |
| 09:40/09:41, 10:40/10:41, 13:40/13:41, 16:40/16:41 | `ads_optimizer:amazon_us` + `ads_optimizer:amazon_mx` | `python -m app.cli cycle --platform …` (US y MX arrancan con un minuto de diferencia y pueden solaparse si US sigue activo; cada plataforma tiene su candado; los reintentos corren si la ingesta llega tarde y no repiten un ciclo cerrado) |
| 09:30, 21:30 | `jev-senales` | `python -m app.cli jev-senales --aplicar` (JEV ADS 02 S.4; en el bloque canónico `tools/despliegue/crontab-orbit.txt`) |
| 11:00 | `jev-vigia` | `python -m app.cli jev-vigia` (CLARIDAD 01 B.5: si Jev está encendido y su último `inicio` tiene más de 13 h, avisa por Telegram; cubre la línea de jev-senales borrada o un candado colgado. Lee con `ORBIT_DSN_READ`, sin estado. Vive en el bloque canónico `tools/despliegue/crontab-orbit.txt`; `tools/despliegue/cron_orbit.sh instala` elimina cualquier duplicado que hubiera quedado fuera del bloque) |
| 10:00–12:50, /10 min | `ads-salud` | `python -m app.cli ads-salud` (ads-proteccion-01 A.3: salud de la ingesta principal; el cron dispara cada 10 min y el job reporta el atraso desde las 10:30 UTC con reintentos hasta las 12:50; la linea no cambio en ingesta-01 A.4) |
| 12:15 | `precio-muestras:amazon_mx` | `python -m app.envio_muestras --platform amazon_mx --canal fbm` (REPRICING 02 D.3: job diario de muestras MX antes de la estimacion) |
| 12:20 | `precio-muestras:amazon_us` | `python -m app.envio_muestras --platform amazon_us --canal fbm` (REPRICING 02 D.3: job diario de muestras US antes de la estimacion) |
| 13:10 + repasos 15-23/2 | `precio:amazon_mx,amazon_us` | `python -m app.cli precio --platform amazon_mx --platform amazon_us` (REPRICING 02 D.3: diaria 13:10 + repasos cada 2 h, MX y US en serie; flock + log, lineas exactas abajo) |
| 11:30 | `meli-catalogo` | `python -m app.meli.catalogo` (REPRICING 02 D.4: catalogo MeLi antes de la corrida) |
| 12:25 | `precio-muestras:meli` | `python -m app.envio_muestras --platform meli --canal meli` (REPRICING 02 D.4: muestras MeLi antes de la estimacion) |
| 12:58 | `promos:meli` | `python -m app.promos ingest --platform meli` (PROMOCIONES 01 P3: solo lectura de promociones de MeLi, despues de la estimacion de las 12:45 y antes de la corrida de precios de las 13:10; flock + log, ver «Promociones de Mercado Libre») |
| 13:10 + repasos 15-23/2 | `precio:meli` | `python -m app.cli precio --platform meli` (REPRICING 02 D.4: diaria 13:10 + repasos cada 2 h; flock propio + log, lineas exactas abajo) |
| 02:25, 06:25, 10:25, 14:25, 18:25, 22:25 | `envios:amazon_mx` | `python -m app.cli ingest spapi_orders --platform amazon_mx` (ENVIOS 01: pedidos y paquetes; en el bloque canónico, ver «Envíos cada 4 h») |
| 02:32, 06:32, 10:32, 14:32, 18:32, 22:32 | `envios:amazon_us` | `python -m app.cli ingest spapi_orders --platform amazon_us` (ENVIOS 01: pedidos y paquetes; en el bloque canónico, ver «Envíos cada 4 h») |
| 02:40, 06:40, 10:40, 14:40, 18:40, 22:40 | `envios:meli` | `python -m app.cli ingest envios_meli` (ENVIOS 01: pedidos y envíos de Mercado Libre; en el bloque canónico, ver «Envíos cada 4 h») |

Corrida diaria de precios (REPRICING 02 D.3), `amazon_mx` y `amazon_us`
en serie: la diaria de las 13:10 UTC mas los repasos de las 15:10 a las
23:10 UTC cada 2 h (el repaso aplica lo pendiente y lo soltado por el
dueno; sin nada pendiente no toca la plataforma). `meli` se agenda en
su fase (D.4, bloque MeLi abajo). El job de muestras corre antes de
la estimacion (12:15 MX, 12:20 US); el dia del despliegue no hay
muestras hasta las 12:15 UTC. J-H3: si la mayoria de las publicaciones
del lote no tiene el insumo del dia (oferta o valoracion) antes de las
21:00 UTC, la corrida no escribe decisiones y espera al repaso
siguiente; desde las 21:00 UTC decide con lo que haya.
Lineas EXACTAS del crontab de `gon` (la prueba
`test_linea_crontab_en_deploy` las pinza de
`tests/test_precio_corrida.py::LINEA_CRONTAB_PRECIO`,
`::LINEA_CRONTAB_PRECIO_REPASOS`, `::LINEA_CRONTAB_MUESTRAS_MX` y
`::LINEA_CRONTAB_MUESTRAS_US`):

```cron
10 13 * * * /usr/bin/flock -n /tmp/precio-spapi.lock docker exec orbit-app-1 python -m app.cli precio --platform amazon_mx --platform amazon_us >> /mnt/data/appdata/orbit/logs/precio-corrida.log 2>&1
10 15-23/2 * * * /usr/bin/flock -n /tmp/precio-spapi.lock docker exec orbit-app-1 python -m app.cli precio --platform amazon_mx --platform amazon_us >> /mnt/data/appdata/orbit/logs/precio-corrida.log 2>&1
15 12 * * * docker exec orbit-app-1 python -m app.envio_muestras --platform amazon_mx --canal fbm >> /mnt/data/appdata/orbit/logs/precio-muestras.log 2>&1
20 12 * * * docker exec orbit-app-1 python -m app.envio_muestras --platform amazon_us --canal fbm >> /mnt/data/appdata/orbit/logs/precio-muestras.log 2>&1
```

Forma de escritura MeLi SELLADA (`items_price_put_v1`, #467, sonda X.4 del
2026-10-17): con variaciones el precio va solo en cada variacion (`price` en
la raiz da 400 `item.price.not_modifiable`). Un redespliegue de D.4 ya no
exige `pendiente_sonda`, porque la 0073 esta aplicada.

MeLi (REPRICING 02 D.4): catalogo 11:30, muestras 12:25, corrida
13:10 y repasos 15:10-23:10 cada 2 h (`precio-meli.lock` propio: la
corrida Amazon usa el suyo; a las 13:10 corren las dos, cada una con
su lock y su log). Lineas EXACTAS (las pinza
`test_linea_crontab_meli_en_deploy` de
`tests/test_precio_corrida.py::LINEA_CRONTAB_MELI_*`):

```cron
30 11 * * * docker exec orbit-app-1 python -m app.meli.catalogo >> /mnt/data/appdata/orbit/logs/meli-catalogo.log 2>&1
25 12 * * * docker exec orbit-app-1 python -m app.envio_muestras --platform meli --canal meli >> /mnt/data/appdata/orbit/logs/precio-muestras.log 2>&1
10 13 * * * /usr/bin/flock -n /tmp/precio-meli.lock docker exec orbit-app-1 python -m app.cli precio --platform meli >> /mnt/data/appdata/orbit/logs/precio-meli.log 2>&1
10 15-23/2 * * * /usr/bin/flock -n /tmp/precio-meli.lock docker exec orbit-app-1 python -m app.cli precio --platform meli >> /mnt/data/appdata/orbit/logs/precio-meli.log 2>&1
```

Antes de instalar las líneas: la 0039 aplicada y las claves `precio_*`
sembradas (D.0) mas las de la 0054 (apagador, fusible y senal);
`ORBIT_DSN_DECIDE` presente **dentro** de `orbit-app-1`
(`docker exec` no pasa el entorno del host); el pase diario de Pricing
(`spapi_price_observation`) corre antes de las 13:10 UTC; la corrida solo
aplica goals `live` (sin goals o todos en `shadow`, no toca Amazon); y la
forma del parche sellada (A.4): antes de A.4 solo goals en `shadow`.

Interruptor de politica de bid (BIDS 02): la clave
`ads_bid_politica_<plataforma>` de la `config_version` vigente manda.
Ausente = el ciclo corre sin mover bids (PAUSE, negativos y cosecha
siguen); con valor `niveles_v3` = motor encendido. X.1 la escribio
en MX y en US junto con
`ads_target_fraccion_margen_amazon_us = 0.8` (decision D1; MX sigue
en 0.5). Apagar es quitar la clave con
`docs/evidencia/bids-02/ejecucion/X.1/apagar.sh`; no hay regreso a
la politica vieja.

`job_key` del ciclo es `app.cycle.job_key_de` (`ads_optimizer:<platform>`),
la misma fuente que el CLI. Los de ingesta quedan como comentario en el
crontab y como `ingest_run.source` (`amazon_ads_structure_v2` /
`amazon_ads_reports_v3` para el pipeline principal /
`amazon_ads_products_v3` para productos anunciados desde la migracion 0040 /
`amazon_ads_placements_v3` para placements desde la 0062). El diario (A.2)
los corre juntos en una sola descarga.

Señal Jev por búsqueda-en-grupo (JEV ADS 02): dos corridas al día. En
producción el job está encendido (`config_version` 30: `jev.senales` true,
`jev.tope_diario` 10000, `jev.min_clics` 3). `jev.avisos` sigue ausente, así
que no hay Telegram. Apagar las señales es otra fila de config sin
`jev.senales`. La línea efectiva está en `tools/despliegue/crontab-orbit.txt` (bloque
canónico) con `job_key=jev-senales`; `cron_orbit.sh instala` la reemplaza
completa. La prueba `test_el_bloque_canonico_trae_una_sola_linea_de_jev_senales`
la pinza en `tests/test_jev_senales_cron.py`.

Vigía diario del impulso (BIDS 02 I.3): lee el acumulado de cada
impulso vivo, guarda la lectura y actúa (pausar o graduar). La línea
efectiva está en `tools/despliegue/crontab-orbit.txt` (bloque canónico) con
`job_key=impulso-vigia`; `cron_orbit.sh instala` la reemplaza completa. La
prueba `test_el_bloque_canonico_trae_una_sola_linea_de_impulso_vigia` la
pinza en `tests/test_impulso_vigia_cron.py`.

Prerrequisitos: migraciones 0051 y 0052 aplicadas, login `orbit_jev` y
`ORBIT_DSN_JEV` en el `.env` (bloque S.3 de más abajo), y `ORBIT_DSN_READ`
presente **dentro** de `orbit-app-1` (`docker exec` no pasa el entorno del
host). Las líneas de `jev-senales` e `impulso-vigia` ya están en el bloque
canónico; `tools/despliegue/cron_orbit.sh instala` las deja en el crontab (el
despliegue lo hace solo). No se agregan a mano. La **reversa** del bloque la
hace `rollback.sh`: restaura el bloque anterior desde el respaldo que deja
`cron_orbit.sh instala`; las tablas `jev_*` quedan intactas (el job apagado no
escribe).

Avisos diarios de campaña (BIDS 02 V.4): Telegram a las 09:05, 10:05, 13:05 y
16:05 UTC; los reintentos cubren la ingesta del diario cuando llega tarde y
corren antes del ciclo de esa hora. La línea efectiva está en
`tools/despliegue/crontab-orbit.txt` (bloque canónico) con
`job_key=avisos-campana`; `cron_orbit.sh instala` la reemplaza completa. La
prueba `test_el_bloque_canonico_trae_una_sola_linea_de_avisos` la pinza en
`tests/test_avisos_campana_cron.py`.

Prerrequisitos: migraciones 0061 y 0062 aplicadas, `ORBIT_DSN_READ` y
`ORBIT_DSN_INGEST` presentes **dentro** de `orbit-app-1` (`docker exec` no
pasa el entorno del host). La línea de `avisos-campana` ya está en el bloque
canónico; `tools/despliegue/cron_orbit.sh instala` la deja en el crontab (el
despliegue lo hace solo). No se agrega a mano. La **reversa** del bloque la
hace `rollback.sh`: restaura el bloque anterior desde el respaldo de
`cron_orbit.sh instala`; el job apagado no escribe y las marcas quedan en
`ingest_run` como historia.

ADS PROTECCION 01 A.3 requiere aplicar `0040_ads_report_result.sql` y despues
`0041_ads_ingest_alert.sql` antes de actualizar `orbit-app-1`. La 0041 guarda
episodios y acuses; no reescribe metricas. Comprobar con
`SELECT count(*) FROM ads_ingest_incident` y leer
`/api/dashboard/salud` (`plataformas.amazon_us.ads_ingest` y
`plataformas.amazon_mx.ads_ingest`). El comando `python -m app.cli ads-salud`
se puede repetir: antes de 10:30 UTC no abre atraso y despues reintenta hasta
seis veces los avisos pendientes. La ausencia de `telegram.json` deja pending;
no cuenta como entrega. El cron de productos nunca cierra un incidente principal.

### Envíos cada 4 h (ENVIOS 01)

Tres líneas del bloque canónico `tools/despliegue/crontab-orbit.txt`, con
`job_key=envios:amazon_mx`, `envios:amazon_us` y `envios:meli`, escalonadas
7 y 8 minutos. Solo leen de Amazon SP-API y de Mercado Libre. Cada una lleva
`cron-avisa --cada 4` y su propio candado (`flock -n -E 75` sobre
`/tmp/envios-amazon-mx.lock`, `/tmp/envios-amazon-us.lock` y
`/tmp/envios-meli.lock`): si la corrida anterior sigue viva, la nueva sale 75
sin arrancar. Según la lectura de `cron-avisa` del 2026-11-09
(`docs/evidencia/arreglos-2026-11-09/operacion/SINTESIS.md`; el script vive
solo en el servidor), la salida 75 no toca el estado del aviso. Las tres
escriben en `/mnt/data/appdata/orbit/logs/envios.log`. Las pinza
`tests/test_envios_cron.py`.

**Instalación.** No se agregan a mano. `desplegar.sh` aplica la migración
`0102_envios01_seguimiento.sql` en el paso (4), copia el código y recrea
`orbit-app-1` en el (5), y recién en el (5b) instala el bloque con
`cron_orbit.sh prepara` e `instala`; `checklist.sh` falla si el bloque del
crontab de `gon` no es el canónico. La reversa (`rollback.sh`) restaura el
bloque anterior antes de revertir el código y la migración.

**Prerrequisitos** dentro de `orbit-app-1` (`docker exec` no pasa el entorno
del host): `ORBIT_DSN_INGEST`, las credenciales SP-API que ya usa
`spapi_orders` y `meli_tokens.json` en `secrets/`. Orbit no renueva ese pase
de Mercado Libre: si está vencido, `envios_meli` sale 1.

**Verificación** tras desplegar, en `goncloud`:

```bash
crontab -u gon -l | grep -A1 'job_key=envios:'   # tres comentarios, cada uno con su línea
docker exec orbit-app-1 python -m app.cli ingest spapi_orders --platform amazon_mx
docker exec orbit-app-1 python -m app.cli ingest spapi_orders --platform amazon_us
docker exec orbit-app-1 python -m app.cli ingest envios_meli
tail -n 20 /mnt/data/appdata/orbit/logs/envios.log   # corridas del cron
```

Cada comando sale 0 si la lectura quedó completa y distinto de 0 si no. En
Mercado Libre, un envío sin leer o con respuesta ilegible deja la corrida como
fallida (los demás se guardan igual). La excepción es un envío abierto que ya
no vino en la búsqueda y se compró antes de su ventana de 30 días: queda en
`skip_reason` como `envio_viejo_no_leido` o `envio_viejo_ilegible`, pinta aviso
en `/salud` y por sí solo no hace fallar la corrida. Un 401 la aborta siempre.
La pantalla `/envios` muestra la última lectura correcta por mercado y la marca
`Atrasada` cuando pasan más de 8 h.

#### Cierre por vencimiento (Mercado Libre)

Un envío sin estado final (entregado, devuelto o cancelado) con más de N días
desde la compra se muestra como `Cerrado por vencimiento, sin confirmar
entrega` y deja de releerse. No se borra nada. N vive en `config_version`
(`envios_meli_dias_cierre`, de 30 a 365; sin la clave, 90). La migración
`0103_envios01_ventana_cierre.sql` la siembra en 90 con una config nueva
(reversa `0103_reversa_envios01_ventana_cierre.sql`); la aplica `desplegar.sh`
en el paso (4). Un valor presente e inválido hace fallar `envios_meli` y deja
`/envios` y `/api/envios` en 503 con el motivo.

```bash
# cambiar N (config_version nueva; si ya es el vigente no escribe nada)
docker exec orbit-app-1 python -m app.cli envios-ventana --dias 90
# releer envíos concretos aunque estén cerrados o vencidos (repetible);
# REF es el id del envío (shipment.id), no el del pedido
docker exec orbit-app-1 python -m app.cli ingest envios_meli --releer REF --releer OTRA_REF
```

`--releer` corre la ingesta normal y además lee esas referencias; si una de
ellas falla o llega ilegible, la corrida sale 1 sea cual sea su edad. Si la
fuente informa la entrega, queda una observación nueva y gana ese estado. Una
referencia que no está en la base sale 2 sin consultar nada.

Cuántos van cerrados por vencimiento, en toda la historia (solo lectura; el
mismo número que `/envios` y `vencimiento.cerrados` en `GET /api/envios`):

```sql
WITH ventana AS (
    SELECT COALESCE(
        (SELECT settings ->> 'envios_meli_dias_cierre'
           FROM config_version ORDER BY id DESC LIMIT 1), '90')::int AS dias
)
SELECT v.dias, count(e.envio_ref) AS cerrados_por_vencimiento
  FROM ventana v
  LEFT JOIN v_envio_actual e
    ON e.platform = 'meli'
   AND e.pedido_creado_el < now() - make_interval(hours => 24 * v.dias)
   AND NOT COALESCE(
           e.estado_fuente IN ('delivered', 'cancelled')
           OR (e.estado_fuente = 'not_delivered' AND e.devuelto_el IS NOT NULL),
           false)
 GROUP BY v.dias;
```

Cuáles son esas referencias, para pasarlas a `--releer` (solo lectura; la misma
regla que el conteo, de la compra más antigua a la más reciente; `envio_ref` es
el REF):

```sql
WITH ventana AS (
    SELECT COALESCE(
        (SELECT settings ->> 'envios_meli_dias_cierre'
           FROM config_version ORDER BY id DESC LIMIT 1), '90')::int AS dias
)
SELECT e.envio_ref, e.pedidos, e.estado_fuente, e.subestado_fuente, e.pedido_creado_el
  FROM ventana v
  JOIN v_envio_actual e
    ON e.platform = 'meli'
   AND e.pedido_creado_el < now() - make_interval(hours => 24 * v.dias)
   AND NOT COALESCE(
           e.estado_fuente IN ('delivered', 'cancelled')
           OR (e.estado_fuente = 'not_delivered' AND e.devuelto_el IS NOT NULL),
           false)
 ORDER BY e.pedido_creado_el, e.envio_ref;
```

### Ingestas SP-API diarias 05:00–06:30 (A.5, PROPUESTA — NO instalada)

Ocho corridas **en serie dentro de UN wrapper**, no ocho líneas de
crontab. La revisión A.R (hallazgo H1) encontró tres defectos en la
versión anterior de esta propuesta, y los tres tienen la misma raíz:
ocho líneas independientes de Vixie no son una secuencia.

1. **No corrían en serie de verdad.** El texto decía «en serie a
   propósito» (los limitadores son por proceso y dos procesos contra la
   misma quota Amazon se canibalizan), pero el artefacto no encadenaba
   nada: si pricing MX se pasaba de su slot, US arrancaba encima.
2. **Colchón de ~2 min.** Presupuesto medido de pricing MX: 342 ASIN ×
   2 llamadas a 0.5/s ≈ 22.8 min en un slot de 25. Un solo 429 con
   `Retry-After` de 60 s (el tope del cliente) lo revienta.
3. **El instalador de ORBIT 03 las borraba.** El comando idempotente de
   más abajo filtra `grep -v "app.cli ingest"`, y las ocho líneas
   calzaban ese patrón: re-aplicar el bloque de Ads las eliminaba del
   crontab **en silencio y sin error**.

**Wrapper** (versionado en `scripts/spapi-diario.sh`; el despliegue lo copia
a `/mnt/data/appdata/orbit/spapi-diario.sh` con `chmod +x`), que resuelve 1 y
2 — la secuencia es del shell, no del reloj, así que un retraso corre el
resto en vez de solaparlo. Orden: orders, listings, inventario y pricing, cada
una en `amazon_mx` y luego `amazon_us`; sin `set -e`, una falla no cancela las
siguientes. **Repetición:** cada fuente/plataforma cuya ingesta sale distinta
de 0 se repite una vez, al final y en el mismo orden; si la repetición
arrancaría después de las 06:15 UTC no corre y el log dice `no repito
<fuente> <plataforma>: ya son las HH:MM UTC`. Una repetición que vuelve a
fallar no se repite otra vez. La hora sale de `date -u` (en pruebas,
`SPAPI_DIARIO_AHORA=HH:MM`). Pruebas: `tests/test_spapi_diario.py`.

Las tres baratas van primero y **pricing al final**: es la larga y la
menos urgente, así que un sobrepaso suyo no le come la ventana a nadie.
Presupuesto: orders/listings/inventario ~2 min cada una (~12 min) +
pricing MX ~23 + US ~12 ≈ **47 min**. Arrancando 05:00 termina ~05:47,
con casi una hora de margen antes del sync de estructura de 06:45.

**Una sola línea de crontab**, que resuelve 3 — no contiene `app.cli
ingest`, así que el instalador de Ads no la toca, y su `job_key` es
propio (`spapi:`, no `ingest:`):

```cron
# job_key=spapi:diario  SP-API 01 A.5 (las 8 ingestas, wrapper en serie)
00 5 * * * /usr/bin/flock -n /tmp/spapi-diario.lock /mnt/data/appdata/orbit/spapi-diario.sh >> /mnt/data/appdata/orbit/logs/spapi-diario.log 2>&1
```

`flock -n`: si la corrida de ayer sigue viva, la de hoy sale de
inmediato en vez de duplicar la quota. El redirect a `logs/` es el mismo
patrón de los crons ya instalados; sin él, stdout se va al mail de cron
o se pierde.

**Al instalar (A.6), verificar las dos convivencias**: que la línea
sobreviva a re-correr el instalador de ORBIT 03 (`crontab -l | grep
spapi:diario` después de re-aplicarlo), y que el wrapper sea ejecutable
y su log exista tras la primera corrida. Instalar es A.6 (dueño), no
esta tarea.

### Vigilante SP-API 07:30 (aviso del silencio o la falla)

Si una ingesta **falla**, ella misma sella su `ingest_run`, pero `salud.py`
avisa a la segunda falla seguida (salvo `lwa_fallido` y `http_429`, que
avisan de inmediato). Si el cron **no dispara** (crontab pisado, `flock`
atorado, reinicio en la ventana), no hay fila que fallar. El vigilante
(`app/spapi/vigilante.py`, solo lectura con `ORBIT_DSN_READ`) avisa de
ambos casos: a las 07:30 UTC revisa la ventana 04:30–07:30 de `ingest_run`
y, si falta una corrida ok, manda UN Telegram con los pares afectados. En
verde es silencioso (no envía nada); si no puede leer, manda el aviso
ciego. `rows_written = 0` sigue contando como corrida ok.

**Límite conocido: contenedor caído no avisa.** El vigilante corre
dentro de `orbit-app-1` vía `docker exec`: si el contenedor no está
corriendo, el `docker exec` falla en el host, Python nunca arranca y
NO sale el aviso por Telegram — solo queda el error de docker en
`spapi-vigilante.log`. Un aviso que sobreviva al contenedor caído
tendría que salir del propio host, y los secretos de Telegram viven
en `secrets/` (700 root), fuera del alcance del usuario del cron:
es una tarea aparte, fuera de este PR.

**Línea de crontab** (copiada de `LINEA_CRONTAB_VIGILANTE` en
`tests/test_spapi_vigilante.py`; el test pinza que esté aquí exacta):
top-level `spapi_vigilante`, **sin `app.cli ingest`** para que el
instalador de ORBIT 03 no la borre (mismo hallazgo H1 que `spapi:diario`),
con `flock`, log y `job_key` propio:

```cron
# job_key=spapi:vigilante  aviso si el cron spapi:diario no dejó sus 8 corridas
30 7 * * * /usr/bin/flock -n /tmp/spapi-vigilante.lock docker exec orbit-app-1 python -m app.cli spapi_vigilante >> /mnt/data/appdata/orbit/logs/spapi-vigilante.log 2>&1
```

**Instalación** (dueño, con `!`, posterior al merge): agregar las dos
líneas al crontab de `gon` (`crontab -e`; nada más se toca) y verificar
con el paso (c) de abajo. La **reversa** es borrar la línea del
crontab: el vigilante no escribe nada en la base.

**Prueba del silencio** (dueño, con `!`, tres pasos). Antes del paso (b),
avisa en el chat de Telegram que el siguiente aviso es una prueba: manda un
Telegram real, igual a un incidente, y es la única forma de probar el canal
de punta a punta (una sola vez, el día de la instalación).

(a) `--dry-run` sobre la ventana de hoy debe decir `faltan 0 de 8` y
salir 0 (si el cron 05:00 ya corrió):
`docker exec orbit-app-1 python -m app.cli spapi_vigilante --dry-run`
(b) Una ventana pasada donde no existió ninguna corrida SP-API debe
listar 8 ausentes, mandar el aviso REAL por Telegram y salir 1:
`docker exec orbit-app-1 python -m app.cli spapi_vigilante --desde
2026-01-01T04:30:00Z --hasta 2026-01-01T07:30:00Z`
(c) Tras instalar la línea, `crontab -l | grep spapi:vigilante` la
muestra, y sigue ahí después de re-correr el instalador de ORBIT 03.

**ORDEN DE DEPLOY de A.6 — las tres migraciones, en este orden** (patrón de
comando en «Aplicar migraciones», más abajo):

1. `migrations/0035_spapi_listings_inventario.sql`
2. `migrations/0036_ingest_run_platform.sql`
3. `migrations/0037_ingest_run_salud_idx.sql`
4. Recién entonces, reconstruir la app.

`0035` y `0036` van ANTES del rebuild y no son opcionales: si el código sale
primero, las 4 ingestas truenan al abrir el run (`platform` inexistente) y
`/salud` muestra el bloque SP-API vacío (con la guarda A.5, sin tumbar la
pantalla). `0037` depende de `0036` (indexa esa columna) y **no bloquea el
rebuild** —solo crea el índice de `/salud` y el candado del `INSERT`—, pero
se aplica igual antes de exponer `/salud`: sin él, cada carga de la página
recorre `ingest_run` entera por cada fuente y plataforma. Omitir `0037` no
rompe nada, solo degrada; omitir `0035`/`0036` sí rompe.

### Refresco diario contable 08:15 (ORBIT 06 2.2)

La línea `15 8 * * * .../refresh_costos.sh` (que ya existía para costos, a
las 07:30 hasta la review del PR #144)
corre los cuatro pipelines del MISMO snapshot desde la activación de
RESUMEN-ADS-01, en este orden: `costs`, `fx`, `ledger`, `meli-ads` — cada uno a su log
(`costos.log`/`fx.log`/`ledger.log`/`meli_ads.log`) más una línea resumen a
stdout (llega a `costos.log`). Ese orden es el de la CADENA del script, no el
de la activación: antes de instalar o reemplazar `refresh_costos.sh` se hace
la carga inicial manual y la conciliación de la sección de MeLi. Un pipeline caído
NO tumba a los otros (cada uno sella su `ingest_run` ok/false); el exit
final es != 0 si alguno falló. El script versionado vive en
`tools/refresh_costos.sh` (la copia del server es la desplegada).
**Orden de la cadena (corregido por el lead en la review):** 08:15 UTC cae
después de los DOS syncs de accounting — `sync_ads_to_ledger.py` (:30 cada
6 h → 06:30) y `sync_fx_rates.py` (08:00) — y 1 h 25 min antes de los ciclos
09:40/09:41 (los cuatro pipelines tardan segundos). A las 07:30 el snapshot se
tomaba 30 min ANTES del sync de FX: el FX de Orbit quedaba estructuralmente
un día atrasado. Respaldo del crontab previo:
`archive/crontab-gon.20260904-021331.lead-fx-orden`.
Estreno 2026-09-04: costs run 74 ok no-op; fx run 75 ok +3 tasas (máx
2026-09-02); ledger run 76 ok +217 eventos (8,041 → 8,258).

### Profundidad de la tirada diaria de métricas (sello 4.2)

Evidencia de 1.5 (corrida 2026-08-22/23): reporting v3 sirve **95 días**
de métricas (`spCampaigns`) y ~65 de search terms. El rango máximo de
**un** request es **31 días** (`MAX_RANGO_DIAS` en `app/ads/reports.py`,
verificado: un rango mayor revienta).

La atribución de search terms madura 7 días → mínimo operacional
**D-8..D-1**. Las columnas 30d de métricas maduran 30. Una tirada de
solo "ayer" congelaría cada día con ~1 día de maduración (hallazgo
codex 1.4, regla 6).

**Sello: el cron diario pide D-31..D-1** (31 días, el tope de un
request; desde ARREGLOS 03 D-E, D-1 es el último día ya cerrado en MX y en
US según `app/dia_cerrado.py`, y lo que aún no cierra no se guarda). Por qué no 95d: (1) un request no puede pedir más de 31 — partir
en 4 requests alarga la ventana de API **sin** ganar maduración extra en
días que el backfill y las tiradas previas ya cubrieron; (2) 31 días cubre
enteras las columnas 30d y de sobra el mínimo D-8..D-1 de terms; (3) el
costo de re-tirar es solo tiempo de reporte; la bitemporalidad hace el
re-pull dedupe-safe (observación nueva, el motor colapsa a la más
reciente). El lookback de 95d queda como capacidad de **backfill**, no
como cadencia diaria.

El bloque de cron de Orbit vive en `tools/despliegue/crontab-orbit.txt` y lo
instala o revisa `tools/despliegue/cron_orbit.sh instala|revisa` (respalda el
crontab en `archive/` antes de escribir, exige `cron-avisa` en el host y aborta
sin escribir si el número de líneas envueltas bajara). El despliegue corre
`revisa` en el ensayo e `instala` al desplegar; las líneas fuera del bloque no
se tocan. Antes de escribir, `prepara` deja el respaldo y el diario anota
`CRON_ARCHIVO=<ruta>` y `CRON=orbit`; recién entonces `instala` escribe, así
que si la corrida muere entre las dos la reversa tiene con qué restaurar.
`rollback.sh` restaura con `cron_orbit.sh restaura <ruta>` el bloque que había
antes. La tabla de horarios es la del apartado de arriba y sus minutos salen
de `HORARIOS_INGESTA` (`app/ads/diario.py`; la prueba `tests/test_ingesta_cron.py`
fija que coincidan). El uso manual en `goncloud` está en la cabecera del script.

La línea del vigía (`app.cli jev-vigia`) forma parte del bloque canónico. Si un
crontab la tenía fuera, `tools/despliegue/cron_orbit.sh revisa` falla y
`tools/despliegue/cron_orbit.sh instala` elimina la copia externa al escribir el
bloque canónico (`desplegar.sh` lo hace en el siguiente despliegue).

Diff obligatorio contra el respaldo: las líneas de accounting deben
seguir byte-iguales. Solo aparecen las siete líneas del bloque Orbit y sus comentarios.

## Usuarios y DSN

El esquema crea 4 roles de permisos **NOLOGIN** (`app_ingest`, `app_decide`,
`app_read`, `app_admin`). Para conectarse hace falta un usuario LOGIN por
servicio, miembro del rol que le corresponde. Los valores viven SOLO en el
`.env` del server, jamás en el repo:

```dotenv
ORBIT_DSN_INGEST=postgresql://orbit_ingest:<pass>@127.0.0.1:5432/orbit
ORBIT_DSN_DECIDE=postgresql://orbit_decide:<pass>@127.0.0.1:5432/orbit
ORBIT_DSN_READ=postgresql://orbit_read:<pass>@127.0.0.1:5432/orbit
ORBIT_DSN_ADMIN=postgresql://orbit_admin:<pass>@127.0.0.1:5432/orbit
ORBIT_DSN_JEV=postgresql://orbit_jev:<pass>@127.0.0.1:5432/orbit
ORBIT_DSN_TEST=postgresql://orbit_test:<pass>@127.0.0.1:5432/postgres
```

- `orbit_read`: SELECT sí, UPDATE/INSERT no (verificado en vivo).
- `orbit_ingest`: INSERT en tablas de ingesta sí (`ingest_run`, métricas…).
- `orbit_test`: `CREATEDB CREATEROLE NOSUPERUSER` — para correr la suite
  sin alcance destructivo de superusuario (ver "Correr los tests").
- El superusuario del contenedor es `orbit` (solo migraciones y admin).

**Crear los usuarios (comandos exactos, password generada en el server):**

```bash
ssh goncloud 'bash -s' <<'SCRIPT'
set -euo pipefail
ENVF=/mnt/data/appdata/orbit/.env
gen() { head -c 48 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 32; }
docker exec -i orbit-db-1 psql -U orbit -d orbit -tAc "SELECT 1 FROM pg_roles WHERE rolname = 'app_jev'" | grep -q 1 || { echo "ABORTA: falta app_jev (aplica las migraciones primero)"; exit 1; }
sed -i '/^ORBIT_DSN_/d' "$ENVF"   # re-corrida = DSNs nuevos, sin duplicados
for svc in ingest decide read admin jev; do
  P=$(gen)
  docker exec -i orbit-db-1 psql -U orbit -d orbit -v ON_ERROR_STOP=1 -q <<SQL
DO \$\$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'orbit_$svc') THEN
    EXECUTE format('CREATE ROLE orbit_$svc LOGIN PASSWORD %L', '$P');
  ELSE
    EXECUTE format('ALTER ROLE orbit_$svc LOGIN PASSWORD %L', '$P');
  END IF;
END \$\$;
GRANT app_$svc TO orbit_$svc;
SQL
  echo "ORBIT_DSN_${svc^^}=postgresql://orbit_${svc}:${P}@127.0.0.1:5432/orbit" >> "$ENVF"
done
# 4.1: orbit_admin necesita TAMBIEN app_decide — las reversas /reversa/*
# insertan en apply_attempt, cuyo GRANT INSERT (0002) es solo de app_decide.
# Sin esta linea una instalacion reconstruida vetaria pero NO revertiria
# (InsufficientPrivilege). Idempotente (GRANT es no-op si ya la tiene).
docker exec -i orbit-db-1 psql -U orbit -d orbit -v ON_ERROR_STOP=1 -q \
  -c 'GRANT app_decide TO orbit_admin'
# JEV ADS 01 (R2): el CLI del asesor (tools/jev_ads.py) usa ORBIT_DSN_ADMIN y
# escribe jev_revision/jev_par_evento, cuyo INSERT (0049) es solo de app_jev.
# Requiere 0049 aplicada. Idempotente.
docker exec -i orbit-db-1 psql -U orbit -d orbit -v ON_ERROR_STOP=1 -q \
  -c 'GRANT app_jev TO orbit_admin'
# rol de test: CREATEDB/CREATEROLE, SIN superusuario
PT=$(gen)
docker exec -i orbit-db-1 psql -U orbit -d postgres -v ON_ERROR_STOP=1 -q <<SQL
DO \$\$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'orbit_test') THEN
    CREATE ROLE orbit_test LOGIN CREATEDB CREATEROLE NOSUPERUSER;
  END IF;
END \$\$;
DO \$\$ BEGIN EXECUTE format('ALTER ROLE orbit_test PASSWORD %L', '$PT'); END \$\$;
SQL
# La suite crea roles LOGIN temporales con membresia app_admin (tests de
# veto/escritura): necesita ADMIN OPTION. Sin esta linea una instalacion
# reconstruida NO puede correr la suite en vivo (CodeRabbit PR #36).
docker exec -i orbit-db-1 psql -U orbit -d postgres -v ON_ERROR_STOP=1 -q \
  -c 'GRANT app_read, app_ingest, app_decide, app_admin TO orbit_test WITH ADMIN OPTION'
echo "ORBIT_DSN_TEST=postgresql://orbit_test:${PT}@127.0.0.1:5432/postgres" >> "$ENVF"
chmod 600 "$ENVF"
SCRIPT
```

**Crear solo `orbit_jev` (JEV ADS 02 S.3, sin rotar las otras contraseñas):**
el script completo de arriba borra todas las líneas `ORBIT_DSN_*` y rota
las contraseñas. Para agregar el login del job `jev-senales` a una
instalación viva, este bloque aparte borra solo su línea, crea o altera
el rol, le da `app_jev` y agrega la línea nueva. Lo corre el
`desplegar.sh` de S.3; nadie lo corre a mano. Requiere 0049 aplicada.

```bash
ssh goncloud 'bash -s' <<'SCRIPT'
set -euo pipefail
ENVF=/mnt/data/appdata/orbit/.env
gen() { head -c 48 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 32; }
sed -i '/^ORBIT_DSN_JEV=/d' "$ENVF"   # re-corrida = DSN nuevo, sin duplicados
P=$(gen)
docker exec -i orbit-db-1 psql -U orbit -d orbit -v ON_ERROR_STOP=1 -q <<SQL
DO \$\$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'orbit_jev') THEN
    EXECUTE format('CREATE ROLE orbit_jev LOGIN PASSWORD %L', '$P');
  ELSE
    EXECUTE format('ALTER ROLE orbit_jev LOGIN PASSWORD %L', '$P');
  END IF;
END \$\$;
GRANT app_jev TO orbit_jev;
SQL
echo "ORBIT_DSN_JEV=postgresql://orbit_jev:${P}@127.0.0.1:5432/orbit" >> "$ENVF"
chmod 600 "$ENVF"
SCRIPT
```

> **Estado actual del cluster (resuelto en 4.1, 2026-08-27):** para que la
> suite local cree roles LOGIN temporales con membresía `app_admin` (tests
> del endpoint de veto), `orbit_test` recibió además `GRANT app_read,
> app_ingest, app_decide, app_admin TO orbit_test WITH ADMIN OPTION`. Es
> membresía de CLUSTER: quien tenga el DSN de test puede `SET ROLE` a
> escritura en la base prod. **Decisión 4.1: se QUEDA mientras la suite
> pueda correr contra el cluster vivo por túnel** (sin ella los tests de
> veto/escritura no pueden crear sus roles). Mitigación vigente: bind
> loopback + túnel + password root-only + el DSN de test jamás sale del
> `.env` del server. La revocación queda atada a mover la base de test
> fuera del cluster de prod:
>
> ```sql
> REVOKE app_read, app_ingest, app_decide, app_admin FROM orbit_test;
> ```
>
> **HITO DE REVOCACIÓN (ORBIT 05 preflight 1.7, 2026-08-29)**: se cierra el
> "sin fecha" — así es como una excepción temporal se vuelve permanente. La
> revocación NO va por calendario (una fecha inventada solo se pospone) sino
> por hito verificable, el primero que ocurra:
>
> 1. **La suite deja de necesitar el cluster de prod**: cuando exista un
>    Postgres 16 de test aparte (contenedor propio en goncloud o local)
>    donde corran `test_migracion_rechaza_en_vivo` y los tests de
>    veto/escritura que hoy crean roles LOGIN temporales. Es la condición
>    real: revocar antes deja la suite sin poder correr en vivo.
> 2. **Cualquier acceso de terceros al DSN de test** (otra persona, otra
>    máquina, un CI que use el túnel): ahí la mitigación vigente deja de
>    sostenerse y se revoca ESE MISMO DÍA, aunque la suite pierda cobertura
>    en vivo.
>
> Tarea abierta en el tracker: **"ORBIT — DB de test fuera del cluster de
> prod (revocar ADMIN OPTION de orbit_test)"**. Hasta que el hito ocurra
> esto es **deuda declarada, no olvido**: quien tenga el DSN de test puede
> `SET ROLE` a escritura sobre la base viva. Se revisa en cada cierre de
> fase.

## Rotación del token de escritura (ORBIT 04, sellado 18)

El token estático de los endpoints de escritura (veto + reversas) vive en
`secrets/api_write_token` y se rota con la ceremonia de APPLY.md §11b:

```bash
ssh goncloud   # la sesion entra como ROOT: escribir en secrets/ (dir 700,
               # dueno 10001) y el chown lo exigen (CodeRabbit PR #36)
cd /mnt/data/appdata/orbit
# 1. Generar el token NUEVO en el server (nunca en el repo ni en out/)
NEW=$(head -c 48 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 32)
# 2. Escribirlo en secrets/ con 0600 y el uid del contenedor (dir 700,
#    dueno 10001 desde 4.1; mount :ro)
printf '%s' "$NEW" > secrets/api_write_token
chmod 600 secrets/api_write_token
chown 10001:10001 secrets/api_write_token
# 3. Reiniciar la app (relee el archivo y lo registra con register_secret)
docker compose up -d --no-deps --force-recreate app
# 4. Verificar contra el endpoint de veto con un queue_id INEXISTENTE
#    (999999999): la verificacion NO debe mutar nada real. Un queue_id
#    real en pending_veto/released VETARIA una fila de produccion 30 dias.
#    sin token -> 401; con el NUEVO -> 404 (fila inexistente = token
#    valido); con el VIEJO -> 401.
curl -s -o /dev/null -w '%{http_code}\n' -X POST \
  http://127.0.0.1:8010/api/ads-optimizer/veto \
  -H 'Content-Type: application/json' -d '{"queue_id":999999999,"actor":"rotacion"}'
curl -s -o /dev/null -w '%{http_code}\n' -X POST \
  http://127.0.0.1:8010/api/ads-optimizer/veto \
  -H 'Content-Type: application/json' -H "x-orbit-token: $NEW" \
  -d '{"queue_id":999999999,"actor":"rotacion"}'
unset NEW   # el token no vive en el shell ni en el historial
```

- El endpoint sigue `compare_digest` y **solo header** (`x-orbit-token`): una
  rotación jamás habilita query string (con test).
- **Fail-closed**: si falta el archivo, está vacío o es ilegible, TODA la
  superficie de escritura responde 503 — jamás fail-open.

## Aplicar migraciones

**Cadena completa y EN ORDEN** (CodeRabbit PR #46: la sección saltaba de
`0001` a `0003` — sin `0002` la base queda sin las tablas/GRANTs del apply y
`0003` se aplicaría sobre una instalación incompleta):

```bash
ssh goncloud 'docker exec -i orbit-db-1 psql -U orbit -d orbit \
  -v ON_ERROR_STOP=1 -1' < migrations/0001_initial.sql
ssh goncloud 'docker exec -i orbit-db-1 psql -U orbit -d orbit \
  -v ON_ERROR_STOP=1 -1' < migrations/0002_apply.sql
# 0003: ver abajo — exige chequeo previo y backup del schema
# 0004: ver abajo — ADD VALUE 'product_ad'; la aplica el lead
```

- `-1` = transacción única: si algo falla a medias, se revierte entera.
- **`0001` NO es re-runnable** (los `CREATE TYPE`/`CREATE TABLE` revientan a
  la segunda): solo se aplica una vez por base nueva. Las futuras deben ser
  idempotentes o gestionarse con una tabla de versiones.
- Post-aplicación (verificación de la 0001): 19 tablas en `public`, roles
  `app_*` en `pg_roles`, `prohibir_mutacion` en `pg_proc`.

Migración `0003` (ORBIT 05 preflight 1.2) — **APLICADA en goncloud el
2026-08-29 04:10 UTC por el lead con GO del dueño** (evidencia
`out/orbit-05-preflight-1-2-lead-20260829.md`). Secuencia obligatoria:

**(a) Chequeo PREVIO** (CodeRabbit PR #46: un goal MXN creado ANTES de 0003
pudo nacer con el techo USD y esos valores NO son None, así que ningún
guard de código los corrige) — debe dar **cero filas**:

```sql
-- OR, no AND (Greptile PR #47): un goal MXN pudo quedar con UN SOLO bound
-- heredado — `goals set` mueve piso y techo por separado y 0003 conserva los
-- valores existentes; con AND esa fila se escapaba del chequeo.
SELECT id, bid_currency, bid_floor, bid_ceiling FROM ads_optimizer_goal
 WHERE bid_currency = 'MXN' AND (bid_floor = 0.10 OR bid_ceiling = 2.50);
```

Si devuelve alguna: corregirla ANTES de migrar con
`python -m app.cli goals set <id> --floor 1.00 --ceiling 45.00` (queda
auditado por `updated_at`; 0003 NO toca datos por diseño). Verificado
2026-08-29: cero filas (goal 4 ya en 1.00/45.00 MXN).

**(b) Backup del schema de la tabla** (además del backup diario), con
**staging + verificación** (Greptile PR #47: escribir directo al nombre
final deja un archivo vacío o a medias con pinta de evidencia de rollback si
`pg_dump` se interrumpe; mismo patrón que `backup.sh`):

```bash
ssh goncloud 'set -e; D=/mnt/data/appdata/orbit/backups; \
  STAMP=$(date -u +%Y%m%d-%H%M%S); TMP="$D/.pre0003_$STAMP.sql.tmp"; \
  docker exec orbit-db-1 pg_dump -U orbit -d orbit --schema-only \
    -t ads_optimizer_goal > "$TMP"; \
  [ -s "$TMP" ] && grep -q "CREATE TABLE public.ads_optimizer_goal" "$TMP" \
    && grep -q "bid_floor" "$TMP" \
    && tail -5 "$TMP" | grep -q "PostgreSQL database dump complete" \
    || { echo "DUMP INVALIDO"; rm -f "$TMP"; exit 1; }; \
  chmod 600 "$TMP"; mv "$TMP" "$D/pre0003_ads_optimizer_goal_$STAMP.sql"; \
  ls -l "$D/pre0003_ads_optimizer_goal_$STAMP.sql"'
```

El archivo final solo aparece si el dump trae el `CREATE TABLE` de la tabla,
sus columnas **y el marcador de cierre que `pg_dump` escribe al terminar**
(`-- PostgreSQL database dump complete` en las últimas líneas): un dump
interrumpido DESPUÉS del `CREATE TABLE` no lo tiene (Greptile PR #47). Si
falta cualquiera de los tres, se borra el temporal y el runbook se detiene
ahí. El backup real del 2026-08-29 04:10 se verificó a mano: 6,407 B, con el
`CREATE TABLE` completo y el marcador de cierre presente.

**(c) Aplicar**, mismo patrón de comando:

```bash
ssh goncloud 'docker exec -i orbit-db-1 psql -U orbit -d orbit \
  -v ON_ERROR_STOP=1 -1' < migrations/0003_goal_bounds_explicit.sql
```

- **`0003`** quita el `DEFAULT 0.10/2.50` de `bid_floor`/`bid_ceiling` en
  `ads_optimizer_goal` (sellado 2 del plan ORBIT 05 preflight; spot-check
  4.4: el default único estaba pensado en USD y el goal MXN nació con el
  techo que aplastaba bids vivos). **NOT NULL se queda**: un INSERT de goal
  que omita piso/techo REVIENTA — los defaults viven solo en
  `DEFAULTS_POR_MONEDA` (app/optimizer/goals.py). NO toca datos ni GRANTs.
- **La aplica el LEAD**, con **backup previo del schema (runbook 4.1,
  sección "Backups")**. Verificación post-aplicación — ambas filas deben
  traer `column_default` NULL:

```sql
SELECT column_name, column_default FROM information_schema.columns
 WHERE table_name = 'ads_optimizer_goal'
   AND column_name IN ('bid_floor', 'bid_ceiling');
```

Migración `0004` (ORBIT 06 0.4) — **NO aplicada todavía en goncloud**. Solo
hace `ALTER TYPE ad_entity_kind ADD VALUE 'product_ad'`. No toca datos ni
GRANTs. **No es re-runnable.** El valor nuevo no se puede usar en la misma
transacción que lo agrega: aplicar, commitear, y recién después correr
`ingest structure` (pasos separados). La aplica el **lead**, con backup
previo del schema (runbook 4.1). Verificación post-aplicación:

```sql
SELECT enumlabel FROM pg_enum e
  JOIN pg_type t ON t.oid = e.enumtypid
 WHERE t.typname = 'ad_entity_kind'
 ORDER BY e.enumsortorder;
```

Debe listar `product_ad` al final. Comando:

```bash
ssh goncloud 'docker exec -i orbit-db-1 psql -U orbit -d orbit \
  -v ON_ERROR_STOP=1 -1' < migrations/0004_ad_entity_kind_product_ad.sql
```

Migración `0005` (ORBIT 06 0.7 — hallazgo de qwen en la review 3.3, doble
conteo confirmado en vivo el 2026-08-31) — **NO aplicada todavía en
goncloud**. `CREATE OR REPLACE VIEW v_tacos`: filtra el CTE `gasto` a
`e.kind IN ('keyword', 'product_target')`, el mismo grano del motor de
decisión y del candado de cobertura. Sin el filtro, `ads_metric_observation`
guarda el mismo costo en la fila `kind='campaign'` Y en sus hijas
keyword/product_target, y `v_tacos` lo sumaba dos veces (gasto_ads inflado
~2x, tacos_pct inflado ~2x). **Re-runnable** (`CREATE OR REPLACE`); la lista
de columnas de `v_tacos` no cambia. La aplica el **lead**. Comando:

```bash
ssh goncloud 'docker exec -i orbit-db-1 psql -U orbit -d orbit \
  -v ON_ERROR_STOP=1 -1' < migrations/0005_v_tacos_grano_unico.sql
```

Verificación post-aplicación (reviewer 2026-08-31: "cae a la mitad" no
distingue el filtro correcto de uno sobre-agresivo — tirar también los
targets también "baja"). Se verifica el GRANO desglosando el costo maduro
por kind, y de paso se publica el residuo campaign − (keyword+target):

```sql
-- (a) desglose por kind Y MES (sin el mes, el total jamas cuadra contra la
--     fila mensual de la vista):
SELECT e.platform, date_trunc('month', m.metric_date)::date AS mes, e.kind,
       round(sum(m.cost), 2) AS gasto
  FROM v_metric_mature m JOIN ad_entity e ON e.id = m.ad_entity_id
 WHERE m.cost IS NOT NULL
 GROUP BY 1, 2, 3 ORDER BY 1, 2 DESC, 3;

-- (b) la vista, tras el filtro:
SELECT platform, mes, gasto_ads, tacos_pct FROM v_tacos ORDER BY platform, mes DESC LIMIT 6;
```

Cómo cuadrar (reviewer r2): en `amazon_mx` (costo sellado en MXN),
`gasto_ads` del mes = suma keyword+product_target de (a) **1:1**. En
`amazon_us` el costo está sellado en USD y `gasto_ads` sale convertido a
MXN: NO cuadra en absoluto — se compara la RELACIÓN (campaign vs
keyword+target debe ser ~1:1 en (a), y `gasto_ads` ≈ suma×tasa). La brecha
campaign − (keyword+target) de (a) es el residuo declarado en la 0005. El
`tacos_pct` publicado cambia de un día para otro (~mitad) — avisar al dueño
ANTES de aplicar, no después.

Migración `0011` (ORBIT 06 · palanca de mapeo, 2026-09-02) — **corrección de
DATOS, la primera del repo**: siembra el costo histórico de
`NH-GAM-NEG-PESETA-PLA` (325.00 MXN desde 2026-02-20) y
`NH-NOG-VEN-PESETA-DOR` (458.00 MXN [2026-02-20, 2026-08-18), la vigente
459.29 no se toca). Sin esa historia, los dos SKU sólo tenían costo desde el
2026-08-18 y dejaban a los **seis grupos Arras MX** en `catalogo_parcial`
(3,325.79 MXN/90d sin medir). Importes sellados por el dueño el 2026-09-02,
derivados de los hermanos de familia con historia (`NH-GAM-NEG-MAX-PLA`,
`NH-NOG-VEN-CEN-DOR`).

**Lleva una excepción declarada.** El SKU de plata tiene el MISMO costo antes
y después, y `colapsar()` fusiona tramos contiguos de igual costo: si se
dejaran dos vigencias abutidas, cada `ingest costs` futuro rechazaría el SKU
completo («origen reabre vigencia ya publicada») y ese producto dejaría de
recibir actualizaciones para siempre. El estado correcto es UNA vigencia
desde 2026-02-20, y llegar ahí exige BORRAR la fila publicada — lo que el
trigger append-only prohíbe. 0011 lo apaga y lo re-enciende **dentro de la
misma transacción** (un fallo entre ambos hace ROLLBACK y deja la tabla
protegida). Es el único `DELETE` de `sku_cost` del repo y **no sienta
precedente**: corregir un costo sigue siendo insertar una fila nueva.

**NO es re-runnable** (guardas fail-closed: la segunda corrida aborta en vez
de duplicar historia; también aborta si el estado de partida no es el
medido). Las filas nuevas cuelgan de un `ingest_run` con
`source = 'manual_costo_historico_0011'`. Candados en
`tests/test_costo_historico_0011.py` (7 estáticos + 5 vivos; los estáticos
tumban las tres mutaciones probadas: quitar el `ENABLE TRIGGER`, cambiar el
importe histórico, soltar el `WHERE` del `DELETE`).

**La reversa existe y se prueba** (`migrations/0011_reversa_costo_historico_peseta.sql`):
la regla del repo es que ninguna acción irreversible se ejecuta sin su vuelta
atrás YA implementada — la misma que obligó a tener la reversa del archivado de
anuncios de ORBIT 06, ya retirado, antes de archivar (hallazgo de CodeRabbit,
PR #116). La reversa borra por
**procedencia** (el `ingest_run` de 0011, no por importe), repone la vigencia
de plata que 0011 borró, y deja el estado exacto previo: probado en vivo con un
test de ida y vuelta que compara columna por columna, y con otro que confirma
que tras revertir **0011 se puede volver a aplicar** (ese es el caso de uso:
un importe mal, se revierte, se corrige con el dueño, se re-aplica). Único
detalle declarado: la fila repuesta es una fila NUEVA, así que trae `id` y
`ingest_run_id` nuevos — el importe, la moneda, `includes_tax` y las fechas
(que es lo que leen la vista y el motor) vuelven idénticos, pero esas dos
columnas de identidad no. Nada en el esquema referencia `sku_cost.id` (no hay
FK hacia él), así que el cambio no arrastra nada; aun así el paso 0 de abajo
captura el estado previo COMPLETO —`id` incluido— porque es su único registro.

```bash
# 0) EVIDENCIA del estado previo. Incluye `id` e `ingest_run_id`: la reversa NO
#    los repone (ver más abajo), así que esta captura es su único registro.
#    OJO con el quoting: '' NO escapa una comilla dentro de comillas simples de
#    bash — la termina. Los SKU van en $'...' (comilla simple escapable) o, como
#    aquí, la SQL entera se pasa por stdin y no hay anidamiento que romper.
ssh goncloud 'docker exec -i orbit-db-1 psql -U orbit -d orbit' <<'SQL'
SELECT p.odoo_sku, c.id, c.cost_amount, c.cost_currency, c.includes_tax,
       c.valid_from, c.valid_to, c.ingest_run_id
  FROM sku_cost c JOIN product p ON p.id = c.product_id
 WHERE p.odoo_sku IN ('NH-GAM-NEG-PESETA-PLA', 'NH-NOG-VEN-PESETA-DOR')
 ORDER BY 1, 6;
SQL
# 1) backup del esquema + datos de sku_cost ANTES (runbook 4.1)
ssh goncloud 'docker exec orbit-db-1 pg_dump -U orbit -d orbit \
  -t sku_cost --data-only -Fc > /mnt/data/appdata/orbit/backups/sku_cost-pre-0011.dump'
# 2) aplicar (transacción única; -1 sobra porque el SQL trae BEGIN/COMMIT)
ssh goncloud 'docker exec -i orbit-db-1 psql -U orbit -d orbit \
  -v ON_ERROR_STOP=1' < migrations/0011_costo_historico_peseta.sql
```

Verificación post-aplicación (la migración ya se auto-verifica y revienta si
algo no cuadra; esto es la lectura independiente):

```sql
-- (a) las vigencias finales, con su procedencia
SELECT p.odoo_sku, c.cost_amount, c.valid_from, c.valid_to, r.source
  FROM sku_cost c JOIN product p ON p.id = c.product_id
  LEFT JOIN ingest_run r ON r.id = c.ingest_run_id
 WHERE p.odoo_sku IN ('NH-GAM-NEG-PESETA-PLA','NH-NOG-VEN-PESETA-DOR')
 ORDER BY 1, 3;
-- (b) el append-only quedó ARMADO (esto es lo que no puede fallar)
SELECT tgname, tgenabled FROM pg_trigger
 WHERE tgrelid = 'sku_cost'::regclass AND NOT tgisinternal;
```

Si hay que dar marcha atrás (importe equivocado detectado tras aplicar):

```bash
ssh goncloud 'docker exec -i orbit-db-1 psql -U orbit -d orbit   -v ON_ERROR_STOP=1' < migrations/0011_reversa_costo_historico_peseta.sql
```

La reversa se auto-verifica y aborta sin escribir si el estado no es el que
dejó 0011 (o si 0011 nunca se aplicó). Los dos `ingest_run` —el de 0011 y el
de la reversa— se conservan: que se aplicó y se revirtió es historia real. Si
se revierte, hay que deshacer también el cambio espejo en contabilidad (abajo),
o el próximo `ingest costs` volverá a divergir.

**Contabilidad, en el mismo cambio.** Sin esto el siguiente `ingest costs`
rechaza los dos SKU por divergencia con el origen y deja de seguirlos. Lo hace
`tools/contabilidad_costo_historico_0011.py`, que corre en el **host** (la
SQLite vive en `/mnt/data/appdata/accounting/data/accounting.db`, fuera de todo
contenedor): al de plata le corre `valid_from` a `2026-02-20` (queda UNA fila
abierta, que es lo que produce el colapso) y al de oro le agrega la fila cerrada
458.00 `[2026-02-20, 2026-08-18)`. Respalda `sku_costs` antes de tocarla,
escribe en UNA transacción, valida el estado de partida y aborta sin escribir si
no es el esperado.

```bash
# ENSAYO (no escribe, no deja respaldo): muestra el plan exacto
ssh goncloud 'python3 -' < tools/contabilidad_costo_historico_0011.py --dry-run
# De verdad
ssh goncloud 'cat > /tmp/cch_0011.py' < tools/contabilidad_costo_historico_0011.py
ssh goncloud 'python3 /tmp/cch_0011.py'          # imprime el respaldo y 2708 -> 2709
# Reversa (espejo de 0011_reversa_*.sql): --revertir, con --dry-run primero
ssh goncloud 'python3 /tmp/cch_0011.py --revertir --dry-run'
ssh goncloud 'python3 /tmp/cch_0011.py --revertir'
```

La reversa de contabilidad borra la fila histórica por su **`source`**
(`orbit_0011_costo_historico`), nunca por su importe — mismo criterio que la
reversa de Orbit.

El sync horario de Odoo (`sync_cogs_odoo.py`) sólo mira
`WHERE sku=? AND valid_to IS NULL`: no ve la fila cerrada y no toca la abierta
si el costo no cambió.

**Verificación que cierra el ciclo** (es la prueba de que ambas fuentes cuentan
la misma historia): tras aplicar 0011 **y** el espejo, `ingest costs` debe salir
sin escrituras de costo — `rows_written=0`, `rows_skipped=0`, `insertadas=0`,
`cerradas=0`. Un `rows_skipped` mayor que cero con el motivo «vigencia publicada
desaparecio del origen» o «origen reabre vigencia ya publicada» significa que
sólo se aplicó una de las dos mitades.

Precisión sobre esos cuatro contadores (hallazgo de CodeRabbit, PR #118): sólo
cubren `sku_cost`. `sync_costos` puede además actualizar el NOMBRE de un
producto (`_SQL_UPSERT_PRODUCTO`) y seguir mostrando los cuatro en cero, así que
esto **no** es un no-op del pipeline entero — es exactamente lo que hace falta
aquí, que ninguna vigencia se escriba ni se rechace. Para un no-op completo hay
que mirar también `productos: nuevos=0 actualizados=0` en la misma salida.

### Migracion 0019: fabrica v2 por publicacion (ORBIT 19 A)

`0019_fabrica_grupo_publicacion_v2.sql` se aplica una sola vez, despues de
`0018_fabrica_campanas.sql`. Es expansiva: conserva lotes y grupos v1; solo
habilita snapshots por `listing_id` y objetivos manuales con margen real
`NULL`. No recrear ni borrar tablas para revertirla.

Preflight de produccion, antes de tocar el esquema. Debe existir el esquema
F1, `target_origen` debe ser falso y los tres conteos deben ser cero. Si
alguna condicion difiere, detener el despliegue y conciliar el estado antes
de aplicar una DDL no reejecutable.

```bash
ssh goncloud 'docker exec orbit-db-1 psql -U orbit -d orbit -P pager=off -F "|" -At -c "
SELECT to_regclass('"'"'public.campana_grupo'"'"'),
       EXISTS (SELECT 1 FROM information_schema.columns
                WHERE table_schema='"'"'public'"'"' AND table_name='"'"'campana_grupo'"'"'
                  AND column_name='"'"'target_origen'"'"'),
       (SELECT count(*) FROM fabrica_lote),
       (SELECT count(*) FROM campana_grupo),
       (SELECT count(*) FROM campana_grupo_producto);"'
```

Crear backup de schema con staging y validacion. Aunque los grupos estan
vacios en el preflight de ORBIT 19, se conserva su contrato previo y el
archivo final solo aparece despues de validar el dump completo.

```bash
ssh goncloud 'set -eu; D=/mnt/data/appdata/orbit/backups; \
  STAMP=$(date -u +%Y%m%d-%H%M%S); TMP="$D/.pre0019_$STAMP.sql.tmp"; \
  OUT="$D/pre0019_fabrica_grupo_$STAMP.sql"; \
  docker exec orbit-db-1 pg_dump -U orbit -d orbit --schema-only \
    -t public.campana_grupo -t public.campana_grupo_producto > "$TMP"; \
  [ -s "$TMP" ] \
    && grep -q "CREATE TABLE public.campana_grupo" "$TMP" \
    && grep -q "CREATE TABLE public.campana_grupo_producto" "$TMP" \
    && tail -5 "$TMP" | grep -q "PostgreSQL database dump complete" \
    || { echo "DUMP INVALIDO"; rm -f "$TMP"; exit 1; }; \
  chmod 600 "$TMP"; mv "$TMP" "$OUT"; ls -l "$OUT"'
```

Aplicar la DDL en transaccion unica y comprobar columnas, constraints y filas:

```bash
ssh goncloud 'docker exec -i orbit-db-1 psql -U orbit -d orbit \
  -v ON_ERROR_STOP=1 -1' < migrations/0019_fabrica_grupo_publicacion_v2.sql

ssh goncloud 'docker exec orbit-db-1 psql -U orbit -d orbit -P pager=off -c "
SELECT column_name, is_nullable, column_default
  FROM information_schema.columns
 WHERE table_schema='"'"'public'"'"' AND table_name IN ('"'"'campana_grupo'"'"','"'"'campana_grupo_producto'"'"')
   AND column_name IN ('"'"'target_origen'"'"','"'"'target_derivado_pct'"'"','"'"'fraccion'"'"','"'"'margen_neto_pct'"'"')
 ORDER BY table_name, column_name;
SELECT conname FROM pg_constraint
 WHERE conrelid IN ('"'"'public.campana_grupo'"'"'::regclass,
                    '"'"'public.campana_grupo_producto'"'"'::regclass)
   AND conname IN ('"'"'campana_grupo_objetivo_v2'"'"','"'"'campana_grupo_producto_seller_sku_unico'"'"')
 ORDER BY conname;
SELECT (SELECT count(*) FROM fabrica_lote) AS lotes,
       (SELECT count(*) FROM campana_grupo) AS grupos,
       (SELECT count(*) FROM campana_grupo_producto) AS publicaciones;"'
```

Desplegar la aplicacion solo desde `origin/master` ya integrado, sin tocar
`bridge`, `accounting` ni `orbit-db-1`:

```bash
git archive --format=tar origin/master app Dockerfile .dockerignore \
  pyproject.toml uv.lock tools/fabrica_campanas.py \
  | ssh goncloud 'cd /mnt/data/appdata/orbit && tar -xf -'
ssh goncloud 'cd /mnt/data/appdata/orbit && docker compose up -d --no-deps --build app'
ssh goncloud 'curl -fsS http://127.0.0.1:8010/health'
```

Desde ARREGLOS 04 la fábrica solo crea planes v2; la clave `fabrica.creacion` ya no se lee.

### Migracion 0038: fase `hermanas_negadas` + trigger bid-solo (FABRICA 02 A.2)

`0038_fabrica_hermanas_biblioteca.sql` se aplica una sola vez, despues de
`0018_fabrica_campanas.sql`. **Aplicada en producción el 2026-09-15** (D.1,
`docs/evidencia/fabrica-02/D.1/evidencia.md`); el código quedó en `7384152`
tras un segundo rebuild el mismo día (el primero, `359f1f8`, era anterior al
PR #283). **No es puramente expansiva**: recrea el índice
parcial `harvest_job_en_vuelo` (gana la fase `hermanas_negadas`) y suelta el
CHECK `goal_harvest_completo` (entra el trigger bid-solo + simétrico de
grupo) — ambos dentro de la transacción. No recrear ni borrar tablas para
revertirla.

Backup del schema antes (patrón de la 0003: staging + verificación, el
archivo final solo aparece con el `CREATE TABLE` y el marcador de cierre):

```bash
ssh goncloud 'set -eu; D=/mnt/data/appdata/orbit/backups; \
  STAMP=$(date -u +%Y%m%d-%H%M%S); TMP="$D/.pre0038_$STAMP.sql.tmp"; \
  OUT="$D/pre0038_harvest_biblio_$STAMP.sql"; \
  docker exec orbit-db-1 pg_dump -U orbit -d orbit --schema-only \
    -t public.harvest_job -t public.apply_attempt -t public.ads_optimizer_goal \
    -t public.campana_grupo_rol -t public.keyword_biblioteca \
    -t public.negative_biblioteca > "$TMP"; \
  [ -s "$TMP" ] \
    && grep -q "CREATE TABLE public.harvest_job" "$TMP" \
    && tail -5 "$TMP" | grep -q "PostgreSQL database dump complete" \
    || { echo "DUMP INVALIDO"; rm -f "$TMP"; exit 1; }; \
  chmod 600 "$TMP"; mv "$TMP" "$OUT"; ls -l "$OUT"'
```

Aplicar la DDL en transacción única y comprobar lo que se suelta y lo que
entra:

```bash
ssh goncloud 'docker exec -i orbit-db-1 psql -U orbit -d orbit \
  -v ON_ERROR_STOP=1 -1' < migrations/0038_fabrica_hermanas_biblioteca.sql

ssh goncloud 'docker exec orbit-db-1 psql -U orbit -d orbit -P pager=off -c "
SELECT conname FROM pg_constraint
 WHERE conrelid IN ('"'"'public.harvest_job'"'"'::regclass,
                    '"'"'public.apply_attempt'"'"'::regclass,
                    '"'"'public.ads_optimizer_goal'"'"'::regclass)
   AND conname IN ('"'"'harvest_job_fase_check'"'"','"'"'attempt_tipo_valido'"'"','"'"'goal_harvest_completo'"'"');
SELECT pg_get_expr(indpred, indrelid) FROM pg_index
 WHERE indexrelid = '"'"'public.harvest_job_en_vuelo'"'"'::regclass;
SELECT tgrelid::regclass, tgname FROM pg_trigger
 WHERE tgrelid IN ('"'"'public.ads_optimizer_goal'"'"'::regclass,
                   '"'"'public.campana_grupo_rol'"'"'::regclass)
   AND tgname IN ('"'"'ads_optimizer_goal_harvest_coherente'"'"',
                  '"'"'campana_grupo_rol_destino_protegido'"'"')
   AND tgenabled <> '"'"'D'"'"' AND NOT tgisinternal
 ORDER BY 1, 2;"'
```

Lo que se suelta: el CHECK `goal_harvest_completo` (la consulta de
`pg_constraint` debe traer EXACTAMENTE dos filas — `harvest_job_fase_check`
y `attempt_tipo_valido` — y ninguna de `goal_harvest_completo`; el trigger
nuevo admite sus dos estados viejos más el bid-solo). Lo que entra:
`hermanas_negadas` en el CHECK de fase y en el predicado del índice,
`hermana` en `attempt_tipo_valido`, y las dos parejas exactas
`(ads_optimizer_goal, ads_optimizer_goal_harvest_coherente)` y
`(campana_grupo_rol, campana_grupo_rol_destino_protegido)` habilitadas
(`tgenabled <> 'D'`). La tabla `apply_attempt` tiene ~30 filas: el escaneo
del ADD CONSTRAINT es instantáneo; si creció mucho, aplicar en ventana
controlada. Precondición de datos (D.1 la verifica al desplegar): ningún goal
puede estar en parcial distinto de los tres estados — 0001 lo impedía por
CHECK, así que en una base sana no hay nada que conciliar.

### Migración 0039: motor de precios (REPRICING 01 A.0)

`0039_precio.sql` crea las cinco tablas del motor (`precio_goal`,
`precio_decision`, `precio_cotizacion`, `precio_envio_muestra`,
`precio_cambio`), amplía `apply_cap_de_config` con los tres motores
`precio:*` y trae su bloque DO candado bajo `SET ROLE` (no deja filas).
**Aplicada en producción el 2026-09-19 a las 15:06 UTC** por la fila D.0 del
plan (`plans/repricing-01.md`), con `docs/evidencia/repricing-01/D.0/correr.sh`
(`D0-VERDE`; backup `pre0039_precio_20260919-150636.sql`; salidas en
`docs/evidencia/repricing-01/D.0/salidas/20260919-150630/`). Esta sección es
el procedimiento con que se aplicó; D.1 la verifica, no la repite.

**No es puramente expansiva**: declara `UNIQUE (id, platform)` en `listing`
(lo único que toca de una tabla existente — la FK compuesta de `precio_goal`
lo exige) y reemplaza `apply_cap_de_config` por `CREATE OR REPLACE` (los ocho
mapeos de Ads idénticos + los tres de precio). Revertirla es restaurar el
dump (las tablas son append-only: no se borran filas para revertir).

Backup del schema antes: `--schema-only` COMPLETO (patrón de la 0003:
staging + verificación, el archivo final solo aparece con el marcador de
cierre). A propósito sin `-t`: un `pg_dump -t` solo saca tablas y **no
respalda `apply_cap_de_config`**, que esta migración reemplaza — «revertir es
restaurar el dump» no revertiría la función. `pg_dump` la escribe como
`CREATE FUNCTION` (nunca `CREATE OR REPLACE`): el `grep` busca esa forma, y
`tests/test_precio_d0.py` lo prueba contra un `pg_dump` real:

```bash
ssh goncloud 'set -eu; D=/mnt/data/appdata/orbit/backups; \
  STAMP=$(date -u +%Y%m%d-%H%M%S); TMP="$D/.pre0039_$STAMP.sql.tmp"; \
  OUT="$D/pre0039_precio_$STAMP.sql"; \
  docker exec orbit-db-1 pg_dump -U orbit -d orbit --schema-only > "$TMP"; \
  [ -s "$TMP" ] \
    && grep -q "CREATE TABLE public.listing" "$TMP" \
    && grep -q "CREATE FUNCTION public.apply_cap_de_config" "$TMP" \
    && tail -5 "$TMP" | grep -q "PostgreSQL database dump complete" \
    || { echo "DUMP INVALIDO"; rm -f "$TMP"; exit 1; }; \
  chmod 600 "$TMP"; mv "$TMP" "$OUT"; ls -l "$OUT"'
```

Aplicar la DDL en transacción única y comprobar lo que entra **como lector**
(patrón `PSQL`/`PSQL_READ` de D.1: la verificación corre con el DSN de solo
lectura, no como superusuario):

```bash
PSQL='docker exec -i orbit-db-1 psql -U orbit -d orbit -X -P pager=off'
PSQL_READ='sh -c '"'"'DSN=$(docker exec orbit-app-1 printenv ORBIT_DSN_READ); docker exec -i orbit-db-1 psql "$DSN" -X -P pager=off'"'"''

ssh goncloud "$PSQL -v ON_ERROR_STOP=1 -1" < migrations/0039_precio.sql

ssh goncloud "$PSQL_READ \
  -c \"SELECT tablename FROM pg_tables WHERE schemaname = 'public' \
        AND tablename LIKE 'precio\\_%' ORDER BY 1;\" \
  -c \"SELECT conname FROM pg_constraint WHERE conrelid = 'public.listing'::regclass \
        AND conname = 'listing_id_platform_key';\" \
  -c \"SELECT pg_get_expr(indpred, indrelid) FROM pg_index \
        WHERE indexrelid IN ('public.precio_goal_un_vigente'::regclass, \
                             'public.precio_cambio_abierto_unico'::regclass);\" \
  -c \"SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint \
        WHERE conrelid = 'public.precio_goal'::regclass \
          AND conname = 'precio_goal_sin_solape';\" \
  -c \"SELECT tgrelid::regclass, tgname FROM pg_trigger \
        WHERE tgrelid IN ('public.precio_cotizacion'::regclass, \
                          'public.precio_decision'::regclass, \
                          'public.precio_cambio'::regclass) \
          AND tgfoid IN ('public.precio_cotizacion_coherente()'::regprocedure, \
                         'public.precio_decision_coherente()'::regprocedure, \
                         'public.precio_cambio_coherente()'::regprocedure, \
                         'public.precio_cotizacion_fecha_utc()'::regprocedure) \
          AND NOT tgisinternal AND tgenabled <> 'D' ORDER BY 1, 2;\" \
  -c \"SELECT tgrelid::regclass, tgname FROM pg_trigger \
        WHERE tgrelid IN ('public.precio_goal'::regclass, 'public.precio_decision'::regclass, \
                          'public.precio_cotizacion'::regclass, \
                          'public.precio_envio_muestra'::regclass, \
                          'public.precio_cambio'::regclass) \
          AND NOT tgisinternal AND tgenabled <> 'D' ORDER BY 1, 2;\" \
  -c 'SELECT count(*) AS goal FROM precio_goal;' \
  -c 'SELECT count(*) AS decision FROM precio_decision;' \
  -c 'SELECT count(*) AS cambio FROM precio_cambio;'"
```

Lo que entra: las cinco tablas, `listing_id_platform_key` en `listing`
(índice redundante con la PK que toma un lock breve sobre una tabla viva:
aplicar en ventana tranquila), los
dos índices parciales (un vigente / un abierto), los tres motores `precio:*`
en `apply_cap_de_config` (cada `SELECT` devuelve el cap de la config vigente;
verificado por `tests/test_schema.py`) y los triggers de las cinco tablas
habilitados. Los tres conteos deben dar **cero** (el bloque DO revierte lo
que inserta). Las tablas `precio_*` tienen ~0 filas: el `ADD CONSTRAINT` es
instantáneo; si crecieron mucho, aplicar en ventana controlada. Precondición
de datos (el preflight de D.0 la verificó: cero): ningún duplicado de
`(id, platform)` en `listing` — `id` es PK, así que en una base sana no hay
nada que conciliar. El `EXCLUDE` con enum + `daterange` (primero del repo que
combina los dos) se creó en producción (PostgreSQL 16.15) en la corrida de D.0.

## Correr los tests desde la máquina dev (túnel SSH)

La suite de integración (`test_migracion_rechaza_en_vivo`) necesita un
Postgres real; en CI lo provee un service container, y desde la máquina dev
se usa la base viva por túnel. El test crea/borra una base temporal
`orbit_schema_test_*` y un rol centinela **con el rol `orbit_test`**
(CREATEDB/CREATEROLE, sin superusuario): una regresión del test no puede
tocar nada fuera de lo que ese rol alcanza. El DSN de `orbit_test` apunta a
la base `postgres` — **nunca a `orbit`** — y el test no toca la base
`orbit`.

```bash
# 1. túnel (en background / otra terminal); 5433 para no chocar con un
#    listener viejo en 5432
ssh -N -L 5433:127.0.0.1:5432 goncloud

# 2. suite con el DSN de orbit_test (la password sale del .env del server,
#    no se escribe en la línea de comando ni en ningún archivo local)
ORBIT_TEST_DSN="$(ssh goncloud 'echo "postgresql://orbit_test:$(sed -n \
  "s/^ORBIT_DSN_TEST=postgresql:\/\/orbit_test:\([^@]*\)@.*/\1/p" \
  /mnt/data/appdata/orbit/.env)@localhost:5433/postgres"')" \
  PYTHONPATH=. pytest -q      # meta: 30 passed, 0 skipped
```

**Gotcha del túnel muerto:** un `ssh` viejo puede quedar escuchando
`127.0.0.1:5432` sin conectar a nada (acepta TCP y no habla protocolo). El
probe del suite habla protocolo Postgres real con timeout corto, así que un
túnel muerto **skipea** el test en vez de colgarlo — si ves el test skipeado
"sin razón", manda el ssh viejo al diablo:

```bash
netstat -ano | grep ":5432.*LISTEN"     # anota el PID
taskkill //PID <pid> //F                # Windows; en Linux: kill <pid>
```

## Backups

- **Cron en goncloud (root):** `30 3 * * *`, envuelto en
  `/usr/local/bin/cron-avisa --nombre "Respaldo de Orbit" --cada 24`, que
  avisa por Telegram si falla o se atrasa (log en
  `/mnt/data/appdata/orbit/backup.log`). Al terminar bien, el script
  instalado avisa además a Uptime Kuma por push.
- Cada corrida publica un **directorio fechado** `backups/orbit_YYYY-MM-DD/`
  (dir `700`, archivos `600`) con la pareja completa:
  - `orbit_YYYY-MM-DD.dump` — datos+esquema (`pg_dump -Fc`).
  - `orbit_globals_YYYY-MM-DD.sql` — roles del cluster con sus passwords
    hasheadas (`pg_dumpall --globals-only`). **`pg_dump` NO dumpea roles**:
    sin este archivo, una recuperación de cluster revive el esquema pero no
    los usuarios.
- Propiedades del script (todas nacidas de hallazgos de revisión):
  - `flock`: una sola ejecución a la vez (un manual no pisa al cron).
  - staging con `mktemp -d` + `trap`: los temporales jamás quedan.
  - publicación que **conserva la versión previa**: la pareja se aparta a
    `.old_`, se publica la nueva con un rename y, si algo falla, rollback
    automático a la de ayer — nunca te quedas sin backup válido.
  - rotación de **14** directorios (la lección de `competitive.db`: la
    rotación de 3 se comió el histórico).
- Verificar que un dump sirve (rápido, solo catálogo):

```bash
ssh goncloud 'docker exec -i orbit-db-1 pg_restore --list < \
  /mnt/data/appdata/orbit/backups/orbit_YYYY-MM-DD/orbit_YYYY-MM-DD.dump | head'
```

- Verificar de verdad (restauración real a base descartable): conserva el
  código de salida de `pg_restore`, limpia SIEMPRE la base temporal (incluso
  si el restore falla, con `FORCE` por si algo quedó conectado) y sólo dice
  `VERIFY_OK` cuando TODO salió bien — el exit code viaja hasta tu shell:

```bash
ssh goncloud 'D=/mnt/data/appdata/orbit/backups/orbit_YYYY-MM-DD; \
  docker exec orbit-db-1 psql -U orbit -d postgres -qc "DROP DATABASE IF EXISTS orbit_verify_tmp"; \
  docker exec orbit-db-1 psql -U orbit -d postgres -qc "CREATE DATABASE orbit_verify_tmp"; \
  rc=0; docker exec -i orbit-db-1 pg_restore -U orbit -d orbit_verify_tmp --exit-on-error \
    < "$D/orbit_YYYY-MM-DD.dump" || rc=$?; \
  docker exec orbit-db-1 psql -U orbit -d postgres -qc "DROP DATABASE orbit_verify_tmp WITH (FORCE)"; \
  if [ "$rc" -eq 0 ]; then echo VERIFY_OK; else echo VERIFY_FAIL; exit "$rc"; fi'
```

**Contenido de `/mnt/data/appdata/orbit/backup.sh`** (versionado aquí
porque el runbook debe poder reconstruirlo):

```bash
#!/bin/bash
# Backup diario de orbit (v4, hallazgos CodeRabbit PR #5 y #6):
# - flock: una sola ejecucion a la vez (cron + manual nunca se pisan)
# - staging con mktemp -d y trap: basura temporal jamas queda
# - publicacion con CONSERVACION de la version previa: si algo falla en el
#   remplazo, la copia de ayer sigue intacta (rollback automatico)
# - rotacion de 14 sobre directorios
set -euo pipefail
DIR=/mnt/data/appdata/orbit/backups
STAMP=$(date +%F)
umask 077
exec 9>/mnt/data/appdata/orbit/.backup.lock
flock -n 9 || { echo "$(date -Is) otro backup ya corre; salgo"; exit 0; }
mkdir -p "$DIR"; chmod 700 "$DIR"
STAGE=$(mktemp -d "$DIR/.staging.XXXXXX")
trap 'rm -rf "$STAGE"' EXIT
docker exec orbit-db-1 pg_dump -U orbit -Fc orbit > "$STAGE/orbit_$STAMP.dump"
docker exec orbit-db-1 pg_dumpall -U orbit --globals-only > "$STAGE/orbit_globals_$STAMP.sql"
FINAL="$DIR/orbit_$STAMP"
OLD="$DIR/.old_$STAMP"
if [ -e "$FINAL" ]; then mv -T "$FINAL" "$OLD"; fi   # aparta la version previa
if mv -T "$STAGE" "$FINAL"; then                    # publica la nueva
  rm -rf "$OLD"; trap - EXIT
else
  [ -e "$OLD" ] && mv -T "$OLD" "$FINAL"            # rollback a la previa
  echo "$(date -Is) backup FALLO al publicar; se conserva la version previa" >&2
  exit 1
fi
ls -1dt "$DIR"/orbit_[0-9]*[0-9]/ | tail -n +15 | xargs -r rm -rf
echo "$(date -Is) backup OK: $FINAL ($(stat -c%s "$FINAL/orbit_$STAMP.dump") + $(stat -c%s "$FINAL/orbit_globals_$STAMP.sql") bytes)"
curl -fsS --max-time 15 "http://10.13.13.1:3001/api/push/<token-del-monitor-kuma>?status=up&msg=backup-ok" >/dev/null 2>&1 || true
```

La última línea avisa a Uptime Kuma. El token del monitor push no se
versiona: sale del monitor «Respaldo de Orbit» en Kuma o del script instalado.

### Backup pre-cutover (ORBIT 04 4.4, 2026-08-28)

Snapshot NOMBRADO del estado justo antes del cutover a live, **fuera de la
rotación de 14** (su nombre no calza el patrón `orbit_NNNN-NN-NN/` que la
rotación borra): `backups/precutover_orbit04_2026-08-28/` (dir 700, archivos
600, root). Contenido:

- `orbit_precutover_orbit04_2026-08-28.dump` — pg_dump -Fc completo
  (368 entradas TOC, 22 TABLE DATA).
- `orbit_globals_precutover_orbit04_2026-08-28.sql` — roles del cluster.
- `ad_entity_state_2026-08-28.csv` — COPY CSV del cache de estado
  (5,899 filas + header).
- `listas_amazon/listas_por_plataforma.json` — snapshot de las listas v3 de
  Amazon (keywords/negativeKeywords/targets, 2 plataformas, agrupado por
  campaña), capturado con el cliente de LECTURA (POST list, cero
  mutaciones).

**Cómo se produce** (como root en goncloud, `umask 077`, `D=backups/precutover_<tag>/`):

1. Dump + globals: los mismos dos comandos de `backup.sh` (pg_dump -Fc y
   `pg_dumpall --globals-only` vía `docker exec orbit-db-1`), con el
   nombre `orbit_precutover_<tag>.dump` / `orbit_globals_precutover_<tag>.sql`.
2. CSV del cache: `docker exec orbit-db-1 psql -U orbit -d orbit -c
   "\copy ad_entity_state TO STDOUT CSV HEADER" > "$D/ad_entity_state_<fecha>.csv"`.
3. Listas de Amazon (SOLO lectura): el tool **`tools/snapshot_listas.py`**
   (ORBIT 05 preflight 1.3, decisión sellada 3 del preflight: el snapshot se
   produce con un tool del repo con test, jamás código inline) recorre
   `app.ads.structure.perfiles_aceptados` y lista `/sp/keywords/list`,
   `/sp/negativeKeywords/list` y `/sp/targets/list` con
   `AdsClient.list_objects` (paginación completa por nextToken, cero
   mutaciones), agrupa por `campaignId` y escribe
   `$D/listas_amazon/listas_por_plataforma.json` (el tool fuerza `umask
   077`: dir 700, archivo 600). Flags: `--out <dir>` (escribe el JSON) o
   `--solo-conteos` (imprime el resumen por stdout, no escribe archivo);
   `--platform amazon_us|amazon_mx` opcional. Receta de contenedor (patrón
   §11d; el tool no va en la imagen):
   `cat tools/snapshot_listas.py | ssh goncloud 'docker exec -i orbit-app-1
   sh -c "cat > /tmp/snapshot_listas.py"'` y correr con
   `PYTHONPATH=/app python /tmp/snapshot_listas.py --out /tmp/listas`
   (runbook completo en el docstring del tool, con el `docker cp` de salida
   y la limpieza). **Prerequisito de imagen**: la receta simple (solo el
   tool en `/tmp`, `PYTHONPATH=/app`) exige que la imagen incluya el commit
   que trae el tool (`app.ads.structure` con `listar_todo` pública y
   `PATH_NEGATIVE_KEYWORDS`). Si la imagen es anterior, montar el árbol del
   commit en `/tmp` y correrlo desde ahí — el bootstrap del tool pone su
   propio árbol primero en `sys.path`, sin mezclar módulos (variante
   verificada en la corrida real del 2026-08-28; receta completa en el
   docstring del tool). **Historia**: en 4.4 el snapshot del 2026-08-28 corrió
   como código inline dentro del contenedor (hueco declarado del runbook —
   hallazgo Greptile PR #40); ORBIT 05 preflight 1.3 lo aterrizó como tool
   del repo con test de sus partes puras.

**Cómo se verifica — los CUATRO artefactos, no solo el dump** (CodeRabbit
PR #40): `VERIFY_OK` solo se emite si pasan todos:

1. Dump: receta VERIFY_OK de arriba apuntando `$D` al directorio y el
   nombre del dump a `orbit_precutover_<tag>.dump` (ojo, NO es el
   `orbit_YYYY-MM-DD.dump` de la receta): restore real a `orbit_verify_tmp`
   con `--exit-on-error`, `pg_restore --list` (CON `docker exec -i`), y
   conteos de `apply_queue`/`apply_attempt`/`config_version`/`decision`/
   `ad_entity_state` idénticos a producción ANTES del `DROP ... WITH (FORCE)`.
2. Globals: `grep -c '^CREATE ROLE' "$D/orbit_globals_precutover_<tag>.sql"`
   = el número de roles del cluster (`SELECT count(*) FROM pg_roles WHERE
   rolname NOT LIKE 'pg_%'`).
3. CSV: `wc -l` = `SELECT count(*) FROM ad_entity_state` + 1 (header).
4. JSON: `python3 -c 'import json;json.load(open(...))'` sin error y los
   totales por plataforma/recurso = `SELECT platform, kind, count(*) FROM
   ad_entity WHERE kind IN ('keyword','product_target') GROUP BY 1,2`
   (incluye ARCHIVED: el LIST los devuelve); negativeKeywords sin
   referencia en cache — solo se registra el conteo.

Verificado 2026-08-28 (ensayo): dump VERIFY_OK con 4/29/9/977/5,899; CSV
5,900 líneas; JSON cargable con MX 2,645 kw / 861 targets y US 1,336 kw /
549 targets = `ad_entity` exacto (conciliado por el lead); globals 3,236 B
(conteo de roles NO verificado en el ensayo — se exige desde el real).

**Cómo se restaura**: ver "Recuperación desde backups" (mismo mecanismo;
los globals van ANTES del dump para revivir los roles).

**Vigencia (codex 4.4, hallazgo alto)**: el snapshot del 2026-08-28 es el
ENSAYO del runbook, no el punto de restauración del flip: la base y las
listas de Amazon cambian a diario y el flip es ~2026-09-07 o después. El
día del cutover se REPITE este mismo procedimiento (mismos 4 artefactos +
VERIFY_OK + conteos del día) en `backups/precutover_orbit05_<fecha>/`
ANTES del discard masivo (checklist APPLY.md §12 ítem 4). El directorio del
ensayo se conserva como referencia y como respaldo del estado pre-4.4.

Instalación del cron (idempotente):

```bash
ssh goncloud '( crontab -l 2>/dev/null | grep -v "/mnt/data/appdata/orbit/backup.sh" ; \
  echo "30 3 * * * /usr/local/bin/cron-avisa --nombre \"Respaldo de Orbit\" --cada 24 -- /bin/bash -c '"'"'/mnt/data/appdata/orbit/backup.sh'"'"' >> /mnt/data/appdata/orbit/backup.log 2>&1" ) | crontab -'
```

## Smoke de candados (chequeo rápido de que el esquema defiende)

Sobre la base real, con transacciones que se revierten:

```sql
BEGIN;
INSERT INTO fx_rate (rate_date, base_currency, quote_currency, rate)
    VALUES ('2026-08-21', 'USD', 'MXN', 18.5);
UPDATE fx_rate SET rate = 19.0;   -- DEBE reventar: restrict_violation (append-only)
ROLLBACK;

TRUNCATE decision CASCADE;        -- DEBE reventar: restrict_violation (trigger)
SELECT count(*) FROM fx_resolve('2026-01-01','USD','MXN');  -- sin datos: 0 filas
```

Nota medida en vivo: `TRUNCATE decision` **sin** CASCADE lo frena la FK
(`harvest_job` referencia `decision`) ANTES de que dispare el trigger —
rechazo igual de duro por otro candado; con CASCADE el que reventa es el
trigger `prohibir_mutacion`. Y el `UPDATE` de `fx_rate` necesita una fila
presente (los triggers append-only son row-level: con la tabla vacía no
disparan), por eso el INSERT dentro de la transacción que se revierte.

## Reconstruir desde cero (app + base nuevas, sin backups)

1. En goncloud: `mkdir -p /mnt/data/appdata/orbit/{backups,archive,logs,secrets}`.
   Permisos: `secrets/` `700`, `backups/` `700`. Archivos de secretos `600`
   root — **jamás** `chmod` para acomodar un usuario del contenedor.
2. Copiar del repo al dir de deploy: `docker-compose.yml`, `Dockerfile`,
   `.dockerignore`, `pyproject.toml`, `uv.lock`, `app/` y `migrations/`
   (el paso 5 aplica `migrations/0001_initial.sql`: sin la carpeta, la
   base nueva no puede completar el esquema — hallazgo CodeRabbit).
3. Crear `.env` (600) con `POSTGRES_USER=orbit` y un
   `POSTGRES_PASSWORD` generado en el server (≥24 chars, nunca commiteado):
   ```bash
   ssh goncloud 'cd /mnt/data/appdata/orbit && umask 177 && \
     { echo "POSTGRES_USER=orbit"; echo "POSTGRES_PASSWORD=$(head -c 48 \
     /dev/urandom | base64 | tr -dc "A-Za-z0-9" | head -c 32)"; } > .env'
   ```
4. `docker compose up -d` y esperar `pg_isready` + `curl 127.0.0.1:8010/health`
   (ver "Levantar"). `ss -lntp` debe mostrar 5432 y 8010 **solo** en
   127.0.0.1.
5. Aplicar las migraciones EN ORDEN (`0001_initial.sql`, `0002_apply.sql`,
   `0003_goal_bounds_explicit.sql`, `0004_ad_entity_kind_product_ad.sql`,
   `0005_v_tacos_grano_unico.sql` — ver "Aplicar migraciones"). Omitir 0003
   re-crearia los DEFAULT USD 0.10/2.50 que el sellado 2 del preflight
   elimino: un goal MXN volveria a nacer con techo 2.50. Omitir 0004 deja el
   enum sin `product_ad` y la ingesta de estructura de la 0.4 revienta al
   insertar ese kind. Omitir 0005 reproduce el doble conteo de gasto en
   `v_tacos` (TACoS inflado ~2x) en la instalacion nueva.
6. Crear los usuarios LOGIN por servicio + `orbit_test` (ver "Usuarios y
   DSN": comandos exactos arriba).
7. Poblar `secrets/` (amazon_ads_config.json + amazon_ads_tokens.json,
   `api_write_token` — el token estático de los endpoints de escritura,
   ver "Rotación del token de escritura" — y `telegram.json` — OPCIONAL,
   canal de avisos de ORBIT 04 (3.3): `{"bot_token": "...", "chat_id": "..."}`
   con `600`; sin el archivo el canal queda deshabilitado SIN error (los
   avisos no salen y no generan nota) —, etc.; nombres verificados en el
   server, valores jamás al repo).
8. Instalar el backup: `backup.sh` + cron de **root** (ver "Backups").
9. Instalar los 3 crons de Orbit en el crontab de **gon** (ver "Crons de
   Orbit") — ADITIVO, no pisa accounting.
10. Verificar: suite completa por túnel + smoke de candados +
    `curl 127.0.0.1:8010/health` + una corrida manual de cada job del CLI.

## Recuperación desde backups (pérdida del volumen) — pasos verificados por separado, NO punta a punta

> **Honestidad primero:** este procedure NO fue ejecutado punta a punta
> contra un volumen realmente destruido. Cada paso se verificó por separado
> sobre el cluster activo (restore del dump a base vacía existente = exit 0
> con permisos idénticos; restore de globals = no-op tolerante con la
> verificación de roles de abajo). Destruir el volumen real para el ensayo
> completo queda como mantenimiento futuro con datos ya presentes.

`docker compose down -v` destruye datos — nunca hacerlo salvo
reconstrucción deliberada. Pasos:

1. Volumen nuevo + cluster nuevo: `docker compose up -d` (initdb crea el
   superusuario `orbit` con `POSTGRES_PASSWORD` del `.env`).
2. **Primero los globals** (los roles NO vienen en el `pg_dump` de datos, y
   las ACLs del dump referencian `app_*` — sin los roles, el restore
   revienta):
   ```bash
   ssh goncloud 'docker exec -i orbit-db-1 psql -U orbit -d postgres \
     -v ON_ERROR_STOP=0 < /mnt/data/appdata/orbit/backups/orbit_FECHA/orbit_globals_FECHA.sql'
   ```
   Esperado y tolerable: `ERROR: role "orbit" already exists` (lo creó el
   initdb). `ON_ERROR_STOP=0` calla CUALQUIER error, no solo el esperado —
   por eso el restore **no cuenta como done** hasta pasar el gate, que
   además del conteo valida ATRIBUTOS y MEMBRESÍAS (un globals parcial
   crea roles sin grants y igual cuenta 9 — el gate v2 lo atrapa):
   ```bash
   ssh goncloud "N=\$(docker exec orbit-db-1 psql -U orbit -d postgres -tAc \\
     \"SELECT count(*) FROM pg_roles WHERE rolname IN ('app_ingest','app_decide',\\
'app_read','app_admin','app_jev','orbit_ingest','orbit_decide','orbit_read','orbit_admin','orbit_jev','orbit_test')\"); \\
     ATTR=\$(docker exec orbit-db-1 psql -U orbit -d postgres -tAc \\
     \"SELECT count(*) FROM pg_roles WHERE (rolname LIKE 'app\\\_%' AND NOT rolcanlogin) OR \\
      (rolname='orbit_test' AND rolcreatedb AND rolcreaterole AND NOT rolsuper)\"); \\
     MEM=\$(docker exec orbit-db-1 psql -U orbit -d postgres -tAc \\
     \"SELECT count(*) FROM pg_auth_members m JOIN pg_roles g ON g.oid=m.roleid \\
      JOIN pg_roles u ON u.oid=m.member WHERE g.rolname='app_'||substr(u.rolname,7) \\
      AND u.rolname LIKE 'orbit\\\_%'\"); \\
     if [ \"\$N\" = 11 ] && [ \"\$ATTR\" = 6 ] && [ \"\$MEM\" = 5 ]; then echo GATE_ROLES_OK; \\
     else echo \"GATE_ROLES_FAIL (N=\$N ATTR=\$ATTR MEM=\$MEM): NO restaurar datos\"; exit 1; fi"
   ```
   El gate **detiene el procedure** (exit 1) antes del restore de datos si
   falta cualquiera de los 11 roles, si los `app_*` no son NOLOGIN, si
   `orbit_test` no tiene sus atributos, o si los 5 usuarios no son miembros
   de su rol `app_*` correspondiente.
3. **Después los datos**: la base `orbit` YA EXISTE vacía (el compose la
   crea en el initdb vía `POSTGRES_DB=orbit` — un `CREATE DATABASE orbit`
   aquí revienta con "already exists"). Solo restaurar encima:
   ```bash
   ssh goncloud 'docker exec -i orbit-db-1 pg_restore -U orbit -d orbit \
     --exit-on-error < /mnt/data/appdata/orbit/backups/orbit_FECHA/orbit_FECHA.dump'
   ```
   Verificado en vivo: exit 0, 19 tablas, y los permisos quedan idénticos
   (`app_read`: SELECT sí / UPDATE no).
4. **No reaplicar `0001`** después de restaurar: los `CREATE TYPE`/
   `CREATE TABLE` ya existen y revientan (la migración solo va en bases
   nuevas). Y **no inferir el estado de migraciones por la fecha del dump**:
   hoy no existe una fuente autoritativa de versiones, así que si algún día
   hay migraciones posteriores a `0001`, la recuperación se DETIENE aquí
   para revisión manual de qué migraciones faltan sobre el dump — no se
   aplica nada en automático.
5. Verificar como siempre: suite por túnel + smoke de candados.

## Archivo manual de keywords inertes (BIDS 01)

Las hojas sin tráfico no se ajustan (guarda `entidad_inerte` del ciclo):
se diagnostican en `v_entidad_inerte` (página `/inertes`) y, con go del
dueño, se archivan por lote con `tools/archiva_inertes.py`. Archivar en
Amazon es ARCHIVED (POST `/sp/keywords/delete`) y no se deshace: la
vuelta atrás es volver a crear la keyword (`--reponer`, invariante 7).
Cada lote exige su go literal y queda en el ledger
`keyword_archivo_manual` (migración `0014`).

```sh
# 1) ENSAYO (default): imprime la tabla del plan, cero HTTP.
#    Filtros: --plataforma amazon_mx|amazon_us (default: las dos),
#    --clasificacion (default: peso_muerto), --min-dias-sin-impresiones
#    (default: 30), --limite N. Solo kind='keyword'; los product_target
#    salen como excluidos (solo se reportan). El tool entra por stdin
#    (la imagen solo trae app/, como reactiva_campanas).
docker exec -i orbit-app-1 python - < tools/archiva_inertes.py

# 2) De verdad. --esperado N debe igualar las candidatas del ensayo
#    (anti-typo: si el plan cambió, se re-autoriza) y --go lleva el
#    literal que el dueño autorizó viendo el ensayo.
docker exec -i orbit-app-1 python - --acepto-mutacion-real \
  --esperado 12 --go "<literal del dueño>" < tools/archiva_inertes.py
```

Por keyword: LIST previo (si ya no está ENABLED se salta con nota, no
se pisa decisión ajena) → fila `planeado` en el ledger con commit
(intención durable antes del HTTP) → DELETE → readback LIST: ARCHIVED
→ `applied`; distinto → `failed` y el lote SE DETIENE (se revisa antes
de seguir). Cada mutación imprime una línea JSON (scrub) y al final la
reconciliación. DSNs: `ORBIT_DSN_READ` para el plan, `ORBIT_DSN_ADMIN`
para el ledger (los dos viven en el contenedor, como reactiva_campanas).

### La reversa: `--reponer <lote>`

Recrea cada fila `applied` del lote con su identidad del ledger
(adGroupId, campaignId, texto, matchType, bid con su moneda) en ENABLED
y la sella `repuesto` con el external nuevo. CREA keywords: habilita
gasto (igual que el harvest).

```sh
# ENSAYO (default): lista lo que repondría, cero HTTP.
docker exec -i orbit-app-1 python - --reponer inertes-2026-09-05 \
  < tools/archiva_inertes.py

# De verdad.
docker exec -i orbit-app-1 python - --reponer inertes-2026-09-05 \
  --acepto-mutacion-real < tools/archiva_inertes.py
```

Sin bid en el ledger la fila no se repone (no se inventa: queda
`applied` y el lote se detiene declarándolo).

Dos notas de operación (cross-review, residuales declarados):

- El lote es la unidad: dos corridas autorizadas el mismo día comparten
  `lote = inertes-YYYY-MM-DD` y `--reponer` las revierte juntas. Un lote
  por día; si hace falta partir por plataforma, se opera un día cada una.
- `reponer` no es idempotente entre el CREATE y el sello: ante
  `lote_detenido` en reposición, verificar en consola lo ya creado (el
  log trae ack + id nuevo) antes de reintentar. Igual para un `failed`
  con sospecha de eventual-consistency: si la consola muestra ARCHIVED,
  sellar a mano `UPDATE keyword_archivo_manual SET estado = 'applied',
  readback_estado = 'ARCHIVED' WHERE id = <fila>;` y reintentar el resto
  en un lote nuevo (la fila ya archivada se salta con nota por el LIST
  previo).

## Limpieza de product ads muertos (ORBIT 06)

Esta herramienta de terminal se retiró en ARREGLOS 04 porque archivaba en Amazon sin dejar registro previo. Un anuncio con publicación sale de circulación con el retiro de Fábrica (`/api/fabrica/retiro/ejecutar`, regreso con `retiro/reponer` y `retiro/recrear`). Archivar un anuncio sin publicación se hace a mano en la consola de Amazon.

## Reputación v1 (REPUTACION 01 / A.7, lead 2026-09-08)

Desplegado: migraciones 0024–0027, código master, smoke 200 en
`/reputacion` y `/api/reputacion/resumen`.

**Migraciones** (expansivas, NO re-runnables; aplicadas en serie con
`-v ON_ERROR_STOP=1 -1`; los warnings de doble BEGIN son benignos):

```bash
for m in 0024_reputacion 0025_reputacion_sin_fk 0026_reputacion_preguntas_reobservacion 0027_reputacion_reviews_reobservacion; do
  ssh goncloud "docker exec -i orbit-db-1 psql -U orbit -d orbit -v ON_ERROR_STOP=1 -1 -q" < migrations/$m.sql
done
```

Backup pre-A.7: `backups/preA7_schema_<STAMP>.sql` (staging +
verificado: no-vacío + `CREATE TABLE public.listing` + marcador de
cierre) además del diario `orbit_2026-09-08/`.

**Secretos** (`secrets/`, 600, dueño 10001):

- `meli_tokens.json` **(estado vigente desde el 2026-10-16):** solo trae
  `access_token`, `user_id` y `scope`, copiados de Bridge cada 6 h por
  `/usr/local/bin/orbit_meli_pase_copy.sh` (cron del host). Orbit no
  refresca ni escribe el archivo; un 401 se reporta como «pase del bridge
  vencido». *Histórico de A.7 (2026-09-08 a 2026-10-16):* traía
  access/refresh + `client_id`/`client_secret` copiados de `accounting.env`
  y el refresh de Orbit lo reescribía.

**Montaje rw** *(histórico de A.7)*: `docker-compose.yml` pasó `secrets/`
de `:ro` a `:rw` el 2026-09-08 para que aquel refresh persistiera; respaldo
`docker-compose.yml.bak-A7-<STAMP>`. Esa razón dejó de existir el 2026-10-16
y P12 devolvió el montaje a `:ro` el 2026-12-13 (`docs/evidencia/p12/`). La
advertencia vieja de que con `:ro` «el cron MeLi moriría al 2º día» ya no
aplica.

**Crons** (crontab de `gon`, ADITIVOS; respaldo
`archive/crontab-gon.<STAMP>`; accounting byte-igual verificado):

| UTC | job_key | comando (como está instalado, bloque `# === Orbit reputacion (`) |
|-----|---------|---------|
| 30 9 * * * | `reputacion:meli` | `/usr/local/bin/cron-avisa --nombre "Reputación de MercadoLibre" --cada 24 -- /bin/bash -c 'docker exec orbit-app-1 python -m app.cli reputacion snapshot --fuente meli'` → `logs/reputacion-meli.log`. Si falla o no deja lectura sale 1 y `cron-avisa` avisa por Telegram; si se cae antes de empezar (sin llave) deja igual su corrida fallida en `ingest_run`. |
| 30 10 * * * | `reputacion:alertas` | `/usr/local/bin/cron-avisa --nombre "Alertas de reputación" --cada 24 -- /bin/bash -c 'docker exec orbit-app-1 python -m app.cli reputacion alertas'` → `logs/reputacion-alertas.log`. Evalúa las alertas y también manda por Telegram las nuevas, una sola vez cada una (`reputation_alert.avisada_at`); sale 1 (y `cron-avisa` avisa) si la lectura de reputación de hoy no corrió o si ese aviso no salió. Una lectura que corrió y falló no lo hace salir 1: ya avisó la línea de las 09:30. Las alertas ya no viajan en el resumen del ciclo de pujas (ARREGLOS 03 D-K). |

**Reversa v1** (acta §8.4): deshabilitar los jobs reputación del
crontab, conservar datos y pantalla (v1 solo-lectura: nada que
deshacer). Código: `app.bak-predeploy-A7-<STAMP>` + rebuild.
Schema: tablas nuevas, sin rollback (no se tocó nada existente).

Estreno MeLi 2026-09-08: run 117/118 (236 filas: 65 snapshots +
119 reviews + 1 seller + 51 questions), 4 alertas abiertas (1 aviso +
3 críticas).

## FABRICA 02 (F2) — harvest por grupo: D.1 despliegue, D.2 terna del grupo 1, D.3 primer harvest y reversa

Runbook de las tres filas de cierre de `plans/fabrica-02.md` (v1.9). **Todo lo
corre el dueño con `!` desde la raíz del checkout, con `origin/master` ya
mergeado y con CI verde sobre ese SHA; el lead lee cada salida y la anota en
`docs/evidencia/fabrica-02/D.1/`, `D.2/` y `D.3/`.** Nada de esto se corre
"a ver si funciona": cada paso con mutación lleva dry-run antes y un go
literal del dueño. Producción sigue igual hasta que D.1 termina: 0038 no
está aplicada y nada de F2 corre en vivo.

Contexto de esquema: 0038 recrea el índice parcial `harvest_job_en_vuelo`
(gana la fase `hermanas_negadas`), suelta el CHECK `goal_harvest_completo`
(entra el trigger bid-solo + simétrico de grupo) y da GRANTs de biblioteca a
`app_decide`. Detalle y backup del schema en §«Migración 0038» de arriba;
este runbook lo referencia y agrega lo que la fila D.1 exige.

Convenciones de los comandos: `PSQL` es la sesión de administración de la
base y `PSQL_READ` la de solo lectura. Defínelas una vez en la terminal:

```bash
PSQL='docker exec -i orbit-db-1 psql -U orbit -d orbit -X -P pager=off'
PSQL_READ='sh -c '"'"'DSN=$(docker exec orbit-app-1 printenv ORBIT_DSN_READ); docker exec -i orbit-db-1 psql "$DSN" -X -P pager=off'"'"''
```

### D.1.0 Precondiciones (solo lectura, sin go)

1. **SHA aprobado.** Fija en una variable el SHA **completo** que el lead
   aprobó al cerrar el momento de merge (CI de master verde sobre él) y
   comprueba que `origin/master` sigue ahí; todo lo que sigue usa
   `$APROBADO`, nunca `origin/master`, para que un push posterior no cambie
   lo que se despliega:

   ```bash
   APROBADO=<sha completo aprobado por el lead>
   git fetch -q origin && [ "$(git rev-parse origin/master)" = "$APROBADO" ] \
     && echo "ok: origin/master = $APROBADO" || echo "FALLO: origin/master avanzó; no despliegues"
   ```

   Sin ventana horaria: se despliega a cualquier hora (decisión del dueño,
   2026-09-28). La única guarda de horario es técnica: no recrear
   `orbit-app-1` mientras un ciclo está en `running` (el rebuild lo corta a
   la mitad); si lo está, esperar a que termine.
2. **Cola sin harvest en vuelo** (patrón orbit-05 1.3). Las dos consultas
   deben dar `0`:

   ```bash
   ssh goncloud "$PSQL -c \"SELECT count(*) AS harvest_en_ejecucion FROM apply_queue
     WHERE kind = 'harvest' AND estado IN ('released','applying');\" \
     -c \"SELECT count(*) AS jobs_en_vuelo FROM harvest_job
     WHERE fase IN ('pending','negative_created','exact_created','hermanas_negadas');\""
   ```

   En la cola solo cuentan `released` y `applying`: una propuesta en
   `pending_veto` no es un harvest a medias (espera su ventana de veto y la
   libera el ciclo, que ya cubren las otras guardas). Si hay filas en
   ejecución o jobs a medias, se esperan (vencen solas) o se resuelven por
   `/cortes` antes; **no se despliega encima de un harvest a medias**.
3. **Goals del grupo 1 en sombra.** Ningún goal del grupo puede estar
   `live`; el resultado esperado es `shadow` u `off` en todas las filas:

   ```bash
   ssh goncloud "$PSQL_READ -c \"SELECT r.grupo_id, r.rol, g.id AS goal_id, g.mode, g.enabled,
       g.harvest_campaign_id, g.harvest_ad_group_id, g.harvest_default_bid
     FROM campana_grupo_rol r JOIN ads_optimizer_goal g ON g.ad_entity_id = r.ad_entity_id
     WHERE r.grupo_id = 1 ORDER BY r.rol;\""
   ```

   Anota la salida: es el estado «antes» de D.2 (terna presente o NULL por
   goal).
4. **Ningún goal en estado parcial** (precondición de datos del trigger
   nuevo; 0001 lo impedía por CHECK, debe dar `0`):

   ```bash
   ssh goncloud "$PSQL_READ -c \"SELECT count(*) AS goals_parciales FROM ads_optimizer_goal
     WHERE (harvest_campaign_id IS NULL) <> (harvest_ad_group_id IS NULL)
        OR ((harvest_campaign_id IS NULL) AND harvest_default_bid IS NOT NULL
            AND scope = 'platform');\""
   ```

   (En grupo, «bid-solo» —terna NULL con bid— es el estado que 0038
   legaliza; fuera de grupo no debería existir todavía.)
5. **Backup nocturno presente** (cron de root 03:30) y espacio:

   ```bash
   ssh goncloud 'ls -la /mnt/data/appdata/orbit/backups | tail -4; df -h /mnt/data | tail -1'
   ```
6. **Caps vigentes** (para decidir el nuevo con el número a la vista):

   ```bash
   ssh goncloud "$PSQL_READ -c \"SELECT id, label, created_at,
       settings->'ads_apply_cap_amazon_mx_harvest'  AS cap_harvest_mx,
       settings->'ads_apply_cap_amazon_us_harvest'  AS cap_harvest_us,
       settings->'ads_apply_cap_amazon_mx_negative' AS cap_negative_mx,
       settings->'ads_apply_cap_amazon_us_negative' AS cap_negative_us,
       settings->'ads_optimizer_mode' AS modo
     FROM config_version ORDER BY id DESC LIMIT 1;\""
   ```

   Fíjate en el **tipo JSON** con que están guardados los caps (número o
   texto): el nuevo se escribe con el mismo tipo.

### D.1.1 Decisión del cap y config nueva (go del dueño)

Regla de la fila D.1: los caps diarios de harvest se **bajan al arranque**.
Multiplicador a la vista: **una unidad de harvest son hasta cinco
mutaciones nuevas de ida** (el negativo en el origen, la keyword en la
exacta y hasta tres negativos en las hermanas). Referencia del plan: 2
harvest/día ≈ 10 escrituras máximas de ida por plataforma. **Los negativos
de hermanas no cuentan contra el cap de `negative`**: van al ledger como
tipo `hermana` con `quota_cobrada = false`; el cap de `negative` sigue
midiendo solo los negativos propios del ciclo.

Propuesta del lead (el número lo fija el dueño): `amazon_mx` = **2**,
`amazon_us` = **2** (US no tiene grupo todavía; sus harvests siguen
resolviendo por terna y el cap bajo solo acota). Se escribe como
`config_version` nueva, append-only, copiando la vigente (patrón APPLY §11c;
no existe camino del motor para cambiar caps):

```bash
# Dry-run: lo que quedaría, sin escribir.
ssh goncloud "$PSQL_READ -c \"SELECT settings || jsonb_build_object(
    'ads_apply_cap_amazon_mx_harvest', 2, 'ads_apply_cap_amazon_us_harvest', 2)
  FROM config_version ORDER BY id DESC LIMIT 1;\""

# Go del dueño (literal en el label). Si los caps vigentes están como TEXTO,
# usa '2' en vez de 2 en los dos valores.
ssh goncloud "$PSQL -c \"INSERT INTO config_version (label, settings)
  SELECT 'F2 D.1 caps harvest bajados: <literal del dueño>',
         settings || jsonb_build_object('ads_apply_cap_amazon_mx_harvest', 2,
                                        'ads_apply_cap_amazon_us_harvest', 2)
  FROM config_version ORDER BY id DESC LIMIT 1
  RETURNING id, label, settings->'ads_apply_cap_amazon_mx_harvest',
            settings->'ads_apply_cap_amazon_us_harvest';\""
```

Verificación: `GET /api/dashboard/salud` muestra la quota de `harvest` con
`cap = 2` y `fuente = config_vigente` (si la fila de quota de hoy ya nació
con el cap viejo, el cap nuevo rige desde la fila de mañana; hoy nada sale
en vivo, así que no importa):

```bash
ssh goncloud 'curl -fsS http://127.0.0.1:8010/api/dashboard/salud' | python3 -c \
  'import json,sys; d=json.load(sys.stdin); print(json.dumps({k: v.get("quota") for k, v in d["plataformas"].items()}, indent=1)[:1200])'
```

### D.1.2 Backup del schema

Corre el bloque de backup de §«Migración 0038» tal cual (dump `--schema-only`
de `harvest_job`, `apply_attempt`, `ads_optimizer_goal`, `campana_grupo_rol`,
`keyword_biblioteca`, `negative_biblioteca`, con verificación del `CREATE
TABLE` y del marcador de cierre, `chmod 600`). Anota el nombre del archivo
resultante en E/D.1. Los datos no se tocan: 0038 solo altera constraints,
índice, triggers y GRANTs (su bloque DO inserta y borra semillas dentro de
la transacción).

### D.1.3 Migración 0038 en una transacción y verificación como lector

Aplicar y comprobar lo que se suelta y lo que entra con los dos comandos de
§«Migración 0038» (`psql -v ON_ERROR_STOP=1 -1` con el archivo por stdin, y
la consulta de `pg_constraint` / `pg_index` / `pg_trigger`). Resultado
esperado, literal: `harvest_job_fase_check` y `attempt_tipo_valido`
presentes, `goal_harvest_completo` ausente; el predicado del índice incluye
`hermanas_negadas`; los dos triggers habilitados.

Después, **como `orbit_read`** (la fila D.1 pide verificar fases, índice,
tipo `hermana`, triggers, GRANTs en los dos sentidos y secuencias):

```bash
ssh goncloud "$PSQL_READ \
  -c \"SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = 'harvest_job_fase_check';\" \
  -c \"SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = 'attempt_tipo_valido';\" \
  -c \"SELECT indexdef FROM pg_indexes WHERE indexname = 'harvest_job_en_vuelo';\" \
  -c \"SELECT has_table_privilege('app_decide','keyword_biblioteca','INSERT') AS decide_inserta_kw,
              has_table_privilege('app_decide','negative_biblioteca','INSERT') AS decide_inserta_neg,
              has_column_privilege('app_decide','keyword_biblioteca','updated_at','UPDATE') AS decide_toca_updated_at,
              has_table_privilege('app_decide','keyword_biblioteca','DELETE') AS decide_borra_kw,
              has_table_privilege('app_decide','negative_biblioteca','UPDATE') AS decide_actualiza_neg,
              has_table_privilege('app_read','keyword_biblioteca','INSERT') AS read_inserta_kw,
              has_sequence_privilege('app_decide','keyword_biblioteca_id_seq','USAGE') AS decide_seq_kw,
              has_sequence_privilege('app_decide','negative_biblioteca_id_seq','USAGE') AS decide_seq_neg;\""
```

Esperado: las dos definiciones traen `hermanas_negadas` y `hermana`
respectivamente; `decide_inserta_kw = t`, `decide_inserta_neg = t`,
`decide_toca_updated_at = t`, `decide_borra_kw = f`,
`decide_actualiza_neg = f`, `read_inserta_kw = f`, `decide_seq_kw = t`,
`decide_seq_neg = t`. Un solo valor distinto detiene el despliegue: la
reversa del esquema es restaurar el dump de D.1.2 en una transacción, **no**
recrear tablas.

### D.1.4 Deploy del código y smoke de lectura

El deploy es el de siempre (`git archive` de `origin/master`, md5 contra el
remoto, `up -d --no-deps --build app`), con **dos archivos más** en el
archive: `tools/harvest_excepcion.py` y `tools/reversa_harvest.py` no van en
la imagen (entran por stdin en D.2 y D.3, como `archiva_inertes.py`), pero
el md5 del árbol del server debe incluirlos para que lo que se corre sea lo
que está en master. El respaldo, el hash y la reversa usan **el mismo
conjunto de archivos**: `app/`, `Dockerfile`, `.dockerignore`,
`pyproject.toml`, `uv.lock` y los tres tools. Desde la raíz del checkout:

Cada paso está encadenado con `&&` y **termina con estado distinto de cero
si falla** (`|| { echo FALLO…; false; }`), así que sirve igual línea por
línea o dentro de un `set -e`. No sigas a la línea siguiente después de un
`FALLO`; la reversa del código es restaurar `predeploy-$STAMP/` (mismo
conjunto de archivos que se copia y se verifica) y reconstruir.

```bash
STAMP=$(date -u +%Y%m%d-%H%M); TMP=$(mktemp -d)
ssh goncloud "cd /mnt/data/appdata/orbit && mkdir predeploy-$STAMP && cp -a app Dockerfile .dockerignore pyproject.toml uv.lock tools predeploy-$STAMP/ && echo respaldo predeploy-$STAMP" || { echo "FALLO respaldo"; false; }
git archive --format=tar "$APROBADO" app Dockerfile .dockerignore pyproject.toml uv.lock \
  tools/fabrica_campanas.py tools/harvest_excepcion.py tools/reversa_harvest.py \
  | ssh goncloud 'cd /mnt/data/appdata/orbit && tar -xf -' && echo "copiado $APROBADO" || { echo "FALLO copia"; false; }
git archive --format=tar "$APROBADO" app Dockerfile .dockerignore pyproject.toml uv.lock tools/fabrica_campanas.py tools/harvest_excepcion.py tools/reversa_harvest.py \
  | tar -xf - -C "$TMP" \
  && ( cd "$TMP" && find app tools Dockerfile .dockerignore pyproject.toml uv.lock -type f | sort | xargs md5 -r ) | awk '{print $1, $2}' | sort -k2 > "$TMP/local.md5" \
  && ssh goncloud 'cd /mnt/data/appdata/orbit && find app tools/fabrica_campanas.py tools/harvest_excepcion.py tools/reversa_harvest.py Dockerfile .dockerignore pyproject.toml uv.lock -type f | sort | xargs md5sum' \
     | awk '{print $1, $2}' | sort -k2 > "$TMP/server.md5" \
  && diff -q "$TMP/local.md5" "$TMP/server.md5" >/dev/null \
  && echo "md5 OK: $(wc -l < "$TMP/local.md5") archivos idénticos a $APROBADO" \
  && ssh goncloud 'cd /mnt/data/appdata/orbit && docker compose up -d --no-deps --build app' \
  && echo "build+recreate OK" \
  || { echo "FALLO: md5 distinto o build fallido; NO sigas"; diff "$TMP/local.md5" "$TMP/server.md5" | head; false; }
ssh goncloud 'curl -fsS http://127.0.0.1:8010/health' && echo && ssh goncloud 'docker ps --format "{{.Names}} {{.Status}}" | grep -q "orbit-app-1 Up" && docker ps --format "{{.Names}} {{.Status}}" | grep orbit-app' && echo "health OK" || { echo "FALLO health o contenedor"; false; }
```

Smoke de lectura (F2 visible, sin escribir nada): `/salud` trae, **dentro de
`plataformas.<plataforma>`** (no en la raíz del JSON), el bloque
`harvest_destino` con `resueltos` por procedencia y `saltos_grupo`, y
`/cortes` responde 200:

```bash
ssh goncloud 'curl -fsS http://127.0.0.1:8010/api/dashboard/salud' | python3 -c \
  'import json,sys; d=json.load(sys.stdin); print(json.dumps({k: v.get("harvest_destino") for k, v in d["plataformas"].items()}, indent=1, ensure_ascii=False))'
ssh goncloud 'curl -s -o /dev/null -w "%{http_code}\n" http://127.0.0.1:8010/cortes'
```

Antes de D.2, `resueltos` debe mostrar al grupo 1 por `terna` (su terna
sigue puesta) o por `grupo` si ya era NULL; anótalo: es el «antes» de D.2.

### D.1.5 Verificación de apagado (no es la reversa)

Con los goals del grupo en `shadow`, un ciclo completo **no debe emitir
ninguna mutación de F2 para el grupo 1** (hoy el único grupo; si mañana
hay otro en `live`, el filtro `r.grupo_id = 1` sigue midiendo solo al que
se verifica): ningún job de harvest para sus campañas, ningún intento
`normal` o `hermana` ligado a una decisión suya, ninguna fila nueva en las
bibliotecas (las bibliotecas no llevan grupo en la fila de conteo: si otro
grupo estuviera en vivo, se comparan por `origen`). Este gate mide **mutaciones de
campañas de grupo**, no todo el HTTP del ciclo: la envolvente ya es `live`
para el resto de la cuenta, así que el ciclo sigue haciendo su `GET` de
perfiles y los applies de los goals que ya están en vivo (bids, negativos y
harvests por terna de otras campañas). Conteos antes, un ciclo, conteos
después, los mismos:

```bash
ssh goncloud "$PSQL_READ -c \"SELECT
   (SELECT count(*) FROM harvest_job h JOIN campana_grupo_rol r ON r.ad_entity_id = h.ad_entity_id
     WHERE r.grupo_id = 1) AS jobs_grupo1,
   (SELECT count(*) FROM apply_attempt a JOIN decision d ON d.id = a.decision_id
      JOIN campana_grupo_rol r ON r.ad_entity_id = d.ad_entity_id
     WHERE r.grupo_id = 1 AND a.tipo IN ('normal','hermana')) AS intentos_grupo1,
   (SELECT count(*) FROM apply_attempt a JOIN decision d ON d.id = a.decision_id
      JOIN campana_grupo_rol r ON r.ad_entity_id = d.ad_entity_id
     WHERE r.grupo_id = 1 AND a.tipo = 'hermana') AS hermanas_grupo1,
   (SELECT count(*) FROM keyword_biblioteca) AS kw_biblio,
   (SELECT count(*) FROM negative_biblioteca) AS neg_biblio,
   (SELECT max(id) FROM optimizer_cycle) AS ultimo_ciclo;\""
ssh goncloud 'docker exec orbit-app-1 python -m app.cli cycle --platform amazon_mx 2>&1 | tail -5'
# repetir el SELECT: jobs_grupo1, intentos_grupo1, hermanas_grupo1, kw_biblio y neg_biblio IDÉNTICOS; ultimo_ciclo +1
```

Y como segunda lectura, en `/salud` el ciclo nuevo debe listar las campañas
del grupo 1 saltadas por modo `shadow` (no por `destino_inconsistente` ni
`sin_destino_de_harvest`). Si algún conteo subió, se detiene todo y se lee
el ciclo en `/salud` (motivo del skip) antes de seguir. Lo que sí puede
aparecer: filas `shadow` en `apply_queue` y notas `harvest_destino` en el
ciclo — eso es lectura, no HTTP.

Con esto D.1 cierra: E/D.1 lleva SHA, respaldo, salidas de D.1.3, md5 y
`Recreated`, el cap decidido con su `config_version.id`, y los dos conteos
de D.1.5.

### D.2 Limpiar la terna del grupo 1 (go del dueño)

Objetivo: que el grupo 1 resuelva su destino **por grupo** (rol
`category_exact`) y no por la terna copiada en cada goal. La herramienta es
`tools/harvest_excepcion.py --limpiar-terna`: solo `app_admin`, cero Amazon,
va goal por goal por `goals_write.edita_goal(harvest_limpia_destino=True)`
(bid intacto), y es **reanudable**: un fallo a mitad aborta con el
`goal_id` y lo limpio queda limpio. Entra por stdin al contenedor, como
`archiva_inertes.py`.

```bash
# 1) Dry-run: candidatas, resolución de hoy y de después, huella. Cero escrituras.
ssh goncloud 'docker exec -i orbit-app-1 python - --limpiar-terna --grupo 1' \
  < tools/harvest_excepcion.py

# 2) Go del dueño: --esperado = número de candidatas del dry-run, --huella la del dry-run.
ssh goncloud 'docker exec -i orbit-app-1 python - --limpiar-terna --grupo 1 \
  --acepto-mutacion-real --esperado <N> --huella <H> --go "<literal del dueño>"' \
  < tools/harvest_excepcion.py
```

Verificación (las mismas consultas de D.1.0 paso 3 y del smoke de D.1.4):
los goals `scope = 'campaign'` del grupo 1 con `harvest_campaign_id` y
`harvest_ad_group_id` en NULL y `harvest_default_bid` igual que antes; el
readback del propio tool debe listarlos en bid-solo; `/salud` →
`harvest_destino.resueltos.grupo` incluye al grupo 1 y `saltos_grupo` sin
`destino_inconsistente` para sus campañas. Si vuelves a correr el dry-run,
debe decir «ya limpia» para todas.

**Migración a `harvest_excepcion`: no es masiva.** 241 campañas resuelven
hoy por el goal de plataforma y solo 4 han cosechado alguna vez; el resto
sigue por la terna vigente con `migracion_pendiente`, que es un estado
legítimo. Se migran solo las que el dueño decida (candidatas naturales: esas
4). Si decide migrar alguna, es una corrida por campaña, con su propio go:

```bash
# Dry-run
ssh goncloud 'docker exec -i orbit-app-1 python - --migrar --plataforma amazon_mx \
  --campana <external_id origen> --destino-campana <external_id> --destino-ad-group <external_id>' \
  < tools/harvest_excepcion.py
# Go (misma ceremonia: --acepto-mutacion-real --esperado 1 --huella <H> --go "<literal>")
```

E/D.2 declara: goals limpiados con ids, `config`/`salud` antes y después,
filas de `harvest_excepcion` creadas (si alguna) con su `go_literal`, y
cuántas campañas quedan en `migracion_pendiente` a propósito.

### D.3 Primer harvest de grupo en vivo y ensayo de reversa

Dos gos separados del dueño. Las cinco campañas del grupo 1
(`kit_arras | Personalizado`, nacidas el 2026-09-09) cumplieron los diez
días mínimos de datos el 2026-09-19 (regla 6; fabrica-01 Tarea 11 paso 4),
y `cortes-ui-01` 1.2 ya está cerrada. El harvest con hermanas aparecerá
solo después de encender el grupo y de que el motor lo proponga y aplique
por el ciclo natural; no se fuerza para el ensayo.

Orden de ejecución:

El preflight del 2026-09-23 confirmó cinco goals `shadow`, cap 2/2 y ningún
job F2 histórico con IDs de hermanas. El dueño aprobó este orden; el primer
go literal para encender y el segundo para revertir siguen siendo autorizaciones
separadas. La reversa ya está implementada y probada antes del encendido,
según la regla 7. Evidencia: `docs/evidencia/fabrica-02/D.3/preflight.md`.

1. **Encender el grupo a `live`** (go 1) con `tools/goals_modo_grupo.py`
   (PR #283: `mode` entra a `goals_write.edita_goal` con validación pura y
   regla post-lectura; el tool va goal por goal, reanudable, solo
   `app_admin`, cero Amazon; entra por stdin como los demás). Precondición:
   el PR #283 mergeado y desplegado (rebuild del contenedor). La envolvente
   `ads_optimizer_mode` solo se muestra: el modo efectivo es el meet.

   ```bash
   # Dry-run: candidatas (los goals scope=campaign del grupo que no están ya en live),
   # envolvente vigente y huella del conjunto. Cero escrituras.
   ssh goncloud 'docker exec -i orbit-app-1 python - --grupo 1 --mode live' \
     < tools/goals_modo_grupo.py
   # Go 1 del dueño: --esperado = candidatas del dry-run, --huella la del dry-run.
   ssh goncloud 'docker exec -i orbit-app-1 python - --grupo 1 --mode live \
     --acepto-mutacion-real --esperado <N> --huella <H> --go "<literal del dueño>"' \
     < tools/goals_modo_grupo.py
   ```

   Readback: el propio tool imprime el `mode` **leído** por goal y el modo
   efectivo; además la consulta de D.1.0 paso 3 debe mostrar `live` en los
   cinco. **Kill switch** (sin ceremonia, goal por goal, funciona también en
   bid-solo post-D.2):

   ```bash
   ssh goncloud 'docker exec orbit-app-1 python -m app.cli goals set <goal_id> --mode shadow'
   ```

   `live` habilita bids inmediatos y cortes `pause`, `negative` y `harvest`,
   cada uno con su cuota diaria vigente en `config_version`. El cap de
   harvest no limita los otros tres. Tras apagar, comprobar la cola y los
   jobs: las filas aun no reclamadas se descartan al barrerlas; un job de
   harvest en vuelo queda detenido y requiere inspeccion antes de reactivar
   el goal. Si el valor ya fue aplicado y solo falta higiene de hermanas,
   el job cierra `done` con las hermanas pendientes y alerta, sin nuevos
   POST. Un negative en `applying` aun puede confirmarse por LIST, pero no
   reintenta POST. El apagado no revierte mutaciones confirmadas.

2. **Seguir el primer harvest natural hasta `done`** (sin forzar `/run`:
   espera el ciclo del cron). Evidencia: `harvest_job` con `fase` pasando
   por `hermanas_negadas`, `external_ids.hermanas_objetivo` con las
   hermanas del roster, keyword en la exacta por readback, negativos en las
   hermanas por LIST, fila en `keyword_biblioteca`, ledger `normal` +
   `hermana` sellado con `quota_cobrada = false` en las hermanas, y
   `/cortes` mostrando `destino` y `hermanas` en el renglón antes de vencer
   el veto.
3. **Ensayo de reversa sobre ese job** (go 2, aparte): dry-run primero,
   cero HTTP; luego la mutación real con la ceremonia completa. Orden
   canónico keyword → hermanas propias → origen, readback entre deletes,
   stop al primer fallo, reanudación sin repetir.

   ```bash
   # Dry-run: plan + huella sobre los pasos pendientes, cero HTTP.
   ssh goncloud 'docker exec -i orbit-app-1 python - --job <id harvest_job done>' \
     < tools/reversa_harvest.py
   # Go 2 del dueño.
   ssh goncloud 'docker exec -i orbit-app-1 python - --job <id> \
     --acepto-mutacion-real --esperado <N> --huella <H> --go "<literal del dueño>"' \
     < tools/reversa_harvest.py
   ```

   Verificar con ids reales: readback `ARCHIVED`/ausente de la keyword y de
   cada negativo propio, ledger `reversa` con `quota_cobrada = false`, y que
   nada ajeno se tocó (negativos adoptados —`creada = false`— intactos).

E/D.3 lleva los dos go literales, ids reales, ledger y readbacks de la
reversa y del primer harvest. Con D.3 cierran en el tracker `AUTO-02` y
`ORBIT 17 — Harvest por grupo (FABRICA 02)`.

## BIDS 02 D.1 — despliegue del motor + fraccion US 0.8

Despliega la seccion 2 (T.1, P.3a, M.1 a M.5, P.3b, P.5) y escribe la
fraccion de margen de US en 0.8. Corre antes de las 08:40 UTC del dia D,
cuando claw lo encarga tras el merge del PR de codigo. No cambia el cron.
Scripts en `docs/evidencia/bids-02/ejecucion/D.1/`, patron S.3. Orden:

```bash
cd ~/dev/goncloud-Orbit
bash docs/evidencia/bids-02/ejecucion/D.1/ensayo.sh
bash docs/evidencia/bids-02/ejecucion/D.1/fraccion.sh                          # simulacro: no escribe
bash docs/evidencia/bids-02/ejecucion/D.1/fraccion.sh --acepto-mutacion-real   # escribe 0.8, ANTES de desplegar
bash docs/evidencia/bids-02/ejecucion/D.1/desplegar.sh <sha-de-origin/master>
bash docs/evidencia/bids-02/ejecucion/D.1/checklist.sh <sello>                 # despues del ciclo de las 08:40 UTC
```

`fraccion.sh` simula por omision y escribe solo con
`--acepto-mutacion-real`, por la ruta `POST
/api/ads-optimizer/settings/amazon_us` con `base_config_version_id` de la
vigente y cuerpo `margen.habilitado=true, fraccion=0.8`. El token de
escritura no sale del servidor ni se imprime. Con 409 relee el id y repite
una vez; un 422 con "edicion vacia" significa que la fraccion ya era 0.8.
Corre antes de `desplegar.sh` porque el codigo anterior camina al target
nuevo a 0.5 por ciclo: escribirla antes no produce ningun salto.

`desplegar.sh` aplica las migraciones BIDS 02 del SHA no aplicadas (0060
de la seccion 1 si sigue pendiente, 0063 de T.1) y trae, ademas de las
cinco guardas de la guia, tres propias que abortan antes de tocar nada:
la ultima `config_version` no trae `ads_bid_politica_amazon_mx` ni
`ads_bid_politica_amazon_us`; la consulta de "Comprueba" de T.1 (`select
procedencia, count(*) from target_acos_ciclo group by 1`) no trae
`cache_estado` ni `default`; y `ads_target_fraccion_margen_amazon_us` es
0.8. La guarda 5 de la guia (instalar lineas de cron) no aplica: D.1 no
instala lineas, solo verifica en lectura que las del ciclo siguen.

`checklist.sh` (solo lectura, salidas 0/1/3/4 del patron S.3) verifica
`/health`, `/keywords-danadas` y `/ruido` en 200, las vistas
`v_hoja_activa` y `v_cambio_bid`, la clave ausente (`f|f`), la fraccion
0.8, y el primer ciclo posterior de cada plataforma: sin `failed`, sin
ninguna `decision` con `kind = 'bid'`, con `politica_apagada` en `notes`
e imprime sus conteos de `pause`, `negative` y `harvest` junto a los del
ciclo anterior. Ese ciclo es el de las 08:40 UTC del dia de D.1.

CONSECUENCIA (cambio 6 del paso). Despues de D.1 el motor no mueve ningun
bid hasta X.1: ese es el estado seguro. `rollback.sh` regresa el motor
anterior, que vuelve a recortar, y NO regresa la fraccion: 0.8 es la
decision D1 y vale tambien con el codigo anterior. Si una plataforma trae
la clave de politica, X.1 ya corrio y `rollback.sh` corre primero
`docs/evidencia/bids-02/ejecucion/X.1/apagar.sh`, que la quita (el codigo
anterior falla cerrado con `niveles_v3`); sin ese script a la mano,
aborta antes de tocar nada.

Las salidas de los cinco scripts van en el PR de cierre de la seccion 2
(rama `bids-02/s2-cierre`).

## BIDS 02 D.2 — despliegue de ver la campana + dos lineas de cron

Despliega la seccion 3 (V.1, V.2, P.1, P.2a, V.4): config de campana,
reporte por placement, pantalla de dinero y avisos diarios. Corre en
cuanto claw lo encarga tras el merge del PR de codigo. Instala dos
lineas de cron: la de `--placements` DENTRO del bloque Orbit (tras la
de `--productos`, porque el instalador de ORBIT 03 borra toda linea
suelta con `app.cli ingest`) y la de `avisos-campana` SUELTA al final.
Scripts en `docs/evidencia/bids-02/ejecucion/D.2/`, patron D.1. Orden:

```bash
cd ~/dev/goncloud-Orbit
bash docs/evidencia/bids-02/ejecucion/D.2/ensayo.sh
bash docs/evidencia/bids-02/ejecucion/D.2/desplegar.sh <sha-de-origin/master>
bash docs/evidencia/bids-02/ejecucion/D.2/checklist.sh <sello>   # despues del sync de las 06:45 UTC y del reporte de las 07:25 UTC
```

`desplegar.sh` aplica las migraciones BIDS 02 del SHA no aplicadas (0061
y 0062 de la seccion 3; 0060 de la seccion 1 y 0063 de T.1 si siguen
pendientes) y trae, ademas de las cinco guardas de la guia, dos propias
que abortan antes de tocar nada: el SHA trae `app/cli_bids.py` con
`avisos-campana` registrado y `app/ads/placements.py`, y `docs/DEPLOY.md`
del SHA trae exactamente las dos lineas de cron (`git show
<sha>:docs/DEPLOY.md | grep -E '^[0-9].*(--placements|avisos-campana)'`;
el ancla `^[0-9]` deja fuera la fila de la tabla de crons). La guarda 5
de la guia (instalar lineas de cron): respalda el crontab de `gon`,
calcula las dos lineas en el paso 1c e instala en el 7b, tras el health
del contenedor nuevo (instalar antes dejaria las lineas invocando
comandos que la imagen vieja no tiene si un paso posterior aborta). El
diff verificado trae solo las previstas; si trae otra cosa, aborta sin
tocar nada. El respaldo queda en
`/mnt/data/appdata/orbit/backups/crontab-gon-pre-d2-<sello>.txt` para
`rollback.sh` (si desplegar no llego a 7b, no hay respaldo y el
rollback salta el paso cron: el crontab quedo intacto).

`checklist.sh` (solo lectura, salidas 0/1/3/4 del patron S.3) verifica
`/health` en 200, la vista `v_campana_config_vigente` y las tablas de la
0061 y la 0062, y sale 3 hasta que corren el sync de las 06:45 UTC y el
reporte de las 07:25 UTC posteriores al arranque del contenedor nuevo.
Tras el sync: ninguna campana `ENABLED` sin fila en la vista, en cada
mercado. Tras el reporte: `ads_placement_observation` con filas,
`/donde-poner-el-dinero` en 200 en MX y US, y `por_ubicacion` y
`por_campana` con filas en los dos mercados.

CONSECUENCIA. `rollback.sh` restaura primero el crontab del respaldo
pre-d2 (quita exactamente lo instalado), luego el codigo de
`predeploy-<sello>` y al final las reversas de
`aplicadas-<sello>.txt` en orden inverso. Las reversas dropean las
tablas 0061/0062 con sus filas: son observaciones re-derivables (el
siguiente sync y el siguiente reporte las vuelven a escribir) y el
codigo anterior no las lee.

Las salidas de los cuatro scripts van en el PR de cierre de la seccion 3
(rama `bids-02/s3-cierre`).

## BIDS 02 D.3 — despliegue de los ajustes del dueno (sin cron)

Despliega la seccion 4 (V.3, P.2b): ajustes de campana del dueno con su
regreso, botones y avisos en la tabla por campana. Corre en cuanto claw
lo encarga tras el merge del PR de codigo, despues de D.2 (la vista
previa y los botones leen la config vigente que dejo la seccion 3). No
cambia el cron: no respalda, calcula ni instala lineas. Scripts en
`docs/evidencia/bids-02/ejecucion/D.3/`, patron D.2. Orden:

```bash
cd ~/dev/goncloud-Orbit
bash docs/evidencia/bids-02/ejecucion/D.3/ensayo.sh
bash docs/evidencia/bids-02/ejecucion/D.3/desplegar.sh <sha-de-origin/master>
bash docs/evidencia/bids-02/ejecucion/D.3/checklist.sh <sello>
```

`desplegar.sh` aplica las migraciones BIDS 02 del SHA no aplicadas (0067
de la seccion 4; las de otra seccion si siguen pendientes) y trae, ademas
de las cinco guardas de la guia, sus propias que abortan antes de tocar
nada: el SHA trae `migrations/0067_bids02_campana_ajuste.sql`,
`app/campana_ajustes.py`, `app/static/js/dinero.js` y
`MUTATION_REQUEST_TYPES` con `PUT /sp/campaigns`.

`checklist.sh` (solo lectura, salidas 0/1/4 del patron S.3, sin gates
temporales: todo se mide contra lo que ya dejo D.2) verifica `/health`
en 200, que `campana_ajuste` existe y esta vacia, que la vista previa de
un ajuste de clase sellada sobre una campana `ENABLED` responde 200 y
deja el conteo en 0, que `/donde-poner-el-dinero` responde 200 en MX y
US con al menos un boton `data-ajuste-clase` de cada clase sellada, e
imprime si `MUTATION_REQUEST_TYPES` trae `PUT /sp/campaigns` (FALLA si
no lo trae).

CONSECUENCIA. `rollback.sh` restaura el codigo de `predeploy-<sello>` y
aplica las reversas de `aplicadas-<sello>.txt` en orden inverso. La
reversa de la 0067 dropea `campana_ajuste` con sus filas y revoca el
`INSERT` sobre la observacion de V.1: un ajuste confirmado vive tambien
en Amazon y en la observacion de configuracion que sello el readback
(re-derivable), y el codigo anterior no lee la tabla.

Las salidas de los cuatro scripts van en el PR de cierre de la seccion 4
(rama `bids-02/s4-cierre`).

## BIDS 02 D.4 — despliegue del impulso, los productos y el retiro (con cron)

Despliega la seccion 5 (I.1 a I.5, P.4, E.1): grupos de dos en
`shadow`, impulso con tope y plazo, vigia diario, retiro de bolsas con
su reposicion, pantalla de productos sin clics y botones de retiro.
Corre en cuanto claw lo encarga tras el merge del PR de codigo,
despues de D.3. Instala UNA linea de cron: la suelta de
`impulso-vigia` (08:20, 10:20, 13:20 y 16:20 UTC, antes del ciclo de esa
hora; el de las 10:20 corre antes del reintento de ingesta de las 10:40).
Scripts en
`docs/evidencia/bids-02/ejecucion/D.4/`, patron D.2 (cron) + D.3
(pasos). Orden:

```bash
cd ~/dev/goncloud-Orbit
bash docs/evidencia/bids-02/ejecucion/D.4/ensayo.sh
bash docs/evidencia/bids-02/ejecucion/D.4/desplegar.sh <sha-de-origin/master>
bash docs/evidencia/bids-02/ejecucion/D.4/checklist.sh <sello>
```

`desplegar.sh` aplica las migraciones BIDS 02 del SHA no aplicadas
(0064, 0065 y 0066 de la seccion 5; las de otra seccion si siguen
pendientes) y trae, ademas de las cinco guardas de la guia, sus
propias que abortan antes de tocar nada: el SHA trae
`migrations/0064_bids02_grupo_tipo.sql`,
`migrations/0065_bids02_impulso.sql`,
`migrations/0066_bids02_retiro_anuncios.sql`, `app/impulso_io.py`,
`app/retiro_anuncios.py`, `app/static/js/productos.js`,
`app/cli_bids.py` con `impulso-vigia` registrado,
`MUTATION_REQUEST_TYPES` con `PUT /sp/productAds` y la linea de
`impulso-vigia` en este `docs/DEPLOY.md`. Antes de instalar el cron
corre el vigia una vez con la imagen nueva (paso 7v): si no sale 0 o
`impulso_lectura` trae alguna fila despues, aborta sin instalar la
linea.

`checklist.sh` (solo lectura, salidas 0/1/4 del patron S.3, sin gates
temporales) verifica `/health` en 200, que `impulso`,
`impulso_lectura`, `anuncio_retiro` y `anuncio_reposicion` existen y
estan vacias, que `/productos-sin-clics` responde 200 en MX y US, que
el crontab de `gon` trae UNA linea `impulso-vigia`, que la vista
previa del impulso con un candidato de
`GET /api/dashboard/productos-sin-clics` responde 200 y deja iguales
los conteos de `fabrica_lote` e `impulso`, e imprime si
`MUTATION_REQUEST_TYPES` trae `PUT /sp/productAds` (FALLA si no lo
trae).

CONSECUENCIA. `rollback.sh` quita SOLO la linea de `impulso-vigia` del
crontab actual de `gon` (comparacion por texto exacto; el respaldo de
`$SRV/backups/crontab-gon-pre-d4-<sello>.txt` queda como evidencia),
restaura el codigo de `predeploy-<sello>` y aplica las reversas de
`aplicadas-<sello>.txt` en orden inverso. Las reversas de la 0065 y la
0066 ABORTAN si `impulso` o `anuncio_retiro` ya tienen una fila: un
impulso lanzado vive tambien en Amazon (campanas creadas) y sin fila
se pierde su tope, su vigia y su regreso; despues del primer
lanzamiento, un problema se corrige hacia adelante.

Las salidas de los cuatro scripts van en el PR de cierre de la seccion 5
(rama `bids-02/s5-cierre`).

## BIDS 02 D.5 — despliegue de la pantalla de busquedas (sin migracion ni cron)

Despliega la seccion 6 (P.6): la pantalla «Búsquedas que gastan sin
vender», solo lectura (contrato `app/pantalla_busquedas.py`, ruta
delgada `/busquedas-sin-venta` y su plantilla). Corre tras el merge
del PR de codigo, despues de D.4. NO lleva migracion (la pantalla lee
tablas que ya existen) y NO instala ninguna linea de cron: el
crontab no se toca en ningun paso. Scripts en
`docs/evidencia/bids-02/ejecucion/D.5/`, patron D.4 con cinco
aflojaduras (sin paso de migraciones, sin cron, backup de esquema
conservado, guardas propias por grep de texto, y el cierre reducido
a build, recrear y health). Orden:

```bash
cd ~/dev/goncloud-Orbit
bash docs/evidencia/bids-02/ejecucion/D.5/ensayo.sh
bash docs/evidencia/bids-02/ejecucion/D.5/desplegar.sh <sha-de-origin/master>
bash docs/evidencia/bids-02/ejecucion/D.5/checklist.sh <sello>
```

Antes del ensayo: el arbol desde el que se corre necesita su `.venv`
(`uv sync` una vez por worktree; sin el, el ensayo muere con
`ModuleNotFoundError: psycopg`) y, en local, `ORBIT_TEST_DSN`
apuntando al cluster de pruebas (5433), no al 5432 muerto.

El ensayo comprueba que ninguna migracion BIDS 02 sigue pendiente
(aborta si alguna lo esta: la aplica su propio despliegue), las
guardas propias del arbol, y que `lee_busquedas` corre contra el
esquema de prod en los dos mercados. `desplegar.sh` trae, ademas de
las guardas de la guia, sus propias que abortan antes de tocar
nada: el SHA trae `app/pantalla_busquedas.py`,
`app/templates/busquedas_sin_venta.html` y la ruta
`/busquedas-sin-venta` en `app/api_dashboard.py` y en `app/ui.py`
(grep de texto). El paso 6 es build, recrear y health; no hay
paso predeploy que correr ni linea que instalar despues.

`checklist.sh` (solo lectura, salidas 0/1/4 del patron S.3, sin
gates temporales) verifica `/health` en 200, que
`/busquedas-sin-venta` responde 200 en MX y US y trae su frase de
referencia (la de los porcentajes o la de sin referencia), que
`/productos-sin-clics` sigue en 200 en MX y US, y que el conteo de
`search_term_observation` no cambio.

CONSECUENCIA. `rollback.sh` restaura SOLO el codigo de
`predeploy-<sello>`, reconstruye y comprueba health. D.5 no aplico
migraciones ni instalo cron: no hay reversas que aplicar ni
lineas que quitar.

Las salidas de los cuatro scripts van en el PR de cierre de la seccion 6.

## BIDS 02 D.6 y D.7: reversa vigente

La reversa vigente es la del ultimo despliegue, D.7, con
`rollback.sh 20261013-1436` de la carpeta de D.7 en la evidencia
de bids-02. Ese rollback lee su configuracion sin depender de que
el contenedor de la app este arriba y restaura el codigo de
`predeploy-20261013-1436`. D.7 no aplico migraciones ni instalo
linea de cron, asi que su reversa solo mueve codigo. Las reversas de D.4 y D.5 no se reescriben: dejaron de ser la vigente y son evidencia de su despliegue. Leen el DSN del contenedor de la app; si hiciera falta correr una con la app caida, el DSN se toma del `.env` del servidor, como hacen las de D.6 y D.7.

La guia de ensayo de D.7 no es el paso generico. El ensayo pide
el SHA a desplegar como argumento, corre solo con
`ORBIT_SIMULACION=1` y necesita una base local con el esquema
vigente completo como base de partida. Sin eso aborta antes de
tocar nada y eso no es un despliegue frenado.
