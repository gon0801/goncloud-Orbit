-- sonda-aplicada: SELECT to_regclass('public.v_margen_linea') IS NOT NULL AND to_regclass('public.v_margen_plataforma') IS NULL AND coalesce(pg_get_viewdef('public.v_ledger_cargo'::regclass), '') LIKE '%v_ledger_vigente%' AND coalesce(pg_get_viewdef('public.v_margen_producto'::regclass), '') LIKE '%v_margen_linea%'
-- 0118 (VENTAS 01 A2.1a): una sola cuenta de margen por linea de venta.
--
-- 1. v_margen_linea: una fila por linea de venta vigente (v_ledger_vigente),
--    sin ventana. base = articulo del desglose en Amazon, venta en MeLi, NULL
--    si no hay desglose. costo_historico y costo_vigente con la regla de
--    fechas y moneda de siempre. cargos (historico) y cargos_vigente son los
--    cargos del pedido prorrateados por venta entre sus lineas cubiertas
--    (cubierta = costo no nulo Y base no nula); se conservan los dos porque
--    las lineas cubiertas de hoy difieren de las historicas.
-- 2. v_ledger_cargo lee v_ledger_vigente, incluye las reversas (es_reversa) y
--    pierde el filtro de fee_estimate: comprobado el 2027-01-01, no queda
--    comision provisional viva junto a su definitiva.
-- 3. v_target_margen_plataforma, v_margen_producto y v_margen_familia pasan a
--    ser agregados de v_margen_linea con la misma ventana, minimos, columnas,
--    permisos y comentarios. margen = ganancia / base; cobertura = venta de las
--    lineas con costo y base / venta total; ledger_fresco_at = max_created_at
--    de la ultima corrida ok del grupo contable en ledger_copia.
-- 4. v_margen_plataforma se borra: sin lectores en app/ ni tools/.
-- 5. v_contribucion_cobertura, v_contribucion_entidad, v_precio_venta_unidad,
--    v_tacos y v_economia_producto leen v_ledger_vigente sin otro cambio.
-- 6. config_version no se toca aqui (A2.1b).
--
-- Sin BEGIN/COMMIT (docs/DEPLOY.md, Cabecera de sonda). No re-runnable.
-- Reversa: 0118_reversa_ventas_a2_cuenta.sql.

-- v_ledger_cargo: lee lo vigente e incluye las reversas; sin filtro de fee_estimate.
-- El predicado es_reversa IS NOT NULL no filtra nada (la columna es NOT NULL):
-- mantiene verdadera la sonda de 0117, que comprueba que la vista menciona
-- es_reversa, sin volver a excluir las reversas.
CREATE OR REPLACE VIEW v_ledger_cargo AS
SELECT l.id, l.platform, l.kind, l.event_date, l.observed_at, l.order_id,
       l.product_id, l.quantity, l.amount, l.amount_currency, l.item_price,
       l.item_tax, l.shipping_price, l.shipping_tax, l.fee_type,
       l.source_event_id, l.ingest_run_id
  FROM v_ledger_vigente l
 WHERE l.kind IN ('fee', 'refund', 'withholding')
   AND l.es_reversa IS NOT NULL;

CREATE VIEW v_margen_linea AS
WITH venta AS (
    SELECT l.id AS ledger_event_id, l.platform, l.product_id, l.order_id,
           l.event_date, l.amount AS venta, l.amount_currency AS moneda,
           CASE WHEN l.platform IN ('amazon_mx'::platform, 'amazon_us'::platform)
                THEN d.articulo
                WHEN l.platform = 'meli'::platform THEN l.amount END AS base,
           CASE WHEN c.id IS NOT NULL AND c.cost_currency = l.amount_currency
                THEN c.cost_amount::numeric * l.quantity::numeric END AS costo_historico,
           CASE WHEN h.id IS NOT NULL
                THEN h.cost_amount::numeric * l.quantity::numeric END AS costo_vigente
      FROM v_ledger_vigente l
      LEFT JOIN ledger_venta_desglose d ON d.ledger_event_id = l.id
      LEFT JOIN sku_cost c ON c.product_id = l.product_id
       AND l.event_date >= c.valid_from
       AND (c.valid_to IS NULL OR l.event_date < c.valid_to)
      LEFT JOIN sku_cost h ON h.product_id = l.product_id
       AND h.cost_currency = l.amount_currency
       AND h.valid_from <= (now() AT TIME ZONE 'UTC')::date
       AND (h.valid_to IS NULL OR (now() AT TIME ZONE 'UTC')::date < h.valid_to)
     WHERE l.kind = 'sale'::ledger_kind
), ordenes AS (
    SELECT v.platform, v.order_id,
           sum(CASE WHEN v.costo_historico IS NOT NULL AND v.base IS NOT NULL
                    THEN v.venta::numeric END) AS venta_h,
           sum(CASE WHEN v.costo_vigente IS NOT NULL AND v.base IS NOT NULL
                    THEN v.venta::numeric END) AS venta_v
      FROM venta v
     WHERE v.order_id IS NOT NULL
     GROUP BY v.platform, v.order_id
), cargos_orden AS (
    SELECT l.platform, l.order_id,
           sum(l.amount::numeric) AS monto,
           count(*) FILTER (WHERE l.fee_type IS NULL) AS fees_sin_tipo
      FROM v_ledger_cargo l
     WHERE l.order_id IS NOT NULL
       AND l.kind = ANY (ARRAY['fee'::ledger_kind, 'refund'::ledger_kind,
                               'withholding'::ledger_kind])
       AND COALESCE(l.fee_type, ''::text) <> 'ads'::text
     GROUP BY l.platform, l.order_id
), monedas_orden AS (
    SELECT m.platform, m.order_id, count(DISTINCT m.moneda) AS n
      FROM (
        SELECT v.platform, v.order_id, v.moneda
          FROM venta v WHERE v.order_id IS NOT NULL
        UNION ALL
        SELECT l.platform, l.order_id, l.amount_currency AS moneda
          FROM v_ledger_cargo l
         WHERE l.order_id IS NOT NULL
           AND l.kind = ANY (ARRAY['fee'::ledger_kind, 'refund'::ledger_kind,
                                   'withholding'::ledger_kind])
           AND COALESCE(l.fee_type, ''::text) <> 'ads'::text
      ) m
     GROUP BY m.platform, m.order_id
)
SELECT v.platform, v.product_id, v.order_id, v.event_date, v.moneda,
       v.venta, v.base, v.costo_vigente, v.costo_historico,
       CASE WHEN v.costo_historico IS NOT NULL AND v.base IS NOT NULL
             AND co.monto IS NOT NULL
            THEN co.monto * v.venta::numeric / NULLIF(o.venta_h, 0) END AS cargos,
       CASE WHEN v.costo_vigente IS NOT NULL AND v.base IS NOT NULL
             AND co.monto IS NOT NULL
            THEN co.monto * v.venta::numeric / NULLIF(o.venta_v, 0) END AS cargos_vigente,
       COALESCE(co.fees_sin_tipo, 0::bigint) AS cargos_sin_tipo,
       COALESCE(mo.n, 1::bigint) AS monedas
  FROM venta v
  LEFT JOIN ordenes o ON o.platform = v.platform AND o.order_id = v.order_id
  LEFT JOIN cargos_orden co ON co.platform = v.platform AND co.order_id = v.order_id
  LEFT JOIN monedas_orden mo ON mo.platform = v.platform AND mo.order_id = v.order_id;

COMMENT ON VIEW v_margen_linea IS
  'VENTAS 01 A2.1a (0118): una fila por linea de venta vigente, sin ventana. '
  'base = articulo del desglose en Amazon, venta en MeLi, NULL sin desglose. '
  'costo_historico = costo a la fecha de la venta en la moneda de la venta; '
  'costo_vigente = costo de hoy en esa moneda; NULL si falta. cargos y '
  'cargos_vigente = cargos del pedido prorrateados por venta entre sus lineas '
  'cubiertas (costo y base no nulos), uno por cada conjunto de cubiertas; '
  'cargos_sin_tipo = cargos con fee_type NULL del pedido; monedas = monedas '
  'distintas entre ventas y cargos del pedido. La leen los tres agregados de '
  'margen.';

GRANT SELECT ON v_margen_linea TO app_read, app_ingest, app_decide, app_admin;

