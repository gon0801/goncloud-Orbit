# MELI FIXES 03 · Bloque 2.4: el respaldo de contabilidad del gasto de anuncios de MeLi

**Decisión: retirar el cargador.** Con la medición de producción del 2026-12-29, dejar de cargar contabilidad no quita ningún día que hoy se vea. El historial ya guardado se conserva y se sigue leyendo. A cambio se pierde una red de seguridad para días futuros (sección 2.4).

Este plan no lleva código. No escribe en ninguna plataforma, no toca costos, tipo de cambio, ledger, `config_version` ni los trabajos `at`.

- **Base:** `39fff0d0`. Antes de programar, confirmar líneas sobre la base que quede tras la Etapa 1.
- **Precondición:** la Etapa 1 desplegada y comprobada, con 1.5 (la ingesta de la API crea `ad_entity`).
- **Despliegue:** solo, separado de 2.3.
- **Implementador:** Sonnet. **Revisor:** Opus.

## 1. Medición en producción (solo lectura, 2026-12-29 20:10 a 20:15 UTC)

Método: `ssh goncloud`, `docker exec -i orbit-app-1 python -`, `ORBIT_DSN_READ` con `app.db.aplicar_host_override` y `default_transaction_read_only=on` (rol `orbit_read`). La tabla por pantalla llama las funciones desplegadas: `dashboard_resumen.ventana_resumen`, `dashboard_resumen.bloque_canal` y `api_dashboard.campanas`.

### 1.1 De qué fuente sale cada fila (`v_meli_campana_dia`)

| Mes | Fuente | Filas | Días | Campañas | Costo MXN |
|---|---|---|---|---|---|
| 2026-04 (desde el 16) | contabilidad | 60 | 15 | 4 | 12,617.21 |
| 2026-05 | contabilidad | 124 | 31 | 4 | 15,117.01 |
| 2026-06 | contabilidad | 120 | 30 | 4 | 12,144.72 |
| 2026-07 | contabilidad | 124 | 31 | 4 | 19,955.58 |
| 2026-08 | contabilidad | 124 | 31 | 4 | 12,779.37 |
| 2026-09 (1 al 29) | contabilidad | 116 | 29 | 4 | 15,886.05 |
| 2026-09 (30) | API | 4 | 1 | 4 | 538.43 |
| 2026-10 | API | 124 | 31 | 4 | 20,579.67 |
| 2026-11 | API | 120 | 30 | 4 | 21,756.62 |
| 2026-12 (1 al 28) | API | 112 | 28 | 4 | 13,001.10 |

- Contabilidad: 668 filas, 167 días, 2026-04-16 a 2026-09-29, costo 88,499.94.
- API: 360 filas, 90 días, 2026-09-30 a 2026-12-28, costo 55,875.82. Sin huecos en ninguna de las 4 campañas.
- **Dentro de la cobertura de la API, 0 filas salen de contabilidad.**
- 0 claves de la API sin `ad_entity`. 4 campañas en ambas fuentes, con el mismo nombre.

### 1.2 Lo que muestran las pantallas hoy

| Pantalla y ventana | Rango | Días | Días API | Días contabilidad | Días sin dato | Filas contabilidad |
|---|---|---|---|---|---|---|
| Resumen 7 | 12-22 a 12-28 | 7 | 7 | 0 | 0 | 0 |
| Resumen 7, periodo anterior | 12-15 a 12-21 | 7 | 7 | 0 | 0 | 0 |
| Resumen 30 (por defecto) | 11-29 a 12-28 | 30 | 30 | 0 | 0 | 0 |
| Resumen 30, periodo anterior | 10-30 a 11-28 | 30 | 30 | 0 | 0 | 0 |
| Resumen 90 | 09-30 a 12-28 | 90 | 90 | 0 | 0 | 0 |
| Resumen 90, periodo anterior | 07-02 a 09-29 | 90 | 0 | **90** | 0 | 360 |
| Resumen personalizado, todo | 04-16 a 12-28 | 257 | 90 | **167** | 0 | 668 |
| Su periodo anterior | 2025-08-02 a 04-15 | 257 | 0 | 0 | 257 | 0 |
| Campañas (30 días) | 11-29 a 12-28 | 30 | 30 | 0 | 0 | 0 |

