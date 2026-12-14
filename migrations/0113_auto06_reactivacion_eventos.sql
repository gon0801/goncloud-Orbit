-- sonda-aplicada: SELECT (SELECT array_agg(a.attname::text ORDER BY k.ord) FROM pg_index i CROSS JOIN LATERAL unnest(i.indkey) WITH ORDINALITY AS k(attnum, ord) JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = k.attnum WHERE i.indrelid = 'public.reactivacion_manual'::regclass AND i.indisprimary) = ARRAY['ad_entity_id', 'detectada_en']
-- 0113 (AUTO-06): reactivacion_manual pasa a un evento por deteccion.
--
-- Con la PK en ad_entity_id una entidad tenia una sola deteccion para
-- siempre: una segunda reactivacion del dueno (Orbit volvio a pausar y el
-- dueno volvio a encender) no podia abrir su propia gracia. La PK pasa a
-- (ad_entity_id, detectada_en); la gracia corre 7 dias desde la deteccion
-- mas reciente (docs/APPLY.md §3.3). Triggers append-only, FK y GRANTs de
-- 0002 no cambian.
--
-- Sin BEGIN/COMMIT: tools/despliegue/desplegar.sh la aplica en una sola
-- transaccion (psql -1). No re-runnable. Reversa:
-- 0113_reversa_auto06_reactivacion_eventos.sql.

ALTER TABLE reactivacion_manual
    DROP CONSTRAINT reactivacion_manual_pkey,
    ADD CONSTRAINT reactivacion_manual_pkey PRIMARY KEY (ad_entity_id, detectada_en);

COMMENT ON TABLE reactivacion_manual IS
  'Hecho PURO (append-only por prohibir_mutacion): una fila por cada vez que '
  'el aplicador ve ENABLED una entidad con una pausa propia verificada '
  'posterior a su deteccion anterior (el dueno la volvio a encender). La '
  'gracia de 7d corre desde la deteccion mas reciente; una pausa propia ya '
  'detectada no abre otra. Solo el aplicador escribe (INSERT exclusivo de '
  'app_decide); el sync no toca esta tabla. AUTO-06 (0113): antes la PK era '
  'ad_entity_id y la gracia no terminaba nunca.';