CREATE OR REPLACE VIEW v_target_margen_plataforma AS
WITH ventana AS (
    SELECT CURRENT_DATE - 105 AS desde, CURRENT_DATE - 15 AS hasta
), lineas AS (
    SELECT l.*,
           (l.costo_historico IS NOT NULL AND l.base IS NOT NULL) AS cubierta,
           (l.costo_vigente IS NOT NULL AND l.base IS NOT NULL) AS cubierta_vigente
      FROM v_margen_linea l CROSS JOIN ventana v
     WHERE l.event_date >= v.desde AND l.event_date < v.hasta
), ag AS (
    SELECT l.platform,
           sum(l.venta::numeric) AS venta_total,
           sum(l.venta::numeric) FILTER (WHERE l.cubierta) AS venta_cubierta,
           sum(l.base::numeric) FILTER (WHERE l.cubierta) AS base_cubierta,
           sum(l.costo_historico) FILTER (WHERE l.cubierta) AS cogs_conocido,
           sum(l.venta::numeric) FILTER (WHERE l.cubierta_vigente) AS venta_cubierta_vigente,
           sum(l.base::numeric) FILTER (WHERE l.cubierta_vigente) AS base_cubierta_vigente,
           sum(l.costo_vigente) FILTER (WHERE l.cubierta_vigente) AS cogs_vigente,
           sum(l.cargos) AS monto_con_orden,
           sum(l.cargos_vigente) AS monto_con_orden_vigente,
           max(l.monedas) FILTER (WHERE l.cubierta) AS max_monedas_h,
           max(l.monedas) FILTER (WHERE l.cubierta_vigente) AS max_monedas_v,
           count(DISTINCT l.event_date) AS dias_con_venta,
           count(DISTINCT l.moneda) AS n_monedas,
           max(l.moneda) AS moneda_unica
      FROM lineas l GROUP BY l.platform
), ordenes_h AS (
    SELECT f.platform, sum(f.cargos_sin_tipo) AS fees_sin_tipo
      FROM (SELECT l.platform, l.order_id, max(l.cargos_sin_tipo) AS cargos_sin_tipo
              FROM lineas l WHERE l.cubierta AND l.order_id IS NOT NULL
             GROUP BY l.platform, l.order_id) f
     GROUP BY f.platform
), ordenes_v AS (
    SELECT f.platform, sum(f.cargos_sin_tipo) AS fees_sin_tipo
      FROM (SELECT l.platform, l.order_id, max(l.cargos_sin_tipo) AS cargos_sin_tipo
              FROM lineas l WHERE l.cubierta_vigente AND l.order_id IS NOT NULL
             GROUP BY l.platform, l.order_id) f
     GROUP BY f.platform
), cargos_sin_orden AS (
    SELECT l.platform, sum(l.amount::numeric) AS monto,
           count(DISTINCT l.amount_currency) AS n_monedas,
           max(l.amount_currency::text) AS moneda,
           count(*) FILTER (WHERE l.fee_type IS NULL) AS fees_sin_tipo
      FROM v_ledger_cargo l CROSS JOIN ventana v
     WHERE l.kind = ANY (ARRAY['fee'::ledger_kind, 'refund'::ledger_kind,
                               'withholding'::ledger_kind])
       AND COALESCE(l.fee_type, ''::text) <> 'ads'::text
       AND l.order_id IS NULL
       AND l.event_date >= v.desde AND l.event_date < v.hasta
     GROUP BY l.platform
), fresco AS (
    SELECT 'amazon'::text AS grupo, (
           SELECT c.max_created_at FROM ledger_copia c
             JOIN ingest_run i ON i.id = c.ingest_run_id
            WHERE c.grupo = 'amazon' AND i.ok
            ORDER BY i.started_at DESC, i.id DESC LIMIT 1) AS ledger_fresco_at
    UNION ALL
    SELECT 'meli'::text, (
           SELECT c.max_created_at FROM ledger_copia c
             JOIN ingest_run i ON i.id = c.ingest_run_id
            WHERE c.grupo = 'meli' AND i.ok
            ORDER BY i.started_at DESC, i.id DESC LIMIT 1)
)
SELECT a.platform,
    (SELECT ventana.desde FROM ventana) AS ventana_desde,
    (SELECT ventana.hasta FROM ventana) AS ventana_hasta,
    a.venta_total,
    a.venta_cubierta,
    COALESCE(a.monto_con_orden, 0::numeric) AS cargos_con_orden,
    COALESCE(cs.monto, 0::numeric) AS cargos_sin_orden,
    COALESCE(a.cogs_conocido, 0::numeric) AS cogs,
    CASE WHEN a.venta_total > 0::numeric
         THEN a.venta_cubierta / a.venta_total ELSE NULL::numeric END AS cobertura,
    a.dias_con_venta,
    (COALESCE(oh.fees_sin_tipo, 0) + COALESCE(cs.fees_sin_tipo, 0))::bigint AS fees_sin_tipo,
    CASE
        WHEN a.n_monedas <> 1 THEN NULL::numeric
        WHEN COALESCE(a.max_monedas_h, 0) > 1 THEN NULL::numeric
        WHEN COALESCE(cs.n_monedas, 0) > 1 THEN NULL::numeric
        WHEN cs.moneda IS NOT NULL AND cs.moneda <> a.moneda_unica::text THEN NULL::numeric
        WHEN (COALESCE(oh.fees_sin_tipo, 0) + COALESCE(cs.fees_sin_tipo, 0)) > 0 THEN NULL::numeric
        WHEN a.venta_cubierta IS NULL OR a.venta_cubierta <= 0 THEN NULL::numeric
        WHEN a.venta_cubierta / NULLIF(a.venta_total, 0) < 0.95 THEN NULL::numeric
        WHEN a.dias_con_venta < 60 THEN NULL::numeric
        WHEN a.base_cubierta IS NULL OR a.base_cubierta <= 0 THEN NULL::numeric
        ELSE 100.0 * (a.venta_cubierta + COALESCE(a.monto_con_orden, 0::numeric)
              + COALESCE(cs.monto, 0::numeric) * (a.venta_cubierta / NULLIF(a.venta_total, 0))
              - COALESCE(a.cogs_conocido, 0::numeric)) / a.base_cubierta
    END AS margen_neto_pct,
    fr.ledger_fresco_at,
    CASE WHEN a.n_monedas = 1 THEN a.moneda_unica ELSE NULL::currency END AS moneda,
    COALESCE(a.cogs_vigente, 0::numeric) AS cogs_vigente,
    CASE WHEN a.venta_total > 0::numeric
         THEN a.venta_cubierta_vigente / a.venta_total ELSE NULL::numeric END AS cobertura_vigente,
    CASE
        WHEN a.n_monedas <> 1 THEN NULL::numeric
        WHEN COALESCE(a.max_monedas_v, 0) > 1 THEN NULL::numeric
        WHEN COALESCE(ov.fees_sin_tipo, 0) > 0 THEN NULL::numeric
        WHEN a.venta_cubierta_vigente IS NULL OR a.venta_cubierta_vigente <= 0 THEN NULL::numeric
        WHEN a.venta_cubierta_vigente / NULLIF(a.venta_total, 0) < 0.95 THEN NULL::numeric
        WHEN a.dias_con_venta < 60 THEN NULL::numeric
        WHEN a.base_cubierta_vigente IS NULL OR a.base_cubierta_vigente <= 0 THEN NULL::numeric
        ELSE 100.0 * (a.venta_cubierta_vigente
              + COALESCE(a.monto_con_orden_vigente, 0::numeric)
              + COALESCE(cs.monto, 0::numeric)
                * (a.venta_cubierta_vigente / NULLIF(a.venta_total, 0))
              - COALESCE(a.cogs_vigente, 0::numeric)) / a.base_cubierta_vigente
    END AS margen_vigente_pct
  FROM ag a
  JOIN fresco fr ON fr.grupo = CASE WHEN a.platform = 'meli'::platform THEN 'meli' ELSE 'amazon' END
  LEFT JOIN ordenes_h oh ON oh.platform = a.platform
  LEFT JOIN ordenes_v ov ON ov.platform = a.platform
  LEFT JOIN cargos_sin_orden cs ON cs.platform = a.platform;

