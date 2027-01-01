-- ---------------------------------------------------------------------------
-- REVERSA DE LA MIGRACION 0120 (VENTAS 01 D.1).
--
-- Devuelve ledger_event_atribucion al candado append-only completo: quita el
-- trigger ledger_atribucion_se_reatribuye, vuelve a poner
-- ledger_atribucion_append_only y revoca el UPDATE (listing_id, resuelto_por)
-- de app_ingest.
--
-- CONSERVA las correcciones y su auditoria: las filas corregidas siguen con
-- su publicacion buena y resuelto_por 'asin' (por eso el CHECK de
-- resuelto_por se queda con 'asin'), y ledger_reatribucion conserva sus
-- columnas listing_antes / listing_despues, su CHECK y sus filas. Por eso la
-- ida se puede volver a aplicar encima de esta reversa.
--
-- NO se aplica en el despliegue normal: la corre tools/despliegue/rollback.sh
-- en una sola transaccion (psql -1). No re-runnable.
-- ---------------------------------------------------------------------------

DO $$
BEGIN
    IF to_regclass('public.ledger_event_atribucion') IS NULL THEN
        RAISE EXCEPTION '0120 reversa: falta ledger_event_atribucion';
    END IF;
END $$;

DROP TRIGGER IF EXISTS ledger_atribucion_se_reatribuye ON ledger_event_atribucion;
DROP FUNCTION IF EXISTS public.ledger_atribucion_se_reatribuye();

DROP TRIGGER IF EXISTS ledger_atribucion_append_only ON ledger_event_atribucion;
CREATE TRIGGER ledger_atribucion_append_only
    BEFORE UPDATE OR DELETE ON ledger_event_atribucion
    FOR EACH ROW EXECUTE FUNCTION prohibir_mutacion();

REVOKE UPDATE (listing_id, resuelto_por) ON ledger_event_atribucion FROM app_ingest;

COMMENT ON TABLE ledger_event_atribucion IS
  'REPRICING 02: a que publicacion pertenece cada evento del ledger. '
  'Append-only junto a ledger_event; la ingesta inserta con ON CONFLICT DO '
  'NOTHING: un evento atribuido no se re-atribuye. Lo que hoy no se puede '
  'decidir NO se escribe (una fila indeterminado quedaria fija para siempre): '
  'la siguiente ingesta lo reintenta cuando llegue el dato que lo resuelve.';
