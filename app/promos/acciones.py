"""Escrituras de promociones de Mercado Libre y Amazon, y su cierre por observacion.

PROMOCIONES 01 P6 (Mercado Libre) y P7 (precio rebajado de Amazon). Un solo
camino (Regla 1):

1. Un clic de David crea la fila `pendiente` (`crea_aceptar` / `crea_salir`
   para MeLi; `crea_aceptar_amazon` / `crea_salir_amazon` para Amazon) con
   INSERT + COMMIT ANTES de tocar la red.
2. `aplicar_accion(conn, accion_id)` manda la operacion por la puerta sellada
   (`app/meli/promo_write_client.py` o `app/promos/amazon_escritura.py`) y
   sella el acuse. Si el proceso muere entre 1 y 2, la fila queda `pendiente`
   y la lectura la cierra como huerfana a los 5 minutos.
3. `cerrar_acciones_por_observacion(conn, run_id)` (MeLi) y
   `cerrar_acciones_amazon_por_observacion(conn, run_id)` (Amazon) juzgan la
   ULTIMA accion efectiva de cada oferta y cierran las anteriores como
   `terminada_sin_observar`.

Permisos (seccion 8 del diseno): "Aplicar" solo con el modo `live`; "Salir"
funciona en `off` y en `live` (Regla 7). Para Amazon, "Salir" es el `merge`
con `discounted_price: null` y pasa por el permiso de reversa de
`SpapiWriteClient`. El modo vive en `config_version.settings` bajo
`promos_escritura` y su unico escritor es `config_write.guarda_config`.

Regla 4: los precios son `Decimal`, nunca `float`; la moneda de la plataforma
sale de `moneda_de` (una sola fuente). La clave constante de la oferta de
Amazon es `promo_ref = 'discounted_price'` y `clave_oferta = ''`; las fechas
viven en `ventana_inicio` y `ventana_fin` (0110).
"""

from __future__ import annotations

import datetime as dt
import logging
from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from app.config_write import (
    guarda_config,
    lock_config_version,
    modo_promos_escritura,
)
from app.db import tx_durable
from app.meli.promo_write_client import AcusePromo, MeliPromoWriteClient
from app.promos.amazon_escritura import (
    HORAS_LISTINGS,
    AceptarAbierto,
    AcuseAmazon,
    ListingsViejo,
    ListingsVigente,
    SkuDesconocido,
    construir_cuerpo_merge,
    construir_escritor_promos,
    ejecutar_merge,
    valida_clic_aceptar,
    validar_precio_y_ventana,
)
from app.promos.modelo import Plataforma, moneda_de, tipo_de
from app.redaction import install_scrub_filter

logger = logging.getLogger(__name__)
install_scrub_filter(logger)

__all__ = [
    "AccionDesconocida",
    "AccionDuplicada",
    "AccionNoPermitida",
    "AccionYaSellada",
    "EsperandoConfirmacion",
    "OfertaDesconocida",
    "PrecioFueraDeRango",
    "aplicar_accion",
    "cambia_modo_promos",
    "cerrar_acciones_amazon_por_observacion",
    "cerrar_acciones_por_observacion",
    "crea_aceptar",
    "crea_aceptar_amazon",
    "crea_salir",
    "crea_salir_amazon",
]

PLATAFORMAS_ESCRITURA: tuple[Plataforma, ...] = ("meli", "amazon_mx", "amazon_us")
PLATAFORMAS_AMAZON: tuple[Plataforma, ...] = ("amazon_mx", "amazon_us")
PROMO_REF_AMAZON = "discounted_price"
MARGEN_CIERRE = dt.timedelta(minutes=2)
EDAD_HUERFANA = dt.timedelta(minutes=5)

