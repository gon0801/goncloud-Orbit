-- 0108 reversa (PROMOCIONES 01): quita las columnas de precio de lista y de
-- precio rebajado de las dos observaciones.
--
-- Falla con un mensaje claro si ya hay datos en las columnas nuevas: la
-- historia de las observaciones no se borra (triggers `prohibir_mutacion`) y
-- el motor / `app/promos/` ya pueden estar leyendolas, asi que la salida es
-- dejar la migracion aplicada y revertir solo el codigo, jamas tirar filas.
--
-- Sin BEGIN/COMMIT: la aplica el procedimiento de reversa en una transaccion.

DO $$
DECLARE
    con_precio_original BIGINT;
    con_descuento BIGINT;
BEGIN
    SELECT count(*) INTO con_precio_original
      FROM meli_publicacion_observation
     WHERE precio_original IS NOT NULL OR precio_original_estado IS NOT NULL;

    SELECT count(*) INTO con_descuento
      FROM spapi_listing_estado_observation
     WHERE our_price IS NOT NULL OR our_price_currency IS NOT NULL
        OR descuentos IS NOT NULL OR descuento_estado IS NOT NULL;

    IF con_precio_original > 0 OR con_descuento > 0 THEN
        RAISE EXCEPTION
            'reversa 0108: ya hay datos de PROMOCIONES 01 (% filas de MeLi con '
            'precio_original, % filas de Amazon con descuento); no se pueden '
            'quitar las columnas. Deja la migracion aplicada y revierte solo '
            'el codigo.',
            con_precio_original, con_descuento
            USING ERRCODE = 'restrict_violation';
    END IF;
END $$;

ALTER TABLE meli_publicacion_observation
    DROP CONSTRAINT IF EXISTS meli_pub_obs_precio_original_coherente,
    DROP CONSTRAINT IF EXISTS meli_pub_obs_precio_original_estado_check,
    DROP COLUMN IF EXISTS precio_original_estado,
    DROP COLUMN IF EXISTS precio_original;

ALTER TABLE spapi_listing_estado_observation
    DROP CONSTRAINT IF EXISTS spapi_listing_estado_our_price_pareja,
    DROP CONSTRAINT IF EXISTS spapi_listing_estado_our_price_positivo,
    DROP CONSTRAINT IF EXISTS spapi_listing_estado_descuento_estado_check,
    DROP COLUMN IF EXISTS descuento_estado,
    DROP COLUMN IF EXISTS descuentos,
    DROP COLUMN IF EXISTS our_price_currency,
    DROP COLUMN IF EXISTS our_price;

DO $$
BEGIN
    IF EXISTS (
        SELECT 1
          FROM information_schema.columns
         WHERE table_schema = 'public'
           AND table_name = 'meli_publicacion_observation'
           AND column_name IN ('precio_original', 'precio_original_estado')
    ) THEN
        RAISE EXCEPTION 'reversa 0108: meli_publicacion_observation conserva columnas de PROMOCIONES 01';
    END IF;
    IF EXISTS (
        SELECT 1
          FROM information_schema.columns
         WHERE table_schema = 'public'
           AND table_name = 'spapi_listing_estado_observation'
           AND column_name IN ('our_price', 'our_price_currency', 'descuentos', 'descuento_estado')
    ) THEN
        RAISE EXCEPTION 'reversa 0108: spapi_listing_estado_observation conserva columnas de PROMOCIONES 01';
    END IF;
END $$;