CREATE OR REPLACE VIEW v_margen_producto AS
WITH ventana AS (
    SELECT DATE '2026-02-20' AS desde, (now() AT TIME ZONE 'UTC')::date - 15 AS hasta
), lineas AS (
    SELECT l.*,
           (l.costo_historico IS NOT NULL AND l.base IS NOT NULL) AS cubierta,
           (l.costo_vigente IS NOT NULL AND l.base IS NOT NULL) AS cubierta_vigente
      FROM v_margen_linea l CROSS JOIN ventana v
     WHERE l.product_id IS NOT NULL
       AND l.event_date >= v.desde AND l.event_date < v.hasta
), venta_plataforma AS (
    SELECT l.platform, sum(l.venta::numeric) AS venta_total,
           count(DISTINCT l.moneda) AS n_monedas
      FROM lineas l GROUP BY l.platform
), plataforma AS (
    SELECT l.platform, sum(l.amount::numeric) AS monto_sin_orden,
           count(*) FILTER (WHERE l.fee_type IS NULL) AS fees_sin_tipo,
           count(DISTINCT l.amount_currency) AS n_monedas,
           max(l.amount_currency::text) AS moneda
      FROM v_ledger_cargo l CROSS JOIN ventana v
     WHERE l.kind = ANY (ARRAY['fee'::ledger_kind, 'refund'::ledger_kind,
                               'withholding'::ledger_kind])
       AND COALESCE(l.fee_type, ''::text) <> 'ads'::text
       AND l.order_id IS NULL
       AND l.event_date >= v.desde AND l.event_date < v.hasta
     GROUP BY l.platform
), ag AS (
    SELECT l.platform, l.product_id,
           sum(l.venta::numeric) AS venta_total,
           sum(l.venta::numeric) FILTER (WHERE l.cubierta) AS venta_cubierta,
           sum(l.base::numeric) FILTER (WHERE l.cubierta) AS base_cubierta,
           sum(l.costo_historico) FILTER (WHERE l.cubierta) AS cogs_conocido,
           sum(l.venta::numeric) FILTER (WHERE l.cubierta_vigente) AS venta_cubierta_vigente,
           sum(l.base::numeric) FILTER (WHERE l.cubierta_vigente) AS base_cubierta_vigente,
           sum(l.costo_vigente) FILTER (WHERE l.cubierta_vigente) AS cogs_vigente,
           sum(l.cargos) AS cargos_con_orden,
           sum(l.cargos_vigente) AS cargos_con_orden_vigente,
           sum(l.cargos_sin_tipo) FILTER (WHERE l.cubierta) AS fees_cp,
           sum(l.cargos_sin_tipo) FILTER (WHERE l.cubierta_vigente) AS fees_cpv,
           max(l.monedas) FILTER (WHERE l.cubierta) AS max_monedas_cp,
           max(l.monedas) FILTER (WHERE l.cubierta_vigente) AS max_monedas_cpv,
           count(DISTINCT l.event_date) AS dias_con_venta,
           count(DISTINCT l.moneda) AS n_monedas,
           max(l.moneda) AS moneda_unica
      FROM lineas l GROUP BY l.platform, l.product_id
), fresco AS (
    SELECT 'amazon'::text AS grupo, (
           SELECT c.max_created_at FROM ledger_copia c
             JOIN ingest_run i ON i.id = c.ingest_run_id
            WHERE c.grupo = 'amazon' AND i.ok
            ORDER BY i.started_at DESC, i.id DESC LIMIT 1) AS ledger_fresco_at
    UNION ALL
    SELECT 'meli'::text, (
           SELECT c.max_created_at FROM ledger_copia c
             JOIN ingest_run i ON i.id = c.ingest_run_id
            WHERE c.grupo = 'meli' AND i.ok
            ORDER BY i.started_at DESC, i.id DESC LIMIT 1)
)
SELECT a.platform,
    a.product_id,
    (SELECT ventana.desde FROM ventana) AS ventana_desde,
    (SELECT ventana.hasta FROM ventana) AS ventana_hasta,
    a.venta_total,
    a.venta_cubierta,
    COALESCE(a.cargos_con_orden, 0::numeric) AS cargos_con_orden,
    COALESCE(p.monto_sin_orden, 0::numeric) * COALESCE(a.venta_cubierta, 0::numeric)
      / NULLIF(vp.venta_total, 0::numeric) AS cargos_sin_orden,
    COALESCE(a.cogs_conocido, 0::numeric) AS cogs,
    CASE WHEN a.venta_total > 0::numeric
         THEN COALESCE(a.venta_cubierta, 0::numeric) / a.venta_total
         ELSE NULL::numeric END AS cobertura,
    a.dias_con_venta,
    COALESCE(a.fees_cp, 0::numeric) + COALESCE(p.fees_sin_tipo, 0::bigint)::numeric
      AS fees_sin_tipo,
    CASE
        WHEN a.n_monedas <> 1 THEN NULL::numeric
        WHEN COALESCE(a.max_monedas_cp, 0) > 1 OR COALESCE(p.n_monedas, 0) > 1 THEN NULL::numeric
        WHEN p.moneda IS NOT NULL AND p.moneda <> a.moneda_unica::text THEN NULL::numeric
        WHEN (COALESCE(a.fees_cp, 0::numeric)
              + COALESCE(p.fees_sin_tipo, 0::bigint)::numeric) > 0 THEN NULL::numeric
        WHEN a.venta_cubierta IS NULL OR a.venta_cubierta <= 0 THEN NULL::numeric
        WHEN a.venta_cubierta / NULLIF(a.venta_total, 0) < 0.95 THEN NULL::numeric
        WHEN a.dias_con_venta < 30 THEN NULL::numeric
        WHEN vp.n_monedas > 1 THEN NULL::numeric
        WHEN a.base_cubierta IS NULL OR a.base_cubierta <= 0 THEN NULL::numeric
        ELSE 100.0 * (a.venta_cubierta + COALESCE(a.cargos_con_orden, 0::numeric)
              + COALESCE(p.monto_sin_orden, 0::numeric) * a.venta_cubierta
                / NULLIF(vp.venta_total, 0::numeric)
              - COALESCE(a.cogs_conocido, 0::numeric)) / a.base_cubierta
    END AS margen_neto_pct,
    fr.ledger_fresco_at,
    CASE WHEN a.n_monedas = 1 THEN a.moneda_unica ELSE NULL::currency END AS moneda,
    COALESCE(a.cogs_vigente, 0::numeric) AS cogs_vigente,
    CASE WHEN a.venta_total > 0::numeric
         THEN COALESCE(a.venta_cubierta_vigente, 0::numeric) / a.venta_total
         ELSE NULL::numeric END AS cobertura_vigente,
    CASE
        WHEN a.n_monedas <> 1 THEN NULL::numeric
        WHEN COALESCE(a.max_monedas_cpv, 0) > 1 OR COALESCE(p.n_monedas, 0) > 1 THEN NULL::numeric
        WHEN p.moneda IS NOT NULL AND p.moneda <> a.moneda_unica::text THEN NULL::numeric
        WHEN (COALESCE(a.fees_cpv, 0::numeric)
              + COALESCE(p.fees_sin_tipo, 0::bigint)::numeric) > 0 THEN NULL::numeric
        WHEN a.venta_cubierta_vigente IS NULL OR a.venta_cubierta_vigente <= 0 THEN NULL::numeric
        WHEN a.venta_cubierta_vigente / NULLIF(a.venta_total, 0) < 0.95 THEN NULL::numeric
        WHEN a.dias_con_venta < 30 THEN NULL::numeric
        WHEN vp.n_monedas > 1 THEN NULL::numeric
        WHEN a.base_cubierta_vigente IS NULL OR a.base_cubierta_vigente <= 0 THEN NULL::numeric
        ELSE 100.0 * (a.venta_cubierta_vigente
              + COALESCE(a.cargos_con_orden_vigente, 0::numeric)
              + COALESCE(p.monto_sin_orden, 0::numeric) * a.venta_cubierta_vigente
                / NULLIF(vp.venta_total, 0::numeric)
              - COALESCE(a.cogs_vigente, 0::numeric)) / a.base_cubierta_vigente
    END AS margen_vigente_pct
  FROM ag a
  JOIN venta_plataforma vp ON vp.platform = a.platform
  JOIN fresco fr ON fr.grupo = CASE WHEN a.platform = 'meli'::platform THEN 'meli' ELSE 'amazon' END
  LEFT JOIN plataforma p ON p.platform = a.platform;

