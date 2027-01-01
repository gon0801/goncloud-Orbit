-- sonda-aplicada: SELECT to_regclass('public.v_margen_linea') IS NOT NULL AND to_regclass('public.v_margen_producto_cuenta') IS NOT NULL AND to_regclass('public.v_margen_fresco_plataforma') IS NOT NULL AND to_regprocedure('public.margen_sobre_base_pct(numeric,numeric,numeric)') IS NOT NULL AND to_regclass('public.v_margen_plataforma') IS NULL AND has_function_privilege('app_read', 'public.margen_sobre_base_pct(numeric,numeric,numeric)', 'EXECUTE')
-- 0118 (VENTAS 01 A2.1a + A2.1b): una sola cuenta de margen por linea y la
-- fraccion de US en la misma transaccion.
--
-- 1. v_margen_linea: una fila por linea de venta vigente (v_ledger_vigente),
--    sin ventana. base = articulo del desglose en Amazon, venta en MeLi, NULL
--    sin desglose. costo_historico y costo_vigente con la regla de fechas y
--    moneda de siempre. cargos y cargos_vigente prorratean los cargos del
--    pedido por venta entre sus lineas cubiertas (costo y base no nulos); se
--    conservan los dos conjuntos porque difieren.
-- 2. v_ledger_cargo lee v_ledger_vigente, incluye las reversas y pierde el
--    filtro de fee_estimate: comprobado el 2027-01-01, no queda provisional
--    viva junto a su definitiva.
-- 3. margen_sobre_base_pct: funcion IMMUTABLE con la formula del margen
--    (ganancia / base, cobertura minima 0.95, base positiva). La usan
--    plataforma, producto (y su muestra) y familia.
-- 4. v_margen_fresco_plataforma: frescura por plataforma desde ledger_copia.
-- 5. v_margen_producto_cuenta: agregado comun de producto (con y sin el
--    minimo de 30 dias). Leen v_margen_producto, v_economia_producto y
--    v_margen_familia; la muestra ya no re-prorratea ni lee el libro.
-- 6. v_target_margen_plataforma, v_margen_producto, v_margen_familia y
--    v_economia_producto conservan columnas, permisos y comentarios.
-- 7. v_margen_plataforma se borra: sin lectores en app/ ni tools/.
-- 8. v_contribucion_cobertura, v_contribucion_entidad, v_precio_venta_unidad
--    y v_tacos solo cambian ledger_event por v_ledger_vigente (bloque DO).
-- 9. En la misma transaccion, en este orden: (1) candado
--    pg_advisory_xact_lock(hashtext('config_version')); (2) aborta si las
--    fracciones vigentes no son 0.5 (MX) y 0.8 (US); (3) recrea las vistas;
--    (4) lee las vistas nuevas y calcula las metas (aborta si falta un margen,
--    si MX sale de 30 a 33 o si US sale de 37 a 39 con fraccion 0.60); (5)
--    inserta la configuracion vigente completa con
--    ads_target_fraccion_margen_amazon_us = 0.60 y su etiqueta; ninguna otra
--    clave cambia. Con ledger_event sin filas (base nueva) solo instala las
--    vistas: no exige fracciones ni margenes y no inserta configuracion.
--
-- Sin BEGIN/COMMIT (docs/DEPLOY.md, Cabecera de sonda). No re-runnable.
-- Reversa: 0118_reversa_ventas_a2_cuenta.sql.

-- Pasos 1 y 2 del plan: candado de config_version y fracciones vigentes.
DO $$
DECLARE
    v_mx text;
    v_us text;
BEGIN
    IF NOT EXISTS (SELECT 1 FROM ledger_event) THEN
        RETURN;
    END IF;
    PERFORM pg_advisory_xact_lock(hashtext('config_version'));
    SELECT settings ->> 'ads_target_fraccion_margen_amazon_mx',
           settings ->> 'ads_target_fraccion_margen_amazon_us'
      INTO v_mx, v_us
      FROM config_version ORDER BY id DESC LIMIT 1;
    IF v_mx IS NULL OR v_us IS NULL THEN
        RAISE EXCEPTION '0118: faltan fracciones vigentes (mx=%, us=%)', v_mx, v_us;
    ELSIF v_mx::numeric <> 0.5 OR v_us::numeric <> 0.8 THEN
        RAISE EXCEPTION '0118: fracciones vigentes no son 0.5 y 0.8 (mx=%, us=%)', v_mx, v_us;
    END IF;
