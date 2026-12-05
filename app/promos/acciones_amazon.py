"""Escrituras del precio rebajado de Amazon (PROMOCIONES 01 P7).

Segunda mitad del camino unico de `app/promos/acciones.py` (Regla 1): el clic
de David crea la fila `pendiente` (`crea_aceptar_amazon` / `crea_salir_amazon`)
con INSERT + COMMIT ANTES de tocar la red; `aplicar_accion` (comun, en
`acciones.py`) manda la operacion por la puerta sellada de Listings Items y
sella el acuse; y `cerrar_acciones_amazon_por_observacion(conn, run_id)` juzga
la ULTIMA accion efectiva de cada SKU con la foto de una corrida de
promociones.

Regla 4: los precios son `Decimal`, nunca `float`; la moneda de la plataforma
sale de `moneda_de` (una sola fuente). La clave constante de la oferta de
Amazon es `promo_ref = 'discounted_price'` y `clave_oferta = ''`; las fechas
viven en `ventana_inicio` y `ventana_fin` (0110).
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from decimal import Decimal

import psycopg

from app.db import tx_durable
from app.promos.acciones import (
    _SQL_CIERRA_ACCION,
    _SQL_CIERRA_HUERFANA,
    _SQL_PENDIENTES_VIEJAS,
    MARGEN_CIERRE,
    PLATAFORMAS_AMAZON,
    AccionDesconocida,
    AccionDuplicada,
    AccionNoPermitida,
    OfertaDesconocida,
    PrecioFueraDeRango,
    _ahora_utc,
    _firma,
    _prepara_oferta,
    modo_actual,
)
from app.promos.amazon_escritura import (
    HORAS_LISTINGS,
    AceptarAbierto,
    ListingsViejo,
    ListingsVigente,
    SkuDesconocido,
    aceptar_abierto,
    valida_clic_aceptar,
    validar_precio_y_ventana,
)
from app.promos.modelo import Plataforma, moneda_de, valida_tope
from app.promos.referencia import SinReferencia, precio_de_referencia

__all__ = [
    "cerrar_acciones_amazon_por_observacion",
    "crea_aceptar_amazon",
    "crea_salir_amazon",
]

# Clave constante de la oferta de Amazon en `promo_accion` (0110).
PROMO_REF_AMAZON = "discounted_price"

_SQL_INSERTA_AMAZON = """
INSERT INTO promo_accion
    (platform, promo_ref, clave_oferta, externo, accion, estado, modo,
     precio_pedido, precio_pedido_currency, ventana_inicio, ventana_fin, actor)
VALUES (%s, 'discounted_price', '', %s, %s, 'pendiente', %s, %s, %s, %s, %s, %s)
RETURNING id
"""
_SQL_EFECTIVAS_AMAZON = """
SELECT id, externo, accion, estado, precio_pedido, ventana_inicio, ventana_fin,
       sellada_en, creada_en
  FROM promo_accion
 WHERE platform = %s AND estado IN ('aceptada', 'enviada_sin_acuse')
 ORDER BY id
"""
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
    acciones); despues, dentro de la transaccion, `_prepara_oferta` cierra una
    `pendiente` huerfana; y solo despues se comprueba un `aceptar` efectivo.
    """
    firma = _firma(actor)
    if plataforma not in PLATAFORMAS_AMAZON:
        raise AccionDesconocida(f"P7 solo escribe en Amazon; llego {plataforma!r}")
    momento = _ahora_utc(ahora)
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
    try:
        with tx_durable(conn):
            _prepara_oferta(
                conn,
                plataforma,
                PROMO_REF_AMAZON,
                "",
                externo,
                "aceptar",
                momento,
            )
            try:
                aceptar_abierto(conn, plataforma=plataforma, externo=externo)
            except AceptarAbierto as exc:
                raise AccionDuplicada(str(exc)) from None
            fila = conn.execute(
                _SQL_INSERTA_AMAZON,
                (
                    plataforma,
                    externo,
                    "aceptar",
                    "live",
                    precio,
                    moneda_de(plataforma),
                    inicio_utc,
                    fin_utc,
                    firma,
                ),
            ).fetchone()
    except psycopg.errors.UniqueViolation as exc:
        raise AccionDuplicada(
            "ya hay un Aplicar en vuelo o efectivo para este SKU: recarga la pantalla"
        ) from exc
    return int(fila[0])


def crea_salir_amazon(
    conn: psycopg.Connection,
    *,
    plataforma: Plataforma,
    externo: str,
    actor: str | None = None,
    ahora: dt.datetime | None = None,
) -> int:
    """INSERT + COMMIT de un `salir` de Amazon; funciona en off y en live.

    `_prepara_oferta` cierra cualquier `pendiente` huerfana y supera una
    `salir` previa sin acuse, igual que MeLi.
    """
    firma = _firma(actor)
    if plataforma not in PLATAFORMAS_AMAZON:
        raise AccionDesconocida(f"P7 solo escribe en Amazon; llego {plataforma!r}")
    momento = _ahora_utc(ahora)
    modo = modo_actual(conn, plataforma)
    try:
        with tx_durable(conn):
            _prepara_oferta(
                conn,
                plataforma,
                PROMO_REF_AMAZON,
                "",
                externo,
                "salir",
                momento,
            )
            fila = conn.execute(
                _SQL_INSERTA_AMAZON,
                (plataforma, externo, "salir", modo, None, None, None, None, firma),
            ).fetchone()
    except psycopg.errors.UniqueViolation as exc:
        raise AccionDuplicada(
            "ya hay un Salir en vuelo o efectivo para este SKU: recarga la pantalla"
        ) from exc
    return int(fila[0])