| Otro lector | Depende de contabilidad |
|---|---|
| `/precios`, TACoS (`v_tacos`) | No. `gasto_ads` y `tacos_pct` de `meli` son nulos en los 22 meses |
| `/salud` (`ads_ingest`) | No. Solo recorre las plataformas de Amazon |
| `/cortes` (propuestas MeLi) | No. Lee solo tablas de la API |
| `max_metric_date` y `last_ingest_at` del Resumen | Salen de la vista. Hoy los da la API |

Las ventanas que sí usan contabilidad (periodo anterior de 90 días y rangos anteriores al 30 de septiembre) leen filas **ya guardadas**. Retirar el cargador no las cambia.

### 1.3 Cuánto tarda cada fuente (31 días, 2026-11-28 a 2026-12-28, 124 filas)

Primera vez que cada campaña y día quedó guardado, en horas desde el cierre del día en México.

- **Contabilidad llegó primero en 124 de 124 filas**, siempre a las 08:15 UTC (2.3 h).
- La API llegó a las 13:35 UTC del día siguiente (7.6 h) en 24 días. El 11-28 entró con el relleno manual inicial (6.4 h).
- Llegó tarde en 7 días, y ese tiempo solo se vieron por contabilidad:

| Día | Horas hasta la API | Causa |
|---|---|---|
| 12-07 | 31.6 | El día de corte no concilió y cayó la corrida completa |
| 12-20 | 31.6 | Igual |
| 12-23 | 116.8 | Un día viejo que no conciliaba tumbaba la corrida. Corregido en `cc894101` |
| 12-24 | 92.8 | Igual |
| 12-25 | 68.8 | Igual |
| 12-26 | 44.8 | Igual |
| 12-27 | 20.8 | Igual |

- Ninguna clave de la API cambió de valor después de la primera lectura guardada.
- Últimas lecturas de las dos fuentes, 360 claves comunes: el ingreso coincide en todas y el costo difiere en 2, ambas del 12-28 (contabilidad leyó a las 08:15 un día sin consolidar: 105.49 contra 164.23, 46 clics contra 288).

### 1.4 `ingest_run` (todo lo que hay en 90 días)

| Fuente | Corridas ok | Fallidas | Abiertas | Desde |
|---|---|---|---|---|
| `accounting_meli_ads_campaigns` | 56 | 0 | 0 | 2026-11-04 |
| `meli_ads_detalle` | 27 | 8 | 0 | 2026-11-29 |
| `meli_ads_backfill` | 1 | 1 | 0 | 2026-11-29 |

| Fallida (UTC) | Motivo |
|---|---|
| 11-29 11:43 (backfill) y 11:48 (detalle) | 400 en la búsqueda de anuncios, antes de activar |
| 12-08 13:35 | no concilia el costo del 12-07 |
| 12-21 13:35 | no concilia el costo del 12-20 |
| 12-24 a 12-28 13:35 (5 corridas) | no concilia el costo del 12-21 o 12-22, días viejos |

El cron de la API es `35 13,17,21`. Antes de la noche del 12-28 solo consta una corrida diaria (13:35).

### 1.5 Respuesta a la pregunta del bloque

| Pregunta | Respuesta |
|---|---|
| Días y campañas en pantalla que hoy dependen de contabilidad | 167 días, 4 campañas, 2026-04-16 a 2026-09-29 |
| De esos, cuántos se pierden al retirar el cargador | 0. Están guardados y la vista los sigue leyendo |
| Días dentro de la cobertura de la API que hoy quedarían sin dato | 0 |
| Días nuevos que la API no llenó nunca (31 días medidos) | 0 |
| Días nuevos que habrían tardado más en verse | Todos: 5 h 20 min cada mañana. Además 7 de 31 tardaron de 20.8 a 116.8 h |

## 2. Decisión (`architect`)

### 2.1 Quién es dueño de cada cosa después

