# Evidencia de corridas nocturnas posteriores al despliegue — SP-API 02 (2026-11-29 UTC)

- **Complementa:** `docs/evidencia/sp-api-02/ejecucion/C.1/NOTA.md` (cierre del 2026-10-22, SHA `f273213`, donde aún no había corrido la nocturna del 2026-10-23 05:00 UTC).
- **Fuente consultada (solo lectura en `goncloud`, `2026-11-29 UTC`):** `/mnt/data/appdata/orbit/logs/spapi-diario.log`, crontab de `gon` (`job_key=spapi:diario` `00 5 * * *`) y tabla `ingest_run` en producción.

---

## 1. Resumen acumulado posterior al despliegue (`2026-10-23` → `2026-11-28`, 37 días)

| Fuente (`ingest_run`) | Corridas `ok=True` | Corridas `ok=False` | Rango observado |
|---|---:|---:|---|
| `spapi_inventario` | **76** | **0** | `2026-10-23` → `2026-11-28` |
| `spapi_listings` | **74** | **0** | `2026-10-23` → `2026-11-28` |
| `spapi_orders` | **112** | **0** | `2026-10-23` → `2026-11-29` |
| `spapi_pricing` | **73** | 6* | `2026-10-23` → `2026-11-28` |

\* Los 6 `ok=False` de `spapi_pricing` ocurrieron entre `2026-11-23` y `2026-11-25` por un HTTP `400 InvalidInput` de ASIN inválido (`B0851T6TH9`), corregido el `2026-11-25` en PR `#776` (`c16c8c55`). Ningún `429` tiró la corrida nocturna.

Conteos en `/mnt/data/appdata/orbit/logs/spapi-diario.log`:
- **164** reintentos `spapi 429 ...` absorbidos con backoff (`2.0s`, `4.0s`) sin fallar la fuente.
- **3** repeticiones al final (`repito spapi_pricing amazon_mx (segundo y ultimo intento)`) ejecutadas por `scripts/spapi-diario.sh` durante el incidente `400` del 23–25 nov, acreditando también el bloque B en producción.

---

## 2. Primera corrida nocturna con el código nuevo (`2026-10-23 05:00 UTC`)

Todas las **8/8** ingestas terminaron `ok=True` (`run=1027..1034`), absorbiendo **6 respuestas `429`** (incluidas 2 en `spapi_inventario amazon_mx`, justo la fuente que había caído el `2026-10-22` con el código viejo):

```text
=== 2026-10-23T05:00:01Z spapi_orders amazon_mx ===
spapi_orders amazon_mx: run=1027 escritas=29 omitidas=0 paginas=1 aviso=None
=== 2026-10-23T05:00:03Z spapi_orders amazon_us ===
spapi_orders amazon_us: run=1028 escritas=2 omitidas=0 paginas=1 aviso=None
=== 2026-10-23T05:00:05Z spapi_listings amazon_mx ===
spapi_listings amazon_mx: run=1029 escritas=342 omitidas=0 skus=342 llamadas=342 segundos=85.8
=== 2026-10-23T05:01:32Z spapi_listings amazon_us ===
spapi_listings amazon_us: run=1030 escritas=176 omitidas=0 skus=176 llamadas=176 segundos=43.8
=== 2026-10-23T05:02:16Z spapi_inventario amazon_mx ===
spapi 429 GET /fba/inventory/v1/summaries intento=1 espera=2.0s sin Retry-After
spapi 429 GET /fba/inventory/v1/summaries intento=1 espera=2.0s sin Retry-After
spapi_inventario amazon_mx: run=1031 escritas=1071 omitidas=0 paginas=22 aviso=None llamadas=22 segundos=15.8
=== 2026-10-23T05:02:33Z spapi_inventario amazon_us ===
spapi_inventario amazon_us: run=1032 escritas=1071 omitidas=0 paginas=22 aviso=None llamadas=22 segundos=14.1
=== 2026-10-23T05:02:48Z spapi_pricing amazon_mx ===
spapi 429 GET /products/pricing/v0/items/B0849KPBG9/offers intento=1 espera=2.0s sin Retry-After
spapi 429 GET /products/pricing/v0/competitivePrice intento=1 espera=2.0s sin Retry-After
spapi 429 GET /products/pricing/v0/competitivePrice intento=1 espera=2.0s sin Retry-After
spapi_pricing amazon_mx: run=1033 escritas=342 omitidas=0 asins=342 llamadas=684 segundos=1373.1
=== 2026-10-23T05:25:42Z spapi_pricing amazon_us ===
spapi 429 GET /products/pricing/v0/competitivePrice intento=1 espera=2.0s sin Retry-After
spapi_pricing amazon_us: run=1034 escritas=176 omitidas=0 asins=176 llamadas=352 segundos=704.8
```

---

## 3. Última corrida nocturna verificada (`2026-11-28 05:00 UTC`)

Las **8/8** ingestas terminaron `ok=True` (`run=1986..1993`, `05:00:01Z` → `05:36:42Z`), absorbiendo **5 respuestas `429`** (`1` en `spapi_inventario amazon_mx` y `4` en `spapi_pricing amazon_mx`):

| `run` | Fuente | Plataforma | `ok` | `rows_written` | `llamadas` | Inicio → fin (UTC) |
|---:|---|---|---|---:|---:|---|
| 1986 | `spapi_orders` | `amazon_mx` | `True` | 19 | — | `05:00:02` → `05:00:04` |
| 1987 | `spapi_orders` | `amazon_us` | `True` | 2 | — | `05:00:05` → `05:00:06` |
| 1988 | `spapi_listings` | `amazon_mx` | `True` | 281 | 342 | `05:00:08` → `05:01:24` |
| 1989 | `spapi_listings` | `amazon_us` | `True` | 127 | 176 | `05:01:26` → `05:02:07` |
| 1990 | `spapi_inventario` | `amazon_mx` | `True` | 1071 | 22 | `05:02:08` → `05:02:21` |
| 1991 | `spapi_inventario` | `amazon_us` | `True` | 1071 | 22 | `05:02:23` → `05:02:33` |
| 1992 | `spapi_pricing` | `amazon_mx` | `True` | 335 | 677 | `05:02:35` → `05:25:16` |
| 1993 | `spapi_pricing` | `amazon_us` | `True` | 167 | 343 | `05:25:17` → `05:36:42` |

Con esto queda cerrado el seguimiento documental de **SP-API 02**.
