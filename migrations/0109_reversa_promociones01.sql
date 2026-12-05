-- 0109 reversa (PROMOCIONES 01, bloque 1): quita la vista y la tabla.
--
-- Se niega con un mensaje claro si ya hay filas de promociones: la historia es
-- append-only y no se borra para poder revertir una migracion. Adelante se
-- revierte solo el codigo (`git revert` del PR y desplegar) y la migracion se
-- queda aplicada: el codigo anterior no lee estas tablas. Si de verdad hay que
-- retirarlas, la decision es del dueno y se hace con un respaldo, no aqui.
--
-- Sin BEGIN/COMMIT: la aplica el procedimiento de reversa en una transaccion.

DO $$
DECLARE
    filas BIGINT;
BEGIN
    IF to_regclass('public.promo_observacion') IS NOT NULL THEN
        SELECT count(*) INTO filas FROM promo_observacion;
        IF filas > 0 THEN
            RAISE EXCEPTION
                'reversa 0109: hay % filas en promo_observacion; no se borra la '
                'historia de promociones. Adelante se revierte solo el codigo '
                '(`git revert` del PR y desplegar): la migracion se queda aplicada '
                'y el codigo anterior no lee estas tablas', filas
                USING ERRCODE = 'restrict_violation';
        END IF;
    END IF;
END $$;

DROP VIEW IF EXISTS v_promo_vigente;
DROP TABLE IF EXISTS promo_observacion;

DO $$
BEGIN
    IF to_regclass('public.promo_observacion') IS NOT NULL
       OR to_regclass('public.v_promo_vigente') IS NOT NULL THEN
        RAISE EXCEPTION 'reversa 0109: la tabla o la vista siguen existiendo';
    END IF;
END $$;
