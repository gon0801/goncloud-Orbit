-- 0119 REVERSA (VENTAS 01 C.1): devuelve v_contribucion_entidad y
-- v_contribucion_cobertura a la definicion que deja la 0118 y borra
-- v_contribucion_base. Las vistas quedan byte a byte como estaban.
--
-- Sin BEGIN/COMMIT (docs/DEPLOY.md, Cabecera de sonda). No re-runnable.
-- Reversa de 0119_ventas_c_contribucion.sql.

DO $$
BEGIN
    IF to_regclass('public.v_contribucion_base') IS NULL THEN
        RAISE EXCEPTION '0119 reversa: falta v_contribucion_base (la 0119 no esta aplicada)';
    END IF;
END $$;

CREATE OR REPLACE VIEW v_contribucion_entidad AS
 WITH ventana AS (
         SELECT (now() AT TIME ZONE 'UTC'::text)::date - 15 - 89 AS d_from,
            (now() AT TIME ZONE 'UTC'::text)::date - 15 AS d_to
        ), metricas AS (
         SELECT e.id AS ad_entity_id,
            e.platform,
            e.kind,
            e.parent_id AS ad_group_id,
            m.metric_date,
            m.metric_currency,
            m.cost,
            m.ad_revenue,
            m.revenue_same_sku
           FROM v_metric_mature m
             JOIN ad_entity e ON e.id = m.ad_entity_id
             CROSS JOIN ventana v_1
          WHERE (e.kind = ANY (ARRAY['keyword'::ad_entity_kind, 'product_target'::ad_entity_kind])) AND (e.platform = ANY (ARRAY['amazon_mx'::platform, 'amazon_us'::platform])) AND m.metric_date >= v_1.d_from AND m.metric_date <= v_1.d_to
        ), serie AS (
         SELECT metricas.ad_entity_id,
            metricas.platform,
            metricas.kind,
            metricas.ad_group_id,
            metricas.metric_currency,
            count(*) AS filas,
            count(*) FILTER (WHERE metricas.cost IS NULL) AS filas_sin_costo,
            count(*) FILTER (WHERE metricas.ad_revenue IS NULL OR metricas.revenue_same_sku IS NULL) AS filas_sin_par_halo,
            sum(metricas.cost::numeric) AS cost_sum,
            sum(metricas.ad_revenue::numeric) AS ad_revenue_sum,
            sum(metricas.revenue_same_sku::numeric) AS revenue_same_sku_sum
           FROM metricas
          GROUP BY metricas.ad_entity_id, metricas.platform, metricas.kind, metricas.ad_group_id, metricas.metric_currency
        ), serie_ok AS (
         SELECT serie.ad_entity_id,
            serie.platform,
            serie.kind,
            serie.ad_group_id,
            serie.metric_currency,
            serie.filas,
            serie.filas_sin_costo,
            serie.filas_sin_par_halo,
            serie.cost_sum,
            serie.ad_revenue_sum,
            serie.revenue_same_sku_sum
           FROM serie
          WHERE serie.ad_group_id IS NOT NULL AND serie.filas_sin_costo = 0 AND serie.filas_sin_par_halo = 0 AND serie.filas > 0
        ), vivos AS (
         SELECT pa.parent_id AS ad_group_id,
            pa.platform,
            pa.id AS product_ad_id,
            pa.listing_id,
            l.product_id,
            l.listing_price,
            l.price_currency
           FROM ad_entity pa
             JOIN ad_entity_state st ON st.ad_entity_id = pa.id
             LEFT JOIN listing l ON l.id = pa.listing_id
          WHERE pa.kind = 'product_ad'::ad_entity_kind AND (st.status = ANY (ARRAY['ENABLED'::text, 'PAUSED'::text]))
        ), vivos_cnt AS (
         SELECT vivos.ad_group_id,
            vivos.platform,
            count(*) AS n_vivos
           FROM vivos
          GROUP BY vivos.ad_group_id, vivos.platform
        ), precio_mx AS (
         SELECT l.platform,
            l.product_id,
            sum(l.item_price::numeric) / sum(l.quantity)::numeric AS price_i,
            sum(l.amount::numeric) AS venta_ledger
           FROM v_ledger_vigente l
             CROSS JOIN ventana v_1
          WHERE l.kind = 'sale'::ledger_kind AND l.product_id IS NOT NULL AND l.item_price IS NOT NULL AND l.quantity IS NOT NULL AND l.quantity > 0 AND l.event_date >= v_1.d_from AND l.event_date <= v_1.d_to AND l.platform = 'amazon_mx'::platform
          GROUP BY l.platform, l.product_id
        ), precio_us AS (
         SELECT v_1.platform,
            v_1.product_id,
            min(v_1.listing_price::numeric) AS price_i,
            'USD'::currency AS price_currency
           FROM vivos v_1
          WHERE v_1.platform = 'amazon_us'::platform AND v_1.listing_price IS NOT NULL AND v_1.product_id IS NOT NULL AND v_1.price_currency = 'USD'::currency
          GROUP BY v_1.platform, v_1.product_id
        ), producto_multilisting AS (
         SELECT v_1.platform,
            v_1.product_id
           FROM vivos v_1
          WHERE v_1.platform = 'amazon_us'::platform AND v_1.listing_price IS NOT NULL AND v_1.product_id IS NOT NULL AND v_1.price_currency = 'USD'::currency
          GROUP BY v_1.platform, v_1.product_id
         HAVING count(DISTINCT v_1.listing_price) > 1
        ), catalogo_vivo AS (
         SELECT DISTINCT vivos.ad_group_id,
            vivos.platform,
            vivos.product_id
           FROM vivos
          WHERE vivos.product_id IS NOT NULL
        ), ventas_peso AS (
         SELECT vl.ad_group_id,
            vl.platform,
            vl.product_id,
            sum(vl.amount::numeric) AS venta_ledger
           FROM ( SELECT cv.ad_group_id,
                    cv.platform,
                    cv.product_id,
                    l.amount,
                    l.amount_currency
                   FROM catalogo_vivo cv
                     JOIN v_ledger_vigente l ON l.product_id = cv.product_id AND l.platform = cv.platform
                     CROSS JOIN ventana v_1
                  WHERE l.kind = 'sale'::ledger_kind AND l.event_date >= v_1.d_from AND l.event_date <= v_1.d_to) vl
          GROUP BY vl.ad_group_id, vl.platform, vl.product_id
         HAVING count(DISTINCT vl.amount_currency) = 1
        ), sigma AS (
         SELECT ventas_peso.ad_group_id,
            ventas_peso.platform,
            sum(ventas_peso.venta_ledger) AS sigma_ventas
           FROM ventas_peso
          GROUP BY ventas_peso.ad_group_id, ventas_peso.platform
        ), pesos AS (
         SELECT p.ad_group_id,
            p.platform,
            p.product_id,
            p.venta_ledger / s_1.sigma_ventas AS w_i
           FROM ventas_peso p
             JOIN sigma s_1 ON s_1.ad_group_id = p.ad_group_id AND s_1.platform = p.platform
          WHERE s_1.sigma_ventas > 0::numeric
        ), grupo_multilisting AS (
         SELECT DISTINCT p.ad_group_id,
            p.platform
           FROM pesos p
             JOIN producto_multilisting pm ON pm.platform = p.platform AND pm.product_id = p.product_id
        ), vivos_pesos AS (
         SELECT v_1.ad_group_id,
            v_1.platform,
            v_1.product_ad_id,
            v_1.listing_id,
            v_1.product_id,
            p.w_i
           FROM vivos v_1
             LEFT JOIN pesos p ON p.ad_group_id = v_1.ad_group_id AND p.platform = v_1.platform AND p.product_id = v_1.product_id
        ), dias_entidad AS (
         SELECT DISTINCT metricas.ad_entity_id,
            metricas.ad_group_id,
            metricas.platform,
            metricas.metric_date,
            metricas.metric_currency
           FROM metricas
        ), fx_dia AS (
         SELECT d.metric_date,
            r.rate,
            r.source
           FROM ( SELECT DISTINCT dias_entidad.metric_date
                   FROM dias_entidad) d
             CROSS JOIN LATERAL fx_resolve(d.metric_date, 'USD'::currency, 'MXN'::currency) r(rate, rate_date, source)
        ), costo_producto_dia AS (
         SELECT pd.product_id,
            pd.metric_date,
            c_1.id AS sku_cost_id,
            c_1.cost_amount,
            c_1.cost_currency
           FROM ( SELECT DISTINCT vv.product_id,
                    d.metric_date
                   FROM dias_entidad d
                     JOIN vivos vv ON vv.ad_group_id = d.ad_group_id AND vv.platform = d.platform
                  WHERE vv.product_id IS NOT NULL) pd
             LEFT JOIN sku_cost c_1 ON c_1.product_id = pd.product_id AND pd.metric_date >= c_1.valid_from AND (c_1.valid_to IS NULL OR pd.metric_date < c_1.valid_to)
        ), vivo_dia AS (
         SELECT d.ad_group_id,
            d.platform,
            d.metric_date,
            d.metric_currency,
            vp.product_ad_id,
            vp.product_id,
            vp.listing_id,
            vp.w_i,
                CASE
                    WHEN cpd.sku_cost_id IS NULL THEN NULL::numeric
                    WHEN d.metric_currency = cpd.cost_currency THEN cpd.cost_amount::numeric
                    WHEN d.metric_currency = 'USD'::currency AND cpd.cost_currency = 'MXN'::currency AND fxd.rate IS NOT NULL THEN cpd.cost_amount::numeric / fxd.rate
                    WHEN d.metric_currency = 'MXN'::currency AND cpd.cost_currency = 'USD'::currency AND fxd.rate IS NOT NULL THEN cpd.cost_amount::numeric * fxd.rate
                    ELSE NULL::numeric
                END AS cost_i,
                CASE
                    WHEN d.metric_currency = cpd.cost_currency THEN NULL::fx_source
                    WHEN d.metric_currency = 'USD'::currency AND cpd.cost_currency = 'MXN'::currency THEN fxd.source
                    WHEN d.metric_currency = 'MXN'::currency AND cpd.cost_currency = 'USD'::currency THEN fxd.source
                    ELSE NULL::fx_source
                END AS fx_source_dia,
                CASE
                    WHEN cpd.sku_cost_id IS NULL THEN true
                    WHEN d.metric_currency = cpd.cost_currency THEN false
                    WHEN d.metric_currency = 'USD'::currency AND cpd.cost_currency = 'MXN'::currency AND fxd.rate IS NULL THEN true
                    WHEN d.metric_currency = 'MXN'::currency AND cpd.cost_currency = 'USD'::currency AND fxd.rate IS NULL THEN true
                    WHEN d.metric_currency <> cpd.cost_currency AND NOT (d.metric_currency = 'USD'::currency AND cpd.cost_currency = 'MXN'::currency OR d.metric_currency = 'MXN'::currency AND cpd.cost_currency = 'USD'::currency) THEN true
                    ELSE false
                END AS sin_fx,
                CASE
                    WHEN d.platform = 'amazon_mx'::platform THEN pm.price_i
                    WHEN d.platform = 'amazon_us'::platform AND pu.price_currency = d.metric_currency THEN pu.price_i
                    ELSE NULL::numeric
                END AS price_i
           FROM ( SELECT DISTINCT dias_entidad.ad_group_id,
                    dias_entidad.platform,
                    dias_entidad.metric_date,
                    dias_entidad.metric_currency
                   FROM dias_entidad) d
             JOIN vivos_pesos vp ON vp.ad_group_id = d.ad_group_id AND vp.platform = d.platform
             LEFT JOIN costo_producto_dia cpd ON cpd.product_id = vp.product_id AND cpd.metric_date = d.metric_date
             LEFT JOIN fx_dia fxd ON fxd.metric_date = d.metric_date
             LEFT JOIN precio_mx pm ON pm.platform = d.platform AND pm.product_id = vp.product_id
             LEFT JOIN precio_us pu ON pu.platform = d.platform AND pu.product_id = vp.product_id
        ), cobertura AS (
         SELECT vd.ad_group_id,
            vd.platform,
            vd.metric_date,
            vd.metric_currency,
            count(*) AS n_vivos_dia,
            count(*) FILTER (WHERE vd.listing_id IS NOT NULL AND vd.product_id IS NOT NULL AND vd.cost_i IS NOT NULL AND NOT vd.sin_fx AND (vd.platform = 'amazon_us'::platform AND vd.price_i IS NOT NULL AND vd.price_i > 0::numeric OR vd.platform = 'amazon_mx'::platform)) AS n_completos_base,
            count(*) FILTER (WHERE vd.w_i IS NOT NULL AND (vd.price_i IS NULL OR vd.price_i <= 0::numeric)) AS n_peso_sin_precio
           FROM vivo_dia vd
          GROUP BY vd.ad_group_id, vd.platform, vd.metric_date, vd.metric_currency
        ), cobertura_entidad AS (
         SELECT dd.ad_entity_id,
            c_1.ad_group_id,
            c_1.platform,
            c_1.metric_date,
            c_1.n_vivos_dia,
            c_1.n_completos_base,
            c_1.n_peso_sin_precio
           FROM cobertura c_1
             JOIN dias_entidad dd ON dd.ad_group_id = c_1.ad_group_id AND dd.platform = c_1.platform AND dd.metric_date = c_1.metric_date AND dd.metric_currency = c_1.metric_currency
        ), cobertura_ok AS (
         SELECT s_1.ad_entity_id
           FROM serie_ok s_1
             JOIN vivos_cnt vc ON vc.ad_group_id = s_1.ad_group_id AND vc.platform = s_1.platform
          WHERE vc.n_vivos > 0 AND NOT (EXISTS ( SELECT 1
                   FROM cobertura_entidad c_1
                  WHERE c_1.ad_entity_id = s_1.ad_entity_id AND (c_1.n_completos_base < c_1.n_vivos_dia OR c_1.n_peso_sin_precio > 0 OR c_1.n_vivos_dia <> vc.n_vivos)))
        ), con_mezcla AS (
         SELECT s_1.ad_entity_id
           FROM serie_ok s_1
             JOIN sigma g ON g.ad_group_id = s_1.ad_group_id AND g.platform = s_1.platform
          WHERE g.sigma_ventas > 0::numeric
        ), ratio_dia_grupo AS (
         SELECT c_1.ad_group_id,
            c_1.platform,
            c_1.metric_date,
            c_1.metric_currency,
            sum(c_1.w_i * (c_1.cost_i / c_1.price_i)) AS ratio_g,
                CASE
                    WHEN bool_or(c_1.fx_source_dia = 'nearest_prior'::fx_source) THEN 'nearest_prior'::fx_source
                    WHEN bool_or(c_1.fx_source_dia = 'exact'::fx_source) THEN 'exact'::fx_source
                    ELSE NULL::fx_source
                END AS fx_source_dia,
            bool_or(c_1.sin_fx) AS sin_fx_dia,
            bool_or(c_1.cost_i IS NULL OR c_1.price_i IS NULL OR c_1.price_i <= 0::numeric) AS hueco_ratio
           FROM ( SELECT DISTINCT vivo_dia.ad_group_id,
                    vivo_dia.platform,
                    vivo_dia.metric_date,
                    vivo_dia.metric_currency,
                    vivo_dia.product_id,
                    vivo_dia.w_i,
                    vivo_dia.cost_i,
                    vivo_dia.price_i,
                    vivo_dia.fx_source_dia,
                    vivo_dia.sin_fx
                   FROM vivo_dia) c_1
          WHERE c_1.w_i IS NOT NULL
          GROUP BY c_1.ad_group_id, c_1.platform, c_1.metric_date, c_1.metric_currency
        ), ratio_dia AS (
         SELECT dd.ad_entity_id,
            dd.metric_date,
            rg.ratio_g,
            rg.fx_source_dia,
            rg.sin_fx_dia,
            rg.hueco_ratio
           FROM ratio_dia_grupo rg
             JOIN dias_entidad dd ON dd.ad_group_id = rg.ad_group_id AND dd.platform = rg.platform AND dd.metric_date = rg.metric_date AND dd.metric_currency = rg.metric_currency
             JOIN serie_ok s_1 ON s_1.ad_entity_id = dd.ad_entity_id
             JOIN cobertura_ok ok ON ok.ad_entity_id = dd.ad_entity_id
             JOIN con_mezcla mx_1 ON mx_1.ad_entity_id = dd.ad_entity_id
        ), ratio_ok AS (
         SELECT x.ad_entity_id
           FROM ( SELECT ratio_dia.ad_entity_id,
                    count(*) AS dias,
                    count(*) FILTER (WHERE ratio_dia.sin_fx_dia OR ratio_dia.hueco_ratio OR ratio_dia.ratio_g IS NULL) AS dias_malos
                   FROM ratio_dia
                  GROUP BY ratio_dia.ad_entity_id) x
          WHERE x.dias > 0 AND x.dias_malos = 0
        ), cogs_diario AS (
         SELECT m.ad_entity_id,
            sum(m.revenue_same_sku::numeric * r.ratio_g) AS cogs_sin_halo,
            sum(m.ad_revenue::numeric * r.ratio_g) AS cogs_con_halo,
            bool_or(r.ratio_g > 1::numeric) AS rango_invertido,
                CASE
                    WHEN bool_or(r.fx_source_dia = 'nearest_prior'::fx_source) THEN 'nearest_prior'::fx_source
                    WHEN bool_or(r.fx_source_dia = 'exact'::fx_source) THEN 'exact'::fx_source
                    ELSE NULL::fx_source
                END AS fx_source
           FROM metricas m
             JOIN ratio_dia r ON r.ad_entity_id = m.ad_entity_id AND r.metric_date = m.metric_date
             JOIN ratio_ok ok ON ok.ad_entity_id = m.ad_entity_id
          GROUP BY m.ad_entity_id
        )
 SELECT s.platform,
    s.ad_entity_id,
    s.kind,
    s.metric_currency,
    v.d_from AS metric_date_from,
    v.d_to AS metric_date_to,
    s.ad_revenue_sum,
    s.revenue_same_sku_sum,
    s.cost_sum,
    round(c.cogs_sin_halo, 4) AS cogs_sin_halo,
    round(c.cogs_con_halo, 4) AS cogs_con_halo,
    round(s.revenue_same_sku_sum - s.cost_sum - round(c.cogs_sin_halo, 4), 4) AS contrib_sin_halo,
    round(s.ad_revenue_sum - s.cost_sum - round(c.cogs_con_halo, 4), 4) AS contrib_con_halo,
    c.rango_invertido,
    c.fx_source,
    true AS no_decisoria,
    'contribucion_pre_cargos · no decisoria'::text AS etiqueta,
    'gasto_ads_metricas,cogs_proxy_d1'::text AS cargos_incluidos,
    'fee,refund,withholding,fee_type_ads_ledger'::text AS cargos_excluidos,
        CASE
            WHEN s.platform = 'amazon_mx'::platform THEN (v.d_to::timestamp without time zone AT TIME ZONE 'UTC'::text)
            ELSE now()
        END AS precio_as_of,
    gm.ad_group_id IS NOT NULL AS precio_min_multilisting
   FROM serie_ok s
     JOIN cobertura_ok cob ON cob.ad_entity_id = s.ad_entity_id
     JOIN con_mezcla mx ON mx.ad_entity_id = s.ad_entity_id
     JOIN ratio_ok ro ON ro.ad_entity_id = s.ad_entity_id
     JOIN cogs_diario c ON c.ad_entity_id = s.ad_entity_id
     LEFT JOIN grupo_multilisting gm ON gm.ad_group_id = s.ad_group_id AND gm.platform = s.platform
     CROSS JOIN ventana v
  WHERE c.cogs_sin_halo IS NOT NULL AND c.cogs_con_halo IS NOT NULL;;

