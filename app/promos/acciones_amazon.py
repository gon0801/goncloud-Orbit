"""Reglas del precio rebajado de Amazon (PROMOCIONES 01 P7).

Segunda plataforma del camino unico (Regla 1). Aqui vive lo propio de Amazon:
que se valida antes del clic (`crea_aceptar_amazon` / `crea_salir_amazon`),
como se arma y envia el PATCH (`envia_amazon`, que despacha
`acciones.aplicar_accion`) y como se juzga con la foto de una corrida
(`cerrar_acciones_amazon_por_observacion`). Las transacciones de alta, sello y
cierre son de `app/promos/libro.py`, el unico escritor de `promo_accion`.

Regla 4: los precios son `Decimal`, nunca `float`; la moneda de la plataforma
sale de `moneda_de` (una sola fuente). La clave constante de la oferta de
Amazon es `promo_ref = 'discounted_price'` y `clave_oferta = ''`; las fechas
viven en `ventana_inicio` y `ventana_fin` (0110).
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from decimal import Decimal
from typing import Any

import psycopg

from app.promos.amazon_escritura import (
    HORAS_LISTINGS,
    AceptarAbierto,
    AcuseAmazon,
    ListingsViejo,
    ListingsVigente,
    SkuDesconocido,
    aceptar_abierto,
    construir_cuerpo_merge,
    construir_escritor_promos,
    ejecutar_merge,
    valida_clic_aceptar,
    validar_precio_y_ventana,
)
from app.promos.libro import (
    MARGEN_CIERRE,
    PLATAFORMAS_AMAZON,
    Accion,
    AccionDesconocida,
    AccionDuplicada,
    AccionNoPermitida,
    Alta,
    Corrida,
    OfertaDesconocida,
    PrecioFueraDeRango,
    Veredicto,
    ahora_utc,
    cierra_por_corrida,
    firma_de,
    modo_actual,
    registra,
)
from app.promos.modelo import Moneda, Plataforma, moneda_de, valida_tope
from app.promos.referencia import SinReferencia, precio_de_referencia

__all__ = [
    "cerrar_acciones_amazon_por_observacion",
    "crea_aceptar_amazon",
    "crea_salir_amazon",
    "envia_amazon",
]

# Clave constante de la oferta de Amazon en `promo_accion` (0110).
PROMO_REF_AMAZON = "discounted_price"

_SQL_OBSERVACIONES_AMAZON = """
SELECT estado, precio_promo, inicio, fin
  FROM promo_observacion
 WHERE ingest_run_id = %s AND platform = %s
   AND fuente = 'amazon_listings' AND externo = %s
 ORDER BY id
"""
_SQL_LECTURA_DEL_SKU = """
SELECT max(observed_at)
  FROM spapi_listing_estado_observation
 WHERE platform = %s AND seller_sku = %s AND observed_at <= %s
