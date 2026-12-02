# Diseño arquitectónico: MeLi Ads 01 (propuestas de Mercado Libre Ads en modo solo lectura)

- **Fecha:** 2026-11-29 UTC (v3, tras revisión independiente de Fable en 3 rondas)
- **Base verificada:** `origin/master` (`ed1f6ebb`), última migración existente `0105_pausa_economica_v2.sql`
- **Autor del diseño:** Gemini 4 Neon (High) (`/architect`)
- **Revisor independiente:** **Fable** — Veredicto final **`APROBADO`** (Ronda 3, `0` P0/P1; Ronda 1: 8/8 P0/P1 resueltos; Ronda 2: 1/1 P1 resuelto + P2 clave incorporados)
- **Decisiones del dueño fijadas (2026-11-28/29):**
  1. **Alcance:** solo lectura / propuestas (escritura Product Ads revalidada y bloqueada por MeLi con `HTTP 401 mclics.campaigns.exceptions.UnauthorizedException`; el dueño descartó solicitar permiso de escritura).
  2. **ACoS:** sobre ventas **totales** (`direct_amount + indirect_amount`, igual que el panel de Mercado Libre).
  3. **Ventana de fuga sin ventas:** **30 días** (mostrando 60 días como contexto informativo).
  4. **Paso de aumento de presupuesto:** **`+20 %`** sobre el presupuesto diario actual.
  5. **Superficie y avisos:** integradas en **Orbit junto con Amazon** (`/cortes` — *Propuestas* bajo *Oportunidades*, con campo propio `propuestas.meli` en `/api/dashboard/chrome`), **sin avisos por Telegram por propuestas**.

---

## 1. Ground: sistemas tocados en Orbit y hallazgos verificados en vivo

1. **API externa Mercado Libre Product Ads v2** (verificada en solo lectura el `2026-11-29` sobre `advertiser_id = 103273`, `MLM`, vía `ClienteMeli` solo `GET`):
   - `GET /advertising/advertisers?product_id=PADS` (`api-version: 1`) → resuelve `advertiser_id` de `MLM`.
   - `GET /advertising/MLM/advertisers/{adv}/product_ads/campaigns/search` (`api-version: 2`): campañas (`budget`, `acos_target`, `strategy`, `status`, `sov`, métricas).
   - `GET /advertising/MLM/advertisers/{adv}/product_ads/ads/search` (`api-version: 2`, `aggregation_type=ITEM`): las `79` publicaciones con `title`, `permalink`, `status`, `status_raw`, `campaign_id`, `recommended` y métricas (`cost`, `direct_amount`, `indirect_amount`, `total_amount`, `clicks`, `prints`, `units_quantity`).
   - **Estado actual vs métricas históricas:** en `campaigns/search` y `ads/search`, las métricas (`cost`, `total_amount`, etc.) corresponden al rango `date_from..date_to` pedido, mientras que `budget`, `acos_target`, `status` y `ad_status` son la **foto actual al momento de la consulta (`observed_at`)**, no valores retroactivos del `metric_date`. Por eso el estado actual vive en tablas aparte (`meli_ads_*_estado_obs`) con vistas ligadas estrictamente a la última corrida `ok = true`, y un backfill histórico de 60 días llena métricas diarias sin fingir `budget`/`status` históricos.
   - **Grano diario y conciliación verificados:** en 5 días (`24–28 nov`), la suma día por día de `ads/search` (`$4,154.44` gasto / `$18,228.22` ventas / `1,018` clics) coincide **`$0.00`** contra el rango `5d` y contra `campaigns/search`. En 30d (`$21,012.70` / `$90,082.97`) y 60d (`$41,620.64` / `$180,179.17`), las 79 publicaciones concilian **`$0.00`** contra campañas. Ventas indirectas representan `16.4 %` (30d) / `16.9 %` (60d).
   - **Anuncios en `hold`:** `20/20` anuncios en `hold` no son accionables desde Product Ads (`13` sin stock/pausados incluyendo `4` ganadores con `$39,407 MXN` en ventas 30d, `3` cerrados/eliminados, `2` prohibidos, `1` pendiente de corrección, `1` inactivo). Se muestran en un bloque informativo de solo lectura con etiqueta humana, nunca como propuesta de Ads.
