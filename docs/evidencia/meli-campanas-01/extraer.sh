#!/usr/bin/env bash
# Regenera los CSV que leen prototipo.py y asignacion.py, solo lectura (orbit_read).
# Uso: bash docs/evidencia/meli-campanas-01/extraer.sh   (desde la raiz del repo, con ssh goncloud)
# Los CSV quedan junto a este script y no se versionan (.gitignore): son datos de produccion.
set -euo pipefail
DIR=$(cd "$(dirname "$0")" && pwd)
psql_ro() { ssh goncloud 'docker exec -i orbit-db-1 psql -U orbit_read -d orbit -X -v ON_ERROR_STOP=1 --csv'; }

psql_ro > "$DIR/items.csv" <<'SQL'
WITH m AS (
  -- Igual que MELI ADS 01 (app/meli_ads/ciclo.py, _SQL_MARGENES tras #837): la ULTIMA fila S4 de
  -- cada publicacion; vale solo si esa fila esta `disponible` (nunca cae a una disponible vieja).
  SELECT DISTINCT ON (e.listing_id) e.listing_id, e.estado, e.contribucion_pct, e.contribucion
    FROM estimacion_escenario e
   WHERE e.platform='meli' AND e.canal='meli' AND e.formula_version='S4'
   ORDER BY e.listing_id, e.observed_at DESC, e.id DESC
), marg AS (
  SELECT l.external_id item_id, (m.estado='disponible') margen_ok,
         CASE WHEN m.estado='disponible' THEN m.contribucion_pct END margen_pct,
         CASE WHEN m.estado='disponible' THEN m.contribucion END contrib_mxn
    FROM m JOIN listing l ON l.id=m.listing_id AND l.platform='meli'
), led AS (
  SELECT l.external_id item_id, count(*) ordenes_90d, sum(le.amount) ventas_90d
    FROM ledger_event le JOIN ledger_event_atribucion a ON a.ledger_event_id=le.id AND a.platform='meli'
    JOIN listing l ON l.id=a.listing_id AND l.platform='meli'
   WHERE le.platform='meli' AND le.kind='sale' AND le.event_date >= current_date-90
   GROUP BY 1
), cat AS (
  SELECT DISTINCT ON (item_id) item_id, estado cat_estado, stock FROM meli_publicacion_observation ORDER BY item_id, observed_at DESC, id DESC
), ads AS (
  SELECT item_id, sum(cost) cost, sum(total_amount) ads_ventas, sum(direct_amount) directas, sum(clicks) clicks, sum(prints) prints,
         sum(units_quantity) ads_unidades, count(*) filter (where cost>0) dias_gasto, max(metric_date) filter (where cost>0) ultimo_gasto,
         string_agg(DISTINCT campaign_id, '|') campanas_hist
    FROM v_meli_ads_anuncio_latest GROUP BY 1
)
SELECT a.item_id, left(a.titulo,60) titulo, a.campaign_id, c.nombre campana, c.status camp_status, a.ad_status, a.recommended,
       ads.campanas_hist, ads.cost, ads.ads_ventas, ads.directas, ads.clicks, ads.prints, ads.ads_unidades, ads.dias_gasto, ads.ultimo_gasto,
       marg.margen_ok, marg.margen_pct, marg.contrib_mxn, led.ordenes_90d, led.ventas_90d, cat.cat_estado, cat.stock
  FROM v_meli_ads_anuncio_estado_actual a
  LEFT JOIN v_meli_ads_campana_estado_actual c USING (campaign_id)
  LEFT JOIN ads USING (item_id) LEFT JOIN marg USING (item_id) LEFT JOIN led USING (item_id) LEFT JOIN cat USING (item_id)
 ORDER BY ads.cost DESC NULLS LAST;
SQL

psql_ro > "$DIR/productos.csv" <<'SQL'
WITH led AS (
  SELECT a.listing_id, count(*) ordenes_63d, sum(le.amount) ventas_63d
    FROM ledger_event le JOIN ledger_event_atribucion a ON a.ledger_event_id=le.id AND a.platform='meli'
   WHERE le.platform='meli' AND le.kind='sale' AND le.event_date >= date '2026-09-30'
   GROUP BY 1
)
SELECT l.external_id item_id, l.product_id, p.odoo_sku, left(p.name,50) producto, led.ordenes_63d, led.ventas_63d
  FROM listing l LEFT JOIN product p ON p.id=l.product_id LEFT JOIN led ON led.listing_id=l.id
 WHERE l.platform='meli';
SQL

psql_ro > "$DIR/precios.csv" <<'SQL'
SELECT DISTINCT ON (item_id) item_id, precio, visitas FROM meli_publicacion_observation ORDER BY item_id, observed_at DESC, id DESC;
SQL
psql_ro > "$DIR/campanas.csv" <<'SQL'
-- 63 dias cerrados por campana: gasto, venta (total y directa), clics y presupuesto vigente.
SELECT c.campaign_id, c.nombre, c.status, c.strategy, c.budget, c.acos_target,
       count(l.*) dias, sum(l.cost) cost, sum(l.total_amount) ventas, sum(l.direct_amount) directas,
       sum(l.clicks) clicks, sum(l.units_quantity) unidades
  FROM v_meli_ads_campana_estado_actual c
  LEFT JOIN v_meli_ads_campana_latest l ON l.campaign_id = c.campaign_id AND l.metric_date >= date '2026-09-30'
 GROUP BY 1,2,3,4,5,6 ORDER BY 1;
SQL

psql_ro > "$DIR/semanas.csv" <<'SQL'
-- Gasto semanal y publicaciones con gasto (todas las campanas).
SELECT date_trunc('week', metric_date)::date semana, count(DISTINCT item_id) FILTER (WHERE cost > 0) items_con_gasto,
       sum(cost) cost, sum(total_amount) ventas
  FROM v_meli_ads_anuncio_latest WHERE metric_date >= date '2026-09-30' GROUP BY 1 ORDER BY 1;
SQL
psql_ro > "$DIR/diario.csv" <<'SQL'
-- Un dia por anuncio (ultima foto del dia): para medir clics por venta, clics por dia y tiempo a la primera venta.
SELECT item_id, metric_date, campaign_id, prints, clicks, cost, direct_units, indirect_units, direct_amount, indirect_amount
  FROM v_meli_ads_anuncio_latest ORDER BY item_id, metric_date;
SQL

psql_ro > "$DIR/ventas_hist.csv" <<'SQL'
-- Todas las ventas de Mercado Libre por publicacion y dia, desde que existe el ledger (2025-03-14).
SELECT l.external_id item_id, le.event_date, count(*) ordenes
  FROM ledger_event le JOIN ledger_event_atribucion a ON a.ledger_event_id=le.id AND a.platform='meli'
  JOIN listing l ON l.id=a.listing_id AND l.platform='meli'
 WHERE le.platform='meli' AND le.kind='sale' GROUP BY 1,2 ORDER BY 1,2;
SQL
echo "CSV regenerados en $DIR"
