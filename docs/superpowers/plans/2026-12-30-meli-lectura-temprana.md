# Lectura temprana del gasto de anuncios de Mercado Libre

Base: `master` en `35cf329b`. Encargo: que el gasto de ayer de Mercado Libre (MeLi) esté en Orbit desde cerca de las 08:20 UTC y no hasta las 13:35. Es la nota "Bloque 2.4" del issue #964.

**Decisión:** una línea de cron nueva que solo lee (`ingest meli-ads-detalle`), a las 08:20 y 10:20 UTC. La línea de propuestas no cambia. **No se toca `app/`**, ni tablas, ni modos, ni `config_version`.

## Por qué se nota hoy

El Resumen solo da ACoS/ROAS del grupo MXN si todos sus canales tienen todos los días (`app/dashboard_resumen_calc.py:414-450`). Sin el gasto de ayer de MeLi, el grupo entero (con Amazon MX) se queda sin ACoS. Un día sin fila es `None`, nunca cero (`app/dashboard_resumen_calc.py:181-198`).

## Las 6 preguntas

### 1. A las 08:20 UTC el día de corte es ayer completo

- `app/meli_ads/ingesta.py:442-443`: `fin = dia_local("meli", ahora) - 1`, ventana de 7 días cerrados.
- `app/dia_cerrado.py:33-37`: `meli` es `America/Mexico_City` (UTC-6, sin horario de verano).
- Comprobado sobre la base: a las 08:20, 10:20 y 13:35 UTC del 2026-12-31, `fecha_corte` es 2026-12-30, ventana 24..30, y ese día cerró a las 06:00 UTC.
- El API recibe `date_from = date_to = dia` (`ingesta.py:455-458`). La sonda de huso quedó en `docs/evidencia/meli-ads-01/despliegue-y-sondas-shadow.md` ("Sonda 2").

Un día **cerrado** no garantiza que MeLi ya haya **terminado de calcularlo**. Ver "Riesgo abierto".

### 2. Una lectura incompleta temprana la reemplaza la de las 13:35

- Las tablas son append-only. Se inserta fila solo si la huella cambia (`ingesta.py:483-494`).
- `v_meli_ads_campana_latest` toma una fila por (campaña, día), la de `observed_at` más reciente y solo de corridas `ok` (`migrations/0106_meli_ads_01.sql:361-365`).
- `v_meli_campana_dia` lee esa vista y excluye contabilidad donde la API ya tiene fila (`migrations/0115_meli_gasto_unico_plan.sql:15-51`). No hay forma de sumar dos veces el mismo (campaña, día).
- Pruebas que ya existen y pasan en la base: `test_ingesta_ciclo_0_500_0_no_duplica_ni_se_atasca` (un valor que cambia se reemplaza; uno igual no agrega fila) y `test_campana_ausente_en_una_respuesta_la_completa_la_corrida_siguiente` (llega al Resumen).
- El día se vuelve a leer a las 13:35, 17:35 y 21:35, y los 6 días siguientes.

Puede quedar el valor temprano si **todas** esas lecturas fallan para ese día (la de corte revierte; un día viejo descuadrado conserva lo guardado, `ingesta.py:465-471`), o si el API deja de devolver una campaña que antes devolvió. El primer caso exige muchos fallos seguidos y lo guardado sí cuadró; el segundo ya existe hoy entre 13:35 y 17:35. Los dos son P2.

### 3. Una lectura temprana fallida deja el día sin dato

- La corrida se abre en su propia transacción (`ingesta.py:445-446`). Métricas, foto y sello `ok` van juntos en otra (`ingesta.py:480-520`).
- Cualquier excepción revierte y sella `ok = false` (`ingesta.py:521-530`). Las vistas solo leen `ok = true`.
- Sin fila, el Resumen da `None`, no `0`: `test_acceso_rechazado_sin_historia_deja_el_dia_sin_dato_y_otra_corrida_lo_llena` (pasa en la base).
- Las 10:20 y 13:35 son procesos aparte. El candado `flock` se suelta al salir el proceso. Nada queda marcado que impida reintentar.

Un fallo temprano deja el mismo estado que hay hoy entre 08:15 y 13:35.

### 4. `meli-ads-evaluar`: antes y después

`ejecutar_ciclo_meli_ads` tiene un solo llamador (`app/cli.py:179-183`) y el cron solo lo corre en la línea de 13:35, encadenado con `&&` tras su propia ingesta. La línea nueva no lo invoca.

