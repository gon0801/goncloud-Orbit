"""Ingesta solo-GET de promociones de Amazon (PROMOCIONES 01 P4).

Contrato (diseno, seccion 6.4; matriz de fallos de la seccion 10):

1. `searchPromotions` en DOS llamadas, sin mezclar ventanas:
   - `PROCESSING,UPCOMING,RUNNING,CANCELLING` sin `updateDateAfter`: una
     promocion `RUNNING` sin cambios sigue apareciendo al dia siguiente;
   - `EXPIRED,CANCELLED,FAILED` con `updateDateAfter` igual a la ultima corrida
     `ok` (en la primera corrida, sin filtro).
2. `getPromotion` (`includedData=SELECTION`) y `getSelection` paginado, para
   mapear cada articulo de la seleccion a un `listing` de Orbit por `sku`.
3. Los precios rebajados (`discounted_price`) se proyectan desde
   `spapi_listing_estado_observation` (bloque 0), tomando la ULTIMA observacion
   por SKU y plataforma. Si la lectura de Listings tiene mas de 36 h, la corrida
   queda `ok=false` con motivo Â«Listings sin leerÂ».

Rendimiento y fallos:
- Cubo propio a 0.1 consultas por segundo (1 cada 10 s), sin tocar los cubos de
  Pricing, Listings u Orders.
- 5xx y timeout se reintentan 3 veces en el adaptador; `SpapiClient.get` ya
  reintenta 429 y refresca una vez el 401. Un 403 es fatal con motivo Â«falta
  rolÂ».
- Cero promociones y cero ventanas vigentes son resultados validos (`ok=true`).
- Las listas `promotions`/`items` nulas con total cero se tratan como vacias;
  cualquier otra forma rota es fatal.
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

import httpx
import psycopg

from app.http_base import Plazo
from app.ingest_run import abrir_run, formato_skip_reason, sellar_fallo_seguro, sellar_run
from app.promos import store
from app.promos.acciones_amazon import cerrar_acciones_amazon_por_observacion
from app.promos.modelo import (
    Financiamiento,
    OfertaPromo,
    Plataforma,
    clave_oferta,
    instante,
    moneda_de,
    tipo_de,
)
from app.redaction import install_scrub_filter, scrub
from app.spapi.client import MERCADOS, CuboTasa, SpapiAuthError, SpapiClient, SpapiError

logger = logging.getLogger(__name__)
install_scrub_filter(logger)

PLATAFORMAS = ("amazon_mx", "amazon_us")
PROMOCIONES_TASA = 0.1
PROMOCIONES_BURST = 1
MAX_INTENTOS = 3
TOPE_ESPERA_S = 60.0
HORAS_LISTINGS = 36
LIMITE_PAGINA = 100
MAX_PAGINAS = 100
# Plazo de reloj de una corrida: peticiones, timeouts y esperas.
PLAZO_CORRIDA_S = 600

RUTA_PROMOCIONES = "/promotions/2025-12-01/promotions"
RUTA_PROMOCION = RUTA_PROMOCIONES + "/{promotion_id}"
RUTA_SELECCION = RUTA_PROMOCIONES + "/{promotion_id}/selections/{selection_id}"

ESTADOS_ABIERTOS = ("PROCESSING", "UPCOMING", "RUNNING", "CANCELLING")
ESTADOS_CERRADOS = ("EXPIRED", "CANCELLED", "FAILED")

FUENTE_PROMOCIONES = "amazon_promociones"
FUENTE_LISTINGS = "amazon_listings"

_SALTO_PROMOCION = "promocion_sin_leer"
_SALTO_ESTADO = "estado_desconocido"
_SALTO_ARTICULO = "articulo_sin_sku"
_SALTO_VENTANA = "ventana_ilegible"
_SALTO_VENCIDA = "ventana_vencida"
_SALTO_MONEDA = "moneda_distinta"

# Estados de la Promotions API al vocabulario propio. Una promocion en
# `CANCELLING` sigue corriendo hasta que la cancelacion se publica; por eso se
# lee como activa, no como terminada.
_ESTADOS_AMAZON: Mapping[str, str] = {
    "PROCESSING": "pendiente",
    "UPCOMING": "pendiente",
    "RUNNING": "activa",
    "CANCELLING": "activa",
    "EXPIRED": "terminada",
    "CANCELLED": "terminada",
    "FAILED": "rechazada",
}

_SQL_ULTIMA_LISTA = """
SELECT DISTINCT ON (seller_sku)
       seller_sku, observed_at, our_price, our_price_currency,
       descuentos, descuento_estado
  FROM spapi_listing_estado_observation
 WHERE platform = %s AND observed_at >= %s
 ORDER BY seller_sku, observed_at DESC, id DESC
