-- sonda-aplicada: SELECT (SELECT count(*) FROM information_schema.columns WHERE table_schema = 'public' AND table_name = 'meli_publicacion_observation' AND column_name = 'precio_original_estado') = 1 AND (SELECT count(*) FROM information_schema.columns WHERE table_schema = 'public' AND table_name = 'spapi_listing_estado_observation' AND column_name = 'descuento_estado') = 1
-- 0108 (PROMOCIONES 01, bloque 0): precio de lista y precio rebajado en las
-- observaciones diarias de Mercado Libre y Amazon.
--
-- Que hace:
--   1) `meli_publicacion_observation` gana `precio_original` (money_amount) y
--      su estado (`ninguno`, `con_original`, `ilegible`). La moneda es la de
--      `moneda`, la misma del item: un monto sin moneda no entra (regla 4).
--      NULL en `precio_original_estado` = fila anterior a 0108.
--   2) `spapi_listing_estado_observation` gana `our_price` + su moneda propia,
--      `descuentos` (ventanas normalizadas de `discounted_price` de la entrada
--      `ALL` del mercado) y `descuento_estado` (`ninguno`, `solo_vencidos`,
--      `vigente_o_futuro`, `ilegible`). NULL en `descuento_estado` = fila
--      anterior a 0108.
--
-- Por que: el motor de precios no puede separar precio de lista de precio de
-- venta sin estos datos (choques C1 a C5 del diseno), y `app/promos/` los
-- necesita como historia. Las filas viejas (estado NULL) no frenan nada: hoy
-- no hay descuentos vigentes en ninguna plataforma.
--
-- Reglas de diseno:
--   - Montos `money_amount` con su `currency` (regla 4); ningun float.
--   - `ilegible` nunca omite la fila de estado: asi el SKU no sale del
--     universo canonico del motor.
--   - Permisos minimos sin roles nuevos: `app_ingest` escribe, `app_read`,
--     `app_decide` y `app_admin` leen. Las columnas nuevas heredan el GRANT de
--     tabla; se reafirman aqui para que el invariante quede escrito.
--
-- Sin BEGIN/COMMIT: tools/despliegue/desplegar.sh la aplica en una sola
-- transaccion (psql -1). No re-runnable. Reversa:
-- 0108_reversa_promociones01_lista.sql (excluida del despliegue por
-- `*_reversa_*`, verify/Launch.md).

ALTER TABLE meli_publicacion_observation
    ADD COLUMN precio_original money_amount,
    ADD COLUMN precio_original_estado TEXT,

    ADD CONSTRAINT meli_pub_obs_precio_original_estado_check
        CHECK (precio_original_estado IN ('ninguno', 'con_original', 'ilegible')),

    -- Un monto sin moneda no entra (regla 4): `moneda` es la del item y su
    -- pareja es obligatoria. `con_original` es el unico estado con monto.
    ADD CONSTRAINT meli_pub_obs_precio_original_coherente
        CHECK (precio_original IS NULL
               OR (precio_original > 0
                   AND precio_original_estado = 'con_original'
                   AND moneda IS NOT NULL));

ALTER TABLE spapi_listing_estado_observation
    ADD COLUMN our_price money_amount,
    ADD COLUMN our_price_currency currency,
    ADD COLUMN descuentos JSONB,
    ADD COLUMN descuento_estado TEXT,

    ADD CONSTRAINT spapi_listing_estado_descuento_estado_check
        CHECK (descuento_estado IN ('ninguno', 'solo_vencidos', 'vigente_o_futuro', 'ilegible')),

    ADD CONSTRAINT spapi_listing_estado_our_price_pareja
        CHECK ((our_price IS NULL) = (our_price_currency IS NULL)),

    ADD CONSTRAINT spapi_listing_estado_our_price_positivo
        CHECK (our_price IS NULL OR our_price > 0);

COMMENT ON COLUMN meli_publicacion_observation.precio_original IS
    'PROMOCIONES 01 (0108): `original_price` del item de MeLi, el precio de '
    'lista. NULL si el item no trae original (estado ninguno/ilegible) o en '
    'filas anteriores a 0108. La moneda pareja es `moneda`.';

