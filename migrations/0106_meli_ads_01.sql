-- sonda-aplicada: SELECT to_regclass('public.meli_ads_campana_obs') IS NOT NULL AND to_regclass('public.meli_ads_anuncio_obs') IS NOT NULL AND to_regclass('public.meli_ads_campana_estado_obs') IS NOT NULL AND to_regclass('public.meli_ads_anuncio_estado_obs') IS NOT NULL AND to_regclass('public.meli_ads_evaluacion') IS NOT NULL AND to_regclass('public.meli_ads_propuesta') IS NOT NULL AND to_regclass('public.v_meli_ads_campana_latest') IS NOT NULL AND to_regclass('public.v_meli_ads_anuncio_latest') IS NOT NULL AND to_regclass('public.v_meli_ads_campana_estado_actual') IS NOT NULL AND to_regclass('public.v_meli_ads_anuncio_estado_actual') IS NOT NULL AND EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'meli_ads_propuesta_transicion' AND NOT tgisinternal) AND EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'meli_ads_campana_obs_append_only_truncate' AND NOT tgisinternal) AND to_regclass('public.meli_ads_propuesta_entidad_modo_abierta_key') IS NOT NULL AND has_table_privilege('app_ingest', 'meli_ads_campana_obs', 'INSERT') AND has_table_privilege('app_decide', 'meli_ads_propuesta', 'UPDATE')
-- 0106 (MELI ADS 01): propuestas de Mercado Libre Product Ads en modo solo lectura.
--
-- Que hace:
--   1) Crea el subsistema propio de MeLi Ads (Forma B del diseno aprobado):
--      metricas diarias append-only por campana y por publicacion, foto
--      actual de configuracion/estado por corrida, evaluacion replayable y
--      tabla de propuestas con transiciones selladas por trigger.
--   2) Crea las vistas que atan cada lectura a la ULTIMA corrida `ok = true`:
--      `v_meli_ads_*_latest` (metricas diarias) y
--      `v_meli_ads_*_estado_actual` (foto de la ultima corrida de detalle).
--
-- Reglas de diseno:
--   - Un dueno por pieza de estado: este esquema NO toca
--     `ads_metric_observation` (cuyo dueno es `app/meli/ads_ingest.py`) ni
--     `apply_queue` (liberador de Amazon). Cero avisos, cero escritura a MeLi.
--   - Append-only de verdad (regla 5): `prohibir_mutacion()` en
--     `BEFORE UPDATE OR DELETE` y en `BEFORE TRUNCATE` (sentencia aparte) de
--     las cinco tablas de observacion/evaluacion.
--   - `meli_ads_propuesta` no es append-only: es estado vivo con transiciones
--     (`abierta -> aplicada_observada | descartada | obsoleta`) y columnas
--     inmutables congeladas por trigger. Borrar una propuesta JAMAS procede:
--     se cierra con su motivo.
--   - Montos `NUMERIC(14,4)` + moneda `currency` (regla 4); `acos_target` es
--     `NUMERIC(7,4)`, como `pausa_economica_evaluacion.target_acos_pct`.
--   - Los ciclos `A -> B -> A` no se bloquean: el unico indice de las metricas
--     diarias es `(entidad, metric_date, ingest_run_id)` y la ingesta compara
--     la huella SOLO contra la fila vigente de `v_meli_ads_*_latest`.
--   - Roles de grupo reales (`app_ingest`, `app_decide`, `app_read`,
--     `app_admin`), nunca los LOGIN `orbit_*` ni `GRANT ALL`.
--
-- Sin BEGIN/COMMIT: tools/despliegue/desplegar.sh la aplica en una sola
-- transaccion (psql -1). No re-runnable. Reversa:
-- 0106_reversa_meli_ads_01.sql (excluida del despliegue por `*_reversa_*`,
-- verify/Launch.md).