| Estado | Único escritor | Cambia |
|---|---|---|
| Gasto nuevo por campaña y día | `app/meli_ads/ingesta.py::ingestar_meli_ads` | queda como único |
| Historial hasta 2026-09-29 (y las filas tapadas por la API) | nadie, queda congelado | se retira `ingest_meli_ads` |
| Campaña MeLi en `ad_entity`, con su nombre | `ingestar_meli_ads` | hereda el nombre, ver 2.3 |
| Regla de lectura | `v_meli_campana_dia` (0115) | sin cambio |

### 2.2 Forma A (elegida): retirar el cargador

Se borran `app/meli/ads_ingest.py` (882 líneas), `app/meli/ads_source.py` (510), el pipeline `ingest meli-ads` y su paso en `refresh_costos.sh`. La vista, las tablas y las consultas no cambian. Sin migración.

- Un escritor y un camino para el dato nuevo.
- Los lectores no saben nada nuevo.
- El paso de `refresh_costos.sh` que lee contabilidad para anuncios desaparece; `costs`, `fx` y `ledger` siguen igual.
- **Reversible:** contabilidad conserva la tabla desde el 04-16 (hoy 1,032 filas en origen). Volver al SHA anterior y correr el cargador rellena cualquier hueco.

### 2.3 Lo que el cargador hace hoy y alguien debe heredar

`ads_ingest._entidad` es el único que crea **y renombra** las campañas MeLi en `ad_entity`. La pantalla Campañas muestra `ad_entity.name`. 1.5 cubre la creación. El nombre tiene que quedar cubierto también:

```text
# app/meli_ads/ingesta.py, dentro de la transacción de escritura de ingestar_meli_ads
INSERT INTO ad_entity (platform, kind, external_id, name)
VALUES ('meli', 'campaign', campaign_id, nombre)
ON CONFLICT (platform, kind, external_id) DO UPDATE SET name = EXCLUDED.name
 WHERE EXCLUDED.name IS NOT NULL AND ad_entity.name IS DISTINCT FROM EXCLUDED.name
```

- `nombre` es el de la fecha más nueva de la corrida que traiga nombre. Un nombre ausente no borra el publicado.
- El backfill (`--backfill-dias`) crea la campaña si falta, pero no renombra.
- `app_ingest` ya tiene `INSERT` en `ad_entity` y `UPDATE (name, listing_id)` (0001). Comprobado en producción. Sin migración.
- Si la Etapa 1 deja la creación con `DO NOTHING`, este PR la cambia al texto de arriba. Si ya renombra, este PR solo añade la prueba. No se crea una segunda función.

### 2.4 Lo que se pierde (dicho antes de retirar)

1. **Ayer aparece más tarde.** Hoy se ve desde las 08:15 UTC; después, desde las 13:35 UTC. En ese rato el Resumen lo marca sin dato. Lo que contabilidad mostraba a las 08:15 venía sin consolidar.
2. **Si la corrida de la API falla, el día queda vacío hasta la siguiente buena.** `cron-avisa` avisa. El defecto que causó los retrasos largos ya está corregido; el fallo del día de corte sí puede repetirse (2 de 31 días) y ahora hay tres intentos diarios.
3. **Un día que no concilie nunca dentro de la ventana de 7 días quedaría vacío.** No ha pasado. Que un día viejo siga sin conciliar sí pasa (el 12-21 no concilió en 5 lecturas seguidas), así que hace falta que además haya fallado en su corte. `--backfill-dias` aplica la misma conciliación y no lo arregla; lo arregla volver a cargar desde contabilidad (reversa de 2.2).

Los tres son retrasos o necesitan dos fallos seguidos. Ningún dato se borra en ningún lado.

### 2.5 Forma B (descartada): simplificar el cargador a rellenar huecos

El cargador escribiría solo campaña y día sin fila de la API, sin relojes `as_of`/`futuro` ni huellas.

