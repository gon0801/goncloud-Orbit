-- sonda-aplicada: SELECT coalesce(to_regclass('public.v_contribucion_base') IS NOT NULL AND to_regclass('public.v_contribucion_entidad') IS NOT NULL AND to_regclass('public.v_contribucion_cobertura') IS NOT NULL AND coalesce(pg_get_viewdef(to_regclass('public.v_contribucion_entidad'), true) LIKE '%v_contribucion_base%', false) AND coalesce(pg_get_viewdef(to_regclass('public.v_contribucion_cobertura'), true) LIKE '%v_contribucion_base%', false) AND coalesce(has_table_privilege('app_read', to_regclass('public.v_contribucion_base'), 'SELECT'), false) AND coalesce(has_table_privilege('app_ingest', to_regclass('public.v_contribucion_base'), 'SELECT'), false) AND coalesce(has_table_privilege('app_decide', to_regclass('public.v_contribucion_base'), 'SELECT'), false) AND coalesce(has_table_privilege('app_admin', to_regclass('public.v_contribucion_base'), 'SELECT'), false), false)
-- 0119 (VENTAS 01 C.1): contribucion con costo vigente hoy y cobertura por monto.
--
-- 1. v_contribucion_base: una fila por (grupo, moneda de reporte, producto)
--    CON peso (JOIN a pesos, no LEFT JOIN). Lleva w_i, precio, costo vigente
--    hoy (importe y moneda) y la marca multilisting. Los productos sin ventas
--    en la ventana no entran: no cuentan en cobertura ni en la razon.
-- 2. Peso, precio y costo son constantes por (grupo, producto) en la ventana;
--    solo cambia la tasa por dia. Se resuelve primero (grupo, producto), se
--    agrega por moneda de costo y se cruza con los dias al final.
-- 3. Cobertura, razon y costo de ventas salen del mismo agregado por (grupo,
--    dia, moneda), MATERIALIZED una vez por vista y unido una sola vez a
--    metricas por igualdad.
-- 4. Costo: el vigente hoy del producto, misma condicion que
--    v_margen_linea.costo_vigente. El tipo de cambio es el de cada dia.
-- 5. Cobertura por monto: productos con precio, costo y tipo de cambio que
--    suman al menos 95 % del peso de venta del grupo ese dia. La razon
--    costo/precio se calcula sobre ese peso cubierto.
-- 6. v_contribucion_entidad conserva nombres, orden, tipos y permisos de sus
--    columnas; v_contribucion_cobertura da el motivo con la misma regla y la
--    misma vista base. Un grupo sin peso da sin_mezcla_ledger.
--
-- Sin BEGIN/COMMIT (docs/DEPLOY.md, Cabecera de sonda). No re-runnable.
-- Reversa: 0119_reversa_ventas_c_contribucion.sql.

DO $$
BEGIN
    IF to_regclass('public.v_contribucion_base') IS NOT NULL THEN
        RAISE EXCEPTION '0119: v_contribucion_base ya existe';
    END IF;
    IF to_regclass('public.v_contribucion_entidad') IS NULL
       OR to_regclass('public.v_contribucion_cobertura') IS NULL THEN
        RAISE EXCEPTION '0119: faltan las vistas de contribucion';
    END IF;
    IF coalesce(pg_get_viewdef(to_regclass('public.v_contribucion_entidad'), true), '')
           NOT LIKE '%v_ledger_vigente%'
       OR coalesce(pg_get_viewdef(to_regclass('public.v_contribucion_cobertura'), true), '')
           NOT LIKE '%v_ledger_vigente%' THEN
        RAISE EXCEPTION '0119: las vistas de contribucion no leen v_ledger_vigente (falta la 0118)';
    END IF;
END $$;