CREATE TABLE meli_ads_campana_obs (
    id                     BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    campaign_id            TEXT          NOT NULL CHECK (campaign_id <> ''),
    metric_date            DATE          NOT NULL,
    observed_at            TIMESTAMPTZ   NOT NULL,
    nombre                 TEXT          NULL,
    cost                   NUMERIC(14,4) NULL,
    direct_amount          NUMERIC(14,4) NULL,
    indirect_amount        NUMERIC(14,4) NULL,
    total_amount           NUMERIC(14,4) NULL,
    clicks                 INTEGER       NULL CHECK (clicks IS NULL OR clicks >= 0),
    prints                 INTEGER       NULL CHECK (prints IS NULL OR prints >= 0),
    units_quantity         INTEGER       NULL CHECK (units_quantity IS NULL OR units_quantity >= 0),
    organic_units_quantity INTEGER       NULL CHECK (
        organic_units_quantity IS NULL OR organic_units_quantity >= 0
    ),
    sov                    NUMERIC(9,4)  NULL CHECK (sov IS NULL OR sov >= 0),
    moneda                 currency      NOT NULL DEFAULT 'MXN' CHECK (moneda = 'MXN'),
    ingest_run_id          BIGINT        NOT NULL REFERENCES ingest_run (id),
    huella_fila            TEXT          NOT NULL CHECK (huella_fila ~ '^[0-9a-f]{64}$'),
    -- Una fila por campana, dia y corrida: jamas bloquea un valor que regresa
    -- (una venta atribuida y luego cancelada es una fila nueva).
    CONSTRAINT meli_ads_campana_obs_entidad_dia_corrida_key
        UNIQUE (campaign_id, metric_date, ingest_run_id)
);

CREATE INDEX meli_ads_campana_obs_dia_idx
    ON meli_ads_campana_obs (metric_date, campaign_id);

CREATE TRIGGER meli_ads_campana_obs_append_only
    BEFORE UPDATE OR DELETE ON meli_ads_campana_obs
    FOR EACH ROW EXECUTE FUNCTION prohibir_mutacion();
CREATE TRIGGER meli_ads_campana_obs_append_only_truncate
    BEFORE TRUNCATE ON meli_ads_campana_obs
    FOR EACH STATEMENT EXECUTE FUNCTION prohibir_mutacion();

CREATE TABLE meli_ads_anuncio_obs (
    id              BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    item_id         TEXT          NOT NULL CHECK (item_id <> ''),
    metric_date     DATE          NOT NULL,
    observed_at     TIMESTAMPTZ   NOT NULL,
    campaign_id     TEXT          NULL,
    titulo          TEXT          NULL,
    permalink       TEXT          NULL,
    cost            NUMERIC(14,4) NULL,
    direct_amount   NUMERIC(14,4) NULL,
    indirect_amount NUMERIC(14,4) NULL,
    total_amount    NUMERIC(14,4) NULL,
    clicks          INTEGER       NULL CHECK (clicks IS NULL OR clicks >= 0),
    prints          INTEGER       NULL CHECK (prints IS NULL OR prints >= 0),
    direct_units    INTEGER       NULL CHECK (direct_units IS NULL OR direct_units >= 0),
    indirect_units  INTEGER       NULL CHECK (indirect_units IS NULL OR indirect_units >= 0),
    units_quantity  INTEGER       NULL CHECK (units_quantity IS NULL OR units_quantity >= 0),
    moneda          currency      NOT NULL DEFAULT 'MXN' CHECK (moneda = 'MXN'),
    ingest_run_id   BIGINT        NOT NULL REFERENCES ingest_run (id),
    huella_fila     TEXT          NOT NULL CHECK (huella_fila ~ '^[0-9a-f]{64}$'),
    CONSTRAINT meli_ads_anuncio_obs_entidad_dia_corrida_key
        UNIQUE (item_id, metric_date, ingest_run_id)
);

CREATE INDEX meli_ads_anuncio_obs_dia_idx
    ON meli_ads_anuncio_obs (metric_date, item_id);