| Cosa | Antes | Después |
|---|---|---|
| Cuándo evalúa el cron | 13:35/17:35/21:35, si su ingesta salió bien | igual |
| Compuerta `_ingesta_cubre` (`ciclo.py:171-174`) en esas corridas | abierta por la ingesta que acaba de correr | igual |
| Datos del día de corte | los de esa ingesta | iguales (fila nueva, o la temprana si es idéntica) |
| Aperturas, cierres, cooldown | salen de `meli_ads_propuesta` y las reglas | sin cambio de código ni de entrada |
| Margen, catálogo, ventas | 12:45, 11:30, 08:15 | sin cambio: la línea nueva no los toca |

Tres diferencias reales, ninguna justifica tocar `app/`:

1. **`meli-ads-evaluar` corrido a mano entre 08:20 y 13:35** hoy se abstiene (`ingesta_desactualizada`); después evaluará con la lectura temprana. Ningún cron lo hace, y quien lo corre a mano ya podía correr antes la ingesta y obtener lo mismo. P2; `docs/DEPLOY.md` lo dirá.
2. **Presupuesto por día.** `ciclo.py:338-340` se queda con la última foto de cada día local. La de las 21:35 sigue ganando. Solo si fallan las tres corridas de un día, ese día pasa de "sin foto" a tener la de 08:20/10:20, y la evaluación del día siguiente la usa en la regla de tope (`app/meli_ads/reglas/presupuesto.py:80`). Exige tres fallos: P2.
3. **Días anteriores al corte.** Si un día D-2..D-7 cuadra a las 08:20 y no a las 13:35, se evalúa con la lectura de las 08:20 en vez de la del día anterior. Es más reciente y pasó la misma conciliación.

### 5. Horario: `20 8,10 * * *`, `--tras 2`

Leído en goncloud el 2026-12-30 (solo lectura: crontab de `gon` y de root, `/etc/cron.d`, logs e `ingest_run`).

| Vecino | Medido | Efecto |
|---|---|---|
| Pase MeLi | se renueva 06:05 (`/etc/cron.d/goncloud_meli_refresh`), se copia 06:10 (crontab de root), `expires_in` 21600 | vence cerca de 12:05: válido a las 08:20 y 10:20 |
| Ingesta MeLi Ads | 1.4 a 9.4 s en 10 días; plazo máximo 600 s (`ingesta.py:61`) | termina mucho antes de la siguiente |
| Costos 08:15 | 08:15:03 a 08:15:17 | ya terminó; no comparten tablas de MeLi Ads |
| `ingest diario` Amazon 08:10 | hasta 929 s (terminó 08:25) | **sí se solapa** con las 08:20: mismo contenedor, otra plataforma, otras tablas de métricas, sin candado común |
| Reputación MeLi 09:30 | máximo 108 s | no se cruza |
| Envíos MeLi 06:40 y 10:40 | 3 s | no se cruza |
| `impulso-vigia` y `ads-salud` 10:20 | Amazon | sin candado ni fuente común |
| Propuestas 13:35 | mismo candado | tres horas después |

08:20 deja 2 h 20 min desde el cierre del día y cumple el objetivo. No se mueve a 08:30 por el solape con Amazon porque no comparten nada que se bloquee. 10:20 es el reintento, antes de la ingesta de las 10:40.

`--tras 2`: un descuadre solo a las 08:20 no avisa. Si fallan 08:20 y 10:20, avisa a las 10:20 aunque las 13:35 salgan bien, y el "ya volvió" llega a las 08:20 del día siguiente. El contador es por `--nombre` y sigue entre días. No hay datos de qué tan seguido descuadra MeLi a esa hora, así que se deja el punto de partida del encargo. Si resulta ruidoso, se ajusta en un cambio aparte con esos datos.

### 6. Quién más lee esas corridas

Búsqueda en `app/` de `ingest_run`, `meli_ads_detalle`, `v_meli_ads_*`, `v_meli_campana_dia`, `fuente_campana` y `leer_propuestas_meli`.