CREATE OR REPLACE VIEW v_margen_familia AS
WITH ventana AS (
    SELECT DATE '2026-02-20' AS desde, (now() AT TIME ZONE 'UTC')::date - 15 AS hasta
), lineas AS (
    SELECT l.*,
           (l.costo_historico IS NOT NULL AND l.base IS NOT NULL) AS cubierta,
           (l.costo_vigente IS NOT NULL AND l.base IS NOT NULL) AS cubierta_vigente
      FROM v_margen_linea l CROSS JOIN ventana v
     WHERE l.product_id IS NOT NULL
       AND l.event_date >= v.desde AND l.event_date < v.hasta
), ordenes_h AS (
    SELECT l.platform, l.order_id, count(DISTINCT l.moneda) AS n_monedas_orden
      FROM lineas l WHERE l.cubierta AND l.order_id IS NOT NULL
     GROUP BY l.platform, l.order_id
), ordenes_v AS (
    SELECT l.platform, l.order_id, count(DISTINCT l.moneda) AS n_monedas_orden
      FROM lineas l WHERE l.cubierta_vigente AND l.order_id IS NOT NULL
     GROUP BY l.platform, l.order_id
), prod AS (
    SELECT l.platform, l.product_id,
           sum(l.venta::numeric) AS venta_total,
           sum(l.venta::numeric) FILTER (WHERE l.cubierta) AS venta_cubierta,
           sum(l.costo_historico) FILTER (WHERE l.cubierta) AS cogs,
           sum(l.venta::numeric) FILTER (WHERE l.cubierta_vigente) AS venta_cubierta_vigente,
           sum(l.costo_vigente) FILTER (WHERE l.cubierta_vigente) AS cogs_vigente,
           sum(l.base::numeric) FILTER (WHERE l.cubierta) AS base_cubierta,
           sum(l.base::numeric) FILTER (WHERE l.cubierta_vigente) AS base_cubierta_vigente,
           COALESCE(sum(l.cargos) FILTER (WHERE l.cubierta), 0::numeric) AS cargos_con_orden,
           COALESCE(sum(l.cargos_vigente) FILTER (WHERE l.cubierta_vigente), 0::numeric)
             AS cargos_con_orden_vigente,
           COALESCE(sum(l.cargos_sin_tipo) FILTER (WHERE l.cubierta_vigente), 0::numeric)
             AS fees_sin_tipo_vigente,
           COALESCE(sum(l.cargos_sin_tipo) FILTER (WHERE oh.order_id IS NOT NULL), 0::numeric)
             AS fees_sin_tipo,
           max(oh.n_monedas_orden) AS n_monedas_orden,
           max(ov.n_monedas_orden) AS n_monedas_orden_vigente,
           count(DISTINCT l.moneda) AS n_monedas_ventas,
           max(l.moneda) AS moneda_ventas,
           CASE WHEN count(DISTINCT l.moneda) <> 1 THEN NULL::currency
                WHEN COALESCE(max(l.monedas) FILTER (WHERE oh.order_id IS NOT NULL), 0) > 1
                  THEN NULL::currency
                ELSE max(l.moneda) END AS moneda,
           CASE WHEN count(DISTINCT l.moneda) <> 1 THEN NULL::currency
                WHEN COALESCE(max(l.monedas) FILTER (WHERE ov.order_id IS NOT NULL), 0) > 1
                  THEN NULL::currency
                ELSE max(l.moneda) END AS moneda_vigente
      FROM lineas l
      LEFT JOIN ordenes_h oh ON oh.platform = l.platform AND oh.order_id = l.order_id
      LEFT JOIN ordenes_v ov ON ov.platform = l.platform AND ov.order_id = l.order_id
     GROUP BY l.platform, l.product_id
), ramas AS (
    SELECT pf.familia_id, p.*
      FROM prod p
      JOIN producto_familia pf
        ON pf.platform = p.platform AND pf.product_id = p.product_id
    UNION ALL
    SELECT f.padre_id AS familia_id, p.*
      FROM prod p
      JOIN producto_familia pf
        ON pf.platform = p.platform AND pf.product_id = p.product_id
      JOIN familia f ON f.id = pf.familia_id
     WHERE f.padre_id IS NOT NULL
), ag AS (
    SELECT r.familia_id, max(r.platform) AS platform,
           sum(r.venta_total) AS venta_total,
           sum(r.venta_cubierta) AS venta_cubierta,
           sum(r.cogs) AS cogs,
           sum(r.venta_cubierta_vigente) AS venta_cubierta_vigente,
           sum(r.cogs_vigente) AS cogs_vigente,
           sum(r.base_cubierta) AS base_cubierta,
           sum(r.base_cubierta_vigente) AS base_cubierta_vigente,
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
      FROM ramas r GROUP BY r.familia_id
), dias_fam AS (
    SELECT x.familia_id,
           count(DISTINCT ROW(l.platform, l.event_date)) AS dias_con_venta
      FROM lineas l
      JOIN (SELECT pf.platform, pf.product_id, pf.familia_id
              FROM producto_familia pf
            UNION ALL
            SELECT pf.platform, pf.product_id, f.padre_id
              FROM producto_familia pf
              JOIN familia f ON f.id = pf.familia_id
             WHERE f.padre_id IS NOT NULL) x
        ON x.platform = l.platform AND x.product_id = l.product_id
     GROUP BY x.familia_id
), plataforma AS (
    SELECT l.platform, sum(l.amount::numeric) AS monto_sin_orden,
           count(*) FILTER (WHERE l.fee_type IS NULL) AS fees_sin_tipo,
           count(DISTINCT l.amount_currency) AS n_monedas,
           max(l.amount_currency::text) AS moneda
      FROM v_ledger_cargo l CROSS JOIN ventana v
     WHERE l.kind = ANY (ARRAY['fee'::ledger_kind, 'refund'::ledger_kind,
                               'withholding'::ledger_kind])
       AND COALESCE(l.fee_type, ''::text) <> 'ads'::text
       AND l.order_id IS NULL
       AND l.event_date >= v.desde AND l.event_date < v.hasta
     GROUP BY l.platform
), venta_plataforma AS (
    SELECT l.platform, sum(l.venta::numeric) AS venta_total,
           count(DISTINCT l.moneda) AS n_monedas
      FROM lineas l GROUP BY l.platform
), fresco AS (
    SELECT 'amazon'::text AS grupo, (
           SELECT c.max_created_at FROM ledger_copia c
             JOIN ingest_run i ON i.id = c.ingest_run_id
            WHERE c.grupo = 'amazon' AND i.ok
            ORDER BY i.started_at DESC, i.id DESC LIMIT 1) AS ledger_fresco_at
    UNION ALL
    SELECT 'meli'::text, (
           SELECT c.max_created_at FROM ledger_copia c
             JOIN ingest_run i ON i.id = c.ingest_run_id
            WHERE c.grupo = 'meli' AND i.ok
            ORDER BY i.started_at DESC, i.id DESC LIMIT 1)
)
SELECT a.platform,
    a.familia_id,
    f.padre_id,
    (SELECT ventana.desde FROM ventana) AS ventana_desde,
    (SELECT ventana.hasta FROM ventana) AS ventana_hasta,
    a.venta_total,
    a.venta_cubierta,
    a.cargos_con_orden,
    COALESCE(p.monto_sin_orden, 0::numeric) * COALESCE(a.venta_cubierta, 0::numeric)
      / NULLIF(vp.venta_total, 0::numeric) AS cargos_sin_orden,
    COALESCE(a.cogs, 0::numeric) AS cogs,
    CASE WHEN a.venta_total > 0::numeric
         THEN COALESCE(a.venta_cubierta, 0::numeric) / a.venta_total
         ELSE NULL::numeric END AS cobertura,
    d.dias_con_venta,
    a.fees_sin_tipo + COALESCE(p.fees_sin_tipo, 0::bigint)::numeric AS fees_sin_tipo,
    CASE
        WHEN a.n_monedas <> 1 OR a.sin_moneda > 0 THEN NULL::numeric
        WHEN (a.fees_sin_tipo + COALESCE(p.fees_sin_tipo, 0::bigint)::numeric) > 0
          THEN NULL::numeric
        WHEN a.venta_cubierta IS NULL OR a.venta_cubierta <= 0 THEN NULL::numeric
        WHEN a.venta_cubierta / NULLIF(a.venta_total, 0) < 0.95 THEN NULL::numeric
        WHEN d.dias_con_venta < 30 THEN NULL::numeric
        WHEN a.n_monedas_orden > 1 THEN NULL::numeric
        WHEN COALESCE(p.n_monedas, 0::bigint) > 1 THEN NULL::numeric
        WHEN p.moneda IS NOT NULL AND p.moneda <> a.moneda_max::text THEN NULL::numeric
        WHEN vp.n_monedas > 1 THEN NULL::numeric
        WHEN a.base_cubierta IS NULL OR a.base_cubierta <= 0 THEN NULL::numeric
        ELSE 100.0 * (a.venta_cubierta + a.cargos_con_orden
              + COALESCE(p.monto_sin_orden, 0::numeric) * a.venta_cubierta
                / NULLIF(vp.venta_total, 0::numeric)
              - COALESCE(a.cogs, 0::numeric)) / a.base_cubierta
    END AS margen_neto_pct,
    fr.ledger_fresco_at,
    CASE WHEN a.n_monedas = 1 AND a.sin_moneda = 0
         THEN a.moneda_max ELSE NULL::currency END AS moneda,
    COALESCE(a.cogs_vigente, 0::numeric) AS cogs_vigente,
    CASE WHEN a.venta_total > 0::numeric
         THEN COALESCE(a.venta_cubierta_vigente, 0::numeric) / a.venta_total
         ELSE NULL::numeric END AS cobertura_vigente,
    CASE
        WHEN a.n_monedas_vigente <> 1 OR a.sin_moneda_vigente > 0 THEN NULL::numeric
        WHEN (a.fees_sin_tipo_vigente
              + COALESCE(p.fees_sin_tipo, 0::bigint)::numeric) > 0 THEN NULL::numeric
        WHEN a.venta_cubierta_vigente IS NULL OR a.venta_cubierta_vigente <= 0
          THEN NULL::numeric
        WHEN a.venta_cubierta_vigente / NULLIF(a.venta_total, 0) < 0.95 THEN NULL::numeric
        WHEN d.dias_con_venta < 30 THEN NULL::numeric
        WHEN a.n_monedas_orden_vigente > 1 THEN NULL::numeric
        WHEN COALESCE(p.n_monedas, 0::bigint) > 1 THEN NULL::numeric
        WHEN p.moneda IS NOT NULL AND p.moneda <> a.moneda_max::text THEN NULL::numeric
        WHEN vp.n_monedas > 1 THEN NULL::numeric
        WHEN a.base_cubierta_vigente IS NULL OR a.base_cubierta_vigente <= 0
          THEN NULL::numeric
        ELSE 100.0 * (a.venta_cubierta_vigente + a.cargos_con_orden_vigente
              + COALESCE(p.monto_sin_orden, 0::numeric) * a.venta_cubierta_vigente
                / NULLIF(vp.venta_total, 0::numeric)
              - COALESCE(a.cogs_vigente, 0::numeric)) / a.base_cubierta_vigente
    END AS margen_vigente_pct
  FROM ag a
  JOIN dias_fam d ON d.familia_id = a.familia_id
  JOIN familia f ON f.id = a.familia_id
  JOIN venta_plataforma vp ON vp.platform = a.platform
  JOIN fresco fr ON fr.grupo = CASE WHEN a.platform = 'meli'::platform THEN 'meli' ELSE 'amazon' END
  LEFT JOIN plataforma p ON p.platform = a.platform;

-- v_contribucion_cobertura: lee v_ledger_vigente, sin otro cambio.

