-- ---------------------------------------------------------------------------
-- REVERSA DE LA MIGRACION 0106 (MELI ADS 01, propuestas de Mercado Libre Ads).
--
-- Guarda Regla 5: la reversa JAMAS borra historia util.
--   - Aborta si existe alguna propuesta `modo = 'live'`: hay propuestas vivas
--     que el operador esta revisando.
--   - Aborta si existe alguna evaluacion `modo = 'live'`: hay decisiones
--     auditadas que se perderian al borrar la tabla.
--
-- Si no hay datos live:
--   1) `DROP VIEW` de las cuatro vistas (idempotente);
--   2) `DROP TABLE` de las seis tablas (triggers e indices caen con ellas);
--   3) `DROP FUNCTION` de las tres funciones de sello de propuestas.
--
-- NO se aplica en el despliegue normal: la corre tools/despliegue/rollback.sh
-- en una sola transaccion (psql -1). Re-runnable (IF EXISTS / to_regclass).
-- ---------------------------------------------------------------------------

DO $$
BEGIN
    IF to_regclass('public.meli_ads_propuesta') IS NOT NULL THEN
        IF EXISTS (SELECT 1 FROM meli_ads_propuesta WHERE modo = 'live') THEN
            RAISE EXCEPTION
                '0106 reversa: hay propuestas live en meli_ads_propuesta; '
                'borrarlas perderia la historia de lo propuesto (regla 5)';
        END IF;
    END IF;
    IF to_regclass('public.meli_ads_evaluacion') IS NOT NULL THEN
        IF EXISTS (SELECT 1 FROM meli_ads_evaluacion WHERE modo = 'live') THEN
            RAISE EXCEPTION
                '0106 reversa: hay evaluaciones live en meli_ads_evaluacion; '
                'borrarlas perderia la auditoria de decisiones (regla 5)';
        END IF;
    END IF;
END $$;

DROP VIEW IF EXISTS v_meli_ads_anuncio_estado_actual;
DROP VIEW IF EXISTS v_meli_ads_campana_estado_actual;
DROP VIEW IF EXISTS v_meli_ads_anuncio_latest;
DROP VIEW IF EXISTS v_meli_ads_campana_latest;

DROP TABLE IF EXISTS meli_ads_propuesta;
DROP TABLE IF EXISTS meli_ads_evaluacion;
DROP TABLE IF EXISTS meli_ads_anuncio_estado_obs;
DROP TABLE IF EXISTS meli_ads_campana_estado_obs;
DROP TABLE IF EXISTS meli_ads_anuncio_obs;
DROP TABLE IF EXISTS meli_ads_campana_obs;

DROP FUNCTION IF EXISTS meli_ads_propuesta_alta_descarte();
DROP FUNCTION IF EXISTS meli_ads_propuesta_prohibir_borrado();
DROP FUNCTION IF EXISTS meli_ads_propuesta_transicion();
