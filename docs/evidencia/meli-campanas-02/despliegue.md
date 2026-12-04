# MELI CAMPANAS 02 — Bloque B: despliegue y comprobación

Despliegue de `a4b05f5d85b15204576043323f45a1b128a72be8` (merge del PR
#849) en `goncloud`, **sin migración nueva**, seguido de dos ciclos de
`ejecutar_ciclo_meli_ads` y de las comprobaciones de lectura en
producción. Todas las lecturas de este documento se hicieron como
`orbit_read` con `connection.read_only = True`, desde dentro de
`orbit-app-1` y con `ORBIT_DSN_READ`; ningún `SELECT` de evidencia usó el
rol de escritura, y Orbit no escribió nada en Mercado Libre.

## 0. Nota de auditoría (Bloque B.1)

En MELI CAMPANAS 02 hubo un **único PR de código**: PR #849, base
`f95b5704`, head `8ee05362`, merge `a4b05f5d`. Lo revisó y aprobó
íntegramente `claude-code` / `opus`:

- **Ronda 1:** aprobado con 1 P2 en `destino_de`, atendido en `1e6eda13`
  y `8ee05362`.
- **Ronda 2:** **APROBADO** sin P0/P1 y con 0 comentarios inline
  (review `6181501566`, «Veredicto: aprobado. No quedan P0/P1 y no pido
  cambios»).

Con un solo PR, esa revisión cubre la auditoría del conjunto sobre todo
el diff contra `a0b02e6b` (`git merge-base a0b02e6b 8ee05362` devuelve
`a0b02e6b`; el PR trae 3 commits y 13 archivos).

## 1. Estado previo, en `READ ONLY` (`orbit_read`)

Antes de desplegar, producción corría `29925be6` (MELI CAMPANAS 01) con
el diario `ultimo.env` en `ESTADO=verificado`, `/health` 200 y las
guardas del motor libres:

```
== sha desplegado
29925be61531f1d3040e0214655fb0ed6c180660
== ultimo.env
MOTOR_SHA=29925be61531f1d3040e0214655fb0ed6c180660
ESTADO=guardas
SHA_PREVIO=c079d5a78d0156e08615915cf15252b5ac5c91b5
CODIGO=predeploy-20261203-211053
MIGRACION=0107_meli_campanas_01.sql
ESTADO=desplegado
ESTADO=verificado
== health
200
== app.cli en orbit-app-1
0
```

Ensayó el motor en solo lectura y las guardas salieron libres:
`guardas (alias|ciclos running|harvest en cola|harvest jobs|app.cli):
true|0|0|0|0`. Ninguna clave de interruptores cambiaba, el bloque de cron
ya era el canónico y `refresh_estimacion.sh` ya era el del SHA.

### 1.1 Propuestas abiertas antes del despliegue

Nueve propuestas abiertas, todas `live`:

```
id | tipo                | nivel    | entidad       | abierta_el
 8 | subir_presupuesto   | campaign | 356150418     | 2026-11-29T19:35:43+00
 9 | pausar_fuga_30d     | item     | MLM2735443771 | 2026-11-29T19:35:43+00
15 | mover_campana       | item     | MLM4761614056 | 2026-12-03T21:16:31+00
16 | incluir_publicacion | item     | MLM2158744542 | 2026-12-03T21:16:31+00
17 | incluir_publicacion | item     | MLM1890562805 | 2026-12-03T21:16:31+00
18 | incluir_publicacion | item     | MLM4766746790 | 2026-12-03T21:16:31+00
19 | incluir_publicacion | item     | MLM4761545076 | 2026-12-03T21:16:31+00
20 | incluir_publicacion | item     | MLM4735255462 | 2026-12-03T21:16:31+00
21 | iniciar_prueba      | item     | MLM2727363007 | 2026-12-03T21:16:31+00
```

`15` a `21` con sus `valores_sugeridos` y `contexto` reales:

```
15 mover_campana       MLM4761614056  valores={"campaign_id":"356150418","grupo":"alto"}
   contexto={"campana_actual":"NEW_LAUNCH_ARRAS","campana_destino":"CORE_PROFIT_ARRAS","campana_id":"356150418","grupo":"alto","margen_pct":"51.8855"}
16 incluir_publicacion MLM2158744542  valores={"ad_status":"active","campaign_id":"356150418"}
   contexto={"campana":"CORE_PROFIT_ARRAS","campana_id":"356150418","grupo":"alto","margen_pct":"44.7824","ordenes_90d":3,"stock":90}
17 incluir_publicacion MLM1890562805  valores={"ad_status":"active","campaign_id":"356150418"}
   contexto={"campana":"CORE_PROFIT_ARRAS","campana_id":"356150418","grupo":"alto","margen_pct":"49.2382","ordenes_90d":3,"stock":24}
18 incluir_publicacion MLM4766746790  valores={"ad_status":"active","campaign_id":"356150418"}
   contexto={"campana":"CORE_PROFIT_ARRAS","campana_id":"356150418","grupo":"alto","margen_pct":"43.9266","ordenes_90d":1,"stock":90}
19 incluir_publicacion MLM4761545076  valores={"ad_status":"active","campaign_id":"356150418"}
   contexto={"campana":"CORE_PROFIT_ARRAS","campana_id":"356150418","grupo":"alto","margen_pct":"55.1941","ordenes_90d":1,"stock":84}
20 incluir_publicacion MLM4735255462  valores={"ad_status":"active","campaign_id":"356150418"}
   contexto={"campana":"CORE_PROFIT_ARRAS","campana_id":"356150418","grupo":"alto","margen_pct":"54.0033","ordenes_90d":1,"stock":66}
21 iniciar_prueba      MLM2727363007  valores={"ad_status":"active","campaign_id":"356150418"}
   contexto={"campana":"CORE_PROFIT_ARRAS","campana_id":"356150418","margen_pct":"59.2161","contribucion_mxn":"1118.5929","gasto_referencia_dia":"38.9100","grupo":"alto","stock":363}
```

Última evaluación antes del despliegue: `id=10`, `fecha_corte=2026-12-02`,
`decided_at=2026-12-03 21:27:32`, `modo=live`, `propuestas=0`,
`cierres=0`. Conteo por estado: 5 `incluir_publicacion` abiertas
(5 obsoletas `live` y 5 `shadow`), 1 `iniciar_prueba`, 1
`mover_campana`, 1 `pausar_fuga_30d` (más su obsoleta `shadow`) y 1
`subir_presupuesto` (más su obsoleta `shadow`).

## 2. Despliegue sin migración

Se ejecutó desde una copia del commit mergeado, con
`unset OPENCODE_CONFIG_CONTENT` para Git Bash:

```bash
MOTOR_SHA=a4b05f5d85b15204576043323f45a1b128a72be8 bash tools/despliegue/desplegar.sh
MOTOR_SHA=a4b05f5d85b15204576043323f45a1b128a72be8 bash tools/despliegue/checklist.sh
```

Salida real de `desplegar.sh` (extracto):

```
== (3) respaldo
respaldo /mnt/data/appdata/orbit/despliegue/predeploy-20261204-013018 completo
== (4) migraciones de la receta (...)
ya aplicada: 0076_auto03_peldano_producto.sql
...
ya aplicada: 0107_meli_campanas_01.sql
== (5) codigo de a4b05f5d85b15204576043323f45a1b128a72be8
md5 OK: 346 archivos
/mnt/data/appdata/orbit/refresh_estimacion.sh = tools/refresh_estimacion.sh de a4b05f5d...
imagen construida (el contenedor vivo no se toco)
espero a que orbit-app-1 no tenga procesos app.cli (plazo 600s)
recreado; /health 200; /mnt/data/appdata/orbit/despliegue/sha = a4b05f5d...
== (5b) bloque de cron de Orbit
bloque Orbit igual al canonico
el bloque Orbit ya era el canonico
== (6) interruptores frente a SHA_PREVIO
ninguna clave cambia
== DESPLEGADO a4b05f5d85b15204576043323f45a1b128a72be8 (checklist.sh lo pasa a verificado)
```

Salida real de `checklist.sh` (cola):

```
OK    bloque Orbit igual al canonico
OK    /mnt/data/appdata/orbit/refresh_estimacion.sh es el de tools/
OK    /health 200
== CHECKLIST VERDE a4b05f5d85b15204576043323f45a1b128a72be8
```

Comprobaciones del despliegue:

| Comprobación | Resultado |
| --- | --- |
| `== DESPLEGADO` | Sí, `a4b05f5d85b15204576043323f45a1b128a72be8` |
| `== CHECKLIST VERDE` | Sí |
| Migraciones nuevas aplicadas | **0**. Todas las sondas `>= 0076` dieron `ya aplicada`; `ultimo.env` no trae ninguna línea `MIGRACION=` |
| Diff de migraciones entre SHA previo y nuevo | `git diff --name-only 29925be6 a4b05f5d -- migrations/` sale vacío |
| `/health` | 200 |
| Bloque de cron | intacto: `bloque Orbit igual al canonico` antes y después; el checklist lo revalida |
| Interruptores | ninguna clave cambia (`pausa` nunca se toca) |

Diario resultante (`despliegue/ultimo.env`):

```
MOTOR_SHA=a4b05f5d85b15204576043323f45a1b128a72be8
ESTADO=guardas
SHA_PREVIO=29925be61531f1d3040e0214655fb0ed6c180660
CODIGO=predeploy-20261204-013018
ESTADO=desplegado
```

## 3. Ciclo 1

Primer ciclo con la función de entrada real:

```bash
docker exec orbit-app-1 python -m app.cli meli-ads-evaluar
```

Salida real:

```
== inicio ciclo 1 2026-12-04T01:36:31Z
== Propuestas de Mercado Libre Ads (modo live) ==
fecha_corte=2026-12-02 evaluacion_id=12
propuestas=0 cierres=0 mediciones_14d=0
exit=0
== fin ciclo 1 2026-12-04T01:36:33Z
```

Nota honesta de la corrida: unos segundos antes, a las `01:36:25`, se
disparó sin querer una primera ejecución del mismo comando por un error
de tubería en la shell local (`Tee-Object: command not found`); esa
corrida sí llegó a ejecutar el ciclo (evaluación `11`) y terminó con
`propuestas=0 cierres=0`. La corrida oficial del ciclo 1 es la evaluación
`12`. Ambas quedan como evidencia de que la repetición no abre ni cierra
nada.

### 3.1 La corrida termina `ok`

Nueva fila en `meli_ads_evaluacion` (`id=12`, `exit=0`), con
`propuestas=0` y `cierres=0`.

### 3.2 Las abiertas `15` a `21` siguen abiertas

Tras el ciclo, las siete siguen `estado='abierta'`, con el mismo
`abierta_el` (`2026-12-03T21:16:31.509535+00`), `cerrada_el=NULL` y
`cierre_motivo=NULL`:

```
15 mover_campana       abierta  cerrada_el=null  cierre_motivo=null
16 incluir_publicacion abierta  cerrada_el=null  cierre_motivo=null
17 incluir_publicacion abierta  cerrada_el=null  cierre_motivo=null
18 incluir_publicacion abierta  cerrada_el=null  cierre_motivo=null
19 incluir_publicacion abierta  cerrada_el=null  cierre_motivo=null
20 incluir_publicacion abierta  cerrada_el=null  cierre_motivo=null
21 iniciar_prueba      abierta  cerrada_el=null  cierre_motivo=null
```

No hubo ningún cambio de estado, así que no hay cierre que explicar: la
foto de campañas y el margen de cada publicación no cambiaron entre la
evaluación `10` y la `12` (`fecha_corte=2026-12-02` en ambas), y el
destino de cada una sigue siendo el mismo (`CORE_PROFIT_ARRAS`, campaña
`356150418`, `grupo=alto`).

### 3.3 `grupo` en las propuestas nuevas

Los ciclos no abrieron ninguna propuesta nueva (`propuestas=0`), así que
no hay fila nueva que inspeccionar. De las abiertas heredadas, en
`valores_sugeridos` **solo la `15` (`mover_campana`) trae `grupo`**; de la
`16` a la `20` (`incluir_publicacion`) y la `21` (`iniciar_prueba`) no lo
traen porque se abrieron con el código de MELI CAMPANAS 01, antes de este
despliegue. En `contexto`, en cambio, las siete (de la `15` a la `21`) sí
traen `grupo` (ver §1.1).

La escritura nueva de `grupo` en `valores_sugeridos` queda respaldada por
el código desplegado, no por filas de producción: el diff contra
`a0b02e6b` agrega `valores["grupo"] = destino.grupo` en
`incluir_publicacion` (`app/meli_ads/campanas.py:495`; `mover_campana` ya
lo traía) y `app/meli_ads/pruebas.py` escribe `"grupo": destino.grupo` en
`iniciar_prueba` (`propuesta_prueba`). Las filas abiertas de esta corrida
no lo demuestran porque no hubo ninguna nueva.

### 3.4 Ninguna `pausar_fuga_30d` sobre una publicación en prueba

Consulta de lectura que cruza las fugas abiertas contra las
publicaciones con `iniciar_prueba`:

```
{"id": 9, "entidad_id": "MLM2735443771", "abierta_el": "2026-11-29T19:35:43+00", "en_prueba": false}
fugas_sobre_prueba= 0
```

La única `pausar_fuga_30d` abierta es la `9` sobre `MLM2735443771`, que
no está en prueba (`iniciar_prueba` solo tiene la `21`, sobre
`MLM2727363007`). Cero fugas sobre publicaciones en prueba.

## 4. Ciclo 2 (idempotencia)

Segundo ciclo seguido, mismo comando:

```
== inicio ciclo 2 2026-12-04T01:37:14Z
== Propuestas de Mercado Libre Ads (modo live) ==
fecha_corte=2026-12-02 evaluacion_id=13
propuestas=0 cierres=0 mediciones_14d=0
exit=0
== fin ciclo 2 2026-12-04T01:37:15Z
```

**No abrió ni cerró nada**: `propuestas=0 cierres=0`. Tampoco quedaron
abiertas duplicadas:

```
== DUPLICADAS ABIERTAS
(ninguna)
```

Comparación de las aperturas antes y después de los dos ciclos: las
mismas 9 abiertas (`8`, `9`, `15` a `21`), con los mismos `id` y los
mismos `abierta_el`. Los conteos por `tipo/modo/estado` no cambiaron
(5 `incluir_publicacion` live abiertas, 1 `iniciar_prueba`, 1
`mover_campana`, 1 `pausar_fuga_30d`, 1 `subir_presupuesto`).

## 5. `/cortes` y las pantallas

Por HTTP `GET` contra `127.0.0.1:8010`, después de los ciclos:

```
GET /cortes -> 200 (218105 bytes)
GET /api/dashboard/cortes -> 200 (41299 bytes)
GET /api/dashboard/chrome -> 200 (369 bytes)
```

El bloque de Mercado Libre llega `visible=True`, `disponible=True`,
`modo=live`, `fecha_corte=2026-12-02`, `total_abiertas=9`. Los textos
nuevos visibles, sin jerga (extracto real del HTML y de la API):

```
15 mover_campana       Pásala de NEW_LAUNCH_ARRAS a CORE_PROFIT_ARRAS
21 iniciar_prueba      Pruébala en CORE_PROFIT_ARRAS: no ha vendido y hay presupuesto sin usar
16..20 incluir_publicacion  Activa esta publicación en la campaña CORE_PROFIT_ARRAS
 9 pausar_fuga_30d     Pausa este anuncio en Mercado Libre Ads
 8 subir_presupuesto   Sube el presupuesto diario en Mercado Libre Ads
```

La variante nueva de MELI CAMPANAS 02 (`Pásala de <origen> a <destino> y
actívala`, detalle 10) se renderiza cuando la propuesta guarda
`campana_actual`; las `incluir_publicacion` abiertas de esta corrida no
lo guardan (se abrieron antes del despliegue), así que muestran su frase
de siempre. Los códigos crudos (`mover_campana`, `iniciar_prueba`) solo
aparecen en atributos `data-tipo` y en el diccionario de etiquetas
`orbit-etiquetas` (JSON para el cliente), nunca como texto visible.

`/api/dashboard/chrome` responde 200 y reporta
`{"propuestas":{"live":0,"shadow":0,"meli":9}, ...}` con Amazon en su
último ciclo conocido.

## 6. Amazon intacto

Conteos de lectura antes del primer ciclo y después del segundo:

| Tabla | Antes | Después |
| --- | --- | --- |
| `decision` (total) | 2968 | 2968 |
| `decision.decided_at` (máx.) | 2026-12-03 09:41:02 | 2026-12-03 09:41:02 |
| `apply_queue` (total) | 90 | 90 |
| `apply_queue.encolado_at` (máx.) | 2026-11-29 09:40:09 | 2026-11-29 09:40:09 |

**0 decisiones nuevas y 0 filas nuevas en `apply_queue`**: el despliegue
y los ciclos de MeLi no tocaron la operación de Amazon.

## 7. Reversión

Si alguna comprobación crítica hubiera fallado, la marcha atrás era solo
de código:

```bash
MOTOR_SHA=a4b05f5d85b15204576043323f45a1b128a72be8 bash tools/despliegue/rollback.sh
```

`ultimo.env` de este despliegue **no anotó ninguna línea `MIGRACION=`**
(no hubo migración nueva), así que `rollback.sh` no tiene esquema que
revertir: restaura el código del `SHA_PREVIO` (`29925be6`) con rebuild y
`/health` 200, devuelve `despliegue/sha` a `29925be6` y, si hubiera
anotado claves de interruptores o el bloque de cron, los restaura (aquí
no cambió ninguno). Es una reversa limpia, sin migración que deshacer.

## 8. Consultas de la evidencia (reproducibles)

Todas se corrieron como `orbit_read` con `read_only = True` desde
`orbit-app-1`, con `ORBIT_DSN_READ`:

```sql
-- estado previo y después de cada ciclo
SELECT id, fecha_corte, decided_at, modo, politica,
       jsonb_array_length(resultado -> 'propuestas') AS propuestas,
       jsonb_array_length(resultado -> 'cierres') AS cierres
  FROM meli_ads_evaluacion ORDER BY id DESC LIMIT 3;

SELECT id, tipo, nivel, entidad_id, modo, estado, abierta_el, cerrada_el,
       cierre_motivo, valores_sugeridos, contexto
  FROM meli_ads_propuesta WHERE id BETWEEN 15 AND 21 ORDER BY id;

SELECT id, tipo, nivel, entidad_id, modo, abierta_el
  FROM meli_ads_propuesta WHERE estado = 'abierta' ORDER BY id;

-- idempotencia: duplicados abiertos
SELECT tipo, nivel, entidad_id, modo, count(*) FROM meli_ads_propuesta
 WHERE estado = 'abierta' GROUP BY tipo, nivel, entidad_id, modo
HAVING count(*) > 1;

-- fugas sobre publicaciones en prueba
WITH fugas AS (
    SELECT id, entidad_id FROM meli_ads_propuesta
     WHERE tipo = 'pausar_fuga_30d' AND estado = 'abierta'
), pruebas AS (
    SELECT DISTINCT entidad_id FROM meli_ads_propuesta
     WHERE tipo = 'iniciar_prueba'
)
SELECT f.id, f.entidad_id, (p.entidad_id IS NOT NULL) AS en_prueba
  FROM fugas f LEFT JOIN pruebas p ON p.entidad_id = f.entidad_id;

-- Amazon intacto
SELECT count(*), max(decided_at) FROM decision;
SELECT count(*), max(encolado_at) FROM apply_queue;
```

## 9. Aceptación del bloque

- Checklist verde sobre `a4b05f5d`.
- Ciclo `ok` (evaluaciones `11`, `12` y `13`, todas `exit=0`).
- Segundo ciclo sin abrir ni cerrar nada (`propuestas=0 cierres=0`, sin
  duplicados).
- Abiertas `15` a `21` conservadas, `0` fugas sobre publicaciones en
  prueba y `/cortes` 200 con los textos nuevos.
- Amazon sin decisiones ni filas nuevas en `apply_queue`.
- Sin migración nueva; reversa limpia con `rollback.sh`.
