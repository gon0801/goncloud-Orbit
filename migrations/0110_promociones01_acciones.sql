-- sonda-aplicada: SELECT to_regclass('public.promo_accion') IS NOT NULL AND EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'promo_accion_nacimiento' AND NOT tgisinternal) AND EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'promo_accion_sella_transicion' AND NOT tgisinternal) AND EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'promo_accion_append_only_truncate' AND NOT tgisinternal) AND has_table_privilege('app_admin', 'promo_accion', 'INSERT') AND has_column_privilege('app_ingest', 'promo_accion', 'estado', 'UPDATE') AND has_table_privilege('app_read', 'promo_accion', 'SELECT')
-- 0110 (PROMOCIONES 01, bloque 6): ledger de las escrituras a Mercado Libre.
--
-- Que hace:
--   1) Crea `promo_accion`: una fila por clic de David ("aplicar" o "salir")
--      sobre una oferta concreta. Nace `pendiente` ANTES de la llamada HTTP y
--      se sella despues con el acuse. El cierre por observacion la termina en
--      la lectura siguiente.
--   2) Sella las transiciones con un trigger (tiempo UTC fijado en la
--      expresion, nunca en un CHECK de tiempo) y reserva los roles:
--      `app_admin` inserta y sella el acuse; `app_ingest` cierra por
--      observacion, tambien las huerfanas.
--   3) Deja listas las columnas de la ventana de Amazon (P7): `ventana_inicio`
--      y `ventana_fin`, ambas o ninguna, con fin > inicio.
--
-- Reglas de diseno:
--   - Regla 1: `app/promos/acciones.py` es el unico camino que escribe esta
--     tabla; `app/meli/promo_write_client.py` es la unica puerta HTTP a MeLi.
--   - Regla 4: el precio pedido es `money_amount` con su `currency`, pareja
--     obligatoria en "aceptar" y nula en "salir"; la moneda sale del ENUM
--     `platform` (MeLi y Amazon MX en MXN, Amazon US en USD).
--   - Regla 5: el ledger no se borra (DELETE y TRUNCATE prohibidos).
--   - Dos indices unicos parciales: uno impide dos llamadas en vuelo sobre la
--     misma oferta; el otro impide el doble "Aplicar" o el doble "Salir".
--   - El indice 2 se libera cuando la accion contraria pasa a `superada`
--     al sellar la nueva aceptada: asi aceptar -> salir -> aceptar funciona
--     el mismo dia.
--
-- Sin BEGIN/COMMIT: tools/despliegue/desplegar.sh la aplica en una sola
-- transaccion (psql -1). No re-runnable. Reversa:
-- 0110_reversa_promociones01_acciones.sql (excluida del despliegue por
-- `*_reversa_*`, verify/Launch.md).

CREATE TABLE promo_accion (
    id                     BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    platform               platform     NOT NULL,
    promo_ref              TEXT         NOT NULL CHECK (promo_ref <> ''),
    clave_oferta           TEXT         NOT NULL DEFAULT '',
    externo                TEXT         NOT NULL CHECK (externo <> ''),
    accion                 TEXT         NOT NULL CHECK (accion IN ('aceptar', 'salir')),
    estado                 TEXT         NOT NULL CHECK (
        estado IN ('pendiente', 'aceptada', 'rechazada', 'enviada_sin_acuse',
                   'observada_activa', 'observada_no_activa',
                   'terminada_sin_observar', 'superada')),
    modo                   TEXT         NOT NULL CHECK (modo IN ('off', 'live')),
    precio_pedido          money_amount NULL,
    precio_pedido_currency currency     NULL,
    -- Columnas de la ventana de Amazon (P7); MeLi las deja nulas.
    ventana_inicio         TIMESTAMPTZ  NULL,
    ventana_fin            TIMESTAMPTZ  NULL,
    acuse                  JSONB        NULL,
    motivo                 TEXT         NULL,
    creada_en              TIMESTAMPTZ  NOT NULL DEFAULT now(),
    sellada_en             TIMESTAMPTZ  NULL,

    -- Regla 4: monto y moneda son pareja; "salir" no lleva precio y
    -- "aceptar" lo exige (sin precio no hay que pedir a la plataforma).
    CONSTRAINT promo_accion_precio_pareja
        CHECK ((precio_pedido IS NULL) = (precio_pedido_currency IS NULL)),
    CONSTRAINT promo_accion_precio_solo_aceptar
        CHECK (accion = 'aceptar'
               OR (precio_pedido IS NULL AND precio_pedido_currency IS NULL)),
    CONSTRAINT promo_accion_aceptar_con_precio
        CHECK (accion <> 'aceptar'
               OR (precio_pedido IS NOT NULL AND precio_pedido_currency IS NOT NULL)),
    CONSTRAINT promo_accion_precio_positivo
        CHECK (precio_pedido IS NULL OR precio_pedido > 0),
    CONSTRAINT promo_accion_moneda_de_la_plataforma CHECK (
        precio_pedido_currency IS NULL
        OR precio_pedido_currency = CASE platform
                                        WHEN 'amazon_us' THEN 'USD'::currency
                                        ELSE 'MXN'::currency
                                    END),

    -- P7: una sola ventana por SKU y ambas fechas juntas.
    CONSTRAINT promo_accion_ventana_pareja
        CHECK ((ventana_inicio IS NULL) = (ventana_fin IS NULL)),
    CONSTRAINT promo_accion_ventana_orden
        CHECK (ventana_inicio IS NULL OR ventana_fin > ventana_inicio)
);

