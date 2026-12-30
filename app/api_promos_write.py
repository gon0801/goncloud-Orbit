"""Router de ESCRITURA de promociones (PROMOCIONES 01 P6).

Superficie bajo `/api/promos` para los dos botones de Mercado Libre:
"Aplicar" (aceptar una invitacion) y "Salir" (la reversa de la Regla 7).

AUTH Y CONEXION: exactamente la ceremonia de `app/api_write.py` (sellado 18):
`exige_token` (header `x-orbit-token`, query jamas autentica) corre ANTES de
abrir `ORBIT_DSN_ADMIN`; sin token no se toca la base. Por eso este modulo
importa `exige_token` y `_conexion_escritura` del router de escritura en vez de
duplicarlos.

El camino de negocio vive en `app/promos/`: `acciones` y `acciones_amazon`
deciden que se puede pedir y envian por la puerta sellada; `libro` hace el
INSERT + COMMIT pendiente y sella el acuse. Este router solo valida el cuerpo
y traduce errores a HTTP.
"""

from __future__ import annotations

import datetime as dt
import logging
from collections.abc import Callable
from decimal import Decimal
from typing import Annotated, Literal

import psycopg
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.api_write import _conexion_escritura, exige_token
from app.meli.client import ReputacionError
from app.promos import acciones, acciones_amazon
from app.promos.acciones import (
    AccionDesconocida,
    AccionDuplicada,
    AccionNoPermitida,
    AccionYaSellada,
    EsperandoConfirmacion,
    OfertaDesconocida,
    PrecioFueraDeRango,
)
from app.promos.amazon_escritura import construir_escritor_promos
from app.redaction import scrub
from app.spapi.client import SpapiError

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/promos", tags=["promos-write"])

# Copia legible del alias: la anotacion de cada ruta resuelve al mismo
# `Depends(_conexion_escritura)` que el resto de escrituras.
ConexionEscritura = Annotated[psycopg.Connection, Depends(_conexion_escritura)]


class CuerpoAplicar(BaseModel):
    """ "Aplicar": la oferta y el precio elegido dentro del rango.

    El tipo NO viaja: `crea_aceptar` lo resuelve de la observacion, la unica
    fuente (PROMOCIONES 02 A2). Pydantic ignora un `tipo` extra.
    """

    promo_ref: str = Field(min_length=1, max_length=200)
    clave_oferta: str = Field(default="", max_length=200)
    externo: str = Field(min_length=1, max_length=100)
    precio: Decimal = Field(gt=0)
    actor: str = Field(min_length=1, max_length=200)


class CuerpoSalir(BaseModel):
    """ "Salir": solo la oferta. Funciona en off y en live (Regla 7)."""

    promo_ref: str = Field(min_length=1, max_length=200)
    clave_oferta: str = Field(default="", max_length=200)
    externo: str = Field(min_length=1, max_length=100)
    actor: str = Field(min_length=1, max_length=200)


class CuerpoPrecioRebajado(BaseModel):
    """ "Aplicar" de Amazon: SKU, precio rebajado y su ventana."""

    externo: str = Field(min_length=1, max_length=100)
    precio: Decimal = Field(gt=0)
    inicio: dt.datetime
    fin: dt.datetime
    actor: str = Field(min_length=1, max_length=200)


class CuerpoSalirPrecioRebajado(BaseModel):
    """ "Salir" de Amazon: quita todas las ventanas del SKU (Regla 7)."""

    externo: str = Field(min_length=1, max_length=100)
    actor: str = Field(min_length=1, max_length=200)


_ERRORES_ACCION: dict[type[Exception], int] = {
    AccionNoPermitida: 409,
    EsperandoConfirmacion: 409,
    AccionDuplicada: 409,
    AccionYaSellada: 409,
    OfertaDesconocida: 404,
    PrecioFueraDeRango: 422,
    AccionDesconocida: 422,
}


def _puerta(construye: Callable[[], object]) -> object:
    """El cliente o escritor de la plataforma, ANTES de registrar la fila.

    Sin llave legible no se envia nada y no queda una fila pendiente que
    bloquee la oferta 5 minutos.
    """
    try:
        return construye()
    except (ReputacionError, SpapiError, OSError, ValueError) as exc:
        logger.warning("promos: no se pudo leer la llave de la plataforma: %s", scrub(str(exc)))
        raise HTTPException(
            status_code=503,
            detail="No se pudo leer la llave de la plataforma; no se envió nada",
        ) from None


