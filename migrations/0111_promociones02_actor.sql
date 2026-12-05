-- sonda-aplicada: SELECT (SELECT count(*) FROM information_schema.columns WHERE table_schema = 'public' AND table_name = 'promo_accion' AND column_name = 'actor') = 1 AND EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = 'public.promo_accion'::regclass AND conname = 'promo_accion_actor_no_vacio') AND position('NEW.actor' in pg_get_functiondef('promo_accion_sella_transicion()'::regprocedure)) > 0
-- 0111 (PROMOCIONES 02, PR A): `actor` en el ledger de escrituras.
--
-- Que hace:
--   1) `promo_accion` gana `actor text`, opcional para las filas anteriores
--      (quedan NULL) y no vacio cuando viene.
--   2) La funcion del trigger de inmutabilidad suma `actor` a la fila que no
--      se puede cambiar: una vez escrito, el actor no se reescribe.
--
-- Reglas:
--   - La columna es opcional: el codigo anterior no la lee y el despliegue
--     puede revertirse sin retirarla.
--   - Sin BEGIN/COMMIT: tools/despliegue/desplegar.sh la aplica en una sola
--     transaccion (psql -1). No re-runnable. Reversa:
--     0111_reversa_promociones02_actor.sql (excluida del despliegue por
--     `*_reversa_*`, verify/Launch.md).

ALTER TABLE promo_accion
    ADD COLUMN actor TEXT,

    ADD CONSTRAINT promo_accion_actor_no_vacio
        CHECK (actor IS NULL OR btrim(actor) <> '');

COMMENT ON COLUMN promo_accion.actor IS
  'PROMOCIONES 02 (0111): quien pidio la escritura, ya saneado por el camino
   unico (`crea_*`). NULL en las filas anteriores a la 0111; nunca vacio ni
   con solo espacios.';