| Lector | Archivo | Si la temprana pasa | Si falla |
|---|---|---|---|
| `/api/dashboard/resumen` y `/resumen` | `dashboard_resumen.py:85-91, 95, 135, 145, 272`; `api_dashboard.py:242` | gasto de ayer desde 08:2x; `max_metric_date` = ayer; `last_ingest_at` = la corrida que escribió; cuenta como día cerrado (`dashboard_resumen_calc.py:235-241`) | como hoy: ayer sin dato |
| `/api/dashboard/campanas` (meli) | `api_dashboard.py:368-385` | 30 días completos | como hoy: 29 |
| `/cortes`, línea "campaña pausada" | `meli_ads/lectura.py:84, 168`; `dashboard_cortes.py:438-447`; vistas `0106:376-396` | foto de 02:20 hora de México, más fresca | última foto buena, sin cambio |
| `/cortes`, propuestas y `aviso_atraso` | `lectura.py:53-59, 347` (leen `meli_ads_evaluacion`) | sin cambio | sin cambio |
| `/api/dashboard/chrome` | `api_dashboard.py:703-728` | solo cuenta propuestas abiertas; su marca de agua lee `ads_metric_observation` (`:186`), no esto | sin cambio |
| `/api/dashboard/salud` y `/salud` | `api_dashboard.py:428`; `dashboard_salud.py`; `spapi/salud.py` | no lee `meli_ads_detalle` | la corrida fallida **no se ve ahí**; avisa `cron-avisa` |
| Ciclo de propuestas | `meli_ads/ciclo.py:41, 49-53` | ver punto 4 | ver punto 4 |
| La propia ingesta | `ingesta.py:124-127` | compara huellas | igual |

La etiqueta `meli_ads_detalle` de `app/etiquetas.py:700` es texto. Los demás `FROM ingest_run` filtran otras fuentes.

## Riesgo abierto: lectura temprana "buena" pero parcial

Nunca se ha leído MeLi entre 06:00 y 12:00 UTC: `ingest_run` no tiene corridas buenas ahí. No sabemos cuánto del gasto de ayer publica a las 08:20.

- Si faltan métricas, la corrida falla (`ingesta.py:335-338`). Si no cuadra, falla (`:341-345`).
- Si MeLi devuelve cifras coherentes pero bajas, o **ceros en todo**, la conciliación las acepta y el Resumen mostrará un gasto menor hasta las 13:35.

Alcance: es un número en pantalla, unas 5 horas, sin decisión de dinero (no se evalúa con él) y la pantalla ya advierte que lo de ayer en MeLi puede cambiar (`dashboard_resumen.py:71-79`). No se agrega una guarda sin evidencia: un día con todas las campañas pausadas da cero de verdad y la guarda lo dejaría fallando para siempre. En su lugar se mide (ver "Comprobación"): si la lectura de las 08:20 difiere de la de las 13:35, se anota en un issue de seguimiento con las dos cifras.

## Línea nueva en `tools/despliegue/crontab-orbit.txt`

Va después de la línea `meli-ads:detalle`, que queda byte por byte igual.

```
# job_key=meli-ads:lectura-temprana  Solo ingesta: el gasto de ayer de MeLi desde las 08:20 UTC, 10:20 reintenta; no propone nada. Mismo candado que meli-ads:detalle
20 8,10 * * * /usr/local/bin/cron-avisa --nombre "Lectura temprana de publicidad de Mercado Libre" --cada 24 --tras 2 -- /bin/bash -c '/usr/bin/flock -n -E 75 /tmp/meli-ads-detalle.lock docker exec orbit-app-1 python -m app.cli ingest meli-ads-detalle' >> /mnt/data/appdata/orbit/logs/meli-ads.log 2>&1
```

Con el candado ocupado sale 75, que `cron-avisa` no cuenta. Si el trabajo deja de correr, `cron-avisa --revisa` avisa a las 37 h.

## Matriz de fallos

"Nada escrito" = rollback y `ingest_run.ok = false`. Entrada real: `python -m app.cli ingest meli-ads-detalle` → `ingestar_meli_ads`.

