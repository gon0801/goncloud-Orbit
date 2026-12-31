-- sonda-aplicada: SELECT has_column_privilege('app_decide','ad_entity_state','bid_currency','UPDATE')
-- 0116 (motor seis arreglos, punto 3): el apply puede completar la moneda del cache.
--
-- Una segmentacion que hereda la puja de su grupo no tiene puja ni moneda en
-- ad_entity_state. Al sellar su primera puja propia el apply escribe las dos, y
-- 0002 solo le dio UPDATE (current_bid, status, synced_at) a app_decide.
--
-- Sin BEGIN/COMMIT (ver docs/DEPLOY.md, Cabecera de sonda). Re-runnable. Reversa:
-- 0116_reversa_apply_bid_currency.sql.

GRANT UPDATE (bid_currency) ON ad_entity_state TO app_decide;