END $$;

CREATE FUNCTION margen_sobre_base_pct(ganancia numeric, base numeric, cobertura numeric)
RETURNS numeric
LANGUAGE sql
IMMUTABLE
AS $$
    SELECT CASE
        WHEN base IS NULL OR base <= 0 THEN NULL::numeric
        WHEN cobertura IS NULL OR cobertura < 0.95 THEN NULL::numeric
        WHEN ganancia IS NULL THEN NULL::numeric
        ELSE 100.0 * ganancia / base
    END
$$;

COMMENT ON FUNCTION margen_sobre_base_pct(numeric, numeric, numeric) IS
  'VENTAS 01 A2.1a (0118): formula unica del margen. Devuelve NULL si la base '
  'no es positiva, si la cobertura es menor que 0.95 o si falta la ganancia; '
  'si no, 100 x ganancia / base. Las guardas propias de cada vista (moneda, '
  'tipo de cargo, dias, minimos) viven en su vista.';

REVOKE ALL ON FUNCTION margen_sobre_base_pct(numeric, numeric, numeric) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION margen_sobre_base_pct(numeric, numeric, numeric)
    TO app_read, app_ingest, app_decide, app_admin;

CREATE VIEW v_margen_fresco_plataforma AS
SELECT g.platform, f.ledger_fresco_at
  FROM (VALUES ('amazon_mx'::platform, 'amazon'::text),
               ('amazon_us'::platform, 'amazon'::text),
               ('meli'::platform, 'meli'::text)) g(platform, grupo)
  LEFT JOIN LATERAL (
        SELECT c.max_created_at AS ledger_fresco_at
          FROM ledger_copia c
          JOIN ingest_run i ON i.id = c.ingest_run_id
         WHERE c.grupo = g.grupo AND i.ok
         ORDER BY i.started_at DESC, i.id DESC
         LIMIT 1
  ) f ON true;

COMMENT ON VIEW v_margen_fresco_plataforma IS
  'VENTAS 01 A2.1a (0118): frescura por plataforma = max_created_at de la '
  'ultima corrida ok del grupo contable (amazon o meli) en ledger_copia. '
  'La leen las tres vistas de margen.';

GRANT SELECT ON v_margen_fresco_plataforma
    TO app_read, app_ingest, app_decide, app_admin;

-- v_ledger_cargo: lee lo vigente e incluye las reversas; sin filtro de fee_estimate.
CREATE OR REPLACE VIEW v_ledger_cargo AS
SELECT l.id, l.platform, l.kind, l.event_date, l.observed_at, l.order_id,
       l.product_id, l.quantity, l.amount, l.amount_currency, l.item_price,
       l.item_tax, l.shipping_price, l.shipping_tax, l.fee_type,
       l.source_event_id, l.ingest_run_id
  FROM v_ledger_vigente l
 WHERE l.kind IN ('fee', 'refund', 'withholding');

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

