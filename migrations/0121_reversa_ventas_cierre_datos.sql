-- ---------------------------------------------------------------------------
-- REVERSA DE LA MIGRACION 0121 (VENTAS cierre, puntos 12, 1 y 4).
--
-- Devuelve v_target_margen_plataforma a su texto de 0118 (guardas de dias de
-- 60) con su comentario de 0016; v_economia_producto a su texto de 0118
-- (margen historico) con su comentario de 0021; y ledger_solo_reatribuye a su
-- texto de 0085, con su comentario y el EXECUTE para PUBLIC.
--
-- CONSERVA el CHECK ampliado de ledger_reatribucion, las ligas ya hechas y su
-- auditoria (mismo criterio que la reversa de la 0120): por eso la ida se
-- puede volver a aplicar encima de esta reversa. Conserva datos, columnas y
-- permisos de las vistas.
--
-- NO se aplica en el despliegue normal: la corre tools/despliegue/rollback.sh
-- en una sola transaccion (psql -1). No re-runnable.
-- ---------------------------------------------------------------------------

DO $$
BEGIN
    IF to_regclass('public.v_target_margen_plataforma') IS NULL
       OR to_regclass('public.v_economia_producto') IS NULL
       OR to_regprocedure('public.ledger_solo_reatribuye()') IS NULL THEN
        RAISE EXCEPTION '0121 reversa: faltan las vistas o la funcion del trigger';
    END IF;
END $$;

-- v_target_margen_plataforma: texto de 0118, con las dos guardas de dias.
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

COMMENT ON VIEW v_target_margen_plataforma IS
  'ORBIT 06 2.3 (spec 2026-09-03-target-margen-plataforma-design.md §3, '
  'formula literal adjudicada §10.bis 2026-09-04): margen neto % por '
  'plataforma sobre la ventana [D-105, D-15) con hoy = CURRENT_DATE UTC — '
  '15 dias de maduracion (regla 6) y 90 de historia. venta_cubierta = SUM de '
  'ventas CON costo (misma moneda, sin FX ni relleno); cobertura = POR MONTO '
  '(cubierta/total); cargos_con_orden = fee/refund/withholding no-ads con '
  'order_id de venta CUBIERTA (sin filtro de fecha propio); '
  'cargos_sin_orden = los de plataforma sin order_id en ventana, '
  'PRORRATEADOS por cobertura dentro del margen; fee_type NULL cuenta en '
  'fees_sin_tipo (contado sobre EXACTAMENTE los cargos que se suman, no '
  'solo los de la ventana). Los cargos deben venir en UNA moneda y ser '
  'la misma de las ventas, o el margen es NULL (regla 4). margen = 100 x '
  '(cubierta + con_orden + sin_orden x '
  'cobertura - cogs) / cubierta, SIN redondear; NULL ante cualquier '
  'condicion §5 (mezcla, fees_sin_tipo > 0, cobertura < 0.95, dias < 60, '
  'cubierta <= 0). ISR retenido como costo: decision consciente. '
  'observed_at solo avanza con filas nuevas. La evidencia auditada es el '
  'freeze de ventana_desde/hasta, no esta vista. La vista SOLO MIDE: '
  'fraccion, banda y paso viven en goals.resuelve_target_margen; el ciclo '
  'la lee UNA vez por ciclo en TX2.';

-- v_economia_producto: texto de 0118 (lectura del historico).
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

COMMENT ON VIEW v_economia_producto IS
  'ORBIT 19 B.2 (politica 0.4 §5/§7, D1/D4): economia observada por '
  'PRODUCTO sobre la ventana madura [2026-02-20, D-15) UTC. Las columnas '
  'maduras son SELECT directo de v_margen_producto (0018 INTACTA, un numero '
  'una fuente). La muestra limitada replica el motor de 0018 sin el guard '
  'de 30 dias (ADR B.2-1): integridad_ok exige moneda unica en '
  'ventas/cargos/denominadores, fees_sin_tipo = 0, cobertura >= 0.95 y '
  'venta cubierta > 0; muestra_limitada = integridad_ok AND dias_con_venta '
  'BETWEEN 1 AND 29, y solo entonces muestra_venta/muestra_margen_neto_pct '
  'se publican (regla 3: NULL, jamas 0). D4: la muestra NO entra al sort '
  'D1 ni a ningun target automatico; es solo lectura para la UI. Grano '
  '(platform, product_id): dos listings del mismo producto comparten la '
  'fila y el total financiero NO se duplica (ADR B.2-2). Dinero NUMERIC '
  'por moneda de la fila; MX/US jamas se mezclan.';

-- ledger_solo_reatribuye: texto de 0085 (sin NULL -> producto). El CHECK
-- ampliado, las ligas y la auditoria se conservan.
CREATE OR REPLACE FUNCTION public.ledger_solo_reatribuye() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
DECLARE
    v_ingest_run_id BIGINT;
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION
            'ledger_event es append-only: una venta se reatribuye, no se borra'
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF OLD.kind <> 'sale'
       OR OLD.platform NOT IN ('amazon_mx', 'amazon_us')
       OR OLD.product_id IS NULL
       OR NEW.product_id IS NULL
       OR NEW.product_id = OLD.product_id
       OR (to_jsonb(NEW) - 'product_id') IS DISTINCT FROM (to_jsonb(OLD) - 'product_id') THEN
        RAISE EXCEPTION
            'ledger_event: solo se reatribuye product_id de una venta de Amazon,'
            ' de un producto a otro producto'
            USING ERRCODE = 'restrict_violation';
    END IF;
    v_ingest_run_id := nullif(current_setting('orbit.ingest_run_id', true), '')::bigint;
    INSERT INTO public.ledger_reatribucion
        (ledger_event_id, product_antes, product_despues, ingest_run_id)
    VALUES (OLD.id, OLD.product_id, NEW.product_id, v_ingest_run_id);
    RETURN NEW;
END;
$$;

ALTER FUNCTION public.ledger_solo_reatribuye() OWNER TO app_admin;

COMMENT ON FUNCTION public.ledger_solo_reatribuye() IS
  'ARREGLOS 01 Y (H-H4): unico UPDATE admitido en ledger_event (product_id de '
  'una venta de Amazon, de un producto a otro). Escribe la auditoria en '
  'public.ledger_reatribucion. SECURITY DEFINER de app_admin: app_ingest '
  'dispara el trigger sin INSERT directo sobre la auditoria.';

-- Privilegio previo de la funcion (0085): EXECUTE para PUBLIC.
GRANT EXECUTE ON FUNCTION public.ledger_solo_reatribuye() TO PUBLIC;

COMMENT ON FUNCTION prohibir_mutacion IS
  'Regla 5, hecha cumplir a nivel de motor. La diferencia entre una regla '
  'escrita en un documento -que el repo viejo YA TENIA y no sirvio de nada- y '
  'una que la base hace cumplir aunque el que escriba tenga todos los '
  'permisos. Excepciones deliberadas (documentadas en su tabla): ingest_run, '
  'optimizer_cycle, decision_application, ad_entity_state, ads_optimizer_goal, '
  'ads_optimizer_lock, harvest_job, apply_quota_state, catalogo. sku_cost '
  'tiene su propio candado, mas estrecho: sku_cost_solo_cierra_vigencia. '
  'ledger_event tambien: ledger_solo_reatribuye solo corrige product_id de una '
  'venta de Amazon, de un producto a otro, y audita en ledger_reatribucion.';
