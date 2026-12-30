-- Reversa de 0116: app_decide vuelve a no escribir la moneda del cache. Con el
-- codigo que la necesita desplegado, ninguna puja aplicada se podria sellar:
-- volver antes al SHA anterior. Re-runnable.

REVOKE UPDATE (bid_currency) ON ad_entity_state FROM app_decide;
