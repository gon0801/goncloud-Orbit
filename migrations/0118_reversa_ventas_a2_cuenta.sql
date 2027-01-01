-- 0118 REVERSA (VENTAS 01 A2.1a + A2.1b): en una transaccion toma el candado
-- de config_version, aborta si la fraccion vigente de US ya no es 0.60,
-- devuelve vistas, permisos y comentarios de hoy e inserta la configuracion
-- con US 0.8 y su etiqueta. Con ledger_event sin filas solo devuelve vistas.
-- Formato normal en las vistas de margen.
DO $$
DECLARE
    v_us text;
BEGIN
    IF NOT EXISTS (SELECT 1 FROM ledger_event) THEN
        RETURN;
    END IF;
    PERFORM pg_advisory_xact_lock(hashtext('config_version'));
    SELECT settings ->> 'ads_target_fraccion_margen_amazon_us'
      INTO v_us
      FROM config_version ORDER BY id DESC LIMIT 1;
    IF v_us IS NULL THEN
        RAISE EXCEPTION '0118 reversa: no hay ads_target_fraccion_margen_amazon_us vigente';
    ELSIF v_us::numeric <> 0.60 THEN
        RAISE EXCEPTION '0118 reversa: fraccion vigente de US no es 0.60: %', v_us;
    END IF;
END $$;

CREATE OR REPLACE VIEW v_target_margen_plataforma AS
 WITH ventana AS (
         SELECT CURRENT_DATE - 105 AS desde,
            CURRENT_DATE - 15 AS hasta
        ), ventas AS (
         SELECT l.platform,
            l.event_date,
            l.amount,
            l.amount_currency,
            l.order_id,
                CASE
                    WHEN c.id IS NOT NULL AND c.cost_currency = l.amount_currency THEN c.cost_amount::numeric * l.quantity::numeric
                    ELSE NULL::numeric
                END AS cogs_linea,
            h.cost_amount::numeric * l.quantity::numeric AS cogs_vigente_linea
           FROM ledger_event l
             CROSS JOIN ventana v
             LEFT JOIN sku_cost c ON c.product_id = l.product_id AND l.event_date >= c.valid_from AND (c.valid_to IS NULL OR l.event_date < c.valid_to)
             LEFT JOIN sku_cost h ON h.product_id = l.product_id AND h.cost_currency = l.amount_currency AND h.valid_from <= (now() AT TIME ZONE 'UTC'::text)::date AND (h.valid_to IS NULL OR (now() AT TIME ZONE 'UTC'::text)::date < h.valid_to)
          WHERE l.kind = 'sale'::ledger_kind AND l.event_date >= v.desde AND l.event_date < v.hasta
        ), ordenes_cubiertas AS (
         SELECT DISTINCT ventas.platform,
            ventas.order_id
           FROM ventas
          WHERE ventas.cogs_linea IS NOT NULL AND ventas.order_id IS NOT NULL
        ), ordenes_vigentes AS (
         SELECT DISTINCT ventas.platform,
            ventas.order_id
           FROM ventas
          WHERE ventas.cogs_vigente_linea IS NOT NULL AND ventas.order_id IS NOT NULL
        ), cargos AS (
         SELECT l.platform,
            l.amount,
            l.amount_currency,
            l.kind,
            l.fee_type,
            true AS con_orden
           FROM v_ledger_cargo l
             JOIN ordenes_cubiertas o ON o.platform = l.platform AND o.order_id = l.order_id
          WHERE (l.kind = ANY (ARRAY['fee'::ledger_kind, 'refund'::ledger_kind, 'withholding'::ledger_kind])) AND COALESCE(l.fee_type, ''::text) <> 'ads'::text
        UNION ALL
         SELECT l.platform,
            l.amount,
            l.amount_currency,
            l.kind,
            l.fee_type,
            false
           FROM v_ledger_cargo l
             CROSS JOIN ventana v
          WHERE (l.kind = ANY (ARRAY['fee'::ledger_kind, 'refund'::ledger_kind, 'withholding'::ledger_kind])) AND COALESCE(l.fee_type, ''::text) <> 'ads'::text AND l.order_id IS NULL AND l.event_date >= v.desde AND l.event_date < v.hasta
        ), cargos_vigentes AS (
         SELECT l.platform,
            l.amount,
            l.amount_currency,
            l.kind,
            l.fee_type,
            true AS con_orden
           FROM v_ledger_cargo l
             JOIN ordenes_vigentes o ON o.platform = l.platform AND o.order_id = l.order_id
          WHERE (l.kind = ANY (ARRAY['fee'::ledger_kind, 'refund'::ledger_kind, 'withholding'::ledger_kind])) AND COALESCE(l.fee_type, ''::text) <> 'ads'::text
        UNION ALL
         SELECT l.platform,
            l.amount,
            l.amount_currency,
            l.kind,
            l.fee_type,
            false
           FROM v_ledger_cargo l
             CROSS JOIN ventana v
          WHERE (l.kind = ANY (ARRAY['fee'::ledger_kind, 'refund'::ledger_kind, 'withholding'::ledger_kind])) AND COALESCE(l.fee_type, ''::text) <> 'ads'::text AND l.order_id IS NULL AND l.event_date >= v.desde AND l.event_date < v.hasta
        ), cargos_ag_vigentes AS (
         SELECT cargos_vigentes.platform,
            sum(cargos_vigentes.amount::numeric) FILTER (WHERE cargos_vigentes.con_orden) AS monto_con_orden,
            count(DISTINCT cargos_vigentes.amount_currency) AS n_monedas_cargos,
            max(cargos_vigentes.amount_currency::text) AS moneda_cargos,
            count(*) FILTER (WHERE cargos_vigentes.fee_type IS NULL) AS fees_sin_tipo
           FROM cargos_vigentes
          GROUP BY cargos_vigentes.platform
        ), cargos_ag AS (
         SELECT cargos.platform,
            sum(cargos.amount::numeric) FILTER (WHERE cargos.con_orden) AS monto_con_orden,
            sum(cargos.amount::numeric) FILTER (WHERE NOT cargos.con_orden) AS monto_sin_orden,
            count(DISTINCT cargos.amount_currency) AS n_monedas_cargos,
            max(cargos.amount_currency::text) AS moneda_cargos,
            count(*) FILTER (WHERE cargos.fee_type IS NULL) AS fees_sin_tipo
           FROM cargos
          GROUP BY cargos.platform
        ), ag AS (
         SELECT v.platform,
            sum(v.amount::numeric) AS venta_total,
            sum(v.amount::numeric) FILTER (WHERE v.cogs_linea IS NOT NULL) AS venta_cubierta,
            sum(v.cogs_linea) AS cogs_conocido,
            sum(v.amount::numeric) FILTER (WHERE v.cogs_vigente_linea IS NOT NULL) AS venta_cubierta_vigente,
            sum(v.cogs_vigente_linea) AS cogs_vigente,
            count(DISTINCT v.event_date) AS dias_con_venta,
            count(DISTINCT v.amount_currency) AS n_monedas,
            max(v.amount_currency) AS moneda_unica
           FROM ventas v
          GROUP BY v.platform
        ), fresco AS (
         SELECT p.platform,
            i.ledger_fresco_at
           FROM ( SELECT DISTINCT ledger_event.platform
                   FROM ledger_event) p
             CROSS JOIN ( SELECT max(ingest_run.started_at) AS ledger_fresco_at
                   FROM ingest_run
                  WHERE ingest_run.source = 'accounting_ledger_events'::text AND ingest_run.ok) i
        )
 SELECT a.platform,
    ( SELECT ventana.desde
           FROM ventana) AS ventana_desde,
    ( SELECT ventana.hasta
           FROM ventana) AS ventana_hasta,
    a.venta_total,
    a.venta_cubierta,
    COALESCE(cg.monto_con_orden, 0::numeric) AS cargos_con_orden,
    COALESCE(cg.monto_sin_orden, 0::numeric) AS cargos_sin_orden,
    COALESCE(a.cogs_conocido, 0::numeric) AS cogs,
        CASE
            WHEN a.venta_total > 0::numeric THEN a.venta_cubierta / a.venta_total
            ELSE NULL::numeric
        END AS cobertura,
    a.dias_con_venta,
    COALESCE(cg.fees_sin_tipo, 0::bigint) AS fees_sin_tipo,
        CASE
            WHEN a.n_monedas <> 1 THEN NULL::numeric
            WHEN COALESCE(cg.n_monedas_cargos, 0::bigint) > 1 THEN NULL::numeric
            WHEN cg.moneda_cargos IS NOT NULL AND cg.moneda_cargos <> a.moneda_unica::text THEN NULL::numeric
            WHEN COALESCE(cg.fees_sin_tipo, 0::bigint) > 0 THEN NULL::numeric
            WHEN a.venta_cubierta IS NULL OR a.venta_cubierta <= 0::numeric THEN NULL::numeric
            WHEN (a.venta_cubierta / NULLIF(a.venta_total, 0::numeric)) < 0.95 THEN NULL::numeric
            WHEN a.dias_con_venta < 60 THEN NULL::numeric
            ELSE 100.0 * (a.venta_cubierta + COALESCE(cg.monto_con_orden, 0::numeric) + COALESCE(cg.monto_sin_orden, 0::numeric) * (a.venta_cubierta / NULLIF(a.venta_total, 0::numeric)) - COALESCE(a.cogs_conocido, 0::numeric)) / a.venta_cubierta
        END AS margen_neto_pct,
    fr.ledger_fresco_at,
        CASE
            WHEN a.n_monedas = 1 THEN a.moneda_unica
            ELSE NULL::currency
        END AS moneda,
    COALESCE(a.cogs_vigente, 0::numeric) AS cogs_vigente,
        CASE
            WHEN a.venta_total > 0::numeric THEN a.venta_cubierta_vigente / a.venta_total
            ELSE NULL::numeric
        END AS cobertura_vigente,
        CASE
            WHEN a.n_monedas <> 1 THEN NULL::numeric
            WHEN COALESCE(cgv.n_monedas_cargos, 0::bigint) > 1 THEN NULL::numeric
            WHEN cgv.moneda_cargos IS NOT NULL AND cgv.moneda_cargos <> a.moneda_unica::text THEN NULL::numeric
            WHEN COALESCE(cgv.fees_sin_tipo, 0::bigint) > 0 THEN NULL::numeric
            WHEN a.venta_cubierta_vigente IS NULL OR a.venta_cubierta_vigente <= 0::numeric THEN NULL::numeric
            WHEN (a.venta_cubierta_vigente / NULLIF(a.venta_total, 0::numeric)) < 0.95 THEN NULL::numeric
            WHEN a.dias_con_venta < 60 THEN NULL::numeric
            ELSE 100.0 * (a.venta_cubierta_vigente + COALESCE(cgv.monto_con_orden, 0::numeric) + COALESCE(cg.monto_sin_orden, 0::numeric) * (a.venta_cubierta_vigente / NULLIF(a.venta_total, 0::numeric)) - COALESCE(a.cogs_vigente, 0::numeric)) / a.venta_cubierta_vigente
        END AS margen_vigente_pct
   FROM ag a
     JOIN fresco fr USING (platform)
     LEFT JOIN cargos_ag cg USING (platform)
     LEFT JOIN cargos_ag_vigentes cgv USING (platform);;