COMMENT ON COLUMN meli_publicacion_observation.precio_original_estado IS
    'PROMOCIONES 01 (0108): ninguno (sin original_price), con_original '
    '(monto valido guardado) o ilegible (vino algo que no se pudo leer). '
    'NULL = fila anterior a 0108.';

COMMENT ON COLUMN spapi_listing_estado_observation.our_price IS
    'PROMOCIONES 01 (0108): `our_price` de la entrada ALL del marketplace en '
    'purchasable_offer (precio de lista). NULL si Amazon no lo trae.';

COMMENT ON COLUMN spapi_listing_estado_observation.our_price_currency IS
    'PROMOCIONES 01 (0108): moneda de `our_price`, la que declara la entrada '
    'ALL. Pareja obligatoria con el monto (regla 4).';

COMMENT ON COLUMN spapi_listing_estado_observation.descuentos IS
    'PROMOCIONES 01 (0108): ventanas normalizadas de discounted_price de la '
    'entrada ALL: [{start_at, end_at, value_with_tax, currency}]. NULL si la '
    'entrada no trae descuento o en filas anteriores a 0108.';

COMMENT ON COLUMN spapi_listing_estado_observation.descuento_estado IS
    'PROMOCIONES 01 (0108): ninguno, solo_vencidos, vigente_o_futuro (incluye '
    'ventanas programadas y sin end_at) o ilegible. NULL = fila anterior a '
    '0108. `ilegible` nunca omite la fila de estado.';

-- Permisos: sin roles nuevos. Se reafirman los de tabla (las columnas nuevas
-- heredan el privilegio) para que el invariante quede escrito en la migracion.
GRANT SELECT ON meli_publicacion_observation
    TO app_read, app_decide, app_admin, app_ingest;
GRANT INSERT ON meli_publicacion_observation TO app_ingest;
GRANT USAGE ON SEQUENCE meli_publicacion_observation_id_seq TO app_ingest;

GRANT SELECT ON spapi_listing_estado_observation
    TO app_read, app_decide, app_admin, app_ingest;
GRANT INSERT ON spapi_listing_estado_observation TO app_ingest;
GRANT USAGE ON SEQUENCE spapi_listing_estado_observation_id_seq TO app_ingest;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
          FROM pg_constraint
         WHERE conrelid = 'public.meli_publicacion_observation'::regclass
           AND conname = 'meli_pub_obs_precio_original_coherente'
    ) THEN
        RAISE EXCEPTION '0108: falta el CHECK de precio_original con moneda';
    END IF;
    IF NOT EXISTS (
        SELECT 1
          FROM pg_constraint
         WHERE conrelid = 'public.spapi_listing_estado_observation'::regclass
           AND conname = 'spapi_listing_estado_our_price_pareja'
    ) THEN
        RAISE EXCEPTION '0108: falta el CHECK de pareja de our_price';
    END IF;
    IF NOT has_table_privilege('app_ingest', 'meli_publicacion_observation', 'INSERT')
       OR NOT has_table_privilege('app_ingest', 'spapi_listing_estado_observation', 'INSERT')
       OR NOT has_table_privilege('app_read', 'meli_publicacion_observation', 'SELECT')
       OR NOT has_table_privilege('app_read', 'spapi_listing_estado_observation', 'SELECT')
       OR NOT has_table_privilege('app_decide', 'meli_publicacion_observation', 'SELECT')
       OR NOT has_table_privilege('app_decide', 'spapi_listing_estado_observation', 'SELECT')
       OR NOT has_table_privilege('app_admin', 'meli_publicacion_observation', 'SELECT')
       OR NOT has_table_privilege('app_admin', 'spapi_listing_estado_observation', 'SELECT')
       OR has_table_privilege('app_read', 'meli_publicacion_observation', 'INSERT')
       OR has_table_privilege('app_read', 'spapi_listing_estado_observation', 'INSERT')
       OR has_table_privilege('app_decide', 'meli_publicacion_observation', 'INSERT')
       OR has_table_privilege('app_decide', 'spapi_listing_estado_observation', 'INSERT') THEN
        RAISE EXCEPTION '0108: privilegios de las observaciones incorrectos';
    END IF;
END $$;