2. **Piezas vecinas en Orbit (solo lectura para MeLi Ads 01):**
   - `app/meli/ads_ingest.py` (`accounting_meli_ads_campaigns`, `08:15 UTC` en `tools/refresh_costos.sh`): dueño exclusivo de `ads_metric_observation` (`platform='meli', kind='campaign'`) para **Resumen** y **Campañas**. **No se toca.**
   - `meli_publicacion_observation` (`app/meli/catalogo.py`, `11:30 UTC`): `estado`, `stock`, `precio` por `item_id`.
   - **Contrato exacto de margen por publicación (`estimacion_escenario`, `precio --platform meli`, `13:10 UTC`, verificado en producción):**
     - **Selección:** primero se toma la **última fila** por `(listing_id, COALESCE(miembro_product_id, 0))` en `estimacion_escenario` con `platform = 'meli' AND canal = 'meli'` (`ORDER BY calculated_at DESC, id DESC`), y **solo se acepta si esa última fila tiene `estado = 'disponible' AND formula_version = 'S4'`**. Si la fila más reciente de **cualquier miembro activo** de la publicación es `incompleta` o `desactualizada`, la publicación devuelve `None` (nunca cae a una fila `disponible` vieja). Cuando todos los miembros activos tienen última fila `disponible`/`S4`, se toma `MIN(contribucion_pct)` (piso conservador). Cobertura real medida: **`72/73`** publicaciones de MeLi (`12/12` anuncios con gasto).
     - **Base del porcentaje (`S4`):** `precio_bruto` en MXN con IVA incluido (`app/estimacion_proyeccion.py:215`), **idéntica** a la base de `total_amount` de Mercado Libre Product Ads.
     - **Sin doble conteo de publicidad:** las exclusiones declaradas en producción son `['ads', 'reembolsos', 'almacenamiento', 'devoluciones', 'costos_periodicos', 'gastos_generales']`; `contribucion_pct` descuenta comisión MeLi, costo Odoo, logística, ISR y retención IVA y **no** descuenta `ads`. Comparar `ACoS` directo contra `contribucion_pct` es exacto.
   - `ledger_event` (`platform='meli', kind='sale'`): ventas reales 90d para priorizar publicaciones activas sin publicidad.
   - `/cortes` (`app/dashboard_cortes.py`, `app/templates/cortes.html`, `app/static/js/cortes.js`, `app/ui.py`) y `/api/dashboard/chrome` (`app/api_dashboard.py`, `app/static/js/shell.js`).
   - `app/api_write.py` (`exige_token` + `ORBIT_DSN_ADMIN`) y `app/config_write.py` (`guarda_config`).

---

## 2. Dos formas arquitectónicas evaluadas (`/architect`)

- **Forma A (rechazada):** reutilizar `ad_entity` + `ads_metric_observation` + `apply_queue`. Contamina `ads_metric_observation (platform='meli')` con un segundo escritor (riesgo de duplicar 2× el gasto en Resumen/Campañas) y mezcla propuestas manuales en `apply_queue` (donde el liberador de Amazon tiene veto 48h, cuotas y ejecución automática).
- **Forma B (elegida y aprobada por Fable):** subsistema propio `app/meli_ads/` con tablas append-only propias + tabla de propuestas propia + proyección limpia y aislada en `/cortes` y `/api/dashboard/chrome`. Un dueño por pieza de estado; cero riesgo sobre Resumen, Campañas o el liberador de Amazon.

---

## 3. Arquitectura elegida (Forma B): módulos, esquema e integración

### 3.1 Módulos y DSNs

```text
app/meli_ads/
  __init__.py
  fuente.py     # Reutiliza app.meli.client.ClienteMeli (solo GET por construccion,
                # MeliCredentials.from_secrets_dir sin renovar token, backoff 429/5xx,
                # fail-closed 401/403, redaction, validacion estricta de permalink https MeLi)
  ingesta.py    # DSN ORBIT_DSN_INGEST: baja ventana movil de 7 dias cerrados (D-7..D-1)
                # + foto actual de campanas/anuncios + agregado 30d API (o backfill 60d con
                # source aparte o foto de estado completa), descarta dia en curso MX,
                # rechaza respuesta 200 vacia (0 campanas o 0 anuncios -> ok=false),
                # concilia SUM(anuncio)==SUM(campana), inserta append-only y sella ingest_run
  politica.py   # 100% puro (sin IO ni reloj, solo Decimal + Dinero MXN, None para faltantes,
                # protegido por candado en tests/test_architecture.py):
                # evaluar_meli_ads() + detectar_cierres() + medir_resultado_14d()
  ciclo.py      # DSN ORBIT_DSN_DECIDE: candado compartido, lee metricas diarias desde
                # v_meli_ads_*_latest y estado actual desde v_meli_ads_*_estado_actual
                # (ultima corrida ok=true), usa budget historico de meli_ads_campana_estado_obs
                # cuando existe, corre politica, cierra/abre propuestas del modo vigente,
                # actualiza medicion 14d y persiste meli_ads_evaluacion (append-only)
  modo.py       # DSN ORBIT_DSN_ADMIN: cambia_modo_meli_ads() en una sola TX con candado
                # exclusivo; al pasar shadow->live marca filas shadow abiertas como 'obsoleta'
                # (motivo 'cambio_modo', nunca 'descartada')
  lectura.py    # DSN ORBIT_DSN_READ: proyeccion para /cortes y /chrome (savepoint aislado
                # capturando cualquier excepcion; no consulta tablas si modo != 'live')
  descarte.py   # DSN ORBIT_DSN_ADMIN: descartar_propuesta(conn, id, dias, actor, ahora)
```

