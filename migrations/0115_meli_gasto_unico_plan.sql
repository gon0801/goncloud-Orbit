-- sonda-aplicada: SELECT coalesce(obj_description(to_regclass('public.v_meli_campana_dia'), 'pg_class') LIKE '%(0115)%', false)
-- 0115 (MELI FIXES 02 2.4): misma v_meli_campana_dia de 0114, otro plan.
--
-- La rama de contabilidad de 0114 unia v_metric_latest (DISTINCT ON sobre
-- todas las plataformas) con ad_entity por fuera. Con 1 fila estimada de meli,
-- PostgreSQL la recorria entera una vez por campana: max_metric_date de meli
-- paso de 1 ms a 7.7 s en produccion. Aqui el filtro de meli/campana entra al
-- DISTINCT ON. ad_entity_id es parte de su clave, asi que las filas no cambian.
-- El DISTINCT ON repite el de v_metric_latest (0001): si esa vista cambia de
-- regla, esta tambien.
--
-- Sin BEGIN/COMMIT (ver 0114). Re-runnable. Reversa:
-- 0115_reversa_meli_gasto_unico_plan.sql.

CREATE OR REPLACE VIEW v_meli_campana_dia AS
SELECT e.id AS ad_entity_id,
       o.metric_date,
       o.cost,
       o.total_amount AS ad_revenue,
       o.prints::bigint AS impressions,
       o.clicks::bigint AS clicks,
       NULL::integer AS orders,
       o.observed_at,
       o.ingest_run_id,
       'api'::text AS fuente
  FROM v_meli_ads_campana_latest o
  JOIN ad_entity e
    ON e.platform = 'meli' AND e.kind = 'campaign' AND e.external_id = o.campaign_id
UNION ALL
SELECT m.ad_entity_id,
       m.metric_date,
       m.cost,
       m.ad_revenue,
       m.impressions,
       m.clicks,
       m.orders,
       m.observed_at,
       m.ingest_run_id,
       'contabilidad'::text
  FROM (
       SELECT DISTINCT ON (o.ad_entity_id, o.metric_date) o.*, e.external_id
         FROM ads_metric_observation o
         JOIN ad_entity e
           ON e.id = o.ad_entity_id AND e.platform = 'meli' AND e.kind = 'campaign'
        ORDER BY o.ad_entity_id, o.metric_date, o.observed_at DESC
       ) m
 WHERE NOT EXISTS (
       SELECT 1
         FROM v_meli_ads_campana_latest a
        WHERE a.campaign_id = m.external_id AND a.metric_date = m.metric_date
 );

COMMENT ON VIEW v_meli_campana_dia IS
  'MELI FIXES 02 2.4 (0115): unico dueno de la regla de gasto de anuncios de '
  'Mercado Libre por campana y dia. api = meli_ads_campana_obs (corridas ok, '
  'ultima observacion); contabilidad = ads_metric_observation solo donde la API '
  'no tiene fila. La fila que gana lo hace completa: no se mezclan columnas. '
  'orders queda nulo en filas de la API (la API da unidades, no ordenes).';

GRANT SELECT ON v_meli_campana_dia TO app_read;

DO $$
BEGIN
    IF NOT has_table_privilege('app_read', 'v_meli_campana_dia', 'SELECT') THEN
        RAISE EXCEPTION '0115: app_read no puede leer v_meli_campana_dia';
    END IF;
END $$;
