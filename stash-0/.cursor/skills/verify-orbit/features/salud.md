# Salud

Salud muestra, por plataforma (`amazon_us`, `amazon_mx`), el ultimo ciclo (status, mode, decisiones, applies, avisos de propuesta y destino harvest), ingesta Ads principal (`amazon_ads_reports_v3`), skips del ciclo, quota del dia, SP-API (`spapi_orders`, `spapi_pricing`, `spapi_listings`, `spapi_inventario`), Precios, Avisos de campana, watermark/sync y el historico de 14 ciclos (el h3 dice `Historico (14d)`), ademas de la tarjeta hermana `Jev — señal por búsqueda-en-grupo`. Un ciclo `done` con Telegram caido debe verse en rojo, no "perfecto".

## Sub-features

- `salud-nav` abre `/salud` y marca `aria-current="page"`.
- `salud-ciclo` muestra `#<id>`, started_at, `decisiones:`, `applies:` (el 0 de shadow es dato), `Avisos de propuesta: <N> pendientes` y destino harvest condicional.
- `salud-ads-ingest` bloque `Ingesta Ads principal` con tabla `aria-label="Reportes Ads"` e incidentes abiertos.
- `salud-skips` dibuja `canvas#skips-<plataforma>` desde `script#datos-skips-<plataforma>`.
- `salud-quota` tabla `Quota del dia` (`Forma | Usado | Cap | Estado`, donde `Estado` pinta el chip de `fuente` y `saturada`). Cap nulo se pinta `— (sin clave)` o `— (config rota)`.
- `salud-spapi-precios-avisos` tablas/bloques `SP-API`, `Precios` (`#bloque-precios-<plataforma>`) y `Avisos de campaña` (`#bloque-avisos-campana-<plataforma>`).
- `salud-historico` tabla `Historico (14d)`: ultimos 14 ciclos, no 14 dias de calendario.
- `salud-jev` tarjeta hermana `Jev — señal por búsqueda-en-grupo` (clave `jev` en la raiz de `/api/dashboard/salud`).
- `salud-telegram` si `notes.telegram` existe, aparece `p.alerta` cuyo texto empieza `telegram: fallo del canal (` y lista las claves del dict (digest, …) `sin entregar — ver notes`. El chip `done` del h2 no pasa a alerta.
- `salud-api` `GET /api/dashboard/salud` trae `plataformas` (ciclo, skips, quota, historico, `ads_ingest`, `spapi`, `precios`, `avisos_campana`, `avisos_propuesta`, `harvest_destino`, `target_margen`) y `jev`.

## How to get to it (user POV)

- Elegir `Salud` en el nav (`<a href="/salud">`).

## Driving it with curl

Preconditions:

- Doctor en verde.
- Semilla: ciclo `done` / `shadow` en amazon_us con `decisiones` 2, `applies` 0 y skip `estado_no_enabled`.

- **Abrir Salud.** Corre `curl -sS "$BASE/salud"`. Status 200. El HTML contiene `data-pantalla="salud"` y `h2` `Salud — ultimo ciclo, historico 14d y skips`.
- **Leer el ultimo ciclo.** Hay una tarjeta `amazon_us` con chips `done` y `shadow`, texto `decisiones: 2` y `applies: 0` (no `—`).
- **Ver skips.** Existe `id="skips-amazon_us"` y `id="datos-skips-amazon_us"`.
- **Ver quota e historico.** El HTML contiene `Quota del dia`, `— (sin clave)` (la semilla no pone caps) y `Historico (14d)`. Hay tarjeta `amazon_mx` aunque no tenga ciclo.
- **Confirmar lado JSON.** Corre `curl -sS "$BASE/api/dashboard/salud"`. Status 200. `plataformas.amazon_us.ultimo_ciclo.status` es `done`, `decisions_count` es `2` y `applied_count` es `0`.
- **Proof.** Guarda HTML y JSON bajo `evidence/<run_id>/salud/`.

## Gotchas

- El h3 dice `Historico (14d)`. El SQL es `ORDER BY id DESC LIMIT 14` (ultimos 14 ciclos, no 14 dias de calendario).
- `applied_count=0` en shadow es el caso normal. Pintarlo como `—` fue un bug de presentacion.
- Quota con `cap` null se muestra `— (sin clave)` o `— (config rota)`, nunca un tope 0 inventado.
- La nota `telegram` es la unica visibilidad del canal caido. El HTML no es la frase corta `telegram: fallo del canal`: concatena las keys. Si el JSON trae `notes.telegram` y no hay `p.alerta`, es regresion. La semilla baseline no trae esa nota.
- Watermark (`v_metric_latest`) y `synced_at` pueden ser `—` si no hay estado: eso es dato faltante, no fallo.
- `MOTIVOS_ES_SALUD` traduce `estado_no_enabled`, `campana_no_enabled`, `grupo_no_enabled`, `entidad_inerte`, `politica_apagada`, `sin_target`, los motivos de `niveles_v3`, abstenciones v2 y motivos de destino de harvest. La semilla baseline usa `estado_no_enabled`; cualquier motivo catalogado debe mostrar `motivo_es` en español en el canvas, no el id crudo.
