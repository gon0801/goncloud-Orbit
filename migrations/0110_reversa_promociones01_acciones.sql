-- 0110 reversa (PROMOCIONES 01, bloque 6): quita el ledger de escrituras.
--
-- Se niega con un mensaje claro si ya hay filas en `promo_accion`: el ledger
-- es la historia de lo que se pidio a la plataforma y no se borra para poder
-- revertir una migracion. Adelante se revierte solo el codigo (`git revert`
-- del PR y desplegar) y la migracion se queda aplicada: el codigo anterior no
-- lee esta tabla. Si de verdad hay que retirarla, la decision es del dueno y
-- se hace con un respaldo, no aqui.
--
-- Sin BEGIN/COMMIT: la aplica el procedimiento de reversa en una transaccion.

DO $$
DECLARE
    filas BIGINT;
BEGIN
    IF to_regclass('public.promo_accion') IS NOT NULL THEN
        SELECT count(*) INTO filas FROM promo_accion;
        IF filas > 0 THEN
            RAISE EXCEPTION
                'reversa 0110: hay % filas en promo_accion; no se borra el '
                'ledger de escrituras de promociones. Adelante se revierte solo '
                'el codigo (`git revert` del PR y desplegar): la migracion se '
                'queda aplicada y el codigo anterior no lee esta tabla', filas
                USING ERRCODE = 'restrict_violation';
        END IF;
    END IF;
END $$;

DROP TABLE IF EXISTS promo_accion;
DROP FUNCTION IF EXISTS promo_accion_sella_transicion();
DROP FUNCTION IF EXISTS promo_accion_nacimiento();

DO $$
BEGIN
    IF to_regclass('public.promo_accion') IS NOT NULL THEN
        RAISE EXCEPTION 'reversa 0110: promo_accion sigue existiendo';
    END IF;
END $$;
