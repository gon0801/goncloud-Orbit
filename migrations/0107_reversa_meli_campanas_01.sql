-- 0107 reversa (MELI CAMPANAS 01): vuelve al CHECK de 4 tipos de 0106.
--
-- Falla con un mensaje claro si existen filas de los tipos nuevos: el
-- vocabulario no puede encogerse dejando propuestas que ya no caben. La
-- historia de propuestas no se borra (trigger `meli_ads_propuesta_prohibir_*`),
-- asi que la salida es volver a aplicar 0107 o cerrar la migracion antes de
-- revertir, jamas borrar filas.
--
-- Sin BEGIN/COMMIT: la aplica el procedimiento de reversa en una transaccion.

DO $$
DECLARE
    nuevas BIGINT;
BEGIN
    SELECT count(*) INTO nuevas
      FROM meli_ads_propuesta
     WHERE tipo IN ('mover_campana', 'iniciar_prueba', 'terminar_prueba');
    IF nuevas > 0 THEN
        RAISE EXCEPTION
            'reversa 0107: hay % propuestas de los tipos nuevos (mover_campana, '
            'iniciar_prueba, terminar_prueba); no se puede volver al CHECK de 4 tipos',
            nuevas
            USING ERRCODE = 'restrict_violation';
    END IF;
END $$;

ALTER TABLE meli_ads_propuesta DROP CONSTRAINT IF EXISTS meli_ads_propuesta_tipo_check;

ALTER TABLE meli_ads_propuesta
    ADD CONSTRAINT meli_ads_propuesta_tipo_check CHECK (tipo IN (
        'subir_presupuesto', 'pausar_fuga_30d', 'ajustar_acos_margen',
        'incluir_publicacion'));

DO $$
BEGIN
    IF EXISTS (
        SELECT 1
          FROM pg_constraint
         WHERE conrelid = 'public.meli_ads_propuesta'::regclass
           AND conname = 'meli_ads_propuesta_tipo_check'
           AND pg_get_constraintdef(oid) LIKE '%mover_campana%'
    ) THEN
        RAISE EXCEPTION 'reversa 0107: el CHECK sigue admitiendo los tipos nuevos';
    END IF;
END $$;
