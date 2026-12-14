-- sonda-aplicada: SELECT CASE WHEN to_regclass('public.presupuesto_lote') IS NULL OR to_regclass('public.presupuesto_autorizacion_total') IS NULL OR to_regclass('public.presupuesto_reversa_autorizacion') IS NULL OR to_regclass('public.presupuesto_evaluacion') IS NULL OR to_regclass('public.v_presupuesto_lote_estado') IS NULL THEN false ELSE EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = 'public' AND table_name = 'decision' AND column_name = 'presupuesto_lote_id') AND EXISTS (SELECT 1 FROM pg_indexes WHERE schemaname = 'public' AND indexname = 'decision_unica_budget_lote') AND EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = 'public.decision_sin_aplicar'::regclass AND conname = 'decision_sin_aplicar_motivo_check' AND pg_get_constraintdef(oid) LIKE '%autorizacion_vencida%') AND has_table_privilege('app_decide', 'public.presupuesto_lote', 'INSERT') AND has_table_privilege('app_decide', 'public.presupuesto_evaluacion', 'INSERT') AND has_table_privilege('app_decide', 'public.ads_campana_config_observation', 'INSERT') AND has_table_privilege('app_admin', 'public.presupuesto_autorizacion_total', 'INSERT') AND has_table_privilege('app_admin', 'public.presupuesto_reversa_autorizacion', 'INSERT') END
-- 0112 (AUTO-05, AUTO05-03): persistencia append-only de presupuestos automaticos.
--
-- Numeracion 0112: 0105..0111 ya existen en master (pausa economica v2, MeLi Ads,
-- MeLi Campanas y Promociones 01/02). Reversa: 0112_reversa_auto05_presupuesto.sql.
-- Sin BEGIN/COMMIT: tools/despliegue/desplegar.sh envuelve la migracion en una sola
-- transaccion (psql -1).
--
-- Que crea:
--   1) `presupuesto_autorizacion_total`: autorizacion explicita de cambio del total
--      por grupo y moneda. Solo `app_admin` inserta; `app_decide` solo lee (SELECT)
--      y serializa con advisory locks (`presupuesto:<grupo>`, `presupuesto_auth:<id>`).
--   2) `presupuesto_lote`: lote inmutable de decisiones `kind='budget'` (redistribucion,
--      cambio_total, pacing, reversa) con modo_origen (`shadow` | `live`), huella unica,
--      totales en NUMERIC(14,4) + moneda explicita y enlaces 1:1 unicos.
--   3) `presupuesto_reversa_autorizacion`: autorizacion admin inmutable de reversa de
--      un lote live, sin columnas mutables; el enlace 1:1 vive en
--      `presupuesto_lote.reversa_autorizacion_id UNIQUE`.
--   4) `presupuesto_evaluacion`: registro append-only por ciclo/grupo/campana de
--      abstenciones, motivos, evidencia y frescura historica.
--   5) `decision.presupuesto_lote_id`: obligatorio para `kind='budget'`, prohibido para
--      los demas kinds; reemplaza `decision_unica_entidad_ciclo` (acotado a bid/pause/resume)
--      y suma `decision_unica_budget_lote` por `(presupuesto_lote_id, ad_entity_id)`.
--   6) Triggers de coherencia en `decision` y guard en `apply_attempt` (prohibe intentos
--      sobre lotes `shadow` y exige `tipo='reversa'` exactamente para lotes `tipo='reversa'`).
--   7) Ampliacion de `decision_sin_aplicar_motivo_check` con `base_invalida`,
--      `cambio_externo`, `orden_posterior` y `autorizacion_vencida`.
--   8) Vista `v_presupuesto_lote_estado` derivada de decisiones, intentos y confirmaciones.
--   9) GRANT INSERT en `ads_campana_config_observation` y su secuencia a `app_decide`
--      (la reversa los revoca solo si `ubicacion_evaluacion` de AUTO-04 no existe).

CREATE TABLE presupuesto_autorizacion_total (
    id          BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    grupo_id    BIGINT        NOT NULL REFERENCES campana_grupo (id),
    platform    platform      NOT NULL CHECK (platform IN ('amazon_mx', 'amazon_us')),
    moneda      currency      NOT NULL,
    total_nuevo NUMERIC(14,4) NOT NULL CHECK (total_nuevo > 0),
    destinos    JSONB         NOT NULL
                              CHECK (jsonb_typeof(destinos) = 'object' AND destinos <> '{}'::jsonb),
    revisiones  JSONB         NOT NULL
                              CHECK (jsonb_typeof(revisiones) = 'object' AND revisiones <> '{}'::jsonb),
    vence_el    TIMESTAMPTZ   NOT NULL,
    actor       TEXT          NOT NULL CHECK (btrim(actor) <> ''),
    go_literal  TEXT          NOT NULL DEFAULT 'AUTORIZAR TOTAL'
                              CHECK (go_literal = 'AUTORIZAR TOTAL'),
    creado_el   TIMESTAMPTZ   NOT NULL DEFAULT now(),
    CONSTRAINT presupuesto_auth_total_moneda_plat CHECK (
        (platform = 'amazon_mx' AND moneda = 'MXN')
        OR (platform = 'amazon_us' AND moneda = 'USD')
    )
);

