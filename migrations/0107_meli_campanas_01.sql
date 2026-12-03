-- sonda-aplicada: SELECT pg_get_constraintdef(oid) LIKE '%mover_campana%' AND pg_get_constraintdef(oid) LIKE '%iniciar_prueba%' AND pg_get_constraintdef(oid) LIKE '%terminar_prueba%' FROM pg_constraint WHERE conrelid = 'public.meli_ads_propuesta'::regclass AND conname = 'meli_ads_propuesta_tipo_check'
-- 0107 (MELI CAMPANAS 01): tres tipos nuevos en meli_ads_propuesta.
--
-- Que hace:
--   1) Reemplaza el CHECK de `tipo` de 0106 (4 tipos) por el vocabulario de
--      MELI CAMPANAS 01 (7 tipos): suma `mover_campana` (mover una publicacion
--      que corre en la campana equivocada), `iniciar_prueba` (activar una
--      publicacion sin ventas en la campana que le toca) y `terminar_prueba`
--      (pausarla tras 260 clics sin vender).
--   2) No toca columnas, indices, triggers ni permisos: la propuesta sigue
--      siendo SOLO LECTURA para el humano (Orbit nunca escribe en MeLi).
--
-- Sin BEGIN/COMMIT: tools/despliegue/desplegar.sh la aplica en una sola
-- transaccion (psql -1). No re-runnable. Reversa:
-- 0107_reversa_meli_campanas_01.sql (excluida del despliegue por `*_reversa_*`,
-- verify/Launch.md).

ALTER TABLE meli_ads_propuesta DROP CONSTRAINT meli_ads_propuesta_tipo_check;

ALTER TABLE meli_ads_propuesta
    ADD CONSTRAINT meli_ads_propuesta_tipo_check CHECK (tipo IN (
        'subir_presupuesto', 'pausar_fuga_30d', 'ajustar_acos_margen',
        'incluir_publicacion', 'mover_campana', 'iniciar_prueba',
        'terminar_prueba'));

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
          FROM pg_constraint
         WHERE conrelid = 'public.meli_ads_propuesta'::regclass
           AND conname = 'meli_ads_propuesta_tipo_check'
           AND pg_get_constraintdef(oid) LIKE '%mover_campana%'
           AND pg_get_constraintdef(oid) LIKE '%iniciar_prueba%'
           AND pg_get_constraintdef(oid) LIKE '%terminar_prueba%'
    ) THEN
        RAISE EXCEPTION '0107: el CHECK de meli_ads_propuesta.tipo no quedo con los 7 tipos';
    END IF;
    IF NOT has_table_privilege('app_decide', 'meli_ads_propuesta', 'INSERT')
       OR NOT has_table_privilege('app_decide', 'meli_ads_propuesta', 'UPDATE')
       OR NOT has_table_privilege('app_admin', 'meli_ads_propuesta', 'UPDATE')
       OR NOT has_table_privilege('app_read', 'meli_ads_propuesta', 'SELECT')
       OR NOT has_sequence_privilege('app_decide', 'meli_ads_propuesta_id_seq', 'USAGE')
       OR has_table_privilege('app_read', 'meli_ads_propuesta', 'INSERT')
       OR has_table_privilege('app_read', 'meli_ads_propuesta', 'UPDATE')
       OR has_table_privilege('app_decide', 'meli_ads_propuesta', 'DELETE') THEN
        RAISE EXCEPTION '0107: privilegios de meli_ads_propuesta incorrectos';
    END IF;
END $$;
