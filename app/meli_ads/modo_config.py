"""Reglas puras del modo de MeLi Ads dentro de `config_version.settings`.

MELI ADS 01 M4: el modo vive en la config (una sola fuente, como
precio_modo_global) y su unico camino de cambio es `meli-ads-modo` via
`config_write.guarda_config`. `off` = apagado; `shadow` = propuestas de
practica; `live` = propuestas revisables en /cortes. Sin base: `config_write`
compone estas reglas y traduce `ValueError` a `SettingsInvalido`."""

from __future__ import annotations

from app.config_rastro import antes

CLAVE_MELI_ADS_MODO = "meli_ads_propuestas_modo"
MODOS_MELI_ADS = ("off", "shadow", "live")


def aplica_modo_en_config(nuevo: dict, cambios: list[str], modo: str | None) -> None:
    """Modo del subsistema de propuestas (global, como el de precios). `off`
    apaga el ciclo; `shadow` deja propuestas de practica que nunca ven la UI;
    `live` las publica en /cortes. El vocabulario es cerrado: cualquier otro
    valor se rechaza con el mensaje que ve el operador."""
    if modo is None:
        return
    if modo not in MODOS_MELI_ADS:
        raise ValueError(f"{CLAVE_MELI_ADS_MODO} debe ser off, shadow o live, llego {modo!r}")
    if nuevo.get(CLAVE_MELI_ADS_MODO) != modo:
        cambios.append(f"propuestas MeLi Ads {antes(nuevo.get(CLAVE_MELI_ADS_MODO))} -> {modo}")
        nuevo[CLAVE_MELI_ADS_MODO] = modo