COMMENT ON VIEW v_contribucion_entidad IS $com$Contribucion PRE-CARGOS por entidad (keyword|product_target). docs/MARGEN-ENTIDAD.md SELLADO 2026-08-31; enmienda D1.bis sellada por el dueno 2026-09-01 (0008): producto US con varios listings a precios distintos publica con el MENOR (MIN listing_price) y la fila sale marcada — precio_min_multilisting, columna nueva AL FINAL. Antes de 0008 se exigia precio unico por producto y esas entidades salian ausentes (medido en prod: 273 entidades, ~4,908 USD de gasto 90d, por los productos 120/356 con dos ASINs). No hay ponderacion posible: el ledger US no distingue ASIN y llega sin item_price. 0007 rearmo la cadena de CTEs por perf (medido en prod: ~100s por consulta): fx_resolve por dia (era LATERAL por fila), sku_cost as-of por (producto,dia), pesos pre-unidos a vivos y agregacion a grano (grupo,dia,moneda) ANTES de expandir a entidad. Grano: kind IN ('keyword', 'product_target') — mismo allowlist que v_tacos 0005/0006 y app/cobertura.py. Ventana: metric_date IN [D_corte-89, D_corte], D_corte = hoy_UTC-15 via v_metric_mature (sin ese corte la vista no publica filas maduras). Ingreso = ad_revenue / revenue_same_sku (metricas; ledger NO atribuye). Gasto = cost de metricas (fee_type=ads del ledger es OTRA superficie). COGS = C+B: ratio_G(d) = SUM w_i*(cost_i(d)/price_i); w_i = mezcla ledger del catalogo del ad_group; cost_i = sku_cost as-of cada metric_date. D1.mx: price_i MX = promedio ponderado item_price/quantity del ledger (razon adimensional MXN/MXN). US: MIN(listing_price) con price_currency = USD; costo MXN→USD = cost/fx_resolve(date,'USD','MXN') — NUNCA el par invertido. Cobertura 100% del catalogo vivo (ENABLED|PAUSED) o fila AUSENTE. sigma ventas = 0 → ausente. Serie con cost NULL o sin par halo → ausente. Sin FX utilizable → ausente. Par contrib_sin_halo/contrib_con_halo siempre ambos o no hay fila. rango_invertido si ratio_G > 1. no_decisoria=true siempre (D1.bis) hasta sello del lead para Fase 2. 0009: cogs/contrib COMPUTADOS salen con ROUND(...,4) en la frontera (regla 4, escala NUMERIC(14,4)); los CTEs internos siguen exactos — bug prod 2026-09-01: colas de ~40 decimales en el dashboard. 0010 (cross-review 1.5): la marca precio_min_multilisting exige PESO (el MIN del producto multilisting participo del ratio; presencia sin ventas no marca) y contrib se computa del cogs YA redondeado — las columnas publicadas reconcilian exactas al 4o decimal. Cargos fee/refund/withholding NO entran (multi-home).$com$;