CREATE INDEX presupuesto_auth_total_grupo_idx
    ON presupuesto_autorizacion_total (platform, grupo_id, id DESC);

CREATE FUNCTION presupuesto_auth_total_coherente() RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, public
AS $$
DECLARE
    v_plat platform;
BEGIN
    SELECT g.platform INTO v_plat FROM campana_grupo g WHERE g.id = NEW.grupo_id;
    IF NOT FOUND OR v_plat IS DISTINCT FROM NEW.platform THEN
        RAISE EXCEPTION
            'presupuesto_autorizacion_total: grupo % no pertenece a plataforma %',
            NEW.grupo_id, NEW.platform
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER presupuesto_auth_total_coherente
    BEFORE INSERT ON presupuesto_autorizacion_total
    FOR EACH ROW EXECUTE FUNCTION presupuesto_auth_total_coherente();

CREATE TRIGGER presupuesto_auth_total_append_only
    BEFORE UPDATE OR DELETE ON presupuesto_autorizacion_total
    FOR EACH ROW EXECUTE FUNCTION prohibir_mutacion();
CREATE TRIGGER presupuesto_auth_total_append_only_truncate
    BEFORE TRUNCATE ON presupuesto_autorizacion_total
    FOR EACH STATEMENT EXECUTE FUNCTION prohibir_mutacion();

COMMENT ON TABLE presupuesto_autorizacion_total IS
  'AUTO-05 (0112): autorizacion explicita de cambio del total de presupuesto '
  'para un grupo y moneda. Append-only: solo app_admin inserta; app_decide lee '
  'con SELECT y serializa con advisory locks (nunca SELECT FOR UPDATE).';

CREATE TABLE presupuesto_lote (
    id                      BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    huella                  TEXT          NOT NULL UNIQUE CHECK (btrim(huella) <> ''),
    cycle_id                BIGINT        NOT NULL REFERENCES optimizer_cycle (id),
    config_version_id       BIGINT        NOT NULL REFERENCES config_version (id),
    grupo_id                BIGINT        NOT NULL REFERENCES campana_grupo (id),
    platform                platform      NOT NULL CHECK (platform IN ('amazon_mx', 'amazon_us')),
    moneda                  currency      NOT NULL,
    tipo                    TEXT          NOT NULL
                                          CHECK (tipo IN ('redistribucion', 'cambio_total',
                                                          'pacing', 'reversa')),
    modo_origen             TEXT          NOT NULL CHECK (modo_origen IN ('shadow', 'live')),
    evidencia_sha256        TEXT          NOT NULL CHECK (btrim(evidencia_sha256) <> ''),
    total_antes             NUMERIC(14,4) NOT NULL CHECK (total_antes > 0),
    total_despues           NUMERIC(14,4) NOT NULL CHECK (total_despues > 0),
    autorizacion_total_id   BIGINT        NULL REFERENCES presupuesto_autorizacion_total (id),
    reversa_de_lote_id      BIGINT        NULL REFERENCES presupuesto_lote (id),
    reversa_autorizacion_id BIGINT        NULL,
    creado_el               TIMESTAMPTZ   NOT NULL DEFAULT now(),
    CONSTRAINT presupuesto_lote_moneda_plat CHECK (
        (platform = 'amazon_mx' AND moneda = 'MXN')
        OR (platform = 'amazon_us' AND moneda = 'USD')
    ),
    CONSTRAINT presupuesto_lote_redistribucion_total CHECK (
        tipo <> 'redistribucion'
        OR (total_antes = total_despues
            AND autorizacion_total_id IS NULL
            AND reversa_de_lote_id IS NULL
            AND reversa_autorizacion_id IS NULL)
    ),
    CONSTRAINT presupuesto_lote_cambio_total_auth CHECK (
        (tipo = 'cambio_total' AND modo_origen = 'live' AND autorizacion_total_id IS NOT NULL)
        OR (tipo = 'cambio_total' AND modo_origen = 'shadow')
        OR (tipo <> 'cambio_total' AND autorizacion_total_id IS NULL)
    ),
    CONSTRAINT presupuesto_lote_reversa_ref CHECK (
        (tipo = 'reversa' AND reversa_de_lote_id IS NOT NULL
         AND (modo_origen <> 'live' OR reversa_autorizacion_id IS NOT NULL))
        OR (tipo <> 'reversa' AND reversa_de_lote_id IS NULL AND reversa_autorizacion_id IS NULL)
    )
);

CREATE UNIQUE INDEX presupuesto_lote_autorizacion_live_uniq
    ON presupuesto_lote (autorizacion_total_id)
    WHERE autorizacion_total_id IS NOT NULL AND modo_origen = 'live';

