"""Ingesta solo-GET de promociones de Mercado Libre (PROMOCIONES 01 P3).

Contrato (diseno, secciones 6.4 y 10; matriz de fallos):

1. `GET /seller-promotions/users/{seller}?app_version=v2`, paginado con
   `offset`. Un `paging.total` valido certifica la foto; sin `paging` es
   contrato roto. Cero promociones con `total = 0` es un resultado valido.
2. `GET /seller-promotions/promotions/{id}/items?promotion_type=...`, paginado
   con `search_after`, para cada promocion de la lectura 1. Es la lectura que
   ve publicaciones sin mapear en Orbit y trae los porcentajes co-fondeados.
3. `GET /seller-promotions/items/{id}?app_version=v2` (responde una LISTA),
   para cada publicacion activa de la ultima observacion del catalogo. Es la
   unica lectura que trae `PRICE_DISCOUNT`.

Reintentos y fallos:
- El cliente entra con `max_intentos=1`; aqui se reintentan 3 veces los 429/5xx
  honrando `Retry-After` (`parse_retry_after_finito`), con tope de 90 s.
- Fatal para la corrida (`ok=false`, no se guarda nada): 401/403 en cualquier
  lectura, 429/5xx agotados en las lecturas 1 y 2, paginacion no certificada o
  un contrato roto (una lista donde va un objeto, un objeto donde va una lista).
- Un fallo aislado de una publicacion en la lectura 3 (404, 400 por no elegible,
  red o 429/5xx agotados) va a `rows_skipped` con su motivo. Pasa a fatal si
  fallan mas de 5 seguidas o mas del 20 % del universo.
- Un 401 jamas marca una oferta como terminada: no se escribe nada de esa
  corrida.
"""

from __future__ import annotations

import datetime as dt
import logging
import time
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

import psycopg

from app.ingest_run import abrir_run, formato_skip_reason, sellar_fallo_seguro, sellar_run
from app.meli.client import (
    LecturaFallida,
    PaseVencidoError,
    PlazoVencidoError,
    ReputacionError,
    leer_con_reintentos,
)
from app.meli.lectura import Fin, PoliticaLectura, paginar
from app.promos import store
from app.promos.modelo import (
    Financiamiento,
    OfertaPromo,
    Plataforma,
    Rango,
    clave_oferta,
    estado_desde_meli,
    instante,
    moneda_de,
    tipo_de,
)
from app.redaction import install_scrub_filter, scrub

logger = logging.getLogger(__name__)
install_scrub_filter(logger)

SOURCE = "promos_meli"
PLATAFORMA: Plataforma = "meli"
LIMITE_PAGINA = 50
MAX_PAGINAS = 200
MAX_INTENTOS = 3
# Plazo de reloj de una corrida: peticiones, timeouts y esperas.
PLAZO_CORRIDA_S = 600
TOPE_ESPERA_S = 90.0
MAX_FALLOS_SEGUIDOS = 5
MAX_FRACCION_FALLOS = Decimal("0.20")

_SALTO_PUBLICACION = "publicacion_sin_leer"
_SALTO_ESTADO = "estado_desconocido"


class PromosError(Exception):
    """Fallo fatal de la corrida: no se guarda nada y `ok = false`."""


class _NoLeida(Exception):
    """La publicacion de la lectura 3 no se pudo leer; va a `rows_skipped`."""


@dataclass(frozen=True)
class Lectura:
    """Lo que devolvio la red, antes de escribir nada."""

    ofertas: list[OfertaPromo]
    saltos: Counter
    llamadas: int


@dataclass(frozen=True)
class ResultadoPromos:
    run_id: int
    ok: bool
    escritos: int
    omitidos: int
    llamadas: int
    skip_reason: str | None


def _texto(valor: object) -> str | None:
    if not isinstance(valor, str):
        return None
    limpio = valor.strip()
    return limpio or None


def _decimal(valor: object) -> Decimal | None:
    """Monto de la fuente: `Decimal`, nunca `float`; invalido o negativo, None."""
    if valor is None or isinstance(valor, bool):
        return None
    try:
        numero = valor if isinstance(valor, Decimal) else Decimal(str(valor).strip())
    except (InvalidOperation, ValueError):
        return None
    if not numero.is_finite() or numero < 0:
        return None
    return numero


def _entero(valor: object) -> int | None:
    if valor is None or isinstance(valor, bool):
        return None
    if isinstance(valor, int):
        return valor if valor >= 0 else None
    if isinstance(valor, str) and valor.strip().isdigit():
        return int(valor.strip())
    return None