CREATE OR REPLACE VIEW v_margen_producto AS
 WITH ventana AS (
         SELECT '2026-02-20'::date AS desde,
            (now() AT TIME ZONE 'UTC'::text)::date - 15 AS hasta
        ), ventas AS (
         SELECT l.platform,
            l.product_id,
            l.event_date,
            l.order_id,
            l.amount,
            l.amount_currency,
                CASE
                    WHEN c.id IS NOT NULL AND c.cost_currency = l.amount_currency THEN c.cost_amount::numeric * l.quantity::numeric
                    ELSE NULL::numeric
                END AS cogs_linea,
            h.cost_amount::numeric * l.quantity::numeric AS cogs_vigente_linea
           FROM ledger_event l
             CROSS JOIN ventana v
             LEFT JOIN sku_cost c ON c.product_id = l.product_id AND l.event_date >= c.valid_from AND (c.valid_to IS NULL OR l.event_date < c.valid_to)
             LEFT JOIN sku_cost h ON h.product_id = l.product_id AND h.cost_currency = l.amount_currency AND h.valid_from <= (now() AT TIME ZONE 'UTC'::text)::date AND (h.valid_to IS NULL OR (now() AT TIME ZONE 'UTC'::text)::date < h.valid_to)
          WHERE l.kind = 'sale'::ledger_kind AND l.product_id IS NOT NULL AND l.event_date >= v.desde AND l.event_date < v.hasta
        ), orden_cubierta AS (
         SELECT ventas.platform,
            ventas.order_id,
            sum(ventas.amount::numeric) AS venta_orden,
            count(DISTINCT ventas.amount_currency) AS n_monedas
           FROM ventas
          WHERE ventas.order_id IS NOT NULL AND ventas.cogs_linea IS NOT NULL
          GROUP BY ventas.platform, ventas.order_id
        ), orden_cubierta_vigente AS (
         SELECT ventas.platform,
            ventas.order_id,
            sum(ventas.amount::numeric) AS venta_orden,
            count(DISTINCT ventas.amount_currency) AS n_monedas
           FROM ventas
          WHERE ventas.order_id IS NOT NULL AND ventas.cogs_vigente_linea IS NOT NULL
          GROUP BY ventas.platform, ventas.order_id
        ), cargos_orden AS (
         SELECT l.platform,
            l.order_id,
            sum(l.amount::numeric) AS monto,
            count(DISTINCT l.amount_currency) AS n_monedas,
            max(l.amount_currency::text) AS moneda,
            count(*) FILTER (WHERE l.fee_type IS NULL) AS fees_sin_tipo
           FROM v_ledger_cargo l
             JOIN orden_cubierta o ON o.platform = l.platform AND o.order_id = l.order_id
          WHERE (l.kind = ANY (ARRAY['fee'::ledger_kind, 'refund'::ledger_kind, 'withholding'::ledger_kind])) AND COALESCE(l.fee_type, ''::text) <> 'ads'::text
          GROUP BY l.platform, l.order_id
        ), cargos_orden_vigente AS (
         SELECT l.platform,
            l.order_id,
            sum(l.amount::numeric) AS monto,
            count(DISTINCT l.amount_currency) AS n_monedas,
            max(l.amount_currency::text) AS moneda,
            count(*) FILTER (WHERE l.fee_type IS NULL) AS fees_sin_tipo
           FROM v_ledger_cargo l
             JOIN orden_cubierta_vigente o ON o.platform = l.platform AND o.order_id = l.order_id
          WHERE (l.kind = ANY (ARRAY['fee'::ledger_kind, 'refund'::ledger_kind, 'withholding'::ledger_kind])) AND COALESCE(l.fee_type, ''::text) <> 'ads'::text
          GROUP BY l.platform, l.order_id
        ), cargos_producto AS (
         SELECT v.platform,
            v.product_id,
            sum(co.monto * v.amount::numeric / o.venta_orden) AS cargos_con_orden,
            sum(co.fees_sin_tipo) AS fees_sin_tipo,
            GREATEST(max(co.n_monedas), count(DISTINCT co.moneda)) AS n_monedas_cargos,
            max(o.n_monedas) AS n_monedas_orden,
            max(co.moneda) AS moneda_cargos
           FROM ventas v
             JOIN orden_cubierta o ON o.platform = v.platform AND o.order_id = v.order_id
             JOIN cargos_orden co ON co.platform = v.platform AND co.order_id = v.order_id
          WHERE v.cogs_linea IS NOT NULL
          GROUP BY v.platform, v.product_id
        ), cargos_producto_vigente AS (
         SELECT v.platform,
            v.product_id,
            sum(cov.monto * v.amount::numeric / ov.venta_orden) AS cargos_con_orden,
            sum(cov.fees_sin_tipo) AS fees_sin_tipo,
            GREATEST(max(cov.n_monedas), count(DISTINCT cov.moneda)) AS n_monedas_cargos,
            max(ov.n_monedas) AS n_monedas_orden,
            max(cov.moneda) AS moneda_cargos
           FROM ventas v
             JOIN orden_cubierta_vigente ov ON ov.platform = v.platform AND ov.order_id = v.order_id
             JOIN cargos_orden_vigente cov ON cov.platform = v.platform AND cov.order_id = v.order_id
          WHERE v.cogs_vigente_linea IS NOT NULL
          GROUP BY v.platform, v.product_id
        ), plataforma AS (
         SELECT l.platform,
            sum(l.amount::numeric) AS monto_sin_orden,
            count(*) FILTER (WHERE l.fee_type IS NULL) AS fees_sin_tipo,
            count(DISTINCT l.amount_currency) AS n_monedas,
            max(l.amount_currency::text) AS moneda
           FROM v_ledger_cargo l
             CROSS JOIN ventana v
          WHERE (l.kind = ANY (ARRAY['fee'::ledger_kind, 'refund'::ledger_kind, 'withholding'::ledger_kind])) AND COALESCE(l.fee_type, ''::text) <> 'ads'::text AND l.order_id IS NULL AND l.event_date >= v.desde AND l.event_date < v.hasta
          GROUP BY l.platform
        ), venta_plataforma AS (
         SELECT ventas.platform,
            sum(ventas.amount::numeric) AS venta_total,
            count(DISTINCT ventas.amount_currency) AS n_monedas
           FROM ventas
          GROUP BY ventas.platform
        ), ag AS (
         SELECT ventas.platform,
            ventas.product_id,
            sum(ventas.amount::numeric) AS venta_total,
            sum(ventas.amount::numeric) FILTER (WHERE ventas.cogs_linea IS NOT NULL) AS venta_cubierta,
            sum(ventas.cogs_linea) AS cogs_conocido,
            sum(ventas.amount::numeric) FILTER (WHERE ventas.cogs_vigente_linea IS NOT NULL) AS venta_cubierta_vigente,
            sum(ventas.cogs_vigente_linea) AS cogs_vigente,
            count(DISTINCT ventas.event_date) AS dias_con_venta,
            count(DISTINCT ventas.amount_currency) AS n_monedas,
            max(ventas.amount_currency) AS moneda_unica
           FROM ventas
          GROUP BY ventas.platform, ventas.product_id
        ), fresco AS (
         SELECT max(ingest_run.started_at) AS ledger_fresco_at
           FROM ingest_run
          WHERE ingest_run.source = 'accounting_ledger_events'::text AND ingest_run.ok
        )
 SELECT a.platform,
    a.product_id,
    ( SELECT ventana.desde
           FROM ventana) AS ventana_desde,
    ( SELECT ventana.hasta
           FROM ventana) AS ventana_hasta,
    a.venta_total,
    a.venta_cubierta,
    COALESCE(cp.cargos_con_orden, 0::numeric) AS cargos_con_orden,
    COALESCE(p.monto_sin_orden, 0::numeric) * COALESCE(a.venta_cubierta, 0::numeric) / NULLIF(vp.venta_total, 0::numeric) AS cargos_sin_orden,
    COALESCE(a.cogs_conocido, 0::numeric) AS cogs,
        CASE
            WHEN a.venta_total > 0::numeric THEN COALESCE(a.venta_cubierta, 0::numeric) / a.venta_total
            ELSE NULL::numeric
        END AS cobertura,
    a.dias_con_venta,
    COALESCE(cp.fees_sin_tipo, 0::numeric) + COALESCE(p.fees_sin_tipo, 0::bigint)::numeric AS fees_sin_tipo,
        CASE
            WHEN a.n_monedas <> 1 THEN NULL::numeric
            WHEN COALESCE(cp.n_monedas_cargos, 0::bigint) > 1 OR COALESCE(p.n_monedas, 0::bigint) > 1 THEN NULL::numeric
            WHEN cp.moneda_cargos IS NOT NULL AND cp.moneda_cargos <> a.moneda_unica::text THEN NULL::numeric
            WHEN p.moneda IS NOT NULL AND p.moneda <> a.moneda_unica::text THEN NULL::numeric
            WHEN (COALESCE(cp.fees_sin_tipo, 0::numeric) + COALESCE(p.fees_sin_tipo, 0::bigint)::numeric) > 0::numeric THEN NULL::numeric
            WHEN a.venta_cubierta IS NULL OR a.venta_cubierta <= 0::numeric THEN NULL::numeric
            WHEN (a.venta_cubierta / NULLIF(a.venta_total, 0::numeric)) < 0.95 THEN NULL::numeric
            WHEN a.dias_con_venta < 30 THEN NULL::numeric
            WHEN COALESCE(cp.n_monedas_orden, 0::bigint) > 1 THEN NULL::numeric
            WHEN vp.n_monedas > 1 THEN NULL::numeric
            ELSE 100.0 * (a.venta_cubierta + COALESCE(cp.cargos_con_orden, 0::numeric) + COALESCE(p.monto_sin_orden, 0::numeric) * a.venta_cubierta / NULLIF(vp.venta_total, 0::numeric) - COALESCE(a.cogs_conocido, 0::numeric)) / a.venta_cubierta
        END AS margen_neto_pct,
    fr.ledger_fresco_at,
        CASE
            WHEN a.n_monedas = 1 THEN a.moneda_unica
            ELSE NULL::currency
        END AS moneda,
    COALESCE(a.cogs_vigente, 0::numeric) AS cogs_vigente,
        CASE
            WHEN a.venta_total > 0::numeric THEN COALESCE(a.venta_cubierta_vigente, 0::numeric) / a.venta_total
            ELSE NULL::numeric
        END AS cobertura_vigente,
        CASE
            WHEN a.n_monedas <> 1 THEN NULL::numeric
            WHEN COALESCE(cpv.n_monedas_cargos, 0::bigint) > 1 OR COALESCE(p.n_monedas, 0::bigint) > 1 THEN NULL::numeric
            WHEN cpv.moneda_cargos IS NOT NULL AND cpv.moneda_cargos <> a.moneda_unica::text THEN NULL::numeric
            WHEN p.moneda IS NOT NULL AND p.moneda <> a.moneda_unica::text THEN NULL::numeric
            WHEN (COALESCE(cpv.fees_sin_tipo, 0::numeric) + COALESCE(p.fees_sin_tipo, 0::bigint)::numeric) > 0::numeric THEN NULL::numeric
            WHEN a.venta_cubierta_vigente IS NULL OR a.venta_cubierta_vigente <= 0::numeric THEN NULL::numeric
            WHEN (a.venta_cubierta_vigente / NULLIF(a.venta_total, 0::numeric)) < 0.95 THEN NULL::numeric
            WHEN a.dias_con_venta < 30 THEN NULL::numeric
            WHEN COALESCE(cpv.n_monedas_orden, 0::bigint) > 1 THEN NULL::numeric
            WHEN vp.n_monedas > 1 THEN NULL::numeric
            ELSE 100.0 * (a.venta_cubierta_vigente + COALESCE(cpv.cargos_con_orden, 0::numeric) + COALESCE(p.monto_sin_orden, 0::numeric) * a.venta_cubierta_vigente / NULLIF(vp.venta_total, 0::numeric) - COALESCE(a.cogs_vigente, 0::numeric)) / a.venta_cubierta_vigente
        END AS margen_vigente_pct
   FROM ag a
     JOIN venta_plataforma vp ON vp.platform = a.platform
     CROSS JOIN fresco fr
     LEFT JOIN cargos_producto cp ON cp.platform = a.platform AND cp.product_id = a.product_id
     LEFT JOIN cargos_producto_vigente cpv ON cpv.platform = a.platform AND cpv.product_id = a.product_id
     LEFT JOIN plataforma p ON p.platform = a.platform;;