| Frontera | 1. Nivel y por qué | 2. Timeout / 429 / 500 / 401 / 403 / vacío / incompleto | 3. Vecina apagada o lectura fallida | 4. Modo / cierre del día / reinicio | 5. Prueba y entrada real |
|---|---|---|---|---|---|
| API MeLi Ads (GET) | corrida completa; conciliación por día, porque el dinero se publica por día | timeout, 429, 5xx: reintento con espera hasta 90 s; agotado, nada escrito. 400/401/403: sin reintento, nada escrito (`fuente.py:115-145`). 0 campañas o 0 anuncios: nada escrito (`ingesta.py:459-462`). Corte incompleto o descuadrado: nada escrito; día viejo: se conserva | 10:20 y 13:35 reintentan | la ingesta no mira el modo; corte = día local cerrado | `test_ingesta_429_con_retry_after_se_recupera_y_401_es_fail_closed`, `test_ingesta_descuadre_y_respuesta_vacia_hacen_rollback_y_ok_false`, `test_ingesta_paginacion_truncada_es_rollback` (`ingestar_meli_ads`) |
| Pase copiado del bridge | por token, 6 h | vencido o ausente: falla, no se renueva desde Orbit, nada escrito | si falla la renovación de 06:05, fallan 08:20 y 10:20 y avisan; 13:35 usa la copia de 12:10 | tras reiniciar, se lee el archivo vigente | `test_acceso_rechazado_sin_historia_…` (`ingestar_meli_ads` + `GET /api/dashboard/resumen`) |
| Escritura en Postgres | corrida: todo o nada | error o desconexión: rollback | base caída: sale 1, puede no quedar `ingest_run`; avisa al segundo fallo | cortada a la mitad: corrida abierta (`ok` nulo), ninguna fila visible; la siguiente no depende de ella | `test_ingesta_descuadre_…` (`ingestar_meli_ads`) |
| Lectura de huellas vigentes | (entidad, día) | falla la lectura: nada escrito | sin filas previas: inserta | repetir no duplica | `test_ingesta_ciclo_0_500_0_no_duplica_ni_se_atasca` |
| `orbit-app-1` | contenedor | `docker exec` falla: sale distinto de 0 | apagado: nada corre; avisa al segundo fallo | despliegue a la mitad: la mata o `desplegar.sh` sale 75; reintenta después | lectura del código; `checklist.sh` en producción |
| Otra corrida (candado) | host, un archivo | candado ocupado: 75, no cuenta | la línea de 13:35 no depende del resultado de la temprana | el candado muere con el proceso | `test_lectura_temprana_solo_ingesta_bajo_el_mismo_candado` (nueva) |
| `cron-avisa` / Telegram | por `--nombre`, para no mezclar rachas | Telegram caído: se anota y reintenta el aviso en el siguiente fallo; el código de salida no cambia | estado ilegible: la racha reinicia | fallos consecutivos cruzan el cambio de día | nueva prueba de nombres distintos; comportamiento leído de `/usr/local/bin/cron-avisa` |
| Instalación del cron (paso 5b) | bloque Orbit completo | respaldo antes de escribir; si falla, aborta sin escribir | sin `cron-avisa` en el host aborta | idempotente; reversa del motor con `CRON_ARCHIVO` | `test_arreglos01_n_el_despliegue_instala_el_bloque_orbit` (en CI; en Windows se salta); `checklist.sh` |
| Resumen y Campañas | (campaña, día); grupo por moneda | sin fila: `None`, sin ACoS de grupo | vista caída: igual que hoy | antes de 06:00 UTC ayer aún no cierra | `test_acceso_rechazado_sin_historia_…`, `test_campana_ausente_…` |
| `meli-ads-evaluar` | `fecha_corte` | si la ingesta de 13:35 falla, `&&` no evalúa | márgenes o catálogo viejos: se abstienen igual que hoy | `off`: no escribe nada | `test_ciclo_off_y_sin_ingesta_no_escriben_nada` (`ejecutar_ciclo_meli_ads`), `test_ingesta_y_evaluacion_corren_bajo_el_mismo_candado` |

## PR de código

Tres archivos, nada en `app/`:

1. `tools/despliegue/crontab-orbit.txt`: las dos líneas de arriba.
2. `tests/test_meli_ads_cron.py`: hoy exige una sola línea con `ingest meli-ads-detalle` (`:9-16`). Queda:
   - `test_la_linea_de_propuestas_queda_igual`: la línea de 13:35 comparada completa contra su texto actual. Guarda: pasa antes y después.
   - `test_ingesta_y_evaluacion_corren_bajo_el_mismo_candado`: se conserva.
   - `test_lectura_temprana_solo_ingesta_bajo_el_mismo_candado`: argumentos exactos (`20 8,10`, nombre, `--cada 24`, `--tras 2`, `flock -n -E 75`, mismo candado, sin `meli-ads-evaluar`). **Roja antes.**
   - `test_cada_linea_tiene_nombre_propio`: dos líneas con `--nombre` distinto. **Roja antes.**
   - `test_la_lectura_temprana_corre_con_ayer_ya_cerrado`: para cada hora de la línea, `dia_local("meli", t) - 1` es el día UTC anterior. **Roja antes.**