def _saneado(valor: Any) -> Any:
    """JSON seguro para `crudo`: sin NUL, sin secretos y sin `float` (Regla 4)."""
    if isinstance(valor, str):
        return scrub(valor).replace("\x00", "")
    if valor is None or isinstance(valor, (bool, int)):
        return valor
    if isinstance(valor, float):
        return str(Decimal(str(valor)))
    if isinstance(valor, dict):
        return {str(clave): _saneado(item) for clave, item in valor.items()}
    if isinstance(valor, list):
        return [_saneado(item) for item in valor]
    return str(valor)


def _stock(fila: Mapping[str, object]) -> tuple[int, int] | None:
    crudo = fila.get("stock")
    if not isinstance(crudo, dict):
        return None
    minimo = _entero(crudo.get("min"))
    maximo = _entero(crudo.get("max"))
    if minimo is None or maximo is None:
        return None
    return (minimo, maximo)


def _oferta(
    *,
    plataforma: Plataforma,
    fuente: str,
    promo_ref: str,
    tipo_codigo: str | None,
    nombre: str | None,
    inicio: dt.datetime | None,
    fin: dt.datetime | None,
    limite_aceptar: dt.datetime | None,
    externo: str,
    listing_id: int | None,
    estado: str,
    fila: Mapping[str, object],
) -> OfertaPromo:
    tipo = tipo_de(plataforma, tipo_codigo)
    ref_id = _texto(fila.get("ref_id"))
    precio_lista = _decimal(fila.get("original_price"))
    precio_promo = _decimal(fila.get("price")) if estado in ("activa", "pendiente") else None
    rango = Rango(
        minimo=_decimal(fila.get("min_discounted_price")),
        maximo=_decimal(fila.get("max_discounted_price")),
        sugerido=_decimal(fila.get("suggested_discounted_price")),
    )
    if rango == Rango(None, None, None):
        rango = None
    plataforma_pct = _decimal(fila.get("meli_percentage"))
    vendedor_pct = _decimal(fila.get("seller_percentage"))
    return OfertaPromo(
        plataforma=plataforma,
        fuente=fuente,  # type: ignore[arg-type]
        promo_ref=promo_ref,
        clave_oferta=clave_oferta(plataforma, ref_id, inicio),
        tipo=tipo,
        nombre=nombre,
        inicio=inicio,
        fin=fin,
        limite_aceptar=limite_aceptar,
        externo=externo,
        listing_id=listing_id,
        estado=estado,  # type: ignore[arg-type]
        moneda=moneda_de(plataforma),
        precio_lista=precio_lista,
        precio_promo=precio_promo,
        rango=rango,
        descuento=None,
        cargo_promocion=None,
        financiamiento=Financiamiento(
            paga=tipo.paga_por_defecto,
            plataforma_pct=plataforma_pct,
            vendedor_pct=vendedor_pct,
        ),
        stock_requerido=_stock(fila),
        ref_plataforma=ref_id,
        crudo=_saneado(dict(fila)),
    )


def _resultados(pagina: Mapping[str, object], path: str) -> list[dict]:
    """`results` de una pagina; `None` con `paging.total == 0` es lista vacia.

    Mercado Libre responde `{"results": null, "paging": {"total": 0}}` en
    promociones validas sin articulos (P-MLM18011020 SMART y P-MLM18013026
    PRICE_MATCHING, produccion 2026-12-05). Cualquier otra forma con `results`
    nulo (paging ausente/no-dict o `total` distinto de cero o booleano) o de
    otro tipo sigue siendo contrato roto.
    """
    resultados = pagina.get("results")
    if isinstance(resultados, list):
        return resultados
    if resultados is None:
        paging = pagina.get("paging")
        if isinstance(paging, dict):
            total = paging.get("total")
            if not isinstance(total, bool) and total == 0:
                return []
    raise PromosError(f"contrato roto en {path}: sin lista results")