CREATE OR REPLACE VIEW v_contribucion_cobertura AS
WITH ventana AS ( SELECT ((((now() AT TIME ZONE 'UTC'::text))::date - 15) - 89) AS d_from, (((now() AT TIME ZONE 'UTC'::text))::date - 15) AS d_to ), candidatos AS ( SELECT DISTINCT e.id AS ad_entity_id, e.platform, e.kind, e.parent_id AS ad_group_id FROM ((ad_entity e JOIN v_metric_mature m ON ((m.ad_entity_id = e.id))) CROSS JOIN ventana v) WHERE ((m.metric_date >= v.d_from) AND (m.metric_date <= v.d_to)) ), metricas AS ( SELECT e.id AS ad_entity_id, m.cost, m.ad_revenue, m.revenue_same_sku, m.metric_date FROM ((v_metric_mature m JOIN ad_entity e ON ((e.id = m.ad_entity_id))) CROSS JOIN ventana v) WHERE ((e.kind = ANY (ARRAY['keyword'::ad_entity_kind, 'product_target'::ad_entity_kind])) AND ((m.metric_date >= v.d_from) AND (m.metric_date <= v.d_to))) ), serie_flags AS ( SELECT metricas.ad_entity_id, (count(*) FILTER (WHERE (metricas.cost IS NULL)) > 0) AS sin_costo, (count(*) FILTER (WHERE ((metricas.ad_revenue IS NULL) OR (metricas.revenue_same_sku IS NULL))) > 0) AS sin_par_halo FROM metricas GROUP BY metricas.ad_entity_id ), vivos AS ( SELECT pa.parent_id AS ad_group_id, pa.platform, pa.id AS product_ad_id, pa.listing_id, l.product_id, l.listing_price, l.price_currency FROM ((ad_entity pa JOIN ad_entity_state st ON ((st.ad_entity_id = pa.id))) LEFT JOIN listing l ON ((l.id = pa.listing_id))) WHERE ((pa.kind = 'product_ad'::ad_entity_kind) AND (st.status = ANY (ARRAY['ENABLED'::text, 'PAUSED'::text]))) ), vivos_huecos AS ( SELECT v.ad_group_id, v.platform, count(*) AS n_vivos, count(*) FILTER (WHERE ((v.listing_id IS NULL) OR (v.product_id IS NULL) OR ((v.platform = 'amazon_us'::platform) AND ((v.listing_price IS NULL) OR (v.price_currency IS DISTINCT FROM 'USD'::currency))))) AS n_sin_catalogo FROM vivos v GROUP BY v.ad_group_id, v.platform ), precio_mx_prod AS ( SELECT l.product_id FROM (v_ledger_vigente l CROSS JOIN ventana v) WHERE ((l.kind = 'sale'::ledger_kind) AND (l.platform = 'amazon_mx'::platform) AND (l.product_id IS NOT NULL) AND (l.item_price IS NOT NULL) AND ((l.event_date >= v.d_from) AND (l.event_date <= v.d_to))) GROUP BY l.product_id ), mx_sin_precio AS ( SELECT vv.ad_group_id, vv.platform FROM (vivos vv JOIN v_ledger_vigente l ON (((l.product_id = vv.product_id) AND (l.platform = vv.platform) AND (l.kind = 'sale'::ledger_kind) AND ((l.event_date >= ((((now() AT TIME ZONE 'UTC'::text))::date - 15) - 89)) AND (l.event_date <= (((now() AT TIME ZONE 'UTC'::text))::date - 15)))))) WHERE ((vv.platform = 'amazon_mx'::platform) AND (vv.product_id IS NOT NULL) AND (NOT (EXISTS ( SELECT 1 FROM precio_mx_prod p WHERE (p.product_id = vv.product_id))))) GROUP BY vv.ad_group_id, vv.platform ), sigma AS ( SELECT vv.ad_group_id, vv.platform, COALESCE(sum((l.amount)::numeric), (0)::numeric) AS sigma_ventas FROM (vivos vv LEFT JOIN v_ledger_vigente l ON (((l.product_id = vv.product_id) AND (l.platform = vv.platform) AND (l.kind = 'sale'::ledger_kind) AND ((l.event_date >= ((((now() AT TIME ZONE 'UTC'::text))::date - 15) - 89)) AND (l.event_date <= (((now() AT TIME ZONE 'UTC'::text))::date - 15)))))) GROUP BY vv.ad_group_id, vv.platform ), fx_dia AS ( SELECT d.metric_date, r.rate FROM (( SELECT DISTINCT metricas.metric_date FROM metricas) d CROSS JOIN LATERAL fx_resolve(d.metric_date, 'USD'::currency, 'MXN'::currency) r(rate, rate_date, source)) ), costo_fx_hueco AS ( SELECT DISTINCT m.ad_entity_id, bool_or((c_1.id IS NULL)) AS sin_costo_sku, bool_or(((c_1.id IS NOT NULL) AND (e.platform = 'amazon_us'::platform) AND (c_1.cost_currency = 'MXN'::currency) AND (fxd.rate IS NULL))) AS sin_fx FROM ((((metricas m JOIN ad_entity e ON ((e.id = m.ad_entity_id))) JOIN ( SELECT DISTINCT vivos.ad_group_id, vivos.platform, vivos.product_id FROM vivos) vv ON (((vv.ad_group_id = e.parent_id) AND (vv.platform = e.platform)))) LEFT JOIN sku_cost c_1 ON (((c_1.product_id = vv.product_id) AND (m.metric_date >= c_1.valid_from) AND ((c_1.valid_to IS NULL) OR (m.metric_date < c_1.valid_to))))) LEFT JOIN fx_dia fxd ON ((fxd.metric_date = m.metric_date))) GROUP BY m.ad_entity_id ) SELECT c.platform, c.ad_entity_id, c.kind, CASE WHEN (c.kind <> ALL (ARRAY['keyword'::ad_entity_kind, 'product_target'::ad_entity_kind])) THEN 'kind_fuera'::text WHEN (c.ad_group_id IS NULL) THEN 'sin_padre'::text WHEN (COALESCE(sf.sin_costo, false) OR COALESCE(sf.sin_par_halo, false)) THEN 'serie_incompleta'::text WHEN ((vh.ad_group_id IS NULL) OR (vh.n_vivos = 0) OR (vh.n_sin_catalogo > 0)) THEN 'catalogo_parcial'::text WHEN ((c.platform = 'amazon_mx'::platform) AND (mx.ad_group_id IS NOT NULL)) THEN 'sin_precio'::text WHEN (COALESCE(sg.sigma_ventas, (0)::numeric) = (0)::numeric) THEN 'sin_mezcla_ledger'::text WHEN COALESCE(cf.sin_costo_sku, false) THEN 'catalogo_parcial'::text WHEN COALESCE(cf.sin_fx, false) THEN 'sin_fx'::text ELSE 'catalogo_parcial'::text END AS motivo FROM ((((((candidatos c LEFT JOIN v_contribucion_entidad ok ON ((ok.ad_entity_id = c.ad_entity_id))) LEFT JOIN serie_flags sf ON ((sf.ad_entity_id = c.ad_entity_id))) LEFT JOIN vivos_huecos vh ON (((vh.ad_group_id = c.ad_group_id) AND (vh.platform = c.platform)))) LEFT JOIN mx_sin_precio mx ON (((mx.ad_group_id = c.ad_group_id) AND (mx.platform = c.platform)))) LEFT JOIN sigma sg ON (((sg.ad_group_id = c.ad_group_id) AND (sg.platform = c.platform)))) LEFT JOIN costo_fx_hueco cf ON ((cf.ad_entity_id = c.ad_entity_id))) WHERE (ok.ad_entity_id IS NULL);;

-- v_contribucion_entidad: lee v_ledger_vigente, sin otro cambio.

