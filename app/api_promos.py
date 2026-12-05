"""API GET de promociones (PROMOCIONES 01 P5). Solo lectura.

`GET /api/promos`: el mismo modelo de vista que `/promociones` (invitaciones
abiertas, corriendo ahora, productos del simulador y la edad de la lectura).
`GET /api/promos/simulador`: recalcula en memoria el descuento de un producto
con el evaluador puro; no escribe nada.

Toda ruta es GET con `ConexionLectura`; no hay token ni escritura aqui (los
botones de P6/P7 viven en `app/api_promos_write.py`). El dinero viaja como
cadena decimal, nunca como `float` (Regla 4 y decision 7 del dashboard).
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query

from app.api import ConexionLectura
from app.promos import lectura
from app.promos.modelo import Plataforma

router = APIRouter(prefix="/api/promos", tags=["promos"])


def ahora_utc() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


@router.get("")
def listado(
    conn: ConexionLectura,
    plataforma: Plataforma = "meli",
) -> dict:
    """Invitaciones, lo que corre y los productos del simulador de una plataforma."""
    return lectura.carga_promociones(conn, plataforma, ahora=ahora_utc())


@router.get("/simulador")
def simulador(
    conn: ConexionLectura,
    plataforma: Plataforma,
    listing_id: Annotated[int, Query(ge=1)],
    descuento_pct: Annotated[Decimal, Query(gt=0, lt=100)],
    cargo: Annotated[Decimal | None, Query(ge=0)] = None,
) -> dict:
    """La misma cuenta que la pantalla, recalculada al vuelo; no guarda nada.

    En Amazon el `cargo` es el costo por canje de un cupón, que David captura
    hasta que exista uno real que la API pueda leer (decision 4 del diseno).
    """
    try:
        return lectura.simula(
            conn,
            plataforma,
            listing_id,
            descuento_pct,
            cargo=cargo,
            ahora=ahora_utc(),
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