CREATE OR REPLACE VIEW v_contribucion_cobertura AS
 WITH ventana AS (
         SELECT (now() AT TIME ZONE 'UTC'::text)::date - 15 - 89 AS d_from,
            (now() AT TIME ZONE 'UTC'::text)::date - 15 AS d_to
        ), candidatos AS (
         SELECT DISTINCT e.id AS ad_entity_id,
            e.platform,
            e.kind,
            e.parent_id AS ad_group_id
           FROM ad_entity e
             JOIN v_metric_mature m ON m.ad_entity_id = e.id
             CROSS JOIN ventana v
          WHERE m.metric_date >= v.d_from AND m.metric_date <= v.d_to
        ), metricas AS (
         SELECT e.id AS ad_entity_id,
            m.cost,
            m.ad_revenue,
            m.revenue_same_sku,
            m.metric_date
           FROM v_metric_mature m
             JOIN ad_entity e ON e.id = m.ad_entity_id
             CROSS JOIN ventana v
          WHERE (e.kind = ANY (ARRAY['keyword'::ad_entity_kind, 'product_target'::ad_entity_kind])) AND m.metric_date >= v.d_from AND m.metric_date <= v.d_to
        ), serie_flags AS (
         SELECT metricas.ad_entity_id,
            count(*) FILTER (WHERE metricas.cost IS NULL) > 0 AS sin_costo,
            count(*) FILTER (WHERE metricas.ad_revenue IS NULL OR metricas.revenue_same_sku IS NULL) > 0 AS sin_par_halo
           FROM metricas
          GROUP BY metricas.ad_entity_id
        ), vivos AS (
         SELECT pa.parent_id AS ad_group_id,
            pa.platform,
            pa.id AS product_ad_id,
            pa.listing_id,
            l.product_id,
            l.listing_price,
            l.price_currency
           FROM ad_entity pa
             JOIN ad_entity_state st ON st.ad_entity_id = pa.id
             LEFT JOIN listing l ON l.id = pa.listing_id
          WHERE pa.kind = 'product_ad'::ad_entity_kind AND (st.status = ANY (ARRAY['ENABLED'::text, 'PAUSED'::text]))
        ), vivos_huecos AS (
         SELECT v.ad_group_id,
            v.platform,
            count(*) AS n_vivos,
            count(*) FILTER (WHERE v.listing_id IS NULL OR v.product_id IS NULL OR v.platform = 'amazon_us'::platform AND (v.listing_price IS NULL OR v.price_currency IS DISTINCT FROM 'USD'::currency)) AS n_sin_catalogo
           FROM vivos v
          GROUP BY v.ad_group_id, v.platform
        ), precio_mx_prod AS (
         SELECT l.product_id
           FROM v_ledger_vigente l
             CROSS JOIN ventana v
          WHERE l.kind = 'sale'::ledger_kind AND l.platform = 'amazon_mx'::platform AND l.product_id IS NOT NULL AND l.item_price IS NOT NULL AND l.event_date >= v.d_from AND l.event_date <= v.d_to
          GROUP BY l.product_id
        ), mx_sin_precio AS (
         SELECT vv.ad_group_id,
            vv.platform
           FROM vivos vv
             JOIN v_ledger_vigente l ON l.product_id = vv.product_id AND l.platform = vv.platform AND l.kind = 'sale'::ledger_kind AND l.event_date >= ((now() AT TIME ZONE 'UTC'::text)::date - 15 - 89) AND l.event_date <= ((now() AT TIME ZONE 'UTC'::text)::date - 15)
          WHERE vv.platform = 'amazon_mx'::platform AND vv.product_id IS NOT NULL AND NOT (EXISTS ( SELECT 1
                   FROM precio_mx_prod p
                  WHERE p.product_id = vv.product_id))
          GROUP BY vv.ad_group_id, vv.platform
        ), sigma AS (
         SELECT vv.ad_group_id,
            vv.platform,
            COALESCE(sum(l.amount::numeric), 0::numeric) AS sigma_ventas
           FROM vivos vv
             LEFT JOIN v_ledger_vigente l ON l.product_id = vv.product_id AND l.platform = vv.platform AND l.kind = 'sale'::ledger_kind AND l.event_date >= ((now() AT TIME ZONE 'UTC'::text)::date - 15 - 89) AND l.event_date <= ((now() AT TIME ZONE 'UTC'::text)::date - 15)
          GROUP BY vv.ad_group_id, vv.platform
        ), fx_dia AS (
         SELECT d.metric_date,
            r.rate
           FROM ( SELECT DISTINCT metricas.metric_date
                   FROM metricas) d
             CROSS JOIN LATERAL fx_resolve(d.metric_date, 'USD'::currency, 'MXN'::currency) r(rate, rate_date, source)
        ), costo_fx_hueco AS (
         SELECT DISTINCT m.ad_entity_id,
            bool_or(c_1.id IS NULL) AS sin_costo_sku,
            bool_or(c_1.id IS NOT NULL AND e.platform = 'amazon_us'::platform AND c_1.cost_currency = 'MXN'::currency AND fxd.rate IS NULL) AS sin_fx
           FROM metricas m
             JOIN ad_entity e ON e.id = m.ad_entity_id
             JOIN ( SELECT DISTINCT vivos.ad_group_id,
                    vivos.platform,
                    vivos.product_id
                   FROM vivos) vv ON vv.ad_group_id = e.parent_id AND vv.platform = e.platform
             LEFT JOIN sku_cost c_1 ON c_1.product_id = vv.product_id AND m.metric_date >= c_1.valid_from AND (c_1.valid_to IS NULL OR m.metric_date < c_1.valid_to)
             LEFT JOIN fx_dia fxd ON fxd.metric_date = m.metric_date
          GROUP BY m.ad_entity_id
        )
 SELECT c.platform,
    c.ad_entity_id,
    c.kind,
        CASE
            WHEN c.kind <> ALL (ARRAY['keyword'::ad_entity_kind, 'product_target'::ad_entity_kind]) THEN 'kind_fuera'::text
            WHEN c.ad_group_id IS NULL THEN 'sin_padre'::text
            WHEN COALESCE(sf.sin_costo, false) OR COALESCE(sf.sin_par_halo, false) THEN 'serie_incompleta'::text
            WHEN vh.ad_group_id IS NULL OR vh.n_vivos = 0 OR vh.n_sin_catalogo > 0 THEN 'catalogo_parcial'::text
            WHEN c.platform = 'amazon_mx'::platform AND mx.ad_group_id IS NOT NULL THEN 'sin_precio'::text
            WHEN COALESCE(sg.sigma_ventas, 0::numeric) = 0::numeric THEN 'sin_mezcla_ledger'::text
            WHEN COALESCE(cf.sin_costo_sku, false) THEN 'catalogo_parcial'::text
            WHEN COALESCE(cf.sin_fx, false) THEN 'sin_fx'::text
            ELSE 'catalogo_parcial'::text
        END AS motivo
   FROM candidatos c
     LEFT JOIN v_contribucion_entidad ok ON ok.ad_entity_id = c.ad_entity_id
     LEFT JOIN serie_flags sf ON sf.ad_entity_id = c.ad_entity_id
     LEFT JOIN vivos_huecos vh ON vh.ad_group_id = c.ad_group_id AND vh.platform = c.platform
     LEFT JOIN mx_sin_precio mx ON mx.ad_group_id = c.ad_group_id AND mx.platform = c.platform
     LEFT JOIN sigma sg ON sg.ad_group_id = c.ad_group_id AND sg.platform = c.platform
     LEFT JOIN costo_fx_hueco cf ON cf.ad_entity_id = c.ad_entity_id
  WHERE ok.ad_entity_id IS NULL;;

COMMENT ON VIEW v_contribucion_cobertura IS $com$Entidades con metricas maduras en la ventana 90d que NO salen en v_contribucion_entidad, con motivo: kind_fuera, sin_padre, serie_incompleta, catalogo_parcial, sin_precio, sin_mezcla_ledger, sin_fx. Distingue "sin actividad" de "excluida por datos" (D7). 0007: fx_resolve por dia y catalogo deduplicado en costo_fx_hueco (BOOL_OR idempotente a duplicados) — mismo resultado. Allowlist de grano: keyword|product_target (misma que v_tacos y app/cobertura.py). Solo lectura; cero escritura.$com$;

DROP VIEW v_contribucion_base;
