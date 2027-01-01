-- Reversa de 0117: devuelve el esquema al de la 0116.
--
-- Si ya hay filas con es_reversa = true, ABORTA con un mensaje claro y no
-- borra eventos: el CHECK anterior (un cargo <= 0) no las admite y el libro es
-- append-only. Hay que volver antes al codigo que las escribio.
--
-- Orden: primero la vista nueva se va y v_ledger_cargo vuelve al texto de
-- 0086 (17 columnas, sin es_reversa) para poder quitar la columna; despues
-- las tablas nuevas, el tipo y el CHECK viejo.
--
-- Sin BEGIN/COMMIT (ver docs/DEPLOY.md, Cabecera de sonda). No re-runnable.
-- Ida: 0117_ventas_a1_ledger.sql.

DO $$
DECLARE
    v_n BIGINT;
BEGIN
    SELECT count(*) INTO v_n FROM ledger_event WHERE es_reversa;
    IF v_n > 0 THEN
        RAISE EXCEPTION
            '0117 reversa: % eventos tienen es_reversa = true y el CHECK anterior '
            'no los admite. No se borran eventos; vuelve antes al codigo que los '
            'escribio.', v_n
            USING ERRCODE = 'restrict_violation';
    END IF;
END $$;

DROP VIEW v_ledger_vigente;

CREATE OR REPLACE VIEW v_ledger_cargo AS
SELECT l.id, l.platform, l.kind, l.event_date, l.observed_at, l.order_id,
       l.product_id, l.quantity, l.amount, l.amount_currency, l.item_price,
       l.item_tax, l.shipping_price, l.shipping_tax, l.fee_type,
       l.source_event_id, l.ingest_run_id
  FROM ledger_event l
 WHERE l.kind IN ('fee', 'refund', 'withholding')
   AND NOT (
         split_part(coalesce(l.source_event_id, ''), '|', 2) = 'fee_estimate'
         AND EXISTS (
             SELECT 1 FROM ledger_event r
              WHERE r.platform = l.platform
                AND r.order_id = l.order_id
                AND r.kind = l.kind
                AND r.fee_type IS NOT DISTINCT FROM l.fee_type
                AND split_part(coalesce(r.source_event_id, ''), '|', 2) <> 'fee_estimate'));

COMMENT ON VIEW v_ledger_cargo IS
  'ARREGLOS 02 D: los cargos del libro SIN la comision estimada cuando ya '
  'llego la real del mismo pedido (misma plataforma, mismo order_id, mismo '
  'kind y fee_type). La leen las cuatro vistas de margen; la estimada de un '
  'pedido sin liquidar sigue contando: es el mejor costo conocido.';

ALTER TABLE ledger_event DROP CONSTRAINT ledger_convencion_signos;

ALTER TABLE ledger_event
    DROP COLUMN es_reversa;

ALTER TABLE ledger_event ADD CONSTRAINT ledger_convencion_signos CHECK (
    (kind = 'sale' AND amount > 0) OR
    (kind IN ('fee', 'refund', 'withholding') AND amount <= 0)
);

COMMENT ON CONSTRAINT ledger_convencion_signos ON ledger_event IS
  'sale > 0; fee/refund/withholding <= 0. Un fee de exactamente 0 no es un '
  'dato (regla 3) pero se admite porque las plataformas a veces asientan '
  'cargos en cero como placeholder de liquidación; lo que NO se admite es un '
  'fee positivo: eso rompe todos los SUM.';

DROP TABLE ledger_venta_desglose;
DROP TABLE ledger_copia;
DROP TABLE ledger_presencia_evento;
DROP TYPE ledger_presencia;