CREATE VIEW v_margen_producto_cuenta AS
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
), prod AS (
    SELECT l.platform, l.product_id,
           sum(l.venta::numeric) AS venta_total,
           sum(l.venta::numeric) FILTER (WHERE l.cubierta) AS venta_cubierta,
           sum(l.base::numeric) FILTER (WHERE l.cubierta) AS base_cubierta,
           COALESCE(sum(l.costo_historico) FILTER (WHERE l.cubierta), 0::numeric) AS cogs,
           sum(l.venta::numeric) FILTER (WHERE l.cubierta_vigente) AS venta_cubierta_vigente,
           sum(l.base::numeric) FILTER (WHERE l.cubierta_vigente) AS base_cubierta_vigente,
           COALESCE(sum(l.costo_vigente) FILTER (WHERE l.cubierta_vigente), 0::numeric)
             AS cogs_vigente,
           COALESCE(sum(l.cargos), 0::numeric) AS cargos_con_orden,
           COALESCE(sum(l.cargos_vigente), 0::numeric) AS cargos_con_orden_vigente,
           COALESCE(sum(l.cargos_sin_tipo) FILTER (WHERE l.cubierta), 0::numeric)
             AS fees_producto,
           COALESCE(sum(l.cargos_sin_tipo) FILTER (WHERE l.cubierta_vigente), 0::numeric)
             AS fees_vigente,
           COALESCE(sum(l.cargos_sin_tipo) FILTER (WHERE oh.order_id IS NOT NULL),
                    0::numeric) AS fees_familia,
           max(l.monedas) FILTER (WHERE l.cubierta) AS max_monedas_cp,
           max(l.monedas) FILTER (WHERE l.cubierta_vigente) AS max_monedas_cpv,
           max(oh.n_monedas_orden) AS n_monedas_orden,
           max(ov.n_monedas_orden) AS n_monedas_orden_vigente,
           count(DISTINCT l.moneda) AS n_monedas,
           max(l.moneda) AS moneda_unica,
           max(l.monedas) FILTER (WHERE oh.order_id IS NOT NULL) AS max_monedas_fam_h,
           max(l.monedas) FILTER (WHERE ov.order_id IS NOT NULL) AS max_monedas_fam_v,
           count(DISTINCT l.event_date) AS dias_con_venta
      FROM lineas l
      LEFT JOIN ordenes_h oh ON oh.platform = l.platform AND oh.order_id = l.order_id
      LEFT JOIN ordenes_v ov ON ov.platform = l.platform AND ov.order_id = l.order_id
     GROUP BY l.platform, l.product_id
), der AS (
    SELECT p.platform, p.product_id,
           p.venta_total, p.venta_cubierta, p.base_cubierta, p.cogs,
           p.venta_cubierta_vigente, p.base_cubierta_vigente, p.cogs_vigente,
           p.cargos_con_orden, p.cargos_con_orden_vigente,
           p.fees_producto, p.fees_vigente, p.fees_familia,
           p.max_monedas_cp, p.max_monedas_cpv,
           p.n_monedas_orden, p.n_monedas_orden_vigente,
           p.n_monedas, p.moneda_unica, p.dias_con_venta,
           CASE WHEN p.venta_total > 0::numeric
                THEN COALESCE(p.venta_cubierta, 0::numeric) / p.venta_total
                ELSE NULL::numeric END AS cobertura,
           CASE WHEN p.venta_total > 0::numeric
                THEN COALESCE(p.venta_cubierta_vigente, 0::numeric) / p.venta_total
                ELSE NULL::numeric END AS cobertura_vigente,
           COALESCE(pl.monto_sin_orden, 0::numeric) AS monto_sin_orden,
           COALESCE(pl.fees_sin_tipo, 0::bigint) AS p_fees_sin_tipo,
           COALESCE(pl.n_monedas, 0::bigint) AS p_n_monedas,
           pl.moneda AS p_moneda,
           vp.venta_total AS vp_venta_total,
           vp.n_monedas AS vp_n_monedas,
           COALESCE(pl.monto_sin_orden, 0::numeric) * COALESCE(p.venta_cubierta, 0::numeric)
             / NULLIF(vp.venta_total, 0::numeric) AS cargos_sin_orden,
           COALESCE(p.fees_producto, 0::numeric)
             + COALESCE(pl.fees_sin_tipo, 0::bigint)::numeric AS fees_sin_tipo,
           CASE WHEN p.n_monedas = 1 THEN p.moneda_unica ELSE NULL::currency END AS moneda,
           CASE WHEN p.n_monedas <> 1 THEN NULL::currency
                WHEN COALESCE(p.max_monedas_fam_h, 0) > 1 THEN NULL::currency
                ELSE p.moneda_unica END AS moneda_familia,
           CASE WHEN p.n_monedas <> 1 THEN NULL::currency
                WHEN COALESCE(p.max_monedas_fam_v, 0) > 1 THEN NULL::currency
                ELSE p.moneda_unica END AS moneda_familia_vigente,
           fr.ledger_fresco_at
      FROM prod p
      JOIN venta_plataforma vp ON vp.platform = p.platform
      LEFT JOIN plataforma pl ON pl.platform = p.platform
      JOIN v_margen_fresco_plataforma fr ON fr.platform = p.platform
), calc AS (
    SELECT d.*,
           CASE WHEN d.n_monedas = 1
                 AND COALESCE(d.max_monedas_cp, 0) <= 1
                 AND d.p_n_monedas <= 1
                 AND (d.p_moneda IS NULL OR d.p_moneda = d.moneda_unica::text)
                 AND d.fees_sin_tipo = 0
                 AND d.vp_n_monedas <= 1
                THEN margen_sobre_base_pct(
                    d.venta_cubierta + d.cargos_con_orden
                    + d.monto_sin_orden * d.venta_cubierta
                      / NULLIF(d.vp_venta_total, 0::numeric)
                    - d.cogs,
                    d.base_cubierta, d.cobertura)
           END AS margen_neto_sin_dias,
           CASE WHEN d.n_monedas = 1
                 AND COALESCE(d.max_monedas_cpv, 0) <= 1
                 AND d.p_n_monedas <= 1
                 AND (d.p_moneda IS NULL OR d.p_moneda = d.moneda_unica::text)
                 AND d.fees_vigente + COALESCE(d.p_fees_sin_tipo, 0::numeric) = 0
                 AND d.vp_n_monedas <= 1
                THEN margen_sobre_base_pct(
                    d.venta_cubierta_vigente + d.cargos_con_orden_vigente
                    + d.monto_sin_orden * d.venta_cubierta_vigente
                      / NULLIF(d.vp_venta_total, 0::numeric)
                    - d.cogs_vigente,
                    d.base_cubierta_vigente, d.cobertura_vigente)
           END AS margen_vigente_sin_dias
      FROM der d
)
SELECT c.*,
       c.margen_neto_sin_dias IS NOT NULL AS integridad_ok,
       (SELECT ventana.desde FROM ventana) AS ventana_desde,
       (SELECT ventana.hasta FROM ventana) AS ventana_hasta
  FROM calc c;

