"""Tipos de dominio de las promociones (PROMOCIONES 01, seccion 6.1; puro).

Sin red, sin base, sin reloj: la hora y el transporte entran por argumento. El
registro `TIPOS` es la unica fuente de "quien paga" y de "es invitacion"; lo que
no esta registrado se queda con `paga="desconocido"` y no se evalua (Regla 3: un
dato faltante se representa como tal, nunca con una constante inventada).

Regla 4: ningun monto es `float` en Python; los importes son `Decimal` con su
moneda. La moneda de cada plataforma sale de la fuente existente
(`PLATAFORMAS_MONEDA` del motor de precios); MeLi opera en pesos por el propio
ENUM `platform` de la base (`0001_initial.sql`), sin un diccionario nuevo aqui.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Literal

from app.optimizer.bid import PLATAFORMAS_MONEDA

Plataforma = Literal["meli", "amazon_mx", "amazon_us"]
EstadoOferta = Literal["candidata", "pendiente", "activa", "terminada", "rechazada"]
QuienPaga = Literal["vendedor", "compartido", "plataforma", "desconocido"]
Fuente = Literal["por_promocion", "por_publicacion", "amazon_promociones", "amazon_listings"]
Moneda = Literal["MXN", "USD"]
Cargo = Literal["ninguno", "por_unidad", "por_campana"]

ESTADOS: tuple[EstadoOferta, ...] = (
    "candidata",
    "pendiente",
    "activa",
    "terminada",
    "rechazada",
)

# Tope de descuento sobre el precio de referencia (PROMOCIONES 02, decision 1):
# una sola constante para las tres plataformas y para la pantalla.
TOPE_DESCUENTO = Decimal("0.30")

# Texto unico de los tipos que aun no tienen sonda de escritura (A2). Lo usan
# el servidor, la puerta de MeLi y la pantalla.
TEXTO_TIPO_NO_APLICABLE = (
    "este tipo de promoción todavía no se puede aplicar desde Orbit; "
    "hazlo desde el panel de Mercado Libre"
)


class PrecioFueraDelTope(ValueError):
    """El precio pedido no es un descuento valido frente a la referencia."""


def moneda_de(plataforma: Plataforma) -> Moneda:
    """Moneda de la plataforma, de la fuente unica que ya existe.

    MeLi es MLM (pesos) por definicion del tipo `platform`; Amazon sale de
    `PLATAFORMAS_MONEDA` del motor. Si se escribiera otro mapa aqui, un tercer
    mercado actualizaria uno solo (el error de 18.66x que la Regla 2 persigue).
    """
    if plataforma == "meli":
        return "MXN"
    return PLATAFORMAS_MONEDA[plataforma]  # type: ignore[return-value]


def valida_tope(
    precio: Decimal,
    referencia: Decimal,
    moneda_precio: Moneda | str,
    moneda_ref: Moneda | str,
) -> None:
    """El precio pedido es un descuento dentro del tope (puro, sin base).

    Regla 4: solo se comparan `Decimal` de la misma moneda. Un precio igual o
    mayor a la referencia no es un descuento; por debajo de `1 - TOPE_DESCUENTO`
    el descuento es mayor al tope y se hace desde el panel de la plataforma.
    """
    if moneda_precio != moneda_ref:
        raise PrecioFueraDelTope(
            f"la referencia esta en {moneda_ref} y el precio en {moneda_precio}: "
            "no se pueden comparar"
        )
    if precio >= referencia:
        raise PrecioFueraDelTope("ese precio no es un descuento")
    minimo = referencia * (Decimal(1) - TOPE_DESCUENTO)
    if precio < minimo:
        raise PrecioFueraDelTope("descuento mayor al 30 %; si lo quieres, hazlo desde el panel")


@dataclass(frozen=True)
class TipoPromo:
    """Una fila del registro de tipos: nada de `if` por tipo en el resto."""

    codigo: str
    plataforma: Plataforma
    paga_por_defecto: QuienPaga
    es_invitacion: bool
    etiqueta: str
    se_puede_aplicar: bool
    cargo: Cargo


def _tipo(
    codigo: str,
    paga: QuienPaga,
    etiqueta: str,
    *,
    es_invitacion: bool = True,
    se_puede_aplicar: bool = True,
    cargo: Cargo = "ninguno",
    plataforma: Plataforma = "meli",
) -> TipoPromo:
    return TipoPromo(
        codigo=codigo,
        plataforma=plataforma,
        paga_por_defecto=paga,
        es_invitacion=es_invitacion,
        etiqueta=etiqueta,
        se_puede_aplicar=se_puede_aplicar,
        cargo=cargo,
    )


# Tipos vistos en produccion el 2026-12-04 (sonda.out.txt): LIGHTNING, DEAL,
# PRICE_DISCOUNT (descuento propio, siempre disponible: no es invitacion),
# SMART y PRICE_MATCHING (co-fondeadas: MeLi pone un porcentaje).
TIPOS: Mapping[tuple[Plataforma, str], TipoPromo] = {
    # PROMOCIONES 02 (decision 3): solo DEAL esta sellado por la sonda S5.
    # Los demas tipos se abren uno por uno con su propia sonda; mientras,
    # `se_puede_aplicar=False` y la pantalla manda al panel de Mercado Libre.
    ("meli", "LIGHTNING"): _tipo("LIGHTNING", "vendedor", "Relámpago", se_puede_aplicar=False),
    ("meli", "DEAL"): _tipo("DEAL", "vendedor", "Oferta del día"),
    ("meli", "PRICE_DISCOUNT"): _tipo(
        "PRICE_DISCOUNT",
        "vendedor",
        "Descuento propio",
        es_invitacion=False,
        se_puede_aplicar=False,
    ),
    ("meli", "SMART"): _tipo(
        "SMART", "compartido", "Crece tus ventas con Mercado Libre", se_puede_aplicar=False
    ),
    ("meli", "PRICE_MATCHING"): _tipo(
        "PRICE_MATCHING", "compartido", "Ajuste ganador con MeLi", se_puede_aplicar=False
    ),
    # Amazon (P5, pantalla y simulador): el precio rebajado de Listings
    # (`PRICE_DISCOUNT`, el mismo codigo que proyecta P4) y las dos figuras que
    # se simulan porque Promotions API no las crea (seccion 8 del diseno):
    # un cupon, que cobra por unidad canjeada, y una oferta, que cobra por
    # campana. Sin registro el tipo cae en `desconocido` y no se evalua.
    ("amazon_mx", "PRICE_DISCOUNT"): _tipo(
        "PRICE_DISCOUNT",
        "vendedor",
        "Precio rebajado de Amazon",
        es_invitacion=False,
        plataforma="amazon_mx",
    ),
    ("amazon_us", "PRICE_DISCOUNT"): _tipo(
        "PRICE_DISCOUNT",
        "vendedor",
        "Precio rebajado de Amazon",
        es_invitacion=False,
        plataforma="amazon_us",
    ),
    ("amazon_mx", "COUPON"): _tipo(
        "COUPON",
        "vendedor",
        "Cupón de Amazon",
        es_invitacion=False,
        se_puede_aplicar=False,
        cargo="por_unidad",
        plataforma="amazon_mx",
    ),
    ("amazon_us", "COUPON"): _tipo(
        "COUPON",
        "vendedor",
        "Cupón de Amazon",
        es_invitacion=False,
        se_puede_aplicar=False,
        cargo="por_unidad",
        plataforma="amazon_us",
    ),
    ("amazon_mx", "PERCENTAGE_OFF"): _tipo(
        "PERCENTAGE_OFF",
        "vendedor",
        "Oferta de Amazon",
        es_invitacion=False,
        se_puede_aplicar=False,
        cargo="por_campana",
        plataforma="amazon_mx",
    ),
    ("amazon_us", "PERCENTAGE_OFF"): _tipo(
        "PERCENTAGE_OFF",
        "vendedor",
        "Oferta de Amazon",
        es_invitacion=False,
        se_puede_aplicar=False,
        cargo="por_campana",
        plataforma="amazon_us",
    ),
}

TIPO_DESCONOCIDO = TipoPromo(
    codigo="desconocido",
    plataforma="meli",
    paga_por_defecto="desconocido",
    es_invitacion=False,
    etiqueta="Tipo de promoción sin regla",
    se_puede_aplicar=False,
    cargo="ninguno",
)


def tipo_de(plataforma: Plataforma, codigo: str | None) -> TipoPromo:
    """El tipo registrado, o el marcador `desconocido` (que no se evalua).

    Un tipo real no registrado conserva su `codigo` (Regla 3: la historia
    append-only no puede guardar la constante `desconocido` en lugar del dato
    observado; cuando P5 registre el tipo, esa historia se podra reclasificar).
    Solo la politica (`paga`, invitacion, aplicabilidad) queda en desconocido.
    """
    if codigo is None:
        return TIPO_DESCONOCIDO
    limpio = codigo.strip().upper()
    if not limpio:
        return TIPO_DESCONOCIDO
    encontrado = TIPOS.get((plataforma, limpio))
    if encontrado is not None:
        return encontrado
    return replace(TIPO_DESCONOCIDO, codigo=limpio)


def es_invitacion(tipo: TipoPromo) -> bool:
    """`PRICE_DISCOUNT` no es invitacion: esta siempre disponible."""
    return tipo.es_invitacion and tipo.paga_por_defecto != "desconocido"


@dataclass(frozen=True)
class Financiamiento:
    """Quien pone el descuento y en que porcentaje (None = no vino el dato)."""

    paga: QuienPaga
    plataforma_pct: Decimal | None
    vendedor_pct: Decimal | None


@dataclass(frozen=True)
class Rango:
    """Precios que la invitacion admite (minimo, maximo) y el sugerido."""

    minimo: Decimal | None
    maximo: Decimal | None
    sugerido: Decimal | None


@dataclass(frozen=True)
class OfertaPromo:
    """Una publicacion frente a una promocion, en una lectura."""

    plataforma: Plataforma
    fuente: Fuente
    promo_ref: str
    clave_oferta: str
    tipo: TipoPromo
    nombre: str | None
    inicio: dt.datetime | None
    fin: dt.datetime | None
    limite_aceptar: dt.datetime | None
    externo: str
    listing_id: int | None
    estado: EstadoOferta
    moneda: Moneda
    precio_lista: Decimal | None
    precio_promo: Decimal | None
    rango: Rango | None
    descuento: Decimal | None
    cargo_promocion: Decimal | None
    financiamiento: Financiamiento
    stock_requerido: tuple[int, int] | None
    ref_plataforma: str | None
    crudo: Mapping[str, object] = field(default_factory=dict, compare=False, repr=False)

    @property
    def union(self) -> tuple[Plataforma, str, str, str]:
        """La llave que une las dos lecturas de la misma oferta."""
        return (self.plataforma, self.promo_ref, self.clave_oferta, self.externo)


def clave_oferta(plataforma: Plataforma, ref_id: str | None, inicio: dt.datetime | None) -> str:
    """Identidad de la oferta dentro de su promocion y publicacion.

    El `ref_id` del relampago es igual en las dos lecturas (29 de 29 medidos);
    un descuento de Amazon puede tener varias ventanas y se distingue por el
    inicio. Donde no puede haber mas de una oferta, `""`.
    """
    ref = (ref_id or "").strip()
    if ref:
        return ref
    if plataforma != "meli" and inicio is not None:
        return inicio.isoformat()
    return ""


def instante(valor: object) -> dt.datetime | None:
    """Fecha ISO-8601 de la fuente, en UTC; cualquier otra cosa es None."""
    if not isinstance(valor, str):
        return None
    texto = valor.strip()
    if not texto:
        return None
    iso = texto[:-1] + "+00:00" if texto.endswith("Z") else texto
    try:
        momento = dt.datetime.fromisoformat(iso)
    except ValueError:
        return None
    if momento.tzinfo is None:
        momento = momento.replace(tzinfo=dt.UTC)
    return momento.astimezone(dt.UTC)


_ESTADOS_MELI: Mapping[str, EstadoOferta] = {
    "candidate": "candidata",
    "pending": "pendiente",
    "started": "activa",
    "finished": "terminada",
    "ended": "terminada",
}


def estado_desde_meli(status: object) -> EstadoOferta | None:
    """Estado de MeLi al vocabulario propio; None si no se reconoce."""
    if not isinstance(status, str):
        return None
    return _ESTADOS_MELI.get(status.strip().lower())


# Si las dos lecturas no coinciden en el estado, gana el mas "vivo": una oferta
# que corre no puede leerse como candidata solo porque la otra lectura la vio
# antes de arrancar.
_PREFERENCIA_ESTADO: Mapping[EstadoOferta, int] = {
    "activa": 5,
    "pendiente": 4,
    "candidata": 3,
    "terminada": 2,
    "rechazada": 1,
}


def _rellena(base: OfertaPromo, otra: OfertaPromo) -> OfertaPromo:
    """Completa los campos que a `base` le faltan; `base` manda en lo suyo."""
    cambios: dict[str, object] = {}
    for nombre in (
        "nombre",
        "inicio",
        "fin",
        "limite_aceptar",
        "listing_id",
        "precio_lista",
        "precio_promo",
        "rango",
        "descuento",
        "cargo_promocion",
        "stock_requerido",
        "ref_plataforma",
    ):
        if getattr(base, nombre) is None and getattr(otra, nombre) is not None:
            cambios[nombre] = getattr(otra, nombre)
    if base.financiamiento.paga == "desconocido" and otra.financiamiento.paga != "desconocido":
        cambios["financiamiento"] = otra.financiamiento
    if not base.crudo and otra.crudo:
        cambios["crudo"] = otra.crudo
    return replace(base, **cambios) if cambios else base


def fusionar(ofertas: Iterable[OfertaPromo]) -> list[OfertaPromo]:
    """Una oferta por llave de union, quedandose con el estado mas vivo.

    La base guarda una fila por lectura (la `fuente` esta en el `UNIQUE`); esta
    fusion es la que usan el evaluador y las pruebas para no contar dos veces
    el mismo relampago leido por las dos rutas.
    """
    agrupadas: dict[tuple[Plataforma, str, str, str], OfertaPromo] = {}
    for oferta in ofertas:
        previa = agrupadas.get(oferta.union)
        if previa is None:
            agrupadas[oferta.union] = oferta
            continue
        if _PREFERENCIA_ESTADO[oferta.estado] > _PREFERENCIA_ESTADO[previa.estado]:
            ganadora, perdedora = oferta, previa
        else:
            ganadora, perdedora = previa, oferta
        agrupadas[oferta.union] = _rellena(ganadora, perdedora)
    return list(agrupadas.values())


__all__ = [
    "ESTADOS",
    "TIPO_DESCONOCIDO",
    "TEXTO_TIPO_NO_APLICABLE",
    "TIPOS",
    "TOPE_DESCUENTO",
    "Cargo",
    "EstadoOferta",
    "Financiamiento",
    "Fuente",
    "Moneda",
    "OfertaPromo",
    "Plataforma",
    "PrecioFueraDelTope",
    "QuienPaga",
    "Rango",
    "TipoPromo",
    "clave_oferta",
    "es_invitacion",
    "estado_desde_meli",
    "fusionar",
    "instante",
    "moneda_de",
    "tipo_de",
    "valida_tope",
]