CREATE TRIGGER meli_ads_anuncio_obs_append_only
    BEFORE UPDATE OR DELETE ON meli_ads_anuncio_obs
    FOR EACH ROW EXECUTE FUNCTION prohibir_mutacion();
CREATE TRIGGER meli_ads_anuncio_obs_append_only_truncate
    BEFORE TRUNCATE ON meli_ads_anuncio_obs
    FOR EACH STATEMENT EXECUTE FUNCTION prohibir_mutacion();

CREATE TABLE meli_ads_campana_estado_obs (
    id             BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    campaign_id    TEXT          NOT NULL CHECK (campaign_id <> ''),
    observed_at    TIMESTAMPTZ   NOT NULL,
    nombre         TEXT          NULL,
    status         TEXT          NULL,
    strategy       TEXT          NULL,
    budget         NUMERIC(14,4) NULL CHECK (budget IS NULL OR budget >= 0),
    acos_target    NUMERIC(7,4)  NULL CHECK (acos_target IS NULL OR acos_target >= 0),
    moneda         currency      NOT NULL DEFAULT 'MXN' CHECK (moneda = 'MXN'),
    ingest_run_id  BIGINT        NOT NULL REFERENCES ingest_run (id),
    -- Una foto por entidad y corrida: sin deduplicar por contenido entre
    -- corridas (asi `A -> B -> A` y `$240 -> $288 -> $240` son observables).
    CONSTRAINT meli_ads_campana_estado_obs_corrida_key
        UNIQUE (campaign_id, ingest_run_id)
);

CREATE TRIGGER meli_ads_campana_estado_obs_append_only
    BEFORE UPDATE OR DELETE ON meli_ads_campana_estado_obs
    FOR EACH ROW EXECUTE FUNCTION prohibir_mutacion();
CREATE TRIGGER meli_ads_campana_estado_obs_append_only_truncate
    BEFORE TRUNCATE ON meli_ads_campana_estado_obs
    FOR EACH STATEMENT EXECUTE FUNCTION prohibir_mutacion();

CREATE TABLE meli_ads_anuncio_estado_obs (
    id                     BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    item_id                TEXT          NOT NULL CHECK (item_id <> ''),
    observed_at            TIMESTAMPTZ   NOT NULL,
    campaign_id            TEXT          NULL,
    titulo                 TEXT          NULL,
    permalink              TEXT          NULL,
    ad_status              TEXT          NULL,
    status_raw             TEXT          NULL,
    recommended            BOOLEAN       NULL,
    -- Totales 30d del API leidos en la corrida: confirman `$0 ventas` en
    -- `pausar_fuga_30d` y delatan atribucion tardia (> 7d) en
    -- `ajustar_acos_margen`.
    total_amount_30d_api   NUMERIC(14,4) NULL,
    cost_30d_api           NUMERIC(14,4) NULL,
    moneda                 currency      NOT NULL DEFAULT 'MXN' CHECK (moneda = 'MXN'),
    ingest_run_id          BIGINT        NOT NULL REFERENCES ingest_run (id),
    CONSTRAINT meli_ads_anuncio_estado_obs_corrida_key
        UNIQUE (item_id, ingest_run_id)
);

CREATE TRIGGER meli_ads_anuncio_estado_obs_append_only
    BEFORE UPDATE OR DELETE ON meli_ads_anuncio_estado_obs
    FOR EACH ROW EXECUTE FUNCTION prohibir_mutacion();
CREATE TRIGGER meli_ads_anuncio_estado_obs_append_only_truncate
    BEFORE TRUNCATE ON meli_ads_anuncio_estado_obs
    FOR EACH STATEMENT EXECUTE FUNCTION prohibir_mutacion();