COMMENT ON VIEW v_margen_producto_cuenta IS
  'VENTAS 01 A2.1a (0118): cuenta interna por producto y ventana fija, comun '
  'a v_margen_producto, v_economia_producto y v_margen_familia. Agrega '
  'v_margen_linea sin volver a prorratear; integridad_ok es el margen '
  'historico sin el minimo de dias (para la muestra) y margen_neto_sin_dias '
  'es el mismo numero de la cuenta sobre la base.';

GRANT SELECT ON v_margen_producto_cuenta
    TO app_read, app_ingest, app_decide, app_admin;

-- v_target_margen_plataforma lee v_margen_linea, la funcion y la frescura.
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
        WHEN a.dias_con_venta < 60 THEN NULL::numeric
        ELSE margen_sobre_base_pct(
            a.venta_cubierta + COALESCE(a.monto_con_orden, 0::numeric)
            + COALESCE(cs.monto, 0::numeric) * (a.venta_cubierta / NULLIF(a.venta_total, 0))
            - COALESCE(a.cogs_conocido, 0::numeric),
            a.base_cubierta,
            CASE WHEN a.venta_total > 0::numeric
                 THEN a.venta_cubierta / a.venta_total ELSE NULL::numeric END)
    END AS margen_neto_pct,
    fr.ledger_fresco_at,
    CASE WHEN a.n_monedas = 1 THEN a.moneda_unica ELSE NULL::currency END AS moneda,
    COALESCE(a.cogs_vigente, 0::numeric) AS cogs_vigente,
    CASE WHEN a.venta_total > 0::numeric
         THEN a.venta_cubierta_vigente / a.venta_total ELSE NULL::numeric END AS cobertura_vigente,
    CASE
        WHEN a.n_monedas <> 1 THEN NULL::numeric
        WHEN COALESCE(a.max_monedas_v, 0) > 1 THEN NULL::numeric
        WHEN COALESCE(cs.n_monedas, 0) > 1 THEN NULL::numeric
        WHEN cs.moneda IS NOT NULL AND cs.moneda <> a.moneda_unica::text THEN NULL::numeric
        WHEN (COALESCE(ov.fees_sin_tipo, 0) + COALESCE(cs.fees_sin_tipo, 0)) > 0 THEN NULL::numeric
        WHEN a.dias_con_venta < 60 THEN NULL::numeric
        ELSE margen_sobre_base_pct(
            a.venta_cubierta_vigente + COALESCE(a.monto_con_orden_vigente, 0::numeric)
            + COALESCE(cs.monto, 0::numeric)
              * (a.venta_cubierta_vigente / NULLIF(a.venta_total, 0))
            - COALESCE(a.cogs_vigente, 0::numeric),
            a.base_cubierta_vigente,
            CASE WHEN a.venta_total > 0::numeric
                 THEN a.venta_cubierta_vigente / a.venta_total ELSE NULL::numeric END)
    END AS margen_vigente_pct
  FROM ag a
  JOIN v_margen_fresco_plataforma fr ON fr.platform = a.platform
  LEFT JOIN ordenes_h oh ON oh.platform = a.platform
  LEFT JOIN ordenes_v ov ON ov.platform = a.platform
  LEFT JOIN cargos_sin_orden cs ON cs.platform = a.platform;