_SQL_SETTINGS = "SELECT id, settings FROM config_version ORDER BY id DESC LIMIT 1"
_SQL_ACCION = """
SELECT id, platform, promo_ref, clave_oferta, externo, accion, estado, modo,
       precio_pedido, acuse, motivo, sellada_en, creada_en,
       ventana_inicio, ventana_fin
  FROM promo_accion WHERE id = %s
"""
_SQL_OBSERVACION = """
SELECT tipo, estado, precio_min, precio_max, precio_promo
  FROM promo_observacion
 WHERE platform = %s AND promo_ref = %s AND clave_oferta = %s AND externo = %s
 ORDER BY observed_at DESC, id DESC LIMIT 1
"""
_SQL_INSERTA = """
INSERT INTO promo_accion
    (platform, promo_ref, clave_oferta, externo, accion, estado, modo,
     precio_pedido, precio_pedido_currency)
VALUES (%s, %s, %s, %s, %s, 'pendiente', %s, %s, %s)
RETURNING id
"""
_SQL_SELLO = """
UPDATE promo_accion
   SET estado = %s, acuse = %s, motivo = %s, sellada_en = %s
 WHERE id = %s AND estado = 'pendiente'
"""
_SQL_SUPERA_CONTRARIA = """
UPDATE promo_accion
   SET estado = 'superada'
 WHERE platform = %s AND promo_ref = %s AND clave_oferta = %s AND externo = %s
   AND accion <> %s AND estado IN ('aceptada', 'enviada_sin_acuse') AND id <> %s
"""
_SQL_HUERFANA_ACEPTAR = """
SELECT id, creada_en FROM promo_accion
 WHERE platform = %s AND promo_ref = %s AND clave_oferta = %s AND externo = %s
   AND accion = 'aceptar' AND estado = 'pendiente'
 ORDER BY id DESC LIMIT 1
"""
_SQL_CIERRA_HUERFANA = """
UPDATE promo_accion
   SET estado = 'terminada_sin_observar', sellada_en = COALESCE(sellada_en, %s)
 WHERE id = %s
"""
_SQL_PENDIENTES_VIEJAS = """
SELECT id, creada_en FROM promo_accion
 WHERE platform = %s AND estado = 'pendiente'
   AND (now() AT TIME ZONE 'UTC') - (creada_en AT TIME ZONE 'UTC') >= INTERVAL '5 minutes'
 ORDER BY id
"""
_SQL_EFECTIVAS = """
SELECT id, promo_ref, clave_oferta, externo, accion, estado, precio_pedido,
       sellada_en, creada_en
  FROM promo_accion
 WHERE platform = %s AND estado IN ('aceptada', 'enviada_sin_acuse')
 ORDER BY id
"""
_SQL_OBSERVACIONES_DE_LA_CORRIDA = """
SELECT estado, precio_promo, fin
  FROM promo_observacion
 WHERE ingest_run_id = %s AND platform = %s
   AND promo_ref = %s AND clave_oferta = %s AND externo = %s
"""
_SQL_CIERRA_ACCION = """
UPDATE promo_accion
   SET estado = %s, sellada_en = COALESCE(sellada_en, %s)
 WHERE id = %s
"""

# --- Amazon (PROMOCIONES 01 P7) ---------------------------------------------