CREATE TABLE meli_ads_evaluacion (
    id          BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    fecha_corte DATE        NOT NULL,
    decided_at  TIMESTAMPTZ NOT NULL,
    modo        TEXT        NOT NULL CHECK (modo IN ('shadow', 'live')),
    politica    TEXT        NOT NULL CHECK (politica <> ''),
    -- `entrada` congela los insumos de la regla pura (replay determinista);
    -- `resultado` congela lo que se propuso y lo que se cerro.
    entrada     JSONB       NOT NULL,
    resultado   JSONB       NOT NULL
);

CREATE INDEX meli_ads_evaluacion_fecha_idx
    ON meli_ads_evaluacion (fecha_corte DESC, id DESC);

CREATE TRIGGER meli_ads_evaluacion_append_only
    BEFORE UPDATE OR DELETE ON meli_ads_evaluacion
    FOR EACH ROW EXECUTE FUNCTION prohibir_mutacion();
CREATE TRIGGER meli_ads_evaluacion_append_only_truncate
    BEFORE TRUNCATE ON meli_ads_evaluacion
    FOR EACH STATEMENT EXECUTE FUNCTION prohibir_mutacion();

CREATE TABLE meli_ads_propuesta (
    id               BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tipo             TEXT          NOT NULL CHECK (tipo IN (
                         'subir_presupuesto', 'pausar_fuga_30d',
                         'ajustar_acos_margen', 'incluir_publicacion')),
    nivel            TEXT          NOT NULL CHECK (nivel IN ('campaign', 'item')),
    entidad_id       TEXT          NOT NULL CHECK (entidad_id <> ''),
    modo             TEXT          NOT NULL CHECK (modo IN ('shadow', 'live')),
    estado           TEXT          NOT NULL CHECK (estado IN (
                         'abierta', 'aplicada_observada', 'descartada', 'obsoleta')),
    titulo           TEXT          NOT NULL CHECK (titulo <> ''),
    accion_humana    TEXT          NOT NULL CHECK (accion_humana <> ''),
    resumen          TEXT          NOT NULL CHECK (resumen <> ''),
    dinero_en_juego  NUMERIC(14,4) NULL,
    moneda           currency      NOT NULL DEFAULT 'MXN' CHECK (moneda = 'MXN'),
    snapshot_antes   JSONB         NOT NULL,
    valores_sugeridos JSONB        NOT NULL,
    contexto         JSONB         NOT NULL,
    evaluacion_id    BIGINT        NOT NULL REFERENCES meli_ads_evaluacion (id),
    abierta_el       TIMESTAMPTZ   NOT NULL,
    cerrada_el       TIMESTAMPTZ   NULL,
    cierre_motivo    TEXT          NULL CHECK (cierre_motivo IS NULL OR cierre_motivo <> ''),
    descartada_por   TEXT          NULL CHECK (descartada_por IS NULL OR descartada_por <> ''),
    descartada_hasta DATE          NULL,
    medicion_14d     JSONB         NULL,
    medida_el        TIMESTAMPTZ   NULL,
    -- Coherencia de cierre (seccion 3.2 del diseno): abierta no lleva NADA de
    -- cierre; descartada lleva sus tres columnas; aplicada_observada y
    -- obsoleta llevan fecha y motivo; la medicion 14d solo existe una vez
    -- sobre una aplicada_observada.
    CONSTRAINT meli_ads_propuesta_abierta_sin_cierre CHECK (
        estado <> 'abierta'
        OR (cerrada_el IS NULL AND cierre_motivo IS NULL AND descartada_por IS NULL
            AND descartada_hasta IS NULL AND medicion_14d IS NULL AND medida_el IS NULL)
    ),
    CONSTRAINT meli_ads_propuesta_descartada_coherente CHECK (
        estado <> 'descartada'
        OR (cerrada_el IS NOT NULL AND descartada_por IS NOT NULL
            AND descartada_hasta IS NOT NULL)
    ),
    CONSTRAINT meli_ads_propuesta_cerrada_coherente CHECK (
        estado NOT IN ('aplicada_observada', 'obsoleta')
        OR (cerrada_el IS NOT NULL AND cierre_motivo IS NOT NULL)
    ),
    CONSTRAINT meli_ads_propuesta_medicion_coherente CHECK (
        medicion_14d IS NULL
        OR (estado = 'aplicada_observada' AND medida_el IS NOT NULL)
    )
);

