-- sonda-aplicada: SELECT coalesce(to_regclass('public.ledger_presencia_evento') IS NOT NULL AND to_regclass('public.ledger_venta_desglose') IS NOT NULL AND to_regclass('public.ledger_copia') IS NOT NULL AND to_regclass('public.v_ledger_vigente') IS NOT NULL AND EXISTS (SELECT 1 FROM pg_attribute WHERE attrelid = 'public.ledger_event'::regclass AND attname = 'es_reversa' AND NOT attisdropped) AND coalesce(pg_get_constraintdef((SELECT oid FROM pg_constraint WHERE conname = 'ledger_convencion_signos' AND conrelid = 'public.ledger_event'::regclass)), '') LIKE '%es_reversa%' AND coalesce(pg_get_viewdef('public.v_ledger_cargo'::regclass), '') LIKE '%es_reversa%' AND coalesce(has_table_privilege('app_ingest', to_regclass('public.ledger_copia'), 'INSERT'), false) AND coalesce(has_table_privilege('app_ingest', to_regclass('public.ledger_venta_desglose'), 'INSERT'), false) AND coalesce(has_table_privilege('app_ingest', to_regclass('public.ledger_presencia_evento'), 'INSERT'), false) AND coalesce(has_table_privilege('app_read', to_regclass('public.v_ledger_vigente'), 'SELECT'), false), false)
-- 0117 (VENTAS 01 A1.1): lo que la fuente borra deja de contar, reversas y
-- desglose de la base de la venta.
--
-- 1. ledger_presencia_evento: registro append-only de los source_event_id que
--    desaparecieron del origen (`ausente`) y de los que vuelven (`presente`).
--    Sin filas, el evento esta presente; manda la fila de mayor id.
--    v_ledger_vigente es ledger_event menos los eventos cuya ultima fila dice
--    `ausente`, con las mismas columnas. En A1 nadie escribe presencia: la
--    ingesta entra en A1.3 y los lectores pasan a la vista en A2.
-- 2. ledger_event.es_reversa: una comision o impuesto devuelto entra con su
--    signo real solo si la ingesta lo identifica. El CHECK nuevo admite un
--    cargo positivo solo con es_reversa; una venta nunca es reversa y un
--    cargo en cero sigue admitido, como decia el CHECK anterior.
--    v_ledger_cargo excluye es_reversa hasta A2; solo cambia ese filtro.
-- 3. ledger_venta_desglose: tabla lateral append-only con la base de la venta
--    (articulo sin impuesto ni envio, y el envio que pago el cliente) en la
--    moneda del importe y en su original. No toca ledger_event: una fila del
--    libro no se edita.
-- 4. ledger_copia: por corrida y grupo contable ('amazon' | 'meli'), filas
--    leidas y max(created_at) de la fuente. Una fila por corrida y grupo.
--
-- Sin BEGIN/COMMIT (ver docs/DEPLOY.md, Cabecera de sonda). No re-runnable.
-- Reversa: 0117_reversa_ventas_a1_ledger.sql.

CREATE TYPE ledger_presencia AS ENUM ('ausente', 'presente');

COMMENT ON TYPE ledger_presencia IS
  'VENTAS 01 A1.1 (0117): estado de presencia de un ledger_event en la copia '
  'de contabilidad. ausente = la llave no estaba en la copia; presente = '
  'volvio. Manda la fila de mayor id en ledger_presencia_evento.';

CREATE TABLE ledger_presencia_evento (
    id              BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    ledger_event_id BIGINT NOT NULL REFERENCES ledger_event (id),
    estado          ledger_presencia NOT NULL,
    ingest_run_id   BIGINT NOT NULL REFERENCES ingest_run (id),
    observed_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (ledger_event_id, ingest_run_id)
);

CREATE INDEX ON ledger_presencia_evento (ingest_run_id);
CREATE INDEX ON ledger_presencia_evento (ledger_event_id, id DESC);

COMMENT ON TABLE ledger_presencia_evento IS
  'VENTAS 01 A1.1 (0117): append-only. Una fila por evento y corrida, solo '
  'cuando el estado cambia. Sin filas el evento esta presente; la ultima fila '
  '(mayor id) decide. v_ledger_vigente la lee para excluir los ausentes.';

CREATE TRIGGER ledger_presencia_evento_append_only
    BEFORE UPDATE OR DELETE ON ledger_presencia_evento
    FOR EACH ROW EXECUTE FUNCTION prohibir_mutacion();

