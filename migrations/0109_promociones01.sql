-- sonda-aplicada: SELECT to_regclass('public.promo_observacion') IS NOT NULL AND to_regclass('public.v_promo_vigente') IS NOT NULL AND EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'promo_observacion_append_only_truncate' AND NOT tgisinternal) AND EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'promo_observacion_append_only' AND NOT tgisinternal) AND has_table_privilege('app_ingest', 'promo_observacion', 'INSERT') AND has_table_privilege('app_read', 'v_promo_vigente', 'SELECT')
-- 0109 (PROMOCIONES 01, bloque 1): historia de promociones y su vista vigente.
--
-- Que hace:
--   1) Crea `promo_observacion`, append-only de verdad (Regla 5): el trigger
--      `prohibir_mutacion()` en `BEFORE UPDATE OR DELETE` y, en sentencia
--      aparte, en `BEFORE TRUNCATE`. Corregir un dato es una fila nueva de una
--      corrida nueva, nunca un UPDATE.
--   2) Crea `v_promo_vigente`: las filas de la ULTIMA corrida `ok = true` por
--      plataforma, sin ofertas con `fin` ya pasado. La edad de la foto sale de
--      `ingest_run` (columnas `corrida_iniciada_en` / `corrida_terminada_en`).
--
-- Reglas de diseno:
--   - Regla 1: `app/promos/` es el unico dueno del descuento temporal; esta
--     tabla no toca precios, catalogo ni el motor.
--   - Regla 4: cada monto es `money_amount` con su `currency`; la pareja con la
--     plataforma se exige en el CHECK (MeLi y Amazon MX en MXN; Amazon US en
--     USD), como el trigger de `ads_metric_observation`.
--   - La llave incluye `fuente` (precision del plan): la misma oferta leida por
--     `por_promocion` y por `por_publicacion` se guarda dos veces, una por ruta,
--     y ninguna tumba a la otra con `UniqueViolation`.
--   - `crudo` guarda la fila saneada (sin NUL, sin secretos) para reconstruir
--     lo que dijo la plataforma sin volver a llamarla.
--   - Sin `promo_aviso`: decision 3 de David, cero avisos de Telegram.
--
-- Sin BEGIN/COMMIT: tools/despliegue/desplegar.sh la aplica en una sola
-- transaccion (psql -1). No re-runnable. Reversa:
-- 0109_reversa_promociones01.sql (excluida del despliegue por `*_reversa_*`,
-- verify/Launch.md).

