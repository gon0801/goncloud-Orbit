# MELI CAMPANAS 01: despliegue de `29925be6`, mapa inicial y ciclo siguiente (2026-12-03)

Bloque D del plan `docs/superpowers/plans/2026-12-03-meli-campanas-01.md`:
despliegue de `29925be61531f1d3040e0214655fb0ed6c180660` en `goncloud`,
migración `0107_meli_campanas_01.sql`, siembra del mapa inicial con el CLI del
Bloque A y comprobación del ciclo siguiente sin esperar al cron de mañana.

**Orbit solo propone.** En esta corrida no se escribió nada en Mercado Libre, no
se encendió ninguna acción automática ni aviso de Telegram, y no se tocó
`bridge` ni `accounting`. El ciclo nuevo solo insertó propuestas en
`meli_ads_propuesta` y su fila replayable en `meli_ads_evaluacion`.

Resultado en una línea: **`== DESPLEGADO` y `== CHECKLIST VERDE` sobre
`29925be6`, `0107` aplicada con su sonda en `t` y los 7 tipos, mapa sembrado
por `meli-campanas-mapa` en `config_version` `79` sin tocar otra clave (el modo
`live` de MELI ADS 01 sigue `live`), y el ciclo siguiente terminó `ok` con `7`
propuestas, `5` cierres, las `5` inclusiones heredadas en `obsoleta` por
`destino_cambio`, `1` prueba abierta (la que paga el presupuesto sin gastar) y
`0` fugas sobre publicaciones en prueba, y un segundo ciclo sobre los mismos
datos no abrió ni cerró nada (evaluación `10`).**

## 0. Base y encuadre

| Dato | Valor |
|---|---|
| Rama | `chore/meli-campanas-01-evidencia-despliegue` |
| Base | `origin/master` = `29925be61531f1d3040e0214655fb0ed6c180660` (el `HEAD` de la rama antes de esta evidencia) |
| SHA desplegado | `29925be61531f1d3040e0214655fb0ed6c180660` |
| SHA previo en producción | `c079d5a78d0156e08615915cf15252b5ac5c91b5` |
| Migración nueva | `migrations/0107_meli_campanas_01.sql` (con `0107_reversa_meli_campanas_01.sql`) |
| Servidor | `goncloud`, `/mnt/data/appdata/orbit`, contenedores `orbit-db-1` y `orbit-app-1` |

### 0.1 Auditoría del conjunto (D.1)

**Auditor:** `claude-code` / **opus**, en la sesión dedicada de solo lectura
`goncloud-orbit-73`, distinta del implementador (`opencode-v2` /
`deepseek-v4.1-flash`) y de la sesión que desplegó. La auditoría se ejecutó
**antes** del despliegue, no después.