-- Una sola propuesta ABIERTA por (tipo, nivel, entidad, modo): live arranca
-- limpio aunque shadow tenga la misma propuesta abierta.
CREATE UNIQUE INDEX meli_ads_propuesta_entidad_modo_abierta_key
    ON meli_ads_propuesta (tipo, nivel, entidad_id, modo)
    WHERE estado = 'abierta';

CREATE INDEX meli_ads_propuesta_estado_idx
    ON meli_ads_propuesta (modo, estado, id DESC);

-- Sello de transiciones: las columnas inmutables jamas cambian y solo se
-- permite `abierta -> aplicada_observada | descartada | obsoleta`, mas
-- rellenar `medicion_14d` + `medida_el` UNA sola vez sobre una
-- aplicada_observada. Nada mas se mueve.
CREATE FUNCTION meli_ads_propuesta_transicion() RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, public
AS $$
BEGIN
    IF NEW.tipo IS DISTINCT FROM OLD.tipo
       OR NEW.nivel IS DISTINCT FROM OLD.nivel
       OR NEW.entidad_id IS DISTINCT FROM OLD.entidad_id
       OR NEW.modo IS DISTINCT FROM OLD.modo
       OR NEW.titulo IS DISTINCT FROM OLD.titulo
       OR NEW.accion_humana IS DISTINCT FROM OLD.accion_humana
       OR NEW.resumen IS DISTINCT FROM OLD.resumen
       OR NEW.dinero_en_juego IS DISTINCT FROM OLD.dinero_en_juego
       OR NEW.moneda IS DISTINCT FROM OLD.moneda
       OR NEW.snapshot_antes IS DISTINCT FROM OLD.snapshot_antes
       OR NEW.valores_sugeridos IS DISTINCT FROM OLD.valores_sugeridos
       OR NEW.contexto IS DISTINCT FROM OLD.contexto
       OR NEW.evaluacion_id IS DISTINCT FROM OLD.evaluacion_id
       OR NEW.abierta_el IS DISTINCT FROM OLD.abierta_el THEN
        RAISE EXCEPTION
            'meli_ads_propuesta %.% (%): columna inmutable de la propuesta',
            OLD.tipo, OLD.entidad_id, OLD.id
            USING ERRCODE = 'restrict_violation';
    END IF;
    -- DESCARTA SOLO EL DUENO: el evaluador (`app_decide`) cierra por efecto
    -- observado o por condicion, pero no puede firmar un descarte como si
    -- fuera el humano. La separacion la hace cumplir la base, no solo la API.
    IF NEW.estado = 'descartada'
       AND NOT pg_has_role(current_user, 'app_admin', 'MEMBER') THEN
        RAISE EXCEPTION
            'meli_ads_propuesta %.% (%): solo el dueno (app_admin) descarta',
            OLD.tipo, OLD.entidad_id, OLD.id
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    -- Las columnas del descarte no se escriben en un cierre que no es descarte.
    IF (NEW.descartada_por IS DISTINCT FROM OLD.descartada_por
        OR NEW.descartada_hasta IS DISTINCT FROM OLD.descartada_hasta)
       AND NEW.estado <> 'descartada' THEN
        RAISE EXCEPTION
            'meli_ads_propuesta %.% (%): solo el descarte escribe descartada_por/'
            'descartada_hasta', OLD.tipo, OLD.entidad_id, OLD.id
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF NEW.estado IS DISTINCT FROM OLD.estado
       AND (OLD.estado <> 'abierta'
            OR NEW.estado NOT IN ('aplicada_observada', 'descartada', 'obsoleta')) THEN
        RAISE EXCEPTION
            'meli_ads_propuesta % (%): transicion no permitida % -> %',
            OLD.entidad_id, OLD.id, OLD.estado, NEW.estado
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF (NEW.medicion_14d IS DISTINCT FROM OLD.medicion_14d
        OR NEW.medida_el IS DISTINCT FROM OLD.medida_el)
       AND NOT (OLD.estado = 'aplicada_observada'
                AND NEW.estado = 'aplicada_observada'
                AND OLD.medida_el IS NULL
                AND NEW.medida_el IS NOT NULL
                AND NEW.medicion_14d IS NOT NULL) THEN
        RAISE EXCEPTION
            'meli_ads_propuesta % (%): la medicion 14d se guarda UNA vez y solo '
            'sobre una propuesta aplicada_observada', OLD.entidad_id, OLD.id
            USING ERRCODE = 'restrict_violation';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER meli_ads_propuesta_transicion
    BEFORE UPDATE ON meli_ads_propuesta
    FOR EACH ROW EXECUTE FUNCTION meli_ads_propuesta_transicion();

