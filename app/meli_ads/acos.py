"""Accion y ACoS objetivo de una campana de MeLi Ads (100 % puro).

MELI FIXES 02, fallas 1.2 y 1.3. Es el UNICO calculo: lo usan la apertura
(`politica`) y el refresco (`refresco`), y lo que la tarjeta mostro lo leen de
aqui el cierre (`campanas_cierre`) y la pantalla (`lectura`). Nunca sale un
objetivo igual o mayor al configurado ni menor o igual a cero.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Literal

PASO_ACOS_TARGET = Decimal("0.85")
PEDIR_PAUSA = "Revisa si conviene pausar esta campaña en Mercado Libre Ads"
PEDIR_OBJETIVO = "Ajusta el ACoS objetivo de esta campaña en Mercado Libre Ads"


@dataclass(frozen=True)
class AccionAcos:
    accion: Literal["pausar", "configurar"]
    objetivo: Decimal | None = None


PAUSAR = AccionAcos("pausar")


def _paso(valor: Decimal) -> Decimal:
    return (valor * PASO_ACOS_TARGET).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def accion_acos(
    *, ventas: Decimal, margen: Decimal | None, configurado: Decimal | None
) -> AccionAcos | None:
    """Que pedir hoy; `None` = sin dato y por tanto sin numero que cerrar."""
    if ventas <= 0:
        return PAUSAR
    if margen is None:
        return None
    if margen <= 0:
        return PAUSAR
    objetivo = _paso(margen)
    if configurado is not None and objetivo >= configurado:
        objetivo = _paso(configurado)
    if objetivo <= 0 or (configurado is not None and objetivo >= configurado):
        return PAUSAR
    return AccionAcos("configurar", objetivo)


def _configurar(objetivo: Any, antes: Any) -> AccionAcos | None:
    """Objetivo guardado antes de `accion`: uno que no baja no cuenta como dato."""
    if objetivo is None:
        return None
    valor = Decimal(str(objetivo))
    if antes is not None and valor >= Decimal(str(antes)):
        return None
    return AccionAcos("configurar", valor)


def mostrado_en_apertura(valores: Mapping[str, Any], antes: Any) -> AccionAcos | None:
    """Lo que mostro la tarjeta mientras no hubo ningun refresco."""
    if valores.get("pausar") is True:
        return PAUSAR
    return _configurar(valores.get("acos_target"), antes)


def mostrado_en_refresco(refresco: Mapping[str, Any], antes: Any) -> AccionAcos | None:
    """Lo que mostro la tarjeta en una evaluacion guardada."""
    if "accion" in refresco:
        accion = refresco["accion"]
        if accion == "pausar":
            return PAUSAR
        if accion != "configurar":
            return None
        return AccionAcos("configurar", Decimal(str(refresco["acos_objetivo_pct"])))
    ventas = (refresco.get("contexto") or {}).get("ventas_30d")
    if ventas is not None and Decimal(str(ventas)) == 0:
        return PAUSAR
    return _configurar(refresco.get("acos_objetivo_pct"), antes)


def motivo_de_pausa(margen: Decimal) -> str:
    """Por que se pide pausar una campana que si vende, en palabras del dueno."""
    if margen <= 0:
        return "con ese margen ya se pierde dinero antes de gastar en anuncios"
    return "el objetivo no puede bajar más"