- **CLI (`app/cli.py`):**
  - `python -m app.cli ingest meli-ads-detalle [--dias 7] [--backfill-dias 60]` (`ORBIT_DSN_INGEST`, sin DSN → exit 2).
  - `python -m app.cli meli-ads-evaluar` (`ORBIT_DSN_DECIDE`).
  - `python -m app.cli meli-ads-modo --modo off|shadow|live` (`ORBIT_DSN_ADMIN`, único escritor de `meli_ads_propuestas_modo` vía `config_write.guarda_config`).
- **Cron diario (`tools/despliegue/crontab-orbit.txt`, aislado de `refresh_costos.sh`):**
  - `35 13 * * *` (después de `08:15` costos/ledger, `11:30` catálogo MeLi y `13:10` estimación MeLi) bajo `flock -n -E 75 /tmp/meli-ads-detalle.lock` y `cron-avisa` (solo alertas técnicas de fallo de cron; **cero avisos por Telegram por propuestas**).

### 3.2 Esquema de base de datos (`migrations/0106_meli_ads_01.sql` + `0106_reversa_meli_ads_01.sql`)

Sigue exactamente las convenciones de `migrations/0105_pausa_economica_v2.sql`:
- Cabecera obligatoria `-- sonda-aplicada:` comprobando tablas, vistas, triggers, constraints y `has_table_privilege` / `has_sequence_privilege`.
- **Roles de grupo reales en todos los `GRANT`:** `app_ingest`, `app_decide`, `app_read`, `app_admin` (**nunca** los roles LOGIN `orbit_*`), más bloque `DO $$ ... IF NOT has_table_privilege(...) THEN RAISE EXCEPTION ... END $$;` al final de la migración.
- Trigger `TRUNCATE` **aparte por sentencia** (`BEFORE TRUNCATE ... FOR EACH STATEMENT EXECUTE FUNCTION prohibir_mutacion()`) en tablas append-only y de propuestas, separado del trigger `BEFORE UPDATE OR DELETE ... FOR EACH ROW`.
- Todo dinero en `NUMERIC(14,4)` + `moneda currency NOT NULL DEFAULT 'MXN' CHECK (moneda = 'MXN')`. Invariantes temporales en triggers con `UTC` fijado, nunca en `CHECK`.

1. **`meli_ads_campana_obs` (append-only, métricas diarias):**
   - `(id, campaign_id, metric_date, observed_at, nombre, cost, direct_amount, indirect_amount, total_amount, clicks, prints, units_quantity, organic_units_quantity, sov, moneda, ingest_run_id, huella_fila)`.
   - Índice único **`(campaign_id, metric_date, ingest_run_id)`** (una fila por campaña, día y corrida; nunca bloquea valores que regresan `A → B → A` como una venta atribuida y luego cancelada). La ingesta calcula `huella_fila` (SHA-256 de los campos métricos) y **omite el `INSERT` solo si coincide con la fila vigente actual** en `v_meli_ads_campana_latest` (si difiere, siempre inserta una nueva fila para el `ingest_run_id` actual).
   - Vista **`v_meli_ads_campana_latest`**: `SELECT DISTINCT ON (o.campaign_id, o.metric_date) o.* FROM meli_ads_campana_obs o JOIN ingest_run r ON r.id = o.ingest_run_id AND r.ok = true ORDER BY o.campaign_id, o.metric_date, o.observed_at DESC, o.id DESC`.
   - Grants: `app_ingest` (`SELECT, INSERT` + `USAGE` secuencia), `app_decide` y `app_read` (`SELECT` en tabla y vista).
2. **`meli_ads_anuncio_obs` (append-only, métricas diarias por publicación):**
   - `(id, item_id, metric_date, observed_at, campaign_id, titulo, permalink, cost, direct_amount, indirect_amount, total_amount, clicks, prints, direct_units, indirect_units, units_quantity, moneda, ingest_run_id, huella_fila)`.
   - Índice único **`(item_id, metric_date, ingest_run_id)`** con la misma regla de inserción contra la fila vigente + vista **`v_meli_ads_anuncio_latest`** (`JOIN ingest_run r ON r.id = o.ingest_run_id AND r.ok = true`, `DISTINCT ON (o.item_id, o.metric_date) ORDER BY o.observed_at DESC, o.id DESC`).
   - Grants: `app_ingest` (`SELECT, INSERT` + `USAGE`), `app_decide` y `app_read` (`SELECT`).
