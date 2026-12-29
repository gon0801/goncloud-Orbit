# MELI FIXES 02 · Etapa 2 · Bloque 2.4: una sola fuente para el gasto de anuncios de MeLi por campaña y día

Hoy el Resumen y la tabla de campañas leen el gasto de Mercado Libre Ads que llegó por contabilidad. Las propuestas leen el que llegó por la API. Este bloque hace que todos lean lo mismo: la fila de la API cuando existe y, si no, la de contabilidad. No borra ni reescribe historial. No escribe en ninguna plataforma.

- **Base medida:** `65a667d0`. Antes de programar, confirmar líneas sobre la base que quede tras la Etapa 1.
- **Orden:** el código se integra después de que la Etapa 1 esté desplegada y comprobada. Se despliega solo, separado de 2.3.
- **Implementador:** Sonnet. **Revisor:** Opus.

## 1. Estado actual

### 1.1 Las dos copias

| | Contabilidad | API |
|---|---|---|
| Tabla | `ads_metric_observation` (`platform='meli'`, `kind='campaign'`) | `meli_ads_campana_obs` (vista `v_meli_ads_campana_latest`) |
| Escritor | `app/meli/ads_ingest.py` + `ads_source.py` | `app/meli_ads/ingesta.py` |
| Origen | SQLite de contabilidad; `sync_meli_ads.py` corre cada 2 h y vuelve a pedir 90 días | API Product Ads, ventana de 7 días cerrados |
| Cuándo entra a Orbit | una vez al día, 08:15 UTC (02:15 en México) | 13:35, 17:35 y 21:35 UTC |

### 1.2 Lectores (todos)

| Lector | Entrada real | Lee hoy | ¿Cambia? |
|---|---|---|---|
| Resumen: totales, serie y periodo anterior (`dashboard_resumen._SQL_DIAS`) | `GET /api/dashboard/resumen`, pantalla Resumen | contabilidad (`v_metric_latest`) | sí |
| Resumen: último día con datos (`_SQL_MAX_METRIC_DATE`) | igual | contabilidad | sí |
| Resumen: última ingesta (`_SQL_LAST_INGEST`) | igual | contabilidad | sí |
| Campañas 30 días (`api_dashboard._SQL_CAMPANAS_30D`) | `GET /api/dashboard/campanas`, pantalla Campañas | contabilidad | sí |
| Propuestas y medición a 14 días (`meli_ads/ciclo.py`) | `meli-ads-evaluar`; se ven en `/cortes` | API | no |
| TACoS (`v_tacos`), cabecera de goals en `/precios` | `api_precios._tacos_precio` | contabilidad, pero el gasto sale nulo para MeLi | no |
| Watermark de cabecera (`_SQL_CHROME_WATERMARK`) | `GET /api/dashboard/chrome` | agrupa también `meli`, pero solo publica Amazon | no |
| Estado propio de la ingesta de contabilidad (`ads_ingest`: `_SQL_ULTIMAS`, `_SQL_MAX_OBSERVADO`, `_SQL_MAX_AS_OF`) | `ingest meli-ads` | contabilidad | no |

No llegan a filas `meli`: optimizador, `/status`, `metricas_listas`, pantallas de dinero, ruido y dañadas, ubicaciones, presupuestos, impulso, cobertura, contribución y margen objetivo (usan solo Amazon o solo `keyword`/`product_target`). El motor de precios y la estimación no leen gasto de anuncios.

`v_tacos` suma `gasto_ads` solo de filas `keyword` y `product_target`. MeLi solo tiene filas `campaign`. En producción, los 8 meses de MeLi dan `gasto_ads` y `tacos_pct` nulos. Ya era así antes de este bloque y queda fuera: cambiarlo cambiaría lo que muestra `/precios`.

El libro contable también guarda cargos `fee_type='ads'` de MeLi por día, sin campaña. Es otro grano y ninguna pantalla de MeLi lo lee. Fuera de alcance.

### 1.3 Medición en producción (solo lectura, 2026-12-29 07:41 a 07:46 UTC)

Método: `ssh goncloud`, `docker exec -i orbit-app-1 python -`, `ORBIT_DSN_READ` con `app.db.aplicar_host_override` y `default_transaction_read_only=on`. La SQLite de contabilidad se abrió con `mode=ro`.

| Fuente en Orbit | Rango | Filas vigentes | Costo | Ingreso atribuido |
|---|---|---|---|---|
| Contabilidad | 2026-04-16 a 2026-12-27 | 1,024 (256 días × 4) | 144,027.89 | 518,738.90 |
| API | 2026-09-30 a 2026-12-27 | 356 (89 días × 4) | 55,573.77 | 223,684.33 |