class LectorMeli:
    """Las tres lecturas con su politica de reintentos y de fallos."""

    def __init__(
        self,
        cliente: object,
        *,
        dormir: Callable[[float], None] = time.sleep,
        max_intentos: int = MAX_INTENTOS,
        tope_espera: float = TOPE_ESPERA_S,
        max_paginas: int = MAX_PAGINAS,
    ) -> None:
        self._cliente = cliente
        self._dormir = dormir
        # 200: llego respuesta y el cliente la rechazo (contrato roto).
        self._politica = PoliticaLectura(
            max_intentos, 2.0, tope_espera, "recortar", frozenset({200, 400, 401, 403, 404})
        )
        self._max_paginas = max_paginas
        self.llamadas = 0

    def _leer[T](self, pedir: Callable[[], tuple[T, dt.datetime]]) -> T:
        def contado() -> tuple[T, dt.datetime]:
            self.llamadas += 1
            return pedir()

        return leer_con_reintentos(self._cliente, contado, self._politica, dormir=self._dormir)

    def _dict(self, path: str, params: dict) -> dict:
        """GET de objeto; 401/403 y agotamiento son fatales."""
        try:
            return self._leer(lambda: self._cliente.get(path, params))  # type: ignore[attr-defined]
        except PaseVencidoError:
            raise PromosError(f"401 en {path}: pase del bridge vencido") from None
        except PlazoVencidoError as exc:
            raise PromosError(f"{exc} en {path}") from None
        except LecturaFallida as exc:
            causa = scrub(str(exc.causa))
            if exc.estado in (401, 403):
                raise PromosError(
                    f"acceso rechazado ({exc.estado}) en {path}; fail-closed sin reintentar"
                ) from None
            if exc.estado == 200:
                raise PromosError(f"contrato roto en {path}: {causa}") from None
            if exc.definitiva:
                raise PromosError(f"peticion rechazada ({exc.estado}) en {path}: {causa}") from None
            raise PromosError(
                f"agotados {self._politica.intentos} intentos en {path}"
                f" (ultimo estado {exc.estado}): {causa}"
            ) from None

    def _lista(self, path: str, params: dict) -> list[dict]:
        """GET de lista; 401/403 y contrato roto son fatales, el resto se salta."""
        try:
            return self._leer(lambda: self._cliente.get_lista(path, params))  # type: ignore[attr-defined]
        except PaseVencidoError:
            raise PromosError(f"401 en {path}: pase del bridge vencido") from None
        except PlazoVencidoError as exc:
            raise PromosError(f"{exc} en {path}") from None
        except LecturaFallida as exc:
            causa = scrub(str(exc.causa))
            if exc.estado in (401, 403):
                raise PromosError(
                    f"acceso rechazado ({exc.estado}) en {path}; fail-closed sin reintentar"
                ) from None
            if exc.estado == 200:
                raise PromosError(f"contrato roto en {path}: {causa}") from None
            if exc.definitiva:
                raise _NoLeida(f"{exc.estado}: {causa}") from None
            raise _NoLeida(f"sin respuesta: {causa}") from None

    def _promociones(self, seller: int) -> list[dict]:
        path = f"/seller-promotions/users/{seller}"
        filas: list[dict] = []
        total: int | None = None
        offset = 0

        def pagina_en(desde: int) -> dict:
            return {"app_version": "v2", "limit": LIMITE_PAGINA, "offset": desde}

        def paso(pagina: dict) -> dict | Fin:
            nonlocal total, offset
            resultados = _resultados(pagina, path)
            if any(not isinstance(fila, dict) for fila in resultados):
                raise PromosError(f"contrato roto en {path}: resultado no-objeto")
            paging = pagina.get("paging")
            if not isinstance(paging, dict):
                raise PromosError(f"contrato roto en {path}: sin paging")
            crudo_total = paging.get("total")
            if isinstance(crudo_total, bool) or not isinstance(crudo_total, int):
                raise PromosError(f"contrato roto en {path}: paging.total invalido")
            if crudo_total < 0:
                raise PromosError(f"contrato roto en {path}: paging.total negativo")
            if total is None:
                total = crudo_total
            elif total != crudo_total:
                raise PromosError(
                    f"paginacion inconsistente en {path}: total {total} -> {crudo_total}"
                )
            filas.extend(resultados)
            offset += LIMITE_PAGINA
            if len(filas) > total:
                raise PromosError(f"paginacion inconsistente en {path}: {len(filas)} sobre {total}")
            if offset >= total or not resultados:
                if len(filas) < total:
                    raise PromosError(
                        f"paginacion truncada en {path}: {len(filas)} de {total} resultados"
                    )
                return Fin()
            return pagina_en(offset)

        fin = paginar(
            lambda pedido: self._dict(path, pedido),
            pagina_en(0),
            paso,
            max_paginas=self._max_paginas,
        )
        if fin.corte is not None:
            raise PromosError(f"paginacion truncada en {path}: limite de paginas")
        return filas

    def _items_promocion(self, promocion: Mapping[str, object]) -> list[dict]:
        promo_ref = _texto(promocion.get("id"))
        tipo_codigo = _texto(promocion.get("type"))
        if promo_ref is None or tipo_codigo is None:
            raise PromosError("contrato roto en la lectura 1: promocion sin id o sin type")
        path = f"/seller-promotions/promotions/{promo_ref}/items"
        filas: list[dict] = []
        params: dict = {
            "promotion_type": tipo_codigo,
            "app_version": "v2",
            "limit": LIMITE_PAGINA,
        }

        def paso(pagina: dict) -> dict | Fin:
            resultados = _resultados(pagina, path)
            if any(not isinstance(fila, dict) for fila in resultados):
                raise PromosError(f"contrato roto en {path}: resultado no-objeto")
            filas.extend(resultados)
            paging = pagina.get("paging")
            continuacion = paging.get("searchAfter") if isinstance(paging, dict) else None
            if not isinstance(continuacion, str) or not continuacion.strip():
                return Fin()
            if not resultados:
                return Fin()
            return {**params, "search_after": continuacion}

        fin = paginar(
            lambda pedido: self._dict(path, pedido),
            params,
            paso,
            max_paginas=self._max_paginas,
        )
        if fin.corte is not None:
            raise PromosError(f"paginacion truncada en {path}: limite de paginas")
        return filas

    def leer(self, activos: list[str], listings: Mapping[str, int]) -> Lectura:
        """Las tres lecturas; la red no toca la base."""
        yo = self._dict("/users/me", {})
        seller = yo.get("id")
        if isinstance(seller, bool) or not isinstance(seller, int):
            raise PromosError("MeLi /users/me sin id entero")

        promociones = self._promociones(seller)
        ofertas: list[OfertaPromo] = []
        saltos: Counter = Counter()

        # Lectura 2: candidatas por promocion, con los metadatos de la lectura 1.
        for promocion in promociones:
            promo_ref = _texto(promocion.get("id"))
            tipo_codigo = _texto(promocion.get("type"))
            if promo_ref is None or tipo_codigo is None:
                raise PromosError("contrato roto en la lectura 1: promocion sin id o sin type")
            inicio = instante(promocion.get("start_date"))
            fin = instante(promocion.get("finish_date"))
            limite = instante(promocion.get("deadline_date"))
            for fila in self._items_promocion(promocion):
                estado = estado_desde_meli(fila.get("status"))
                externo = _texto(fila.get("id"))
                if estado is None or externo is None:
                    saltos[_SALTO_ESTADO] += 1
                    continue
                ofertas.append(
                    _oferta(
                        plataforma=PLATAFORMA,
                        fuente="por_promocion",
                        promo_ref=promo_ref,
                        tipo_codigo=tipo_codigo,
                        nombre=_texto(promocion.get("name")),
                        inicio=inicio,
                        fin=fin,
                        limite_aceptar=limite,
                        externo=externo,
                        listing_id=listings.get(externo),
                        estado=estado,
                        fila=fila,
                    )
                )

        # Lectura 3: por publicacion activa; un fallo aislado no tumba la foto.
        fallos = 0
        seguidos = 0
        for externo in activos:
            path = f"/seller-promotions/items/{externo}"
            try:
                filas = self._lista(path, {"app_version": "v2"})
            except _NoLeida as exc:
                fallos += 1
                seguidos += 1
                saltos[_SALTO_PUBLICACION] += 1
                logger.warning("promos_meli: %s no leida: %s", externo, exc)
                if seguidos > MAX_FALLOS_SEGUIDOS:
                    raise PromosError(
                        f"{seguidos} publicaciones seguidas sin leer; se aborta la corrida"
                    ) from None
                continue
            seguidos = 0
            for fila in filas:
                estado = estado_desde_meli(fila.get("status"))
                tipo_codigo = _texto(fila.get("type"))
                promo_ref = _texto(fila.get("id")) or tipo_codigo
                if estado is None or tipo_codigo is None or promo_ref is None:
                    saltos[_SALTO_ESTADO] += 1
                    continue
                ofertas.append(
                    _oferta(
                        plataforma=PLATAFORMA,
                        fuente="por_publicacion",
                        promo_ref=promo_ref,
                        tipo_codigo=tipo_codigo,
                        nombre=None,
                        inicio=None,
                        fin=None,
                        limite_aceptar=None,
                        externo=externo,
                        listing_id=listings.get(externo),
                        estado=estado,
                        fila=fila,
                    )
                )
        if activos and fallos > 0:
            fraccion = Decimal(fallos) / Decimal(len(activos))
            if fraccion > MAX_FRACCION_FALLOS:
                raise PromosError(
                    f"{fallos} de {len(activos)} publicaciones sin leer"
                    f" ({fraccion:.0%}); se aborta la corrida"
                )
        return Lectura(ofertas=ofertas, saltos=saltos, llamadas=self.llamadas)


