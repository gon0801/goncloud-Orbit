-- sonda-aplicada: SELECT coalesce(to_regprocedure('public.ledger_atribucion_se_reatribuye()') IS NOT NULL AND NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgrelid = 'public.ledger_event_atribucion'::regclass AND tgname = 'ledger_atribucion_append_only') AND EXISTS (SELECT 1 FROM pg_trigger WHERE tgrelid = 'public.ledger_event_atribucion'::regclass AND tgname = 'ledger_atribucion_se_reatribuye' AND tgenabled = 'O') AND coalesce(has_column_privilege('app_ingest', 'public.ledger_event_atribucion', 'listing_id', 'UPDATE'), false) AND coalesce(has_column_privilege('app_ingest', 'public.ledger_event_atribucion', 'resuelto_por', 'UPDATE'), false) AND NOT coalesce(has_column_privilege('app_ingest', 'public.ledger_event_atribucion', 'platform', 'UPDATE'), true) AND coalesce(pg_get_constraintdef((SELECT oid FROM pg_constraint WHERE conrelid = 'public.ledger_event_atribucion'::regclass AND conname = 'ledger_atribucion_resuelto_valido')), '') LIKE '%asin%' AND EXISTS (SELECT 1 FROM pg_attribute WHERE attrelid = 'public.ledger_reatribucion'::regclass AND attname = 'listing_antes' AND NOT attisdropped) AND EXISTS (SELECT 1 FROM pg_attribute WHERE attrelid = 'public.ledger_reatribucion'::regclass AND attname = 'listing_despues' AND NOT attisdropped), false)
-- 0120 (VENTAS 01 D.1): corregir la publicacion de una venta de Amazon mueve
-- su fila de atribucion y deja rastro.
--
-- `ledger_event_atribucion` nace append-only (0054). La unica mutacion nueva
-- y acotada es mover `listing_id` de una venta de Amazon cuando su ASIN manda
-- a otra publicacion: solo Amazon, solo de una publicacion a otra y con
-- `resuelto_por = 'asin'`. El trigger escribe la auditoria en
-- `ledger_reatribucion` (mismo patron que la 0085 uso para product_id), con
-- las columnas nuevas `listing_antes` y `listing_despues`; la auditoria no se
-- puede omitir. `ledger_event_id`, `platform`, `variante_ext` e
-- `ingest_run_id` siguen inmodificables.
--
-- `resuelto_por` gana el valor 'asin'; los viejos siguen siendo validos para
-- las filas existentes. `ledger_event` no se toca.
--
-- Sin BEGIN/COMMIT: tools/despliegue/desplegar.sh la aplica en una sola
-- transaccion (psql -1). Reversa: 0120_reversa_ventas_d1_atribucion_asin.sql
-- (conserva las correcciones y su auditoria, asi que lo que la reversa deja
-- puesto se vuelve a escribir con IF NOT EXISTS).

DO $$
BEGIN
    IF to_regclass('public.ledger_event_atribucion') IS NULL
       OR to_regclass('public.ledger_reatribucion') IS NULL THEN
        RAISE EXCEPTION '0120: faltan ledger_event_atribucion (0054) o ledger_reatribucion (0085)';
    END IF;
    IF to_regprocedure('public.ledger_atribucion_se_reatribuye()') IS NOT NULL THEN
        RAISE EXCEPTION '0120: ya esta aplicada (existe ledger_atribucion_se_reatribuye)';
    END IF;
END $$;

-- 1. resuelto_por admite 'asin'.
ALTER TABLE ledger_event_atribucion DROP CONSTRAINT ledger_atribucion_resuelto_valido;
ALTER TABLE ledger_event_atribucion ADD CONSTRAINT ledger_atribucion_resuelto_valido
    CHECK (resuelto_por IN ('sku', 'externo_unico', 'producto_unico', 'canal_orden', 'asin'));

-- 2. La auditoria sirve al cambio de producto (0085) y al de publicacion:
--    exactamente uno de los dos pares, con el valor viejo distinto del nuevo.
ALTER TABLE ledger_reatribucion ALTER COLUMN product_antes DROP NOT NULL;
ALTER TABLE ledger_reatribucion ALTER COLUMN product_despues DROP NOT NULL;
ALTER TABLE ledger_reatribucion ADD COLUMN IF NOT EXISTS listing_antes BIGINT REFERENCES listing(id);
ALTER TABLE ledger_reatribucion ADD COLUMN IF NOT EXISTS listing_despues BIGINT REFERENCES listing(id);
CREATE INDEX IF NOT EXISTS ledger_reatribucion_listing_antes ON ledger_reatribucion (listing_antes);
CREATE INDEX IF NOT EXISTS ledger_reatribucion_listing_despues ON ledger_reatribucion (listing_despues);
ALTER TABLE ledger_reatribucion DROP CONSTRAINT IF EXISTS ledger_reatribucion_check;
ALTER TABLE ledger_reatribucion DROP CONSTRAINT IF EXISTS ledger_reatribucion_un_cambio;
ALTER TABLE ledger_reatribucion ADD CONSTRAINT ledger_reatribucion_un_cambio CHECK (
    (product_antes IS NOT NULL AND product_despues IS NOT NULL
     AND product_antes <> product_despues
     AND listing_antes IS NULL AND listing_despues IS NULL)
    OR (listing_antes IS NOT NULL AND listing_despues IS NOT NULL
        AND listing_antes <> listing_despues
        AND product_antes IS NULL AND product_despues IS NULL)
);