_SQL_INSERTA_AMAZON = """
INSERT INTO promo_accion
    (platform, promo_ref, clave_oferta, externo, accion, estado, modo,
     precio_pedido, precio_pedido_currency, ventana_inicio, ventana_fin)
VALUES (%s, 'discounted_price', '', %s, %s, 'pendiente', %s, %s, %s, %s, %s)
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

_PREFERENCIA_OBSERVACION: Mapping[str, int] = {
    "activa": 5,
    "pendiente": 4,
    "candidata": 3,
    "terminada": 2,
    "rechazada": 1,
}


class AccionNoPermitida(Exception):
    """El modo vigente no permite la accion (Aplicar en off)."""


class AccionDesconocida(Exception):
    """La accion o la plataforma no existen en el vocabulario."""


class AccionYaSellada(Exception):
    """La fila ya no esta pendiente: no se repite el HTTP."""


class AccionDuplicada(Exception):
    """Ya hay una accion efectiva igual o una llamada en vuelo."""


class OfertaDesconocida(Exception):
    """No hay observacion de la oferta: no se inventa el tipo de promocion."""


class PrecioFueraDeRango(Exception):
    """El precio pedido no cae dentro del rango de la invitacion."""


class EsperandoConfirmacion(Exception):
    """Un Aplicar de esta oferta sigue en vuelo (pendiente de menos de 5 min)."""


def _ahora_utc(ahora: dt.datetime | None) -> dt.datetime:
    momento = dt.datetime.now(dt.UTC) if ahora is None else ahora
    if momento.tzinfo is None or momento.utcoffset() is None:
        raise ValueError("ahora debe ser tz-aware (UTC)")
    return momento.astimezone(dt.UTC)


def _settings(conn: psycopg.Connection) -> Mapping:
    fila = conn.execute(_SQL_SETTINGS).fetchone()
    return fila[1] if fila is not None and isinstance(fila[1], Mapping) else {}


def modo_actual(conn: psycopg.Connection, plataforma: str) -> str:
    """Modo efectivo de escritura de promociones (ausencia = off)."""
    return modo_promos_escritura(_settings(conn), plataforma)


def _observacion(
    conn: psycopg.Connection, plataforma: str, promo_ref: str, clave_oferta: str, externo: str
):
    return conn.execute(_SQL_OBSERVACION, (plataforma, promo_ref, clave_oferta, externo)).fetchone()


def _tipo_de_la_oferta(
    conn: psycopg.Connection, plataforma: str, promo_ref: str, clave_oferta: str, externo: str
) -> tuple[str, Decimal | None, Decimal | None, str | None]:
    fila = _observacion(conn, plataforma, promo_ref, clave_oferta, externo)
    if fila is None:
        raise OfertaDesconocida(
            f"no hay observacion de la oferta {plataforma}/"
            f"{promo_ref}/{clave_oferta!r}/{externo}: no se inventa su tipo"
        )
    tipo_codigo, estado, minimo, maximo, _precio_promo = fila
    tipo = tipo_de(plataforma, tipo_codigo)  # type: ignore[arg-type]
    if tipo.paga_por_defecto == "desconocido":
        raise OfertaDesconocida(f"tipo de promocion sin regla en el registro: {tipo_codigo!r}")
    return tipo.codigo, minimo, maximo, estado


def crea_aceptar(
    conn: psycopg.Connection,
    *,
    plataforma: Plataforma,
    promo_ref: str,
    clave_oferta: str,
    externo: str,
    precio: Decimal,
) -> int:
    """INSERT + COMMIT de un `aceptar` pendiente; exige modo live y rango."""
    if plataforma != "meli":
        raise AccionDesconocida(f"P6 solo escribe en meli; llego {plataforma!r}")
    if not isinstance(precio, Decimal) or not precio.is_finite() or precio <= 0:
        raise PrecioFueraDeRango(f"precio invalido: {precio!r}")
    if modo_actual(conn, plataforma) != "live":
        raise AccionNoPermitida(
            "modo apagado: Aplicar solo se abre con promos_escritura.meli = live"
        )
    _tipo, minimo, maximo, estado = _tipo_de_la_oferta(
        conn, plataforma, promo_ref, clave_oferta, externo
    )
    if estado != "candidata":
        raise AccionNoPermitida(
            f"la oferta ya no es una invitacion abierta (estado observado: {estado!r})"
        )
    if minimo is None or maximo is None:
        raise PrecioFueraDeRango("la invitacion no trae rango de precio para elegir")
    if not (minimo <= precio <= maximo):
        raise PrecioFueraDeRango(
            f"el precio {precio} cae fuera del rango [{minimo}, {maximo}] de la invitacion"
        )
    try:
        with tx_durable(conn):
            fila = conn.execute(
                _SQL_INSERTA,
                (
                    plataforma,
                    promo_ref,
                    clave_oferta,
                    externo,
                    "aceptar",
                    "live",
                    precio,
                    moneda_de(plataforma),
                ),
            ).fetchone()
    except psycopg.errors.UniqueViolation as exc:
        raise AccionDuplicada(
            "ya hay un Aplicar en vuelo o efectivo para esta oferta: recarga la pantalla"
        ) from exc
    return int(fila[0])


def crea_salir(
    conn: psycopg.Connection,
    *,
    plataforma: Plataforma,
    promo_ref: str,
    clave_oferta: str,
    externo: str,
    tipo: str | None = None,
    ahora: dt.datetime | None = None,
) -> int:
    """INSERT + COMMIT de un `salir` pendiente; funciona en off y en live.

    Antes de insertar cierra un `aceptar` pendiente huerfano (mas de 5 min).
    Si ese pendiente es mas joven, la llamada sigue en vuelo y Salir responde
    "esperando confirmacion" en vez de encolar un DELETE contradictorio.
    """
    if plataforma != "meli":
        raise AccionDesconocida(f"P6 solo escribe en meli; llego {plataforma!r}")
    momento = _ahora_utc(ahora)
    modo = modo_actual(conn, plataforma)
    if tipo is None:
        tipo_codigo, _minimo, _maximo, _estado = _tipo_de_la_oferta(
            conn, plataforma, promo_ref, clave_oferta, externo
        )
    else:
        tipo_obj = tipo_de(plataforma, tipo)
        if tipo_obj.paga_por_defecto == "desconocido":
            raise OfertaDesconocida(f"tipo de promocion sin regla: {tipo!r}")
        tipo_codigo = tipo_obj.codigo
    if not isinstance(tipo_codigo, str) or not tipo_codigo.strip():
        raise OfertaDesconocida(f"tipo de promocion invalido para {promo_ref!r}")
    try:
        with tx_durable(conn):
            huerfana = conn.execute(
                _SQL_HUERFANA_ACEPTAR,
                (plataforma, promo_ref, clave_oferta, externo),
            ).fetchone()
            if huerfana is not None:
                creada_en = huerfana[1]
                if not isinstance(creada_en, dt.datetime):
                    raise EsperandoConfirmacion("no se pudo datar el Aplicar en vuelo")
                if momento - creada_en < EDAD_HUERFANA:
                    raise EsperandoConfirmacion(
                        "el Aplicar de esta oferta sigue en vuelo: espera su confirmacion"
                    )
                conn.execute(_SQL_CIERRA_HUERFANA, (momento, int(huerfana[0])))
            fila = conn.execute(
                _SQL_INSERTA,
                (plataforma, promo_ref, clave_oferta, externo, "salir", modo, None, None),
            ).fetchone()
    except psycopg.errors.UniqueViolation as exc:
        raise AccionDuplicada(
            "ya hay un Salir en vuelo o efectivo para esta oferta: recarga la pantalla"
        ) from exc
    return int(fila[0])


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
    ahora: dt.datetime | None = None,
) -> int:
    """INSERT + COMMIT de un `aceptar` de precio rebajado; exige modo live.

    Antes de insertar rechaza las tres causas del diseno: Listings con un
    descuento `vigente_o_futuro`, un `aceptar` abierto del mismo SKU, o una
    lectura de Listings de mas de 36 h.
    """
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
    except (AceptarAbierto, SkuDesconocido, ListingsVigente, ListingsViejo) as exc:
        raise _traduce_rechazo(exc) from None
    try:
        with tx_durable(conn):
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
    ahora: dt.datetime | None = None,
) -> int:
    """INSERT + COMMIT de un `salir` de Amazon; funciona en off y en live.

    Cierra antes un `aceptar` pendiente huerfano (mas de 5 min) y responde
    "esperando confirmacion" si el Aplicar sigue en vuelo, igual que MeLi.
    """
    if plataforma not in PLATAFORMAS_AMAZON:
        raise AccionDesconocida(f"P7 solo escribe en Amazon; llego {plataforma!r}")
    momento = _ahora_utc(ahora)
    modo = modo_actual(conn, plataforma)
    try:
        with tx_durable(conn):
            huerfana = conn.execute(
                _SQL_HUERFANA_ACEPTAR,
                (plataforma, PROMO_REF_AMAZON, "", externo),
            ).fetchone()
            if huerfana is not None:
                creada_en = huerfana[1]
                if not isinstance(creada_en, dt.datetime):
                    raise EsperandoConfirmacion("no se pudo datar el Aplicar en vuelo")
                if momento - creada_en < EDAD_HUERFANA:
                    raise EsperandoConfirmacion(
                        "el Aplicar de este SKU sigue en vuelo: espera su confirmacion"
                    )
                conn.execute(_SQL_CIERRA_HUERFANA, (momento, int(huerfana[0])))
            fila = conn.execute(
                _SQL_INSERTA_AMAZON,
                (plataforma, externo, "salir", modo, None, None, None, None),
            ).fetchone()
    except psycopg.errors.UniqueViolation as exc:
        raise AccionDuplicada(
            "ya hay un Salir en vuelo o efectivo para este SKU: recarga la pantalla"
        ) from exc
    return int(fila[0])


def _cliente_por_defecto() -> MeliPromoWriteClient:
    from app.meli.client import MeliCredentials

    return MeliPromoWriteClient(creds=MeliCredentials.from_secrets_dir())


def aplicar_accion(
    conn: psycopg.Connection,
    accion_id: int,
    *,
    cliente: Any | None = None,
    ahora: dt.datetime | None = None,
) -> dict:
    """Escritura por la puerta sellada + sello del acuse (protocolo P6/P7).

    La fila ya debe estar `pendiente` y confirmada (el INSERT + COMMIT lo hizo
    `crea_*`). Un fallo aquí deja la fila pendiente: la lectura la cierra como
    huerfana a los 5 minutos.
    """
    momento = _ahora_utc(ahora)
    fila = conn.execute(_SQL_ACCION, (accion_id,)).fetchone()
    if fila is None:
        raise AccionDesconocida(f"accion {accion_id} no existe")
    (
        _id,
        platform,
        promo_ref,
        clave_oferta,
        externo,
        accion,
        estado,
        modo,
        precio_pedido,
        _acuse,
        _motivo,
        _sellada_en,
        _creada_en,
        ventana_inicio,
        ventana_fin,
    ) = fila
    if estado != "pendiente":
        raise AccionYaSellada(f"la accion {accion_id} ya esta {estado!r}: no se repite")
    if precio_pedido is not None and not isinstance(precio_pedido, Decimal):
        precio_pedido = Decimal(str(precio_pedido))
    plataforma = str(platform)
    acuse: AcusePromo | AcuseAmazon
    if plataforma == "meli":
        tipo_codigo, _minimo, _maximo, _estado_obs = _tipo_de_la_oferta(
            conn, plataforma, str(promo_ref), str(clave_oferta or ""), str(externo)
        )
        puerta = cliente if cliente is not None else _cliente_por_defecto()
        if accion == "aceptar":
            if precio_pedido is None:
                raise PrecioFueraDeRango("aceptar sin precio pedido")
            acuse = puerta.aceptar(
                str(externo), str(promo_ref), tipo_codigo, precio_pedido, str(modo)
            )
        elif accion == "salir":
            acuse = puerta.salir(str(externo), str(promo_ref), tipo_codigo, str(modo))
        else:  # pragma: no cover - el CHECK de la tabla ya lo impide
            raise AccionDesconocida(f"accion invalida: {accion!r}")
    elif plataforma in PLATAFORMAS_AMAZON:
        moneda = moneda_de(plataforma)  # type: ignore[arg-type]
        if accion == "aceptar":
            if str(modo) != "live":
                raise AccionNoPermitida(
                    f"modo apagado: Aplicar solo se abre con promos_escritura.{plataforma} = live"
                )
            if precio_pedido is None or ventana_inicio is None or ventana_fin is None:
                raise PrecioFueraDeRango("aceptar de Amazon sin precio o ventana")
            cuerpo = construir_cuerpo_merge(
                platform=plataforma,
                moneda=moneda,
                inicio=ventana_inicio,
                fin=ventana_fin,
                precio=precio_pedido,
            )
        elif accion == "salir":
            cuerpo = construir_cuerpo_merge(platform=plataforma, moneda=moneda, quitar=True)
        else:  # pragma: no cover - el CHECK de la tabla ya lo impide
            raise AccionDesconocida(f"accion invalida: {accion!r}")
        puerta = (
            cliente if cliente is not None else construir_escritor_promos(plataforma, str(modo))
        )
        acuse = ejecutar_merge(puerta, str(externo), cuerpo)
    else:  # pragma: no cover - el vocabulario de `platform` ya lo impide
        raise AccionDesconocida(f"plataforma sin escritura: {platform!r}")
    _sella(conn, accion_id, accion, acuse, momento)
    return {
        "accion_id": int(accion_id),
        "accion": accion,
        "estado": acuse.estado,
        "codigo": acuse.codigo,
        "motivo": acuse.motivo,
    }


def _sella(
    conn: psycopg.Connection,
    accion_id: int,
    accion: str,
    acuse: AcusePromo | AcuseAmazon,
    momento: dt.datetime,
) -> None:
    with tx_durable(conn):
        conn.execute(
            _SQL_SELLO,
            (
                acuse.estado,
                Jsonb(dict(acuse.cuerpo)),
                acuse.motivo,
                momento,
                accion_id,
            ),
        )
        if acuse.estado == "aceptada":
            fila = conn.execute(_SQL_ACCION, (accion_id,)).fetchone()
            if fila is not None:
                conn.execute(
                    _SQL_SUPERA_CONTRARIA,
                    (fila[1], fila[2], fila[3], fila[4], accion, accion_id),
                )


def cambia_modo_promos(
    conn: psycopg.Connection,
    *,
    plataforma: Plataforma,
    modo: str,
    actor: str,
    ahora: dt.datetime | None = None,
) -> dict:
    """Unico escritor de `promos_escritura.<plataforma>` (via guarda_config)."""
    if plataforma not in PLATAFORMAS_ESCRITURA:
        raise AccionDesconocida(f"plataforma fuera del universo: {plataforma!r}")
    if modo not in ("off", "live"):
        raise ValueError(f"modo debe ser off o live, llego {modo!r}")
    firma = (actor or "").strip()
    if not firma:
        raise ValueError("el cambio de modo exige un actor no vacio")
    momento = _ahora_utc(ahora)
    with tx_durable(conn):
        lock_config_version(conn)
        fila = conn.execute(_SQL_SETTINGS).fetchone()
        if fila is None:
            raise ValueError("no hay config_version vigente: no se puede fijar el modo")
        base, settings = int(fila[0]), fila[1]
        crudo = settings if isinstance(settings, Mapping) else {}
        actual = modo_promos_escritura(crudo, plataforma)
        if actual == modo:
            return {
                "plataforma": plataforma,
                "modo": modo,
                "cambio": False,
                "config_version_id": base,
            }
        guardado = guarda_config(
            conn,
            platform=plataforma,
            base_config_version_id=base,
            ahora=momento,
            actor=firma,
            confirma=False,
            promos_escritura={plataforma: modo},
        )
    return {
        "plataforma": plataforma,
        "modo": modo,
        "cambio": True,
        "config_version_id": guardado["config_version_id"],
        "label": guardado["label"],
    }


def _veredicto(
    accion: str, estado: str, precio_promo: Any, precio_pedido: Decimal | None
) -> str | None:
    """Estado de cierre de la ultima accion efectiva; None si no se puede juzgar."""
    if accion == "aceptar":
        if estado in ("pendiente", "activa"):
            if precio_pedido is not None and precio_promo is not None:
                observado = Decimal(str(precio_promo))
                if observado != precio_pedido:
                    return "observada_no_activa"
            return "observada_activa"
        return "observada_no_activa"
    # salir: candidata/terminada/rechazada = ya no corre (salida lograda)
    if estado in ("pendiente", "activa"):
        return "observada_activa"
    return "observada_no_activa"


def _observacion_viva(filas: Sequence[tuple]) -> tuple[str, Any, Any] | None:
    """La observacion mas viva (activa > pendiente > candidata > terminada)."""
    if not filas:
        return None
    return max(filas, key=lambda fila: _PREFERENCIA_OBSERVACION.get(fila[0], 0))


def cerrar_acciones_por_observacion(
    conn: psycopg.Connection,
    run_id: int,
    *,
    ahora: dt.datetime | None = None,
) -> dict:
    """Cierra acciones con la foto de una corrida de promociones.

    Reglas (plan P6 y seccion 8 del diseno):
    - Solo la ULTIMA accion efectiva de cada oferta se juzga; las anteriores
      cierran `terminada_sin_observar`.
    - Solo con una corrida que empezo despues del sello, con 2 minutos de
      margen (espejo de `despues_de`): una corrida ya en vuelo pudo leer antes
      de la escritura y no prueba nada.
    - "No vista" no es "no activa": si la publicacion se salto en esa corrida
      (sin filas en `promo_observacion`), no se cierra nada.
    - `pending` de MeLi cuenta como `observada_activa`; un relampago cuyo `fin`
      ya paso antes de la lectura cierra `terminada_sin_observar`.
    - Una `pendiente` de mas de 5 minutos la cierra la lectura (huerfana).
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
    if source not in ("promos_meli", "promos_amazon_mx", "promos_amazon_us"):
        return {"cerradas": 0, "motivo": "no es una corrida de promociones"}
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

    efectivas = conn.execute(_SQL_EFECTIVAS, (platform,)).fetchall()
    por_oferta: dict[tuple[str, str, str], list[tuple]] = {}
    for fila in efectivas:
        por_oferta.setdefault((str(fila[1]), str(fila[2] or ""), str(fila[3])), []).append(fila)

    for (promo_ref, clave_oferta, externo), filas in por_oferta.items():
        ultima = filas[-1]
        sellada = ultima[7] if isinstance(ultima[7], dt.datetime) else ultima[8]
        if not isinstance(sellada, dt.datetime):
            continue
        if started_at < sellada + MARGEN_CIERRE:
            continue  # la corrida empezo antes del sello (o justo despues)
        observaciones = conn.execute(
            _SQL_OBSERVACIONES_DE_LA_CORRIDA,
            (run_id, platform, promo_ref, clave_oferta, externo),
        ).fetchall()
        if not observaciones:
            continue  # publicacion no vista en esta corrida: no cierra nada
        short_ended = any(
            isinstance(fila[2], dt.datetime) and fila[2] <= started_at for fila in observaciones
        )
        elegida = _observacion_viva(observaciones)
        veredicto: str | None
        if short_ended:
            veredicto = "terminada_sin_observar"
        else:
            assert elegida is not None
            veredicto = _veredicto(str(ultima[4]), str(elegida[0]), elegida[1], ultima[6])
        if veredicto is None:  # pragma: no cover - hoy todos los caminos deciden
            continue
        with tx_durable(conn):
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
