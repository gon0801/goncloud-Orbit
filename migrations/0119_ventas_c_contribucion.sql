-- sonda-aplicada: SELECT coalesce(to_regclass('public.v_contribucion_base') IS NOT NULL AND to_regclass('public.v_contribucion_entidad') IS NOT NULL AND to_regclass('public.v_contribucion_cobertura') IS NOT NULL AND coalesce(pg_get_viewdef(to_regclass('public.v_contribucion_entidad'), true) LIKE '%v_contribucion_base%', false) AND coalesce(pg_get_viewdef(to_regclass('public.v_contribucion_cobertura'), true) LIKE '%v_contribucion_base%', false) AND coalesce(has_table_privilege('app_read', to_regclass('public.v_contribucion_base'), 'SELECT'), false) AND coalesce(has_table_privilege('app_ingest', to_regclass('public.v_contribucion_base'), 'SELECT'), false) AND coalesce(has_table_privilege('app_decide', to_regclass('public.v_contribucion_base'), 'SELECT'), false) AND coalesce(has_table_privilege('app_admin', to_regclass('public.v_contribucion_base'), 'SELECT'), false), false)
-- 0119 (VENTAS 01 C.1): contribucion con costo vigente hoy y cobertura por monto.
--
-- 1. v_contribucion_base: lo comun a las dos vistas de contribucion a grano
--    (grupo, dia, moneda, producto): peso de venta w_i en la ventana, precio,
--    costo vigente hoy convertido con el tipo de cambio de cada dia, fuente
--    del fx, marca de fx faltante y marca de producto multilisting.
-- 2. Costo: el vigente hoy del producto, la misma condicion que usa
--    v_margen_linea para costo_vigente (valid_from <= hoy UTC y valid_to
--    abierto o futuro). El tipo de cambio sigue siendo el de cada dia.
-- 3. Cobertura por monto: en cada dia del grupo, los productos con precio,
--    costo y tipo de cambio deben sumar al menos 95 % del peso de venta del
--    grupo ese dia. Un producto vivo sin ventas en la ventana pesa cero y no
--    bloquea. La razon costo/precio se calcula sobre el peso cubierto.
-- 4. v_contribucion_entidad conserva nombres, orden, tipos, permisos y
--    comentario de sus columnas; v_contribucion_cobertura da el motivo con la
--    misma regla de 95 % y la misma vista base.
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
    SELECT e.id              AS ad_entity_id,
           e.platform,
           e.parent_id       AS ad_group_id,
           m.metric_date,
           m.metric_currency
      FROM v_metric_mature m
      JOIN ad_entity e ON e.id = m.ad_entity_id
      CROSS JOIN ventana v
     WHERE e.kind IN ('keyword', 'product_target')
       AND e.platform IN ('amazon_mx'::platform, 'amazon_us'::platform)
       AND m.metric_date BETWEEN v.d_from AND v.d_to
),
dias_grupo AS (
    SELECT DISTINCT ad_group_id, platform, metric_date, metric_currency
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
fx_dia AS (
    SELECT d.metric_date, r.rate, r.source
      FROM (SELECT DISTINCT metric_date FROM dias_grupo) d
      CROSS JOIN LATERAL fx_resolve(d.metric_date, 'USD'::currency, 'MXN'::currency) r
),
costo_vigente AS (
    SELECT c.product_id, c.cost_amount, c.cost_currency
      FROM sku_cost c
     WHERE c.valid_from <= (now() AT TIME ZONE 'UTC')::date
       AND (c.valid_to IS NULL OR (now() AT TIME ZONE 'UTC')::date < c.valid_to)
),
producto_dia AS (
    SELECT d.platform,
           d.ad_group_id,
           d.metric_date,
           d.metric_currency,
           cv.product_id,
           w.w_i,
           CASE
               WHEN d.platform = 'amazon_mx'::platform THEN pm.price_i
               WHEN d.platform = 'amazon_us'::platform
                    AND d.metric_currency = 'USD'::currency THEN pu.price_i
               ELSE NULL::numeric
           END AS price_i,
           CASE
               WHEN co.product_id IS NULL THEN NULL::numeric
               WHEN d.metric_currency = co.cost_currency THEN co.cost_amount::numeric
               WHEN d.metric_currency = 'USD'::currency
                    AND co.cost_currency = 'MXN'::currency
                    AND fxd.rate IS NOT NULL
                   THEN co.cost_amount::numeric / fxd.rate
               WHEN d.metric_currency = 'MXN'::currency
                    AND co.cost_currency = 'USD'::currency
                    AND fxd.rate IS NOT NULL
                   THEN co.cost_amount::numeric * fxd.rate
               ELSE NULL::numeric
           END AS cost_i,
           CASE
               WHEN co.product_id IS NULL THEN NULL::fx_source
               WHEN d.metric_currency = co.cost_currency THEN NULL::fx_source
               WHEN d.metric_currency = 'USD'::currency
                    AND co.cost_currency = 'MXN'::currency
                    AND fxd.rate IS NOT NULL
                   THEN fxd.source
               WHEN d.metric_currency = 'MXN'::currency
                    AND co.cost_currency = 'USD'::currency
                    AND fxd.rate IS NOT NULL
                   THEN fxd.source
               ELSE NULL::fx_source
           END AS fx_source_dia,
           CASE
               WHEN co.product_id IS NOT NULL
                    AND d.metric_currency <> co.cost_currency
                    AND NOT (
                        (d.metric_currency = 'USD'::currency
                         AND co.cost_currency = 'MXN'::currency)
                        OR (d.metric_currency = 'MXN'::currency
                            AND co.cost_currency = 'USD'::currency)
                    ) THEN true
               WHEN co.product_id IS NOT NULL
                    AND d.metric_currency <> co.cost_currency
                    AND fxd.rate IS NULL THEN true
               ELSE false
           END AS sin_fx,
           (pm2.product_id IS NOT NULL) AS multilisting
      FROM dias_grupo d
      JOIN catalogo_vivo cv
        ON cv.ad_group_id = d.ad_group_id
       AND cv.platform = d.platform
      LEFT JOIN pesos w
        ON w.ad_group_id = cv.ad_group_id
       AND w.platform = cv.platform
       AND w.product_id = cv.product_id
      LEFT JOIN precio_mx pm
        ON pm.platform = d.platform
       AND pm.product_id = cv.product_id
      LEFT JOIN precio_us pu
        ON pu.platform = d.platform
       AND pu.product_id = cv.product_id
      LEFT JOIN costo_vigente co
        ON co.product_id = cv.product_id
      LEFT JOIN fx_dia fxd
        ON fxd.metric_date = d.metric_date
      LEFT JOIN producto_multilisting pm2
        ON pm2.platform = d.platform
       AND pm2.product_id = cv.product_id
)
SELECT platform,
       ad_group_id,
       metric_date,
       metric_currency,
       product_id,
       w_i,
       price_i,
       cost_i,
       fx_source_dia,
       sin_fx,
       multilisting
  FROM producto_dia;

COMMENT ON VIEW v_contribucion_base IS
  'VENTAS 01 C.1 (0119): base comun de v_contribucion_entidad y '
  'v_contribucion_cobertura, a grano (grupo, dia, moneda, producto del '
  'catalogo vivo). w_i = peso de venta del producto en la ventana; price_i = '
  'precio MX del ledger o MIN listing_price USD; cost_i = costo vigente hoy '
  '(misma condicion que v_margen_linea.costo_vigente) convertido con el fx de '
  'cada dia; sin_fx = hubo costo pero no se pudo convertir; multilisting = '
  'producto US con mas de un listing a precio distinto. Un producto sin ventas '
  'en la ventana trae w_i NULL (peso cero, no bloquea).';

GRANT SELECT ON v_contribucion_base TO app_read, app_ingest, app_decide, app_admin;

CREATE OR REPLACE VIEW v_contribucion_entidad AS
WITH
ventana AS (
    SELECT ((now() AT TIME ZONE 'UTC')::date - 15 - 89) AS d_from,
           ((now() AT TIME ZONE 'UTC')::date - 15)      AS d_to
),
base AS MATERIALIZED (
    SELECT b.*,
           (b.w_i IS NOT NULL
            AND b.price_i IS NOT NULL AND b.price_i > 0
            AND b.cost_i IS NOT NULL) AS cubierto
      FROM v_contribucion_base b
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
serie AS (
    SELECT ad_entity_id,
           platform,
           kind,
           ad_group_id,
           metric_currency,
           COUNT(*) AS filas,
           COUNT(*) FILTER (WHERE cost IS NULL) AS filas_sin_costo,
           COUNT(*) FILTER (
               WHERE ad_revenue IS NULL OR revenue_same_sku IS NULL
           ) AS filas_sin_par_halo,
           SUM(cost) AS cost_sum,
           SUM(ad_revenue) AS ad_revenue_sum,
           SUM(revenue_same_sku) AS revenue_same_sku_sum
      FROM metricas
     GROUP BY 1, 2, 3, 4, 5
),
serie_ok AS (
    SELECT *
      FROM serie
     WHERE ad_group_id IS NOT NULL
       AND filas_sin_costo = 0
       AND filas_sin_par_halo = 0
       AND filas > 0
),
dias_entidad AS (
    SELECT DISTINCT ad_entity_id, ad_group_id, platform, metric_date, metric_currency
      FROM metricas
),
cobertura_dia AS (
    SELECT platform,
           ad_group_id,
           metric_date,
           metric_currency,
           SUM(w_i) FILTER (WHERE w_i IS NOT NULL) AS peso_total,
           SUM(w_i) FILTER (WHERE cubierto) AS peso_cubierto
      FROM base
     GROUP BY 1, 2, 3, 4
),
cobertura_entidad AS (
    SELECT dd.ad_entity_id,
           cd.peso_total,
           cd.peso_cubierto
      FROM dias_entidad dd
      LEFT JOIN cobertura_dia cd
        ON cd.platform = dd.platform
       AND cd.ad_group_id = dd.ad_group_id
       AND cd.metric_date = dd.metric_date
       AND cd.metric_currency = dd.metric_currency
),
cobertura_ok AS (
    SELECT s.ad_entity_id
      FROM serie_ok s
     WHERE NOT EXISTS (
           SELECT 1
             FROM cobertura_entidad c
            WHERE c.ad_entity_id = s.ad_entity_id
              AND (c.peso_total IS NULL
                   OR c.peso_total <= 0
                   OR c.peso_cubierto IS NULL
                   OR c.peso_cubierto < 0.95 * c.peso_total)
       )
),
ratio_dia_grupo AS (
    SELECT platform,
           ad_group_id,
           metric_date,
           metric_currency,
           SUM(w_i * (cost_i / price_i)) FILTER (WHERE cubierto)
             / NULLIF(SUM(w_i) FILTER (WHERE cubierto), 0) AS ratio_g,
           CASE
               WHEN BOOL_OR(fx_source_dia = 'nearest_prior'::fx_source AND cubierto)
                   THEN 'nearest_prior'::fx_source
               WHEN BOOL_OR(fx_source_dia = 'exact'::fx_source AND cubierto)
                   THEN 'exact'::fx_source
               ELSE NULL::fx_source
           END AS fx_source_dia
      FROM base
     WHERE w_i IS NOT NULL
     GROUP BY 1, 2, 3, 4
),
ratio_dia AS (
    SELECT dd.ad_entity_id,
           dd.metric_date,
           dd.metric_currency,
           rg.ratio_g,
           rg.fx_source_dia
      FROM ratio_dia_grupo rg
      JOIN dias_entidad dd
        ON dd.ad_group_id = rg.ad_group_id
       AND dd.platform = rg.platform
       AND dd.metric_date = rg.metric_date
       AND dd.metric_currency = rg.metric_currency
      JOIN serie_ok s ON s.ad_entity_id = dd.ad_entity_id
      JOIN cobertura_ok ok ON ok.ad_entity_id = dd.ad_entity_id
),
ratio_ok AS (
    SELECT ad_entity_id
      FROM (
           SELECT ad_entity_id,
                  COUNT(*) AS dias,
                  COUNT(*) FILTER (WHERE ratio_g IS NULL) AS dias_malos
             FROM ratio_dia
            GROUP BY 1
      ) x
     WHERE dias > 0 AND dias_malos = 0
),
grupo_multilisting AS (
    SELECT ad_group_id, platform
      FROM base
     WHERE w_i IS NOT NULL AND cubierto AND multilisting
     GROUP BY 1, 2
),
cogs_diario AS (
    SELECT m.ad_entity_id,
           SUM(m.revenue_same_sku * r.ratio_g) AS cogs_sin_halo,
           SUM(m.ad_revenue * r.ratio_g) AS cogs_con_halo,
           BOOL_OR(r.ratio_g > 1) AS rango_invertido,
           CASE
               WHEN BOOL_OR(r.fx_source_dia = 'nearest_prior'::fx_source)
                   THEN 'nearest_prior'::fx_source
               WHEN BOOL_OR(r.fx_source_dia = 'exact'::fx_source)
                   THEN 'exact'::fx_source
               ELSE NULL::fx_source
           END AS fx_source
      FROM metricas m
      JOIN ratio_dia r
        ON r.ad_entity_id = m.ad_entity_id
       AND r.metric_date = m.metric_date
       AND r.metric_currency = m.metric_currency
      JOIN ratio_ok ok ON ok.ad_entity_id = m.ad_entity_id
     GROUP BY 1
)
SELECT s.platform,
       s.ad_entity_id,
       s.kind,
       s.metric_currency,
       v.d_from AS metric_date_from,
       v.d_to   AS metric_date_to,
       s.ad_revenue_sum,
       s.revenue_same_sku_sum,
       s.cost_sum,
       ROUND(c.cogs_sin_halo, 4) AS cogs_sin_halo,
       ROUND(c.cogs_con_halo, 4) AS cogs_con_halo,
       ROUND(s.revenue_same_sku_sum - s.cost_sum - ROUND(c.cogs_sin_halo, 4), 4)
           AS contrib_sin_halo,
       ROUND(s.ad_revenue_sum - s.cost_sum - ROUND(c.cogs_con_halo, 4), 4)
           AS contrib_con_halo,
       c.rango_invertido,
       c.fx_source,
       true AS no_decisoria,
       'contribucion_pre_cargos · no decisoria'::text AS etiqueta,
       'gasto_ads_metricas,cogs_proxy_d1'::text AS cargos_incluidos,
       'fee,refund,withholding,fee_type_ads_ledger'::text AS cargos_excluidos,
       CASE
           WHEN s.platform = 'amazon_mx'::platform
               THEN (v.d_to::timestamp AT TIME ZONE 'UTC')
           ELSE now()
       END AS precio_as_of,
       (gm.ad_group_id IS NOT NULL) AS precio_min_multilisting
  FROM serie_ok s
  JOIN cobertura_ok cob ON cob.ad_entity_id = s.ad_entity_id
  JOIN ratio_ok ro ON ro.ad_entity_id = s.ad_entity_id
  JOIN cogs_diario c ON c.ad_entity_id = s.ad_entity_id
  LEFT JOIN grupo_multilisting gm
    ON gm.ad_group_id = s.ad_group_id AND gm.platform = s.platform
  CROSS JOIN ventana v
 WHERE c.cogs_sin_halo IS NOT NULL
   AND c.cogs_con_halo IS NOT NULL;

COMMENT ON VIEW v_contribucion_entidad IS
  'VENTAS 01 C.1 (0119): contribucion por entidad (keyword|product_target) '
  'desde v_contribucion_base. Costo: vigente hoy del producto (misma condicion '
  'que v_margen_linea.costo_vigente) convertido con el tipo de cambio de cada '
  'dia. Cobertura por monto: en cada dia, los productos con precio, costo y '
  'tipo de cambio deben sumar al menos 95 % del peso de venta del grupo; un '
  'producto sin ventas en la ventana pesa cero y no bloquea. La razon '
  'costo/precio se calcula sobre el peso cubierto. El resto de columnas y su '
  'semantica se conservan de 0006 a 0010 (ventana 90d madura, precio MX del '
  'ledger, precio US MIN listing_price marcado, ROUND(...,4) en dinero, '
  'no_decisoria=true, cargos fee/refund/withholding fuera).';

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
dias_entidad AS (
    SELECT DISTINCT ad_entity_id, ad_group_id, platform, metric_date, metric_currency
      FROM metricas
),
base_estado AS MATERIALIZED (
    SELECT b.*,
           CASE
               WHEN b.price_i IS NULL OR b.price_i <= 0 THEN 'sin_precio'
               WHEN b.cost_i IS NULL AND NOT b.sin_fx THEN 'sin_costo'
               WHEN b.sin_fx THEN 'sin_fx'
               ELSE 'cubierto'
           END AS estado
      FROM v_contribucion_base b
),
cob_grupo AS (
    SELECT platform,
           ad_group_id,
           metric_date,
           metric_currency,
           SUM(w_i) FILTER (WHERE w_i IS NOT NULL) AS peso_total,
           SUM(w_i) FILTER (WHERE w_i IS NOT NULL AND estado = 'cubierto')
               AS peso_cubierto,
           SUM(w_i) FILTER (WHERE w_i IS NOT NULL AND estado = 'sin_precio')
               AS peso_sin_precio,
           SUM(w_i) FILTER (WHERE w_i IS NOT NULL AND estado = 'sin_costo')
               AS peso_sin_costo,
           SUM(w_i) FILTER (WHERE w_i IS NOT NULL AND estado = 'sin_fx')
               AS peso_sin_fx
      FROM base_estado
     GROUP BY 1, 2, 3, 4
),
cob_entidad AS (
    SELECT dd.ad_entity_id,
           BOOL_OR(cg.peso_total IS NULL OR cg.peso_total <= 0) AS sin_peso,
           BOOL_OR(cg.peso_total IS NOT NULL AND cg.peso_total > 0
                   AND COALESCE(cg.peso_cubierto, 0) < 0.95 * cg.peso_total)
               AS cobertura_baja,
           COALESCE(SUM(cg.peso_sin_precio) FILTER (WHERE cg.peso_total > 0), 0)
               AS w_sin_precio,
           COALESCE(SUM(cg.peso_sin_costo) FILTER (WHERE cg.peso_total > 0), 0)
               AS w_sin_costo,
           COALESCE(SUM(cg.peso_sin_fx) FILTER (WHERE cg.peso_total > 0), 0)
               AS w_sin_fx
      FROM dias_entidad dd
      LEFT JOIN cob_grupo cg
        ON cg.platform = dd.platform
       AND cg.ad_group_id = dd.ad_group_id
       AND cg.metric_date = dd.metric_date
       AND cg.metric_currency = dd.metric_currency
     GROUP BY 1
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
  LEFT JOIN v_contribucion_entidad ok ON ok.ad_entity_id = c.ad_entity_id
  LEFT JOIN serie_flags sf ON sf.ad_entity_id = c.ad_entity_id
  LEFT JOIN cob_entidad ce ON ce.ad_entity_id = c.ad_entity_id
 WHERE ok.ad_entity_id IS NULL;

COMMENT ON VIEW v_contribucion_cobertura IS
  'VENTAS 01 C.1 (0119): entidades con metricas maduras en la ventana que no '
  'salen en v_contribucion_entidad, con motivo: kind_fuera, sin_padre, '
  'serie_incompleta, sin_mezcla_ledger, sin_precio, sin_fx, catalogo_parcial. '
  'El motivo usa la misma regla de cobertura por monto (95 % del peso de venta '
  'del grupo por dia) y la misma vista base v_contribucion_base. '
  'catalogo_parcial = falta el costo o el precio de algun producto con peso.';