-- El mismo candado al INSERT: el evaluador (`app_decide`) inserta propuestas
-- abiertas, jamas una ya descartada con un actor falso (el descarte nace del
-- humano por el endpoint admin).
CREATE FUNCTION meli_ads_propuesta_alta_descarte() RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, public
AS $$
BEGIN
    IF NEW.estado = 'descartada'
       AND NOT pg_has_role(current_user, 'app_admin', 'MEMBER') THEN
        RAISE EXCEPTION
            'meli_ads_propuesta %.% (%): solo el dueno (app_admin) descarta',
            NEW.tipo, NEW.entidad_id, NEW.id
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER meli_ads_propuesta_alta_descarte
    BEFORE INSERT ON meli_ads_propuesta
    FOR EACH ROW EXECUTE FUNCTION meli_ads_propuesta_alta_descarte();

-- Una propuesta NUNCA se borra: se cierra con estado y motivo (la historia de
-- lo propuesto es el rastro de la decision).
CREATE FUNCTION meli_ads_propuesta_prohibir_borrado() RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, public
AS $$
BEGIN
    RAISE EXCEPTION
        'La tabla meli_ads_propuesta no se borra: una propuesta se cierra con '
        'estado (descartada u obsoleta) y su motivo.'
        USING ERRCODE = 'restrict_violation';
END;
$$;

CREATE TRIGGER meli_ads_propuesta_prohibir_delete
    BEFORE DELETE ON meli_ads_propuesta
    FOR EACH ROW EXECUTE FUNCTION meli_ads_propuesta_prohibir_borrado();
CREATE TRIGGER meli_ads_propuesta_prohibir_truncate
    BEFORE TRUNCATE ON meli_ads_propuesta
    FOR EACH STATEMENT EXECUTE FUNCTION meli_ads_propuesta_prohibir_borrado();

-- Vistas de metricas diarias: solo corridas `ok = true` y la ultima
-- observacion por entidad y dia (ciclos `A -> B -> A` muestran el valor real).
CREATE VIEW v_meli_ads_campana_latest AS
SELECT DISTINCT ON (o.campaign_id, o.metric_date) o.*
  FROM meli_ads_campana_obs o
  JOIN ingest_run r ON r.id = o.ingest_run_id AND r.ok = true
 ORDER BY o.campaign_id, o.metric_date, o.observed_at DESC, o.id DESC;

CREATE VIEW v_meli_ads_anuncio_latest AS
SELECT DISTINCT ON (o.item_id, o.metric_date) o.*
  FROM meli_ads_anuncio_obs o
  JOIN ingest_run r ON r.id = o.ingest_run_id AND r.ok = true
 ORDER BY o.item_id, o.metric_date, o.observed_at DESC, o.id DESC;