- Conserva los puntos 1 a 3 de arriba.
- Mantiene dos escritores de `ad_entity`, la copia diaria de la SQLite y un módulo de unos cientos de líneas para un camino que hoy sirve 0 de 360 filas dentro de la cobertura de la API.
- Obliga a reescribir el cargador de todos modos: es código nuevo, no menos código.

La regla del encargo es: retirar si no se pierde ningún día que hoy se ve y la API puede llenar lo nuevo. La medición lo cumple. B sería la elegida si hubiera un solo día sin fila de API que solo contabilidad tuviera dentro de su cobertura.

### 2.6 Regla 2: todos los llamadores y referencias

Búsqueda sobre `39fff0d0`:

```text
rg -ln "app\.meli\.ads_source|app\.meli\.ads_ingest|from app\.meli import.*ads_|ads_ingest\.|ads_source\.|accounting_meli_ads" --glob '!graphify-out/**' .
rg -n "ads_metric_observation|v_metric_latest|v_meli_campana_dia" app
```

| Sitio | Qué es | En el PR |
|---|---|---|
| `app/cli.py` (despacho `meli-ads`, `choices`, ayuda) | único llamador de producción | se quita |
| `app/meli_ads/__init__.py` (docstring) | nombra al dueño viejo | se actualiza |
| `tools/refresh_costos.sh:77` y su copia en goncloud | único llamador programado | se quita |
| `tests/test_meli_ads_ingest.py` (2,320 líneas) | prueba del cargador | se borra |
| `tests/test_meli_gasto_unico.py` | siembra contabilidad con el cargador | siembra por SQL |
| `tests/test_cli.py:367` | despacho de `ingest meli-ads` | se cambia por el rechazo |
| `tests/test_conciliar_meli_ads.py` | puerta de activación del cargador | se borra; el script de evidencia queda |
| `docs/DEPLOY.md` (525, 560, sección RESUMEN-ADS-01, 1433) y `docs/DATABASE.md` (sección de la vista y "reutiliza esta tabla") | documentación viva | se actualiza |
| `docs/evidencia/**`, `docs/superpowers/**`, `plans/**`, `migrations/0106`, `0114`, `0115` | historia o migraciones aplicadas | no se tocan |

`app/` lee las filas `meli` de `ads_metric_observation` solo a través de `v_meli_campana_dia`. Los demás lectores de esa tabla son de Amazon. Ningún otro proceso lee la fuente `accounting_meli_ads_campaigns` de `ingest_run`. Tras el cambio, repetir la búsqueda en `app`, `tools` y `tests` debe devolver solo historia.

## 3. Matriz de fallos (`AGENTS.md`)

