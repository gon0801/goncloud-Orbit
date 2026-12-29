"""Los dos bucles de lectura de Mercado Libre: reintentos y paginas.

Modulo puro: no importa nada de `app/`, no toca la red ni la base. Cada lector
declara sus numeros y su regla de parada, y traduce los fallos a sus errores.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from itertools import count
from typing import Literal


@dataclass(frozen=True)
class PoliticaLectura:
    intentos: int
    base_s: float
    tope_s: float
    al_exceder: Literal["cortar", "recortar"]
    # Estados HTTP que el lector no reintenta.
    definitivos: frozenset[int] = frozenset()


@dataclass
class Presupuesto:
    """Espera total que una corrida puede gastar entre todas sus peticiones."""

    total_s: float
    gastado_s: float = 0.0


class Reintentable(Exception):
    """Un intento que fallo y puede repetirse."""

    def __init__(self, estado: int | None, anunciada: float | None, causa: Exception) -> None:
        super().__init__(estado, anunciada, causa)
        self.estado = estado
        self.anunciada = anunciada
        self.causa = causa


class Agotada(Exception):
    def __init__(self, fallo: Reintentable) -> None:
        super().__init__(fallo)
        self.fallo = fallo


class SobreTope(Exception):
    def __init__(self, fallo: Reintentable) -> None:
        super().__init__(fallo)
        self.fallo = fallo


class SinPresupuesto(Exception):
    pass


def reintentar[T](
    intentar: Callable[[], T],
    politica: PoliticaLectura,
    *,
    dormir: Callable[[float], None],
    presupuesto: Presupuesto | None = None,
) -> T:
    """Repite `intentar` mientras levante `Reintentable`.

    La espera es `max(base_s * 2**k, anunciada)`. Con `recortar` se limita a
    `tope_s`. Con `cortar`, una espera anunciada sobre `tope_s` levanta
    `SobreTope` sin dormir: con un solo intento no aplica (no hay nada que
    esperar) y con mas intentos se evalua antes del agotamiento, aun en el
    ultimo.
    """
    for intento in count():
        try:
            return intentar()
        except Reintentable as fallo:
            anunciada = float(fallo.anunciada) if fallo.anunciada is not None else 0.0
            corta = politica.al_exceder == "cortar"
            if corta and politica.intentos > 1 and anunciada > politica.tope_s:
                raise SobreTope(fallo) from None
            if intento + 1 >= politica.intentos:
                raise Agotada(fallo) from None
            espera = max(politica.base_s * 2**intento, anunciada)
            if not corta:
                espera = min(espera, politica.tope_s)
            if presupuesto is not None:
                if presupuesto.gastado_s + espera > presupuesto.total_s:
                    raise SinPresupuesto from None
            dormir(espera)
            if presupuesto is not None:
                presupuesto.gastado_s += espera


@dataclass(frozen=True)
class Fin:
    """Fin de una paginacion. `corte = None` es una lectura completa."""

    corte: str | None = None


def paginar[R](
    pedir: Callable[[Mapping], R],
    params: Mapping,
    paso: Callable[[R], Mapping | Fin],
    *,
    max_paginas: int,
) -> Fin:
    """Pide, deja que `paso` acumule y devuelva los params siguientes o `Fin`.

    Al pasar de `max_paginas` devuelve `Fin("limite_max_paginas")`.
    """
    for _ in range(max_paginas):
        siguiente = paso(pedir(params))
        if isinstance(siguiente, Fin):
            return siguiente
        params = siguiente
    return Fin("limite_max_paginas")


def total_valido(valor: object) -> int | None:
    """Un total util para certificar: entero, no booleano, no negativo."""
    if isinstance(valor, bool) or not isinstance(valor, int) or valor < 0:
        return None
    return valor