-- Vistas de estado actual: ESTRICTAMENTE la ultima corrida de detalle `ok`.
-- Un anuncio ausente de esa corrida deja de salir; una corrida fallida o un
-- backfill (`source = 'meli_ads_backfill'`) no mueven la foto.
CREATE VIEW v_meli_ads_campana_estado_actual AS
SELECT o.*
  FROM meli_ads_campana_estado_obs o
 WHERE o.ingest_run_id = (
       SELECT r.id
         FROM ingest_run r
        WHERE r.source = 'meli_ads_detalle' AND r.ok = true
        ORDER BY r.finished_at DESC, r.id DESC
        LIMIT 1
 );

CREATE VIEW v_meli_ads_anuncio_estado_actual AS
SELECT o.*
  FROM meli_ads_anuncio_estado_obs o
 WHERE o.ingest_run_id = (
       SELECT r.id
         FROM ingest_run r
        WHERE r.source = 'meli_ads_detalle' AND r.ok = true
        ORDER BY r.finished_at DESC, r.id DESC
        LIMIT 1
 );

COMMENT ON TABLE meli_ads_campana_obs IS
  'MELI ADS 01 (0106): metricas diarias por campana de Mercado Libre Product '
  'Ads, append-only (regla 5). La ingesta inserta una fila nueva por corrida '
  'solo cuando la huella difiere de la vigente en v_meli_ads_campana_latest: '
  'asi un dia estable no crece y un valor que regresa (A -> B -> A) se '
  'inserta. Ningun otro escritor: ads_metric_observation sigue siendo del '
  'ingestor de contabilidad (app/meli/ads_ingest.py).';

COMMENT ON TABLE meli_ads_anuncio_obs IS
  'MELI ADS 01 (0106): metricas diarias por publicacion (item_id) de Mercado '
  'Libre Product Ads, append-only. Mismo contrato de huella y de ciclos '
  'A -> B -> A que meli_ads_campana_obs.';

COMMENT ON TABLE meli_ads_campana_estado_obs IS
  'MELI ADS 01 (0106): foto de configuracion/estado de cada campana devuelta '
  'por MeLi en cada corrida (budget, acos_target, status, strategy son la '
  'foto del observed_at, NO valores retroactivos). Append-only por '
  'UNIQUE(campaign_id, ingest_run_id); v_meli_ads_campana_estado_actual lee '
  'solo la ultima corrida de detalle ok = true. El budget historico por dia '
  'es la unica fuente del "topo el 90 por ciento" en subir_presupuesto.';

COMMENT ON TABLE meli_ads_anuncio_estado_obs IS
  'MELI ADS 01 (0106): foto de estado de cada publicacion en cada corrida, '
  'mas los totales 30d del API (total_amount_30d_api, cost_30d_api) que '
  'confirman un cero de ventas y delatan atribucion tardia. Un anuncio '
  'ausente de la ultima corrida ok deja de aparecer en '
  'v_meli_ads_anuncio_estado_actual (sin borrar historia).';

COMMENT ON TABLE meli_ads_evaluacion IS
  'MELI ADS 01 (0106): una fila por corrida de la politica pura. `entrada` '
  'congela los insumos completos para el replay determinista; `resultado` '
  'congela propuestas abiertas, cierres y mediciones. Append-only.';

COMMENT ON TABLE meli_ads_propuesta IS
  'MELI ADS 01 (0106): propuesta SOLO LECTURA para el humano (el alcance del '
  'modulo prohibe escribir en MeLi). Estado vivo con transiciones selladas: '
  'abierta -> aplicada_observada | descartada | obsoleta. Las columnas que '
  'explican la propuesta son inmutables; la medicion 14d se guarda una sola '
  'vez sobre aplicada_observada. Una propuesta nunca se borra. El indice '
  'unico parcial permite una abierta por (tipo, nivel, entidad, modo) para '
  'que live arranque limpio aunque shadow tenga la suya.';

GRANT SELECT, INSERT ON meli_ads_campana_obs TO app_ingest;
GRANT SELECT ON meli_ads_campana_obs TO app_decide, app_read;
GRANT USAGE, SELECT ON SEQUENCE meli_ads_campana_obs_id_seq TO app_ingest;