CREATE UNIQUE INDEX presupuesto_lote_reversa_original_uniq
    ON presupuesto_lote (reversa_de_lote_id)
    WHERE reversa_de_lote_id IS NOT NULL;

CREATE UNIQUE INDEX presupuesto_lote_reversa_auth_uniq
    ON presupuesto_lote (reversa_autorizacion_id)
    WHERE reversa_autorizacion_id IS NOT NULL;

CREATE INDEX presupuesto_lote_grupo_idx
    ON presupuesto_lote (grupo_id, moneda, id DESC);
CREATE INDEX presupuesto_lote_plat_idx
    ON presupuesto_lote (platform, id DESC);
CREATE INDEX presupuesto_lote_evidencia_live_idx
    ON presupuesto_lote (grupo_id, moneda, evidencia_sha256)
    WHERE modo_origen = 'live';

COMMENT ON TABLE presupuesto_lote IS
  'AUTO-05 (0112): lote inmutable de decisiones de presupuesto (redistribucion, '
  'cambio_total, pacing o reversa). Sin columna mutable de estado: el estado se '
  'deriva en v_presupuesto_lote_estado desde decision, apply_attempt y '
  'decision_application.';

CREATE TABLE presupuesto_reversa_autorizacion (
    id         BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    lote_id    BIGINT      NOT NULL UNIQUE REFERENCES presupuesto_lote (id),
    actor      TEXT        NOT NULL CHECK (btrim(actor) <> ''),
    go_literal TEXT        NOT NULL CHECK (go_literal = 'REVERTIR LOTE'),
    creado_el  TIMESTAMPTZ NOT NULL DEFAULT now()
);

ALTER TABLE presupuesto_lote
    ADD CONSTRAINT presupuesto_lote_reversa_autorizacion_fk
    FOREIGN KEY (reversa_autorizacion_id)
    REFERENCES presupuesto_reversa_autorizacion (id);

CREATE FUNCTION presupuesto_reversa_auth_coherente() RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, public
AS $$
DECLARE
    v_lote presupuesto_lote%ROWTYPE;
BEGIN
    SELECT * INTO v_lote FROM presupuesto_lote WHERE id = NEW.lote_id;
    IF NOT FOUND OR v_lote.modo_origen <> 'live' OR v_lote.tipo = 'reversa' THEN
        RAISE EXCEPTION
            'presupuesto_reversa_autorizacion: el lote % debe ser live y no reversa',
            NEW.lote_id
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER presupuesto_reversa_auth_coherente
    BEFORE INSERT ON presupuesto_reversa_autorizacion
    FOR EACH ROW EXECUTE FUNCTION presupuesto_reversa_auth_coherente();

CREATE TRIGGER presupuesto_reversa_auth_append_only
    BEFORE UPDATE OR DELETE ON presupuesto_reversa_autorizacion
    FOR EACH ROW EXECUTE FUNCTION prohibir_mutacion();
CREATE TRIGGER presupuesto_reversa_auth_append_only_truncate
    BEFORE TRUNCATE ON presupuesto_reversa_autorizacion
    FOR EACH STATEMENT EXECUTE FUNCTION prohibir_mutacion();

COMMENT ON TABLE presupuesto_reversa_autorizacion IS
  'AUTO-05 (0112): autorizacion admin de reversa de un lote live. Append-only '
  'sin columnas mutables: el enlace 1:1 con la ejecucion vive unicamente en '
  'presupuesto_lote.reversa_autorizacion_id UNIQUE.';

CREATE FUNCTION presupuesto_lote_coherente() RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, public
AS $$
DECLARE
    v_grupo_plat platform;
    v_ciclo_plat platform;
    v_auth       presupuesto_autorizacion_total%ROWTYPE;
    v_orig       presupuesto_lote%ROWTYPE;
    v_ra_lote_id BIGINT;