def _veredicto_amazon(
    accion: str,
    *,
    ventana_inicio: dt.datetime | None,
    ventana_fin: dt.datetime | None,
    precio_pedido: Decimal | None,
    observaciones: Sequence[tuple],
    started_at: dt.datetime,
) -> str:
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


def cerrar_acciones_amazon_por_observacion(
    conn: psycopg.Connection,
    run_id: int,
    *,
    ahora: dt.datetime | None = None,
) -> dict:
    """Cierra acciones de Amazon con la foto de una corrida de promociones.

    La llama `ingesta_promos` de Amazon al final. Solo la ULTIMA accion
    efectiva de cada SKU se juzga; las anteriores cierran
    `terminada_sin_observar`.

    El margen de 2 minutos se mide contra la HORA DE LECTURA DE LISTINGS de ese
    SKU, no contra el arranque de la corrida: la foto de Listings puede ser
    anterior al sello (la escribe `spapi-diario` y puede tener hasta 36 h). Si
    la lectura del SKU es anterior al sello + margen, no se juzga nada
    (`continue`): una foto previa no prueba ni la presencia ni la ausencia del
    descuento. Es el espejo de `despues_de` del cierre de MeLi.

    Una `pendiente` de mas de 5 minutos la cierra la lectura (huerfana). Todo
    el cierre va en un `tx_durable`: con `autocommit=False` el resultado se ve
    desde otra conexion.
    """
    momento = _ahora_utc(ahora)
    corrida = conn.execute(
        "SELECT started_at, platform, source FROM ingest_run WHERE id = %s AND ok",
        (run_id,),
    ).fetchone()
    if corrida is None:
        return {"cerradas": 0, "motivo": "corrida inexistente o no ok"}
    started_at, platform, source = corrida
    platform = str(platform)
    if source not in ("promos_amazon_mx", "promos_amazon_us"):
        return {"cerradas": 0, "motivo": "no es una corrida de promociones de Amazon"}
    if not isinstance(started_at, dt.datetime):
        return {"cerradas": 0, "motivo": "corrida sin started_at"}

    cuenta = {
        "huerfanas": 0,
        "observada_activa": 0,
        "observada_no_activa": 0,
        "terminada_sin_observar": 0,
    }
    with tx_durable(conn):
        pendientes = conn.execute(_SQL_PENDIENTES_VIEJAS, (platform,)).fetchall()
        for pid, _creada in pendientes:
            conn.execute(_SQL_CIERRA_HUERFANA, (momento, int(pid)))
            cuenta["huerfanas"] += 1

        efectivas = conn.execute(_SQL_EFECTIVAS_AMAZON, (platform,)).fetchall()
        por_sku: dict[str, list[tuple]] = {}
        for fila in efectivas:
            por_sku.setdefault(str(fila[1]), []).append(fila)

        for externo, filas in por_sku.items():
            ultima = filas[-1]
            sellada = ultima[7] if isinstance(ultima[7], dt.datetime) else ultima[8]
            if not isinstance(sellada, dt.datetime):
                continue
            if started_at < sellada + MARGEN_CIERRE:
                continue  # la corrida empezo antes del sello (o justo despues)
            leida = conn.execute(_SQL_LECTURA_DEL_SKU, (platform, externo, started_at)).fetchone()
            leida_en = leida[0] if leida is not None else None
            if not isinstance(leida_en, dt.datetime):
                continue  # sin lectura de Listings de ese SKU: no se juzga
            if leida_en.tzinfo is None:
                leida_en = leida_en.replace(tzinfo=dt.UTC)
            # La foto de Listings pudo leerse ANTES del sello (o excluirse de la
            # corrida por tener mas de 36 h): no prueba el resultado del PATCH.
            if leida_en < sellada + MARGEN_CIERRE:
                continue
            if leida_en < started_at - dt.timedelta(hours=HORAS_LISTINGS):
                continue
            observaciones = conn.execute(
                _SQL_OBSERVACIONES_AMAZON, (run_id, platform, externo)
            ).fetchall()
            veredicto = _veredicto_amazon(
                str(ultima[2]),
                ventana_inicio=ultima[5] if isinstance(ultima[5], dt.datetime) else None,
                ventana_fin=ultima[6] if isinstance(ultima[6], dt.datetime) else None,
                precio_pedido=ultima[4] if isinstance(ultima[4], Decimal) else None,
                observaciones=observaciones,
                started_at=started_at,
            )
            for anterior in filas[:-1]:
                conn.execute(
                    _SQL_CIERRA_ACCION,
                    ("terminada_sin_observar", momento, int(anterior[0])),
                )
                cuenta["terminada_sin_observar"] += 1
            conn.execute(_SQL_CIERRA_ACCION, (veredicto, momento, int(ultima[0])))
            cuenta[veredicto] += 1
    cuenta["cerradas"] = sum(cuenta.values())
    return cuenta
