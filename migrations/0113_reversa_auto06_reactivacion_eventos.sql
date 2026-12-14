-- 0113 reversa (AUTO-06): vuelve la PK de reactivacion_manual a ad_entity_id.
--
-- Se niega con un mensaje claro si alguna entidad ya tiene dos o mas
-- detecciones: la tabla es append-only y la historia no se borra para
-- revertir. En ese caso no se vuelve al codigo anterior a AUTO-06, que con la
-- PK compuesta agregaria una deteccion falsa por descarte: se corrige hacia
-- adelante (plan AUTO-06, "Contrato de vuelta atras"). Si no, restaura la PK
-- y el COMMENT de 0002.
--
-- Sin BEGIN/COMMIT: la aplica el procedimiento de reversa en una transaccion.

DO $$
DECLARE
    entidades BIGINT;
BEGIN
    SELECT count(*) INTO entidades
      FROM (SELECT 1 FROM reactivacion_manual
             GROUP BY ad_entity_id HAVING count(*) > 1) d;
    IF entidades > 0 THEN
        RAISE EXCEPTION
            'reversa 0113: % entidades tienen mas de una deteccion en '
            'reactivacion_manual; no se borra la historia. No vuelvas al codigo '
            'anterior a AUTO-06 con esta PK: corrige hacia adelante', entidades
            USING ERRCODE = 'restrict_violation';
    END IF;
END $$;

ALTER TABLE reactivacion_manual
    DROP CONSTRAINT reactivacion_manual_pkey,
    ADD CONSTRAINT reactivacion_manual_pkey PRIMARY KEY (ad_entity_id);

COMMENT ON TABLE reactivacion_manual IS
  'Hecho PURO (append-only por prohibir_mutacion): la primera detección del '
  'ENABLED manual es la que abre la gracia de 7d; una segunda detección no '
  'mueve detectada_en (la PK lo impide) y re-detectar tras la gracia no '
  'reescribe la historia. Solo el aplicador escribe (INSERT exclusivo de '
  'app_decide; el SELECT es como toda tabla del schema, patrón 0001 — la '
  'gracia es visible en Salud): el sync no toca esta tabla (structure.py no '
  'se toca; solo el caso detectable, residual declarado en el header).';