CREATE OR REPLACE VIEW v_margen_familia AS
 WITH ventana AS (
         SELECT '2026-02-20'::date AS desde,
            (now() AT TIME ZONE 'UTC'::text)::date - 15 AS hasta
        ), ventas AS (
         SELECT l.platform,
            l.product_id,
            l.event_date,
            l.order_id,
            l.amount,
            l.amount_currency,
                CASE
                    WHEN c.id IS NOT NULL AND c.cost_currency = l.amount_currency THEN c.cost_amount::numeric * l.quantity::numeric
                    ELSE NULL::numeric
                END AS cogs_linea,
            h.cost_amount::numeric * l.quantity::numeric AS cogs_vigente_linea
           FROM ledger_event l
             CROSS JOIN ventana v
             LEFT JOIN sku_cost c ON c.product_id = l.product_id AND l.event_date >= c.valid_from AND (c.valid_to IS NULL OR l.event_date < c.valid_to)
             LEFT JOIN sku_cost h ON h.product_id = l.product_id AND h.cost_currency = l.amount_currency AND h.valid_from <= (now() AT TIME ZONE 'UTC'::text)::date AND (h.valid_to IS NULL OR (now() AT TIME ZONE 'UTC'::text)::date < h.valid_to)
          WHERE l.kind = 'sale'::ledger_kind AND l.product_id IS NOT NULL AND l.event_date >= v.desde AND l.event_date < v.hasta
        ), orden_cubierta AS (
         SELECT ventas.platform,
            ventas.order_id,
            sum(ventas.amount::numeric) AS venta_orden,
            count(DISTINCT ventas.amount_currency) AS n_monedas
           FROM ventas
          WHERE ventas.order_id IS NOT NULL AND ventas.cogs_linea IS NOT NULL
          GROUP BY ventas.platform, ventas.order_id
        ), orden_cubierta_vigente AS (
         SELECT ventas.platform,
            ventas.order_id,
            sum(ventas.amount::numeric) AS venta_orden,
            count(DISTINCT ventas.amount_currency) AS n_monedas
           FROM ventas
          WHERE ventas.order_id IS NOT NULL AND ventas.cogs_vigente_linea IS NOT NULL
          GROUP BY ventas.platform, ventas.order_id
        ), cargos_orden AS (
         SELECT l.platform,
            l.order_id,
            sum(l.amount::numeric) AS monto,
            count(DISTINCT l.amount_currency) AS n_monedas,
            max(l.amount_currency::text) AS moneda,
            count(*) FILTER (WHERE l.fee_type IS NULL) AS fees_sin_tipo
           FROM v_ledger_cargo l
             JOIN orden_cubierta o ON o.platform = l.platform AND o.order_id = l.order_id
          WHERE (l.kind = ANY (ARRAY['fee'::ledger_kind, 'refund'::ledger_kind, 'withholding'::ledger_kind])) AND COALESCE(l.fee_type, ''::text) <> 'ads'::text
          GROUP BY l.platform, l.order_id
        ), cargos_orden_vigente AS (
         SELECT l.platform,
            l.order_id,
            sum(l.amount::numeric) AS monto,
            count(DISTINCT l.amount_currency) AS n_monedas,
            max(l.amount_currency::text) AS moneda,
            count(*) FILTER (WHERE l.fee_type IS NULL) AS fees_sin_tipo
           FROM v_ledger_cargo l
             JOIN orden_cubierta_vigente o ON o.platform = l.platform AND o.order_id = l.order_id
          WHERE (l.kind = ANY (ARRAY['fee'::ledger_kind, 'refund'::ledger_kind, 'withholding'::ledger_kind])) AND COALESCE(l.fee_type, ''::text) <> 'ads'::text
          GROUP BY l.platform, l.order_id
        ), prod AS (
         SELECT v.platform,
            v.product_id,
            sum(v.amount::numeric) AS venta_total,
            sum(v.amount::numeric) FILTER (WHERE v.cogs_linea IS NOT NULL) AS venta_cubierta,
            sum(v.cogs_linea) AS cogs,
            sum(v.amount::numeric) FILTER (WHERE v.cogs_vigente_linea IS NOT NULL) AS venta_cubierta_vigente,
            sum(v.cogs_vigente_linea) AS cogs_vigente,
            COALESCE(sum(co.monto * v.amount::numeric / o.venta_orden) FILTER (WHERE v.cogs_linea IS NOT NULL), 0::numeric) AS cargos_con_orden,
            COALESCE(sum(cov.monto * v.amount::numeric / ov.venta_orden) FILTER (WHERE v.cogs_vigente_linea IS NOT NULL), 0::numeric) AS cargos_con_orden_vigente,
            COALESCE(sum(cov.fees_sin_tipo) FILTER (WHERE v.cogs_vigente_linea IS NOT NULL), 0::numeric) AS fees_sin_tipo_vigente,
            max(ov.n_monedas) AS n_monedas_orden_vigente,
            COALESCE(sum(co.fees_sin_tipo), 0::numeric) AS fees_sin_tipo,
            count(DISTINCT v.amount_currency) AS n_monedas_ventas,
            max(v.amount_currency) AS moneda_ventas,
            GREATEST(max(co.n_monedas), count(DISTINCT co.moneda)) AS n_monedas_cargos,
            max(co.moneda) AS moneda_cargos,
            max(o.n_monedas) AS n_monedas_orden,
                CASE
                    WHEN count(DISTINCT v.amount_currency) <> 1 THEN NULL::currency
                    WHEN GREATEST(max(co.n_monedas), count(DISTINCT co.moneda)) > 1 THEN NULL::currency
                    WHEN max(co.moneda) IS NOT NULL AND max(co.moneda) <> max(v.amount_currency)::text THEN NULL::currency
                    ELSE max(v.amount_currency)
                END AS moneda,
                CASE
                    WHEN count(DISTINCT v.amount_currency) <> 1 THEN NULL::currency
                    WHEN GREATEST(max(cov.n_monedas), count(DISTINCT cov.moneda)) > 1 THEN NULL::currency
                    WHEN max(cov.moneda) IS NOT NULL AND max(cov.moneda) <> max(v.amount_currency)::text THEN NULL::currency
                    ELSE max(v.amount_currency)
                END AS moneda_vigente
           FROM ventas v
             LEFT JOIN orden_cubierta o ON o.platform = v.platform AND o.order_id = v.order_id
             LEFT JOIN cargos_orden co ON co.platform = v.platform AND co.order_id = v.order_id
             LEFT JOIN orden_cubierta_vigente ov ON ov.platform = v.platform AND ov.order_id = v.order_id
             LEFT JOIN cargos_orden_vigente cov ON cov.platform = v.platform AND cov.order_id = v.order_id
          GROUP BY v.platform, v.product_id
        ), dias_prod AS (
         SELECT ventas.platform,
            ventas.product_id,
            ventas.event_date
           FROM ventas
          GROUP BY ventas.platform, ventas.product_id, ventas.event_date
        ), ramas AS (
         SELECT pf.familia_id,
            p_1.platform,
            p_1.product_id,
            p_1.venta_total,
            p_1.venta_cubierta,
            p_1.cogs,
            p_1.venta_cubierta_vigente,
            p_1.cogs_vigente,
            p_1.cargos_con_orden,
            p_1.cargos_con_orden_vigente,
            p_1.fees_sin_tipo_vigente,
            p_1.n_monedas_orden_vigente,
            p_1.fees_sin_tipo,
            p_1.n_monedas_ventas,
            p_1.moneda_ventas,
            p_1.n_monedas_cargos,
            p_1.moneda_cargos,
            p_1.n_monedas_orden,
            p_1.moneda,
            p_1.moneda_vigente
           FROM prod p_1
             JOIN producto_familia pf ON pf.platform = p_1.platform AND pf.product_id = p_1.product_id
        UNION ALL
         SELECT f_1.padre_id AS familia_id,
            p_1.platform,
            p_1.product_id,
            p_1.venta_total,
            p_1.venta_cubierta,
            p_1.cogs,
            p_1.venta_cubierta_vigente,
            p_1.cogs_vigente,
            p_1.cargos_con_orden,
            p_1.cargos_con_orden_vigente,
            p_1.fees_sin_tipo_vigente,
            p_1.n_monedas_orden_vigente,
            p_1.fees_sin_tipo,
            p_1.n_monedas_ventas,
            p_1.moneda_ventas,
            p_1.n_monedas_cargos,
            p_1.moneda_cargos,
            p_1.n_monedas_orden,
            p_1.moneda,
            p_1.moneda_vigente
           FROM prod p_1
             JOIN producto_familia pf ON pf.platform = p_1.platform AND pf.product_id = p_1.product_id
             JOIN familia f_1 ON f_1.id = pf.familia_id
          WHERE f_1.padre_id IS NOT NULL
        ), ag AS (
         SELECT r.familia_id,
            max(r.platform) AS platform,
            sum(r.venta_total) AS venta_total,
            sum(r.venta_cubierta) AS venta_cubierta,
            sum(r.cogs) AS cogs,
            sum(r.venta_cubierta_vigente) AS venta_cubierta_vigente,
            sum(r.cogs_vigente) AS cogs_vigente,
            sum(r.cargos_con_orden) AS cargos_con_orden,
            sum(r.cargos_con_orden_vigente) AS cargos_con_orden_vigente,
            sum(r.fees_sin_tipo) AS fees_sin_tipo,
            sum(r.fees_sin_tipo_vigente) AS fees_sin_tipo_vigente,
            count(DISTINCT r.moneda) AS n_monedas,
            count(*) FILTER (WHERE r.moneda IS NULL) AS sin_moneda,
            count(DISTINCT r.moneda_vigente) AS n_monedas_vigente,
            count(*) FILTER (WHERE r.moneda_vigente IS NULL) AS sin_moneda_vigente,
            max(r.moneda) AS moneda_max,
            max(r.n_monedas_orden) AS n_monedas_orden,
            max(r.n_monedas_orden_vigente) AS n_monedas_orden_vigente
           FROM ramas r
          GROUP BY r.familia_id
        ), dias_fam AS (
         SELECT x.familia_id,
            count(DISTINCT ROW(d_1.platform, d_1.event_date)) AS dias_con_venta
           FROM dias_prod d_1
             JOIN ( SELECT producto_familia.platform,
                    producto_familia.product_id,
                    producto_familia.familia_id
                   FROM producto_familia
                UNION ALL
                 SELECT pf.platform,
                    pf.product_id,
                    f_1.padre_id
                   FROM producto_familia pf
                     JOIN familia f_1 ON f_1.id = pf.familia_id
                  WHERE f_1.padre_id IS NOT NULL) x ON x.platform = d_1.platform AND x.product_id = d_1.product_id
          GROUP BY x.familia_id
        ), plataforma AS (
         SELECT l.platform,
            sum(l.amount::numeric) AS monto_sin_orden,
            count(*) FILTER (WHERE l.fee_type IS NULL) AS fees_sin_tipo,
            count(DISTINCT l.amount_currency) AS n_monedas,
            max(l.amount_currency::text) AS moneda
           FROM v_ledger_cargo l
             CROSS JOIN ventana v
          WHERE (l.kind = ANY (ARRAY['fee'::ledger_kind, 'refund'::ledger_kind, 'withholding'::ledger_kind])) AND COALESCE(l.fee_type, ''::text) <> 'ads'::text AND l.order_id IS NULL AND l.event_date >= v.desde AND l.event_date < v.hasta
          GROUP BY l.platform
        ), venta_plataforma AS (
         SELECT ventas.platform,
            sum(ventas.amount::numeric) AS venta_total,
            count(DISTINCT ventas.amount_currency) AS n_monedas
           FROM ventas
          GROUP BY ventas.platform
        ), fresco AS (
         SELECT max(ingest_run.started_at) AS ledger_fresco_at
           FROM ingest_run
          WHERE ingest_run.source = 'accounting_ledger_events'::text AND ingest_run.ok
        )
 SELECT a.platform,
    a.familia_id,
    f.padre_id,
    ( SELECT ventana.desde
           FROM ventana) AS ventana_desde,
    ( SELECT ventana.hasta
           FROM ventana) AS ventana_hasta,
    a.venta_total,
    a.venta_cubierta,
    a.cargos_con_orden,
    COALESCE(p.monto_sin_orden, 0::numeric) * COALESCE(a.venta_cubierta, 0::numeric) / NULLIF(vp.venta_total, 0::numeric) AS cargos_sin_orden,
    COALESCE(a.cogs, 0::numeric) AS cogs,
        CASE
            WHEN a.venta_total > 0::numeric THEN COALESCE(a.venta_cubierta, 0::numeric) / a.venta_total
            ELSE NULL::numeric
        END AS cobertura,
    d.dias_con_venta,
    a.fees_sin_tipo + COALESCE(p.fees_sin_tipo, 0::bigint)::numeric AS fees_sin_tipo,
        CASE
            WHEN a.n_monedas <> 1 OR a.sin_moneda > 0 THEN NULL::numeric
            WHEN (a.fees_sin_tipo + COALESCE(p.fees_sin_tipo, 0::bigint)::numeric) > 0::numeric THEN NULL::numeric
            WHEN a.venta_cubierta IS NULL OR a.venta_cubierta <= 0::numeric THEN NULL::numeric
            WHEN (a.venta_cubierta / NULLIF(a.venta_total, 0::numeric)) < 0.95 THEN NULL::numeric
            WHEN d.dias_con_venta < 30 THEN NULL::numeric
            WHEN a.n_monedas_orden > 1 THEN NULL::numeric
            WHEN COALESCE(p.n_monedas, 0::bigint) > 1 THEN NULL::numeric
            WHEN p.moneda IS NOT NULL AND p.moneda <> a.moneda_max::text THEN NULL::numeric
            WHEN vp.n_monedas > 1 THEN NULL::numeric
            ELSE 100.0 * (a.venta_cubierta + a.cargos_con_orden + COALESCE(p.monto_sin_orden, 0::numeric) * a.venta_cubierta / NULLIF(vp.venta_total, 0::numeric) - COALESCE(a.cogs, 0::numeric)) / a.venta_cubierta
        END AS margen_neto_pct,
    fr.ledger_fresco_at,
        CASE
            WHEN a.n_monedas = 1 AND a.sin_moneda = 0 THEN a.moneda_max
            ELSE NULL::currency
        END AS moneda,
    COALESCE(a.cogs_vigente, 0::numeric) AS cogs_vigente,
        CASE
            WHEN a.venta_total > 0::numeric THEN COALESCE(a.venta_cubierta_vigente, 0::numeric) / a.venta_total
            ELSE NULL::numeric
        END AS cobertura_vigente,
        CASE
            WHEN a.n_monedas_vigente <> 1 OR a.sin_moneda_vigente > 0 THEN NULL::numeric
            WHEN (a.fees_sin_tipo_vigente + COALESCE(p.fees_sin_tipo, 0::bigint)::numeric) > 0::numeric THEN NULL::numeric
            WHEN a.venta_cubierta_vigente IS NULL OR a.venta_cubierta_vigente <= 0::numeric THEN NULL::numeric
            WHEN (a.venta_cubierta_vigente / NULLIF(a.venta_total, 0::numeric)) < 0.95 THEN NULL::numeric
            WHEN d.dias_con_venta < 30 THEN NULL::numeric
            WHEN a.n_monedas_orden_vigente > 1 THEN NULL::numeric
            WHEN COALESCE(p.n_monedas, 0::bigint) > 1 THEN NULL::numeric
            WHEN p.moneda IS NOT NULL AND p.moneda <> a.moneda_max::text THEN NULL::numeric
            WHEN vp.n_monedas > 1 THEN NULL::numeric
            ELSE 100.0 * (a.venta_cubierta_vigente + a.cargos_con_orden_vigente + COALESCE(p.monto_sin_orden, 0::numeric) * a.venta_cubierta_vigente / NULLIF(vp.venta_total, 0::numeric) - COALESCE(a.cogs_vigente, 0::numeric)) / a.venta_cubierta_vigente
        END AS margen_vigente_pct
   FROM ag a
     JOIN dias_fam d ON d.familia_id = a.familia_id
     JOIN familia f ON f.id = a.familia_id
     JOIN venta_plataforma vp ON vp.platform = a.platform
     CROSS JOIN fresco fr
     LEFT JOIN plataforma p ON p.platform = a.platform;;