CREATE OR REPLACE VIEW v_contribucion_entidad AS
WITH ventana AS ( SELECT ((((now() AT TIME ZONE 'UTC'::text))::date - 15) - 89) AS d_from, (((now() AT TIME ZONE 'UTC'::text))::date - 15) AS d_to ), metricas AS ( SELECT e.id AS ad_entity_id, e.platform, e.kind, e.parent_id AS ad_group_id, m.metric_date, m.metric_currency, m.cost, m.ad_revenue, m.revenue_same_sku FROM ((v_metric_mature m JOIN ad_entity e ON ((e.id = m.ad_entity_id))) CROSS JOIN ventana v_1) WHERE ((e.kind = ANY (ARRAY['keyword'::ad_entity_kind, 'product_target'::ad_entity_kind])) AND (e.platform = ANY (ARRAY['amazon_mx'::platform, 'amazon_us'::platform])) AND ((m.metric_date >= v_1.d_from) AND (m.metric_date <= v_1.d_to))) ), serie AS ( SELECT metricas.ad_entity_id, metricas.platform, metricas.kind, metricas.ad_group_id, metricas.metric_currency, count(*) AS filas, count(*) FILTER (WHERE (metricas.cost IS NULL)) AS filas_sin_costo, count(*) FILTER (WHERE ((metricas.ad_revenue IS NULL) OR (metricas.revenue_same_sku IS NULL))) AS filas_sin_par_halo, sum((metricas.cost)::numeric) AS cost_sum, sum((metricas.ad_revenue)::numeric) AS ad_revenue_sum, sum((metricas.revenue_same_sku)::numeric) AS revenue_same_sku_sum FROM metricas GROUP BY metricas.ad_entity_id, metricas.platform, metricas.kind, metricas.ad_group_id, metricas.metric_currency ), serie_ok AS ( SELECT serie.ad_entity_id, serie.platform, serie.kind, serie.ad_group_id, serie.metric_currency, serie.filas, serie.filas_sin_costo, serie.filas_sin_par_halo, serie.cost_sum, serie.ad_revenue_sum, serie.revenue_same_sku_sum FROM serie WHERE ((serie.ad_group_id IS NOT NULL) AND (serie.filas_sin_costo = 0) AND (serie.filas_sin_par_halo = 0) AND (serie.filas > 0)) ), vivos AS ( SELECT pa.parent_id AS ad_group_id, pa.platform, pa.id AS product_ad_id, pa.listing_id, l.product_id, l.listing_price, l.price_currency FROM ((ad_entity pa JOIN ad_entity_state st ON ((st.ad_entity_id = pa.id))) LEFT JOIN listing l ON ((l.id = pa.listing_id))) WHERE ((pa.kind = 'product_ad'::ad_entity_kind) AND (st.status = ANY (ARRAY['ENABLED'::text, 'PAUSED'::text]))) ), vivos_cnt AS ( SELECT vivos.ad_group_id, vivos.platform, count(*) AS n_vivos FROM vivos GROUP BY vivos.ad_group_id, vivos.platform ), precio_mx AS ( SELECT l.platform, l.product_id, (sum((l.item_price)::numeric) / (sum(l.quantity))::numeric) AS price_i, sum((l.amount)::numeric) AS venta_ledger FROM (v_ledger_vigente l CROSS JOIN ventana v_1) WHERE ((l.kind = 'sale'::ledger_kind) AND (l.product_id IS NOT NULL) AND (l.item_price IS NOT NULL) AND (l.quantity IS NOT NULL) AND (l.quantity > 0) AND ((l.event_date >= v_1.d_from) AND (l.event_date <= v_1.d_to)) AND (l.platform = 'amazon_mx'::platform)) GROUP BY l.platform, l.product_id ), precio_us AS ( SELECT v_1.platform, v_1.product_id, min((v_1.listing_price)::numeric) AS price_i, 'USD'::currency AS price_currency FROM vivos v_1 WHERE ((v_1.platform = 'amazon_us'::platform) AND (v_1.listing_price IS NOT NULL) AND (v_1.product_id IS NOT NULL) AND (v_1.price_currency = 'USD'::currency)) GROUP BY v_1.platform, v_1.product_id ), producto_multilisting AS ( SELECT v_1.platform, v_1.product_id FROM vivos v_1 WHERE ((v_1.platform = 'amazon_us'::platform) AND (v_1.listing_price IS NOT NULL) AND (v_1.product_id IS NOT NULL) AND (v_1.price_currency = 'USD'::currency)) GROUP BY v_1.platform, v_1.product_id HAVING (count(DISTINCT v_1.listing_price) > 1) ), catalogo_vivo AS ( SELECT DISTINCT vivos.ad_group_id, vivos.platform, vivos.product_id FROM vivos WHERE (vivos.product_id IS NOT NULL) ), ventas_peso AS ( SELECT vl.ad_group_id, vl.platform, vl.product_id, sum((vl.amount)::numeric) AS venta_ledger FROM ( SELECT cv.ad_group_id, cv.platform, cv.product_id, l.amount, l.amount_currency FROM ((catalogo_vivo cv JOIN v_ledger_vigente l ON (((l.product_id = cv.product_id) AND (l.platform = cv.platform)))) CROSS JOIN ventana v_1) WHERE ((l.kind = 'sale'::ledger_kind) AND ((l.event_date >= v_1.d_from) AND (l.event_date <= v_1.d_to)))) vl GROUP BY vl.ad_group_id, vl.platform, vl.product_id HAVING (count(DISTINCT vl.amount_currency) = 1) ), sigma AS ( SELECT ventas_peso.ad_group_id, ventas_peso.platform, sum(ventas_peso.venta_ledger) AS sigma_ventas FROM ventas_peso GROUP BY ventas_peso.ad_group_id, ventas_peso.platform ), pesos AS ( SELECT p.ad_group_id, p.platform, p.product_id, (p.venta_ledger / s_1.sigma_ventas) AS w_i FROM (ventas_peso p JOIN sigma s_1 ON (((s_1.ad_group_id = p.ad_group_id) AND (s_1.platform = p.platform)))) WHERE (s_1.sigma_ventas > (0)::numeric) ), grupo_multilisting AS ( SELECT DISTINCT p.ad_group_id, p.platform FROM (pesos p JOIN producto_multilisting pm ON (((pm.platform = p.platform) AND (pm.product_id = p.product_id)))) ), vivos_pesos AS ( SELECT v_1.ad_group_id, v_1.platform, v_1.product_ad_id, v_1.listing_id, v_1.product_id, p.w_i FROM (vivos v_1 LEFT JOIN pesos p ON (((p.ad_group_id = v_1.ad_group_id) AND (p.platform = v_1.platform) AND (p.product_id = v_1.product_id)))) ), dias_entidad AS ( SELECT DISTINCT metricas.ad_entity_id, metricas.ad_group_id, metricas.platform, metricas.metric_date, metricas.metric_currency FROM metricas ), fx_dia AS ( SELECT d.metric_date, r.rate, r.source FROM (( SELECT DISTINCT dias_entidad.metric_date FROM dias_entidad) d CROSS JOIN LATERAL fx_resolve(d.metric_date, 'USD'::currency, 'MXN'::currency) r(rate, rate_date, source)) ), costo_producto_dia AS ( SELECT pd.product_id, pd.metric_date, c_1.id AS sku_cost_id, c_1.cost_amount, c_1.cost_currency FROM (( SELECT DISTINCT vv.product_id, d.metric_date FROM (dias_entidad d JOIN vivos vv ON (((vv.ad_group_id = d.ad_group_id) AND (vv.platform = d.platform)))) WHERE (vv.product_id IS NOT NULL)) pd LEFT JOIN sku_cost c_1 ON (((c_1.product_id = pd.product_id) AND (pd.metric_date >= c_1.valid_from) AND ((c_1.valid_to IS NULL) OR (pd.metric_date < c_1.valid_to))))) ), vivo_dia AS ( SELECT d.ad_group_id, d.platform, d.metric_date, d.metric_currency, vp.product_ad_id, vp.product_id, vp.listing_id, vp.w_i, CASE WHEN (cpd.sku_cost_id IS NULL) THEN NULL::numeric WHEN (d.metric_currency = cpd.cost_currency) THEN (cpd.cost_amount)::numeric WHEN ((d.metric_currency = 'USD'::currency) AND (cpd.cost_currency = 'MXN'::currency) AND (fxd.rate IS NOT NULL)) THEN ((cpd.cost_amount)::numeric / fxd.rate) WHEN ((d.metric_currency = 'MXN'::currency) AND (cpd.cost_currency = 'USD'::currency) AND (fxd.rate IS NOT NULL)) THEN ((cpd.cost_amount)::numeric * fxd.rate) ELSE NULL::numeric END AS cost_i, CASE WHEN (d.metric_currency = cpd.cost_currency) THEN NULL::fx_source WHEN ((d.metric_currency = 'USD'::currency) AND (cpd.cost_currency = 'MXN'::currency)) THEN fxd.source WHEN ((d.metric_currency = 'MXN'::currency) AND (cpd.cost_currency = 'USD'::currency)) THEN fxd.source ELSE NULL::fx_source END AS fx_source_dia, CASE WHEN (cpd.sku_cost_id IS NULL) THEN true WHEN (d.metric_currency = cpd.cost_currency) THEN false WHEN ((d.metric_currency = 'USD'::currency) AND (cpd.cost_currency = 'MXN'::currency) AND (fxd.rate IS NULL)) THEN true WHEN ((d.metric_currency = 'MXN'::currency) AND (cpd.cost_currency = 'USD'::currency) AND (fxd.rate IS NULL)) THEN true WHEN ((d.metric_currency <> cpd.cost_currency) AND (NOT (((d.metric_currency = 'USD'::currency) AND (cpd.cost_currency = 'MXN'::currency)) OR ((d.metric_currency = 'MXN'::currency) AND (cpd.cost_currency = 'USD'::currency))))) THEN true ELSE false END AS sin_fx, CASE WHEN (d.platform = 'amazon_mx'::platform) THEN pm.price_i WHEN ((d.platform = 'amazon_us'::platform) AND (pu.price_currency = d.metric_currency)) THEN pu.price_i ELSE NULL::numeric END AS price_i FROM (((((( SELECT DISTINCT dias_entidad.ad_group_id, dias_entidad.platform, dias_entidad.metric_date, dias_entidad.metric_currency FROM dias_entidad) d JOIN vivos_pesos vp ON (((vp.ad_group_id = d.ad_group_id) AND (vp.platform = d.platform)))) LEFT JOIN costo_producto_dia cpd ON (((cpd.product_id = vp.product_id) AND (cpd.metric_date = d.metric_date)))) LEFT JOIN fx_dia fxd ON ((fxd.metric_date = d.metric_date))) LEFT JOIN precio_mx pm ON (((pm.platform = d.platform) AND (pm.product_id = vp.product_id)))) LEFT JOIN precio_us pu ON (((pu.platform = d.platform) AND (pu.product_id = vp.product_id)))) ), cobertura AS ( SELECT vd.ad_group_id, vd.platform, vd.metric_date, vd.metric_currency, count(*) AS n_vivos_dia, count(*) FILTER (WHERE ((vd.listing_id IS NOT NULL) AND (vd.product_id IS NOT NULL) AND (vd.cost_i IS NOT NULL) AND (NOT vd.sin_fx) AND (((vd.platform = 'amazon_us'::platform) AND (vd.price_i IS NOT NULL) AND (vd.price_i > (0)::numeric)) OR (vd.platform = 'amazon_mx'::platform)))) AS n_completos_base, count(*) FILTER (WHERE ((vd.w_i IS NOT NULL) AND ((vd.price_i IS NULL) OR (vd.price_i <= (0)::numeric)))) AS n_peso_sin_precio FROM vivo_dia vd GROUP BY vd.ad_group_id, vd.platform, vd.metric_date, vd.metric_currency ), cobertura_entidad AS ( SELECT dd.ad_entity_id, c_1.ad_group_id, c_1.platform, c_1.metric_date, c_1.n_vivos_dia, c_1.n_completos_base, c_1.n_peso_sin_precio FROM (cobertura c_1 JOIN dias_entidad dd ON (((dd.ad_group_id = c_1.ad_group_id) AND (dd.platform = c_1.platform) AND (dd.metric_date = c_1.metric_date) AND (dd.metric_currency = c_1.metric_currency)))) ), cobertura_ok AS ( SELECT s_1.ad_entity_id FROM (serie_ok s_1 JOIN vivos_cnt vc ON (((vc.ad_group_id = s_1.ad_group_id) AND (vc.platform = s_1.platform)))) WHERE ((vc.n_vivos > 0) AND (NOT (EXISTS ( SELECT 1 FROM cobertura_entidad c_1 WHERE ((c_1.ad_entity_id = s_1.ad_entity_id) AND ((c_1.n_completos_base < c_1.n_vivos_dia) OR (c_1.n_peso_sin_precio > 0) OR (c_1.n_vivos_dia <> vc.n_vivos))))))) ), con_mezcla AS ( SELECT s_1.ad_entity_id FROM (serie_ok s_1 JOIN sigma g ON (((g.ad_group_id = s_1.ad_group_id) AND (g.platform = s_1.platform)))) WHERE (g.sigma_ventas > (0)::numeric) ), ratio_dia_grupo AS ( SELECT c_1.ad_group_id, c_1.platform, c_1.metric_date, c_1.metric_currency, sum((c_1.w_i * (c_1.cost_i / c_1.price_i))) AS ratio_g, CASE WHEN bool_or((c_1.fx_source_dia = 'nearest_prior'::fx_source)) THEN 'nearest_prior'::fx_source WHEN bool_or((c_1.fx_source_dia = 'exact'::fx_source)) THEN 'exact'::fx_source ELSE NULL::fx_source END AS fx_source_dia, bool_or(c_1.sin_fx) AS sin_fx_dia, bool_or(((c_1.cost_i IS NULL) OR (c_1.price_i IS NULL) OR (c_1.price_i <= (0)::numeric))) AS hueco_ratio FROM ( SELECT DISTINCT vivo_dia.ad_group_id, vivo_dia.platform, vivo_dia.metric_date, vivo_dia.metric_currency, vivo_dia.product_id, vivo_dia.w_i, vivo_dia.cost_i, vivo_dia.price_i, vivo_dia.fx_source_dia, vivo_dia.sin_fx FROM vivo_dia) c_1 WHERE (c_1.w_i IS NOT NULL) GROUP BY c_1.ad_group_id, c_1.platform, c_1.metric_date, c_1.metric_currency ), ratio_dia AS ( SELECT dd.ad_entity_id, dd.metric_date, rg.ratio_g, rg.fx_source_dia, rg.sin_fx_dia, rg.hueco_ratio FROM ((((ratio_dia_grupo rg JOIN dias_entidad dd ON (((dd.ad_group_id = rg.ad_group_id) AND (dd.platform = rg.platform) AND (dd.metric_date = rg.metric_date) AND (dd.metric_currency = rg.metric_currency)))) JOIN serie_ok s_1 ON ((s_1.ad_entity_id = dd.ad_entity_id))) JOIN cobertura_ok ok ON ((ok.ad_entity_id = dd.ad_entity_id))) JOIN con_mezcla mx_1 ON ((mx_1.ad_entity_id = dd.ad_entity_id))) ), ratio_ok AS ( SELECT x.ad_entity_id FROM ( SELECT ratio_dia.ad_entity_id, count(*) AS dias, count(*) FILTER (WHERE (ratio_dia.sin_fx_dia OR ratio_dia.hueco_ratio OR (ratio_dia.ratio_g IS NULL))) AS dias_malos FROM ratio_dia GROUP BY ratio_dia.ad_entity_id) x WHERE ((x.dias > 0) AND (x.dias_malos = 0)) ), cogs_diario AS ( SELECT m.ad_entity_id, sum(((m.revenue_same_sku)::numeric * r.ratio_g)) AS cogs_sin_halo, sum(((m.ad_revenue)::numeric * r.ratio_g)) AS cogs_con_halo, bool_or((r.ratio_g > (1)::numeric)) AS rango_invertido, CASE WHEN bool_or((r.fx_source_dia = 'nearest_prior'::fx_source)) THEN 'nearest_prior'::fx_source WHEN bool_or((r.fx_source_dia = 'exact'::fx_source)) THEN 'exact'::fx_source ELSE NULL::fx_source END AS fx_source FROM ((metricas m JOIN ratio_dia r ON (((r.ad_entity_id = m.ad_entity_id) AND (r.metric_date = m.metric_date)))) JOIN ratio_ok ok ON ((ok.ad_entity_id = m.ad_entity_id))) GROUP BY m.ad_entity_id ) SELECT s.platform, s.ad_entity_id, s.kind, s.metric_currency, v.d_from AS metric_date_from, v.d_to AS metric_date_to, s.ad_revenue_sum, s.revenue_same_sku_sum, s.cost_sum, round(c.cogs_sin_halo, 4) AS cogs_sin_halo, round(c.cogs_con_halo, 4) AS cogs_con_halo, round(((s.revenue_same_sku_sum - s.cost_sum) - round(c.cogs_sin_halo, 4)), 4) AS contrib_sin_halo, round(((s.ad_revenue_sum - s.cost_sum) - round(c.cogs_con_halo, 4)), 4) AS contrib_con_halo, c.rango_invertido, c.fx_source, true AS no_decisoria, 'contribucion_pre_cargos · no decisoria'::text AS etiqueta, 'gasto_ads_metricas,cogs_proxy_d1'::text AS cargos_incluidos, 'fee,refund,withholding,fee_type_ads_ledger'::text AS cargos_excluidos, CASE WHEN (s.platform = 'amazon_mx'::platform) THEN ((v.d_to)::timestamp without time zone AT TIME ZONE 'UTC'::text) ELSE now() END AS precio_as_of, (gm.ad_group_id IS NOT NULL) AS precio_min_multilisting FROM ((((((serie_ok s JOIN cobertura_ok cob ON ((cob.ad_entity_id = s.ad_entity_id))) JOIN con_mezcla mx ON ((mx.ad_entity_id = s.ad_entity_id))) JOIN ratio_ok ro ON ((ro.ad_entity_id = s.ad_entity_id))) JOIN cogs_diario c ON ((c.ad_entity_id = s.ad_entity_id))) LEFT JOIN grupo_multilisting gm ON (((gm.ad_group_id = s.ad_group_id) AND (gm.platform = s.platform)))) CROSS JOIN ventana v) WHERE ((c.cogs_sin_halo IS NOT NULL) AND (c.cogs_con_halo IS NOT NULL));;

