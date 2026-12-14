-- ---------------------------------------------------------------------------
-- REVERSA DE LA MIGRACION 0112 (AUTO-05 presupuestos automaticos).
--
-- Restaura el esquema anterior a 0112:
--   * Borra la vista `v_presupuesto_lote_estado`, triggers y funciones de 0112.
--   * Quita `decision.presupuesto_lote_id`, `decision_unica_budget_lote` y
--     restaura `decision_unica_entidad_ciclo` original (incluyendo `budget`).
--   * Restaura `decision_sin_aplicar_motivo_check` a la lista previa de 0105.
--   * Borra las 4 tablas nuevas (`presupuesto_evaluacion`,
--     `presupuesto_reversa_autorizacion`, `presupuesto_lote`,
--     `presupuesto_autorizacion_total`).
--   * Revoca el grant de `ads_campana_config_observation` a `app_decide` SOLO
--     si `ubicacion_evaluacion` (AUTO-04) no existe, preservando permisos y
--     triggers de AUTO-04.
--
-- NO se aplica en despliegue normal: la ejecuta tools/despliegue/rollback.sh
-- en una sola transaccion (psql -1). Sin BEGIN/COMMIT.
-- ---------------------------------------------------------------------------

DROP VIEW IF EXISTS v_presupuesto_lote_estado;

DROP TRIGGER IF EXISTS presupuesto_apply_attempt_guard ON apply_attempt;
DROP FUNCTION IF EXISTS presupuesto_apply_attempt_guard();

DROP TRIGGER IF EXISTS presupuesto_decision_coherente ON decision;
DROP FUNCTION IF EXISTS presupuesto_decision_coherente();

DROP INDEX IF EXISTS decision_unica_budget_lote;
DROP INDEX IF EXISTS decision_presupuesto_lote_idx;

ALTER TABLE decision DROP CONSTRAINT IF EXISTS decision_presupuesto_lote_coherente;
ALTER TABLE decision DROP COLUMN IF EXISTS presupuesto_lote_id;

DROP INDEX IF EXISTS decision_unica_entidad_ciclo;
CREATE UNIQUE INDEX decision_unica_entidad_ciclo
    ON decision (cycle_id, ad_entity_id)
    WHERE kind IN ('bid', 'budget', 'pause', 'resume');

ALTER TABLE decision_sin_aplicar DROP CONSTRAINT IF EXISTS decision_sin_aplicar_motivo_check;
ALTER TABLE decision_sin_aplicar ADD CONSTRAINT decision_sin_aplicar_motivo_check
    CHECK (motivo IN (
        'modo_no_live', 'ya_aplicada', 'bid_incompleto', 'entidad_no_decisora',
        'tope_intentos', 'fuera_de_cap', 'fallo_http', 'sin_quota',
        'espera_target', 'sin_respuesta', 'perdida', 'choque_clave',
        'espera_proteccion', 'bid_cambiado_fuera', 'vigencia_vencida',
        'tope_ciclo', 'espera_reciente_economica'
    ));

COMMENT ON CONSTRAINT decision_sin_aplicar_motivo_check ON decision_sin_aplicar IS
    'Vocabulario cerrado, espejo de app.apply_cuota.MOTIVOS_SIN_APLICAR (mismo '
    'orden). 0105 agrega espera_reciente_economica al final: la decision es una '
    'pausa economica cuya ventana reciente todavia no es medible; espera sin '
    'gastar cuota y se descarta al vencer TOPE_ESPERA_RECIENTE_DIAS (7).';

DROP TABLE IF EXISTS presupuesto_evaluacion;
ALTER TABLE IF EXISTS presupuesto_lote DROP CONSTRAINT IF EXISTS presupuesto_lote_reversa_autorizacion_fk;
DROP TABLE IF EXISTS presupuesto_reversa_autorizacion;
DROP TABLE IF EXISTS presupuesto_lote;
DROP TABLE IF EXISTS presupuesto_autorizacion_total;

DROP FUNCTION IF EXISTS presupuesto_lote_coherente();
DROP FUNCTION IF EXISTS presupuesto_reversa_auth_coherente();
DROP FUNCTION IF EXISTS presupuesto_auth_total_coherente();

DO $$
BEGIN
    IF to_regclass('public.ubicacion_evaluacion') IS NULL THEN
        REVOKE INSERT ON ads_campana_config_observation FROM app_decide;
        REVOKE USAGE, SELECT ON SEQUENCE ads_campana_config_observation_id_seq FROM app_decide;
    END IF;
END $$;