-- v_margen_producto lee v_margen_producto_cuenta.
CREATE OR REPLACE VIEW v_margen_producto AS
SELECT c.platform, c.product_id, c.ventana_desde, c.ventana_hasta,
       c.venta_total, c.venta_cubierta, c.cargos_con_orden, c.cargos_sin_orden,
       c.cogs, c.cobertura, c.dias_con_venta, c.fees_sin_tipo,
       CASE WHEN c.dias_con_venta >= 30
            THEN c.margen_neto_sin_dias END AS margen_neto_pct,
       c.ledger_fresco_at, c.moneda, c.cogs_vigente, c.cobertura_vigente,
       CASE WHEN c.dias_con_venta >= 30
            THEN c.margen_vigente_sin_dias END AS margen_vigente_pct
  FROM v_margen_producto_cuenta c;

-- v_margen_familia lee v_margen_producto_cuenta, la funcion y la frescura.
CREATE OR REPLACE VIEW v_margen_familia AS
WITH ventana AS (
    SELECT DATE '2026-02-20' AS desde, (now() AT TIME ZONE 'UTC')::date - 15 AS hasta
), lineas AS (
    SELECT l.platform, l.product_id, l.event_date
      FROM v_margen_linea l CROSS JOIN ventana v
     WHERE l.product_id IS NOT NULL
       AND l.event_date >= v.desde AND l.event_date < v.hasta
), ramas AS (
    SELECT pf.familia_id, c.platform, c.venta_total, c.venta_cubierta, c.cogs,
           c.venta_cubierta_vigente, c.cogs_vigente,
           c.base_cubierta, c.base_cubierta_vigente,
           c.cargos_con_orden, c.cargos_con_orden_vigente,
           c.fees_familia, c.fees_vigente,
           c.moneda_familia, c.moneda_familia_vigente,
           c.n_monedas_orden, c.n_monedas_orden_vigente,
           c.p_fees_sin_tipo, c.p_n_monedas, c.p_moneda,
           c.monto_sin_orden, c.vp_venta_total, c.vp_n_monedas
      FROM v_margen_producto_cuenta c
      JOIN producto_familia pf
        ON pf.platform = c.platform AND pf.product_id = c.product_id
    UNION ALL
    SELECT f.padre_id AS familia_id, c.platform, c.venta_total, c.venta_cubierta,
           c.cogs, c.venta_cubierta_vigente, c.cogs_vigente,
           c.base_cubierta, c.base_cubierta_vigente,
           c.cargos_con_orden, c.cargos_con_orden_vigente,
           c.fees_familia, c.fees_vigente,
           c.moneda_familia, c.moneda_familia_vigente,
           c.n_monedas_orden, c.n_monedas_orden_vigente,
           c.p_fees_sin_tipo, c.p_n_monedas, c.p_moneda,
           c.monto_sin_orden, c.vp_venta_total, c.vp_n_monedas
      FROM v_margen_producto_cuenta c
      JOIN producto_familia pf
        ON pf.platform = c.platform AND pf.product_id = c.product_id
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
           sum(r.fees_familia) AS fees_sin_tipo,
           sum(r.fees_vigente) AS fees_sin_tipo_vigente,
           count(DISTINCT r.moneda_familia) AS n_monedas,
           count(*) FILTER (WHERE r.moneda_familia IS NULL) AS sin_moneda,
           count(DISTINCT r.moneda_familia_vigente) AS n_monedas_vigente,
           count(*) FILTER (WHERE r.moneda_familia_vigente IS NULL) AS sin_moneda_vigente,
           max(r.moneda_familia) AS moneda_max,
           max(r.n_monedas_orden) AS n_monedas_orden,
           max(r.n_monedas_orden_vigente) AS n_monedas_orden_vigente,
           max(r.p_fees_sin_tipo) AS p_fees_sin_tipo,
           max(r.p_n_monedas) AS p_n_monedas,
           max(r.p_moneda) AS p_moneda,
           max(r.monto_sin_orden) AS monto_sin_orden,
           max(r.vp_venta_total) AS vp_venta_total,
           max(r.vp_n_monedas) AS vp_n_monedas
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
), calc AS (
    SELECT a.*,
           COALESCE(a.monto_sin_orden, 0::numeric) * COALESCE(a.venta_cubierta, 0::numeric)
             / NULLIF(a.vp_venta_total, 0::numeric) AS cargos_sin_orden,
           CASE WHEN a.venta_total > 0::numeric
                THEN COALESCE(a.venta_cubierta, 0::numeric) / a.venta_total
                ELSE NULL::numeric END AS cobertura,
           CASE WHEN a.venta_total > 0::numeric
                THEN COALESCE(a.venta_cubierta_vigente, 0::numeric) / a.venta_total
                ELSE NULL::numeric END AS cobertura_vigente
      FROM ag a
)
SELECT c.platform,
    c.familia_id,
    f.padre_id,
    (SELECT ventana.desde FROM ventana) AS ventana_desde,
    (SELECT ventana.hasta FROM ventana) AS ventana_hasta,
    c.venta_total,
    c.venta_cubierta,
    c.cargos_con_orden,
    c.cargos_sin_orden,
    c.cogs,
    c.cobertura,
    d.dias_con_venta,
    c.fees_sin_tipo + COALESCE(c.p_fees_sin_tipo, 0::bigint)::numeric AS fees_sin_tipo,
    CASE
        WHEN c.n_monedas <> 1 OR c.sin_moneda > 0 THEN NULL::numeric
        WHEN (c.fees_sin_tipo + COALESCE(c.p_fees_sin_tipo, 0::bigint)::numeric) > 0
          THEN NULL::numeric
        WHEN c.n_monedas_orden > 1 THEN NULL::numeric
        WHEN COALESCE(c.p_n_monedas, 0::bigint) > 1 THEN NULL::numeric
        WHEN c.p_moneda IS NOT NULL AND c.p_moneda <> c.moneda_max::text THEN NULL::numeric
        WHEN c.vp_n_monedas > 1 THEN NULL::numeric
        WHEN d.dias_con_venta < 30 THEN NULL::numeric
        ELSE margen_sobre_base_pct(
            c.venta_cubierta + c.cargos_con_orden
            + COALESCE(c.monto_sin_orden, 0::numeric) * c.venta_cubierta
              / NULLIF(c.vp_venta_total, 0::numeric)
            - c.cogs,
            c.base_cubierta, c.cobertura)
    END AS margen_neto_pct,
    fr.ledger_fresco_at,
    CASE WHEN c.n_monedas = 1 AND c.sin_moneda = 0
         THEN c.moneda_max ELSE NULL::currency END AS moneda,
    c.cogs_vigente,
    c.cobertura_vigente,
    CASE
        WHEN c.n_monedas_vigente <> 1 OR c.sin_moneda_vigente > 0 THEN NULL::numeric
        WHEN (c.fees_sin_tipo_vigente
              + COALESCE(c.p_fees_sin_tipo, 0::bigint)::numeric) > 0 THEN NULL::numeric
        WHEN c.n_monedas_orden_vigente > 1 THEN NULL::numeric
        WHEN COALESCE(c.p_n_monedas, 0::bigint) > 1 THEN NULL::numeric
        WHEN c.p_moneda IS NOT NULL AND c.p_moneda <> c.moneda_max::text THEN NULL::numeric
        WHEN c.vp_n_monedas > 1 THEN NULL::numeric
        WHEN d.dias_con_venta < 30 THEN NULL::numeric
        ELSE margen_sobre_base_pct(
            c.venta_cubierta_vigente + c.cargos_con_orden_vigente
            + COALESCE(c.monto_sin_orden, 0::numeric) * c.venta_cubierta_vigente
              / NULLIF(c.vp_venta_total, 0::numeric)
            - c.cogs_vigente,
            c.base_cubierta_vigente, c.cobertura_vigente)
    END AS margen_vigente_pct
  FROM calc c
  JOIN dias_fam d ON d.familia_id = c.familia_id
  JOIN familia f ON f.id = c.familia_id
  JOIN v_margen_fresco_plataforma fr ON fr.platform = c.platform;