"""

_SQL_EDAD_LISTA = """
SELECT max(observed_at) FROM spapi_listing_estado_observation WHERE platform = %s
"""

_SQL_LISTINGS = """
SELECT seller_sku, external_id, id
  FROM listing
 WHERE platform = %s AND seller_sku IS NOT NULL AND btrim(seller_sku) <> ''
"""

_SQL_ULTIMA_OK = """
SELECT finished_at
  FROM ingest_run
 WHERE source = %s AND ok
 ORDER BY finished_at DESC NULLS LAST, id DESC
 LIMIT 1
"""


class PromosAmazonError(Exception):
    """Fallo fatal de la corrida: no se guarda nada y `ok = false`."""


@dataclass(frozen=True)
class ResultadoPromos:
    run_id: int
    ok: bool
    escritos: int
    omitidos: int
    llamadas: int
    skip_reason: str | None


@dataclass(frozen=True)
class IndiceListings:
    """Mapa SKU/ASIN -> `listing.id` para las dos plataformas de Amazon."""

    por_sku: Mapping[str, int]
    por_asin: Mapping[str, int]

    def buscar(self, sku: str | None, asin: str | None) -> int | None:
        if sku:
            hallado = self.por_sku.get(sku)
            if hallado is not None:
                return hallado
        if asin:
            return self.por_asin.get(asin)
        return None


@dataclass(frozen=True)
class Lectura:
    ofertas: list[OfertaPromo]
    saltos: Counter
    llamadas: int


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


def _entero_positivo(valor: object) -> int | None:
    if valor is None or isinstance(valor, bool) or not isinstance(valor, int):
        return None
    return valor if valor >= 1 else None


def _saneado(valor: Any) -> Any:
    """JSON seguro para `crudo`: sin NUL, sin secretos y sin `float` (Regla 4)."""
    if isinstance(valor, str):
        return scrub(valor).replace("\x00", "")
    if isinstance(valor, Decimal):
        return str(valor)
    if valor is None or isinstance(valor, (bool, int)):
        return valor
    if isinstance(valor, float):
        return str(Decimal(str(valor)))
    if isinstance(valor, dict):
        return {str(clave): _saneado(item) for clave, item in valor.items()}
    if isinstance(valor, list):
        return [_saneado(item) for item in valor]
    return str(valor)


def _monto_moneda(obj: object) -> tuple[Decimal | None, str | None]:
    """Moneda de Promotions (`{amount, currencyCode}`) tal como llega; nunca float.

    La moneda NO se descarta aqui: el llamador compara contra `moneda_de` y
    manda a `rows_skipped` con `moneda_distinta` cualquier otra (incluidas las
    que estan fuera de MXN/USD), sin escribir una fila con la moneda equivocada.
    """
    if not isinstance(obj, dict):
        return None, None
    moneda = _texto(obj.get("currencyCode"))
    monto = _decimal(obj.get("amount"))
    if monto is None or monto <= 0:
        return None, None
    return monto, moneda


def _estado_amazon(status: object) -> str | None:
    limpio = _texto(status)
    if limpio is None:
        return None
    return _ESTADOS_AMAZON.get(limpio.upper())


def _oferta(
    *,
    plataforma: Plataforma,
    fuente: str,
    promo_ref: str,
    clave: str,
    tipo_codigo: str | None,
    nombre: str | None,
    inicio: dt.datetime | None,
    fin: dt.datetime | None,
    externo: str,
    listing_id: int | None,
    estado: str,
    precio_lista: Decimal | None,
    precio_promo: Decimal | None,
    descuento: Decimal | None,
    ref_plataforma: str | None,
    crudo: Mapping[str, object],
) -> OfertaPromo:
    tipo = tipo_de(plataforma, tipo_codigo)
    return OfertaPromo(
        plataforma=plataforma,
        fuente=fuente,  # type: ignore[arg-type]
        promo_ref=promo_ref,
        clave_oferta=clave,
        tipo=tipo,
        nombre=nombre,
        inicio=inicio,
        fin=fin,
        limite_aceptar=None,
        externo=externo,
        listing_id=listing_id,
        estado=estado,  # type: ignore[arg-type]
        moneda=moneda_de(plataforma),
        precio_lista=precio_lista,
        precio_promo=precio_promo,
        rango=None,
        descuento=descuento,
        cargo_promocion=None,
        financiamiento=Financiamiento(
            paga=tipo.paga_por_defecto,
            plataforma_pct=None,
            vendedor_pct=None,
        ),
        stock_requerido=None,
        ref_plataforma=ref_plataforma,
        crudo=_saneado(dict(crudo)),
    )


def _exigir_plazo(plazo: Plazo | None, espera: float = 0.0) -> None:
    if plazo is not None and plazo.resta() <= espera:
        raise PromosAmazonError(f"plazo de la corrida vencido ({plazo.total_s:g} s)")


class LectorAmazon:
    """Las lecturas de Promotions API con su cubo propio y sus reintentos."""

    def __init__(
        self,
        cliente: object,
        *,
        cubo: CuboTasa,
        dormir: Callable[[float], None] = time.sleep,
        max_intentos: int = MAX_INTENTOS,
        tope_espera: float = TOPE_ESPERA_S,
        max_paginas: int = MAX_PAGINAS,
        plazo: Plazo | None = None,
    ) -> None:
        self._plazo = plazo
        self._cliente = cliente
        self._cubo = cubo
        self._dormir = dormir
        self._max_intentos = max_intentos
        self._tope_espera = tope_espera
        self._max_paginas = max_paginas
        self.llamadas = 0

    def _espera(self, intento: int) -> None:
        self._dormir(min(self._tope_espera, float(2**intento)))

    def _get(self, path: str, params: dict) -> dict:
        """GET de objeto con reintento de 5xx/red; 403 y 401 son fatales."""
        for intento in range(self._max_intentos):
            _exigir_plazo(self._plazo)
            self.llamadas += 1
            try:
                respuesta = self._cliente.get(path, params, limitador=self._cubo)  # type: ignore[attr-defined]
            except httpx.HTTPError as exc:
                if intento + 1 >= self._max_intentos:
                    raise PromosAmazonError(f"red agotada en {path}: {scrub(str(exc))}") from None
                self._espera(intento)
                continue
            except SpapiError as exc:
                raise PromosAmazonError(
                    f"fallo el cliente SP-API en {path}: {scrub(str(exc))}"
                ) from None
            estado = respuesta.status_code
            if estado == 200:
                try:
                    cuerpo = respuesta.json(parse_float=Decimal)
                except ValueError:
                    raise PromosAmazonError(f"respuesta no JSON en {path}") from None
                if not isinstance(cuerpo, dict):
                    raise PromosAmazonError(f"contrato roto en {path}: sin objeto")
                return cuerpo
            if estado == 403:
                raise PromosAmazonError(
                    f"403 en {path}: falta rol de Promotions/Listings en SP-API"
                    " (fail-closed sin reintentar)"
                ) from None
            if estado == 401:
                raise PromosAmazonError(
                    f"401 en {path}: token rechazado; fail-closed sin reintentar"
                ) from None
            if estado == 429:
                raise PromosAmazonError(
                    f"429 agotado en {path}: SpapiClient ya reintento con Retry-After"
                ) from None
            if 500 <= estado < 600:
                if intento + 1 >= self._max_intentos:
                    raise PromosAmazonError(
                        f"agotados {self._max_intentos} intentos en {path} (ultimo estado {estado})"
                    ) from None
                self._espera(intento)
                continue
            raise PromosAmazonError(
                f"peticion rechazada ({estado}) en {path}: {scrub(str(respuesta.text))[:200]}"
            )
        raise PromosAmazonError(f"sin respuesta en {path}")  # inalcanzable

    def _buscar(
        self,
        marketplace_id: str,
        estados: tuple[str, ...],
        update_after: dt.datetime | None,
    ) -> list[dict]:
        params_base: dict = {
            "marketplaceIds": marketplace_id,
            "statuses": ",".join(estados),
            "revision": "ANY",
            "limit": LIMITE_PAGINA,
        }
        if update_after is not None:
            params_base["updateDateAfter"] = update_after.isoformat()
        filas: list[dict] = []
        token: str | None = None
        vistos: set[str] = set()
        for _ in range(self._max_paginas):
            params = dict(params_base)
            if token is not None:
                params["paginationToken"] = token
            cuerpo = self._get(RUTA_PROMOCIONES, params)
            total = cuerpo.get("totalResults")
            if isinstance(total, bool) or not isinstance(total, int) or total < 0:
                raise PromosAmazonError(
                    f"contrato roto en {RUTA_PROMOCIONES}: totalResults invalido"
                )
            promociones = cuerpo.get("promotions")
            if promociones is None and total == 0:
                promociones = []
            if not isinstance(promociones, list):
                raise PromosAmazonError(
                    f"contrato roto en {RUTA_PROMOCIONES}: sin lista promotions"
                )
            if any(not isinstance(fila, dict) for fila in promociones):
                raise PromosAmazonError(f"contrato roto en {RUTA_PROMOCIONES}: promocion no-objeto")
            filas.extend(promociones)
            paginacion = cuerpo.get("pagination")
            continuacion = paginacion.get("nextToken") if isinstance(paginacion, dict) else None
            if not isinstance(continuacion, str) or not continuacion.strip():
                return filas
            if continuacion in vistos:
                raise PromosAmazonError(f"paginacion repetida en {RUTA_PROMOCIONES}: nextToken")
            vistos.add(continuacion)
            token = continuacion
        raise PromosAmazonError(f"paginacion truncada en {RUTA_PROMOCIONES}: limite de paginas")

    def buscar(self, plataforma: str, update_after: dt.datetime | None) -> list[dict]:
        """Las dos llamadas de `searchPromotions`, sin repetir promotionId."""
        marketplace_id = MERCADOS[plataforma]
        abiertas = self._buscar(marketplace_id, ESTADOS_ABIERTOS, None)
        cerradas = self._buscar(marketplace_id, ESTADOS_CERRADOS, update_after)
        unicas: dict[str, dict] = {}
        for resumen in abiertas + cerradas:
            promo_ref = _texto(resumen.get("promotionId"))
            if promo_ref is None:
                raise PromosAmazonError(
                    "contrato roto en searchPromotions: promocion sin promotionId"
                )
            unicas.setdefault(promo_ref, resumen)
        return list(unicas.values())

    def _items_de(self, detalles: object, path: str) -> list[dict]:
        if detalles is None:
            return []
        if not isinstance(detalles, dict):
            raise PromosAmazonError(f"contrato roto en {path}: selectionDetails no-objeto")
        items = detalles.get("items")
        if items is None:
            return []
        if not isinstance(items, list):
            raise PromosAmazonError(f"contrato roto en {path}: items no-lista")
        if any(not isinstance(item, dict) for item in items):
            raise PromosAmazonError(f"contrato roto en {path}: item no-objeto")
        return items

    def _seleccion(self, promo_ref: str, selection_id: str, revision_id: int) -> list[dict]:
        path = RUTA_SELECCION.format(promotion_id=promo_ref, selection_id=selection_id)
        params: dict = {"revisionId": revision_id, "limit": LIMITE_PAGINA}
        items: list[dict] = []
        token: str | None = None
        vistos: set[str] = set()
        for _ in range(self._max_paginas):
            if token is not None:
                params = {**params, "paginationToken": token}
            cuerpo = self._get(path, params)
            seleccion = cuerpo.get("selection")
            if not isinstance(seleccion, dict):
                raise PromosAmazonError(f"contrato roto en {path}: sin selection")
            detalles = seleccion.get("selectionDetails")
            items.extend(self._items_de(detalles, path))
            paginacion = detalles.get("pagination") if isinstance(detalles, dict) else None
            continuacion = paginacion.get("nextToken") if isinstance(paginacion, dict) else None
            if not isinstance(continuacion, str) or not continuacion.strip():
                return items
            if continuacion in vistos:
                raise PromosAmazonError(f"paginacion repetida en {path}: nextToken")
            vistos.add(continuacion)
            token = continuacion
        raise PromosAmazonError(f"paginacion truncada en {path}: limite de paginas")

    def _articulos(
        self, promo_ref: str, resumen: Mapping[str, object], detalle: dict
    ) -> list[dict]:
        seleccion = detalle.get("selection")
        if not isinstance(seleccion, dict):
            seleccion = resumen.get("selection")
        if not isinstance(seleccion, dict):
            raise PromosAmazonError(f"contrato roto en getPromotion {promo_ref}: sin selection")
        tipo = _texto(seleccion.get("type"))
        if tipo not in ("ITEMS", "CATALOG"):
            raise PromosAmazonError(
                f"contrato roto en getPromotion {promo_ref}: selection.type {tipo!r}"
            )
        detalles = seleccion.get("selectionDetails")
        if tipo == "CATALOG":
            # getSelection solo soporta ITEMS; una promocion de catalogo se
            # guarda como una fila a nivel promocion (listing_id NULL).
            return []
        selection_id = _texto(seleccion.get("selectionId"))
        revision_id = _entero_positivo(seleccion.get("revisionId"))
        if selection_id is not None and revision_id is not None:
            items = self._seleccion(promo_ref, selection_id, revision_id)
            if items:
                return items
        return self._items_de(detalles, f"getPromotion {promo_ref}")

    def leer(
        self,
        plataforma: str,
        *,
        update_after: dt.datetime | None,
        listings: IndiceListings,
    ) -> Lectura:
        """Promociones de la plataforma; la red no toca la base."""
        ofertas: list[OfertaPromo] = []
        saltos: Counter = Counter()
        for resumen in self.buscar(plataforma, update_after):
            promo_ref = _texto(resumen.get("promotionId"))
            if promo_ref is None:  # pragma: no cover - buscar ya lo exige
                raise PromosAmazonError("promocion sin promotionId")
            path = RUTA_PROMOCION.format(promotion_id=promo_ref)
            detalle = self._get(path, {"includedData": "SELECTION"})
            if _texto(detalle.get("promotionId")) not in (None, promo_ref):
                raise PromosAmazonError(f"contrato roto en {path}: promotionId distinto")
            estado = _estado_amazon(detalle.get("status") or resumen.get("status"))
            if estado is None:
                saltos[_SALTO_ESTADO] += 1
                continue
            tipo_codigo = _texto(detalle.get("promotionType") or resumen.get("promotionType"))
            nombre = _texto(detalle.get("promotionTitle") or resumen.get("promotionTitle"))
            horario = detalle.get("schedule")
            if not isinstance(horario, dict):
                horario = resumen.get("schedule")
            if not isinstance(horario, dict):
                raise PromosAmazonError(f"contrato roto en {path}: sin schedule")
            inicio = instante(horario.get("startDate"))
            fin = instante(horario.get("endDate"))
            ref = _texto(detalle.get("trackingId")) or promo_ref
            articulos = self._articulos(promo_ref, resumen, detalle)
            if not articulos:
                # Promocion sin articulos (o de catalogo): una sola fila a nivel
                # promocion para que no desaparezca de la foto. `externo` toma el
                # promotionId porque no hay listing que mapear.
                ofertas.append(
                    _oferta(
                        plataforma=plataforma,  # type: ignore[arg-type]
                        fuente=FUENTE_PROMOCIONES,
                        promo_ref=promo_ref,
                        clave="",
                        tipo_codigo=tipo_codigo,
                        nombre=nombre,
                        inicio=inicio,
                        fin=fin,
                        externo=promo_ref,
                        listing_id=None,
                        estado=estado,
                        precio_lista=None,
                        precio_promo=None,
                        descuento=None,
                        ref_plataforma=ref,
                        crudo={"promocion": detalle, "resumen": resumen},
                    )
                )
                continue
            vistos: set[str] = set()
            for articulo in articulos:
                sku = _texto(articulo.get("sku"))
                asin = _texto(articulo.get("asin"))
                externo = sku or asin
                if externo is None:
                    saltos[_SALTO_ARTICULO] += 1
                    continue
                if externo in vistos:
                    continue
                vistos.add(externo)
                beneficio = articulo.get("benefit")
                precio_promo: Decimal | None = None
                descuento: Decimal | None = None
                if isinstance(beneficio, dict):
                    if _texto(beneficio.get("type")) == "FIXED_PRICE":
                        precio_promo, moneda_precio = _monto_moneda(beneficio.get("price"))
                        if precio_promo is not None and moneda_precio != moneda_de(
                            plataforma  # type: ignore[arg-type]
                        ):
                            # Regla 4: un precio en otra moneda (o sin moneda) no
                            # se convierte ni se guarda; queda como salto contado.
                            saltos[_SALTO_MONEDA] += 1
                            continue
                    descuento_obj = beneficio.get("discount")
                    if (
                        isinstance(descuento_obj, dict)
                        and _texto(descuento_obj.get("type")) == "PERCENTAGE_OFF"
                    ):
                        descuento = _decimal(descuento_obj.get("percentOff"))
                        if descuento is not None and descuento > 100:
                            descuento = None
                if estado not in ("activa", "pendiente"):
                    precio_promo = None
                ofertas.append(
                    _oferta(
                        plataforma=plataforma,  # type: ignore[arg-type]
                        fuente=FUENTE_PROMOCIONES,
                        promo_ref=promo_ref,
                        clave="",
                        tipo_codigo=tipo_codigo,
                        nombre=nombre,
                        inicio=inicio,
                        fin=fin,
                        externo=externo,
                        listing_id=listings.buscar(sku, asin),
                        estado=estado,
                        precio_lista=None,
                        precio_promo=precio_promo,
                        descuento=descuento,
                        ref_plataforma=ref,
                        crudo={"promocion": detalle, "articulo": articulo},
                    )
                )
        return Lectura(ofertas=ofertas, saltos=saltos, llamadas=self.llamadas)


def _listings_de(conn: psycopg.Connection, plataforma: str) -> IndiceListings:
    por_sku: dict[str, int] = {}
    por_asin: dict[str, int] = {}
    for seller_sku, external_id, listing_id in conn.execute(
        _SQL_LISTINGS, (plataforma,)
    ).fetchall():
        if isinstance(seller_sku, str) and seller_sku.strip():
            por_sku[seller_sku] = int(listing_id)
        if isinstance(external_id, str) and external_id.strip():
            por_asin[external_id] = int(listing_id)
    return IndiceListings(por_sku=por_sku, por_asin=por_asin)


def _exigir_listings_frescos(ultima: dt.datetime | None, momento: dt.datetime) -> None:
    if ultima is None:
        raise PromosAmazonError("Listings sin leer: no hay observaciones de Listings")
    if ultima.tzinfo is None:
        ultima = ultima.replace(tzinfo=dt.UTC)
    edad = momento - ultima
    if edad > dt.timedelta(hours=HORAS_LISTINGS):
        horas = edad.total_seconds() / 3600
        raise PromosAmazonError(
            f"Listings sin leer: la ultima lectura tiene {horas:.1f} h (tope {HORAS_LISTINGS} h)"
        )


def _descuento_pct(lista: Decimal | None, promo: Decimal | None) -> Decimal | None:
    if lista is None or promo is None or lista <= 0 or promo <= 0 or promo > lista:
        return None
    pct = (lista - promo) * Decimal(100) / lista
    return pct.quantize(Decimal("0.0001"))


def _proyectar_listings(
    filas: list[tuple],
    *,
    plataforma: str,
    momento: dt.datetime,
    listings: IndiceListings,
) -> tuple[list[OfertaPromo], Counter]:
    """Ventanas `vigente_o_futuro` de la ultima observacion de cada SKU."""
    moneda = moneda_de(plataforma)  # type: ignore[arg-type]
    ofertas: list[OfertaPromo] = []
    saltos: Counter = Counter()
    for seller_sku, _observed_at, our_price, our_price_currency, descuentos, estado in filas:
        if estado != "vigente_o_futuro":
            continue
        if not isinstance(seller_sku, str) or not seller_sku.strip():
            saltos[_SALTO_ARTICULO] += 1
            continue
        if not isinstance(descuentos, list):
            saltos[_SALTO_VENTANA] += 1
            continue
        lista = _decimal(our_price)
        lista = lista if our_price_currency == moneda else None
        for ventana in descuentos:
            if not isinstance(ventana, dict):
                saltos[_SALTO_VENTANA] += 1
                continue
            if _texto(ventana.get("currency")) != moneda:
                saltos[_SALTO_VENTANA] += 1
                continue
            promo = _decimal(ventana.get("value_with_tax"))
            if promo is None or promo <= 0:
                saltos[_SALTO_VENTANA] += 1
                continue
            inicio = instante(ventana.get("start_at"))
            fin = instante(ventana.get("end_at"))
            if fin is not None and fin < momento:
                saltos[_SALTO_VENCIDA] += 1
                continue
            estado_ventana = "activa" if inicio is None or inicio <= momento else "pendiente"
            ofertas.append(
                _oferta(
                    plataforma=plataforma,  # type: ignore[arg-type]
                    fuente=FUENTE_LISTINGS,
                    promo_ref="PRICE_DISCOUNT",
                    clave=clave_oferta(plataforma, None, inicio),  # type: ignore[arg-type]
                    tipo_codigo="PRICE_DISCOUNT",
                    nombre=None,
                    inicio=inicio,
                    fin=fin,
                    externo=seller_sku,
                    listing_id=listings.por_sku.get(seller_sku),
                    estado=estado_ventana,
                    precio_lista=lista,
                    precio_promo=promo,
                    descuento=_descuento_pct(lista, promo),
                    ref_plataforma=None,
                    crudo={
                        "descuento_estado": estado,
                        "our_price": str(our_price) if our_price is not None else None,
                        "our_price_currency": our_price_currency,
                        "ventana": ventana,
                    },
                )
            )
    return ofertas, saltos


def _ultima_corrida_ok(conn: psycopg.Connection, source: str) -> dt.datetime | None:
    fila = conn.execute(_SQL_ULTIMA_OK, (source,)).fetchone()
    if fila is None or fila[0] is None:
        return None
    valor = fila[0]
    return valor if isinstance(valor, dt.datetime) else None


def ingesta_promos(
    conn: psycopg.Connection,
    plataforma: str,
    *,
    cliente: object | None = None,
    transport: httpx.BaseTransport | None = None,
    dormir: Callable[[float], None] = time.sleep,
    reloj: Callable[[], float] = time.monotonic,
    ahora: dt.datetime | None = None,
) -> ResultadoPromos:
    """Una corrida completa de Amazon (`ok=false` sin filas si falla).

    La lectura de Listings se comprueba ANTES de llamar a Promotions API: si
    tiene mas de 36 h no se gasta cuota en la nube y la corrida queda sellada
    `ok=false` con el motivo. La red corre fuera de toda transaccion; despues
    se inserta el lote y se sella `ingest_run` en transacciones cortas.
    """
    if plataforma not in PLATAFORMAS:
        raise ValueError(
            f"plataforma {plataforma!r} no soportada por la ingesta de Amazon"
            f" (P4 lee {PLATAFORMAS!r})"
        )
    momento = ahora or dt.datetime.now(dt.UTC)
    if momento.tzinfo is None or momento.utcoffset() is None:
        raise ValueError("ahora debe ser tz-aware (UTC)")
    source = f"promos_{plataforma}"
    with conn.transaction():
        run_id = abrir_run(conn, source, platform=plataforma)

    plazo = Plazo(PLAZO_CORRIDA_S, reloj)

    def dormir_en_plazo(espera: float) -> None:
        _exigir_plazo(plazo, espera)
        dormir(espera)

    cubo = CuboTasa(
        sleep=dormir_en_plazo,
        clock=reloj,
        capacidad=PROMOCIONES_BURST,
        tasa=PROMOCIONES_TASA,
    )
    # PROMOCIONES 02 C: el cliente se crea DENTRO del `try` que sella la
    # corrida. Si faltan credenciales (`SpapiAuthError`), la corrida queda
    # `ok=false` con su motivo y `__main__` devuelve 1, igual que un 401/403.
    lector = None
    try:
        try:
            if cliente is None:
                cliente = SpapiClient(transport=transport, sleep=dormir_en_plazo)
        except SpapiAuthError as exc:
            raise PromosAmazonError(
                f"credenciales de SP-API rechazadas: {scrub(str(exc))}"
            ) from None
        lector = LectorAmazon(cliente, cubo=cubo, dormir=dormir_en_plazo, plazo=plazo)
        with conn.transaction():
            ultima = conn.execute(_SQL_EDAD_LISTA, (plataforma,)).fetchone()
            _exigir_listings_frescos(ultima[0] if ultima else None, momento)
            corte = momento - dt.timedelta(hours=HORAS_LISTINGS)
            filas_listings = conn.execute(_SQL_ULTIMA_LISTA, (plataforma, corte)).fetchall()
            listings = _listings_de(conn, plataforma)
            update_after = _ultima_corrida_ok(conn, source)
        lectura = lector.leer(plataforma, update_after=update_after, listings=listings)
        proyeccion, saltos_listings = _proyectar_listings(
            list(filas_listings),
            plataforma=plataforma,
            momento=momento,
            listings=listings,
        )
        saltos = lectura.saltos + saltos_listings
        with conn.transaction():
            escritos, duplicadas = store.insertar(
                conn,
                lectura.ofertas + proyeccion,
                run_id=run_id,
                observed_at=momento,
            )
            # Las filas absorbidas por `ON CONFLICT DO NOTHING` no se pierden en
            # silencio: cuentan en `rows_skipped` con su motivo (Regla 3/10).
            saltos["duplicada"] += duplicadas
            omitidos = sum(saltos.values())
            sellar_run(
                conn,
                run_id,
                ok=True,
                rows_written=escritos,
                rows_skipped=omitidos,
                skip_reason=formato_skip_reason(saltos),
                llamadas=lector.llamadas,
            )
    except PromosAmazonError as exc:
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
    # PROMOCIONES 01 P7: la foto recien escrita juzga las acciones del precio
    # rebajado. Corre DESPUES de sellar la corrida y no puede tumbar una
    # ingesta exitosa; `tx_durable` deja el sello visible aun con
    # `autocommit=False`. Si falla, la siguiente lectura lo reintenta.
    try:
        cerrar_acciones_amazon_por_observacion(conn, run_id, ahora=momento)
    except Exception as exc:  # noqa: BLE001 - el cierre nunca invalida la foto
        logger.warning(
            "promos_amazon: el cierre por observacion fallo (%s): %s",
            type(exc).__name__,
            scrub(str(exc)),
        )
    return ResultadoPromos(
        run_id=run_id,
        ok=True,
        escritos=escritos,
        omitidos=omitidos,
        llamadas=lectura.llamadas,
        skip_reason=formato_skip_reason(saltos),
    )


__all__ = [
    "ESTADOS_ABIERTOS",
    "ESTADOS_CERRADOS",
    "FUENTE_PROMOCIONES",
    "FUENTE_LISTINGS",
    "HORAS_LISTINGS",
    "LectorAmazon",
    "PLATAFORMAS",
    "PROMOCIONES_TASA",
    "PromosAmazonError",
    "ResultadoPromos",
    "ingesta_promos",
]