BEGIN
    SELECT platform INTO v_grupo_plat FROM campana_grupo WHERE id = NEW.grupo_id;
    IF NOT FOUND OR v_grupo_plat IS DISTINCT FROM NEW.platform THEN
        RAISE EXCEPTION
            'presupuesto_lote: grupo % no pertenece a plataforma %',
            NEW.grupo_id, NEW.platform
            USING ERRCODE = 'check_violation';
    END IF;
    SELECT platform INTO v_ciclo_plat FROM optimizer_cycle WHERE id = NEW.cycle_id;
    IF NOT FOUND OR v_ciclo_plat IS DISTINCT FROM NEW.platform THEN
        RAISE EXCEPTION
            'presupuesto_lote: ciclo % no pertenece a plataforma %',
            NEW.cycle_id, NEW.platform
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.autorizacion_total_id IS NOT NULL THEN
        SELECT * INTO v_auth
          FROM presupuesto_autorizacion_total
         WHERE id = NEW.autorizacion_total_id;
        IF NOT FOUND
           OR v_auth.grupo_id <> NEW.grupo_id
           OR v_auth.platform <> NEW.platform
           OR v_auth.moneda <> NEW.moneda THEN
            RAISE EXCEPTION
                'presupuesto_lote: autorizacion_total_id % incompatible con grupo/moneda/plataforma',
                NEW.autorizacion_total_id
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    IF NEW.reversa_de_lote_id IS NOT NULL THEN
        SELECT * INTO v_orig FROM presupuesto_lote WHERE id = NEW.reversa_de_lote_id;
        IF NOT FOUND
           OR v_orig.modo_origen <> 'live'
           OR v_orig.tipo = 'reversa'
           OR v_orig.grupo_id <> NEW.grupo_id
           OR v_orig.platform <> NEW.platform
           OR v_orig.moneda <> NEW.moneda THEN
            RAISE EXCEPTION
                'presupuesto_lote: reversa_de_lote_id % invalido para este grupo/moneda',
                NEW.reversa_de_lote_id
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    IF NEW.reversa_autorizacion_id IS NOT NULL THEN
        SELECT lote_id INTO v_ra_lote_id
          FROM presupuesto_reversa_autorizacion
         WHERE id = NEW.reversa_autorizacion_id;
        IF NOT FOUND OR v_ra_lote_id IS DISTINCT FROM NEW.reversa_de_lote_id THEN
            RAISE EXCEPTION
                'presupuesto_lote: reversa_autorizacion_id % no corresponde al lote %',
                NEW.reversa_autorizacion_id, NEW.reversa_de_lote_id
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER presupuesto_lote_coherente
    BEFORE INSERT ON presupuesto_lote
    FOR EACH ROW EXECUTE FUNCTION presupuesto_lote_coherente();

CREATE TRIGGER presupuesto_lote_append_only
    BEFORE UPDATE OR DELETE ON presupuesto_lote
    FOR EACH ROW EXECUTE FUNCTION prohibir_mutacion();
CREATE TRIGGER presupuesto_lote_append_only_truncate
    BEFORE TRUNCATE ON presupuesto_lote
    FOR EACH STATEMENT EXECUTE FUNCTION prohibir_mutacion();

CREATE TABLE presupuesto_evaluacion (
    id                BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    cycle_id          BIGINT      NOT NULL REFERENCES optimizer_cycle (id),
    config_version_id BIGINT      NOT NULL REFERENCES config_version (id),
    grupo_id          BIGINT      NOT NULL REFERENCES campana_grupo (id),
    campana_id        BIGINT      NULL REFERENCES ad_entity (id),
    platform          platform    NOT NULL CHECK (platform IN ('amazon_mx', 'amazon_us')),
    moneda            currency    NOT NULL,
    modo              TEXT        NOT NULL CHECK (modo IN ('off', 'shadow', 'live')),
    motivo            TEXT        NOT NULL CHECK (btrim(motivo) <> ''),
    evidencia_sha256  TEXT        NULL,
    data_observed_at  TIMESTAMPTZ NULL,
    window_start      DATE        NULL,
    window_end        DATE        NULL,
    lote_id           BIGINT      NULL REFERENCES presupuesto_lote (id),
    detalle           JSONB       NOT NULL DEFAULT '{}'::jsonb,
    creado_el         TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT presupuesto_eval_moneda_plat CHECK (
        (platform = 'amazon_mx' AND moneda = 'MXN')
        OR (platform = 'amazon_us' AND moneda = 'USD')
    ),
    CONSTRAINT presupuesto_eval_ventana CHECK (
        (window_start IS NULL AND window_end IS NULL)
        OR (window_start IS NOT NULL AND window_end IS NOT NULL AND window_start <= window_end)
    )
);

CREATE UNIQUE INDEX presupuesto_evaluacion_ciclo_grupo_camp_uniq
    ON presupuesto_evaluacion (cycle_id, grupo_id, COALESCE(campana_id, 0));
CREATE INDEX presupuesto_evaluacion_grupo_idx
    ON presupuesto_evaluacion (platform, grupo_id, id DESC);

CREATE TRIGGER presupuesto_evaluacion_append_only
    BEFORE UPDATE OR DELETE ON presupuesto_evaluacion
    FOR EACH ROW EXECUTE FUNCTION prohibir_mutacion();
CREATE TRIGGER presupuesto_evaluacion_append_only_truncate
    BEFORE TRUNCATE ON presupuesto_evaluacion
    FOR EACH STATEMENT EXECUTE FUNCTION prohibir_mutacion();

COMMENT ON TABLE presupuesto_evaluacion IS
  'AUTO-05 (0112): registro append-only por ciclo/grupo/campana de evaluaciones '
  'y abstenciones de presupuesto. Conserva motivo, evidencia, frescura y ventana '
  'historicas para no recomputar abstenciones con datos posteriores.';

-- Referencia de decision(kind='budget') al lote inmutable y unicidad por lote.
ALTER TABLE decision
    ADD COLUMN presupuesto_lote_id BIGINT NULL REFERENCES presupuesto_lote (id);