def _http_de(exc: Exception) -> HTTPException:
    codigo = _ERRORES_ACCION.get(type(exc), 502)
    return HTTPException(status_code=codigo, detail=str(exc))


@router.post("/{plataforma}/aplicar")
def aplicar_promocion(
    _token: Annotated[str, Depends(exige_token)],
    conn: ConexionEscritura,
    plataforma: Literal["meli"],
    cuerpo: CuerpoAplicar,
) -> dict:
    """Acepta una invitacion: INSERT pendiente + COMMIT, POST y sello."""
    puerta = _puerta(acciones.cliente_meli)
    try:
        accion_id = acciones.crea_aceptar(
            conn,
            plataforma=plataforma,
            promo_ref=cuerpo.promo_ref,
            clave_oferta=cuerpo.clave_oferta,
            externo=cuerpo.externo,
            precio=cuerpo.precio,
            actor=cuerpo.actor,
        )
        return acciones.aplicar_accion(conn, accion_id, cliente=puerta)
    except tuple(_ERRORES_ACCION) as exc:
        raise _http_de(exc) from None
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None


@router.post("/{plataforma}/salir")
def salir_promocion(
    _token: Annotated[str, Depends(exige_token)],
    conn: ConexionEscritura,
    plataforma: Literal["meli"],
    cuerpo: CuerpoSalir,
) -> dict:
    """Sale de una promocion: la reversa que ya funciona con el modo apagado."""
    puerta = _puerta(acciones.cliente_meli)
    try:
        accion_id = acciones.crea_salir(
            conn,
            plataforma=plataforma,
            promo_ref=cuerpo.promo_ref,
            clave_oferta=cuerpo.clave_oferta,
            externo=cuerpo.externo,
            actor=cuerpo.actor,
        )
        return acciones.aplicar_accion(conn, accion_id, cliente=puerta)
    except tuple(_ERRORES_ACCION) as exc:
        raise _http_de(exc) from None
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None


def _a_utc(valor: dt.datetime, etiqueta: str) -> dt.datetime:
    """La ventana del formulario debe traer zona; sin ella no se adivina."""
    if valor.tzinfo is None or valor.utcoffset() is None:
        raise HTTPException(status_code=422, detail=f"{etiqueta} debe incluir zona horaria")
    return valor.astimezone(dt.UTC)


@router.post("/{plataforma}/precio-rebajado")
def aplicar_precio_rebajado(
    _token: Annotated[str, Depends(exige_token)],
    conn: ConexionEscritura,
    plataforma: Literal["amazon_mx", "amazon_us"],
    cuerpo: CuerpoPrecioRebajado,
) -> dict:
    """Pone el precio rebajado de Amazon: INSERT pendiente, PATCH merge y sello."""
    puerta = _puerta(lambda: construir_escritor_promos(plataforma, "live"))
    try:
        accion_id = acciones_amazon.crea_aceptar_amazon(
            conn,
            plataforma=plataforma,
            externo=cuerpo.externo,
            precio=cuerpo.precio,
            inicio=_a_utc(cuerpo.inicio, "inicio"),
            fin=_a_utc(cuerpo.fin, "fin"),
            actor=cuerpo.actor,
        )
        return acciones.aplicar_accion(conn, accion_id, cliente=puerta)
    except tuple(_ERRORES_ACCION) as exc:
        raise _http_de(exc) from None
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None


@router.post("/{plataforma}/precio-rebajado/salir")
def salir_precio_rebajado(
    _token: Annotated[str, Depends(exige_token)],
    conn: ConexionEscritura,
    plataforma: Literal["amazon_mx", "amazon_us"],
    cuerpo: CuerpoSalirPrecioRebajado,
) -> dict:
    """Quita el precio rebajado de Amazon; es la reversa y corre en off."""
    puerta = _puerta(lambda: construir_escritor_promos(plataforma, "off"))
    try:
        accion_id = acciones_amazon.crea_salir_amazon(
            conn,
            plataforma=plataforma,
            externo=cuerpo.externo,
            actor=cuerpo.actor,
        )
        return acciones.aplicar_accion(conn, accion_id, cliente=puerta)
    except tuple(_ERRORES_ACCION) as exc:
        raise _http_de(exc) from None
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
