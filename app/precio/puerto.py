"""Puerto de plataforma del motor de precios (REPRICING 02, seccion B).

La frontera: la corrida recibe UN `Mercado` y deja de conocer Amazon. El
puerto es angosto (leer catalogo e insumos, cotizar, leer y escribir el
precio vivo) y devuelve tipos de dominio; nada de `httpx.Response`, dicts de
SP-API ni JSON de MeLi sale de los adaptadores.

Puro: protocolos y contenedores sin I/O. `Conexion` es la conexion psycopg
que pasa quien llama.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal, Protocol, runtime_checkable

from app.precio.objetivo import precio_estrella
from app.precio.tipos import (
    Cuenta,
    EntradaDecision,
    Fees,
    Importe,
    ObservacionPricing,
    divisor_de_iva,
)

__all__ = [
    "Miembro",
    "UnidadPrecio",
    "UnidadActiva",
    "DiaUnidad",
    "HistoriaUnidad",
    "RefsAuditoria",
    "Cotizacion",
    "Acuse",
    "EstadoVivo",
    "PrecioVivoAusente",
    "EscrituraNoDisponible",
    "Vitrina",
    "Mercado",
    "miembro_que_manda",
    "MetaGoal",
    "Lectura",
]

Plataforma = str
Canal = str
Moneda = str
Conexion = Any


@dataclass(frozen=True)
class Miembro:
    """Un producto que se vende por una unidad de precio.

    `product_id is None` = variante sin mapear a `product` (se ve, no se
    inventa). `variante` es el id de la variacion en la plataforma; None si
    no hay.
    """

    product_id: int | None
    seller_sku: str
    variante: str | None


@dataclass(frozen=True)
class UnidadPrecio:
    """LA unidad del motor: lo que recibe UN precio, UN goal y UNA decision
    al dia. Es una fila de `listing` (Amazon: un ASIN; MeLi: una publicacion).

    `miembros` tiene siempre al menos uno; en Amazon exactamente uno.
    `producto_ancla` es `listing.product_id`: identidad, no costo.
    """

    listing_id: int
    plataforma: Plataforma
    externo: str
    canal: Canal | None
    producto_ancla: int
    miembros: tuple[Miembro, ...]


@dataclass(frozen=True)
class UnidadActiva:
    """Una activa canonica del catalogo, con lo que la cobertura necesita."""

    unidad: UnidadPrecio | None
    seller_sku: str
    precio: Importe | None
    dias_sin_reportar: int


Disponibilidad = Literal["disponible", "no_disponible", "sin_observacion"]


@dataclass(frozen=True)
class DiaUnidad:
    """Un dia de una unidad, ya normalizado por el adaptador.

    `disponible` = ese dia se podia comprar. `exposiciones`/`clics` son la
    senal temprana; None = no hay dato de ese dia (nunca cero inventado).
    `buy_box_propia` se conserva solo para el aviso; ninguna regla la
    consulta.
    """

    dia: date
    unidades: int
    disponibilidad: Disponibilidad
    buy_box_propia: bool | None
    exposiciones: int | None
    clics: int | None


@dataclass(frozen=True)
class HistoriaUnidad:
    """Ventas y disponibilidad atribuidas a ESTA unidad, no al producto."""

    dias: tuple[DiaUnidad, ...]
    primera_venta: date | None
    ledger_cubierto_hasta: date | None
    sin_atribuir: int


@dataclass(frozen=True)
class RefsAuditoria:
    """Ids para reproducir la decision sin releer insumos."""

    escenario_id: int | None
    fee_observation_id: int | None
    oferta_observation_id: int | None
    envio_muestra_id: int | None
    product_id: int | None


@dataclass(frozen=True)
class Cotizacion:
    """Fees reales a un precio. `fees is None` exactamente cuando
    `error_code is not None`."""

    precio: Importe
    fees: Fees | None
    estimada_en: datetime | None
    error_code: str | None

    def __post_init__(self) -> None:
        if (self.fees is None) == (self.error_code is None):
            raise ValueError("cotizacion exige fees o error_code, no ambos ni ninguno")


@dataclass(frozen=True)
class Acuse:
    """Respuesta de la plataforma a una escritura, ya saneada."""

    aceptada: bool
    codigo: str | None
    cuerpo: Mapping[str, Any]


@dataclass(frozen=True)
class EstadoVivo:
    """Lo que el motor necesita saber del precio vivo ANTES de escribir.

    `precio` es el precio de venta leido ahora; `precio_lista` es el precio de
    lista (MeLi `original_price`, Amazon `our_price`) cuando la fuente lo
    publica; `en_promocion` es verdadero si hay un descuento vigente,
    programado o ilegible. Con `en_promocion` el motor no escribe ni revierte:
    primero se sale de la promocion (diseno 11.1).
    """

    precio: Importe
    precio_lista: Importe | None
    en_promocion: bool


class PrecioVivoAusente(Exception):
    """No hay precio propio legible: no se escribe nada."""


class EscrituraNoDisponible(Exception):
    """El camino de escritura de esta plataforma aun no tiene forma sellada
    por sonda."""


@runtime_checkable
class Vitrina(Protocol):
    """Cara de LECTURA de una plataforma: solo base, sin red ni credenciales."""

    clave: Plataforma
    # CLARIDAD 01 E.2: la corrida decide, mide y aplica solo sobre `catalogo`
    # (Amazon: lo que esta a la venta); sin el, sobre todo goal vigente (MeLi).
    filtra_catalogo: bool

    def catalogo(self, conn: Conexion, *, hoy: date) -> tuple[UnidadActiva, ...]:
        """Activas canonicas. UNA definicion por plataforma, usada por la
        cobertura y por el denominador del fusible."""
        ...

    def unidades(self, conn: Conexion, listing_ids: Sequence[int]) -> Mapping[int, UnidadPrecio]:
        """La unidad de cada listing, por lote, con sus miembros reales. UNICO
        constructor de `UnidadPrecio` fuera de las pruebas (lo implementa cada
        adaptador): la que decide, la que escribe, la que revierte, la que
        confirma y la del catalogo son la misma. Un listing que no existe o no
        es de esta plataforma no viene en el mapa."""
        ...

    def insumos(
        self,
        conn: Conexion,
        unidades: Sequence[UnidadPrecio],
        *,
        hoy: date,
        ahora: datetime,
        config: Any,
        metas: Mapping[int, MetaGoal],
    ) -> Mapping[int, Lectura]:
        """La lectura del dia y la historia de CADA unidad, por `listing_id`.

        Una llamada por plataforma (lecturas por lote). Toda unidad pedida
        viene en la respuesta. Nunca levanta por un dato faltante: el motivo
        viaja en `Lectura(entrada=None, motivo=...)`.
        """
        ...

    def observado(
        self, conn: Conexion, unidad: UnidadPrecio, *, despues_de: date, hasta: date
    ) -> ObservacionPricing | None:
        """La observacion propia mas reciente en `(despues_de, hasta]`: es lo
        que cierra un cambio enviado. None = todavia no hay."""
        ...


@runtime_checkable
class Mercado(Vitrina, Protocol):
    """Una plataforma completa: `Vitrina` mas lo que cruza la red.

    `escribir` es la UNICA mutacion externa del motor.
    """

    def validar_destino(self, unidad: UnidadPrecio) -> None:
        """Valida que la unidad tiene identificadores completos para escribir."""
        ...

    def cotizar(self, conn: Conexion, oferta: object, precio: Importe) -> Cotizacion:
        """Fees reales a `precio`. Un error de la plataforma es un
        `Cotizacion(error_code=...)`, no una excepcion."""
        ...

    def cotizacion_guardada(
        self,
        conn: Conexion,
        *,
        evento: str,
        listing_id: int,
        hoy: date,
        oferta_id: int,
        pedido: Any,
    ) -> tuple[int, Cotizacion] | None:
        """Reusa una cotizacion ya persistida hoy para el mismo intento, o None."""
        ...

    def estado_vivo(self, unidad: UnidadPrecio) -> EstadoVivo:
        """Precio propio, precio de lista y si hay promocion, leidos ahora.

        Levanta `PrecioVivoAusente` si la lectura falla: el motor cae en
        `sin_precio_vivo` (como hoy) y no escribe nada.
        """

    def escribir(self, unidad: UnidadPrecio, precio: Importe) -> Acuse:
        """Pide a la plataforma que el precio sea `precio`. No toca la base."""
        ...

    def cerrar(self) -> None: ...


@dataclass(frozen=True)
class MetaGoal:
    """Lo unico que la corrida sabe y el escenario no: el goal del dia."""

    goal: Decimal
    mode: str
    goal_vigente_desde: date


@dataclass(frozen=True)
class Lectura:
    """El dia de una unidad ya resuelto por el adaptador.

    `entrada` es `None` cuando no hay escenario disponible (el motivo viaja
    en `motivo`); `cotizable` es la oferta resuelta para cotizar (token
    opaco que `Mercado.cotizar` entiende); `fees_escenario` trae los fees
    del escenario ya partidos o el motivo cuando partirlos fallo.
    `historia` la arma el adaptador y la consume S.7; `None` sin cuenta
    disponible.
    """

    entrada: EntradaDecision | None
    motivo: str | None
    diagnostico: str
    ids: dict | None
    cotizable: object
    fees_escenario: Fees | str
    historia: HistoriaUnidad | None = None
    en_promocion: bool = False


def miembro_que_manda(
    cuentas: Sequence[tuple[Miembro, Cuenta]], goal_de: Callable[[Miembro], Decimal]
) -> tuple[Miembro, Cuenta]:
    """El miembro cuyo precio estrella es el mas alto: fija el precio de toda
    la unidad. Empate -> `seller_sku` ascendente (determinista)."""
    mejor: tuple[Miembro, Cuenta] | None = None
    mejor_p = None
    for miembro, cuenta in sorted(cuentas, key=lambda par: par[0].seller_sku):
        ref = cuenta.fees.variable.valor / cuenta.precio.valor
        iva_divisor = divisor_de_iva(
            cuenta.precio.valor, cuenta.ingreso.valor, cuenta.envio_cobrado.valor
        )
        estrella = precio_estrella(
            cuenta.costo.valor,
            cuenta.fees.fijo.valor,
            cuenta.envio.importe.valor,
            cuenta.retencion.valor / cuenta.ingreso.valor,
            goal_de(miembro),
            iva_divisor,
            iva_divisor != 1,
            ref,
            cobrado=cuenta.envio_cobrado.valor,
        )
        if mejor_p is None or estrella > mejor_p:
            mejor, mejor_p = (miembro, cuenta), estrella
    if mejor is None:
        raise ValueError("miembro_que_manda sin miembros")
    return mejor