"""


def _traduce_rechazo(exc: Exception) -> Exception:
    """Traduce el rechazo del clic de Amazon a la excepcion del camino P6."""
    if isinstance(exc, AceptarAbierto):
        return AccionDuplicada(str(exc))
    if isinstance(exc, SkuDesconocido):
        return OfertaDesconocida(str(exc))
    return AccionNoPermitida(str(exc))


def crea_aceptar_amazon(
    conn: psycopg.Connection,
    *,
    plataforma: Plataforma,
    externo: str,
    precio: Decimal,
    inicio: dt.datetime,
    fin: dt.datetime,
    actor: str | None = None,
    ahora: dt.datetime | None = None,
) -> int:
    """INSERT + COMMIT de un `aceptar` de precio rebajado; exige modo live.

    Orden de A4: primero las lecturas de Listings y el tope (no dependen de
    acciones); despues, dentro de la transaccion de `registra`, se cierra una
    `pendiente` huerfana y solo entonces se comprueba un `aceptar` efectivo.
    """
    firma = firma_de(actor)
    if plataforma not in PLATAFORMAS_AMAZON:
        raise AccionDesconocida(f"P7 solo escribe en Amazon; llego {plataforma!r}")
    momento = ahora_utc(ahora)
    try:
        precio, inicio_utc, fin_utc = validar_precio_y_ventana(precio, inicio, fin)
    except ValueError as exc:
        raise PrecioFueraDeRango(str(exc)) from None
    if modo_actual(conn, plataforma) != "live":
        raise AccionNoPermitida(
            f"modo apagado: Aplicar solo se abre con promos_escritura.{plataforma} = live"
        )
    try:
        valida_clic_aceptar(conn, plataforma=plataforma, externo=externo, ahora=momento)
    except (SkuDesconocido, ListingsVigente, ListingsViejo) as exc:
        raise _traduce_rechazo(exc) from None
    referencia, moneda_ref = precio_de_referencia(conn, plataforma, externo, momento)
    try:
        valida_tope(precio, referencia, moneda_de(plataforma), moneda_ref)
    except SinReferencia:
        raise
    except ValueError as exc:
        raise PrecioFueraDeRango(str(exc)) from None

    def _sin_aceptar_abierto() -> None:
        try:
            aceptar_abierto(conn, plataforma=plataforma, externo=externo)
        except AceptarAbierto as exc:
            raise AccionDuplicada(str(exc)) from None

    alta = Alta(
        plataforma,
        PROMO_REF_AMAZON,
        "",
        externo,
        "aceptar",
        "live",
        firma,
        precio,
        (inicio_utc, fin_utc),
    )
    return registra(conn, alta, momento, sujeto="este SKU", guarda=_sin_aceptar_abierto)


def crea_salir_amazon(
    conn: psycopg.Connection,
    *,
    plataforma: Plataforma,
    externo: str,
    actor: str | None = None,
    ahora: dt.datetime | None = None,
) -> int:
    """INSERT + COMMIT de un `salir` de Amazon; funciona en off y en live."""
    firma = firma_de(actor)
    if plataforma not in PLATAFORMAS_AMAZON:
        raise AccionDesconocida(f"P7 solo escribe en Amazon; llego {plataforma!r}")
    momento = ahora_utc(ahora)
    modo = modo_actual(conn, plataforma)
    alta = Alta(plataforma, PROMO_REF_AMAZON, "", externo, "salir", modo, firma)
    return registra(conn, alta, momento, sujeto="este SKU")


def envia_amazon(accion: Accion, moneda: Moneda, cliente: Any | None) -> AcuseAmazon:
    """El PATCH de una accion `pendiente` de Amazon por la puerta de Listings."""
    plataforma = accion.plataforma
    if accion.accion == "aceptar":
        if accion.modo != "live":
            raise AccionNoPermitida(
                f"modo apagado: Aplicar solo se abre con promos_escritura.{plataforma} = live"
            )
        if (
            accion.precio_pedido is None
            or accion.ventana_inicio is None
            or accion.ventana_fin is None
        ):
            raise PrecioFueraDeRango("aceptar de Amazon sin precio o ventana")
        cuerpo = construir_cuerpo_merge(
            platform=accion.plataforma,
            moneda=moneda,
            inicio=accion.ventana_inicio,
            fin=accion.ventana_fin,
            precio=accion.precio_pedido,
        )
    elif accion.accion == "salir":
        cuerpo = construir_cuerpo_merge(platform=accion.plataforma, moneda=moneda, quitar=True)
    else:  # pragma: no cover - el CHECK de la tabla ya lo impide
        raise AccionDesconocida(f"accion invalida: {accion.accion!r}")
    puerta = (
        cliente
        if cliente is not None
        else construir_escritor_promos(accion.plataforma, accion.modo)
    )
    return ejecutar_merge(puerta, accion.externo, cuerpo)


def _veredicto_amazon(
    accion: str,
    *,
    ventana_inicio: dt.datetime | None,
    ventana_fin: dt.datetime | None,
    precio_pedido: Decimal | None,
    observaciones: Sequence[tuple],
    started_at: dt.datetime,
) -> Veredicto:
    """Cierre de una accion de Amazon con la foto de la corrida.

    - `aceptar`: hay una ventana con el mismo inicio en `pendiente` o `activa`
      -> `observada_activa`; si corrio con otro precio, `observada_no_activa`.
      Sin ventana observada -> `observada_no_activa` (la foto de Listings es
      por SKU: la ausencia es evidencia). Una ventana cuyo `fin` ya paso antes
      de la lectura cierra `terminada_sin_observar`.
    - `salir`: si queda cualquier ventana viva en la foto, `observada_activa`;
      si no, `observada_no_activa`.
    """
    vivas = [fila for fila in observaciones if str(fila[0]) in ("pendiente", "activa")]
    if accion == "salir":
        return "observada_activa" if vivas else "observada_no_activa"
    if ventana_fin is not None and ventana_fin <= started_at:
        return "terminada_sin_observar"
    for estado, precio_promo, inicio, _fin in observaciones:
        if str(estado) not in ("pendiente", "activa"):
            continue
        mismo_inicio = (
            isinstance(inicio, dt.datetime)
            and ventana_inicio is not None
            and inicio == ventana_inicio
        )
        if not mismo_inicio:
            continue
        if precio_pedido is None or precio_promo is None:
            return "observada_activa"
        observado = Decimal(str(precio_promo))
        return "observada_activa" if observado == precio_pedido else "observada_no_activa"
    return "observada_no_activa"


def _juez_amazon(
    conn: psycopg.Connection, corrida: Corrida, ultima: Accion, sellada: dt.datetime
) -> Veredicto | None:
    """Juzga solo con una lectura de Listings posterior al sello.

    El margen de 2 minutos se mide contra la HORA DE LECTURA DE LISTINGS de ese
    SKU, no contra el arranque de la corrida: la foto de Listings puede ser
    anterior al sello (la escribe `spapi-diario` y puede tener hasta 36 h). Una
    foto previa no prueba ni la presencia ni la ausencia del descuento. Es el
    espejo de `despues_de` del cierre de MeLi.
    """
    leida = conn.execute(
        _SQL_LECTURA_DEL_SKU, (corrida.plataforma, ultima.externo, corrida.started_at)
    ).fetchone()
    leida_en = leida[0] if leida is not None else None
    if not isinstance(leida_en, dt.datetime):
        return None  # sin lectura de Listings de ese SKU: no se juzga
    if leida_en.tzinfo is None:
        leida_en = leida_en.replace(tzinfo=dt.UTC)
    # La foto de Listings pudo leerse ANTES del sello (o excluirse de la
    # corrida por tener mas de 36 h): no prueba el resultado del PATCH.
    if leida_en < sellada + MARGEN_CIERRE:
        return None
    if leida_en < corrida.started_at - dt.timedelta(hours=HORAS_LISTINGS):
        return None
    observaciones = conn.execute(
        _SQL_OBSERVACIONES_AMAZON, (corrida.id, corrida.plataforma, ultima.externo)
    ).fetchall()
    return _veredicto_amazon(
        ultima.accion,
        ventana_inicio=ultima.ventana_inicio,
        ventana_fin=ultima.ventana_fin,
        precio_pedido=ultima.precio_pedido,
        observaciones=observaciones,
        started_at=corrida.started_at,
    )


def cerrar_acciones_amazon_por_observacion(
    conn: psycopg.Connection,
    run_id: int,
    *,
    ahora: dt.datetime | None = None,
) -> dict:
    """Cierra acciones de Amazon con la foto de una corrida de promociones.

    La llama `ingesta_promos` de Amazon al final.
    """
    return cierra_por_corrida(
        conn,
        run_id,
        fuentes=("promos_amazon_mx", "promos_amazon_us"),
        fuente_ajena="no es una corrida de promociones de Amazon",
        juez=_juez_amazon,
        ahora=ahora,
    )