ALTER TABLE decision
    ADD CONSTRAINT decision_presupuesto_lote_coherente CHECK (
        (kind = 'budget' AND presupuesto_lote_id IS NOT NULL)
        OR (kind <> 'budget' AND presupuesto_lote_id IS NULL)
    );

DROP INDEX decision_unica_entidad_ciclo;
CREATE UNIQUE INDEX decision_unica_entidad_ciclo
    ON decision (cycle_id, ad_entity_id)
    WHERE kind IN ('bid', 'pause', 'resume');

CREATE UNIQUE INDEX decision_unica_budget_lote
    ON decision (presupuesto_lote_id, ad_entity_id)
    WHERE kind = 'budget';

CREATE INDEX decision_presupuesto_lote_idx
    ON decision (presupuesto_lote_id)
    WHERE presupuesto_lote_id IS NOT NULL;

CREATE FUNCTION presupuesto_decision_coherente() RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, public
AS $$
DECLARE
    v_lote     presupuesto_lote%ROWTYPE;
    v_ent_kind ad_entity_kind;
    v_ent_plat platform;
    v_grupo    BIGINT;
BEGIN
    IF NEW.kind <> 'budget' THEN
        RETURN NEW;
    END IF;
    SELECT * INTO v_lote FROM presupuesto_lote WHERE id = NEW.presupuesto_lote_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'decision budget: presupuesto_lote_id % no existe', NEW.presupuesto_lote_id
            USING ERRCODE = 'foreign_key_violation';
    END IF;
    IF NEW.cycle_id <> v_lote.cycle_id
       OR NEW.config_version_id <> v_lote.config_version_id
       OR NEW.value_currency IS DISTINCT FROM v_lote.moneda THEN
        RAISE EXCEPTION
            'decision budget: cycle_id/config_version_id/moneda no coinciden con lote %',
            NEW.presupuesto_lote_id
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.old_value IS NULL OR NEW.new_value IS NULL
       OR NEW.old_value <= 0 OR NEW.new_value <= 0
       OR NEW.old_value = NEW.new_value THEN
        RAISE EXCEPTION
            'decision budget: old_value y new_value deben ser positivos y distintos'
            USING ERRCODE = 'check_violation';
    END IF;
    SELECT kind, platform INTO v_ent_kind, v_ent_plat
      FROM ad_entity
     WHERE id = NEW.ad_entity_id;
    IF NOT FOUND OR v_ent_kind <> 'campaign' OR v_ent_plat <> v_lote.platform THEN
        RAISE EXCEPTION
            'decision budget: entidad % no es campana de plataforma %',
            NEW.ad_entity_id, v_lote.platform
            USING ERRCODE = 'check_violation';
    END IF;
    SELECT grupo_id INTO v_grupo
      FROM campana_grupo_rol
     WHERE ad_entity_id = NEW.ad_entity_id;
    IF NOT FOUND OR v_grupo IS DISTINCT FROM v_lote.grupo_id THEN
        RAISE EXCEPTION
            'decision budget: campana % no pertenece al grupo % del lote %',
            NEW.ad_entity_id, v_lote.grupo_id, NEW.presupuesto_lote_id
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER presupuesto_decision_coherente
    BEFORE INSERT ON decision
    FOR EACH ROW EXECUTE FUNCTION presupuesto_decision_coherente();

COMMENT ON FUNCTION presupuesto_decision_coherente IS
  'AUTO-05 (0112): valida coherencia de campana, grupo, plataforma, moneda, '
  'cycle_id y config_version_id entre decision(kind=budget) y presupuesto_lote.';

-- Guard sobre apply_attempt para decisiones budget: exige lote live y separa reversa.
CREATE FUNCTION presupuesto_apply_attempt_guard() RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, public
AS $$
DECLARE
    v_kind    decision_kind;
    v_lote_id BIGINT;
    v_modo    TEXT;
    v_tipo    TEXT;
BEGIN
    IF NEW.decision_id IS NULL THEN
        RETURN NEW;
    END IF;
    SELECT d.kind, d.presupuesto_lote_id INTO v_kind, v_lote_id
      FROM decision d
     WHERE d.id = NEW.decision_id;
    IF NOT FOUND OR v_kind <> 'budget' THEN
        RETURN NEW;
    END IF;
    SELECT l.modo_origen, l.tipo INTO v_modo, v_tipo
      FROM presupuesto_lote l
     WHERE l.id = v_lote_id;
    IF NOT FOUND OR v_modo <> 'live' THEN
        RAISE EXCEPTION
            'apply_attempt budget: el lote % no es live (modo_origen=%)',
            v_lote_id, v_modo
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.tipo NOT IN ('normal', 'reversa') THEN
        RAISE EXCEPTION
            'apply_attempt budget: tipo % no permitido para decisiones budget', NEW.tipo
            USING ERRCODE = 'check_violation';
    END IF;
    IF (NEW.tipo = 'reversa') <> (v_tipo = 'reversa') THEN
        RAISE EXCEPTION
            'apply_attempt budget: tipo % incompatible con lote tipo %', NEW.tipo, v_tipo
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER presupuesto_apply_attempt_guard
    BEFORE INSERT ON apply_attempt
    FOR EACH ROW EXECUTE FUNCTION presupuesto_apply_attempt_guard();

