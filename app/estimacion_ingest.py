"""Ingesta MARGEN ESTIMADO 01 A.3 — ofertas frescas + cotizacion Product Fees.

Fuente: snapshot SQLite READ-ONLY del bridge (`amazon_listing_prices`).
Destino: `estimacion_oferta_observation` + `estimacion_fee_observation`.
Reutiliza resolucion A.2 (`app.estimacion_insumos`) y cotizacion A.3
(`app.estimacion_fees`). Las llamadas HTTP ocurren SIN transaccion abierta.

Universo: listings Amazon con oferta fresca del registro. Cada item falla aislado;
la corrida sella `ingest_run` con filas/errores contados. ARREGLOS 03 D-J: una
plataforma con publicaciones que llegaron a cotizarse y ninguna cotizada sella
`ok = false` y `main` sale 1 (cron-avisa avisa ese mismo dia).
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import NamedTuple, Protocol

import psycopg

from app.db import connect
from app.estimacion_fees import (
    ProductFeesClient,
    ResultadoCotizacion,
    construir_fee_outcome_canonical,
    construir_fee_source_event_id,
    cotizar_oferta,
    persistir_fee_observation,
)
from app.estimacion_insumos import (
    FRESHNESS_LIMIT,
    FilaOfertaBridge,
    InsumosError,
    OfertaResuelta,
    ResultadoResolucionOferta,
    construir_huella_snapshot_listing,
    leer_ofertas_bridge,
    mapear_plataforma,
    parse_fetched_at_utc,
    persistir_oferta_observation,
    resolver_oferta_para_listing,
)
from app.estimacion_repository import (
    persistir_escenario,
    sembrar_escenario_desde_refs,
    sembrar_escenario_negativo_transicion,
)
from app.estimacion_universo import plataformas_con_cotizador
from app.ingest_run import abrir_run, sellar_run
from app.meli.client import ClienteMeli, MeliCredentials, ReputacionError
from app.meli.estimacion import (
    CotizadorMeli,
    construir_fee_canonical_input_meli,
    construir_fee_outcome_canonical_meli,
    construir_fee_source_event_id_meli,
    construir_huella_meli,
    resolver_oferta_meli,
)
from app.redaction import install_scrub_filter, scrub

logger = logging.getLogger(__name__)
install_scrub_filter(logger)

SOURCE = "bridge_estimacion_fees"

# Vocabulario cerrado para skip_reason (evita cardinalidad alta / datos externos).
SKIP_OFERTA_EXCEPCION = "oferta_excepcion"
SKIP_OFERTA_PERSISTENCIA = "oferta_persistencia"
SKIP_FEE_EXCEPCION = "fee_excepcion"
SKIP_FEE_PERSISTENCIA = "fee_persistencia"
SKIP_ESCENARIO_EXCEPCION = "escenario_excepcion"
SKIP_ESCENARIO_PERSISTENCIA = "escenario_persistencia"
SKIP_MELI_SIN_CLIENTE = "meli_sin_cliente"
SKIP_MELI_ESPERA_AGOTADA = "meli_espera_agotada"
# Plazo de reloj de una corrida: peticiones, timeouts y esperas.
PLAZO_MELI_S = 1800

# Algo que se calculo o se leyo no se pudo procesar o guardar: la corrida no es
# sana. Los demas skips (sin oferta, universo no soportado) son normales.
_SKIPS_FALLA = (
    SKIP_OFERTA_EXCEPCION,
    SKIP_OFERTA_PERSISTENCIA,
    SKIP_FEE_EXCEPCION,
    SKIP_FEE_PERSISTENCIA,
    SKIP_ESCENARIO_EXCEPCION,
    SKIP_ESCENARIO_PERSISTENCIA,
)


@dataclass(frozen=True)
class ResultadoIngestaEstimacion:
    run_id: int
    ok: bool
    rows_written: int
    rows_skipped: int
    skip_reason: str | None
    ofertas_nuevas: int
    ofertas_reutilizadas: int
    fees_nuevos: int
    fees_reutilizados: int
    fees_error: int
    escenarios_nuevos: int
    escenarios_reutilizados: int
    sin_oferta_fresca: tuple[tuple[str, datetime | None], ...] = ()
    sin_cotizar: tuple[tuple[str, int], ...] = ()
    meli_espera_agotada: bool = False
    fallas: int = 0
    sin_escenarios: bool = False


class Publicacion(NamedTuple):
    """Fila de `listing`, en el orden en que se lee."""

    listing_id: int
    platform: str
    external_id: str
    seller_sku: str | None


@dataclass(frozen=True)
class ResultadoPublicacion:
    """Lo que dejo una publicacion; en los `*_reutiliza*`, None es "no se guardo"."""

    platform: str
    skips: tuple[str, ...] = ()
    intentada: bool = False  # llego a cotizarse, o su carril se omitio
    oferta_reutilizada: bool | None = None
    fee_reutilizado: bool | None = None
    fee_con_error: bool = False
    escenario_reutilizado: bool | None = None
    espera_agotada: bool = False


@dataclass
class _Tally:
    """Conteo de la corrida: nuevo suma fila escrita, reutilizado no."""

    ofertas_nuevas: int = 0
    ofertas_reutilizadas: int = 0
    fees_nuevos: int = 0
    fees_reutilizados: int = 0
    fees_error: int = 0
    escenarios_nuevos: int = 0
    escenarios_reutilizados: int = 0
    rows_written: int = 0
    # ARREGLOS 03 D-J (seccion «OK»): por plataforma, publicaciones que
    # llegaron a cotizarse (oferta resuelta y persistida) y cotizaciones
    # persistidas con estado distinto de "error".
    intentadas: Counter[str] = field(default_factory=Counter)
    cotizadas: Counter[str] = field(default_factory=Counter)
    skips: Counter[str] = field(default_factory=Counter)
    espera_agotada: bool = False

    def sumar(self, res: ResultadoPublicacion) -> None:
        self.skips.update(res.skips)
        self.espera_agotada = self.espera_agotada or res.espera_agotada
        if res.intentada:
            self.intentadas[res.platform] += 1
        if res.oferta_reutilizada is not None:
            self.oferta(res.oferta_reutilizada)
        if res.fee_reutilizado is not None:
            self.fee(res.fee_reutilizado)
            if res.fee_con_error:
                self.fees_error += 1
            else:
                self.cotizadas[res.platform] += 1
        if res.escenario_reutilizado is not None:
            self.escenario(res.escenario_reutilizado)

    def oferta(self, reutilizada: bool) -> None:
        if reutilizada:
            self.ofertas_reutilizadas += 1
        else:
            self.ofertas_nuevas += 1
            self.rows_written += 1

    def fee(self, reutilizada: bool) -> None:
        if reutilizada:
            self.fees_reutilizados += 1
        else:
            self.fees_nuevos += 1
            self.rows_written += 1

    def escenario(self, reutilizado: bool) -> None:
        if reutilizado:
            self.escenarios_reutilizados += 1
        else:
            self.escenarios_nuevos += 1
            self.rows_written += 1


def _formato_skip_reason(skips: Counter[str]) -> str | None:
    if not skips:
        return None
    partes = [f"{n}x {motivo}" for motivo, n in sorted(skips.items())]
    return "; ".join(partes)


def plataformas_sin_oferta_fresca(
    filas_bridge: tuple[FilaOfertaBridge, ...],
    plataformas: set[str],
    ahora: datetime,
) -> tuple[tuple[str, datetime | None], ...]:
    """CLARIDAD 01 F: plataformas cuya oferta mas nueva del snapshot ya no es fresca
    (o que no traen ninguna), con esa fecha. Todas sus publicaciones saldrian
    `oferta_desactualizada` y el motor de precios no evaluaria ninguna."""
    mas_nueva: dict[str, datetime] = {}
    for fila in filas_bridge:
        plataforma = mapear_plataforma(fila.marketplace_id)
        fetched = parse_fetched_at_utc(fila.fetched_at)
        if plataforma in plataformas and fetched is not None:
            mas_nueva[plataforma] = max(fetched, mas_nueva.get(plataforma, fetched))
    return tuple(
        (plataforma, mas_nueva.get(plataforma))
        for plataforma in sorted(plataformas)
        if plataforma not in mas_nueva or ahora - mas_nueva[plataforma] > FRESHNESS_LIMIT
    )


def plataformas_sin_cotizar(
    intentadas: Counter[str], cotizadas: Counter[str]
) -> tuple[tuple[str, int], ...]:
    """ARREGLOS 03 D-J (seccion «OK»): plataformas con publicaciones que
    llegaron a cotizarse y ninguna cotizacion lograda, con cuantas se
    intentaron. Cero cotizadas no es una corrida sana: el motor de precios
    dejaria de evaluar toda la plataforma sin ningun aviso."""
    return tuple(sorted((p, n) for p, n in intentadas.items() if n and not cotizadas[p]))


def _log_excepcion_item(motivo: str, exc: BaseException) -> None:
    logger.warning("estimacion ingest item skip=%s detalle=%s", motivo, scrub(str(exc)))


def _persistir_oferta_item(
    conn: psycopg.Connection,
    *,
    oferta,
    ahora: datetime,
    run_id: int,
) -> tuple[int, bool] | None:
    """Persiste oferta; retorna (id, reutilizada) o None si falla."""
    try:
        with conn.transaction():
            persistido = persistir_oferta_observation(
                conn, oferta, observed_at=ahora, ingest_run_id=run_id
            )
        return persistido.id, persistido.reutilizada
    except Exception as exc:
        _log_excepcion_item(SKIP_OFERTA_PERSISTENCIA, exc)
        return None


def _persistir_fee_item(
    conn: psycopg.Connection,
    *,
    oferta,
    cotizacion,
    oferta_id: int,
    fee_observed_at: datetime,
    run_id: int,
) -> tuple[int, bool] | None:
    """Persiste fee; retorna (id, reutilizada) o None si falla."""
    try:
        canon_outcome, evento = _TIPO_CARRIL[oferta.platform].evento_fee(
            oferta, cotizacion, fee_observed_at
        )
        with conn.transaction():
            fee_row = persistir_fee_observation(
                conn,
                oferta_observation_id=oferta_id,
                oferta=oferta,
                resultado=cotizacion,
                observed_at=fee_observed_at,
                source_event_id=evento,
                canonical_input=canon_outcome,
                ingest_run_id=run_id,
            )
        return fee_row.id, fee_row.reutilizada
    except Exception as exc:
        _log_excepcion_item(SKIP_FEE_PERSISTENCIA, exc)
        return None


def _persistir_escenario_item(
    conn: psycopg.Connection,
    *,
    listing_id: int,
    oferta_id: int,
    fee_id: int,
    fee_observed_at: datetime,
) -> tuple[bool, bool] | None:
    """Sembra y persiste escenario; retorna (nuevo, reutilizado) o None si falla."""
    escenario_observed_at = fee_observed_at + timedelta(microseconds=1)
    valoracion = fee_observed_at.astimezone(UTC).date()
    try:
        with conn.transaction():
            esc = sembrar_escenario_desde_refs(
                conn,
                listing_id=listing_id,
                oferta_observation_id=oferta_id,
                fee_observation_id=fee_id,
                valoracion_date=valoracion,
                observed_at=escenario_observed_at,
            )
            esc_row = persistir_escenario(conn, esc)
        return not esc_row.reutilizada, esc_row.reutilizada
    except Exception as exc:
        _log_excepcion_item(SKIP_ESCENARIO_PERSISTENCIA, exc)
        return None


def _persistir_escenario_negativo_item(
    conn: psycopg.Connection,
    *,
    listing_id: int,
    motivo: str,
    snapshot_huella: str,
    observed_at: datetime,
) -> tuple[bool, bool] | None:
    """Persiste escenario negativo de transicion; retorna (nuevo, reutilizado) o
    None sin contexto previo. Un motivo desconocido o un fallo al escribir
    levantan: el llamador los registra y los cuenta."""
    valoracion = observed_at.astimezone(UTC).date()
    with conn.transaction():
        esc = sembrar_escenario_negativo_transicion(
            conn,
            listing_id=listing_id,
            motivo=motivo,
            snapshot_huella=snapshot_huella,
            valoracion_date=valoracion,
            observed_at=observed_at,
        )
        if esc is None:
            return None
        esc_row = persistir_escenario(conn, esc)
    return not esc_row.reutilizada, esc_row.reutilizada


class _Carril(Protocol):
    """Lo que cambia de una plataforma a otra al procesar una publicacion."""

    motivo_omision: str | None  # no es None: ninguna de sus publicaciones se procesa
    lee_bridge: bool  # su frescura se reporta en `sin_oferta_fresca`

    def preparar(self) -> None: ...

    def resolver_oferta(
        self, conn: psycopg.Connection, pub: Publicacion, ahora: datetime
    ) -> ResultadoResolucionOferta: ...

    def huella(self, conn: psycopg.Connection, pub: Publicacion, motivo: str) -> str: ...

    def cotizar(
        self, oferta: OfertaResuelta, reloj_fee: Callable[[], datetime]
    ) -> ResultadoCotizacion: ...

    def espera_agotada(self) -> bool: ...

    @staticmethod
    def evento_fee(
        oferta: OfertaResuelta, cotizacion: ResultadoCotizacion, attempted_at: datetime
    ) -> tuple[dict, str]: ...


class _CarrilAmazon:
    """Amazon MX y US: oferta del snapshot del bridge y comision de Product Fees.

    Una sola instancia por corrida para las dos plataformas: un solo cliente.
    """

    motivo_omision = None
    lee_bridge = True

    def __init__(
        self, filas_bridge: tuple[FilaOfertaBridge, ...], client: ProductFeesClient | None
    ) -> None:
        self._filas_bridge = filas_bridge
        self._client = client
        self._propio = False

    def preparar(self) -> None:
        # Perezoso: sin publicaciones de Amazon no se tocan los secretos de
        # `ProductFeesClient`.
        if self._client is None:
            self._client = ProductFeesClient()
            self._propio = True

    def resolver_oferta(self, conn, pub, ahora):
        return resolver_oferta_para_listing(
            self._filas_bridge,
            listing_id=pub.listing_id,
            platform=pub.platform,
            seller_sku=pub.seller_sku or "",
            asin=pub.external_id,
            now_utc=ahora,
        )

    def huella(self, conn, pub, motivo):
        return construir_huella_snapshot_listing(
            self._filas_bridge, platform=pub.platform, asin=pub.external_id
        )

    def cotizar(self, oferta, reloj_fee):
        return cotizar_oferta(self._client, oferta, now_utc=reloj_fee)

    def espera_agotada(self) -> bool:
        return False

    @staticmethod
    def evento_fee(oferta, cotizacion, attempted_at):
        canonica = construir_fee_outcome_canonical(oferta, cotizacion, attempted_at=attempted_at)
        return canonica, construir_fee_source_event_id(canonica)

    def cerrar(self) -> None:
        if self._propio and self._client is not None:
            self._client.close()


class _CarrilMeli:
    """Mercado Libre: oferta de `meli_publicacion_observation` y `CotizadorMeli`.

    Sin cliente se omiten sus publicaciones con skip visible, para que un token
    roto no detenga la estimacion de Amazon.
    """

    lee_bridge = False

    def __init__(self, client: ClienteMeli | None) -> None:
        self._client = client
        self._cotizador = CotizadorMeli(client) if client is not None else None
        self.motivo_omision = SKIP_MELI_SIN_CLIENTE if client is None else None

    def preparar(self) -> None:
        pass

    def resolver_oferta(self, conn, pub, ahora):
        return resolver_oferta_meli(conn, pub.listing_id, ahora=ahora)

    def huella(self, conn, pub, motivo):
        """Ultima observacion de la publicacion."""
        fila = conn.execute(
            "SELECT id FROM meli_publicacion_observation WHERE item_id = %s"
            " ORDER BY observed_at DESC, id DESC LIMIT 1",
            (pub.external_id,),
        ).fetchone()
        return construir_huella_meli(pub.external_id, fila[0] if fila else None, motivo)

    def cotizar(self, oferta, reloj_fee):
        assert self._cotizador is not None
        return self._cotizador.cotizar(oferta, oferta.price_amount, ahora=reloj_fee)

    def espera_agotada(self) -> bool:
        assert self._client is not None
        return self._client.espera_agotada

    @staticmethod
    def evento_fee(oferta, cotizacion, attempted_at):
        canonica = construir_fee_outcome_canonical_meli(
            oferta,
            cotizacion,
            attempted_at=attempted_at,
            canonica_entrada=construir_fee_canonical_input_meli(oferta),
        )
        return canonica, construir_fee_source_event_id_meli(canonica)


# Unico lugar que asocia plataforma y carril.
_TIPO_CARRIL: dict[str, type[_CarrilAmazon] | type[_CarrilMeli]] = {
    "amazon_mx": _CarrilAmazon,
    "amazon_us": _CarrilAmazon,
    "meli": _CarrilMeli,
}


def _sin_oferta(
    conn: psycopg.Connection,
    carril: _Carril,
    pub: Publicacion,
    motivo: str,
    *,
    ahora: datetime,
) -> ResultadoPublicacion:
    """Publicacion sin oferta utilizable: escenario negativo de transicion."""
    try:
        with conn.transaction():
            huella = carril.huella(conn, pub, motivo)
    except Exception as exc:
        _log_excepcion_item(SKIP_OFERTA_EXCEPCION, exc)
        return ResultadoPublicacion(pub.platform, skips=(SKIP_OFERTA_EXCEPCION,))
    # Se anota dentro del `with`: un commit que falla cuenta el escenario y el skip.
    reutilizado: bool | None = None
    skip = motivo
    try:
        with conn.transaction():
            fila = _persistir_escenario_negativo_item(
                conn,
                listing_id=pub.listing_id,
                motivo=motivo,
                snapshot_huella=huella,
                observed_at=ahora,
            )
            if fila is not None:
                reutilizado = fila[1]
    except Exception as exc:
        _log_excepcion_item(SKIP_ESCENARIO_PERSISTENCIA, exc)
        skip = SKIP_ESCENARIO_PERSISTENCIA
    return ResultadoPublicacion(pub.platform, skips=(skip,), escenario_reutilizado=reutilizado)


def procesar_publicacion(
    conn: psycopg.Connection,
    carril: _Carril,
    pub: Publicacion,
    *,
    ahora: datetime,
    reloj_fee: Callable[[], datetime],
    run_id: int,
) -> ResultadoPublicacion:
    """Oferta -> cotizacion -> escenario, cada escritura en su transaccion.

    Un fallo se registra y viaja en `skips`: la corrida sigue con las demas.
    """
    # Falla real 2026-10-16 (D.4): el carril meli lee con SELECTs pelados
    # (`resolver_oferta_meli`, `_CarrilMeli.huella`) que dejan la conexion
    # INTRANS; sin este bloque, cada `with conn.transaction()` de persistir seria
    # SAVEPOINT y todo el carril (mas el sello del run) se revertia al cerrar.
    try:
        with conn.transaction():
            resolucion = carril.resolver_oferta(conn, pub, ahora)
    except Exception as exc:
        _log_excepcion_item(SKIP_OFERTA_EXCEPCION, exc)
        return ResultadoPublicacion(pub.platform, skips=(SKIP_OFERTA_EXCEPCION,))

    if resolucion.motivo is not None:
        return _sin_oferta(conn, carril, pub, resolucion.motivo, ahora=ahora)

    oferta = resolucion.oferta
    assert oferta is not None
    oferta_row = _persistir_oferta_item(conn, oferta=oferta, ahora=ahora, run_id=run_id)
    if oferta_row is None:
        return ResultadoPublicacion(pub.platform, skips=(SKIP_OFERTA_PERSISTENCIA,))
    oferta_id, oferta_reutilizada = oferta_row
    # ARREGLOS 03 D-J: con la oferta guardada la publicacion llega a cotizarse;
    # una excepcion de cotizacion ya cuenta como intentada (seccion «OK»).
    resultado = ResultadoPublicacion(
        pub.platform, intentada=True, oferta_reutilizada=oferta_reutilizada
    )

    try:
        cotizacion = carril.cotizar(oferta, reloj_fee)
    except Exception as exc:
        _log_excepcion_item(SKIP_FEE_EXCEPCION, exc)
        return replace(
            resultado, skips=(SKIP_FEE_EXCEPCION,), espera_agotada=carril.espera_agotada()
        )
    resultado = replace(resultado, espera_agotada=carril.espera_agotada())

    fee_observed_at = cotizacion.fetched_at
    fee_row = _persistir_fee_item(
        conn,
        oferta=oferta,
        cotizacion=cotizacion,
        oferta_id=oferta_id,
        fee_observed_at=fee_observed_at,
        run_id=run_id,
    )
    if fee_row is None:
        return replace(resultado, skips=(SKIP_FEE_PERSISTENCIA,))
    fee_id, fee_reutilizado = fee_row
    con_error = cotizacion.estado == "error"
    skips = (cotizacion.error_code or "fee_error",) if con_error else ()
    resultado = replace(
        resultado, fee_reutilizado=fee_reutilizado, fee_con_error=con_error, skips=skips
    )

    esc_row = _persistir_escenario_item(
        conn,
        listing_id=pub.listing_id,
        oferta_id=oferta_id,
        fee_id=fee_id,
        fee_observed_at=fee_observed_at,
    )
    if esc_row is None:
        return replace(resultado, skips=(*skips, SKIP_ESCENARIO_PERSISTENCIA))
    return replace(resultado, escenario_reutilizado=esc_row[1])


def ejecutar_ingesta(
    conn: psycopg.Connection,
    *,
    ruta_sqlite: Path | str,
    now_utc: datetime | None = None,
    client: ProductFeesClient | None = None,
    fee_now_utc: Callable[[], datetime] | None = None,
    meli_client: ClienteMeli | None = None,
) -> ResultadoIngestaEstimacion:
    """Procesa cada publicacion en su carril, suma los resultados y sella la corrida.

    Amazon resuelve del snapshot del bridge; `meli` de
    `meli_publicacion_observation` (M.1) y cotiza con `CotizadorMeli`.
    Con listings `meli` y sin `meli_client`, falla cerrado.
    """
    ahora = now_utc or datetime.now(UTC)
    if ahora.tzinfo is None:
        ahora = ahora.replace(tzinfo=UTC)
    ahora = ahora.astimezone(UTC)
    reloj_fee = fee_now_utc or (
        (lambda: ahora) if now_utc is not None else (lambda: datetime.now(UTC))
    )

    filas_bridge = leer_ofertas_bridge(ruta_sqlite)
    tally = _Tally()

    with conn.transaction():
        listings = conn.execute(
            "SELECT id, platform, external_id, seller_sku"
            " FROM listing WHERE platform = ANY(%s) ORDER BY id",
            (list(plataformas_con_cotizador()),),
        ).fetchall()
    habia_publicaciones = bool(listings)

    amazon = _CarrilAmazon(filas_bridge, client)
    instancias: dict[type, _Carril] = {_CarrilAmazon: amazon, _CarrilMeli: _CarrilMeli(meli_client)}
    pendientes: list[tuple[Publicacion, _Carril]] = []
    for pub in (Publicacion(*fila) for fila in listings):
        carril = instancias[_TIPO_CARRIL[pub.platform]]
        if carril.motivo_omision is None:
            pendientes.append((pub, carril))
        else:
            # ARREGLOS 03 D-J: ninguna omitida llega a cotizarse; cuentan como
            # intentadas para el sello del run.
            tally.sumar(
                ResultadoPublicacion(pub.platform, skips=(carril.motivo_omision,), intentada=True)
            )

    with conn.transaction():
        run_id = abrir_run(conn, SOURCE, started_at=ahora)

    try:
        for pub, carril in pendientes:
            try:
                carril.preparar()
            except Exception:
                with conn.transaction():
                    _sellar_run(
                        conn,
                        run_id,
                        ok=False,
                        rows_written=tally.rows_written,
                        rows_skipped=sum(tally.skips.values()),
                        skip_reason=_formato_skip_reason(tally.skips),
                    )
                raise
            tally.sumar(
                procesar_publicacion(
                    conn, carril, pub, ahora=ahora, reloj_fee=reloj_fee, run_id=run_id
                )
            )
    finally:
        amazon.cerrar()

    # Con la espera agotada el cliente ya no sale a la red: el resto de MeLi
    # quedo con `fee_error` y la corrida no es sana aunque Amazon lo sea.
    skips = tally.skips
    if tally.espera_agotada:
        skips[SKIP_MELI_ESPERA_AGOTADA] += 1
    skip_reason = _formato_skip_reason(skips)
    sin_cotizar = plataformas_sin_cotizar(tally.intentadas, tally.cotizadas)
    fallas = sum(skips[motivo] for motivo in _SKIPS_FALLA)
    sin_escenarios = habia_publicaciones and not (
        tally.escenarios_nuevos or tally.escenarios_reutilizados
    )
    ok = not (sin_cotizar or tally.espera_agotada or fallas or sin_escenarios)
    with conn.transaction():
        _sellar_run(
            conn,
            run_id,
            ok=ok,
            rows_written=tally.rows_written,
            rows_skipped=sum(skips.values()),
            skip_reason=skip_reason,
        )

    return ResultadoIngestaEstimacion(
        run_id=run_id,
        ok=ok,
        rows_written=tally.rows_written,
        rows_skipped=sum(skips.values()),
        skip_reason=skip_reason,
        ofertas_nuevas=tally.ofertas_nuevas,
        ofertas_reutilizadas=tally.ofertas_reutilizadas,
        fees_nuevos=tally.fees_nuevos,
        fees_reutilizados=tally.fees_reutilizados,
        fees_error=tally.fees_error,
        escenarios_nuevos=tally.escenarios_nuevos,
        escenarios_reutilizados=tally.escenarios_reutilizados,
        sin_oferta_fresca=plataformas_sin_oferta_fresca(
            filas_bridge,
            {pub.platform for pub, carril in pendientes if carril.lee_bridge},
            ahora,
        ),
        sin_cotizar=sin_cotizar,
        meli_espera_agotada=tally.espera_agotada,
        fallas=fallas,
        sin_escenarios=sin_escenarios,
    )


def _sellar_run(
    conn: psycopg.Connection,
    run_id: int,
    *,
    ok: bool,
    rows_written: int,
    rows_skipped: int,
    skip_reason: str | None,
) -> None:
    sellar_run(
        conn,
        run_id,
        ok=ok,
        rows_written=rows_written,
        rows_skipped=rows_skipped,
        skip_reason=skip_reason,
    )


# ARREGLOS 03 D-J (seccion «OK»): nombre en llano de cada plataforma para el
# aviso que ve la persona por Telegram (cron-avisa manda el stderr).
_NOMBRE_PLATAFORMA = {
    "amazon_mx": "Amazon México",
    "amazon_us": "Amazon Estados Unidos",
    "meli": "Mercado Libre",
}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.cli ingest estimacion",
        description=(
            "Ingesta ofertas frescas y cotizacion Product Fees desde snapshot"
            " read-only del bridge (runbook: docs/DEPLOY.md)."
        ),
    )
    parser.add_argument(
        "--sqlite",
        required=True,
        help="ruta del snapshot del bridge (API .backup(); ver runbook)",
    )
    args = parser.parse_args(argv)

    dsn = os.environ.get("ORBIT_DSN_INGEST")
    if not dsn:
        print(
            "ORBIT_DSN_INGEST no esta definido: no se puede ingerir estimacion (fail-closed)",
            file=sys.stderr,
        )
        return 2
    ruta = Path(args.sqlite)
    if not ruta.is_file():
        print(f"snapshot inexistente: {ruta}", file=sys.stderr)
        return 2

    try:
        meli_client: ClienteMeli | None = None
        try:
            meli_client = ClienteMeli(MeliCredentials.from_secrets_dir(), plazo_s=PLAZO_MELI_S)
        except (ReputacionError, OSError) as exc:
            print(f"aviso: sin cliente MeLi ({scrub(str(exc))}); solo Amazon", file=sys.stderr)
    except Exception as exc:
        print(scrub(str(exc)), file=sys.stderr)
        return 1

    try:
        conn = connect(dsn)
        try:
            resultado = ejecutar_ingesta(conn, ruta_sqlite=ruta, meli_client=meli_client)
        finally:
            conn.close()
            if meli_client is not None:
                meli_client.close()
    except InsumosError as exc:
        print(scrub(str(exc)), file=sys.stderr)
        return 1
    except Exception as exc:
        print(scrub(str(exc)), file=sys.stderr)
        return 1

    print(f"ingest_run={resultado.run_id} ok={resultado.ok}")
    print(f"rows_written={resultado.rows_written} rows_skipped={resultado.rows_skipped}")
    print(
        f"ofertas nuevas={resultado.ofertas_nuevas} reutilizadas={resultado.ofertas_reutilizadas}"
    )
    print(
        f"fees nuevos={resultado.fees_nuevos} reutilizados={resultado.fees_reutilizados}"
        f" errores={resultado.fees_error}"
    )
    print(
        f"escenarios nuevos={resultado.escenarios_nuevos}"
        f" reutilizados={resultado.escenarios_reutilizados}"
    )
    if resultado.skip_reason:
        print(f"skip_reason: {resultado.skip_reason}")
    for plataforma, mas_nueva in resultado.sin_oferta_fresca:
        print(
            f"sin oferta fresca: {plataforma}"
            f" (la mas nueva del bridge: {mas_nueva.isoformat() if mas_nueva else 'ninguna'});"
            " el motor de precios no evaluara sus publicaciones",
            file=sys.stderr,
        )
    # ARREGLOS 03 D-J: cero cotizadas en una plataforma no es una corrida
    # sana; una linea por plataforma y salida 1 para que cron-avisa avise.
    for plataforma, n in resultado.sin_cotizar:
        print(
            f"estimación: ninguna publicación de {_NOMBRE_PLATAFORMA.get(plataforma, plataforma)}"
            f" quedó cotizada ({n} intentadas); el motor de precios no la evaluará hoy",
            file=sys.stderr,
        )
    if resultado.meli_espera_agotada:
        print(
            "estimación: Mercado Libre pidió esperar demasiado y se dejó de consultar;"
            " parte de sus comisiones quedó sin cotizar",
            file=sys.stderr,
        )
    if resultado.fallas:
        print(
            f"estimación: {resultado.fallas} publicaciones fallaron al calcular o guardar;"
            " su margen puede estar desactualizado",
            file=sys.stderr,
        )
    if resultado.sin_escenarios:
        print(
            "estimación: no se guardó ningún escenario; los márgenes no se actualizaron",
            file=sys.stderr,
        )
    return 1 if (resultado.sin_oferta_fresca or not resultado.ok) else 0


if __name__ == "__main__":
    raise SystemExit(main())