| Frontera | (1) Nivel y por qué | (2) Timeout, 429/500, 401/403, vacío o incompleto | (3) Pieza vecina apagada o lectura fallida | (4) Cambio de modo, cierre del día, reinicio | (5) Prueba (entrada real) |
|---|---|---|---|---|---|
| Product Ads GET (`ingestar_meli_ads` con `FuenteMeliAds`) | Campaña y día: la fuente publica y se concilia a ese grano | Sin cambios: transitorios reintentan; 401/403, respuesta vacía o paginación truncada dejan 0 filas y `ok=false`. Nada se marca perdido. El día queda sin dato, no en 0 | Contabilidad ya no cubre. Cron apagado: los días nuevos quedan sin dato y `cron-avisa` avisa a las 24 h | El modo de propuestas no apaga la ingesta. El día en curso no se escribe. La corrida siguiente relee 7 días | `ingestar_meli_ads` con cliente que lanza 401 y `GET /api/dashboard/resumen?canal=meli`: el día sale nulo y `completo=false`; una segunda corrida buena lo llena |
| Respuesta incompleta (200 sin una campaña) | Campaña y día | Si sus anuncios sí llegan, no concilia. Si faltan campaña y anuncios, esa fila falta y la suma del día queda corta sin marca (P2, 4.4) | Sin respaldo | La corrida siguiente la completa | `ingestar_meli_ads` con 3 de 4 campañas y luego las 4 |
| Día que no concilia | Día, por la conciliación | Corte: cae la corrida completa. Día viejo: se salta y conserva lo guardado; sin fila previa queda sin dato (2.4, punto 3) | Sin respaldo | 3 intentos diarios; 7 días de ventana | `ingestar_meli_ads` con un día viejo descuadrado y sin fila previa: `dias_sin_conciliar` lo nombra y el Resumen lo da sin dato |
| Escritura de `ad_entity` (alta y nombre) | Campaña: es la llave de la tabla | Nombre ausente no borra. Error de la base revierte la corrida entera (`ok=false`) | Si la escritura falla, no hay métricas huérfanas: misma transacción | Reinicio a la mitad: nada escrito. Reintento: no-op | `ingestar_meli_ads` con campaña nueva y luego renombrada, con `SET ROLE app_ingest`; `GET /api/dashboard/campanas?platform=meli` muestra el nombre nuevo una sola vez |
| Historial de contabilidad (`ads_metric_observation`) | Campaña y día | Ya no hay lectura externa. Lectura de la base fallida: el endpoint falla como hoy | No depende de la SQLite | Append-only por triggers: nadie puede borrarlo. Sin escritor, queda fijo | Sembrar filas viejas por SQL, correr `ingestar_meli_ads`, `GET /api/dashboard/resumen` (periodo anterior incluido) y `/campanas`: las dos fuentes, sin duplicar |
| `refresh_costos.sh` (`costs`, `fx`, `ledger`) | Pipeline: cada uno sella su corrida | Sin cambio para los tres | Un fallo de uno no tumba a los otros. El script viejo contra el código nuevo fallaría en `meli-ads` y avisaría: por eso se instala antes que el código | El script nuevo funciona con el código viejo y con el nuevo | Prueba del texto: los `corre` son exactamente `costs`, `fx`, `ledger`; `bash -n`; tick real de las 08:15 |
| CLI (`app.cli.main`) | Pipeline | `ingest meli-ads` sale 2 sin abrir conexión | No aplica | No aplica | `cli.main(["ingest", "meli-ads", "--sqlite", ruta])` sale 2; `meli-ads-detalle` sigue despachando |

## 4. PR de código, despliegue y comprobación

### 4.1 Unidades, en este orden, un solo PR

1. **El nombre y el alta quedan en la API.** Pruebas de 3 (filas de `ad_entity`) en rojo, luego el cambio en `ingesta.py`. Verde antes de borrar nada.
2. **Las pruebas dejan de depender del cargador.** En `test_meli_gasto_unico.py`, `_contabilidad` pasa a sembrar por SQL. Las expectativas no cambian: la API falsa usa los mismos nombres (`Campana <id>`). La única que depende de "solo contabilidad crea la campaña" (`test_campana_de_la_api_sin_ad_entity_aparece_tras_la_ingesta_de_contabilidad`) se ajusta a 1.5, si la Etapa 1 no lo hizo ya, con la razón escrita en el PR. Verde con el cargador todavía presente.
3. **Retiro.** Prueba del rechazo de `ingest meli-ads` y del texto de `refresh_costos.sh` en rojo; luego borrar módulos, despacho, paso del script y pruebas del cargador. Verde.
4. **Documentación** (`DEPLOY.md`: queda una nota corta con la reversa; `DATABASE.md`: el historial está congelado) y `graphify update .`.

El PR pega la salida en rojo y en verde, y la búsqueda de 2.6 repetida. Las pruebas de conservación del historial pasan antes y después; no se presentan como rojo/verde. No cambian pantallas, textos ni selectores: las fichas de `verify-orbit` quedan igual y se comprueban Resumen y Campañas. PostgreSQL local en `127.0.0.1:55449`.

### 4.2 Despliegue (separado de 2.3)

Antes: Etapa 1 desplegada y comprobada, y una campaña dada de alta o conservada por `ingestar_meli_ads` sin error en `ingest_run`. Lejos de las 05:00 a 05:50 UTC, 08:15 y 13:35/17:35/21:35 UTC. Los trabajos `at` 71, 72 y 73 no se tocan.