CREATE TABLE promo_observacion (
    id                BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    ingest_run_id     BIGINT       NOT NULL REFERENCES ingest_run (id),
    platform          platform     NOT NULL,
    fuente            TEXT         NOT NULL CHECK (
        fuente IN ('por_promocion', 'por_publicacion', 'amazon_promociones', 'amazon_listings')),
    promo_ref         TEXT         NOT NULL CHECK (promo_ref <> ''),
    clave_oferta      TEXT         NOT NULL DEFAULT '',
    tipo              TEXT         NOT NULL CHECK (tipo <> ''),
    es_invitacion     BOOLEAN      NOT NULL,
    nombre            TEXT         NULL,
    inicio            TIMESTAMPTZ  NULL,
    fin               TIMESTAMPTZ  NULL,
    limite_aceptar    TIMESTAMPTZ  NULL,
    externo           TEXT         NOT NULL CHECK (externo <> ''),
    listing_id        BIGINT       NULL,
    estado            TEXT         NOT NULL CHECK (
        estado IN ('candidata', 'pendiente', 'activa', 'terminada', 'rechazada')),
    moneda            currency     NOT NULL,
    precio_lista      money_amount NULL,
    precio_promo      money_amount NULL,
    precio_min        money_amount NULL,
    precio_max        money_amount NULL,
    precio_sugerido   money_amount NULL,
    descuento_pct     NUMERIC(7,4) NULL,
    descuento_monto   money_amount NULL,
    cargo_promocion   money_amount NULL,
    paga              TEXT         NOT NULL CHECK (
        paga IN ('vendedor', 'compartido', 'plataforma', 'desconocido')),
    plataforma_pct    NUMERIC(7,4) NULL CHECK (
        plataforma_pct IS NULL OR plataforma_pct BETWEEN 0 AND 100),
    vendedor_pct      NUMERIC(7,4) NULL CHECK (
        vendedor_pct IS NULL OR vendedor_pct BETWEEN 0 AND 100),
    stock_min         INTEGER      NULL CHECK (stock_min IS NULL OR stock_min >= 0),
    stock_max         INTEGER      NULL CHECK (stock_max IS NULL OR stock_max >= 0),
    ref_plataforma    TEXT         NULL,
    crudo             JSONB        NOT NULL,
    observed_at       TIMESTAMPTZ  NOT NULL,

    -- Una oferta solo tiene precio promocional cuando corre o va a correr.
    CONSTRAINT promo_observacion_promo_solo_viva
        CHECK (precio_promo IS NULL OR estado IN ('activa', 'pendiente')),

    -- Regla 4: monto y moneda con la plataforma. El valor nulo se representa
    -- como NULL, nunca como cero.
    CONSTRAINT promo_observacion_moneda_de_la_plataforma CHECK (
        moneda = CASE platform
                     WHEN 'amazon_us' THEN 'USD'::currency
                     ELSE 'MXN'::currency
                 END),
    CONSTRAINT promo_observacion_montos_positivos CHECK (
        (precio_lista IS NULL OR precio_lista > 0)
        AND (precio_promo IS NULL OR precio_promo > 0)
        AND (precio_min IS NULL OR precio_min > 0)
        AND (precio_max IS NULL OR precio_max > 0)
        AND (precio_sugerido IS NULL OR precio_sugerido > 0)
        AND (descuento_monto IS NULL OR descuento_monto >= 0)
        AND (cargo_promocion IS NULL OR cargo_promocion >= 0)),

    -- Una fila por lectura, oferta y corrida: la `fuente` separa las dos rutas.
    CONSTRAINT promo_observacion_corrida_key
        UNIQUE (ingest_run_id, platform, fuente, promo_ref, clave_oferta, externo)
);

CREATE INDEX promo_observacion_por_corrida
    ON promo_observacion (ingest_run_id, platform);
CREATE INDEX promo_observacion_por_externo
    ON promo_observacion (platform, externo);

CREATE TRIGGER promo_observacion_append_only
    BEFORE UPDATE OR DELETE ON promo_observacion
    FOR EACH ROW EXECUTE FUNCTION prohibir_mutacion();
CREATE TRIGGER promo_observacion_append_only_truncate
    BEFORE TRUNCATE ON promo_observacion
    FOR EACH STATEMENT EXECUTE FUNCTION prohibir_mutacion();

-- Solo la ultima corrida `ok = true` de cada plataforma. Un 401 o una corrida
-- caida no puede retirar ofertas: deja de haber corrida nueva y la foto
-- anterior sigue visible (con su edad, que el lector calcula con ingest_run).
-- Una corrida ok con cero filas si limpia todo, que es un hecho observado.
--
-- La ultima corrida sale UNA sola vez (`DISTINCT ON (source)` sobre `ingest_run`,
-- 3 filas) y se une por `ingest_run_id`: una subconsulta correlacionada por fila
-- obligaria a Postgres a recorrer todas las corridas de la fuente una vez por
-- oferta (173 `por_publicacion` al dia, todas con `fin` NULL) y el costo crece
-- con los dias. El indice `promo_observacion_por_corrida` empieza por
-- `ingest_run_id` para que la vista toque solo las filas de la foto vigente.
CREATE VIEW v_promo_vigente AS
WITH ultima AS (
    SELECT DISTINCT ON (source)
           id,
           started_at,
           finished_at,
           substr(source, length('promos_') + 1)::platform AS platform
      FROM ingest_run
     WHERE ok
       AND source IN ('promos_meli', 'promos_amazon_mx', 'promos_amazon_us')
     ORDER BY source, finished_at DESC NULLS LAST, id DESC
)
SELECT o.*,
       u.started_at  AS corrida_iniciada_en,
       u.finished_at AS corrida_terminada_en
  FROM promo_observacion o
  JOIN ultima u ON u.id = o.ingest_run_id AND u.platform = o.platform
 WHERE o.fin IS NULL OR o.fin >= now();