COMMENT ON FUNCTION presupuesto_apply_attempt_guard IS
  'AUTO-05 (0112): prohibe apply_attempt budget sobre lotes shadow y exige '
  'tipo=reversa unicamente para lotes de tipo reversa; los demas kinds no cambian.';

-- Ampliacion de decision_sin_aplicar_motivo_check conservando el orden previo.
DO $$
DECLARE
    candidatos TEXT[];
BEGIN
    SELECT array_agg(conname) INTO candidatos
      FROM pg_constraint
     WHERE conrelid = 'decision_sin_aplicar'::regclass
       AND contype = 'c'
       AND conname = 'decision_sin_aplicar_motivo_check';
    IF candidatos IS NULL OR array_length(candidatos, 1) <> 1 THEN
        RAISE EXCEPTION
            '0112: se esperaba el CHECK nombrado decision_sin_aplicar_motivo_check';
    END IF;
    EXECUTE $check$
ALTER TABLE decision_sin_aplicar DROP CONSTRAINT decision_sin_aplicar_motivo_check
$check$;
    EXECUTE $check$
ALTER TABLE decision_sin_aplicar ADD CONSTRAINT decision_sin_aplicar_motivo_check
    CHECK (motivo IN (
        'modo_no_live', 'ya_aplicada', 'bid_incompleto', 'entidad_no_decisora',
        'tope_intentos', 'fuera_de_cap', 'fallo_http', 'sin_quota',
        'espera_target', 'sin_respuesta', 'perdida', 'choque_clave',
        'espera_proteccion', 'bid_cambiado_fuera', 'vigencia_vencida',
        'tope_ciclo', 'espera_reciente_economica',
        'base_invalida', 'cambio_externo', 'orden_posterior', 'autorizacion_vencida'
    ))
$check$;
END $$;

COMMENT ON CONSTRAINT decision_sin_aplicar_motivo_check ON decision_sin_aplicar IS
  'Vocabulario cerrado, espejo de app.apply_cuota.MOTIVOS_SIN_APLICAR (mismo '
  'orden). 0112 agrega base_invalida, cambio_externo, orden_posterior y '
  'autorizacion_vencida para AUTO-05 conservando todos los motivos anteriores.';