3. **`meli_ads_campana_estado_obs` y `meli_ads_anuncio_estado_obs` (append-only por corrida, foto actual de configuración y estado):**
   - Guarda **una fila por entidad devuelta por MeLi en cada corrida** (sin deduplicar por contenido entre corridas):
     - `meli_ads_campana_estado_obs (id, campaign_id, observed_at, nombre, status, strategy, budget, acos_target, moneda, ingest_run_id)` con `UNIQUE (campaign_id, ingest_run_id)`.
     - `meli_ads_anuncio_estado_obs (id, item_id, observed_at, campaign_id, titulo, permalink, ad_status, status_raw, recommended, total_amount_30d_api, cost_30d_api, moneda, ingest_run_id)` con `UNIQUE (item_id, ingest_run_id)`.
   - **Vistas de estado actual por última corrida `ok`:**
     - `v_meli_ads_campana_estado_actual` y `v_meli_ads_anuncio_estado_actual` filtran estrictamente por `ingest_run_id = (SELECT id FROM ingest_run WHERE source = 'meli_ads_detalle' AND ok = true ORDER BY finished_at DESC, id DESC LIMIT 1)`.
     - **Blindaje de foto vacía/backfill:** (a) `--backfill-dias` usa `source = 'meli_ads_backfill'` (o escribe la foto completa de estado dentro de la misma corrida) para que nunca deje una corrida `meli_ads_detalle` con `ok = true` sin foto completa; (b) una respuesta `HTTP 200` con `0` campañas o `0` anuncios jamás se sella `ok = true` (aborta con `ok = false` y `skip_reason`), evitando que una respuesta vacía cierre propuestas abiertas como ausentes.
   - `total_amount_30d_api` y `cost_30d_api` guardan el total agregado 30d del API leído en la corrida para confirmar `$0` ventas en `pausar_fuga_30d` y contrastar atribución tardía (> 7 días) en `ajustar_acos_margen`.
   - Grants: `app_ingest` (`SELECT, INSERT` + `USAGE`), `app_decide` y `app_read` (`SELECT`).
4. **`meli_ads_evaluacion` (append-only, replayable):**
   - `(id, fecha_corte, decided_at, modo, politica, entrada JSONB, resultado JSONB)`.
   - Grants: `app_decide` (`SELECT, INSERT` + `USAGE`), `app_read` (`SELECT`).
5. **`meli_ads_propuesta` (estado vivo con transiciones e inmutabilidad selladas por trigger):**
   - Vocabulario sellado por `CHECK`:
     - `tipo IN ('subir_presupuesto', 'pausar_fuga_30d', 'ajustar_acos_margen', 'incluir_publicacion')`
     - `nivel IN ('campaign', 'item')`
     - `modo IN ('shadow', 'live')`
     - `estado IN ('abierta', 'aplicada_observada', 'descartada', 'obsoleta')`
   - Coherencia de columnas de cierre por `CHECK`:
     - `estado = 'abierta'` ⇔ `cerrada_el IS NULL AND cierre_motivo IS NULL AND descartada_por IS NULL AND descartada_hasta IS NULL AND medicion_14d IS NULL`
     - `estado = 'descartada'` ⇒ `cerrada_el IS NOT NULL AND descartada_por IS NOT NULL AND descartada_hasta IS NOT NULL`
     - `estado IN ('aplicada_observada', 'obsoleta')` ⇒ `cerrada_el IS NOT NULL AND cierre_motivo IS NOT NULL`
     - `medicion_14d IS NOT NULL` ⇒ `estado = 'aplicada_observada' AND medida_el IS NOT NULL`
   - Índice único parcial: `UNIQUE (tipo, nivel, entidad_id, modo) WHERE estado = 'abierta'`.
   - Trigger `BEFORE UPDATE`: congela columnas inmutables (`tipo`, `nivel`, `entidad_id`, `modo`, `titulo`, `accion_humana`, `resumen`, `dinero_en_juego`, `moneda`, `snapshot_antes`, `valores_sugeridos`, `contexto`, `evaluacion_id`, `abierta_el`), permite solo `abierta -> aplicada_observada | descartada | obsoleta`, y en `aplicada_observada` permite rellenar `medicion_14d` + `medida_el` una sola vez (`OLD.medida_el IS NULL`). Trigger aparte prohíbe `DELETE` y `TRUNCATE`.
   - Grants: `app_decide` (`SELECT, INSERT, UPDATE` + `USAGE`), `app_admin` (`SELECT, UPDATE`), `app_read` (`SELECT`).

