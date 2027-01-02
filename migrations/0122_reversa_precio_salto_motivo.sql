-- Reversa de 0122_precio_salto_motivo.sql: la tabla append-only de saltos
-- deja de existir (la corrida que la escribia la vuelve a necesitar; si se
-- aplica esta reversa sin bajar el codigo, el INSERT de la corrida falla
-- con UndefinedTable y la corrida aborta: bajar codigo primero).
BEGIN;

DROP TABLE precio_salto;

COMMIT;