-- Vista derivada de estado de lotes de presupuesto (cero columna mutable).
CREATE VIEW v_presupuesto_lote_estado AS
WITH ult_intento AS (
    SELECT DISTINCT ON (a.decision_id)
           a.decision_id,
           a.resultado,
           a.finished_at
      FROM apply_attempt a
      JOIN decision d ON d.id = a.decision_id
     WHERE d.kind = 'budget'
     ORDER BY a.decision_id, a.seq DESC, a.id DESC
),
dec_hechos AS (
    SELECT d.presupuesto_lote_id AS lote_id,
           d.id AS decision_id,
           COALESCE(da.verify_ok IS TRUE, false) AS confirmada,
           EXISTS (
               SELECT 1 FROM decision_sin_aplicar sa WHERE sa.decision_id = d.id
           ) AS sin_aplicar,
           (SELECT count(*) FROM apply_attempt a WHERE a.decision_id = d.id) AS n_intentos,
           EXISTS (
               SELECT 1 FROM apply_attempt a
                WHERE a.decision_id = d.id AND a.finished_at IS NULL
           ) AS tiene_abierto,
           (
               NOT COALESCE(da.verify_ok IS TRUE, false)
               AND NOT EXISTS (
                   SELECT 1 FROM decision_sin_aplicar sa WHERE sa.decision_id = d.id
               )
               AND (
                   (ui.finished_at IS NOT NULL
                    AND ui.resultado IN ('fallo:readback_ambiguo', 'incierto'))
                   OR (da.decision_id IS NOT NULL
                       AND da.verify_ok IS NULL
                       AND da.error IS NULL)
               )
           ) AS es_ambigua,
           (
               NOT COALESCE(da.verify_ok IS TRUE, false)
               AND (
                   (ui.finished_at IS NOT NULL
                    AND ui.resultado LIKE 'fallo:%'
                    AND ui.resultado <> 'fallo:readback_ambiguo')
                   OR (da.decision_id IS NOT NULL AND da.error IS NOT NULL)
               )
           ) AS es_rechazada,
           (
               NOT COALESCE(da.verify_ok IS TRUE, false)
               AND NOT EXISTS (
                   SELECT 1 FROM decision_sin_aplicar sa WHERE sa.decision_id = d.id
               )
               AND ui.finished_at IS NOT NULL
               AND ui.resultado = 'ok:no_aplicado'
           ) AS es_reconciliada_no_aplicada
      FROM decision d
      LEFT JOIN decision_application da ON da.decision_id = d.id
      LEFT JOIN ult_intento ui ON ui.decision_id = d.id
     WHERE d.kind = 'budget'
),
base AS (
    SELECT l.id AS lote_id,
           l.huella,
           l.cycle_id,
           l.config_version_id,
           l.grupo_id,
           l.platform,
           l.moneda,
           l.tipo,
           l.modo_origen,
           l.evidencia_sha256,
           l.total_antes,
           l.total_despues,
           l.autorizacion_total_id,
           l.reversa_de_lote_id,
           l.reversa_autorizacion_id,
           l.creado_el,
           count(dh.decision_id)::INT AS total_decisiones,
           count(dh.decision_id) FILTER (WHERE dh.confirmada)::INT AS confirmadas,
           count(dh.decision_id) FILTER (WHERE dh.sin_aplicar)::INT AS con_sin_aplicar,
           COALESCE(sum(dh.n_intentos), 0)::INT AS total_intentos,
           count(dh.decision_id) FILTER (WHERE dh.tiene_abierto)::INT AS intentos_abiertos,
           count(dh.decision_id) FILTER (WHERE dh.es_ambigua)::INT AS ambiguas,
           count(dh.decision_id) FILTER (WHERE dh.es_rechazada)::INT AS rechazadas,
           count(dh.decision_id) FILTER (WHERE dh.es_reconciliada_no_aplicada)::INT AS reconciliadas,
           count(dh.decision_id) FILTER (
               WHERE dh.n_intentos = 0 AND NOT dh.confirmada AND NOT dh.sin_aplicar
           )::INT AS sin_intentar,
           (
               l.modo_origen = 'live'
               AND EXISTS (
                   SELECT 1
                     FROM decision d
                     JOIN apply_attempt a ON a.decision_id = d.id
                    WHERE d.presupuesto_lote_id = l.id
               )
           ) AS evidencia_consumida
      FROM presupuesto_lote l
      LEFT JOIN dec_hechos dh ON dh.lote_id = l.id
     GROUP BY l.id
),
con_reversa AS (
    SELECT b.*,
           EXISTS (
               SELECT 1
                 FROM base r
                WHERE r.reversa_de_lote_id = b.lote_id
                  AND r.tipo = 'reversa'
                  AND r.modo_origen = 'live'
                  AND r.total_decisiones > 0
                  AND r.intentos_abiertos = 0
                  AND r.ambiguas = 0
                  AND r.rechazadas = 0
                  AND r.sin_intentar = 0
                  AND r.reconciliadas = 0
                  AND (r.confirmadas + r.con_sin_aplicar) = r.total_decisiones
                  AND r.confirmadas > 0
           ) AS reversa_completada
      FROM base b
),
clasificado AS (
    SELECT cr.*,
           CASE
               WHEN cr.modo_origen = 'shadow' THEN 'shadow'
               WHEN cr.tipo <> 'reversa' AND cr.reversa_completada THEN 'revertido'
               WHEN cr.intentos_abiertos > 0 OR cr.ambiguas > 0 THEN 'incierto'
               WHEN cr.total_decisiones > 0 AND cr.confirmadas = cr.total_decisiones THEN 'confirmado'
               WHEN cr.total_intentos = 0 AND cr.con_sin_aplicar > 0 THEN 'invalidado'
               WHEN cr.total_intentos = 0 THEN 'sin_intentos'
               WHEN cr.tipo = 'reversa'
                    AND cr.rechazadas = 0
                    AND cr.sin_intentar = 0
                    AND cr.reconciliadas = 0
                    AND (cr.confirmadas + cr.con_sin_aplicar) = cr.total_decisiones
                    AND cr.confirmadas > 0
                   THEN 'revertido'
               WHEN cr.confirmadas > 0 THEN 'compensacion_pendiente'
               WHEN cr.rechazadas > 0 THEN 'rechazado'
               WHEN cr.reconciliadas > 0 OR cr.sin_intentar > 0 THEN 'reconciliado'
               ELSE 'rechazado'
           END AS estado
      FROM con_reversa cr
)
SELECT c.lote_id,
       c.huella,
       c.cycle_id,
       c.config_version_id,
       c.grupo_id,
       c.platform,
       c.moneda,
       c.tipo,
       c.modo_origen,
       c.evidencia_sha256,
       c.total_antes,
       c.total_despues,
       c.autorizacion_total_id,
       c.reversa_de_lote_id,
       c.reversa_autorizacion_id,
       c.creado_el,
       c.estado,
       (c.estado IN ('shadow', 'invalidado', 'rechazado', 'confirmado', 'revertido'))
           AS es_terminal,
       (c.estado IN ('sin_intentos', 'incierto', 'reconciliado', 'compensacion_pendiente'))
           AS bloquea_grupo,
       c.evidencia_consumida,
       c.total_decisiones,
       c.confirmadas,
       c.con_sin_aplicar,
       c.total_intentos,
       c.intentos_abiertos
  FROM clasificado c;