-- v_economia_producto de hoy (texto de 0086, que conserva su arbol exacto).
CREATE OR REPLACE VIEW v_economia_producto AS
WITH ventana AS (
    SELECT DATE '2026-02-20' AS desde, (now() AT TIME ZONE 'UTC')::date - 15 AS hasta
),
ventas AS (
    SELECT l.platform, l.product_id, l.event_date, l.order_id,
           l.amount, l.amount_currency,
           CASE WHEN c.id IS NOT NULL AND c.cost_currency = l.amount_currency
                THEN c.cost_amount * l.quantity END AS cogs_linea
      FROM ledger_event l
      CROSS JOIN ventana v
      LEFT JOIN sku_cost c
        ON c.product_id = l.product_id
       AND l.event_date >= c.valid_from
       AND (c.valid_to IS NULL OR l.event_date < c.valid_to)
     WHERE l.kind = 'sale' AND l.product_id IS NOT NULL
       AND l.event_date >= v.desde AND l.event_date < v.hasta
),
orden_cubierta AS (
    SELECT platform, order_id, SUM(amount) AS venta_orden,
           COUNT(DISTINCT amount_currency) AS n_monedas
      FROM ventas
     WHERE order_id IS NOT NULL AND cogs_linea IS NOT NULL
     GROUP BY platform, order_id
),
cargos_orden AS (
    SELECT l.platform, l.order_id,
           SUM(l.amount) AS monto,
           COUNT(DISTINCT l.amount_currency) AS n_monedas,
           MAX(l.amount_currency::text) AS moneda,
           COUNT(*) FILTER (WHERE l.fee_type IS NULL) AS fees_sin_tipo
      FROM v_ledger_cargo l
      JOIN orden_cubierta o ON o.platform = l.platform AND o.order_id = l.order_id
     WHERE l.kind IN ('fee', 'refund', 'withholding')
       AND COALESCE(l.fee_type, '') <> 'ads'
     GROUP BY l.platform, l.order_id
),
cargos_producto AS (
    SELECT v.platform, v.product_id,
           SUM(co.monto * v.amount / o.venta_orden) AS cargos_con_orden,
           SUM(co.fees_sin_tipo) AS fees_sin_tipo,
           GREATEST(MAX(co.n_monedas), COUNT(DISTINCT co.moneda)) AS n_monedas_cargos,
           MAX(o.n_monedas) AS n_monedas_orden,
           MAX(co.moneda) AS moneda_cargos
      FROM ventas v
      JOIN orden_cubierta o ON o.platform = v.platform AND o.order_id = v.order_id
      JOIN cargos_orden co ON co.platform = v.platform AND co.order_id = v.order_id
     WHERE v.cogs_linea IS NOT NULL
     GROUP BY v.platform, v.product_id
),
plataforma AS (
    SELECT l.platform,
           SUM(l.amount) AS monto_sin_orden,
           COUNT(*) FILTER (WHERE l.fee_type IS NULL) AS fees_sin_tipo,
           COUNT(DISTINCT l.amount_currency) AS n_monedas,
           MAX(l.amount_currency::text) AS moneda
      FROM v_ledger_cargo l
      CROSS JOIN ventana v
     WHERE l.kind IN ('fee', 'refund', 'withholding')
       AND COALESCE(l.fee_type, '') <> 'ads'
       AND l.order_id IS NULL
       AND l.event_date >= v.desde AND l.event_date < v.hasta
     GROUP BY l.platform
),
venta_plataforma AS (
    SELECT platform, SUM(amount) AS venta_total,
           COUNT(DISTINCT amount_currency) AS n_monedas
      FROM ventas GROUP BY platform
),
ag AS (
    SELECT platform, product_id,
           SUM(amount) AS venta_total,
           SUM(amount) FILTER (WHERE cogs_linea IS NOT NULL) AS venta_cubierta,
           SUM(cogs_linea) AS cogs_conocido,
           COUNT(DISTINCT event_date) AS dias_con_venta,
           COUNT(DISTINCT amount_currency) AS n_monedas,
           MAX(amount_currency) AS moneda_unica
      FROM ventas
     GROUP BY platform, product_id
),
muestra AS (
    SELECT a.platform, a.product_id,
           (a.n_monedas = 1
            AND COALESCE(cp.n_monedas_cargos, 0) <= 1
            AND COALESCE(p.n_monedas, 0) <= 1
            AND (cp.moneda_cargos IS NULL OR cp.moneda_cargos = a.moneda_unica::text)
            AND (p.moneda IS NULL OR p.moneda = a.moneda_unica::text)
            AND COALESCE(cp.fees_sin_tipo, 0) + COALESCE(p.fees_sin_tipo, 0) = 0
            AND COALESCE(a.venta_cubierta, 0) > 0
            AND a.venta_cubierta / NULLIF(a.venta_total, 0) >= 0.95
            AND COALESCE(cp.n_monedas_orden, 0) <= 1
            AND vp.n_monedas <= 1) AS integridad_ok,
           100.0 * (a.venta_cubierta
                + COALESCE(cp.cargos_con_orden, 0)
                + COALESCE(p.monto_sin_orden, 0) * a.venta_cubierta / NULLIF(vp.venta_total, 0)
                - COALESCE(a.cogs_conocido, 0)) / a.venta_cubierta AS margen_muestra_pct
      FROM ag a
      JOIN venta_plataforma vp ON vp.platform = a.platform
      LEFT JOIN cargos_producto cp ON cp.platform = a.platform AND cp.product_id = a.product_id
      LEFT JOIN plataforma p ON p.platform = a.platform
)
SELECT m.platform,
       m.product_id,
       m.ventana_desde,
       m.ventana_hasta,
       m.venta_total,
       m.venta_cubierta,
       m.cargos_con_orden,
       m.cargos_sin_orden,
       m.cogs,
       m.cobertura,
       m.dias_con_venta,
       m.fees_sin_tipo,
       m.margen_neto_pct,
       m.ledger_fresco_at,
       m.moneda,
       mu.integridad_ok,
       mu.integridad_ok AND m.dias_con_venta BETWEEN 1 AND 29 AS muestra_limitada,
       CASE WHEN mu.integridad_ok AND m.dias_con_venta BETWEEN 1 AND 29
            THEN m.venta_total END AS muestra_venta,
       CASE WHEN mu.integridad_ok AND m.dias_con_venta BETWEEN 1 AND 29
            THEN mu.margen_muestra_pct END AS muestra_margen_neto_pct
  FROM v_margen_producto m
  LEFT JOIN muestra mu ON mu.platform = m.platform AND mu.product_id = m.product_id;

