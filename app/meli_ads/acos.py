"""Accion y ACoS objetivo de una campana de MeLi Ads (100 % puro).

MELI FIXES 02, fallas 1.2 y 1.3. Es el UNICO calculo: lo usan la apertura y
el refresco de la regla (`reglas.acos_campana`), y lo que la tarjeta mostro lo
leen de aqui su cierre y la pantalla (`lectura`). Nunca sale un
objetivo igual o mayor al configurado ni menor o igual a cero.

El panel de Mercado Libre fija ROAS (1x a 35x), no ACoS. El ACoS objetivo sigue
siendo el unico valor guardado y de cierre; el ROAS es como se le pide a la
persona (MELI FIXES 03 1.1).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal
from typing import Any, Literal

PASO_ACOS_TARGET = Decimal("0.85")
PEDIR_PAUSA = "Revisa si conviene pausar esta campaña en Mercado Libre Ads"
PEDIR_OBJETIVO = "Ajusta el ACoS objetivo de esta campaña en Mercado Libre Ads"
# Un decimal: la documentacion de Product Ads no fija cuantos acepta el panel.
PASO_ROAS = Decimal("0.1")
ROAS_MINIMO = Decimal("1.0")
ROAS_MAXIMO = Decimal("35")


@dataclass(frozen=True)
class AccionAcos:
    accion: Literal["pausar", "configurar"]
    objetivo: Decimal | None = None


PAUSAR = AccionAcos("pausar")


def roas_para(objetivo: Decimal) -> Decimal:
    """El menor ROAS (en pasos de `PASO_ROAS`) cuyo ACoS no supera `objetivo`."""
    pasos = (Decimal(100) / objetivo / PASO_ROAS).to_integral_value(rounding=ROUND_CEILING)
    # Sin `quantize`, 10 y 20 salen como «1E+1» y «2E+1».
    return max(ROAS_MINIMO, pasos * PASO_ROAS).quantize(PASO_ROAS)


def acos_de_roas(roas: Decimal) -> Decimal:
    return (Decimal(100) / roas).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def pedir_roas(objetivo: Decimal) -> str:
    roas = roas_para(objetivo)
    return (
        f"Pon el ROAS objetivo de esta campaña en {roas} (equivale a ACoS"
        f" {acos_de_roas(roas)} %) en Mercado Libre Ads"
    )


def _objetivo(valor: Decimal) -> AccionAcos:
    """Sin ROAS que teclear (cero o menos, o mas del maximo) se pide pausar."""
    if valor <= 0 or roas_para(valor) > ROAS_MAXIMO:
        return PAUSAR
    return AccionAcos("configurar", valor)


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
    return _objetivo(objetivo)


def _configurar(objetivo: Any, antes: Any) -> AccionAcos | None:
    """Objetivo guardado antes de `accion`: uno que no baja no cuenta como dato."""
    if objetivo is None:
        return None
    valor = Decimal(str(objetivo))
    if antes is not None and valor >= Decimal(str(antes)):
        return None
    return _objetivo(valor)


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
        return _objetivo(Decimal(str(refresco["acos_objetivo_pct"])))
    ventas = (refresco.get("contexto") or {}).get("ventas_30d")
    if ventas is not None and Decimal(str(ventas)) == 0:
        return PAUSAR
    return _configurar(refresco.get("acos_objetivo_pct"), antes)


def mostrado_vigente(
    ultimo: AccionAcos | None, valores: Mapping[str, Any], antes: Any
) -> AccionAcos | None:
    """El ultimo pedido conocido: el del refresco; si no lo hay, el de apertura."""
    return ultimo or mostrado_en_apertura(valores, antes)


def motivo_de_pausa(margen: Decimal) -> str:
    """Por que se pide pausar una campana que si vende, en palabras del dueno."""
    if margen <= 0:
        return "con ese margen ya se pierde dinero antes de gastar en anuncios"
    return "el objetivo no puede bajar más"