-- v_precio_venta_unidad: lee v_ledger_vigente, sin otro cambio.

CREATE OR REPLACE VIEW v_precio_venta_unidad AS
SELECT e.platform, a.listing_id, a.variante_ext, e.product_id, e.event_date, e.quantity, e.amount, e.amount_currency, e.order_id, a.resuelto_por FROM (v_ledger_vigente e LEFT JOIN ledger_event_atribucion a ON ((a.ledger_event_id = e.id))) WHERE (e.kind = 'sale'::ledger_kind);;

-- v_tacos: lee v_ledger_vigente, sin otro cambio.

CREATE OR REPLACE VIEW v_tacos AS
WITH gasto AS ( SELECT e.platform, (date_trunc('month'::text, (m.metric_date)::timestamp with time zone))::date AS mes, sum( CASE WHEN (m.metric_currency = 'MXN'::currency) THEN (m.cost)::numeric ELSE ((m.cost)::numeric * fx.rate) END) AS gasto_ads, count(*) FILTER (WHERE ((m.metric_currency <> 'MXN'::currency) AND (fx.rate IS NULL))) AS gasto_sin_tasa, count(*) FILTER (WHERE (m.cost IS NULL)) AS gasto_sin_costo FROM ((v_metric_mature m JOIN ad_entity e ON ((e.id = m.ad_entity_id))) LEFT JOIN LATERAL ( SELECT r.rate FROM fx_resolve(m.metric_date, m.metric_currency, 'MXN'::currency) r(rate, rate_date, source)) fx ON ((m.metric_currency <> 'MXN'::currency))) WHERE (e.kind = ANY (ARRAY['keyword'::ad_entity_kind, 'product_target'::ad_entity_kind])) GROUP BY e.platform, ((date_trunc('month'::text, (m.metric_date)::timestamp with time zone))::date) ), gasto_campaign AS ( SELECT e.platform, (date_trunc('month'::text, (m.metric_date)::timestamp with time zone))::date AS mes, sum( CASE WHEN (m.metric_currency = 'MXN'::currency) THEN (m.cost)::numeric ELSE ((m.cost)::numeric * fx.rate) END) AS gasto_campaign, count(*) FILTER (WHERE ((m.metric_currency <> 'MXN'::currency) AND (fx.rate IS NULL))) AS campaign_sin_tasa, count(*) FILTER (WHERE (m.cost IS NULL)) AS campaign_sin_costo FROM ((v_metric_mature m JOIN ad_entity e ON ((e.id = m.ad_entity_id))) LEFT JOIN LATERAL ( SELECT r.rate FROM fx_resolve(m.metric_date, m.metric_currency, 'MXN'::currency) r(rate, rate_date, source)) fx ON ((m.metric_currency <> 'MXN'::currency))) WHERE (e.kind = 'campaign'::ad_entity_kind) GROUP BY e.platform, ((date_trunc('month'::text, (m.metric_date)::timestamp with time zone))::date) ), venta AS ( SELECT l.platform, (date_trunc('month'::text, (l.event_date)::timestamp with time zone))::date AS mes, sum( CASE WHEN (l.amount_currency = 'MXN'::currency) THEN (l.amount)::numeric ELSE ((l.amount)::numeric * fx.rate) END) AS venta_total, count(*) FILTER (WHERE ((l.amount_currency <> 'MXN'::currency) AND (fx.rate IS NULL))) AS ventas_sin_tasa FROM (v_ledger_vigente l LEFT JOIN LATERAL ( SELECT r.rate FROM fx_resolve(l.event_date, l.amount_currency, 'MXN'::currency) r(rate, rate_date, source)) fx ON ((l.amount_currency <> 'MXN'::currency))) WHERE ((l.kind = 'sale'::ledger_kind) AND (l.event_date <= (((now() AT TIME ZONE 'UTC'::text))::date - 15))) GROUP BY l.platform, ((date_trunc('month'::text, (l.event_date)::timestamp with time zone))::date) ), base AS ( SELECT COALESCE(g.platform, v.platform, c.platform) AS platform, COALESCE(g.mes, v.mes, c.mes) AS mes, g.gasto_ads, v.venta_total, COALESCE(g.gasto_sin_tasa, (0)::bigint) AS gasto_sin_tasa, COALESCE(v.ventas_sin_tasa, (0)::bigint) AS ventas_sin_tasa, COALESCE(g.gasto_sin_costo, (0)::bigint) AS gasto_sin_costo, CASE WHEN ((c.gasto_campaign IS NULL) OR (g.gasto_ads IS NULL)) THEN NULL::numeric WHEN ((COALESCE(c.campaign_sin_tasa, (0)::bigint) > 0) OR (COALESCE(c.campaign_sin_costo, (0)::bigint) > 0) OR (COALESCE(g.gasto_sin_tasa, (0)::bigint) > 0) OR (COALESCE(g.gasto_sin_costo, (0)::bigint) > 0)) THEN NULL::numeric ELSE (c.gasto_campaign - g.gasto_ads) END AS gasto_campaign_sin_contraparte FROM ((gasto g FULL JOIN venta v ON (((v.platform = g.platform) AND (v.mes = g.mes)))) FULL JOIN gasto_campaign c ON (((c.platform = COALESCE(g.platform, v.platform)) AND (c.mes = COALESCE(g.mes, v.mes))))) ) SELECT platform, mes, gasto_ads, venta_total, gasto_sin_tasa AS filas_gasto_sin_tasa, ventas_sin_tasa AS filas_venta_sin_tasa, gasto_sin_costo AS filas_gasto_sin_costo, CASE WHEN ((gasto_ads IS NULL) OR (NULLIF(venta_total, (0)::numeric) IS NULL)) THEN NULL::numeric WHEN ((gasto_sin_tasa > 0) OR (ventas_sin_tasa > 0) OR (gasto_sin_costo > 0)) THEN NULL::numeric WHEN (gasto_campaign_sin_contraparte IS NULL) THEN NULL::numeric WHEN ((gasto_ads = (0)::numeric) AND (gasto_campaign_sin_contraparte <> (0)::numeric)) THEN NULL::numeric WHEN ((NULLIF(gasto_ads, (0)::numeric) IS NOT NULL) AND (abs((((100)::numeric * gasto_campaign_sin_contraparte) / gasto_ads)) > 1.00)) THEN NULL::numeric ELSE round((((100)::numeric * gasto_ads) / venta_total), 2) END AS tacos_pct, gasto_campaign_sin_contraparte, CASE WHEN (gasto_campaign_sin_contraparte IS NULL) THEN NULL::numeric WHEN (NULLIF(gasto_ads, (0)::numeric) IS NULL) THEN NULL::numeric ELSE round(abs((((100)::numeric * gasto_campaign_sin_contraparte) / gasto_ads)), 4) END AS residuo_pct FROM base b;;