-- v_economia_producto sale de v_margen_producto y su cuenta comun.
CREATE OR REPLACE VIEW v_economia_producto AS
SELECT m.platform, m.product_id, m.ventana_desde, m.ventana_hasta,
       m.venta_total, m.venta_cubierta, m.cargos_con_orden, m.cargos_sin_orden,
       m.cogs, m.cobertura, m.dias_con_venta, m.fees_sin_tipo,
       m.margen_neto_pct, m.ledger_fresco_at, m.moneda,
       c.integridad_ok,
       c.integridad_ok AND m.dias_con_venta BETWEEN 1 AND 29 AS muestra_limitada,
       CASE WHEN c.integridad_ok AND m.dias_con_venta BETWEEN 1 AND 29
            THEN m.venta_total END AS muestra_venta,
       CASE WHEN c.integridad_ok AND m.dias_con_venta BETWEEN 1 AND 29
            THEN c.margen_neto_sin_dias END AS muestra_margen_neto_pct
  FROM v_margen_producto m
  JOIN v_margen_producto_cuenta c
    ON c.platform = m.platform AND c.product_id = m.product_id;

-- Las cuatro vistas que solo cambian de tabla: ledger_event -> v_ledger_vigente.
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
        v_nueva := regexp_replace(v_def, '\mledger_event\M', 'v_ledger_vigente', 'g');
        IF v_nueva = v_def THEN
            RAISE EXCEPTION '0118: % no menciona ledger_event', v_vista;
        END IF;
        EXECUTE format('CREATE OR REPLACE VIEW public.%I AS %s', v_vista, v_nueva);
    END LOOP;
