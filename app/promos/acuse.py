"""La lectura de la respuesta al escribir una promocion, para las dos plataformas.

Mercado Libre (`app/meli/promo_write_client.py`) y Amazon
(`app/promos/amazon_escritura.py`) mandan cada uno su peticion, con sus
reintentos; el estado HTTP se traduce a estado de `promo_accion` solo aqui.
Cada plataforma entrega sus palabras y su regla de 2xx en `ReglasAcuse`.

| Respuesta                                | Estado            |
|------------------------------------------|-------------------|
| 2xx confirmado                           | aceptada          |
| 2xx que la plataforma no confirma        | rechazada         |
| 401, 403, 429 (ya reintentado), otro 4xx | rechazada         |
| 5xx, timeout, red, cualquier otra        | enviada_sin_acuse |

Modulo hoja: de `app` solo importa `app.redaction`.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

import httpx

from app.redaction import saneado, scrub

__all__ = [
    "AcusePromo",
    "EstadoAcusePromo",
    "ReglasAcuse",
    "acuse_de_respuesta",
    "acuse_sin_respuesta",
]

EstadoAcusePromo = Literal["aceptada", "rechazada", "enviada_sin_acuse"]


@dataclass(frozen=True)
class AcusePromo:
    """Respuesta de la plataforma a una accion, ya saneada."""

    estado: EstadoAcusePromo
    codigo: str | None
    motivo: str | None
    cuerpo: Mapping[str, object]
    estado_http: int | None


@dataclass(frozen=True, slots=True)
class ReglasAcuse:
    """Lo unico que cambia por plataforma. Sin valores por defecto."""

    sin_tiempo: str
    sin_red: str
    sin_permiso_401: str
    sin_permiso_403: str
    limite_429: str
    fallo_5xx: str
    no_reconocida: str
    rechazo_2xx: Callable[[httpx.Response, Mapping[str, object]], str | None]
    """Motivo por el que un 2xx no confirma; `None` es confirmado."""
    motivo_4xx: Callable[[Mapping[str, object]], str]


def _cuerpo_respuesta(resp: httpx.Response) -> Mapping[str, object]:
    """Cuerpo JSON saneado; vacio o ilegible se ve como `_texto`."""
    try:
        datos = json.loads(resp.text, parse_float=Decimal)
    except (ValueError, TypeError):
        return {"_texto": scrub(resp.text or "")}
    limpio = saneado(datos)
    if isinstance(limpio, dict):
        return limpio
    return {"_valor": limpio}


def acuse_de_respuesta(resp: httpx.Response, *, operacion: str, reglas: ReglasAcuse) -> AcusePromo:
    """El acuse de una respuesta HTTP; `operacion` encabeza el codigo de error."""
    status = resp.status_code
    cuerpo = _cuerpo_respuesta(resp)
    estado: EstadoAcusePromo = "rechazada"
    if 200 <= status < 300:
        motivo = reglas.rechazo_2xx(resp, cuerpo)
        if motivo is None:
            estado = "aceptada"
    elif status == 401:
        motivo = reglas.sin_permiso_401
    elif status == 403:
        motivo = reglas.sin_permiso_403
    elif status == 429:
        motivo = reglas.limite_429
    elif 400 <= status < 500:
        motivo = reglas.motivo_4xx(cuerpo)
    else:
        estado = "enviada_sin_acuse"
        motivo = reglas.fallo_5xx if status >= 500 else reglas.no_reconocida
    codigo = None if estado == "aceptada" else f"{operacion} {status}"
    return AcusePromo(
        estado=estado, codigo=codigo, motivo=motivo, cuerpo=cuerpo, estado_http=status
    )


def acuse_sin_respuesta(exc: httpx.HTTPError, *, operacion: str, reglas: ReglasAcuse) -> AcusePromo:
    """La peticion pudo salir y no hubo respuesta: no se sabe si se aplico."""
    sin_tiempo = isinstance(exc, httpx.TimeoutException)
    return AcusePromo(
        estado="enviada_sin_acuse",
        codigo=f"{operacion} {'timeout' if sin_tiempo else 'red'}",
        motivo=reglas.sin_tiempo if sin_tiempo else reglas.sin_red,
        cuerpo={},
        estado_http=None,
    )