CREATE TRIGGER ledger_presencia_evento_append_only_truncate
    BEFORE TRUNCATE ON ledger_presencia_evento
    FOR EACH STATEMENT EXECUTE FUNCTION prohibir_mutacion();

-- Reversas de comision e impuesto: un cargo positivo solo entra identificado.
ALTER TABLE ledger_event
    ADD COLUMN es_reversa BOOLEAN NOT NULL DEFAULT false;

COMMENT ON COLUMN ledger_event.es_reversa IS
  'VENTAS 01 A1.1 (0117): true solo en un cargo positivo que la ingesta '
  'identifico como reversa (reembolso de comision o impuesto). Una venta '
  'nunca es reversa. Se excluye de v_ledger_cargo hasta A2 (el neto entra con '
  'la cuenta nueva) y de la muestra de costo de envio desde A1.';

ALTER TABLE ledger_event DROP CONSTRAINT ledger_convencion_signos;

ALTER TABLE ledger_event ADD CONSTRAINT ledger_convencion_signos CHECK (
    (kind = 'sale' AND amount > 0 AND NOT es_reversa) OR
    (kind IN ('fee', 'refund', 'withholding')
     AND (amount <= 0 OR (amount > 0 AND es_reversa)))
);

COMMENT ON CONSTRAINT ledger_convencion_signos ON ledger_event IS
  'VENTAS 01 A1.1 (0117): sale > 0 y nunca es_reversa. fee/refund/withholding '
  '<= 0, o > 0 solo con es_reversa (comision o impuesto devuelto, identificado '
  'por la ingesta). Un cargo en cero sigue admitido como placeholder de '
  'liquidacion, igual que en el CHECK anterior.';

-- Base de la venta: venta sin impuesto ni envio y envio cobrado al cliente.
CREATE TABLE ledger_venta_desglose (
    ledger_event_id        BIGINT PRIMARY KEY REFERENCES ledger_event (id),
    articulo               money_amount NOT NULL,
    envio_cobrado          money_amount NOT NULL,
    moneda                 currency NOT NULL,
    articulo_original      money_amount NOT NULL,
    envio_cobrado_original money_amount NOT NULL,
    moneda_original        currency NOT NULL,
    ingest_run_id          BIGINT NOT NULL REFERENCES ingest_run (id)
);

CREATE INDEX ON ledger_venta_desglose (ingest_run_id);

COMMENT ON TABLE ledger_venta_desglose IS
  'VENTAS 01 A1.1 (0117): append-only, una fila por venta de Amazon con su '
  'base (articulo sin impuesto ni envio) y el envio que pago el cliente. '
  'articulo_original y envio_cobrado_original van en la moneda de la fuente; '
  'articulo y envio_cobrado en la moneda del importe del libro. MeLi no tiene '
  'fila: su base es el importe de la venta.';

CREATE TRIGGER ledger_venta_desglose_append_only
    BEFORE UPDATE OR DELETE ON ledger_venta_desglose
    FOR EACH ROW EXECUTE FUNCTION prohibir_mutacion();

CREATE TRIGGER ledger_venta_desglose_append_only_truncate
    BEFORE TRUNCATE ON ledger_venta_desglose
    FOR EACH STATEMENT EXECUTE FUNCTION prohibir_mutacion();

-- Copia leida del origen, por corrida y grupo contable.
CREATE TABLE ledger_copia (
    id             BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    ingest_run_id  BIGINT NOT NULL REFERENCES ingest_run (id),
    grupo          TEXT NOT NULL CHECK (grupo IN ('amazon', 'meli')),
    filas_leidas   INTEGER NOT NULL CHECK (filas_leidas >= 0),
    max_created_at TIMESTAMPTZ,
    UNIQUE (ingest_run_id, grupo)
);

CREATE INDEX ON ledger_copia (grupo, ingest_run_id);

COMMENT ON TABLE ledger_copia IS
  'VENTAS 01 A1.1 (0117): append-only. Por corrida y grupo contable de la '
  'copia de contabilidad (amazon = MX y US juntos; meli = todas sus filas), '
  'cuantas filas se leyeron y el max(created_at) de la fuente. Una fila por '
  'corrida y grupo; la frescura del libro sale de aqui (A1.3).';

CREATE TRIGGER ledger_copia_append_only
    BEFORE UPDATE OR DELETE ON ledger_copia
    FOR EACH ROW EXECUTE FUNCTION prohibir_mutacion();

