"""Primitivas HTTP compartidas por los clientes externos (Ads, SP-API, MeLi).

Unifica la validacion anti-SSRF / anti-traversal de rutas relativas y el
parseo seguro (finito y acotado) de `Retry-After`.
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from decimal import Decimal
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

import httpx

# Un 429 de las escrituras se reintenta una vez: se espera lo anunciado, nunca
# menos que el default (un `Retry-After: 0` no gasta el unico reintento al
# instante) ni mas que el tope.
ESPERA_429_DEFAULT = 1.0
ESPERA_429_MAX = 60.0


MAX_PRECIO = Decimal(10) ** 10  # 10 enteros + 4 decimales = 14 digitos


def texto_precio(precio: Decimal) -> str:
    """Centavos exactos como literal de una escritura (jamas float)."""
    if not isinstance(precio, Decimal) or not precio.is_finite():
        raise ValueError(f"precio inválido: {precio!r}")
    if precio <= 0 or precio >= MAX_PRECIO:
        raise ValueError(f"precio fuera de rango: {precio!r}")
    if precio != precio.quantize(Decimal("0.01")):
        raise ValueError(f"precio excede centavos: {precio!r}")
    return format(precio, ".2f")


def espera_429(resp: httpx.Response) -> float:
    segundos = parse_retry_after_finito(
        resp.headers.get("Retry-After"), techo=ESPERA_429_MAX, ahora_ts=time.time()
    )
    return max(segundos or 0.0, ESPERA_429_DEFAULT)


_reloj = time.monotonic


class Plazo:
    """Plazo de reloj de una corrida: la red y las esperas gastan el mismo."""

    def __init__(self, total_s: float, reloj: Callable[[], float] | None = None) -> None:
        self.total_s = total_s
        self._reloj = reloj or _reloj
        self._vence = self._reloj() + total_s

    def resta(self) -> float:
        return max(0.0, self._vence - self._reloj())


def validar_ruta_relativa(
    path: str,
    *,
    error_cls: type[Exception] = ValueError,
    etiqueta: str = "ruta HTTP",
    prohibir_query: bool = False,
    prohibir_percent_barra: bool = False,
) -> str:
    """Rechaza URLs absolutas, esquemas, backslashes, control chars y `..`."""
    if not isinstance(path, str) or not path.startswith("/"):
        raise error_cls(f"{etiqueta} invalido: debe empezar con '/'")
    if path.startswith("//"):
        raise error_cls(f"{etiqueta} invalido: doble slash inicial prohibido")
    if "\\" in path or any(ord(c) < 32 or ord(c) == 127 for c in path):
        raise error_cls(f"{etiqueta} invalido: caracteres de control o backslash prohibidos")
    if "://" in path:
        raise error_cls(f"{etiqueta} invalido: no se permiten URLs absolutas")
    if prohibir_query and ("?" in path or "#" in path):
        raise error_cls(f"{etiqueta} invalido: query o fragment no permitidos")
    if prohibir_percent_barra and "%2f" in path.lower():
        raise error_cls(f"{etiqueta} invalido: encoding de barra no permitido")
    partes = urlsplit(path)
    if partes.scheme or partes.netloc:
        raise error_cls(f"{etiqueta} invalido: no se permiten URLs absolutas")
    segmentos = partes.path.split("/")
    if ".." in segmentos:
        raise error_cls(f"{etiqueta} invalido: traversal ('..') prohibido")
    return path


def parse_retry_after_finito(
    valor: str | None,
    *,
    techo: float | None = 60.0,
    ahora_ts: float | None = None,
) -> float | None:
    """Parsea `Retry-After` (segundos o HTTP-date) rechazando NaN/Inf/negativos."""
    if not valor:
        return None
    texto = valor.strip()
    if not texto:
        return None
    segundos: float | None = None
    try:
        candidato = float(texto)
        if math.isfinite(candidato) and candidato >= 0:
            segundos = candidato
    except ValueError:
        try:
            fecha = parsedate_to_datetime(texto)
            if fecha is not None and ahora_ts is not None:
                delta = fecha.timestamp() - ahora_ts
                if math.isfinite(delta):
                    segundos = max(0.0, delta)
        except (TypeError, ValueError, OverflowError):
            segundos = None
    if segundos is None:
        return None
    if techo is not None:
        return min(segundos, techo)
    return segundos
