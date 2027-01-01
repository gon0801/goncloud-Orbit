"""Evaluador de promociones (PROMOCIONES 01 P5, seccion 6.2 del diseno; puro).

Sin red, sin base, sin HTTP y sin reloj: la hora (`ahora`) entra como argumento.
Todo monto es `Decimal` con su moneda; nunca `float` (Regla 4). Las reglas son
las de la seccion 6.2, con la paridad obligatoria contra
`docs/evidencia/promociones-01/prototipo.py`:

- quien paga: `vendedor` paga todo, `compartido` usa el porcentaje de la
  plataforma, `plataforma` sin porcentaje se toma 100 %, y un tipo sin regla
  (`desconocido`) no se evalua;
- la cuenta S4 vale si su precio coincide (1 % de tolerancia) con el precio de
  lista o con el precio promocional activo;
- la cuenta madura a las 48 h; el lector las rechaza y aqui se vuelve a exigir
  (Regla 2: la regla vive en un solo lugar y se importa);
- en Mercado Libre, un precio con promocion debajo de $299 cambia el cargo fijo
  y el envio: hay que recotizar;
- ganancia por pieza con `fee_variable` + retenciones proporcionales al precio y
  costo, envio y cargo fijo fijos;
- el reembolso de una co-fondeada se evalua con el supuesto conservador (paga
  comision e impuestos como el precio) hasta comprobarlo (diseno, seccion 11);
- venta extra necesaria = ganancia hoy / ganancia con la promocion - 1.

Los motivos de `sin_datos` viven aqui. `app/estimacion_reader.py` devuelve la
fila cruda del escenario y no emite motivos, para no tocar el candado de
`MOTIVOS_ESTIMACION` de `tests/test_precio02_contratos.py`.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from decimal import Decimal

from app.promos.modelo import Moneda, OfertaPromo

__all__ = [
    "DESFASE_MAXIMO",
    "EDAD_MAXIMA",
    "MOTIVOS_PROMO",
    "UMBRAL_CARGO_FIJO_MELI",
    "UMBRAL_POR_DEFECTO",
    "VEREDICTOS",
    "CuentaBase",
    "Evaluacion",
    "SinCuenta",
    "evaluar",
    "es_vieja",
]

# Decision 1 del diseno (2026-12-04): 10 % de venta extra necesaria.
UMBRAL_POR_DEFECTO = Decimal("0.10")
# Debajo de $299 cambian el cargo fijo y el envio de Mercado Libre: recotizar.
UMBRAL_CARGO_FIJO_MELI = Decimal("299")
# Tolerancia del desfase entre la cuenta y el precio de lista o promocional.
DESFASE_MAXIMO = Decimal("0.01")
# La cuenta de margen madura a las 48 h (HORAS_MARGEN de MELI ADS, seccion 6.2).
EDAD_MAXIMA = dt.timedelta(hours=48)

VEREDICTOS = ("te_cuesta_poco", "te_cuesta_mucho", "pierdes_dinero", "sin_datos")

# Codigos de motivo de `sin_datos`; el texto de pantalla vive en `app/etiquetas.py`.
MOTIVOS_PROMO = (
    "sin_cuenta",
    "cuenta_vieja",
    "sin_precio_lista",
    "cuenta_desfasada",
    "cruza_299",
    "hoy_pierde_dinero",
    "paga_desconocido",
    "compartido_sin_porcentaje",
)


@dataclass(frozen=True)
class CuentaBase:
    """La cuenta S4 vigente de una publicacion, en la forma que pide 6.2."""

    moneda: Moneda
    precio: Decimal
    costo: Decimal
    envio: Decimal
    fee_fijo: Decimal
    proporcional: Decimal
    observada_en: dt.datetime
    envio_cobrado: Decimal = Decimal(0)


@dataclass(frozen=True)
class SinCuenta:
    """La fila cruda del escenario cuando no sirve: estado y edad, sin motivo.

    `estado` es el que trae la base (`desactualizada`, `incompleta`...); `None`
    cuando no hay ninguna fila. `vencida` lo sella el lector cuando la fila
    existe pero tiene mas de `EDAD_MAXIMA`. El motivo lo pone `evaluar`.
    """

    estado: str | None
    observada_en: dt.datetime | None = None
    vencida: bool = False


@dataclass(frozen=True)
class Evaluacion:
    """El veredicto y cada numero que se muestra, listos para la pantalla."""

    veredicto: str
    motivo: str | None
    moneda: Moneda
    precio_lista: Decimal | None
    precio: Decimal | None
    descuento: Decimal | None
    ganancia_hoy: Decimal | None
    ganancia_promo: Decimal | None
    venta_extra: Decimal | None
    reembolso: Decimal | None
    supuesto_reembolso: bool
    cargo: Decimal | None


def es_vieja(
    observada_en: dt.datetime,
    ahora: dt.datetime,
    max_edad: dt.timedelta = EDAD_MAXIMA,
) -> bool:
    """Una cuenta con mas de `max_edad` no sirve: el catalogo corre una vez al dia
    y `leer_cuenta` caduca a las 6 h (seccion 6.2)."""
    return ahora - observada_en > max_edad


def _porcentaje_plataforma(oferta: OfertaPromo) -> Decimal:
    """Tanto por uno que pone la plataforma, o `None` si falta un dato obligatorio.

    - `vendedor`: 0.
    - `plataforma` sin porcentaje: 100 % (6.2).
    - `compartido` sin porcentaje: falta el dato (no se inventa).
    """
    paga = oferta.financiamiento.paga
    if paga == "vendedor":
        return Decimal(0)
    if paga == "plataforma":
        pct = oferta.financiamiento.plataforma_pct
        return (pct if pct is not None else Decimal(100)) / Decimal(100)
    if paga == "compartido":
        return oferta.financiamiento.plataforma_pct / Decimal(100)  # type: ignore[operator]
    raise ValueError(f"quien paga {paga!r} no se evalua")


def _coincide(cuenta: CuentaBase, precio: Decimal | None) -> bool:
    """La cuenta coincide con un precio con 1 % de tolerancia."""
    if precio is None or precio <= 0:
        return False
    return abs(cuenta.precio - precio) / precio <= DESFASE_MAXIMO


def _desfase(cuenta: CuentaBase, oferta: OfertaPromo) -> bool:
    """La cuenta vale por el precio de lista o por el precio promocional activo."""
    if _coincide(cuenta, oferta.precio_lista):
        return True
    return oferta.estado in ("activa", "pendiente") and _coincide(cuenta, oferta.precio_promo)


def _sin_datos(
    oferta: OfertaPromo,
    precio: Decimal | None,
    motivo: str,
    *,
    descuento: Decimal | None = None,
) -> Evaluacion:
    if motivo not in MOTIVOS_PROMO:
        raise ValueError(f"motivo de promocion desconocido: {motivo}")
    return Evaluacion(
        veredicto="sin_datos",
        motivo=motivo,
        moneda=oferta.moneda,
        precio_lista=oferta.precio_lista,
        precio=precio,
        descuento=descuento,
        ganancia_hoy=None,
        ganancia_promo=None,
        venta_extra=None,
        reembolso=None,
        supuesto_reembolso=False,
        cargo=None,
    )


def evaluar(
    oferta: OfertaPromo,
    base: CuentaBase | SinCuenta | None,
    precio: Decimal,
    umbral: Decimal = UMBRAL_POR_DEFECTO,
    *,
    ahora: dt.datetime,
) -> Evaluacion:
    """Aplica las reglas de 6.2 a `precio` para la oferta y la cuenta dadas.

    `ahora` es obligatorio: el evaluador es puro y el reloj no entra por la
    puerta de atras.
    """
    if ahora.tzinfo is None or ahora.utcoffset() is None:
        raise ValueError("ahora debe incluir zona horaria")

    paga = oferta.financiamiento.paga
    if paga == "desconocido":
        return _sin_datos(oferta, precio, "paga_desconocido")
    if paga == "compartido" and oferta.financiamiento.plataforma_pct is None:
        return _sin_datos(oferta, precio, "compartido_sin_porcentaje")
    if isinstance(base, SinCuenta) or base is None:
        if isinstance(base, SinCuenta) and base.vencida:
            return _sin_datos(oferta, precio, "cuenta_vieja")
        return _sin_datos(oferta, precio, "sin_cuenta")
    # Regla 4: solo se comparan montos de la misma moneda. Una cuenta de otra
    # moneda no se evalua; el llamador la pinta sin cuenta (nunca se inventa un
    # tipo de cambio).
    if base.moneda != oferta.moneda:
        raise ValueError(
            f"la cuenta esta en {base.moneda} y la oferta en {oferta.moneda}:"
            " monedas distintas, no se pueden comparar"
        )
    if es_vieja(base.observada_en, ahora):
        return _sin_datos(oferta, precio, "cuenta_vieja")

    lista = oferta.precio_lista
    if lista is None or lista <= 0:
        return _sin_datos(oferta, precio, "sin_precio_lista")
    if precio <= 0:
        return _sin_datos(oferta, precio, "sin_precio_lista")
    if not _desfase(base, oferta):
        return _sin_datos(oferta, precio, "cuenta_desfasada")

    descuento = Decimal(1) - precio / lista
    if oferta.plataforma == "meli" and precio < UMBRAL_CARGO_FIJO_MELI:
        return _sin_datos(oferta, precio, "cruza_299", descuento=descuento)

    fijos = base.costo + base.envio + base.fee_fijo - base.envio_cobrado
    ganancia_hoy = lista * (Decimal(1) - base.proporcional) - fijos
    if ganancia_hoy <= 0:
        return _sin_datos(oferta, precio, "hoy_pierde_dinero", descuento=descuento)

    cargo = (
        oferta.cargo_promocion
        if oferta.tipo.cargo == "por_unidad" and oferta.cargo_promocion is not None
        else None
    )
    pct = _porcentaje_plataforma(oferta)
    reembolso = (lista - precio) * pct
    # Supuesto conservador (seccion 6.2/11): el reembolso paga comision e
    # impuestos como el precio. Comprobado con el primer pedido co-fondeado.
    ganancia_promo = (precio + reembolso) * (Decimal(1) - base.proporcional) - fijos
    if cargo is not None:
        ganancia_promo -= cargo

    comun = {
        "moneda": oferta.moneda,
        "precio_lista": lista,
        "precio": precio,
        "descuento": descuento,
        "ganancia_hoy": ganancia_hoy,
        "ganancia_promo": ganancia_promo,
        "reembolso": reembolso,
        "supuesto_reembolso": reembolso > 0,
        "cargo": cargo,
    }
    if ganancia_promo <= 0:
        return Evaluacion(veredicto="pierdes_dinero", motivo=None, venta_extra=None, **comun)
    venta_extra = ganancia_hoy / ganancia_promo - Decimal(1)
    veredicto = "te_cuesta_poco" if venta_extra <= umbral else "te_cuesta_mucho"
    return Evaluacion(veredicto=veredicto, motivo=None, venta_extra=venta_extra, **comun)
