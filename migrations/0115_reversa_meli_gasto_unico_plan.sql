-- Reversa de 0115: vuelve a la definicion y al comentario de 0114 (lenta: recorre
-- v_metric_latest entera). Las filas son las mismas. Re-runnable.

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
  FROM v_metric_latest m
  JOIN ad_entity e
    ON e.id = m.ad_entity_id AND e.platform = 'meli' AND e.kind = 'campaign'
 WHERE NOT EXISTS (
       SELECT 1
         FROM v_meli_ads_campana_latest a
        WHERE a.campaign_id = e.external_id AND a.metric_date = m.metric_date
 );

COMMENT ON VIEW v_meli_campana_dia IS
  'MELI FIXES 02 2.4 (0114): unico dueno de la regla de gasto de anuncios de '
  'Mercado Libre por campana y dia. api = meli_ads_campana_obs (corridas ok, '
  'ultima observacion); contabilidad = ads_metric_observation solo donde la API '
  'no tiene fila. La fila que gana lo hace completa: no se mezclan columnas. '
  'orders queda nulo en filas de la API (la API da unidades, no ordenes).';

GRANT SELECT ON v_meli_campana_dia TO app_read;

DO $$
BEGIN
    IF NOT has_table_privilege('app_read', 'v_meli_campana_dia', 'SELECT') THEN
        RAISE EXCEPTION '0115 reversa: app_read no puede leer v_meli_campana_dia';
    END IF;
END $$;