| Dato | Valor |
|---|---|
| Modelo auditor | `claude-code` / opus |
| Sesión | `goncloud-orbit-73`, «MeLi Campanas 01 - Auditoria Opus» (solo lectura) |
| Rango auditado | `git diff 143acd98c7cfcd7079074babb0c030686db4468e..29925be61531f1d3040e0214655fb0ed6c180660` (unión completa de PR #845 A+B y PR #846 C) |
| Veredicto | `APROBADA_SIN_P0_P1` — 0 P0/P1 y 13 P2 anotados para seguimiento |
| Fecha y hora del veredicto | `2026-12-03T21:06:55Z`, antes del despliegue de las `21:10Z` |

**Dónde está el registro, para que se pueda rastrear.** El veredicto vive en la
sesión del auditor y se puede releer hoy:

```bash
ao session get goncloud-orbit-73 --transcript 6 --cap 0
```

Esa salida trae la entrada `#83` (`2026-12-03T21:07:11Z`), que es el veredicto
completo con los 13 P2, y la `#81`/`#82`, donde el auditor persistió el reporte
y avisó al coordinador (`goncloud-orbit-62`). En la app queda como
`ao://sessions/goncloud-orbit/goncloud-orbit-73`. El commit auditado es
`29925be6`, el mismo que corre en producción.

Lo que el auditor verificó sobre la unión completa: que el alcance sigue siendo
solo propuestas (cero escritura en Mercado Libre, cero avisos), que `0107` es
segura y su reversa falla sin filas nuevas de los tipos nuevos, que la
persistencia escribe los cierres antes de insertar las aperturas (índice único
parcial), que no hay `float` en los montos, y que `/cortes` usa autoescape y
savepoint propio.

**Los 13 P2 de la auditoría, uno por línea (no bloquean y quedan como
seguimiento):**

1. `ciclo.py:181`: el historial de pruebas no filtra por modo y el diseño dice
   que una prueba cuenta solo en el modo vigente; solo importaría al volver de
   `shadow` a `live`.
2. `campanas.py:279`: `terminar_prueba` no cuenta como pausa para la espera de
   90 días; si una publicación pausada por fin de prueba vende por fuera de los
   anuncios, se propone reactivarla de inmediato.
3. `campanas_cierre.py:79`: las 5 `incluir_publicacion` viejas se cierran como
   `destino_cambio` antes de revisar si el anuncio ya corre (pierde la medición
   de 14 días si se activó antes del primer ciclo con mapa).
4. Cupo de pruebas (`campanas.py:514-543`): divide entre 7 aunque falte un día
   de datos y las pruebas que ya corren no se descuentan hasta que el promedio
   de 7 días las refleja.
5. No está implementada la señal de estructura del §6.5 (grupo alto con más de
   30 anuncios activos); hoy hay unos 15.
6. `politica.py:745`: si el mapa se vuelve ilegible, una `pausar_fuga_30d` de un
   anuncio en prueba se cerraría y reabriría en cada ciclo.
7. Si falla la lectura del historial o de los días de la prueba, se cancela el
   ciclo entero en vez de marcar `historial_no_disponible`.
8. La inclusión y la prueba no guardan el grupo, y el cierre de `mover_campana`
   no revisa el margen: si cruza el corte 40/36 con la propuesta abierta puede
   quedar un movimiento de más.
9. Datos con dos fuentes: el inicio de la prueba se calcula en `ciclo.py:324` y
   en `campanas.py:599`, y la lista de motivos indeterminados existe en dos
   archivos.
10. En `/cortes`, el texto de «mover y activar» dice «Activa esta publicación en
    la campaña X» sin avisar que primero hay que moverla.
11. Falta una prueba de punta a punta del paso exacto del despliegue (abiertas
    viejas más el mapa, por `ejecutar_ciclo_meli_ads`); hoy solo está la prueba
    pura.
12. Un anuncio activo cuya campaña aparece sin estado podría recibir
    `mover_campana`, cuando la matriz pide esperar.
13. Tras el primer ciclo que cree tipos nuevos, la reversa de `0107` ya no se
    podrá aplicar (es lo esperado; hay que ajustar la expectativa del plan D.5).

Nota de conciliación: el auditor citó «75.16 sin gastar contra 38.74 de
referencia» con la foto de aquel momento; el ciclo real midió `38.9100` de gasto
de referencia (sección 7.3). La diferencia no cambia el cupo: en ambos casos da
`1`.

Esta sesión de despliegue añadió además una comprobación en producción que
respalda la auditoría: el segundo ciclo sobre los mismos datos (evaluación `10`)
devolvió `propuestas=0 cierres=0` y no dejó abiertas duplicadas (sección 7.6).

Contexto previo, que se conserva: PR #845 (bloques A y B) se revisó en dos
rondas, con 3 P1 corregidos en `45cdfb1d` y `5e424229` y **APROBADO** en la
ronda 2; PR #846 (bloque C) quedó **APROBADO** sobre `e55dfdff`.

## 1. Estado previo, en `READ ONLY` (`orbit_read`)

Todas las lecturas de este documento se hicieron como `orbit_read` con
`connection.read_only = True`, desde dentro de `orbit-app-1` y con
`ORBIT_DSN_READ` (el rol de solo lectura); ningún `SELECT` de evidencia usó el
rol de escritura.

### 1.1 Propuestas abiertas antes de `0107`

```
id | tipo                | nivel    | entidad       | modo | estado  | abierta_el
11 | incluir_publicacion | item     | MLM1890562805 | live | abierta | 2026-11-29T19:35:43+00
10 | incluir_publicacion | item     | MLM2158744542 | live | abierta | 2026-11-29T19:35:43+00
12 | incluir_publicacion | item     | MLM3249055236 | live | abierta | 2026-11-29T19:35:43+00
13 | incluir_publicacion | item     | MLM3249118014 | live | abierta | 2026-11-29T19:35:43+00
14 | incluir_publicacion | item     | MLM4766746790 | live | abierta | 2026-11-29T19:35:43+00
 9 | pausar_fuga_30d     | item     | MLM2735443771 | live | abierta | 2026-11-29T19:35:43+00
 8 | subir_presupuesto   | campaign | 356150418     | live | abierta | 2026-11-29T19:35:43+00
```

Conteo por estado: `incluir_publicacion` `live` 5 abiertas y `shadow` 5
obsoletas; `pausar_fuga_30d` 1 abierta + 1 obsoleta (`shadow`);
`subir_presupuesto` 1 abierta + 1 obsoleta (`shadow`).

### 1.2 `CHECK` vigente de `meli_ads_propuesta.tipo` (4 tipos)

```
CHECK ((tipo = ANY (ARRAY['subir_presupuesto'::text, 'pausar_fuga_30d'::text,
                          'ajustar_acos_margen'::text, 'incluir_publicacion'::text])))
```

### 1.3 Config vigente antes del mapa

```
id | creada                   | meli_ads_propuestas_modo | ¿meli_campanas?
78 | 2026-11-29T19:35:42+00    | live                     | false
77 | 2026-11-29T11:48:53+00    | shadow                   | false
```

Última evaluación antes del despliegue: `id=8`, `fecha_corte=2026-12-02`,
`decided_at=2026-12-03T13:35:08+00`, `0` propuestas y `0` cierres.

Campañas de la última foto de detalle:

```
356150383 | SCALE_ML_ARRAS     | active | 468.0000
356150418 | CORE_PROFIT_ARRAS  | active | 240.0000
356150422 | NEW_LAUNCH_ARRAS   | paused | 216.0000
357537065 | Hot Sale           | paused | 301.0000
```

## 2. Respaldo de esquema previo a `0107`

```
docker exec orbit-db-1 pg_dump -U orbit -d orbit --schema-only \
  > /mnt/data/appdata/orbit/backups/schema-pre-0107-2026-12-03.sql
chmod 600 ...
```

| Dato | Valor |
|---|---|
| Ruta | `/mnt/data/appdata/orbit/backups/schema-pre-0107-2026-12-03.sql` |
| Tamaño | `766170` bytes |
| Permisos | `-rw-------` (600, `root:root`, como el resto de `backups/`) |
| `sha256` | `508c08e7d885680d0a2127c8a741ffe20e8df3595a52b4a2b833108258e494f3` |
| Contenido | dump de esquema completo (`CREATE TABLE` presentes: 583) |

Además, `desplegar.sh` tomó su propio respaldo `predeploy-20261203-211053`
(esquema + copia de `app/`, `tools/`, `Dockerfile`, `pyproject.toml`,
`uv.lock` y `refresh_estimacion.sh`), comprobado por md5 antes de renombrar el
`.parcial`.

## 3. Despliegue del SHA

Nota operativa (Git Bash en Windows): se hizo `unset OPENCODE_CONFIG_CONTENT`
antes de cada script para evitar `xargs: environment is too large for exec`.

```bash
unset OPENCODE_CONFIG_CONTENT
MOTOR_SHA=29925be61531f1d3040e0214655fb0ed6c180660 bash tools/despliegue/desplegar.sh
MOTOR_SHA=29925be61531f1d3040e0214655fb0ed6c180660 bash tools/despliegue/checklist.sh
```

Salida real de `desplegar.sh` (resumida, sin cortes):

```
== (0) candado y diario
MOTOR_SHA=29925be61531f1d3040e0214655fb0ed6c180660 SHA_PREVIO=c079d5a78d0156e08615915cf15252b5ac5c91b5
== (1) guardas (plazo comun 600s)
guardas libres
== (2) monotonia
== (3) respaldo
respaldo /mnt/data/appdata/orbit/despliegue/predeploy-20261203-211053 completo
== (4) migraciones de la receta ...
ya aplicada: 0076_auto03_peldano_producto.sql
... (0077 a 0106, todas "ya aplicada")
aplicada: 0107_meli_campanas_01.sql
== (5) codigo de 29925be61531f1d3040e0214655fb0ed6c180660
md5 OK: 345 archivos
/mnt/data/appdata/orbit/refresh_estimacion.sh = tools/refresh_estimacion.sh de 29925be6...
imagen construida (el contenedor vivo no se toco)
espero a que orbit-app-1 no tenga procesos app.cli (plazo 600s)
 Container orbit-app-1 Recreated
recreado; /health 200; /mnt/data/appdata/orbit/despliegue/sha = 29925be6...
== (5b) bloque de cron de Orbit
el bloque Orbit ya era el canonico
== (6) interruptores frente a SHA_PREVIO
ninguna clave cambia
== DESPLEGADO 29925be61531f1d3040e0214655fb0ed6c180660 (checklist.sh lo pasa a verificado)
```

| Dato | Valor |
|---|---|
| Respaldo del motor | `despliegue/predeploy-20261203-211053` |
| Migración aplicada | `0107_meli_campanas_01.sql` (dentro de una transacción, `psql -1`) |
| Código | `md5 OK: 345 archivos` contra el `git archive` del SHA |
| Imagen | construida aparte y luego `Recreated`/`Started` (`orbit-app-1` arrancó a las `2026-12-03T21:13:08Z`) |
| `/health` | `200` |
| `despliegue/sha` | `29925be61531f1d3040e0214655fb0ed6c180660` |
| Interruptores | `ninguna clave cambia` |
| Cron | bloque `# === Orbit (` igual al canónico; job `meli-ads:detalle` intacto |
| Diario `despliegue/ultimo.env` | `ESTADO=desplegado` y después `ESTADO=verificado` |

## 4. `0107` aplicada y verificada

Sonda de la cabecera de la migración, medida como `orbit_read` desde dentro de
`orbit-app-1`:

```
sonda_0107_orbit_read
True
```

`pg_get_constraintdef` después de la migración (7 tipos):

```
CHECK ((tipo = ANY (ARRAY['subir_presupuesto'::text, 'pausar_fuga_30d'::text,
  'ajustar_acos_margen'::text, 'incluir_publicacion'::text, 'mover_campana'::text,
  'iniciar_prueba'::text, 'terminar_prueba'::text])))
```

Privilegios que la propia `0107` comprueba, medidos en producción. La tabla
muestra 6 de las 8 comprobaciones del `DO $$`; las otras dos son
`has_sequence_privilege('app_decide', 'meli_ads_propuesta_id_seq', 'USAGE')` y
`has_table_privilege('app_read', 'meli_ads_propuesta', 'UPDATE')`, medidas
también en producción y con el valor que la migración exige (`True` y `False`):

```
decide_insert | decide_update | admin_update | read_select | read_insert | decide_delete
True          | True          | True         | True        | False       | False
```

## 5. Checklist

```
OK    el SHA desplegado (29925be6...) contiene 29925be6...
OK    migracion 0076_auto03_peldano_producto.sql aplicada
...
OK    migracion 0106_meli_ads_01.sql aplicada
OK    migracion 0107_meli_campanas_01.sql aplicada
OK    bloque Orbit igual al canonico
OK    /mnt/data/appdata/orbit/refresh_estimacion.sh es el de tools/
OK    /health 200
== CHECKLIST VERDE 29925be61531f1d3040e0214655fb0ed6c180660
```

Las 33 migraciones de la receta (`0076` a `0107`) dieron `aplicada`.

## 6. Mapa inicial con el CLI del Bloque A

Flags reales dentro del contenedor:

```
usage: python -m app.cli meli-campanas-mapa [-h] --alto ALTO --medio MEDIO
                                            [--corte-sube CORTE_SUBE]
                                            [--corte-baja CORTE_BAJA]
                                            [--actor ACTOR]
```

Comando ejecutado (único camino de escritura del mapa; **nunca** SQL a mano):

```
docker exec orbit-app-1 python -m app.cli meli-campanas-mapa \
  --alto 356150418:4.5 --medio 356150422:6.0 --actor david
mapa: 356150418 / 356150422 (config 79)
```

`config_version` después de la siembra:

```
id | creada                 | label
78 | 2026-11-29T19:35:42+00 | settings UI · david (encendido live autorizado tras shadow verificado) · 2026-11-29 · meli: propuestas MeLi Ads shadow -> live
79 | 2026-12-03T21:16:10+00 | settings UI · david · 2026-12-03 · meli: campanas MeLi ausente -> 356150418 (alto) / 356150422 (medio)
```

`settings -> 'meli_campanas'` en la fila `79`:

```json
{"alto": {"roas": "4.5", "campaign_id": "356150418"},
 "medio": {"roas": "6.0", "campaign_id": "356150422"},
 "corte_baja": "36", "corte_sube": "40"}
```

Comparación clave por clave entre la `78` y la `79`: **solo** `meli_campanas`
cambia (`None` → el objeto de arriba). `meli_ads_propuestas_modo` sigue `live`,
y las otras 72 claves (Amazon MX/US, precios, temporada, envíos, jev,
ubicación, cuotas) quedaron idénticas. El modo `live` de MELI ADS 01 no se
alteró.

## 7. Ciclo siguiente (sin esperar al cron)

```
docker exec orbit-app-1 python -m app.cli meli-ads-evaluar
== Propuestas de Mercado Libre Ads (modo live) ==
fecha_corte=2026-12-02 evaluacion_id=9
propuestas=7 cierres=5 mediciones_14d=0
```

### 7.1 La corrida termina `ok`

`meli_ads_evaluacion` `id=9`: `fecha_corte=2026-12-02`,
`decided_at=2026-12-03T21:16:31+00`, `modo=live`, `politica=meli_ads_v1`,
`resultado.propuestas` = 7, `resultado.cierres` = 5, sin `abstiene` (el CLI
devolvió `exit=0`; con una abstención no se escribe fila de evaluación).

### 7.2 Las inclusiones heredadas pasan a `obsoleta` y se reabren con su campaña

Las 5 `incluir_publicacion` abiertas antes del despliegue (`id` 10 a 14)
cerraron en el mismo ciclo con `cierre_motivo=destino_cambio` a las
`2026-12-03T21:16:31+00`:

```
10 | MLM2158744542 | obsoleta | destino_cambio
11 | MLM1890562805 | obsoleta | destino_cambio
12 | MLM3249055236 | obsoleta | destino_cambio
13 | MLM3249118014 | obsoleta | destino_cambio
14 | MLM4766746790 | obsoleta | destino_cambio
```

Se reabrieron con su campaña destino las del grupo alto (`CORE_PROFIT_ARRAS`,
`356150418`), que está activa:

```
17 | incluir_publicacion | MLM1890562805 | CORE_PROFIT_ARRAS | evaluacion 9
16 | incluir_publicacion | MLM2158744542 | CORE_PROFIT_ARRAS | evaluacion 9
18 | incluir_publicacion | MLM4766746790 | CORE_PROFIT_ARRAS | evaluacion 9
19 | incluir_publicacion | MLM4761545076 | CORE_PROFIT_ARRAS | evaluacion 9
20 | incluir_publicacion | MLM4735255462 | CORE_PROFIT_ARRAS | evaluacion 9
```

Las de grupo medio (`MLM3249055236`, `MLM3249118014`) **quedan esperando**: su
motivo es `campana_destino_no_activa`, porque `NEW_LAUNCH_ARRAS` (`356150422`)
está `paused`. Los dos huecos que dejaron las heredadas de grupo medio los
ocuparon dos publicaciones de margen alto que ya eran elegibles
(`MLM4761545076` y `MLM4735255462`), dentro del tope de 5 abiertas.

Cada propuesta explica su campaña en lenguaje llano, con `contexto.campana` y
`contexto.campana_id`; ejemplo real de la `17`:

```
Activar publicacion: Arras Matrimoniales Baño Plata .999 Troqueladas Set Boda
Publicacion activa con stock 24 y margen 49.2382 %: 3 ordenes en 90 dias y sin
publicidad. Va a la campana CORE_PROFIT_ARRAS.
```

También abrió `1` `mover_campana`:

```
15 | mover_campana | MLM4761614056 | NEW_LAUNCH_ARRAS -> CORE_PROFIT_ARRAS
   "Corre en NEW_LAUNCH_ARRAS y su margen de 51.8855 % la pone en CORE_PROFIT_ARRAS."
```

### 7.3 A lo sumo las pruebas que paga el presupuesto sin gastar

Números reproducidos con `orbit_read` sobre la misma foto de datos del ciclo:

| Insumo | Valor |
|---|---|
| Gasto de referencia (mediana de `cost` de `(anuncio, día)` con `prints > 0`, 60 días cerrados `2026-10-04..2026-12-02`, 569 filas) | `38.9100` MXN |
| Presupuesto de campañas activas (`SCALE_ML_ARRAS` 468 + `CORE_PROFIT_ARRAS` 240) | `708.0000` MXN |
| Gasto de los 7 días cerrados (`2026-11-26..2026-12-02`) de esas campañas | `4429.8700` MXN |
| Gasto promedio diario | `632.8386` MXN |
| Presupuesto sin gastar | `708 - 4429.87/7 = 75.1614` MXN |
| Cupo por presupuesto | `floor(75.1614 / 38.91) = 1` |
| Pruebas ya abiertas al evaluar | `0` |
| Cupo final (`min(3, 1) - 0`) | `1` |

Resultado: **exactamente `1`** `iniciar_prueba` abierta, la que paga el
presupuesto sin gastar:

```
21 | iniciar_prueba | MLM2727363007 | CORE_PROFIT_ARRAS | gasto_referencia_dia=38.9100
   "No vendio en 90 dias, tiene stock 363 y margen 59.2161 %: hay presupuesto sin usar."
```

El resto de las publicaciones sin ventas quedó con `sin_presupuesto_libre`, que
es el motivo correcto con `libre = 75.16` y `gasto_ref = 38.91`.

### 7.4 Ninguna `pausar_fuga_30d` sobre una publicación en prueba

```
fuga_id | entidad       | estado  | pruebas_abiertas_de_esa_publicacion
9       | MLM2735443771 | abierta | 0
```

La única fuga abierta (`id=9`, de la evaluación `4`) es sobre una publicación
que **no** está en prueba. La publicación en prueba (`MLM2727363007`) no tiene
ninguna `pausar_fuga_30d` abierta.

### 7.5 `/cortes` dice la campaña y Amazon sigue intacto

```
/cortes                  -> HTTP 200 (218105 bytes)
/api/dashboard/cortes    -> HTTP 200 (41299 bytes)
/api/dashboard/chrome    -> HTTP 200 (369 bytes)
/health                  -> HTTP 200 (15 bytes)
```

Textos reales extraídos del HTML servido por `/cortes`:

```
NEW_LAUNCH_ARRAS está pausada: actívala con ROAS 6 para que Orbit pueda mandar publicaciones ahí.
Activa esta publicación en la campaña CORE_PROFIT_ARRAS
Pásala de NEW_LAUNCH_ARRAS a CORE_PROFIT_ARRAS
Pruébala en CORE_PROFIT_ARRAS: no ha vendido y hay presupuesto sin usar
```

`/api/dashboard/chrome`:

```json
{"propuestas":{"live":0,"shadow":0,"meli":9},
 "plataformas":{"amazon_us":{"watermark":"2026-12-02","ultimo_ciclo":{"mode":"live","status":"done","started_at":"2026-12-03T09:40:03+00:00","decisions_count":0}},
                "amazon_mx":{"watermark":"2026-12-02","ultimo_ciclo":{"mode":"live","status":"done","started_at":"2026-12-03T09:41:02+00:00","decisions_count":1}}}}
```

Amazon intacto, medido después del despliegue (`21:10` UTC):

| Consulta | Resultado |
|---|---|
| `decision` con `decided_at >= 2026-12-03 21:00+00` | `0` decisiones |
| `apply_queue` con `encolado_at >= 2026-12-03 21:00+00` | `0` filas |
| `apply_queue` por estado | `applied 20`, `discarded 66`, `vetoed 4` (sin cambios) |
| Ciclos Amazon de hoy | `amazon_us` `09:40:03Z` `done`, 0 decisiones; `amazon_mx` `09:41:02Z` `done`, 1 decisión (previos al despliegue) |

### 7.6 Segundo ciclo: idempotencia

Se corrió `meli-ads-evaluar` una segunda vez sobre los mismos datos para
comprobar que el ciclo se puede repetir sin duplicar propuestas ni cerrar lo que
acaba de abrir:

```
== Propuestas de Mercado Libre Ads (modo live) ==
fecha_corte=2026-12-02 evaluacion_id=10
propuestas=0 cierres=0 mediciones_14d=0
exit=0
```

| Comprobación | Resultado |
|---|---|
| Evaluación `9` / `10` | `7` propuestas y `5` cierres / `0` y `0` |
| Abiertas después de la `10` | `incluir_publicacion` 5, `iniciar_prueba` 1, `mover_campana` 1, `pausar_fuga_30d` 1, `subir_presupuesto` 1 |
| Abiertas duplicadas por `(tipo, nivel, entidad, modo)` | `0` filas |

Esto también respalda el punto de la auditoría sobre el índice único parcial:
los cierres se escriben antes que las aperturas y una reapertura del mismo ciclo
no choca.

## 8. Sin escritura a Mercado Libre y sin avisos

- El ciclo solo insertó en `meli_ads_evaluacion` (`id=9`) y en
  `meli_ads_propuesta` (cierres y aperturas), más los `UPDATE` de cierre.
- Cero llamadas de escritura a Product Ads: el cliente de MeLi es de solo
  lectura y esta corrida no salió a la red (el ciclo lee de Orbit).
- Cero avisos de Telegram por propuestas: el único job de cron (`35 13 * * *`,
  línea 84 del crontab de `gon`) sigue igual y `cron-avisa` solo reporta fallos
  técnicos del cron.
- La última ingesta de detalle sigue siendo la del cron
  (`meli_ads_detalle`, `ok=true`, `2026-12-03T13:35:07+00`, `166` filas).

## 9. Rollback

No se ejecutó: ninguna comprobación crítica falló. Si hiciera falta, esto es lo
que pasa de verdad, en este orden:

> **Expectativa corregida (MELI CAMPANAS 02, detalle 13).** Después del primer
> ciclo que cree un tipo nuevo, la reversa de `0107` ya no se puede aplicar y
> **eso es lo esperado**: la marcha atrás es solo de código con
> `rollback.sh` y el `CHECK` ampliado se queda. El código anterior es
> compatible con ese `CHECK` (no crea esos tipos) y deja abiertas, sin
> tocarlas, las propuestas de tipos que no conoce. Lo que sigue describe ese
> estado tal como quedó en la corrida.

1. `MOTOR_SHA=29925be61531f1d3040e0214655fb0ed6c180660 bash tools/despliegue/rollback.sh`
   restaura el código (con rebuild y `/health`), el bloque de cron, los
   interruptores anotados y `despliegue/sha` a `c079d5a7`. **Pero además
   `revierte` (`tools/despliegue/comun.sh`, bloque «migraciones (orden inverso)»)
   intenta aplicar la reversa de cada migración anotada en `ultimo.env`, aquí
   `0107_reversa_meli_campanas_01.sql`.** Como el ciclo creó filas de
   `mover_campana` (id `15`) e `iniciar_prueba` (id `21`) —y **no** de
   `terminar_prueba`, que no existe en esta corrida—, la reversa hace
   `RAISE EXCEPTION` a propósito y **no** revierte el esquema.
2. Por eso `rollback.sh` termina con
   `== ROLLBACK INCOMPLETO ... pendiente: reversa:0107_meli_campanas_01.sql`,
   sale con código `2` y deja `ESTADO=rollback_incompleto`. Con ese estado,
   `desplegar.sh` (`tools/despliegue/desplegar.sh:110`) **se niega a desplegar
   cualquier `MOTOR_SHA`** con `ABORTA: reversa pendiente...`. Quien siga este
   procedimiento en un incidente se encuentra los despliegues congelados sin
   esperarlo, así que hay que contarlo antes, no descubrirlo a mitad.
3. Salir de `rollback_incompleto` requiere la **decisión del dueño**, como dice
   `docs/DEPLOY.md`: la reversa de esquema no puede correr mientras existan
   propuestas de los tipos nuevos (no se borran filas: la historia de propuestas
   es inmutable). Las salidas son dejar `0107` aplicada y cerrar el diario con la
   reversa de la migración como pendiente asumido, o esperar a que el dueño
   decida qué pasa con esas propuestas.
4. El esquema no bloquea el rollback de código: el código previo (`c079d5a7`)
   **convive con el `CHECK` de 7 tipos**. Frente a un `tipo` que no conoce,
   `_aplicada` devuelve `(False, "", {})` (no lo da por aplicado) y solo
   `_condicion_sigue` devuelve `None`; el efecto es el mismo, la propuesta se
   queda abierta y no se cierra por accidente. `etiqueta` cae a un texto
   humanizado para códigos sin entrada.
5. El mapa, si hiciera falta deshacerlo, se revierte por el CLI
   (`meli-campanas-mapa`), nunca con SQL a mano. Ojo: **tras `rollback.sh` ese
   CLI ya no existe**, porque el código previo (`c079d5a7`) es anterior a MELI
   CAMPANAS 01. El mapa no se pierde ni se corrompe: `proxima_config` parte de
   `nuevo = dict(actual)` (copia la configuración completa) y conserva
   `meli_campanas` intacto; solo queda sin escritor propio hasta volver a
   desplegar el SHA con el CLI.

## 10. Consultas de la evidencia (reproducibles)

Todas se corrieron como `orbit_read` con `read_only = True` desde
`orbit-app-1`, con `ORBIT_DSN_READ`:

```sql
-- estado previo
SELECT id, tipo, nivel, entidad_id, modo, estado, abierta_el
  FROM meli_ads_propuesta WHERE estado = 'abierta' ORDER BY tipo, entidad_id;
SELECT pg_get_constraintdef(oid) FROM pg_constraint
 WHERE conrelid = 'public.meli_ads_propuesta'::regclass
   AND conname = 'meli_ads_propuesta_tipo_check';
SELECT id, settings -> 'meli_ads_propuestas_modo', settings -> 'meli_campanas'
  FROM config_version ORDER BY id DESC LIMIT 3;

-- sonda de 0107
SELECT pg_get_constraintdef(oid) LIKE '%mover_campana%'
   AND pg_get_constraintdef(oid) LIKE '%iniciar_prueba%'
   AND pg_get_constraintdef(oid) LIKE '%terminar_prueba%'
  FROM pg_constraint
 WHERE conrelid = 'public.meli_ads_propuesta'::regclass
   AND conname = 'meli_ads_propuesta_tipo_check';

-- ciclo
SELECT id, fecha_corte, decided_at, modo, politica,
       jsonb_array_length(resultado -> 'propuestas'),
       jsonb_array_length(resultado -> 'cierres')
  FROM meli_ads_evaluacion WHERE id = 9;
SELECT tipo, modo, estado, count(*) FROM meli_ads_propuesta
 GROUP BY tipo, modo, estado ORDER BY tipo, modo, estado;

-- cupo de pruebas
SELECT round((percentile_cont(0.5) WITHIN GROUP (ORDER BY cost))::numeric, 4), count(*)
  FROM v_meli_ads_anuncio_latest
 WHERE metric_date BETWEEN DATE '2026-10-04' AND DATE '2026-12-02'
   AND prints IS NOT NULL AND prints > 0 AND cost IS NOT NULL;
SELECT sum(budget) FROM v_meli_ads_campana_estado_actual WHERE status = 'active';
SELECT sum(l.cost) FROM v_meli_ads_campana_latest l
  JOIN v_meli_ads_campana_estado_actual c ON c.campaign_id = l.campaign_id
 WHERE c.status = 'active' AND l.metric_date BETWEEN DATE '2026-11-26' AND DATE '2026-12-02';

-- idempotencia del ciclo (7.6)
SELECT tipo, nivel, entidad_id, modo, count(*) FROM meli_ads_propuesta
 WHERE estado = 'abierta' GROUP BY tipo, nivel, entidad_id, modo HAVING count(*) > 1;
```