GRANT SELECT, INSERT ON meli_ads_anuncio_obs TO app_ingest;
GRANT SELECT ON meli_ads_anuncio_obs TO app_decide, app_read;
GRANT USAGE, SELECT ON SEQUENCE meli_ads_anuncio_obs_id_seq TO app_ingest;

GRANT SELECT, INSERT ON meli_ads_campana_estado_obs TO app_ingest;
GRANT SELECT ON meli_ads_campana_estado_obs TO app_decide, app_read;
GRANT USAGE, SELECT ON SEQUENCE meli_ads_campana_estado_obs_id_seq TO app_ingest;

GRANT SELECT, INSERT ON meli_ads_anuncio_estado_obs TO app_ingest;
GRANT SELECT ON meli_ads_anuncio_estado_obs TO app_decide, app_read;
GRANT USAGE, SELECT ON SEQUENCE meli_ads_anuncio_estado_obs_id_seq TO app_ingest;

GRANT SELECT, INSERT ON meli_ads_evaluacion TO app_decide;
GRANT SELECT ON meli_ads_evaluacion TO app_read;
GRANT USAGE, SELECT ON SEQUENCE meli_ads_evaluacion_id_seq TO app_decide;

GRANT SELECT, INSERT, UPDATE ON meli_ads_propuesta TO app_decide;
GRANT SELECT, UPDATE ON meli_ads_propuesta TO app_admin;
GRANT SELECT ON meli_ads_propuesta TO app_read;
GRANT USAGE, SELECT ON SEQUENCE meli_ads_propuesta_id_seq TO app_decide;

-- Las vistas exponen la foto vigente: la ingesta las lee para comparar la
-- huella antes de insertar; decide y read proyectan propuestas y cortes.
GRANT SELECT ON v_meli_ads_campana_latest TO app_ingest, app_decide, app_read;
GRANT SELECT ON v_meli_ads_anuncio_latest TO app_ingest, app_decide, app_read;
GRANT SELECT ON v_meli_ads_campana_estado_actual TO app_decide, app_read;
GRANT SELECT ON v_meli_ads_anuncio_estado_actual TO app_decide, app_read;

DO $$
BEGIN
    IF NOT has_table_privilege('app_ingest', 'meli_ads_campana_obs', 'INSERT')
       OR NOT has_table_privilege('app_ingest', 'meli_ads_anuncio_obs', 'INSERT')
       OR NOT has_table_privilege('app_ingest', 'meli_ads_campana_estado_obs', 'INSERT')
       OR NOT has_table_privilege('app_ingest', 'meli_ads_anuncio_estado_obs', 'INSERT')
       OR NOT has_table_privilege('app_decide', 'meli_ads_evaluacion', 'INSERT')
       OR NOT has_table_privilege('app_decide', 'meli_ads_propuesta', 'UPDATE')
       OR NOT has_table_privilege('app_admin', 'meli_ads_propuesta', 'UPDATE')
       OR NOT has_table_privilege('app_read', 'meli_ads_propuesta', 'SELECT')
       OR NOT has_table_privilege('app_read', 'v_meli_ads_campana_latest', 'SELECT')
       OR NOT has_sequence_privilege('app_ingest', 'meli_ads_campana_obs_id_seq', 'USAGE')
       OR NOT has_sequence_privilege('app_decide', 'meli_ads_propuesta_id_seq', 'USAGE')
       OR has_table_privilege('app_read', 'meli_ads_campana_obs', 'INSERT')
       OR has_table_privilege('app_ingest', 'meli_ads_campana_obs', 'UPDATE')
       OR has_table_privilege('app_decide', 'meli_ads_propuesta', 'DELETE')
       OR has_table_privilege('app_read', 'meli_ads_propuesta', 'UPDATE') THEN
        RAISE EXCEPTION '0106: privilegios de MeLi Ads incorrectos';
    END IF;
END $$;