CREATE TRIGGER ledger_copia_append_only_truncate
    BEFORE TRUNCATE ON ledger_copia
    FOR EACH STATEMENT EXECUTE FUNCTION prohibir_mutacion();

-- Lo vigente: ledger_event menos los eventos cuya ultima fila dice ausente.
-- Sin LATERAL: el planificador estima casi cero filas (margen A2: 9.5 s contra 69 ms).
CREATE VIEW v_ledger_vigente AS
SELECT l.*
  FROM ledger_event l
 WHERE NOT EXISTS (
       SELECT 1
         FROM ledger_presencia_evento p
        WHERE p.ledger_event_id = l.id
          AND p.estado = 'ausente'
          AND NOT EXISTS (
              SELECT 1
                FROM ledger_presencia_evento q
               WHERE q.ledger_event_id = p.ledger_event_id
                 AND q.id > p.id
          )
 );

COMMENT ON VIEW v_ledger_vigente IS
  'VENTAS 01 A1.1 (0117): ledger_event menos los eventos cuya ultima fila de '
  'ledger_presencia_evento (mayor id) dice ausente. Mismas columnas que '
  'ledger_event. Sin filas de presencia el evento esta vigente.';

GRANT SELECT ON v_ledger_vigente TO app_read, app_ingest, app_decide, app_admin;

-- v_ledger_cargo: mismo contrato de 0086 (sus 17 columnas) y un solo cambio,
-- la exclusion de las reversas hasta A2 (el neto entra con la cuenta nueva).
CREATE OR REPLACE VIEW v_ledger_cargo AS
SELECT l.id, l.platform, l.kind, l.event_date, l.observed_at, l.order_id,
       l.product_id, l.quantity, l.amount, l.amount_currency, l.item_price,
       l.item_tax, l.shipping_price, l.shipping_tax, l.fee_type,
       l.source_event_id, l.ingest_run_id
  FROM ledger_event l
 WHERE l.kind IN ('fee', 'refund', 'withholding')
   AND NOT l.es_reversa
   AND NOT (
         split_part(coalesce(l.source_event_id, ''), '|', 2) = 'fee_estimate'
         AND EXISTS (
             SELECT 1 FROM ledger_event r
              WHERE r.platform = l.platform
                AND r.order_id = l.order_id
                AND r.kind = l.kind
                AND r.fee_type IS NOT DISTINCT FROM l.fee_type
                AND NOT r.es_reversa
                AND split_part(coalesce(r.source_event_id, ''), '|', 2) <> 'fee_estimate'));

COMMENT ON VIEW v_ledger_cargo IS
  'ARREGLOS 02 D + VENTAS 01 A1.1 (0117): los cargos del libro SIN la comision '
  'estimada cuando ya llego la real del mismo pedido (misma plataforma, mismo '
  'order_id, mismo kind y fee_type) y SIN las reversas (es_reversa); el neto '
  'de las reversas entra con la cuenta nueva de A2. La leen las cuatro vistas '
  'de margen; la estimada de un pedido sin liquidar sigue contando: es el '
  'mejor costo conocido.';

GRANT SELECT ON v_ledger_cargo TO app_read, app_ingest, app_decide, app_admin;

-- Permisos: los mismos que ya tienen ledger_event y ledger_event_atribucion.
GRANT SELECT ON ledger_presencia_evento, ledger_venta_desglose, ledger_copia
    TO app_read, app_ingest, app_decide, app_admin;
GRANT INSERT ON ledger_presencia_evento, ledger_venta_desglose, ledger_copia
    TO app_ingest;
GRANT USAGE ON SEQUENCE ledger_presencia_evento_id_seq, ledger_copia_id_seq
    TO app_ingest;

DO $$
BEGIN
    IF NOT has_column_privilege('app_ingest', 'ledger_event', 'es_reversa', 'INSERT') THEN
        RAISE EXCEPTION '0117: app_ingest no puede insertar es_reversa en ledger_event';
    END IF;
    IF NOT has_table_privilege('app_read', 'v_ledger_vigente', 'SELECT') THEN
        RAISE EXCEPTION '0117: app_read no puede leer v_ledger_vigente';
    END IF;
    IF has_table_privilege('app_read', 'ledger_copia', 'INSERT') THEN
        RAISE EXCEPTION '0117: app_read no debe insertar en ledger_copia';
    END IF;
    IF NOT has_table_privilege('app_ingest', 'ledger_copia', 'INSERT') THEN
        RAISE EXCEPTION '0117: app_ingest no puede insertar en ledger_copia';
    END IF;
END $$;