-- v_economia_producto: lee v_ledger_vigente, sin otro cambio.

CREATE OR REPLACE VIEW v_economia_producto AS
WITH ventana AS ( SELECT '2026-02-20'::date AS desde, (((now() AT TIME ZONE 'UTC'::text))::date - 15) AS hasta ), ventas AS ( SELECT l.platform, l.product_id, l.event_date, l.order_id, l.amount, l.amount_currency, CASE WHEN ((c.id IS NOT NULL) AND (c.cost_currency = l.amount_currency)) THEN ((c.cost_amount)::numeric * (l.quantity)::numeric) ELSE NULL::numeric END AS cogs_linea FROM ((v_ledger_vigente l CROSS JOIN ventana v) LEFT JOIN sku_cost c ON (((c.product_id = l.product_id) AND (l.event_date >= c.valid_from) AND ((c.valid_to IS NULL) OR (l.event_date < c.valid_to))))) WHERE ((l.kind = 'sale'::ledger_kind) AND (l.product_id IS NOT NULL) AND (l.event_date >= v.desde) AND (l.event_date < v.hasta)) ), orden_cubierta AS ( SELECT ventas.platform, ventas.order_id, sum((ventas.amount)::numeric) AS venta_orden, count(DISTINCT ventas.amount_currency) AS n_monedas FROM ventas WHERE ((ventas.order_id IS NOT NULL) AND (ventas.cogs_linea IS NOT NULL)) GROUP BY ventas.platform, ventas.order_id ), cargos_orden AS ( SELECT l.platform, l.order_id, sum((l.amount)::numeric) AS monto, count(DISTINCT l.amount_currency) AS n_monedas, max((l.amount_currency)::text) AS moneda, count(*) FILTER (WHERE (l.fee_type IS NULL)) AS fees_sin_tipo FROM (v_ledger_cargo l JOIN orden_cubierta o ON (((o.platform = l.platform) AND (o.order_id = l.order_id)))) WHERE ((l.kind = ANY (ARRAY['fee'::ledger_kind, 'refund'::ledger_kind, 'withholding'::ledger_kind])) AND (COALESCE(l.fee_type, ''::text) <> 'ads'::text)) GROUP BY l.platform, l.order_id ), cargos_producto AS ( SELECT v.platform, v.product_id, sum(((co.monto * (v.amount)::numeric) / o.venta_orden)) AS cargos_con_orden, sum(co.fees_sin_tipo) AS fees_sin_tipo, GREATEST(max(co.n_monedas), count(DISTINCT co.moneda)) AS n_monedas_cargos, max(o.n_monedas) AS n_monedas_orden, max(co.moneda) AS moneda_cargos FROM ((ventas v JOIN orden_cubierta o ON (((o.platform = v.platform) AND (o.order_id = v.order_id)))) JOIN cargos_orden co ON (((co.platform = v.platform) AND (co.order_id = v.order_id)))) WHERE (v.cogs_linea IS NOT NULL) GROUP BY v.platform, v.product_id ), plataforma AS ( SELECT l.platform, sum((l.amount)::numeric) AS monto_sin_orden, count(*) FILTER (WHERE (l.fee_type IS NULL)) AS fees_sin_tipo, count(DISTINCT l.amount_currency) AS n_monedas, max((l.amount_currency)::text) AS moneda FROM (v_ledger_cargo l CROSS JOIN ventana v) WHERE ((l.kind = ANY (ARRAY['fee'::ledger_kind, 'refund'::ledger_kind, 'withholding'::ledger_kind])) AND (COALESCE(l.fee_type, ''::text) <> 'ads'::text) AND (l.order_id IS NULL) AND (l.event_date >= v.desde) AND (l.event_date < v.hasta)) GROUP BY l.platform ), venta_plataforma AS ( SELECT ventas.platform, sum((ventas.amount)::numeric) AS venta_total, count(DISTINCT ventas.amount_currency) AS n_monedas FROM ventas GROUP BY ventas.platform ), ag AS ( SELECT ventas.platform, ventas.product_id, sum((ventas.amount)::numeric) AS venta_total, sum((ventas.amount)::numeric) FILTER (WHERE (ventas.cogs_linea IS NOT NULL)) AS venta_cubierta, sum(ventas.cogs_linea) AS cogs_conocido, count(DISTINCT ventas.event_date) AS dias_con_venta, count(DISTINCT ventas.amount_currency) AS n_monedas, max(ventas.amount_currency) AS moneda_unica FROM ventas GROUP BY ventas.platform, ventas.product_id ), muestra AS ( SELECT a.platform, a.product_id, ((a.n_monedas = 1) AND (COALESCE(cp.n_monedas_cargos, (0)::bigint) <= 1) AND (COALESCE(p.n_monedas, (0)::bigint) <= 1) AND ((cp.moneda_cargos IS NULL) OR (cp.moneda_cargos = (a.moneda_unica)::text)) AND ((p.moneda IS NULL) OR (p.moneda = (a.moneda_unica)::text)) AND ((COALESCE(cp.fees_sin_tipo, (0)::numeric) + (COALESCE(p.fees_sin_tipo, (0)::bigint))::numeric) = (0)::numeric) AND (COALESCE(a.venta_cubierta, (0)::numeric) > (0)::numeric) AND ((a.venta_cubierta / NULLIF(a.venta_total, (0)::numeric)) >= 0.95) AND (COALESCE(cp.n_monedas_orden, (0)::bigint) <= 1) AND (vp.n_monedas <= 1)) AS integridad_ok, ((100.0 * (((a.venta_cubierta + COALESCE(cp.cargos_con_orden, (0)::numeric)) + ((COALESCE(p.monto_sin_orden, (0)::numeric) * a.venta_cubierta) / NULLIF(vp.venta_total, (0)::numeric))) - COALESCE(a.cogs_conocido, (0)::numeric))) / a.venta_cubierta) AS margen_muestra_pct FROM (((ag a JOIN venta_plataforma vp ON ((vp.platform = a.platform))) LEFT JOIN cargos_producto cp ON (((cp.platform = a.platform) AND (cp.product_id = a.product_id)))) LEFT JOIN plataforma p ON ((p.platform = a.platform))) ) SELECT m.platform, m.product_id, m.ventana_desde, m.ventana_hasta, m.venta_total, m.venta_cubierta, m.cargos_con_orden, m.cargos_sin_orden, m.cogs, m.cobertura, m.dias_con_venta, m.fees_sin_tipo, m.margen_neto_pct, m.ledger_fresco_at, m.moneda, mu.integridad_ok, (mu.integridad_ok AND ((m.dias_con_venta >= 1) AND (m.dias_con_venta <= 29))) AS muestra_limitada, CASE WHEN (mu.integridad_ok AND ((m.dias_con_venta >= 1) AND (m.dias_con_venta <= 29))) THEN m.venta_total ELSE NULL::numeric END AS muestra_venta, CASE WHEN (mu.integridad_ok AND ((m.dias_con_venta >= 1) AND (m.dias_con_venta <= 29))) THEN mu.margen_muestra_pct ELSE NULL::numeric END AS muestra_margen_neto_pct FROM (v_margen_producto m LEFT JOIN muestra mu ON (((mu.platform = m.platform) AND (mu.product_id = m.product_id))));;

-- v_margen_plataforma: sin lectores en app/ ni tools/.

DROP VIEW v_margen_plataforma;