3. `docs/DEPLOY.md`, sección "Cron" de MeLi Ads (`:641-670`) y "Reversa" (`:720-725`): las dos líneas; el día nuevo aparece desde las 08:20 (reintento 10:20, respaldo 13:35); la nota del `evaluar` manual; "quitar las dos líneas". De paso, la estimación corre a las 12:45, no a las 13:10 (`:653`). Y corregir el ejemplo de la línea de 13:35 (`:646-649`): le falta el `/bin/bash -c "..."` interior que sí tiene `crontab-orbit.txt`; tal como está escrito, `meli-ads-evaluar` correría fuera del candado. Debe quedar literal como el crontab.

Orden: cambiar las pruebas, pegar su salida en rojo, cambiar el cron, pegar la salida en verde. Además: `test_despliegue_motor.py`, los `test_*_cron.py`, las pruebas de MeLi Ads y de gasto único, `ruff` y el CI.

Los puntos 2 y 3 no llevan pruebas nuevas: es comportamiento actual, ya cubierto. En la base (2026-12-30), `test_meli_ads_cron.py`, `test_meli_ads_ingesta.py` y `test_meli_gasto_unico.py` dan 33 verdes; la compuerta `test_ciclo_off_y_sin_ingesta_no_escriben_nada` también. La del paso 5b del motor se salta en Windows y la corre el CI.

## Despliegue

Por `ssh goncloud`, según `docs/DEPLOY.md`, con el PR integrado y CI en verde:

1. Comprobar que `ssh goncloud` responde.
2. `tools/despliegue/desplegar.sh --ensayo`, luego `desplegar.sh`, luego `checklist.sh`.
3. El paso 5b instala el bloque de cron (respalda antes). **No se edita el crontab a mano.**
4. El 2026-12-30 no desplegar entre 06:40-07:05, 08:10-08:30, 10:15-10:30 ni 11:25-11:40 UTC. Con `spapi-diario.sh` (05:00, unos 50 min) sale 75.

Reversa: `MOTOR_SHA=<sha> bash tools/despliegue/rollback.sh`, con el SHA desplegado; sin `MOTOR_SHA` el script aborta (`rollback.sh:10`). Deshace lo que ese despliegue anotó, incluido el bloque de cron anterior. La lectura temprana no deja datos que deshacer.

## Comprobación en producción

- En el crontab de `gon`: la línea nueva una sola vez, la de 13:35 idéntica, y el `diff` contra el respaldo de 5b muestra solo las dos líneas añadidas.
- Si ya pasaron las 06:00 UTC, correr una vez el comando de la línea nueva **como `gon`** (el candado en `/tmp` es de `gon`; si lo crea root, el cron deja de poder abrirlo, como ya pasó una vez según `meli-ads.log`).
- Mostrar el gasto de ayer en `v_meli_campana_dia` y el ACoS del grupo MXN de `GET /api/dashboard/resumen`, antes y después.
- Medir el riesgo abierto, con `SELECT` sobre `meli_ads_campana_obs`: gasto de ayer de la primera corrida del día contra el vigente tras las 13:35.
- Si se cierra antes de la primera corrida programada, decir que falta verla. No se espera.

## Veredicto de la revisión del plan (Opus)

**Aprobado en ronda 1, con 0 P0/P1.** Commit revisado: `df5b3840f82965e85b9cd5b0be294aeeb26f3813`. Corrida: `6b5bb4a3-f7e0-44d0-9710-8c2225790fc2`. Este resumen es el que pasó el coordinador.

- **P2, riesgo abierto:** la lectura temprana puede traer cifras coherentes pero bajas, visibles hasta las 13:35. Se mide como dice "Comprobación en producción".
- **Sugerencias menores, ya incorporadas:** corregir el ejemplo de la línea de 13:35 en `docs/DEPLOY.md` y aclarar en la reversa que `rollback.sh` exige `MOTOR_SHA`.
- **Nota operativa:** en Windows el revisor recibió "permiso denegado" al publicar con `gh api` / `ao review submit`, así que el veredicto queda escrito aquí.