CREATE OR REPLACE VIEW v_ledger_cargo AS
 SELECT id,
    platform,
    kind,
    event_date,
    observed_at,
    order_id,
    product_id,
    quantity,
    amount,
    amount_currency,
    item_price,
    item_tax,
    shipping_price,
    shipping_tax,
    fee_type,
    source_event_id,
    ingest_run_id
   FROM ledger_event l
  WHERE (kind = ANY (ARRAY['fee'::ledger_kind, 'refund'::ledger_kind, 'withholding'::ledger_kind])) AND NOT es_reversa AND NOT (split_part(COALESCE(source_event_id, ''::text), '|'::text, 2) = 'fee_estimate'::text AND (EXISTS ( SELECT 1
           FROM ledger_event r
          WHERE r.platform = l.platform AND r.order_id = l.order_id AND r.kind = l.kind AND NOT r.fee_type IS DISTINCT FROM l.fee_type AND NOT r.es_reversa AND split_part(COALESCE(r.source_event_id, ''::text), '|'::text, 2) <> 'fee_estimate'::text)));;

-- Reversa del bloque DO: v_ledger_vigente -> ledger_event.
DO $$
DECLARE
    v_vista text;
    v_def text;
    v_nueva text;
BEGIN
    FOREACH v_vista IN ARRAY ARRAY['v_contribucion_cobertura',
                                   'v_contribucion_entidad',
                                   'v_precio_venta_unidad', 'v_tacos']
    LOOP
        v_def := pg_get_viewdef(format('public.%I', v_vista)::regclass);
        v_nueva := regexp_replace(v_def, '\mv_ledger_vigente\M', 'ledger_event', 'g');
        IF v_nueva = v_def THEN
            RAISE EXCEPTION '0118 reversa: % no menciona v_ledger_vigente', v_vista;
        END IF;
        EXECUTE format('CREATE OR REPLACE VIEW public.%I AS %s', v_vista, v_nueva);
    END LOOP;