- **Huecos:** la API no tiene ningún día faltante en su rango. No hay ninguna fila de la API sin contraparte en contabilidad.
- **Solo contabilidad:** 668 filas, 2026-04-16 a 2026-09-29, costo 88,499.94. Este historial se sigue leyendo.
- **Filas comunes:** 356. El ingreso coincide en todas. El costo, los clics y las impresiones difieren en 2.
- **Últimos 30 días:** 116 filas comunes, 2 distintas, 45.82 de diferencia (13,898.50 contra 13,944.32).

| Día | Campaña | Costo contabilidad / API | Clics contabilidad / API |
|---|---|---|---|
| 2026-12-27 | 356150383 | 72.15 / 76.40 | 35 / 225 |
| 2026-12-27 | 356150418 | 155.22 / 196.79 | 72 / 104 |

La tabla de los 89 días va en un comentario del PR de este plan.

### 1.4 Por qué difieren

- **Es el momento de la lectura, no la fuente.** La SQLite de contabilidad tal como estaba a las 06:00 UTC coincide con la API en las 356 filas comunes, en costo, ingreso, clics e impresiones.
- Orbit copia contabilidad una vez, a las 08:15 UTC, dos horas después de cerrar el día en México. MeLi todavía no consolidó ese día. La API lo lee más tarde.
- Contabilidad en Orbit se corrige al día siguiente: de 116 revisiones desde el 2026-11-04, 115 llegaron con 2 días o menos (107 cambiaron el costo) y 1 con 3 días, sin cambio de costo.
- En la API hay 356 observaciones para 356 claves campaña/día. Desde el 2026-11-29 ningún valor cambió después de leerlo.
- **Predicción sin comprobar:** la ingesta de las 08:15 UTC del 2026-12-29 debe igualar las 2 filas del 27. El PR de código vuelve a correr la comparación.

### 1.5 La API puede faltar un día

- Desde el 2026-11-29, 28 filas campaña/día entraron a la API entre 2 y 6 días tarde.
- Entre el 24 y el 28 de diciembre la corrida de las 13:35 falló completa porque un día viejo no conciliaba anuncios contra campañas. `cc894101` lo corrigió y ya está desplegado: la corrida de las 02:50 UTC del 29 salió bien.
- Con ese código, el día de corte que no concilia todavía tumba la corrida, y un día viejo que no concilia se salta.

Por eso contabilidad sigue como respaldo por fila.

## 2. Diseño (`architect`)

### Forma A (elegida): una vista de lectura con la regla

Migración `0114_meli_gasto_unico.sql`, solo aditiva:

```text
v_meli_campana_dia(
  ad_entity_id, metric_date, cost, ad_revenue, impressions, clicks, orders,
  observed_at, ingest_run_id, fuente)          -- fuente: 'api' | 'contabilidad'

api          = v_meli_ads_campana_latest JOIN ad_entity (meli, campaign, external_id = campaign_id)
               ad_revenue = total_amount, impressions = prints, orders = NULL
contabilidad = última fila por (ad_entity_id, metric_date) de ads_metric_observation,
               solo entidades meli/campaign
resultado    = api  UNION ALL  contabilidad SIN fila api para esa (campaña, día)
```

- **Dueño de la regla:** la vista. Ningún lector decide qué fuente usar.
- **La fila gana completa.** Si la API tiene la fila, sus nulos se quedan nulos. No se mezclan columnas.
- **`orders` sigue nulo.** La API da unidades, no órdenes. No se renombran.
- **Permisos:** `GRANT SELECT` a `app_read`, con comprobación en la propia migración.
- **Sonda:** `SELECT coalesce(has_table_privilege('app_read', to_regclass('public.v_meli_campana_dia'), 'SELECT'), false)`.
- **Reversa:** `0114_reversa_meli_gasto_unico.sql` con `DROP VIEW v_meli_campana_dia`.

En Python, las cuatro consultas pasan a plantillas con la fuente:

```python
def fuente_campana(plataforma: str, por_defecto: str) -> str:
    """'v_meli_campana_dia' para meli; para Amazon, la tabla o vista de hoy."""
```

El SQL de Amazon queda igual, carácter por carácter. `_SQL_CAMPANAS_30D` se conserva como la variante de Amazon (una prueba la analiza). `_SQL_DIAS_A_LA_EDAD` no cambia: MeLi no publica madurez y su periodo anterior usa `_SQL_DIAS`.

