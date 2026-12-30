"""El libro de acciones de promocion: unico escritor de `promo_accion`.

Modulo hoja: no importa ningun modulo de plataforma. Mercado Libre
(`acciones`) y Amazon (`acciones_amazon`) deciden que se puede pedir y como se
juzga; aqui viven las transacciones de alta, sello y cierre.

- `registra` hace INSERT + COMMIT de una fila `pendiente` ANTES de tocar la red.
- `sella` guarda el acuse del HTTP.
- `cierra_por_corrida` juzga la ULTIMA accion efectiva de cada oferta y cierra
  las anteriores como `terminada_sin_observar`, una transaccion por oferta.
"""

from __future__ import annotations

import datetime as dt
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal, Protocol

import psycopg
from psycopg.types.json import Jsonb

from app.db import settings_vigentes, tx_durable
from app.promos.modelo import Plataforma, moneda_de
from app.promos.modo_config import modo_promos_escritura
from app.redaction import install_scrub_filter

logger = logging.getLogger(__name__)
install_scrub_filter(logger)

PLATAFORMAS_AMAZON: tuple[Plataforma, ...] = ("amazon_mx", "amazon_us")
MARGEN_CIERRE = dt.timedelta(minutes=2)
EDAD_HUERFANA = dt.timedelta(minutes=5)

_SQL_ACCION = """
SELECT id, platform, promo_ref, clave_oferta, externo, accion, estado, modo,
       precio_pedido, ventana_inicio, ventana_fin, sellada_en, creada_en
  FROM promo_accion WHERE id = %s
"""
_SQL_INSERTA = """
INSERT INTO promo_accion
    (platform, promo_ref, clave_oferta, externo, accion, estado, modo,
     precio_pedido, precio_pedido_currency, ventana_inicio, ventana_fin, actor)
VALUES (%s, %s, %s, %s, %s, 'pendiente', %s, %s, %s, %s, %s, %s)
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
_SQL_PENDIENTE_DE_LA_OFERTA = """
SELECT id, creada_en FROM promo_accion
 WHERE platform = %s AND promo_ref = %s AND clave_oferta = %s AND externo = %s
   AND estado = 'pendiente'
 ORDER BY id DESC LIMIT 1
"""
_SQL_CIERRA_HUERFANA = """
UPDATE promo_accion
   SET estado = 'terminada_sin_observar', sellada_en = COALESCE(sellada_en, %s)
 WHERE id = %s AND estado = 'pendiente'
"""
_SQL_SUPERA_SALIR_SIN_ACUSE = """
UPDATE promo_accion
   SET estado = 'superada'
 WHERE platform = %s AND promo_ref = %s AND clave_oferta = %s AND externo = %s
   AND accion = 'salir' AND estado = 'enviada_sin_acuse'
"""
_SQL_PENDIENTES_VIEJAS = """
SELECT id FROM promo_accion
 WHERE platform = %s AND estado = 'pendiente'
   AND (now() AT TIME ZONE 'UTC') - (creada_en AT TIME ZONE 'UTC') >= INTERVAL '5 minutes'
 ORDER BY id
"""
_SQL_EFECTIVAS = """
SELECT id, platform, promo_ref, clave_oferta, externo, accion, estado, modo,
       precio_pedido, ventana_inicio, ventana_fin, sellada_en, creada_en
  FROM promo_accion
 WHERE platform = %s AND estado IN ('aceptada', 'enviada_sin_acuse')
 ORDER BY id
"""
# La guarda de estado hace que una fila superada por otro proceso se salte en
# vez de chocar con el trigger de estados terminales.
_SQL_CIERRA_ACCION = """
UPDATE promo_accion
   SET estado = %s, sellada_en = COALESCE(sellada_en, %s)
 WHERE id = %s AND estado IN ('aceptada', 'enviada_sin_acuse')