### 3.3 Reglas de negocio de la política (`app/meli_ads/politica.py`)
1. **`subir_presupuesto` (campaña):** campaña `active`, `budget > 0`, ≥ `25` días con observación en los últimos 30 días, topó ≥ `90 %` del presupuesto en ≥ `70 %` de los días observados (usando el `budget` histórico de `meli_ads_campana_estado_obs` para cada día cuando exista, o el vigente solo en días previos al primer snapshot) y en ≥ `5/7` de los últimos 7 días, `ACoS 30d` ≤ `acos_target` (si `acos_target` existe) y `ACoS 30d < margen_ponderado_ventas_30d` (con cobertura ≥ `80 %` de ventas de campaña). Sugiere **`+20 %`** (redondeo a entero MXN).
2. **`pausar_fuga_30d` (anuncio):** anuncio `active` en campaña `active`, `clicks_30d ≥ 150`, `cost_30d ≥ $300 MXN`, `total_amount_30d == $0` **confirmado también contra `total_amount_30d_api == $0`**, con cobertura ≥ `25` días. Muestra gasto/ventas 60d como contexto.
3. **`ajustar_acos_margen` (anuncio o campaña):**
   - Anuncio: `active` y su campaña no consta detenida (desde `meli_ads_v2`), `cost_30d ≥ $500`, `ACoS 30d > margen_min_pct` y exceso ≥ `$300 MXN`; se abstiene si `cost_30d` o `total_amount_30d` local difiere > `$1 MXN` de `cost_30d_api`/`total_amount_30d_api` (atribución tardía > 7d).
   - Campaña: `active`, `cost_30d ≥ $2,000` y (`ACoS 30d > margen_ponderado_ventas_30d` o `$0` ventas). Sugiere `acos_target = margen_ponderado * 0.85` (o pausar si `$0` ventas).