-- Indice 1: no hay dos llamadas en vuelo sobre la misma oferta.
CREATE UNIQUE INDEX promo_accion_pendiente_unico
    ON promo_accion (platform, promo_ref, clave_oferta, externo)
    WHERE estado = 'pendiente';

-- Indice 2: no hay doble "Aplicar" ni doble "Salir" sobre la misma oferta.
-- La accion contraria anterior se marca `superada` al sellar la nueva
-- aceptada, y eso libera el predicado (aceptar -> salir -> aceptar el mismo
-- dia).
CREATE UNIQUE INDEX promo_accion_efectiva_unica
    ON promo_accion (platform, promo_ref, clave_oferta, externo, accion)
    WHERE estado IN ('pendiente', 'aceptada', 'enviada_sin_acuse');

CREATE INDEX promo_accion_por_oferta
    ON promo_accion (platform, promo_ref, clave_oferta, externo, id);

CREATE FUNCTION promo_accion_nacimiento() RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, public
AS $$
BEGIN
    -- Toda accion nace pendiente y sin sellos: el acuse llega despues.
    IF NEW.estado <> 'pendiente' THEN
        RAISE EXCEPTION
            'promo_accion: todo clic nace `pendiente` (el INSERT + COMMIT '
            'precede a la escritura externa); llego %.', NEW.estado
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.acuse IS NOT NULL OR NEW.motivo IS NOT NULL OR NEW.sellada_en IS NOT NULL THEN
        RAISE EXCEPTION
            'promo_accion: una fila nace sin sellos (acuse, motivo y '
            'sellada_en NULL): el sello es una sola vez, despues del HTTP.'
            USING ERRCODE = 'check_violation';
    END IF;
    -- "Aplicar" exige live; "Salir" es la reversa y funciona en off y live.
    IF NEW.accion = 'aceptar' AND NEW.modo <> 'live' THEN
        RAISE EXCEPTION
            'promo_accion: "aceptar" exige modo live; llego modo %.', NEW.modo
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER promo_accion_nacimiento
    BEFORE INSERT ON promo_accion
    FOR EACH ROW EXECUTE FUNCTION promo_accion_nacimiento();

CREATE FUNCTION promo_accion_sella_transicion() RETURNS trigger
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

CREATE TRIGGER promo_accion_sella_transicion
    BEFORE UPDATE OR DELETE ON promo_accion
    FOR EACH ROW EXECUTE FUNCTION promo_accion_sella_transicion();

CREATE TRIGGER promo_accion_append_only_truncate
    BEFORE TRUNCATE ON promo_accion
    FOR EACH STATEMENT EXECUTE FUNCTION prohibir_mutacion();

COMMENT ON TABLE promo_accion IS
  'PROMOCIONES 01 (0110): cada escritura pedida a Mercado Libre (aplicar o '
  'salir) nace `pendiente` con INSERT + COMMIT antes del HTTP y se sella con '
  'el acuse. app_admin inserta y sella; app_ingest cierra por observacion, '
  'tambien las huerfanas de mas de 5 minutos. Los estados terminales no se '
  'reescriben y la fila no se borra (regla 5).';

COMMENT ON COLUMN promo_accion.precio_pedido IS
  'Precio que se pidio a la plataforma (solo "aceptar"); la pareja con su '
  'currency es obligatoria por la Regla 4 y el cierre la compara con el '
  'precio observado.';
COMMENT ON COLUMN promo_accion.ventana_inicio IS
  'PROMOCIONES 01 P7: inicio de la ventana del precio rebajado de Amazon. '
  'MeLi la deja nula; las dos fechas van juntas y fin > inicio.';
COMMENT ON COLUMN promo_accion.acuse IS
  'Respuesta saneada (scrub) que devolvio la plataforma. NULL mientras la '
  'llamada esta en vuelo; se sella una sola vez.';

GRANT SELECT ON promo_accion TO app_read, app_decide, app_admin, app_ingest;
GRANT INSERT ON promo_accion TO app_admin;
GRANT UPDATE (estado, acuse, motivo, sellada_en)
    ON promo_accion TO app_admin, app_ingest;
GRANT USAGE, SELECT ON SEQUENCE promo_accion_id_seq TO app_admin;

DO $$
BEGIN
    IF to_regclass('public.promo_accion') IS NULL THEN
        RAISE EXCEPTION '0110: falta promo_accion';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_trigger
         WHERE tgname = 'promo_accion_nacimiento' AND NOT tgisinternal
    ) OR NOT EXISTS (
        SELECT 1 FROM pg_trigger
         WHERE tgname = 'promo_accion_sella_transicion' AND NOT tgisinternal
    ) OR NOT EXISTS (
        SELECT 1 FROM pg_trigger
         WHERE tgname = 'promo_accion_append_only_truncate' AND NOT tgisinternal
    ) THEN
        RAISE EXCEPTION '0110: faltan los triggers de promo_accion';
    END IF;
    IF NOT has_table_privilege('app_admin', 'promo_accion', 'INSERT')
       OR NOT has_column_privilege('app_ingest', 'promo_accion', 'estado', 'UPDATE')
       OR NOT has_column_privilege('app_admin', 'promo_accion', 'estado', 'UPDATE')
       OR NOT has_table_privilege('app_read', 'promo_accion', 'SELECT')
       OR has_table_privilege('app_read', 'promo_accion', 'INSERT')
       OR has_table_privilege('app_ingest', 'promo_accion', 'INSERT')
       OR has_table_privilege('app_admin', 'promo_accion', 'DELETE') THEN
        RAISE EXCEPTION '0110: privilegios de promo_accion incorrectos';
    END IF;
END $$;
