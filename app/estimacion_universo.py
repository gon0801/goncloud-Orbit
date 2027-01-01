"""Registro de universos de estimacion (REPRICING 02, seccion M, corte 0).

La frontera de ABAJO de la estimacion: un universo es un `platform/canal`
con su moneda de venta, de donde sale su envio (L) y si tiene cotizador
real. Cuatro entradas; agregar un universo es una linea aqui y una fila en
`estimacion_politica_version`.

En 0.a el registro existe y el cotizador de todas las entradas es None: F.3
cablea el de Amazon y M.3 el de MeLi (`CotizadorMeli`, GET a
`listing_prices`). `logistica_del_universo` tambien llega con F.3.

`cotizador` guarda la CLASE (factoria), no una instancia: construir un
cotizador pide credenciales y transporte, y el registro se importa sin
ellos. `None` sigue significando "este universo no cotiza de verdad".
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Literal

import psycopg

from app.estimacion_amazon import CotizadorAmazon
from app.meli.estimacion import CotizadorMeli
from app.precio.tipos import (
    EnvioImputado,
    EnvioIncluido,
    EnvioPropio,
    Importe,
    MuestraEnvio,
)

__all__ = [
    "Envio",
    "LogisticaResuelta",
    "Universo",
    "envio_a_logistica",
    "logistica_del_universo",
    "plataformas_con_cotizador",
    "universo_de",
]

Cotizador = Any
Envio = EnvioIncluido | EnvioPropio | EnvioImputado


@dataclass(frozen=True)
class LogisticaResuelta:
    """Envio desarmado para la entrada del calculo y las columnas."""

    logistica: Decimal | None
    origen: str | None
    muestra_id: int | None
    envio_cobrado: Decimal | None


def envio_a_logistica(envio: Envio) -> LogisticaResuelta:
    """Envio a logistica con su sobre para la entrada y las columnas."""
    if isinstance(envio, EnvioIncluido):
        return LogisticaResuelta(envio.importe.valor, "politica", None, None)
    cobro = envio.muestra.cobro
    return LogisticaResuelta(
        envio.importe.valor,
        envio.muestra.origen,
        envio.muestra.id,
        None if cobro is None else cobro.valor,
    )


@dataclass(frozen=True)
class Universo:
    """Un `platform/canal`, con las constantes de su politica.

    `cobra_envio`: el envio que paga el cliente se guarda y se estima como
    ingreso (`amazon_us/fbm`). Sin el, la muestra de cobro queda nula.
    """

    plataforma: str
    canal: str
    moneda_venta: str
    envio: Literal["politica", "muestra"]
    fx_max_dias: int | None
    cobra_envio: bool
    cotizador: Cotizador | None = None

    @property
    def clave(self) -> str:
        return f"{self.plataforma}/{self.canal}"


_REGISTRO: dict[tuple[str, str], Universo] = {
    ("amazon_mx", "fba"): Universo(
        plataforma="amazon_mx",
        canal="fba",
        moneda_venta="MXN",
        envio="politica",
        fx_max_dias=None,
        cobra_envio=False,
        cotizador=CotizadorAmazon,
    ),
    ("amazon_mx", "fbm"): Universo(
        plataforma="amazon_mx",
        canal="fbm",
        moneda_venta="MXN",
        envio="muestra",
        fx_max_dias=None,
        cobra_envio=False,
        cotizador=CotizadorAmazon,
    ),
    ("amazon_us", "fbm"): Universo(
        plataforma="amazon_us",
        canal="fbm",
        moneda_venta="USD",
        envio="muestra",
        fx_max_dias=3,
        cobra_envio=True,
        cotizador=CotizadorAmazon,
    ),
    ("meli", "meli"): Universo(
        plataforma="meli",
        canal="meli",
        moneda_venta="MXN",
        envio="muestra",
        fx_max_dias=None,
        cobra_envio=False,
        cotizador=CotizadorMeli,
    ),
}


def universo_de(plataforma: str, canal: str) -> Universo | None:
    """None = `universo_no_soportado` (motivo, no excepcion)."""
    return _REGISTRO.get((plataforma, canal))


def plataformas_con_cotizador() -> tuple[str, ...]:
    """Plataformas del registro con cotizador (las que ingiere la estimacion)."""
    return tuple(sorted({u.plataforma for u in _REGISTRO.values() if u.cotizador is not None}))


_SQL_MUESTRA = (
    "SELECT id, product_id, platform, canal, origen, valor, valor_currency,"
    " envios, donantes, familia_id, ventana_desde, ventana_hasta, regla_version,"
    " cobrado_mediana, cobrado_mediana_currency"
    " FROM precio_envio_muestra"
    " WHERE product_id = %s AND platform = %s AND canal = %s"
    " ORDER BY calculada_at DESC, id DESC LIMIT 1"
)


def logistica_del_universo(
    conn: psycopg.Connection,
    universo: Universo,
    *,
    product_id: int,
    politica_settings: dict,
) -> Envio | str:
    """`L` ya resuelta para el producto, o el motivo que la frena.

    `politica`: la constante sellada, en moneda de venta. `muestra`: la
    ultima fila del job; sin fila, `envio_sin_historia`. Solo se acepta una
    muestra en la moneda de venta y, con `cobra_envio`, con su cobro en esa
    moneda; si no, `envio_sin_historia`. La ultima muestra no caduca.
    """
    if universo.envio == "politica":
        raw = politica_settings.get("logistica")
        try:
            valor = Decimal(str(raw))
        except (ArithmeticError, ValueError):
            return "politica_invalida"
        return EnvioIncluido(Importe(valor, universo.moneda_venta))
    fila = conn.execute(_SQL_MUESTRA, (product_id, universo.plataforma, universo.canal)).fetchone()
    if fila is None:
        return "envio_sin_historia"
    (mid, pid, plat, canal, origen, valor, moneda, envios, donantes) = fila[:9]
    fid, desde, hasta, regla, cobrado, cobrado_moneda = fila[9:15]
    if moneda != universo.moneda_venta:
        return "envio_sin_historia"
    cobro: Importe | None = None
    if universo.cobra_envio:
        if cobrado is None or str(cobrado_moneda) != universo.moneda_venta:
            return "envio_sin_historia"
        cobro = Importe(cobrado, universo.moneda_venta)
    muestra = MuestraEnvio(
        id=mid,
        product_id=pid,
        plataforma=str(plat),
        canal=str(canal),
        origen=origen,
        valor=Importe(valor, moneda),
        envios=envios,
        donantes=donantes,
        ventana=(desde, hasta),
        regla_version=regla,
        cobro=cobro,
    )
    if origen == "propio":
        return EnvioPropio(muestra.valor, muestra)
    return EnvioImputado(muestra.valor, muestra)