END $$;

DROP VIEW v_margen_producto_cuenta;

DROP VIEW v_margen_fresco_plataforma;

DROP VIEW v_margen_linea;

DROP FUNCTION margen_sobre_base_pct(numeric, numeric, numeric);

CREATE VIEW v_margen_plataforma AS
 WITH ventas AS (
         SELECT l.platform,
            l.amount_currency,
                CASE
                    WHEN c.id IS NULL THEN NULL::numeric
                    WHEN c.cost_currency = l.amount_currency THEN c.cost_amount::numeric * l.quantity::numeric
                    ELSE c.cost_amount::numeric * l.quantity::numeric * fx.rate
                END AS cogs
           FROM ledger_event l
             LEFT JOIN sku_cost c ON c.product_id = l.product_id AND l.event_date >= c.valid_from AND (c.valid_to IS NULL OR l.event_date < c.valid_to)
             LEFT JOIN LATERAL ( SELECT r.rate
                   FROM fx_resolve(l.event_date, c.cost_currency, l.amount_currency) r(rate, rate_date, source)) fx ON c.id IS NOT NULL AND c.cost_currency <> l.amount_currency
          WHERE l.kind = 'sale'::ledger_kind
        ), cogs AS (
         SELECT ventas.platform,
            ventas.amount_currency,
            count(*) AS ventas_totales,
            count(ventas.cogs) AS ventas_con_costo,
            sum(ventas.cogs) AS cogs_conocido
           FROM ventas
          GROUP BY ventas.platform, ventas.amount_currency
        ), venta AS (
         SELECT ledger_event.platform,
            ledger_event.amount_currency,
            sum(ledger_event.amount::numeric) AS venta
           FROM ledger_event
          WHERE ledger_event.kind = 'sale'::ledger_kind
          GROUP BY ledger_event.platform, ledger_event.amount_currency
        ), por_orden AS (
         SELECT ledger_event.platform,
            ledger_event.amount_currency,
            sum(ledger_event.amount::numeric) FILTER (WHERE ledger_event.kind = ANY (ARRAY['fee'::ledger_kind, 'refund'::ledger_kind, 'withholding'::ledger_kind])) AS cargos_con_orden
           FROM ledger_event
          WHERE ledger_event.order_id IS NOT NULL
          GROUP BY ledger_event.platform, ledger_event.amount_currency
        ), sin_orden AS (
         SELECT ledger_event.platform,
            ledger_event.amount_currency,
            sum(ledger_event.amount::numeric) AS cargos_sin_orden
           FROM ledger_event
          WHERE ledger_event.order_id IS NULL AND (ledger_event.kind = ANY (ARRAY['fee'::ledger_kind, 'refund'::ledger_kind, 'withholding'::ledger_kind]))
          GROUP BY ledger_event.platform, ledger_event.amount_currency
        )
 SELECT COALESCE(v.platform, o.platform, s.platform, g.platform) AS platform,
    COALESCE(v.amount_currency, o.amount_currency, s.amount_currency, g.amount_currency) AS amount_currency,
    v.venta,
    o.cargos_con_orden,
    COALESCE(s.cargos_sin_orden, 0::numeric) AS cargos_sin_orden,
    g.cogs_conocido,
    round(100.0 * g.ventas_con_costo::numeric / NULLIF(g.ventas_totales, 0)::numeric, 2) AS cobertura_cogs_pct,
        CASE
            WHEN g.ventas_totales > 0 AND g.ventas_con_costo = g.ventas_totales THEN COALESCE(v.venta, 0::numeric) + COALESCE(o.cargos_con_orden, 0::numeric) + COALESCE(s.cargos_sin_orden, 0::numeric) - COALESCE(g.cogs_conocido, 0::numeric)
            ELSE NULL::numeric
        END AS margen_contribucion
   FROM venta v
     FULL JOIN por_orden o ON o.platform = v.platform AND o.amount_currency = v.amount_currency
     FULL JOIN sin_orden s ON s.platform = COALESCE(v.platform, o.platform) AND s.amount_currency = COALESCE(v.amount_currency, o.amount_currency)
     FULL JOIN cogs g ON g.platform = COALESCE(v.platform, o.platform, s.platform) AND g.amount_currency = COALESCE(v.amount_currency, o.amount_currency, s.amount_currency);;