END $$;

-- v_margen_plataforma: sin lectores en app/ ni tools/.
DROP VIEW v_margen_plataforma;

-- Paso 4 del plan: metas de las vistas nuevas dentro de rango.
DO $$
DECLARE
    v_mx numeric;
    v_us numeric;
BEGIN
    IF NOT EXISTS (SELECT 1 FROM ledger_event) THEN
        RETURN;
    END IF;
    SELECT margen_vigente_pct INTO v_mx
      FROM v_target_margen_plataforma WHERE platform = 'amazon_mx';
    SELECT margen_vigente_pct INTO v_us
      FROM v_target_margen_plataforma WHERE platform = 'amazon_us';
    IF v_mx IS NULL OR v_us IS NULL THEN
        RAISE EXCEPTION '0118: falta margen vigente de plataforma (mx=%, us=%)', v_mx, v_us;
    END IF;
    IF v_mx * 0.5 < 30 OR v_mx * 0.5 > 33 THEN
        RAISE EXCEPTION '0118: meta de amazon_mx fuera de 30 a 33: %', v_mx * 0.5;
    END IF;
    IF v_us * 0.60 < 37 OR v_us * 0.60 > 39 THEN
        RAISE EXCEPTION '0118: meta de amazon_us fuera de 37 a 39: %', v_us * 0.60;
    END IF;
END $$;

-- Paso 5 del plan: configuracion vigente completa con US en 0.60.
INSERT INTO config_version (label, settings)
SELECT 'VENTAS 01 A2: cuenta nueva y ads_target_fraccion_margen_amazon_us 0.8 -> 0.60',
       settings || '{"ads_target_fraccion_margen_amazon_us": "0.60"}'::jsonb
  FROM config_version
 WHERE EXISTS (SELECT 1 FROM ledger_event)
 ORDER BY id DESC LIMIT 1;