COMMENT ON TABLE promo_observacion IS
  'PROMOCIONES 01 (0109): una foto por corrida de lo que Mercado Libre (y luego '
  'Amazon) dice de cada oferta: invitaciones candidatas, pendientes y activas, '
  'con sus precios y quien paga. Append-only (regla 5): prohibir_mutacion en '
  'UPDATE/DELETE y en TRUNCATE. La fuente separa las dos rutas de MeLi '
  '(por_promocion y por_publicacion) y el UNIQUE las deja convivir. Ningun otro '
  'escritor: el descuento temporal tiene un solo dueno, app/promos.';

COMMENT ON COLUMN promo_observacion.clave_oferta IS
  'PROMOCIONES 01: identidad de la oferta dentro de su promocion y publicacion. '
  'El ref_id del relampago es igual en las dos lecturas (29 de 29 medidos); en '
  'Amazon distingue las ventanas por su inicio. Vacio cuando no puede haber mas '
  'de una oferta.';

COMMENT ON COLUMN promo_observacion.crudo IS
  'PROMOCIONES 01: la fila que devolvio la plataforma, saneada (scrub + sin '
  'bytes NUL) para reconstruir lo dicho sin volver a llamar al API.';

COMMENT ON VIEW v_promo_vigente IS
  'PROMOCIONES 01 (0109): filas de la ultima corrida ok = true por plataforma, '
  'sin ofertas con fin ya pasado. La edad de la foto son corrida_iniciada_en y '
  'corrida_terminada_en: un 401 no limpia la vista porque no crea corrida ok.';

GRANT SELECT, INSERT ON promo_observacion TO app_ingest;
GRANT SELECT ON promo_observacion TO app_decide, app_read;
GRANT USAGE, SELECT ON SEQUENCE promo_observacion_id_seq TO app_ingest;
GRANT SELECT ON v_promo_vigente TO app_ingest, app_decide, app_read;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
          FROM pg_trigger
         WHERE tgname = 'promo_observacion_append_only'
           AND NOT tgisinternal
    ) OR NOT EXISTS (
        SELECT 1
          FROM pg_trigger
         WHERE tgname = 'promo_observacion_append_only_truncate'
           AND NOT tgisinternal
    ) THEN
        RAISE EXCEPTION '0109: faltan los triggers de append-only de promo_observacion';
    END IF;
    IF to_regclass('public.v_promo_vigente') IS NULL THEN
        RAISE EXCEPTION '0109: falta la vista v_promo_vigente';
    END IF;
    IF NOT has_table_privilege('app_ingest', 'promo_observacion', 'INSERT')
       OR NOT has_table_privilege('app_ingest', 'promo_observacion', 'SELECT')
       OR NOT has_table_privilege('app_decide', 'promo_observacion', 'SELECT')
       OR NOT has_table_privilege('app_read', 'promo_observacion', 'SELECT')
       OR NOT has_table_privilege('app_read', 'v_promo_vigente', 'SELECT')
       OR NOT has_sequence_privilege('app_ingest', 'promo_observacion_id_seq', 'USAGE')
       OR has_table_privilege('app_read', 'promo_observacion', 'INSERT')
       OR has_table_privilege('app_decide', 'promo_observacion', 'INSERT')
       OR has_table_privilege('app_ingest', 'promo_observacion', 'UPDATE')
       OR has_table_privilege('app_ingest', 'promo_observacion', 'DELETE')
       OR has_table_privilege('app_read', 'promo_observacion', 'UPDATE') THEN
        RAISE EXCEPTION '0109: privilegios de promo_observacion incorrectos';
    END IF;
END $$;
