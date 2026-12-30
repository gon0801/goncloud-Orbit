"""Forma comun de una regla de oportunidad y lo que varias comparten (puro).

Una `Regla` separa sus pasos sobre UNA medida del tipo: `mide` (el unico lugar
donde se suma), `evalua` (el motivo por el que no se cumple), `tarjeta` (como se
presenta, al abrir y al refrescar), `sella` (lo que solo se fija al abrir) y
`cierra` (aplicada, obsoleta o se conserva).
Las guardas del ciclo (abierta, cooldown, cupos) no viven aqui.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from app.meli_ads import acos, pruebas
from app.meli_ads.campanas import MOTIVOS_INDETERMINADOS
from app.meli_ads.metricas import cuantiza
from app.meli_ads.tipos import (
    CIERRE_APLICADA,
    CIERRE_OBSOLETA,
    ESTADOS_RETIRADOS,
    Anuncio,
    Entrada,
    Observacion,
    PropuestaAbierta,
    PropuestaNueva,
    RefrescoAbierta,
)

SIN_DATO = "sin dato actual"
COBERTURA_MARGEN_MIN = Decimal("0.80")


@dataclass(frozen=True)
class Previo:
    """Lo que se calcula una vez por `Entrada` recibida."""

    en_prueba: frozenset[str] | None
    gasto_referencia: Decimal | None


@dataclass(frozen=True)
class Pedido:
    """La campana pedida: del `Destino` de hoy al abrir, de
    `valores_sugeridos` al refrescar, junto con la `abierta` refrescada."""

    campaign_id: str | None
    grupo: str | None
    abierta: PropuestaAbierta | None = None


@dataclass(frozen=True)
class Tarjeta:
    titulo: str
    accion_humana: str
    resumen: str
    dinero: Decimal | None
    contexto: Mapping[str, Any]
    pedido: acos.AccionAcos | None = None


@dataclass(frozen=True)
class Sello:
    """Lo que solo se fija al abrir; el refresco no lo escribe."""

    snapshot_antes: Mapping[str, Any]
    valores_sugeridos: Mapping[str, Any]


def nombre_real(valor: Any) -> str | None:
    """Nombre guardado en el contexto; vacio o ausente queda `None` (regla 3)."""
    if not isinstance(valor, str):
        return None
    return valor.strip() or None


def titulo_o_id(anuncio: Anuncio | None, entidad_id: str) -> str:
    return (anuncio.titulo if anuncio is not None else None) or entidad_id


def margen_hoy(entrada: Entrada, item_id: str) -> Decimal | None:
    return entrada.margenes.get(item_id) if entrada.margen_disponible else None


def stock_hoy(entrada: Entrada, anuncio: Anuncio | None) -> int | None:
    if anuncio is None or not entrada.catalogo_disponible:
        return None
    return anuncio.stock


def ordenes_hoy(entrada: Entrada, item_id: str) -> int | None:
    # Con el ledger fresco, la ausencia del item es cero ordenes.
    return entrada.ordenes_90d.get(item_id, 0) if entrada.ledger_disponible else None


def frase_por_omision(contexto: Mapping[str, Any], accion_humana: str) -> str:
    return accion_humana


@dataclass(frozen=True)
class Regla[M]:
    mide: Callable[[Entrada, str, Pedido | None, Previo], M]
    evalua: Callable[[Entrada, M], str | None]
    tarjeta: Callable[[Entrada, M], Tarjeta]
    sella: Callable[[Entrada, M, Tarjeta], Sello]
    cierra: Callable[[Entrada, PropuestaAbierta, Previo], Observacion | None]
    frase: Callable[[Mapping[str, Any], str], str] = frase_por_omision


def previo_de(entrada: Entrada) -> Previo:
    return Previo(pruebas.protegidas_por_prueba(entrada), pruebas.gasto_referencia(entrada))


def intenta[M](
    regla: Regla[M],
    clave: tuple[str, str],
    entrada: Entrada,
    entidad_id: str,
    pedido: Pedido | None,
    previo: Previo,
) -> PropuestaNueva | str:
    """La propuesta del tipo `clave`, o el motivo por el que la regla se abstiene."""
    medida = regla.mide(entrada, entidad_id, pedido, previo)
    motivo = regla.evalua(entrada, medida)
    if motivo is not None:
        return motivo
    tarjeta = regla.tarjeta(entrada, medida)
    sello = regla.sella(entrada, medida, tarjeta)
    tipo, nivel = clave
    return PropuestaNueva(
        tipo=tipo,
        nivel=nivel,
        entidad_id=entidad_id,
        titulo=tarjeta.titulo,
        accion_humana=tarjeta.accion_humana,
        resumen=tarjeta.resumen,
        dinero_en_juego=tarjeta.dinero,
        snapshot_antes=sello.snapshot_antes,
        valores_sugeridos=sello.valores_sugeridos,
        contexto=tarjeta.contexto,
    )


def refresco_de(
    regla: Regla, entrada: Entrada, propuesta: PropuestaAbierta, previo: Previo
) -> RefrescoAbierta:
    """Los datos de HOY de una abierta; `snapshot_antes` y `valores_sugeridos`
    solo se leen."""
    pedido = Pedido(
        propuesta.valores_sugeridos.get("campaign_id"),
        propuesta.valores_sugeridos.get("grupo"),
        propuesta,
    )
    tarjeta = regla.tarjeta(entrada, regla.mide(entrada, propuesta.entidad_id, pedido, previo))
    return RefrescoAbierta(
        propuesta_id=propuesta.id,
        titulo=tarjeta.titulo,
        accion_humana=tarjeta.accion_humana,
        resumen=tarjeta.resumen,
        dinero_en_juego=None if tarjeta.dinero is None else cuantiza(tarjeta.dinero),
        contexto=tarjeta.contexto,
        acos_objetivo_pct=None if tarjeta.pedido is None else tarjeta.pedido.objetivo,
        accion=None if tarjeta.pedido is None else tarjeta.pedido.accion,
    )


def obsoleta_por_condicion() -> Observacion:
    return Observacion(CIERRE_OBSOLETA, "condicion_ya_no_se_cumple")


def retirado(anuncio: Anuncio | None) -> Observacion | None:
    """El efecto de pausar: el anuncio ya no corre o ya no esta en la foto."""
    if anuncio is None:
        return Observacion(CIERRE_APLICADA, "anuncio_ausente")
    if anuncio.ad_status in ESTADOS_RETIRADOS or anuncio.ad_status is None:
        return Observacion(CIERRE_APLICADA, "anuncio_retirado", {"ad_status": anuncio.ad_status})
    return None


def cierra_si_no_se_cumple[M](
    entrada: Entrada, medida: M, evalua: Callable[[Entrada, M], str | None]
) -> Observacion | None:
    """Obsoleta solo con la condicion COMPROBADA como incumplida: un dato
    faltante conserva la abierta (regla 3)."""
    motivo = evalua(entrada, medida)
    if motivo is None or motivo in MOTIVOS_INDETERMINADOS:
        return None
    return obsoleta_por_condicion()


def margen_de_tarjeta(
    entrada: Entrada, margen: Decimal | None, cobertura: Decimal | None
) -> tuple[Decimal | None, Decimal | None]:
    """Margen ponderado que muestra la tarjeta: sin cobertura suficiente no hay."""
    if not entrada.margen_disponible:
        return None, None
    if margen is None or cobertura is None or cobertura < COBERTURA_MARGEN_MIN:
        return None, cobertura
    return margen, cobertura


def pesos(valor: Decimal | None) -> str:
    return SIN_DATO if valor is None else f"${cuantiza(valor, '0.01')} MXN"


def pct(valor: Decimal | None) -> str:
    return SIN_DATO if valor is None else f"{cuantiza(valor, '0.01')} %"


def num(valor: int | None) -> str:
    return SIN_DATO if valor is None else str(valor)


def texto(valor: Decimal | None) -> str | None:
    return None if valor is None else str(valor)