-- 3. Sustituye ledger_atribucion_append_only: el DELETE sigue prohibido; el
--    UPDATE solo admite listing_id de una venta de Amazon, de una publicacion
--    a la de su ASIN. La auditoria se escribe aqui mismo, dentro del candado,
--    con una funcion SECURITY DEFINER de app_admin: app_ingest no puede
--    fabricar filas de auditoria, solo disparar el trigger con el UPDATE que
--    tiene concedido.
CREATE FUNCTION public.ledger_atribucion_se_reatribuye() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
DECLARE
    v_ingest_run_id BIGINT;
BEGIN
    IF TG_RELID <> 'public.ledger_event_atribucion'::regclass THEN
        RAISE EXCEPTION
            'ledger_atribucion_se_reatribuye: solo dispara en ledger_event_atribucion'
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION
            'ledger_event_atribucion es append-only: una venta se reatribuye, no se borra'
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF OLD.platform NOT IN ('amazon_mx', 'amazon_us')
       OR NEW.listing_id IS NULL
       OR NEW.listing_id = OLD.listing_id
       OR NEW.resuelto_por <> 'asin'
       OR (to_jsonb(NEW) - 'listing_id' - 'resuelto_por')
          IS DISTINCT FROM (to_jsonb(OLD) - 'listing_id' - 'resuelto_por') THEN
        RAISE EXCEPTION
            'ledger_event_atribucion: solo se mueve listing_id de una venta de'
            ' Amazon a la publicacion de su ASIN (resuelto_por = asin)'
            USING ERRCODE = 'restrict_violation';
    END IF;
    v_ingest_run_id := nullif(current_setting('orbit.ingest_run_id', true), '')::bigint;
    INSERT INTO public.ledger_reatribucion
        (ledger_event_id, listing_antes, listing_despues, ingest_run_id)
    VALUES (OLD.ledger_event_id, OLD.listing_id, NEW.listing_id, v_ingest_run_id);
    RETURN NEW;
END;
$$;

ALTER FUNCTION public.ledger_atribucion_se_reatribuye() OWNER TO app_admin;

-- Sin privilegios para PUBLIC: la funcion es solo del dueno, asi que otro rol
-- no puede colgarla de su tabla (CREATE TRIGGER exige EXECUTE) ni llamarla. El
-- trigger instalado la sigue disparando para app_ingest.
REVOKE ALL ON FUNCTION public.ledger_atribucion_se_reatribuye() FROM PUBLIC;

COMMENT ON FUNCTION public.ledger_atribucion_se_reatribuye() IS
  'VENTAS 01 D.1: unico UPDATE admitido en ledger_event_atribucion (listing_id '
  'de una venta de Amazon, de una publicacion a la de su ASIN, con resuelto_por '
  'asin). Escribe la auditoria en public.ledger_reatribucion. SECURITY DEFINER '
  'de app_admin, sin permisos para PUBLIC y con TG_RELID atado a '
  'ledger_event_atribucion: app_ingest dispara el trigger sin INSERT directo '
  'sobre la auditoria.';

DROP TRIGGER ledger_atribucion_append_only ON ledger_event_atribucion;
DROP TRIGGER IF EXISTS ledger_atribucion_se_reatribuye ON ledger_event_atribucion;
CREATE TRIGGER ledger_atribucion_se_reatribuye
    BEFORE UPDATE OR DELETE ON ledger_event_atribucion
    FOR EACH ROW EXECUTE FUNCTION public.ledger_atribucion_se_reatribuye();

-- Permisos minimos del rol de la ingesta: UPDATE solo de esas dos columnas; el
-- trigger acota que. La auditoria la inserta la funcion SECURITY DEFINER de
-- app_admin, que ya tiene INSERT y USAGE de la secuencia desde la 0085.
GRANT UPDATE (listing_id, resuelto_por) ON ledger_event_atribucion TO app_ingest;

COMMENT ON TABLE ledger_event_atribucion IS
  'REPRICING 02 + VENTAS 01 D.1: a que publicacion pertenece cada evento del '
  'ledger. Append-only salvo corregir listing_id y resuelto_por (a asin) de '
  'una venta de Amazon con el trigger ledger_atribucion_se_reatribuye, que '
  'deja la auditoria en ledger_reatribucion. Lo que hoy no se puede decidir '
  'NO se escribe (una fila indeterminado quedaria fija para siempre): la '
  'siguiente ingesta lo reintenta cuando llegue el dato que lo resuelve.';

COMMENT ON TABLE ledger_reatribucion IS
  'Auditoria append-only de las reatribuciones de ledger_event y '
  'ledger_event_atribucion (ARREGLOS 01 Y, H-H4; VENTAS 01 D.1). La escribe '
  'el trigger en el mismo UPDATE: product_antes / product_despues o '
  'listing_antes / listing_despues dicen de donde a donde se movio la venta '
  '(uno solo de los dos pares).';