COMMENT ON VIEW v_presupuesto_lote_estado IS
  'AUTO-05 (0112): estado derivado de cada presupuesto_lote desde decision, '
  'apply_attempt, decision_application y decision_sin_aplicar. Precedencia: '
  'shadow -> revertido -> incierto -> confirmado -> invalidado -> sin_intentos '
  '-> compensacion_pendiente -> rechazado -> reconciliado.';

-- Privilegios por rol (sin GRANT ALL ni usuarios orbit_*).
GRANT SELECT ON presupuesto_autorizacion_total TO app_read, app_decide, app_admin;
GRANT INSERT ON presupuesto_autorizacion_total TO app_admin;
GRANT USAGE, SELECT ON SEQUENCE presupuesto_autorizacion_total_id_seq TO app_admin;

GRANT SELECT ON presupuesto_reversa_autorizacion TO app_read, app_decide, app_admin;
GRANT INSERT ON presupuesto_reversa_autorizacion TO app_admin;
GRANT USAGE, SELECT ON SEQUENCE presupuesto_reversa_autorizacion_id_seq TO app_admin;

GRANT SELECT ON presupuesto_lote TO app_read, app_decide, app_admin;
GRANT INSERT ON presupuesto_lote TO app_decide;
GRANT USAGE, SELECT ON SEQUENCE presupuesto_lote_id_seq TO app_decide;

GRANT SELECT ON presupuesto_evaluacion TO app_read, app_decide, app_admin;
GRANT INSERT ON presupuesto_evaluacion TO app_decide;
GRANT USAGE, SELECT ON SEQUENCE presupuesto_evaluacion_id_seq TO app_decide;

GRANT SELECT ON v_presupuesto_lote_estado TO app_read, app_decide, app_admin;

-- Sello posterior al readback de presupuesto (idempotente si AUTO-04 ya otorgo el permiso).
GRANT INSERT ON ads_campana_config_observation TO app_decide;
GRANT USAGE, SELECT ON SEQUENCE ads_campana_config_observation_id_seq TO app_decide;

DO $$
BEGIN
    IF NOT has_table_privilege('app_admin', 'presupuesto_autorizacion_total', 'INSERT')
       OR NOT has_table_privilege('app_decide', 'presupuesto_autorizacion_total', 'SELECT')
       OR has_table_privilege('app_decide', 'presupuesto_autorizacion_total', 'INSERT')
       OR has_table_privilege('app_decide', 'presupuesto_autorizacion_total', 'UPDATE')
       OR has_table_privilege('app_read', 'presupuesto_autorizacion_total', 'INSERT') THEN
        RAISE EXCEPTION '0112: privilegios de presupuesto_autorizacion_total invalidos';
    END IF;
    IF NOT has_table_privilege('app_admin', 'presupuesto_reversa_autorizacion', 'INSERT')
       OR NOT has_table_privilege('app_decide', 'presupuesto_reversa_autorizacion', 'SELECT')
       OR has_table_privilege('app_decide', 'presupuesto_reversa_autorizacion', 'INSERT')
       OR has_table_privilege('app_decide', 'presupuesto_reversa_autorizacion', 'UPDATE')
       OR has_table_privilege('app_read', 'presupuesto_reversa_autorizacion', 'INSERT') THEN
        RAISE EXCEPTION '0112: privilegios de presupuesto_reversa_autorizacion invalidos';
    END IF;
    IF NOT has_table_privilege('app_decide', 'presupuesto_lote', 'INSERT')
       OR NOT has_table_privilege('app_read', 'presupuesto_lote', 'SELECT')
       OR has_table_privilege('app_admin', 'presupuesto_lote', 'INSERT')
       OR has_table_privilege('app_decide', 'presupuesto_lote', 'UPDATE')
       OR has_table_privilege('app_decide', 'presupuesto_lote', 'DELETE') THEN
        RAISE EXCEPTION '0112: privilegios de presupuesto_lote invalidos';
    END IF;
    IF NOT has_table_privilege('app_decide', 'presupuesto_evaluacion', 'INSERT')
       OR NOT has_table_privilege('app_read', 'presupuesto_evaluacion', 'SELECT')
       OR has_table_privilege('app_admin', 'presupuesto_evaluacion', 'INSERT')
       OR has_table_privilege('app_decide', 'presupuesto_evaluacion', 'UPDATE') THEN
        RAISE EXCEPTION '0112: privilegios de presupuesto_evaluacion invalidos';
    END IF;
    IF NOT has_table_privilege('app_decide', 'ads_campana_config_observation', 'INSERT')
       OR NOT has_sequence_privilege(
           'app_decide', 'ads_campana_config_observation_id_seq', 'USAGE'
       ) THEN
        RAISE EXCEPTION '0112: privilegios de ads_campana_config_observation invalidos';
    END IF;
END $$;