4. **`incluir_publicacion` (publicación):** `ad_status IN ('paused', 'idle', None)`, `catalogo_estado == 'active'`, `stock ≥ 10`, `margen_min_pct ≥ 25 %`, `ordenes_90d ≥ 1`, fuera de **anti-ping-pong de 90 días** (no cerrada por `pausar_fuga_30d` ni `ajustar_acos_margen` en últimos 90d), máximo `5` abiertas simultáneas por impacto de contribución estimada.
   - **Campaña destino (`meli_ads_v2`, PR #838, `app/meli_ads/inclusion.py`):** también cuenta como detenido un anuncio `active` cuya campaña aparece en el listado con un estado distinto de `active`. Una campaña ausente del listado o sin estado no prueba que el anuncio dejó de anunciar: se considera que corre. Una campaña cabe si su `acos_target ≤ margen × 0.85`. La publicación se queda en su campaña si esa corre y cabe, o si corre y no tiene `acos_target`; si no, va a la campaña activa con el `acos_target` más alto que quepa. Sin campaña que quepa no hay propuesta (`sin_campana_destino`); si a una campaña activa le falta `acos_target`, el motivo es indeterminado (`acos_destino_no_disponible`). La propuesta nombra la campaña («Activa esta publicación en la campaña X» o «Mueve esta publicación de la campaña Y (pausada) a la campaña X y actívala») y guarda `campaign_id` en `valores_sugeridos` y `snapshot_antes`. Se da por aplicada solo si el anuncio corre en la campaña pedida. El anti-ping-pong de 90 días cuenta solo cierres `aplicada_observada` de `pausar_fuga_30d` o `ajustar_acos_margen`: un cierre `obsoleta` o `descartada` no pausó nada. Si cambia el destino o la campaña de origen, la abierta pasa a `obsoleta` y se reabre en el mismo ciclo con el texto correcto.
5. **Bloque informativo de ganadoras detenidas (`ganadoras_sin_stock`):** anuncios en `ad_status = 'hold'` con ventas 30d ≥ `$1,000 MXN`; nunca abren propuesta de Ads y se muestran con causa humana (`sin_stock`, `publicacion_pausada`, `publicacion_cerrada`, `moderacion`, `hold_revisar_stock`).
6. **Cierres, cooldown y medición 14d:**
   - Detecta automáticamente `aplicada_observada` (presupuesto +10 %, anuncio pausado/retirado/ausente, `acos_target` reducido ≥ 1 pp, anuncio activado) y `obsoleta` (`condicion_ya_no_se_cumple` cuando las dependencias están frescas).
   - Cooldown: `30` días tras `descartada` (`descartada_hasta`), `14` días tras `aplicada_observada`.
   - `medir_resultado_14d`: 14 días cerrados antes vs 14 días cerrados después (exige ≥ 10 días por lado), guardado una sola vez en `medicion_14d`.

### 3.4 Integración en UI/API (`/cortes`, `/api/dashboard/chrome`, `POST .../descartar`)
- **Aislamiento de fallos (savepoint real):** `leer_propuestas_meli(conn)` lee `meli_ads_propuestas_modo` desde `config_version`; si no es `'live'`, devuelve `{"visible": False, ...}` **sin tocar las tablas de MeLi Ads**. Cuando es `'live'`, ejecuta lecturas y proyección dentro de **`with conn.transaction():`** (savepoint en `psycopg 3`); ante cualquier excepción (SQL o de proyección), hace rollback del savepoint sin abortar `/cortes` ni `/api/dashboard/chrome`, loguea con `scrub` y devuelve `disponible=False`.
- **`/api/dashboard/chrome`:** expone `"meli": int | None` dentro de `"propuestas"` (junto a `"live"` y `"shadow"`), sin alterar `"live"` de `apply_queue`; `shell.js` suma `propuestas.meli` al badge `#propuestas-contador` de **Oportunidades**.
- **Etiquetas humanas (`app/etiquetas.py`, ajustando `ALLOWLIST_TAMANO_TECHO["app/etiquetas.py"]` en `tests/test_architecture.py` con justificación exacta):**
  - Tipos: `subir_presupuesto` → «Subir presupuesto», `pausar_fuga_30d` → «Pausar anuncio sin ventas», `ajustar_acos_margen` → «Revisar ACoS sobre margen», `incluir_publicacion` → «Activar publicación».
  - Estados: `aplicada_observada` → «Aplicada en MeLi», `obsoleta` → «Ya no aplica», `descartada` → «Descartada».
  - Causas de retención (sin la palabra técnica `hold`): `sin_stock` → «Sin stock», `publicacion_pausada` → «Publicación pausada», `publicacion_cerrada` → «Publicación cerrada», `moderacion` → «En revisión de MeLi», `hold_revisar_stock` → «Detenida en MeLi (revisar stock o publicación)».
- **Frescura visible:** la cabecera en `/cortes` muestra siempre **«Datos al `<fecha_corte>`»** y un aviso ámbar si `fecha_corte` tiene `> 2` días de atraso.
- **Seguridad en `permalink`:** solo acepta `https://` cuyo host sea `mercadolibre.com.mx` o subdominio `*.mercadolibre.com.mx`; cualquier otro valor queda `None`.
- **Descarte HTTP (`POST /api/ads-optimizer/meli-ads/propuestas/{id}/descartar`):** `exige_token` + `ORBIT_DSN_ADMIN`, valida `dias` entero en `[1, 365]` (default `30`) y `actor` no vacío; `UPDATE ... WHERE id=%s AND estado='abierta' AND modo='live' RETURNING id` (`404` si no existe, `409` si ya cerrada o no `live`).

---

## 4. Matriz de fallos (política de cambios con riesgo)

| Frontera | (1) Nivel al que se mide y por qué | (2) Timeout, 429/500, 401/403 o respuesta vacía/incompleta | (3) Pieza vecina apagada o fallo de lectura | (4) Cambio de modo, cierre del día o reinicio a la mitad | (5) Prueba real que lo demuestra (función de entrada) |
|---|---|---|---|---|---|
| **API externa MeLi Product Ads (`ClienteMeli` solo GET)** (`fuente.py`, `ingesta.py`) | **Ventana móvil de 7 días cerrados (`D-7..D-1`)** en `America/Mexico_City` por **campaña** y por **publicación (`item_id`)**, más **estado actual + agregado 30d API** por corrida (`ingest_run_id`); absorbe atribución tardía y rellena días faltantes sin duplicar gracias a `v_meli_ads_*_latest` y `v_meli_ads_*_estado_actual`. | **Timeout / 429 / 5xx:** reintentos acotados con `max(Retry-After, 2^k s)`, tope 90 s; si persiste, aborta corrida y sella `ingest_run.ok=false` sin parciales. **401 / 403:** fail-closed inmediato sin reintentar ni renovar token; no marca nada como ausente ni obsoleto. **Respuesta `200` vacía (`0` campañas o `0` anuncios), paginación truncada o `SUM(anuncio) != SUM(campana)` (dif > `$0.02`):** rollback completo y `ok=false` (las vistas solo leen `ok=true`). | Si `advertisers?product_id=PADS` no trae `MLM`, aborta `ok=false` sin tocar `ads_metric_observation` ni Amazon. | **Cierre de día:** `dia_local(ahora, "America/Mexico_City")` excluye el día en curso. **Backfill:** `--backfill-dias` usa `source='meli_ads_backfill'` (o escribe foto completa) para no dejar estado vacío. **Reinicio y ciclos `A → B → A`:** TX única por corrida; `*_estado_obs` usa `UNIQUE(entidad, ingest_run_id)` y sus vistas leen solo la última corrida `ok=true`; `*_obs` diarios usan `UNIQUE(entidad, metric_date, ingest_run_id)` e insertan solo si `huella_fila` difiere de `latest`. | `tests/test_meli_ads_ingesta.py` llamando `app.meli_ads.ingesta.ingestar_meli_ads(...)`: (a) 429 con `Retry-After` recupera; (b) 401 detiene fail-closed sin escribir; (c) descuadre o `200` vacío hace rollback y sella `ok=false`; (d) atribución nueva y cancelada (`0 → 500 → 0`) no duplica ni se atasca; (e) `active → paused → active` y `$240 → $288 → $240` reflejan el valor real; (f) anuncio ausente en última corrida `ok` deja de salir en `v_meli_ads_anuncio_estado_actual`; (g) backfill no vacía la vista de estado. |
| **Margen por publicación (`estimacion_escenario`)** (`ciclo.py`, `politica.py`) | **Por publicación (`item_id`)** tomando la última fila por `(listing_id, COALESCE(miembro_product_id, 0))` en `platform='meli' AND canal='meli'`, aceptándola solo si esa última fila tiene **`estado='disponible' AND formula_version='S4'`** (`MIN(contribucion_pct)` sobre `precio_bruto` con IVA, sin descontar `ads`); y **por campaña** ponderado por **ventas 30d** `Σ(margen_i × ventas_i) / Σ(ventas_i)` (cobertura ≥ 80 % de ventas). | Publicación con algún miembro activo cuya última fila no sea `disponible`/`S4` → `margen = None` (nunca cae a una `disponible` vieja, nunca `0`). Campaña con gasto ≥ `$2,000` y `$0` ventas (`acos=None`) propone revisión y no caduca abierta. | Si `estimacion_escenario` falla o su última fila `meli`/`S4` supera **48 h**: `margen_disponible=False`. Se abstienen `subir_presupuesto`, `ajustar_acos_margen` e `incluir_publicacion`; `detectar_cierres` no caduca propuestas dependientes de margen. | Cambio de margen al día siguiente reevalúa; si una propuesta abierta de `subir_presupuesto` o `ajustar_acos_margen` ya no cumple con margen disponible, pasa a `obsoleta` (`condicion_ya_no_se_cumple`). | `tests/test_meli_ads_ciclo.py` llamando `app.meli_ads.ciclo.ejecutar_ciclo_meli_ads(...)`: (a) última fila `desactualizada`/`incompleta` devuelve `None` aunque exista una `disponible` vieja o solo falle un miembro de la variación; (b) `estimacion_escenario` >48h no propone ni caduca; (c) `acos_target=None` no revienta; (d) margen ponderado por ventas detecta campaña perdedora; (e) campaña con gasto ≥ `$2,000` y `$0` ventas no caduca. |
| **Catálogo y stock (`meli_publicacion_observation`)** (`ciclo.py`, `politica.py`) | **Por publicación (`item_id`)** para stock y estado (`active`/`paused`/`under_review`). | `item_id` ausente → `catalogo_estado=None, stock=None`; `detectar_cierres` exige `catalogo_estado is not None` para marcar `obsoleta` por estado. | Si `meli_publicacion_observation` falla o supera **48 h**: `catalogo_disponible=False`. Se abstiene `incluir_publicacion` y las abiertas de inclusión permanecen `abierta`. | Desfase horario `11:30` vs `13:35`: ganadoras en `hold` se detectan por `ad_status='hold'` de Product Ads y se muestran con etiqueta humana (sin generar acción de Ads). | `tests/test_meli_ads_ciclo.py` llamando `ejecutar_ciclo_meli_ads(...)`: con `catalogo_disponible=False` o `catalogo_estado=None`, `incluir_publicacion` abierta no se cierra como `obsoleta`. |
| **Ventas 90d (`ledger_event`) y anti-ping-pong** (`ciclo.py`, `politica.py`) | **Por publicación (`item_id`)** en 90 días cerrados para `incluir_publicacion`, más historial de `pausar_fuga_30d`/`ajustar_acos_margen` de los últimos **90 días** en el mismo `modo`. | Si ledger MeLi está rancio (>72 h) o falla: `ledger_disponible=False` → omite `incluir_publicacion`. | No afecta `subir_presupuesto`, `pausar_fuga_30d`, `ajustar_acos_margen` ni cierres. | **Anti-ping-pong:** una publicación pausada por fuga o margen queda excluida de `incluir_publicacion` durante **90 días** aunque tenga stock, margen y ventas previas. | `tests/test_meli_ads_ciclo.py` llamando `ejecutar_ciclo_meli_ads(...)`: item cerrado por `pausar_fuga_30d` hace 10 días no genera `incluir_publicacion` al día siguiente. |
| **Ciclo de vida, caducidad y cambio de modo (`meli_ads_propuesta`, `config_version`)** (`ciclo.py`, `modo.py`, `descarte.py`) | **Por `(tipo, nivel, entidad_id, modo)`** con índice único parcial `WHERE estado='abierta'`, y candado `pg_advisory_xact_lock(hashtext('meli-ads-modo'))` compartido entre `ciclo.py` y `modo.py`. | Si la ingesta del día D-1 no está `ok=True`, o falta confirmación `total_amount_30d_api` para fuga, o hay desfase > `$1` contra API 30d en `ajustar_acos_margen` → se abstiene fail-closed y conserva abiertas intactas. | Fallo del optimizador de Amazon no afecta `meli-ads-evaluar`. | **`shadow → live`:** TX única con candado exclusivo, escribe `config_version` y cierra filas `shadow` abiertas como **`obsoleta`** (`cierre_motivo='cambio_modo'`, nunca `descartada`); `abiertas` y `bloqueos` filtran por `modo = modo_vigente`, así `live` arranca limpio el mismo día. **Caducidad:** abiertas cuya condición deja de cumplirse pasan a `obsoleta`. **Anuncio retirado (`None`/`idle`/`paused`/`deleted`)** cierra fuga como `aplicada_observada`. **Reinicio:** TX atómica idempotente. | `tests/test_meli_ads_ciclo.py` + `tests/test_meli_ads_modo.py` llamando `ejecutar_ciclo_meli_ads(...)`, `cambia_modo_meli_ads(...)` y `descartar_propuesta(...)`: `shadow → live` sin bloqueo 30d, caducidad, anuncio retirado, cooldown 30d/14d, medición 14d, concurrencia del candado y 401/404/409 en HTTP `descartar`. |
| **Proyección `/cortes` y `/api/dashboard/chrome`** (`lectura.py`, `dashboard_cortes.py`, `api_dashboard.py`) | **Solo `modo='live'`** proyectado en `/cortes` junto a Amazon y en `chrome.propuestas.meli`. | **Cualquier fallo SQL o de proyección:** dentro de `with conn.transaction():` (savepoint); rollback deja la conexión sana y `/cortes` + `/chrome` devuelven `HTTP 200` con Amazon intacto y `meli_ads.disponible=False`. | Si `meli_ads_propuestas_modo != 'live'`, ni siquiera consulta `meli_ads_propuesta` (0 impacto si el código llega antes que `0106`). | Muestra «Datos al `<fecha_corte>`» + aviso si atraso >2d; **0 llamadas a `apply_queue` ni `notifica.py`/Telegram**. | `tests/test_meli_ads_ui.py` llamando `GET /cortes`, `GET /api/dashboard/cortes` y `GET /api/dashboard/chrome` contra Postgres real: (a) provoca error SQL real (`DROP TABLE meli_ads_propuesta` en base temporal) y comprueba `HTTP 200` con Amazon intacto; (b) `off`/`shadow` no consultan la tabla; (c) `live` suma en `propuestas.meli` y pinta etiquetas humanas sin códigos crudos ni llamadas a Telegram. |

---

## 5. Registro de revisión independiente (Fable)

- **Ronda 1 (`CAMBIOS REQUERIDOS`, 8 P0/P1):** roles `app_*` + sonda + `DO $$` + `TRUNCATE` aparte; `v_meli_ads_*_latest` + confirmación `total_amount_30d_api`; `shadow → live` cerrando como `obsoleta` (`cambio_modo`); caducidad de abiertas y anuncio retirado; anti-ping-pong 90d; `acos_target=None`; savepoint en `/cortes` y `/chrome` + `propuestas.meli`; contrato exacto `S4` de `estimacion_escenario`. Todos cerrados en v2.
- **Ronda 2 (`CAMBIOS REQUERIDOS`, 1 P1):** ciclos `A → B → A` bloqueados por `UNIQUE(..., huella_fila)` global y anuncios desaparecidos retenidos en `DISTINCT ON` histórico. Resuelto en v3 con estado actual por última corrida `ok = true` (`UNIQUE(entidad, ingest_run_id)`) y métricas diarias comparando huella solo contra `latest`, además de margen ponderado por ventas y frescura por publicación.
- **Ronda 3 (`APROBADO`, 0 P0/P1):** confirma cerrado el P1 de R2 y deja 3 recordatorios P2 incorporados ya en §3 y en el plan formal `docs/superpowers/plans/2026-11-29-meli-ads-01.md` (guarda de respuesta `200` vacía + backfill, `budget` histórico para días topados + contraste API 30d en `ajustar_acos_margen`, y sondas previas al encendido `live`).
