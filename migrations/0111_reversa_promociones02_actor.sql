-- 0111 reversa (PROMOCIONES 02, PR A): retira `actor` del ledger.
--
-- Se niega con un mensaje claro si alguna fila ya tiene `actor`: el ledger es
-- la historia de quien pidio cada escritura y no se borra para revertir una
-- migracion. Si no hay filas con actor, restaura la funcion del trigger de la
-- 0110 y borra la columna; la sonda de la 0111 vuelve a `f`.
--
-- Sin BEGIN/COMMIT: la aplica el procedimiento de reversa en una transaccion.

DO $$
DECLARE
    filas BIGINT;
BEGIN
    IF EXISTS (
        SELECT 1 FROM information_schema.columns
         WHERE table_schema = 'public' AND table_name = 'promo_accion'
           AND column_name = 'actor'
    ) THEN
        SELECT count(*) INTO filas FROM promo_accion WHERE actor IS NOT NULL;
        IF filas > 0 THEN
            RAISE EXCEPTION
                'reversa 0111: hay % filas con actor; no se borra el rastro '
                'de quien pidio las escrituras. Adelante se revierte solo el '
                'codigo: la columna opcional se queda y el codigo anterior no '
                'la lee', filas
                USING ERRCODE = 'restrict_violation';
        END IF;
    END IF;
END $$;

-- Restaura la funcion de la 0110 (sin actor) antes de borrar la columna.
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
    -- motivo y sellada_en.
    IF ROW(NEW.id, NEW.platform, NEW.promo_ref, NEW.clave_oferta, NEW.externo,
           NEW.accion, NEW.modo, NEW.precio_pedido, NEW.precio_pedido_currency,
           NEW.ventana_inicio, NEW.ventana_fin, NEW.creada_en)
       IS DISTINCT FROM
       ROW(OLD.id, OLD.platform, OLD.promo_ref, OLD.clave_oferta, OLD.externo,
           OLD.accion, OLD.modo, OLD.precio_pedido, OLD.precio_pedido_currency,
           OLD.ventana_inicio, OLD.ventana_fin, OLD.creada_en) THEN
        RAISE EXCEPTION
            'promo_accion %: de una fila del pedido solo se sellan estado, '
            'acuse, motivo y sellada_en. La oferta, la accion, el modo, el '
            'precio y la ventana son inmutables.', OLD.id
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

ALTER TABLE promo_accion
    DROP CONSTRAINT IF EXISTS promo_accion_actor_no_vacio,
    DROP COLUMN IF EXISTS actor;

DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM information_schema.columns
         WHERE table_schema = 'public' AND table_name = 'promo_accion'
           AND column_name = 'actor'
    ) THEN
        RAISE EXCEPTION 'reversa 0111: promo_accion conserva la columna actor';
    END IF;
END $$;