El cuerpo de la vista se ejecutó en producción como consulta, sin crear nada:

| Comprobación | Resultado |
|---|---|
| Claves perdidas / nuevas / con valor distinto frente a la lectura de hoy | 0 / 0 / 2 (las del 27) |
| Claves duplicadas | 0 |
| Filas por fuente | 356 api, 668 contabilidad |
| Suma por día de 31 días (una corrida de `EXPLAIN ANALYZE`) | 58 ms la lectura de hoy, 1 ms la nueva |

### Forma B (descartada): la ingesta de la API escribe en `ads_metric_observation`

Los lectores no cambian. Se descarta:

- La tabla es append-only. Lo escrito no se puede quitar, así que no hay reversa.
- `ads_ingest` exige un `as_of` legible en cada `source_report_id` vigente de MeLi. Una fila de otro escritor detiene su ingesta.
- Si contabilidad trae un valor distinto a las 08:15, lo escribe encima y los dos escritores se pisan.

### Forma C (descartada): corte fijo por fecha (antes del 30 de septiembre contabilidad, después API)

Un día que la API no tenga quedaría vacío aunque contabilidad lo tenga.

### Lo que este bloque no retira

La ingesta de contabilidad sigue escribiendo. Lo que se retira es su lectura en todo día que la API cubre. Si se apagara la escritura, los días de 1.5 quedarían sin respaldo. El costo de dejarla es que la tabla sigue creciendo con una copia que casi nunca se lee. El historial anterior al 30 de septiembre se sigue leyendo de esa tabla en cualquier caso.

## 3. Matriz de fallos (`AGENTS.md`)

| Frontera | (1) Nivel y por qué | (2) Timeout, 429/500, 401/403, vacío o incompleto | (3) Pieza vecina apagada o lectura fallida | (4) Cambio de modo, cierre del día, reinicio | (5) Prueba (entrada real) |
|---|---|---|---|---|---|
| Ingesta de la API (`meli_ads_campana_obs`) | Campaña y día: la fuente publica y se concilia a ese grano | Sin cambios en la ingesta. Los transitorios se reintentan en `FuenteMeliAds`; 401/403, respuesta vacía o paginación truncada dejan 0 filas y `ok=false`. La vista solo ve corridas `ok`. Nada se marca perdido | Cron apagado: los días nuevos salen de contabilidad | El modo de propuestas no apaga la ingesta. El día en curso no se escribe. Un reinicio a la mitad no deja filas parciales (una transacción) | `ingestar_meli_ads` con cliente falso que lanza 401 y luego `GET /api/dashboard/resumen?canal=meli`: se ve contabilidad |
| Historial de contabilidad | Campaña y día: es la llave de la tabla | La ingesta lee una SQLite local. Si falla, `ok=false` y 0 filas; lo guardado se sigue leyendo. Archivo vacío: no-op | Contabilidad apagada: la API cubre los días nuevos de las campañas ya conocidas y el historial no se mueve. Una campaña nueva no tiene `ad_entity` (solo la crea `ads_ingest`), así que su gasto no sale en la vista hasta que contabilidad vuelva a correr (P2) | Sin `UPDATE` ni `DELETE` (triggers append-only). Reintento exacto: no-op, como hoy | `ingest_meli_ads` con SQLite de prueba: un día que la API no tiene aparece en el Resumen. Fila de API sin `ad_entity`: la vista no la muestra, y aparece después de `ingest_meli_ads` |
| Respuesta incompleta de la API (falta una campaña en un 200) | Campaña y día: el respaldo es por fila, no por día | Si faltan la campaña y sus anuncios, la corrida concilia y solo esa fila sale de contabilidad. Si sus anuncios sí llegan, no concilia y aplica la última fila de esta tabla | Sin contabilidad y sin fila de API: el día queda incompleto, como hoy, nunca en cero | El siguiente intento (17:35 o 21:35) la completa y la vista cambia sola | API con 3 de 4 campañas en un día: el Resumen suma las 3 de la API y la cuarta de contabilidad, sin duplicar |
| Lectores Resumen y campañas | Campaña y día, sumado después | Si la vista falla, el endpoint falla como hoy. No hay regreso silencioso a la tabla vieja: serían dos fuentes. Vista sin filas: "sin dato", no 0 | Propuestas apagadas: no afecta | El día cerrado y la ventana no cambian. Entre las 08:15 y las 13:35 UTC, ayer se ve con contabilidad; después, con la API | `GET /api/dashboard/resumen` y `GET /api/dashboard/campanas`: API gana donde existe, contabilidad donde no, periodo anterior incluido |
| TACoS y `/precios` | Mes y plataforma (`v_tacos`), sin cambios | Sin cambios | Sin cambios | Sin cambios | Las pruebas existentes de `v_tacos` y `/precios` pasan sin cambiar lo esperado |
| Migración `0114` y reversa | Una vista, sin tocar tablas | `desplegar.sh` la aplica en una transacción y verifica la sonda. Si falla, aborta antes de cambiar el código | El código nuevo sin la vista rompería el Resumen; `desplegar.sh` aplica migraciones antes que código | Si el código regresa, la vista queda sin uso. La reversa solo se corre después de regresar el código | Aplicar `0114`, comprobar sonda y permiso de `app_read`, aplicar la reversa y volver a aplicar |
| Fallo o corrida incompleta de la API | Corrida completa en el día de corte; día en los anteriores (código actual) | Falla el corte: ayer sale de contabilidad hasta el reintento. Falla un día viejo: queda el último valor de la API o, si nunca entró, el de contabilidad | `cron-avisa` ya avisa la corrida fallida | Reinicio: la corrida siguiente vuelve a leer 7 días | Corrida con un día viejo sin conciliar y sin fila previa: el Resumen muestra contabilidad para ese día |