1. Guardar la foto de antes (4.3).
2. Guardar `refresh_costos.sh` actual como `refresh_costos.sh.pre-2.4`. Instalar el nuevo desde el SHA aprobado, con `git show`, `sha256sum` en ambos lados, `bash -n` e `install -m 0755`. El SSH a goncloud entra como `root`; no usa `sudo`. `desplegar.sh` no instala este archivo.
3. `desplegar.sh --ensayo`, `desplegar.sh`, `checklist.sh`.

**Reversa:** `rollback.sh` y restaurar `refresh_costos.sh.pre-2.4`. Si hubo huecos, el cargador los rellena en su siguiente corrida.

### 4.3 Comprobación en producción (solo lectura)

1. Antes y después, con la misma fecha y sin ingesta en medio: las tablas 1.1 y 1.2, `GET` del Resumen MeLi (30, 90 y `desde=2026-04-16`), Campañas MeLi, Resumen de Amazon MX y US, `/precios`, `/cortes` y `/promociones`. **Todo idéntico**, incluido `last_ingest_at`. Cualquier diferencia detiene y revierte.
2. `app.cli ingest --help` del contenedor ya no ofrece `meli-ads`.
3. Primer tick de las 13:35 UTC: `meli_ads_detalle` ok, ayer visible en Resumen y Campañas, nombres sin cambio.
4. Primer tick de las 08:15 UTC: `costs`, `fx` y `ledger` con `rc=0`, y ninguna corrida nueva de `accounting_meli_ads_campaigns`. No se corre el script a mano: escribe costos.

El alta y el renombre de una campaña no se pueden probar en producción sin que David cree o renombre una. Se dice así en el cierre.

### 4.4 Notas P2 (regla 4: nada aplazado en silencio)

Van al issue de seguimiento del encargo y al `PENDIENTE` del cierre.

- Ayer se ve desde las 13:35 UTC y no desde las 08:15. Una corrida temprana extra de la API lo acortaría; no entra aquí, porque cambia el cron y a las 08:15 MeLi aún no consolida.
- Un día sin conciliar ni en su corte ni después queda vacío y solo se recupera con la reversa. En Campañas la suma de 30 días queda corta sin marca.
- Una campaña y sus anuncios ausentes en un 200 dejan corta la suma del día sin marca.
- Si la API estuviera caída más de 7 días hay que correr `ingest meli-ads-detalle --backfill-dias N` a mano por el agente. No medí hasta cuántos días atrás responde la API (el relleno inicial cubrió desde el 09-30).
- `v_meli_campana_dia` conserva para siempre su rama de contabilidad: es el historial.

## 5. Veredicto de la revisión independiente (Opus)

- **Revisor:** Claude Opus.
- **Ronda 1**, sobre `34ccc80326b63c613d9ac09870c0171ee9043e09` (corrida `99fa9476-b083-45b5-b0bc-46fcefd88c8c`): **aprobado sin cambios obligatorios**, 0 P0/P1 abiertos.

Notas P2 de Opus, no bloqueantes. Aplican al PR de código y al `PENDIENTE` del cierre:

1. Un dia faltante afecta mas de lo que dice el plan: cada manana hasta las 13:35 UTC, el Resumen dejara sin ACoS ni ROAS al grupo MXN (que incluye Amazon MX), anulara la comparacion de MeLi si el periodo anterior esta completo y en Campanas la suma de 30 dias quedara corta (mas tiempo si falla la corrida de la API).
2. El nombre de la campana podria retroceder: conservar la regla actual de no sobreescribir el nombre si la fila mas nueva viene sin el (al pasar el alta/nombre a la ingesta API en 1.5/2.4).
3. La reversa pierde utilidad con el tiempo al volver a un SHA anterior: documentar en DEPLOY.md como correr el cargador desde una imagen anterior si hiciera falta.

La nota 2 manda sobre 2.3 donde dice "la fecha más nueva de la corrida que traiga nombre": si la fila más nueva viene sin nombre, no se toca el publicado.

**Nota operativa:** la sesión de Opus en Windows recibió un rechazo de permiso en `gh api` y `ao review submit`. El veredicto se tomó textual de su salida.