"""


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


Veredicto = Literal["observada_activa", "observada_no_activa", "terminada_sin_observar"]


@dataclass(frozen=True, slots=True)
class Alta:
    """La fila `pendiente` que se va a insertar."""

    plataforma: Plataforma
    promo_ref: str
    clave_oferta: str
    externo: str
    accion: Literal["aceptar", "salir"]
    modo: str
    actor: str
    precio: Decimal | None = None
    ventana: tuple[dt.datetime, dt.datetime] | None = None


@dataclass(frozen=True, slots=True)
class Accion:
    """Una fila leida de `promo_accion`."""

    id: int
    plataforma: str
    promo_ref: str
    clave_oferta: str
    externo: str
    accion: str
    estado: str
    modo: str
    precio_pedido: Decimal | None
    ventana_inicio: dt.datetime | None
    ventana_fin: dt.datetime | None
    sellada_en: dt.datetime | None
    creada_en: dt.datetime


@dataclass(frozen=True, slots=True)
class Corrida:
    """La corrida de ingesta cuya foto juzga las acciones."""

    id: int
    plataforma: str
    started_at: dt.datetime


class Acuse(Protocol):
    """Respuesta saneada de la plataforma a una accion."""

    @property
    def estado(self) -> str: ...

    @property
    def motivo(self) -> str | None: ...

    @property
    def cuerpo(self) -> Mapping[str, object]: ...


# El cuarto argumento es el sello efectivo (`sellada_en` o `creada_en`).
# `None` significa sin evidencia: la oferta no se toca.
Juez = Callable[[psycopg.Connection, Corrida, Accion, dt.datetime], Veredicto | None]


def ahora_utc(ahora: dt.datetime | None) -> dt.datetime:
    momento = dt.datetime.now(dt.UTC) if ahora is None else ahora
    if momento.tzinfo is None or momento.utcoffset() is None:
        raise ValueError("ahora debe ser tz-aware (UTC)")
    return momento.astimezone(dt.UTC)


def firma_de(actor: str | None) -> str:
    """Normaliza el actor; una cadena vacia se rechaza antes de tocar la base."""
    firma = (actor or "").strip()
    if not firma:
        raise ValueError("el actor no puede estar vacio")
    return firma


def modo_actual(conn: psycopg.Connection, plataforma: str) -> str:
    """Modo efectivo de escritura de promociones (ausencia = off)."""
    return modo_promos_escritura(settings_vigentes(conn), plataforma)


def _prepara_oferta(conn: psycopg.Connection, alta: Alta, momento: dt.datetime) -> None:
    """Unica duena de las `pendiente` de la oferta antes de insertar (A4).

    1. Cualquier `pendiente` (de `aceptar` o `salir`) con menos de 5 min sigue
       en vuelo: `EsperandoConfirmacion`. Con 5 min o mas se cierra
       `terminada_sin_observar` (huerfana).
    2. Solo para `salir`, la ultima `salir` en `enviada_sin_acuse` se marca
       `superada` (sin tocar `sellada_en`) para permitir reintentar la reversa.
    """
    oferta = (alta.plataforma, alta.promo_ref, alta.clave_oferta, alta.externo)
    pendiente = conn.execute(_SQL_PENDIENTE_DE_LA_OFERTA, oferta).fetchone()
    if pendiente is not None:
        creada_en = pendiente[1]
        if not isinstance(creada_en, dt.datetime):
            raise EsperandoConfirmacion("no se pudo saber cuándo se mandó la acción anterior")
        if momento - creada_en < EDAD_HUERFANA:
            raise EsperandoConfirmacion(
                "la acción de esta oferta sigue pendiente: espera su confirmación"
            )
        try:
            conn.execute(_SQL_CIERRA_HUERFANA, (momento, int(pendiente[0])))
        except psycopg.errors.CheckViolation as exc:
            # Solo el UPDATE de la huerfana se traduce a espera; un CHECK del
            # INSERT es un error real y nunca se disfraza de 409 (A5).
            raise EsperandoConfirmacion(
                "la oferta se está confirmando: espera unos segundos y vuelve a intentar"
            ) from exc
    if alta.accion == "salir":
        conn.execute(_SQL_SUPERA_SALIR_SIN_ACUSE, oferta)


def registra(
    conn: psycopg.Connection,
    alta: Alta,
    momento: dt.datetime,
    *,
    sujeto: str,
    guarda: Callable[[], None] | None = None,
) -> int:
    """INSERT + COMMIT de una accion `pendiente`.

    `guarda` corre dentro de la transaccion, despues de cerrar la huerfana y
    antes del INSERT. `sujeto` completa el mensaje de accion duplicada.
    """
    moneda = moneda_de(alta.plataforma) if alta.precio is not None else None
    inicio, fin = alta.ventana or (None, None)
    try:
        with tx_durable(conn):
            _prepara_oferta(conn, alta, momento)
            if guarda is not None:
                guarda()
            fila = conn.execute(
                _SQL_INSERTA,
                (
                    alta.plataforma,
                    alta.promo_ref,
                    alta.clave_oferta,
                    alta.externo,
                    alta.accion,
                    alta.modo,
                    alta.precio,
                    moneda,
                    inicio,
                    fin,
                    alta.actor,
                ),
            ).fetchone()
    except psycopg.errors.UniqueViolation as exc:
        verbo = "Aplicar" if alta.accion == "aceptar" else "Salir"
        raise AccionDuplicada(
            f"ya hay un {verbo} en vuelo o efectivo para {sujeto}: recarga la pantalla"
        ) from exc
    return int(fila[0])


def _accion_de(fila: tuple) -> Accion:
    (
        pid,
        plataforma,
        promo_ref,
        clave_oferta,
        externo,
        accion,
        estado,
        modo,
        precio_pedido,
        ventana_inicio,
        ventana_fin,
        sellada_en,
        creada_en,
    ) = fila
    if precio_pedido is not None and not isinstance(precio_pedido, Decimal):
        precio_pedido = Decimal(str(precio_pedido))
    return Accion(
        id=int(pid),
        plataforma=str(plataforma),
        promo_ref=str(promo_ref),
        clave_oferta=str(clave_oferta or ""),
        externo=str(externo),
        accion=str(accion),
        estado=str(estado),
        modo=str(modo),
        precio_pedido=precio_pedido,
        ventana_inicio=ventana_inicio,
        ventana_fin=ventana_fin,
        sellada_en=sellada_en,
        creada_en=creada_en,
    )


def lee_accion(conn: psycopg.Connection, accion_id: int) -> Accion | None:
    fila = conn.execute(_SQL_ACCION, (accion_id,)).fetchone()
    return None if fila is None else _accion_de(fila)


def sella(
    conn: psycopg.Connection, accion_id: int, accion: str, acuse: Acuse, momento: dt.datetime
) -> bool:
    """Sella el acuse; False si la fila ya se cerro como huerfana (A6).

    `_SQL_SELLO` filtra `estado = 'pendiente'`. Un `rowcount` en cero significa
    que la lectura cerro la fila mientras volvia el HTTP: se avisa en el log y
    NO se marca la accion contraria como `superada`.
    """
    with tx_durable(conn):
        cursor = conn.execute(
            _SQL_SELLO,
            (acuse.estado, Jsonb(dict(acuse.cuerpo)), acuse.motivo, momento, accion_id),
        )
        if cursor.rowcount == 0:
            logger.warning(
                "promo_accion %s: el sello llego sobre una fila ya cerrada; "
                "no se marca la accion contraria. acuse=%s",
                accion_id,
                dict(acuse.cuerpo),
            )
            return False
        if acuse.estado == "aceptada":
            sellada = lee_accion(conn, accion_id)
            if sellada is not None:
                conn.execute(
                    _SQL_SUPERA_CONTRARIA,
                    (
                        sellada.plataforma,
                        sellada.promo_ref,
                        sellada.clave_oferta,
                        sellada.externo,
                        accion,
                        accion_id,
                    ),
                )
    return True


def cierra_por_corrida(
    conn: psycopg.Connection,
    run_id: int,
    *,
    fuentes: tuple[str, ...],
    fuente_ajena: str,
    juez: Juez,
    ahora: dt.datetime | None = None,
) -> dict:
    """Cierra acciones con la foto de una corrida de promociones.

    - Solo la ULTIMA accion efectiva de cada oferta se juzga; las anteriores
      cierran `terminada_sin_observar`.
    - Solo con una corrida que empezo despues del sello, con 2 minutos de
      margen: una corrida ya en vuelo pudo leer antes de la escritura.
    - Una `pendiente` de mas de 5 minutos la cierra la lectura (huerfana).
    - Cada oferta se cierra en su propia transaccion: un fallo o una carrera en
      una no revierte lo ya juzgado, y la siguiente lectura toma el resto.
    """
    momento = ahora_utc(ahora)
    fila = conn.execute(
        "SELECT started_at, platform, source FROM ingest_run WHERE id = %s AND ok",
        (run_id,),
    ).fetchone()
    if fila is None:
        return {"cerradas": 0, "motivo": "corrida inexistente o no ok"}
    started_at, platform, source = fila
    if source not in fuentes:
        return {"cerradas": 0, "motivo": fuente_ajena}
    if not isinstance(started_at, dt.datetime):
        return {"cerradas": 0, "motivo": "corrida sin started_at"}
    corrida = Corrida(id=run_id, plataforma=str(platform), started_at=started_at)

    cuenta = {
        "huerfanas": 0,
        "observada_activa": 0,
        "observada_no_activa": 0,
        "terminada_sin_observar": 0,
    }
    with tx_durable(conn):
        for (pid,) in conn.execute(_SQL_PENDIENTES_VIEJAS, (corrida.plataforma,)).fetchall():
            cuenta["huerfanas"] += conn.execute(_SQL_CIERRA_HUERFANA, (momento, int(pid))).rowcount

    por_oferta: dict[tuple[str, str, str], list[Accion]] = {}
    for cruda in conn.execute(_SQL_EFECTIVAS, (corrida.plataforma,)).fetchall():
        accion = _accion_de(cruda)
        clave = (accion.promo_ref, accion.clave_oferta, accion.externo)
        por_oferta.setdefault(clave, []).append(accion)

    for *anteriores, ultima in por_oferta.values():
        sellada = ultima.sellada_en or ultima.creada_en
        if not isinstance(sellada, dt.datetime):
            continue
        if started_at < sellada + MARGEN_CIERRE:
            continue  # la corrida empezo antes del sello (o justo despues)
        veredicto = juez(conn, corrida, ultima, sellada)
        if veredicto is None:
            continue
        with tx_durable(conn):
            for anterior in anteriores:
                cuenta["terminada_sin_observar"] += conn.execute(
                    _SQL_CIERRA_ACCION, ("terminada_sin_observar", momento, anterior.id)
                ).rowcount
            cuenta[veredicto] += conn.execute(
                _SQL_CIERRA_ACCION, (veredicto, momento, ultima.id)
            ).rowcount
    cuenta["cerradas"] = sum(cuenta.values())
    return cuenta