COMMENT ON VIEW v_margen_plataforma IS
  'Agrupa por (platform, amount_currency): la primera versión de esta vista '
  'agrupaba solo por plataforma y SUMaba MXN con USD — el bug de 18.66x '
  'reimplementado. '
  'venta es la VENTA TOTAL: todas las ventas, con o sin order_id, sin '
  'supuesto de atribución — la separación atribuible/no atribuible se aplica '
  'a los cargos (cargos_con_orden/cargos_sin_orden), no a la venta. '
  'INCLUYE COGS (costo vigente a event_date * quantity): sin costo no es '
  'margen de contribución, es facturación menos cargos. Pero el COGS solo '
  'entra con COBERTURA visible: cobertura_cogs_pct dice qué fracción de las '
  'ventas tiene costo conocido, y margen_contribucion es NULL salvo cobertura '
  '100% — el error histórico es el 49% del COGS de MeLi en CERO disfrazado de '
  'dato (pasó tres auditorías como "limpio"): aquí el hueco no se disfraza de '
  'margen bueno, se declara. '
  'SIN dimensión temporal A PROPÓSITO: es historia completa; el análisis por '
  'período filtra event_date en la query contra ledger_event, no contra esta '
  'vista. '
  'Expone cargos_sin_orden siempre: el ISR (que llega sin order_id) nunca se '
  'descarta en silencio. '
  'OJO: cargos_sin_orden = 0 puede significar "no llegó" (el ISR no se '
  'ingirió), no "no hubo" — sin fuente externa la ausencia es indistinguible '
  'del cero. Lo atrapa external_reconciliation contra los settlement reports, '
  'no esta vista.';

GRANT SELECT ON v_margen_plataforma TO app_read, app_ingest, app_decide, app_admin;

INSERT INTO config_version (label, settings)
SELECT 'VENTAS 01 A2 reversa: cuenta vieja y ads_target_fraccion_margen_amazon_us 0.60 -> 0.8',
       settings || '{"ads_target_fraccion_margen_amazon_us": "0.8"}'::jsonb
  FROM config_version
 WHERE EXISTS (SELECT 1 FROM ledger_event)
 ORDER BY id DESC LIMIT 1;