CREATE VIEW v_contribucion_base AS
WITH
ventana AS (
    SELECT ((now() AT TIME ZONE 'UTC')::date - 15 - 89) AS d_from,
           ((now() AT TIME ZONE 'UTC')::date - 15)      AS d_to
),
metricas AS (
    SELECT e.platform,
           e.parent_id AS ad_group_id,
           m.metric_date,
           m.metric_currency
      FROM v_metric_mature m
      JOIN ad_entity e ON e.id = m.ad_entity_id
      CROSS JOIN ventana v
     WHERE e.kind IN ('keyword', 'product_target')
       AND e.platform IN ('amazon_mx'::platform, 'amazon_us'::platform)
       AND m.metric_date BETWEEN v.d_from AND v.d_to
),
grupos_moneda AS (
    SELECT DISTINCT platform, ad_group_id, metric_currency
      FROM metricas
),
vivos AS (
    SELECT pa.parent_id AS ad_group_id,
           pa.platform,
           pa.listing_id,
           l.product_id,
           l.listing_price,
           l.price_currency
      FROM ad_entity pa
      JOIN ad_entity_state st ON st.ad_entity_id = pa.id
      LEFT JOIN listing l ON l.id = pa.listing_id
     WHERE pa.kind = 'product_ad'
       AND st.status IN ('ENABLED', 'PAUSED')
),
catalogo_vivo AS (
    SELECT DISTINCT ad_group_id, platform, product_id
      FROM vivos
     WHERE product_id IS NOT NULL
       AND platform IN ('amazon_mx'::platform, 'amazon_us'::platform)
),
precio_mx AS (
    SELECT l.platform,
           l.product_id,
           SUM(l.item_price) / SUM(l.quantity)::numeric AS price_i
      FROM v_ledger_vigente l
      CROSS JOIN ventana v
     WHERE l.kind = 'sale'
       AND l.product_id IS NOT NULL
       AND l.item_price IS NOT NULL
       AND l.quantity IS NOT NULL
       AND l.quantity > 0
       AND l.event_date BETWEEN v.d_from AND v.d_to
       AND l.platform = 'amazon_mx'::platform
     GROUP BY 1, 2
),
precio_us AS (
    SELECT v.platform,
           v.product_id,
           MIN(v.listing_price) AS price_i
      FROM vivos v
     WHERE v.platform = 'amazon_us'::platform
       AND v.listing_price IS NOT NULL
       AND v.product_id IS NOT NULL
       AND v.price_currency = 'USD'::currency
     GROUP BY 1, 2
),
producto_multilisting AS (
    SELECT v.platform,
           v.product_id
      FROM vivos v
     WHERE v.platform = 'amazon_us'::platform
       AND v.listing_price IS NOT NULL
       AND v.product_id IS NOT NULL
       AND v.price_currency = 'USD'::currency
     GROUP BY 1, 2
    HAVING COUNT(DISTINCT v.listing_price) > 1
),
ventas_peso AS (
    SELECT vl.ad_group_id,
           vl.platform,
           vl.product_id,
           SUM(vl.amount) AS venta_ledger
      FROM (
           SELECT cv.ad_group_id,
                  cv.platform,
                  cv.product_id,
                  l.amount,
                  l.amount_currency
             FROM catalogo_vivo cv
             JOIN v_ledger_vigente l
               ON l.product_id = cv.product_id
              AND l.platform = cv.platform
             CROSS JOIN ventana v
            WHERE l.kind = 'sale'
              AND l.event_date BETWEEN v.d_from AND v.d_to
      ) vl
     GROUP BY 1, 2, 3
    HAVING COUNT(DISTINCT vl.amount_currency) = 1
),
sigma AS (
    SELECT ad_group_id,
           platform,
           SUM(venta_ledger) AS sigma_ventas
      FROM ventas_peso
     GROUP BY 1, 2
),
pesos AS (
    SELECT p.ad_group_id,
           p.platform,
           p.product_id,
           p.venta_ledger / s.sigma_ventas AS w_i
      FROM ventas_peso p
      JOIN sigma s
        ON s.ad_group_id = p.ad_group_id
       AND s.platform = p.platform
     WHERE s.sigma_ventas > 0
),
costo_vigente AS (
    SELECT c.product_id, c.cost_amount, c.cost_currency
      FROM sku_cost c
     WHERE c.valid_from <= (now() AT TIME ZONE 'UTC')::date
       AND (c.valid_to IS NULL OR (now() AT TIME ZONE 'UTC')::date < c.valid_to)
)
SELECT g.platform,
       g.ad_group_id,
       g.metric_currency,
       p.product_id,
       p.w_i,
       CASE
           WHEN g.platform = 'amazon_mx'::platform THEN pm.price_i
           WHEN g.platform = 'amazon_us'::platform
                AND g.metric_currency = 'USD'::currency THEN pu.price_i
           ELSE NULL::numeric
       END AS price_i,
       co.cost_amount,
       co.cost_currency,
       (pm2.product_id IS NOT NULL) AS multilisting
  FROM grupos_moneda g
  JOIN pesos p
    ON p.platform = g.platform
   AND p.ad_group_id = g.ad_group_id
  LEFT JOIN precio_mx pm
    ON pm.platform = g.platform
   AND pm.product_id = p.product_id
  LEFT JOIN precio_us pu
    ON pu.platform = g.platform
   AND pu.product_id = p.product_id
  LEFT JOIN costo_vigente co
    ON co.product_id = p.product_id
  LEFT JOIN producto_multilisting pm2
    ON pm2.platform = g.platform
   AND pm2.product_id = p.product_id;

