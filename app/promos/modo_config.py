"""Reglas puras del permiso de escritura de promociones (PROMOCIONES 01 P6).

Vive en `config_version.settings` como objeto por plataforma
(`{"meli": "live"}`); su unico camino de cambio es `python -m app.promos modo`,
que despacha a `config_write.guarda_config`. La AUSENCIA de la clave (o de la
plataforma) es `off` por diseno: fail-closed. Solo hay dos valores, `off` y
`live`; `off` se escribe QUITANDO la llave, como los demas interruptores. Sin
base: `config_write` compone estas reglas y traduce `ValueError` a
`SettingsInvalido`."""

from __future__ import annotations

from collections.abc import Mapping

from app.config_rastro import antes

CLAVE_PROMOS_ESCRITURA = "promos_escritura"
MODOS_PROMOS_ESCRITURA = ("off", "live")
PLATAFORMAS_PROMOS_ESCRITURA = ("meli", "amazon_mx", "amazon_us")


def valida_modo_en_config(valor: object) -> None:
    """Objeto plataforma -> `off|live`; la clave ausente (None) pasa."""
    if valor is None:
        return
    if not isinstance(valor, Mapping):
        raise ValueError(
            f"{CLAVE_PROMOS_ESCRITURA} debe ser objeto plataforma -> off|live: {valor!r}"
        )
    for plataforma, modo in valor.items():
        if plataforma not in PLATAFORMAS_PROMOS_ESCRITURA:
            raise ValueError(
                f"{CLAVE_PROMOS_ESCRITURA}: plataforma fuera del universo: {plataforma!r}"
            )
        if modo not in MODOS_PROMOS_ESCRITURA:
            raise ValueError(
                f"{CLAVE_PROMOS_ESCRITURA}[{plataforma}] debe ser off o live, llego {modo!r}"
            )


def aplica_modo_en_config(
    nuevo: dict, cambios: list[str], entrante: Mapping[str, str] | None
) -> None:
    """Fusion por plataforma; `off` quita la llave (la ausencia es el apagado)."""
    if entrante is None:
        return
    valida_modo_en_config(entrante)
    vigente = nuevo.get(CLAVE_PROMOS_ESCRITURA)
    fusionado = dict(vigente) if isinstance(vigente, Mapping) else {}
    for plataforma, modo in entrante.items():
        if modo == "off":
            if plataforma in fusionado:
                cambios.append(
                    f"escritura de promociones {plataforma} {fusionado.pop(plataforma)} -> ausente"
                )
            continue
        if fusionado.get(plataforma) != modo:
            cambios.append(
                f"escritura de promociones {plataforma}"
                f" {antes(fusionado.get(plataforma))} -> {modo}"
            )
            fusionado[plataforma] = modo
    if fusionado:
        nuevo[CLAVE_PROMOS_ESCRITURA] = fusionado
    else:
        nuevo.pop(CLAVE_PROMOS_ESCRITURA, None)


def modo_promos_escritura(settings: Mapping | None, plataforma: str) -> str:
    """Modo efectivo de escritura de promociones; ausencia o basura = `off`."""
    if plataforma not in PLATAFORMAS_PROMOS_ESCRITURA:
        return "off"
    crudo = settings.get(CLAVE_PROMOS_ESCRITURA) if isinstance(settings, Mapping) else None
    mapa = crudo if isinstance(crudo, Mapping) else {}
    valor = mapa.get(plataforma)
    return "live" if valor == "live" else "off"