def ingesta_promos(
    conn: psycopg.Connection,
    plataforma: str,
    *,
    cliente: object | None = None,
    transport: object | None = None,
    dormir: Callable[[float], None] = time.sleep,
    ahora: dt.datetime | None = None,
) -> ResultadoPromos:
    """Una corrida completa de la ingesta de MeLi (`ok=false` sin filas si falla).

    La red corre primero y la escritura va despues en una transaccion corta con
    el sello de `ingest_run`: un 401, un 429 agotado o un contrato roto dejan
    cero filas y la corrida abierta sellada `ok = false` con su motivo.
    """
    if plataforma != PLATAFORMA:
        raise ValueError(
            f"plataforma {plataforma!r} no soportada todavia"
            f" (P3 solo lee {PLATAFORMA!r}; Amazon llega en P4)"
        )
    momento = ahora or dt.datetime.now(dt.UTC)
    if momento.tzinfo is None or momento.utcoffset() is None:
        raise ValueError("ahora debe ser tz-aware (UTC)")
    with conn.transaction():
        run_id = abrir_run(conn, SOURCE, platform=PLATAFORMA)
    # PROMOCIONES 02 C: el cliente (y su pase del bridge) se crea DENTRO del
    # `try` que sella la corrida. Si faltan credenciales (`ReputacionError`), la
    # corrida queda `ok=false` con su motivo y `__main__` devuelve 1.
    lector = None
    try:
        try:
            cliente = cliente if cliente is not None else _cliente(transport)
        except ReputacionError as exc:
            raise PromosError(f"credenciales de MeLi rechazadas: {scrub(str(exc))}") from None
        lector = LectorMeli(cliente, dormir=dormir)
        with conn.transaction():
            activos = store.universo_activo(conn)
            listings = store.listings_por_externo(conn)
        lectura = lector.leer(activos, listings)
        with conn.transaction():
            escritos, duplicadas = store.insertar(
                conn, lectura.ofertas, run_id=run_id, observed_at=momento
            )
            # Las absorbidas por `ON CONFLICT DO NOTHING` cuentan en
            # `rows_skipped` con su motivo (Regla 3/10).
            lectura.saltos["duplicada"] += duplicadas
            omitidos = sum(lectura.saltos.values())
            sellar_run(
                conn,
                run_id,
                ok=True,
                rows_written=escritos,
                rows_skipped=omitidos,
                skip_reason=formato_skip_reason(lectura.saltos),
                llamadas=lectura.llamadas,
            )
    except PromosError as exc:
        llamadas = lector.llamadas if lector is not None else 0
        sellar_fallo_seguro(
            conn,
            run_id,
            exc,
            rows_written=0,
            rows_skipped=0,
            motivo=f"fallo la corrida: {scrub(str(exc)) or type(exc).__name__}",
            llamadas=llamadas,
        )
        return ResultadoPromos(
            run_id=run_id,
            ok=False,
            escritos=0,
            omitidos=0,
            llamadas=llamadas,
            skip_reason=scrub(str(exc)) or type(exc).__name__,
        )
    except BaseException as exc:
        sellar_fallo_seguro(
            conn,
            run_id,
            exc,
            rows_written=0,
            rows_skipped=0,
            llamadas=lector.llamadas if lector is not None else 0,
        )
        raise
    # PROMOCIONES 01 P6: la foto recien escrita juzga las acciones de la
    # plataforma. El cierre corre DESPUES de sellar la corrida (ya es la
    # ultima ok) y no puede tumbar una ingesta exitosa: si falla, se registra
    # y la siguiente lectura lo reintenta. No toca `ingest_run`.
    try:
        from app.promos.acciones import cerrar_acciones_por_observacion

        cerrar_acciones_por_observacion(conn, run_id, ahora=momento)
    except Exception as exc:  # noqa: BLE001 - el cierre nunca invalida la foto
        logger.warning(
            "promos_meli: el cierre por observacion fallo (%s): %s",
            type(exc).__name__,
            scrub(str(exc)),
        )
    return ResultadoPromos(
        run_id=run_id,
        ok=True,
        escritos=escritos,
        omitidos=omitidos,
        llamadas=lectura.llamadas,
        skip_reason=formato_skip_reason(lectura.saltos),
    )


def _cliente(transport: object | None) -> object:
    from app.meli.client import ClienteMeli, MeliCredentials

    # max_intentos=1: los reintentos con Retry-After los maneja LectorMeli.
    return ClienteMeli(
        MeliCredentials.from_secrets_dir(),
        transport=transport,  # type: ignore[arg-type]
        max_intentos=1,
        plazo_s=PLAZO_CORRIDA_S,
    )
