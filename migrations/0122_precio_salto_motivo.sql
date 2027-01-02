-- ARREGLOS 05 (punto 11 del encargo precios): el motivo de lo saltado deja
-- de ser invisible. `aplicar` puede devolver estado='saltado' sin fila en
-- `precio_cambio` (el trigger de nacimiento exige `aplicado = true` para una
-- decision live, y un salto no es un error del ledger): hoy el motivo solo
-- vive en el log de la corrida. `precio_salto` es append-only, una fila por
-- (decision, corrida), con el motivo de vocabulario CERRADO (espejo de
-- `app/precio/corrida.py::MOTIVOS_SALTO_PRECIO`; el test espejo los mantiene
-- sincronizados) y el detalle crudo cuando el motivo trae valores.
BEGIN;

CREATE TABLE precio_salto (
    id          BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    decision_id BIGINT NOT NULL REFERENCES precio_decision (id),
    corrida_id  BIGINT NOT NULL REFERENCES precio_corrida (id),
    motivo      TEXT NOT NULL,
    detalle     TEXT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT precio_salto_una_por_corrida UNIQUE (decision_id, corrida_id),
    CONSTRAINT precio_salto_motivo_valido
        CHECK (motivo IN ('en_promocion', 'ya_aplicado', 'precio_vivo_distinto',
                          'sin_precio_vivo', 'listing_con_cambio_abierto',
                          'variante_sin_mapear'))
);
CREATE INDEX precio_salto_por_corrida ON precio_salto (corrida_id);
CREATE TRIGGER precio_salto_append_only
    BEFORE UPDATE OR DELETE ON precio_salto
    FOR EACH ROW EXECUTE FUNCTION prohibir_mutacion();

COMMENT ON TABLE precio_salto IS
  'ARREGLOS 05 (punto 11): un salto de `aplicar` por (decision, corrida) con '
  'su motivo cerrado. Append-only por trigger; idempotente por UNIQUE: una '
  'corrida que reintenta el mismo dia no duplica. El salto NO escribe en '
  '`precio_cambio` (el trigger de nacimiento exige `aplicado = true` en una '
  'decision live) y NO cuenta como error ni como escrita: el freno por error '
  'no lo ve.';
COMMENT ON COLUMN precio_salto.motivo IS
  'Vocabulario cerrado, espejo de app/precio/corrida.py::MOTIVOS_SALTO_PRECIO. '
  'precio_vivo_distinto: el precio vivo de Amazon difiere del esperado; '
  'ya_aplicado: el vivo ya es el destino; en_promocion: hay descuento '
  'vigente; sin_precio_vivo: la lectura del vivo fallo; '
  'listing_con_cambio_abierto: hay un cambio pendiente o enviado; '
  'variante_sin_mapear: un miembro sin product_id.';
COMMENT ON COLUMN precio_salto.detalle IS
  'El motivo crudo cuando trae valores (p.ej. el vivo y el esperado de '
  'precio_vivo_distinto); NULL en los motivos sin parametros.';

GRANT SELECT ON precio_salto TO app_read, app_admin;
GRANT INSERT ON precio_salto TO app_decide;
GRANT USAGE ON SEQUENCE precio_salto_id_seq TO app_decide;

DO $$
BEGIN
    IF NOT has_table_privilege('app_decide', 'precio_salto', 'INSERT') THEN
        RAISE EXCEPTION '0122: app_decide debe registrar los saltos';
    END IF;
    IF has_table_privilege('app_decide', 'precio_salto', 'UPDATE')
       OR has_table_privilege('app_decide', 'precio_salto', 'DELETE') THEN
        RAISE EXCEPTION '0122: precio_salto es append-only (app_decide)';
    END IF;
    IF has_table_privilege('app_ingest', 'precio_salto', 'INSERT') THEN
        RAISE EXCEPTION '0122: app_ingest no debe registrar saltos';
    END IF;
    IF NOT has_table_privilege('app_read', 'precio_salto', 'SELECT') THEN
        RAISE EXCEPTION '0122: app_read debe leer precio_salto';
    END IF;
END $$;

COMMIT;