COMMENT ON VIEW v_contribucion_base IS
  'VENTAS 01 C.1 (0119): base comun de v_contribucion_entidad y '
  'v_contribucion_cobertura. Una fila por (grupo, moneda de reporte, producto) '
  'CON peso (JOIN a pesos): los productos sin ventas en la ventana no entran '
  'ni en la cobertura ni en la razon. w_i = peso de venta en la ventana; '
  'price_i = precio MX del ledger o MIN listing_price USD; cost_amount y '
  'cost_currency = costo vigente hoy del producto (misma condicion que '
  'v_margen_linea.costo_vigente); multilisting = producto US con mas de un '
  'listing a precio distinto. Peso, precio y costo son constantes por '
  '(grupo, producto); solo la tasa de cambio varia por dia.';

GRANT SELECT ON v_contribucion_base TO app_read, app_ingest, app_decide, app_admin;

CREATE OR REPLACE VIEW v_contribucion_entidad AS
WITH
ventana AS (
    SELECT ((now() AT TIME ZONE 'UTC')::date - 15 - 89) AS d_from,
           ((now() AT TIME ZONE 'UTC')::date - 15)      AS d_to
),
metricas AS (
    SELECT e.id              AS ad_entity_id,
           e.platform,
           e.kind,
           e.parent_id       AS ad_group_id,
           m.metric_date,
           m.metric_currency,
           m.cost,
           m.ad_revenue,
           m.revenue_same_sku
      FROM v_metric_mature m
      JOIN ad_entity e ON e.id = m.ad_entity_id
      CROSS JOIN ventana v
     WHERE e.kind IN ('keyword', 'product_target')
       AND e.platform IN ('amazon_mx'::platform, 'amazon_us'::platform)
       AND m.metric_date BETWEEN v.d_from AND v.d_to
),
base AS MATERIALIZED (
    SELECT b.platform, b.ad_group_id, b.metric_currency, b.w_i, b.price_i,
           b.cost_amount, b.cost_currency, b.multilisting,
           (b.price_i IS NOT NULL AND b.price_i > 0) AS precio_ok,
           CASE
               WHEN b.price_i IS NOT NULL AND b.price_i > 0
                    AND b.cost_amount IS NOT NULL
                   THEN b.w_i * (b.cost_amount::numeric / b.price_i)
               ELSE NULL::numeric
           END AS termino
      FROM v_contribucion_base b
),
dias AS (
    SELECT DISTINCT platform, ad_group_id, metric_date, metric_currency
      FROM metricas
),
fx_dia AS (
    SELECT d.metric_date, r.rate, r.source
      FROM (SELECT DISTINCT metric_date FROM dias) d
      CROSS JOIN LATERAL fx_resolve(d.metric_date, 'USD'::currency, 'MXN'::currency) r
),
resumen_grupo AS (
    SELECT platform,
           ad_group_id,
           metric_currency,
           SUM(w_i) AS peso_total,
           SUM(w_i) FILTER (WHERE NOT precio_ok) AS peso_sin_precio,
           SUM(w_i) FILTER (WHERE precio_ok AND cost_amount IS NULL) AS peso_sin_costo
      FROM base
     GROUP BY 1, 2, 3
),
por_moneda_costo AS (
    SELECT platform,
           ad_group_id,
           metric_currency,
           cost_currency,
           SUM(w_i) AS peso_cubrible,
           SUM(termino) AS numerador,
           SUM(w_i) FILTER (WHERE multilisting) AS peso_multilisting
      FROM base
     WHERE precio_ok AND cost_amount IS NOT NULL
     GROUP BY 1, 2, 3, 4
),
dia_crudo AS (
    SELECT d.platform,
           d.ad_group_id,
           d.metric_date,
           d.metric_currency,
           rg.peso_total,
           rg.peso_sin_precio,
           rg.peso_sin_costo,
           COALESCE(SUM(mc.peso_cubrible) FILTER (
               WHERE mc.cost_currency = d.metric_currency OR fxd.rate IS NOT NULL
           ), 0) AS peso_cubierto,
           COALESCE(SUM(mc.peso_cubrible) FILTER (
               WHERE mc.cost_currency <> d.metric_currency AND fxd.rate IS NULL
           ), 0) AS peso_sin_fx,
           SUM(
               CASE
                   WHEN mc.cost_currency = d.metric_currency THEN mc.numerador
                   WHEN fxd.rate IS NOT NULL
                        AND d.metric_currency = 'USD'::currency
                        AND mc.cost_currency = 'MXN'::currency
                       THEN mc.numerador / fxd.rate
                   WHEN fxd.rate IS NOT NULL
                        AND d.metric_currency = 'MXN'::currency
                        AND mc.cost_currency = 'USD'::currency
                       THEN mc.numerador * fxd.rate
               END
           ) AS numerador_cubierto,
           BOOL_OR(
               mc.cost_currency <> d.metric_currency
               AND fxd.rate IS NOT NULL
               AND fxd.source = 'nearest_prior'::fx_source
               AND mc.peso_cubrible > 0
           ) AS fx_nearest,
           BOOL_OR(
               mc.cost_currency <> d.metric_currency
               AND fxd.rate IS NOT NULL
               AND fxd.source = 'exact'::fx_source
               AND mc.peso_cubrible > 0
           ) AS fx_exact,
           BOOL_OR(
               mc.peso_multilisting > 0
               AND (mc.cost_currency = d.metric_currency OR fxd.rate IS NOT NULL)
           ) AS multilisting_dia
      FROM dias d
      JOIN resumen_grupo rg
        ON rg.platform = d.platform
       AND rg.ad_group_id = d.ad_group_id
       AND rg.metric_currency = d.metric_currency
      LEFT JOIN por_moneda_costo mc
        ON mc.platform = d.platform
       AND mc.ad_group_id = d.ad_group_id
       AND mc.metric_currency = d.metric_currency
      LEFT JOIN fx_dia fxd
        ON fxd.metric_date = d.metric_date
     GROUP BY 1, 2, 3, 4, rg.peso_total, rg.peso_sin_precio, rg.peso_sin_costo
),
dia_base AS (
    SELECT platform,
           ad_group_id,
           metric_date,
           metric_currency,
           peso_total,
           peso_cubierto,
           peso_sin_precio,
           peso_sin_costo,
           peso_sin_fx,
           CASE
               WHEN peso_cubierto > 0 THEN numerador_cubierto / peso_cubierto
           END AS ratio_g,
           CASE
               WHEN fx_nearest THEN 'nearest_prior'::fx_source
               WHEN fx_exact THEN 'exact'::fx_source
               ELSE NULL::fx_source
           END AS fx_source_dia,
           (peso_total > 0 AND peso_cubierto >= 0.95 * peso_total) AS cobertura_ok,
           multilisting_dia
      FROM dia_crudo
),
grupo_multi AS (
    SELECT platform, ad_group_id, BOOL_OR(multilisting_dia) AS multilisting
      FROM dia_base
     GROUP BY 1, 2
),
dia AS MATERIALIZED (
    SELECT d.platform,
           d.ad_group_id,
           d.metric_date,
           d.metric_currency,
           d.ratio_g,
           d.fx_source_dia,
           d.cobertura_ok,
           COALESCE(gm.multilisting, false) AS multilisting
      FROM dia_base d
      LEFT JOIN grupo_multi gm
        ON gm.platform = d.platform
       AND gm.ad_group_id = d.ad_group_id
),
ent AS (
    SELECT m.ad_entity_id,
           m.platform,
           m.kind,
           m.ad_group_id,
           m.metric_currency,
           COUNT(*) AS filas,
           COUNT(*) FILTER (WHERE m.cost IS NULL) AS filas_sin_costo,
           COUNT(*) FILTER (
               WHERE m.ad_revenue IS NULL OR m.revenue_same_sku IS NULL
           ) AS filas_sin_par_halo,
           SUM(m.cost) AS cost_sum,
           SUM(m.ad_revenue) AS ad_revenue_sum,
           SUM(m.revenue_same_sku) AS revenue_same_sku_sum,
           BOOL_AND(b.cobertura_ok) AS cobertura_ok,
           COUNT(*) FILTER (WHERE b.ratio_g IS NULL) AS dias_sin_ratio,
           SUM(m.revenue_same_sku * b.ratio_g) AS cogs_sin_halo,
           SUM(m.ad_revenue * b.ratio_g) AS cogs_con_halo,
           BOOL_OR(b.ratio_g > 1) AS rango_invertido,
           CASE
               WHEN BOOL_OR(b.fx_source_dia = 'nearest_prior'::fx_source)
                   THEN 'nearest_prior'::fx_source
               WHEN BOOL_OR(b.fx_source_dia = 'exact'::fx_source)
                   THEN 'exact'::fx_source
               ELSE NULL::fx_source
           END AS fx_source,
           BOOL_OR(b.multilisting) AS precio_min_multilisting
      FROM metricas m
      JOIN dia b
        ON b.platform = m.platform
       AND b.ad_group_id = m.ad_group_id
       AND b.metric_date = m.metric_date
       AND b.metric_currency = m.metric_currency
     WHERE m.ad_group_id IS NOT NULL
     GROUP BY m.ad_entity_id, m.platform, m.kind, m.ad_group_id, m.metric_currency
    HAVING COUNT(*) FILTER (WHERE m.cost IS NULL) = 0
       AND COUNT(*) FILTER (
               WHERE m.ad_revenue IS NULL OR m.revenue_same_sku IS NULL
           ) = 0
       AND BOOL_AND(b.cobertura_ok)
       AND COUNT(*) FILTER (WHERE b.ratio_g IS NULL) = 0
)
SELECT e.platform,
       e.ad_entity_id,
       e.kind,
       e.metric_currency,
       v.d_from AS metric_date_from,
       v.d_to   AS metric_date_to,
       e.ad_revenue_sum,
       e.revenue_same_sku_sum,
       e.cost_sum,
       ROUND(e.cogs_sin_halo, 4) AS cogs_sin_halo,
       ROUND(e.cogs_con_halo, 4) AS cogs_con_halo,
       ROUND(e.revenue_same_sku_sum - e.cost_sum - ROUND(e.cogs_sin_halo, 4), 4)
           AS contrib_sin_halo,
       ROUND(e.ad_revenue_sum - e.cost_sum - ROUND(e.cogs_con_halo, 4), 4)
           AS contrib_con_halo,
       e.rango_invertido,
       e.fx_source,
       true AS no_decisoria,
       'contribucion_pre_cargos · no decisoria'::text AS etiqueta,
       'gasto_ads_metricas,cogs_proxy_d1'::text AS cargos_incluidos,
       'fee,refund,withholding,fee_type_ads_ledger'::text AS cargos_excluidos,
       CASE
           WHEN e.platform = 'amazon_mx'::platform
               THEN (v.d_to::timestamp AT TIME ZONE 'UTC')
           ELSE now()
       END AS precio_as_of,
       e.precio_min_multilisting
  FROM ent e
  CROSS JOIN ventana v;