### Riesgo anotado (P2)

La API vuelve a leer 7 días y contabilidad 90. Una corrección de MeLi posterior a 7 días quedaría en contabilidad y la vista seguiría con la API. No se ha visto: ninguna revisión de costo pasa de 2 días. Se corrige a mano con `ingest meli-ads-detalle --backfill-dias N`.

## 4. PR, pruebas, despliegue y comprobación

**Un PR de código**, en este orden:

1. Pruebas de la matriz en `tests/test_meli_gasto_unico.py`, en rojo sobre la base.
2. Migración `0114` y su reversa.
3. `fuente_campana` y las cuatro consultas.
4. `docs/DATABASE.md`, la sección de MeLi Ads de `docs/DEPLOY.md` y `graphify update .`.

Las pruebas existentes pasan sin cambiar lo que esperan. No cambian selectores ni textos, así que las fichas `resumen.md` y `campanas.md` quedan igual; se comprueban ambas pantallas con `verify-orbit`. PostgreSQL local en `127.0.0.1:55449`.

**Antes de integrar**, repetir en producción (solo lectura) la comparación día por día con ambas fuentes, después de las 08:15 UTC, y dejar la tabla en el PR.

**Despliegue:** `desplegar.sh --ensayo`, `desplegar.sh`, `checklist.sh`. Solo, separado de 2.3. No cambia el crontab ni ningún modo.

**Paridad en producción**, sin esperar días nuevos:

1. En una hora sin ingestas (lejos de 08:15, 13:35, 17:35 y 21:35 UTC), guardar antes del despliegue: Resumen MeLi con `desde=2026-04-16` y `hasta=<ayer>`, campañas MeLi, Resumen de Amazon MX y US, `/precios` y `/cortes`.
2. Con el cuerpo de la vista como consulta, anotar las claves campaña/día cuyo valor debe cambiar.
3. Después del despliegue, repetir las mismas llamadas.
4. Aceptado si: MeLi difiere solo en las claves anotadas y en `last_ingest_at`; los días anteriores al 30 de septiembre son idénticos; Amazon, `/precios` y `/cortes` son idénticos.
5. Con SQL: cada día de la vista iguala a la API donde la API tiene fila y a contabilidad donde no.

Cualquier otra diferencia detiene el despliegue y se revierte el código.

## 5. Revisión independiente

- **Revisor:** Claude Opus (`claude-code / opus`).
- **Ronda 1**, sobre `23f8ce4644855abc8b939a385f6f00f2bd8ca686` (corrida `e5bbb602-a7fc-4efd-ac79-4097dbf92364`): **aprobado sin cambios obligatorios**, 0 P0/P1 abiertos. Confirmó las consultas afectadas, las reglas de ambas ingestas, los horarios de la API y que la migración `0114` está libre.
- **Nota P2, no bloqueante, para el PR de código:** una campaña nueva con contabilidad caída. `ad_entity` de MeLi solo se crea en `app/meli/ads_ingest.py`, y la vista une contra ella, así que ese gasto no se ve hasta que contabilidad vuelva a correr. Quedó anotado en la matriz, con la prueba de una fila de API sin `ad_entity`.
- **Nota operativa:** la sesión de Opus en Windows recibió un rechazo de permiso en `gh api` y `ao review submit`. El veredicto se tomó textual de su salida.