CREATE OR REPLACE FUNCTION promo_accion_sella_transicion() RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, public
AS $$
DECLARE
    es_admin  BOOLEAN := pg_has_role(current_user, 'app_admin', 'MEMBER');
    es_ingest BOOLEAN := pg_has_role(current_user, 'app_ingest', 'MEMBER');
    -- Tiempo UTC fijado: la antiguedad de una huerfana se mide en UTC, no en
    -- la zona de la sesion (Regla de tiempos, nunca un CHECK de tiempo).
    antiguedad INTERVAL := (now() AT TIME ZONE 'UTC') - (OLD.creada_en AT TIME ZONE 'UTC');
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION
            'promo_accion es el ledger de TODO lo que se pidio a la '
            'plataforma: una fila no se borra.'
            USING ERRCODE = 'restrict_violation';
    END IF;

    -- Los estados terminales no se tocan ni con un UPDATE sin cambio de
    -- estado: un sello que se reescribe dejaria de ser un sello.
    IF OLD.estado NOT IN ('pendiente', 'aceptada', 'enviada_sin_acuse') THEN
        RAISE EXCEPTION
            'promo_accion %: estado % es terminal y no se modifica.',
            OLD.id, OLD.estado
            USING ERRCODE = 'restrict_violation';
    END IF;

    -- La identidad y el pedido son inmutables; solo se sellan estado, acuse,
    -- motivo y sellada_en. El actor tampoco se reescribe (0111).
    IF ROW(NEW.id, NEW.platform, NEW.promo_ref, NEW.clave_oferta, NEW.externo,
           NEW.accion, NEW.modo, NEW.precio_pedido, NEW.precio_pedido_currency,
           NEW.ventana_inicio, NEW.ventana_fin, NEW.creada_en, NEW.actor)
       IS DISTINCT FROM
       ROW(OLD.id, OLD.platform, OLD.promo_ref, OLD.clave_oferta, OLD.externo,
           OLD.accion, OLD.modo, OLD.precio_pedido, OLD.precio_pedido_currency,
           OLD.ventana_inicio, OLD.ventana_fin, OLD.creada_en, OLD.actor) THEN
        RAISE EXCEPTION
            'promo_accion %: de una fila del pedido solo se sellan estado, '
            'acuse, motivo y sellada_en. La oferta, la accion, el modo, el '
            'precio, la ventana y el actor son inmutables.', OLD.id
            USING ERRCODE = 'restrict_violation';
    END IF;

    IF NEW.estado IS DISTINCT FROM OLD.estado THEN
        IF OLD.estado = 'pendiente'
           AND NEW.estado IN ('aceptada', 'rechazada', 'enviada_sin_acuse') THEN
            IF NOT es_admin THEN
                RAISE EXCEPTION
                    'promo_accion %: solo app_admin sella el acuse del HTTP.',
                    OLD.id
                    USING ERRCODE = 'insufficient_privilege';
            END IF;
        ELSIF OLD.estado = 'pendiente' AND NEW.estado = 'terminada_sin_observar' THEN
            -- Huerfana: el proceso murio entre el INSERT y el sello. Solo se
            -- cierra cuando de verdad paso la llamada en vuelo (5 minutos).
            IF NOT (es_admin OR es_ingest) THEN
                RAISE EXCEPTION
                    'promo_accion %: solo app_admin o app_ingest cierran una '
                    'huerfana pendiente.', OLD.id
                    USING ERRCODE = 'insufficient_privilege';
            END IF;
            IF antiguedad < INTERVAL '5 minutes' THEN
                RAISE EXCEPTION
                    'promo_accion %: un pendiente de % aun puede estar en '
                    'vuelo (< 5 minutos): no se cierra como huerfana.',
                    OLD.id, antiguedad
                    USING ERRCODE = 'check_violation';
            END IF;
        ELSIF OLD.estado IN ('aceptada', 'enviada_sin_acuse')
              AND NEW.estado IN ('observada_activa', 'observada_no_activa',
                                 'terminada_sin_observar') THEN
            IF NOT es_ingest THEN
                RAISE EXCEPTION
                    'promo_accion %: solo app_ingest cierra por observacion.',
                    OLD.id
                    USING ERRCODE = 'insufficient_privilege';
            END IF;
        ELSIF OLD.estado IN ('aceptada', 'enviada_sin_acuse')
              AND NEW.estado = 'superada' THEN
            -- Al sellar una aceptada nueva, app_admin supera la accion
            -- contraria anterior de la misma oferta. Solo esa transicion.
            IF NOT es_admin THEN
                RAISE EXCEPTION
                    'promo_accion %: solo app_admin marca superada la accion '
                    'contraria anterior.', OLD.id
                    USING ERRCODE = 'insufficient_privilege';
            END IF;
        ELSE
            RAISE EXCEPTION
                'promo_accion %: estado % -> % fuera de la progresion '
                'sellada.', OLD.id, OLD.estado, NEW.estado
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;

    -- Cada sello es NULL -> valor UNA sola vez.
    IF NEW.acuse IS DISTINCT FROM OLD.acuse
       AND (OLD.acuse IS NOT NULL OR NEW.acuse IS NULL) THEN
        RAISE EXCEPTION
            'promo_accion %: acuse ya sellado o se intenta des-sellar.', OLD.id
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF NEW.motivo IS DISTINCT FROM OLD.motivo
       AND (OLD.motivo IS NOT NULL OR NEW.motivo IS NULL) THEN
        RAISE EXCEPTION
            'promo_accion %: motivo ya sellado o se intenta des-sellar.', OLD.id
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF NEW.sellada_en IS DISTINCT FROM OLD.sellada_en
       AND (OLD.sellada_en IS NOT NULL OR NEW.sellada_en IS NULL) THEN
        RAISE EXCEPTION
            'promo_accion %: sellada_en ya sellado o se intenta des-sellar.',
            OLD.id
            USING ERRCODE = 'restrict_violation';
    END IF;
    RETURN NEW;
END;
$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
         WHERE table_schema = 'public' AND table_name = 'promo_accion'
           AND column_name = 'actor'
    ) THEN
        RAISE EXCEPTION '0111: falta la columna actor de promo_accion';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
         WHERE conrelid = 'public.promo_accion'::regclass
           AND conname = 'promo_accion_actor_no_vacio'
    ) THEN
        RAISE EXCEPTION '0111: falta el CHECK del actor';
    END IF;
    IF position(
           'NEW.actor' IN pg_get_functiondef('promo_accion_sella_transicion()'::regprocedure)
       ) = 0 THEN
        RAISE EXCEPTION '0111: la funcion del trigger no incluye actor';
    END IF;
END $$;