COMMENT ON VIEW v_contribucion_entidad IS
  'VENTAS 01 C.1 (0119): contribucion por entidad (keyword|product_target) '
  'desde v_contribucion_base, unida una sola vez a metricas por igualdad de '
  '(grupo, dia, moneda). Costo vigente hoy del producto con la tasa de cada '
  'dia. Cobertura por monto: cada dia del grupo debe cubrir al menos 95 % del '
  'peso de venta; un producto sin ventas en la ventana pesa cero y no '
  'bloquea. La razon costo/precio se calcula sobre el peso cubierto. El resto '
  'de columnas y su semantica se conservan de 0006 a 0010 (ventana 90d '
  'madura, precio MX del ledger, precio US MIN listing_price marcado, '
  'ROUND(...,4) en dinero, no_decisoria=true, cargos fee/refund/withholding '
  'fuera).';

CREATE OR REPLACE VIEW v_contribucion_cobertura AS
WITH
ventana AS (
    SELECT ((now() AT TIME ZONE 'UTC')::date - 15 - 89) AS d_from,
           ((now() AT TIME ZONE 'UTC')::date - 15)      AS d_to
),
candidatos AS (
    SELECT DISTINCT e.id AS ad_entity_id,
           e.platform,
           e.kind,
           e.parent_id AS ad_group_id
      FROM ad_entity e
      JOIN v_metric_mature m ON m.ad_entity_id = e.id
      CROSS JOIN ventana v
     WHERE m.metric_date BETWEEN v.d_from AND v.d_to
),
metricas AS (
    SELECT e.id AS ad_entity_id,
           e.parent_id AS ad_group_id,
           e.platform,
           m.cost,
           m.ad_revenue,
           m.revenue_same_sku,
           m.metric_date,
           m.metric_currency
      FROM v_metric_mature m
      JOIN ad_entity e ON e.id = m.ad_entity_id
      CROSS JOIN ventana v
     WHERE e.kind IN ('keyword', 'product_target')
       AND m.metric_date BETWEEN v.d_from AND v.d_to
),
serie_flags AS (
    SELECT ad_entity_id,
           COUNT(*) FILTER (WHERE cost IS NULL) > 0 AS sin_costo,
           COUNT(*) FILTER (
               WHERE ad_revenue IS NULL OR revenue_same_sku IS NULL
           ) > 0 AS sin_par_halo
      FROM metricas
     GROUP BY 1
),
base AS MATERIALIZED (
    SELECT b.platform, b.ad_group_id, b.metric_currency, b.w_i, b.price_i,
           b.cost_amount, b.cost_currency, b.multilisting,
           (b.price_i IS NOT NULL AND b.price_i > 0) AS precio_ok,
           CASE
               WHEN b.price_i IS NOT NULL AND b.price_i > 0
                    AND b.cost_amount IS NOT NULL
                   THEN b.w_i * (b.cost_amount::numeric / b.price_i)
               ELSE NULL::numeric
           END AS termino
      FROM v_contribucion_base b
),
dias AS (
    SELECT DISTINCT platform, ad_group_id, metric_date, metric_currency
      FROM metricas
),
fx_dia AS (
    SELECT d.metric_date, r.rate, r.source
      FROM (SELECT DISTINCT metric_date FROM dias) d
      CROSS JOIN LATERAL fx_resolve(d.metric_date, 'USD'::currency, 'MXN'::currency) r
),
resumen_grupo AS (
    SELECT platform,
           ad_group_id,
           metric_currency,
           SUM(w_i) AS peso_total,
           SUM(w_i) FILTER (WHERE NOT precio_ok) AS peso_sin_precio,
           SUM(w_i) FILTER (WHERE precio_ok AND cost_amount IS NULL) AS peso_sin_costo
      FROM base
     GROUP BY 1, 2, 3
),
por_moneda_costo AS (
    SELECT platform,
           ad_group_id,
           metric_currency,
           cost_currency,
           SUM(w_i) AS peso_cubrible,
           SUM(termino) AS numerador,
           SUM(w_i) FILTER (WHERE multilisting) AS peso_multilisting
      FROM base
     WHERE precio_ok AND cost_amount IS NOT NULL
     GROUP BY 1, 2, 3, 4
),
dia_crudo AS (
    SELECT d.platform,
           d.ad_group_id,
           d.metric_date,
           d.metric_currency,
           rg.peso_total,
           rg.peso_sin_precio,
           rg.peso_sin_costo,
           COALESCE(SUM(mc.peso_cubrible) FILTER (
               WHERE mc.cost_currency = d.metric_currency OR fxd.rate IS NOT NULL
           ), 0) AS peso_cubierto,
           COALESCE(SUM(mc.peso_cubrible) FILTER (
               WHERE mc.cost_currency <> d.metric_currency AND fxd.rate IS NULL
           ), 0) AS peso_sin_fx,
           SUM(
               CASE
                   WHEN mc.cost_currency = d.metric_currency THEN mc.numerador
                   WHEN fxd.rate IS NOT NULL
                        AND d.metric_currency = 'USD'::currency
                        AND mc.cost_currency = 'MXN'::currency
                       THEN mc.numerador / fxd.rate
                   WHEN fxd.rate IS NOT NULL
                        AND d.metric_currency = 'MXN'::currency
                        AND mc.cost_currency = 'USD'::currency
                       THEN mc.numerador * fxd.rate
               END
           ) AS numerador_cubierto,
           BOOL_OR(
               mc.cost_currency <> d.metric_currency
               AND fxd.rate IS NOT NULL
               AND fxd.source = 'nearest_prior'::fx_source
               AND mc.peso_cubrible > 0
           ) AS fx_nearest,
           BOOL_OR(
               mc.cost_currency <> d.metric_currency
               AND fxd.rate IS NOT NULL
               AND fxd.source = 'exact'::fx_source
               AND mc.peso_cubrible > 0
           ) AS fx_exact,
           BOOL_OR(
               mc.peso_multilisting > 0
               AND (mc.cost_currency = d.metric_currency OR fxd.rate IS NOT NULL)
           ) AS multilisting_dia
      FROM dias d
      JOIN resumen_grupo rg
        ON rg.platform = d.platform
       AND rg.ad_group_id = d.ad_group_id
       AND rg.metric_currency = d.metric_currency
      LEFT JOIN por_moneda_costo mc
        ON mc.platform = d.platform
       AND mc.ad_group_id = d.ad_group_id
       AND mc.metric_currency = d.metric_currency
      LEFT JOIN fx_dia fxd
        ON fxd.metric_date = d.metric_date
     GROUP BY 1, 2, 3, 4, rg.peso_total, rg.peso_sin_precio, rg.peso_sin_costo
),
dia_base AS (
    SELECT platform,
           ad_group_id,
           metric_date,
           metric_currency,
           peso_total,
           peso_cubierto,
           peso_sin_precio,
           peso_sin_costo,
           peso_sin_fx,
           CASE
               WHEN peso_cubierto > 0 THEN numerador_cubierto / peso_cubierto
           END AS ratio_g,
           CASE
               WHEN fx_nearest THEN 'nearest_prior'::fx_source
               WHEN fx_exact THEN 'exact'::fx_source
               ELSE NULL::fx_source
           END AS fx_source_dia,
           (peso_total > 0 AND peso_cubierto >= 0.95 * peso_total) AS cobertura_ok,
           multilisting_dia
      FROM dia_crudo
),
grupo_multi AS (
    SELECT platform, ad_group_id, BOOL_OR(multilisting_dia) AS multilisting
      FROM dia_base
     GROUP BY 1, 2
),
dia AS MATERIALIZED (
    SELECT d.platform,
           d.ad_group_id,
           d.metric_date,
           d.metric_currency,
           d.peso_total,
           d.peso_cubierto,
           d.peso_sin_precio,
           d.peso_sin_costo,
           d.peso_sin_fx,
           d.ratio_g,
           d.fx_source_dia,
           d.cobertura_ok,
           COALESCE(gm.multilisting, false) AS multilisting
      FROM dia_base d
      LEFT JOIN grupo_multi gm
        ON gm.platform = d.platform
       AND gm.ad_group_id = d.ad_group_id
),
ok_ent AS (
    SELECT m.ad_entity_id
      FROM metricas m
      JOIN dia b
        ON b.platform = m.platform
       AND b.ad_group_id = m.ad_group_id
       AND b.metric_date = m.metric_date
       AND b.metric_currency = m.metric_currency
     WHERE m.ad_group_id IS NOT NULL
     GROUP BY m.ad_entity_id
    HAVING COUNT(*) FILTER (WHERE m.cost IS NULL) = 0
       AND COUNT(*) FILTER (
               WHERE m.ad_revenue IS NULL OR m.revenue_same_sku IS NULL
           ) = 0
       AND BOOL_AND(b.cobertura_ok)
       AND COUNT(*) FILTER (WHERE b.ratio_g IS NULL) = 0
),
cob_ent AS (
    SELECT m.ad_entity_id,
           BOOL_OR(b.peso_total IS NULL OR b.peso_total <= 0) AS sin_peso,
           BOOL_OR(b.peso_total IS NOT NULL AND b.peso_total > 0
                   AND COALESCE(b.peso_cubierto, 0) < 0.95 * b.peso_total)
               AS cobertura_baja,
           COALESCE(SUM(b.peso_sin_precio) FILTER (WHERE b.peso_total > 0), 0)
               AS w_sin_precio,
           COALESCE(SUM(b.peso_sin_costo) FILTER (WHERE b.peso_total > 0), 0)
               AS w_sin_costo,
           COALESCE(SUM(b.peso_sin_fx) FILTER (WHERE b.peso_total > 0), 0)
               AS w_sin_fx
      FROM metricas m
      LEFT JOIN dia b
        ON b.platform = m.platform
       AND b.ad_group_id = m.ad_group_id
       AND b.metric_date = m.metric_date
       AND b.metric_currency = m.metric_currency
     GROUP BY m.ad_entity_id
)
SELECT c.platform,
       c.ad_entity_id,
       c.kind,
       CASE
           WHEN c.kind NOT IN ('keyword', 'product_target') THEN 'kind_fuera'
           WHEN c.ad_group_id IS NULL THEN 'sin_padre'
           WHEN COALESCE(sf.sin_costo, false) OR COALESCE(sf.sin_par_halo, false)
               THEN 'serie_incompleta'
           WHEN COALESCE(ce.sin_peso, false) THEN 'sin_mezcla_ledger'
           WHEN ce.cobertura_baja THEN
               CASE
                   WHEN ce.w_sin_fx > 0 AND ce.w_sin_fx >= ce.w_sin_precio
                        AND ce.w_sin_fx >= ce.w_sin_costo THEN 'sin_fx'
                   WHEN ce.w_sin_precio > 0 AND ce.w_sin_precio >= ce.w_sin_costo
                       THEN 'sin_precio'
                   ELSE 'catalogo_parcial'
               END
           ELSE 'catalogo_parcial'
       END AS motivo
  FROM candidatos c
  LEFT JOIN ok_ent ok ON ok.ad_entity_id = c.ad_entity_id
  LEFT JOIN serie_flags sf ON sf.ad_entity_id = c.ad_entity_id
  LEFT JOIN cob_ent ce ON ce.ad_entity_id = c.ad_entity_id
 WHERE ok.ad_entity_id IS NULL;

COMMENT ON VIEW v_contribucion_cobertura IS
  'VENTAS 01 C.1 (0119): entidades con metricas maduras en la ventana que no '
  'salen en v_contribucion_entidad, con motivo: kind_fuera, sin_padre, '
  'serie_incompleta, sin_mezcla_ledger, sin_precio, sin_fx, catalogo_parcial. '
  'El motivo usa la misma regla de cobertura por monto (95 % del peso de venta '
  'del grupo por dia) y la misma vista base v_contribucion_base. Un grupo sin '
  'peso da sin_mezcla_ledger. catalogo_parcial = falta el costo o el precio '
  'de algun producto con peso.';
