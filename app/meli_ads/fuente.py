"""Fuente de solo lectura de Mercado Libre Product Ads v2 (MELI ADS 01, M2).

Reutiliza `app.meli.client.ClienteMeli`, que por construccion solo habla `GET`
y jamas renueva el token (lo renueva el cron del bridge). Aqui vive lo que el
cliente no cubre:

- `advertiser_id` de MLM via `/advertising/advertisers?product_id=PADS`.
- Paginacion COMPLETA de `campaigns/search` y `ads/search`
  (`aggregation_type=ITEM`); una paginacion truncada aborta la corrida.
- Backoff `max(Retry-After, 2^k)` con tope de 90 s en timeout/429/5xx.
- `401`/`403` fail-closed: no se reintenta y no se marca nada como ausente.
- `400` no es transitorio: fail-closed sin reintentar (un `metrics` invalido o
  ausente jamas cambia de resultado reintentando).
- `campaigns/search` y `ads/search` viajan SIEMPRE con `metrics=` con los
  nombres exactos que acepta Product Ads v2 (`METRICAS_PRODUCT_ADS`), medidos
  en produccion el 2026-11-27/26 contra el advertiser 103273: sin `metrics=`
  `ads/search` responde 400 y `campaigns/search` omite `cost`.
- `permalink` estricto: solo `https://` en `mercadolibre.com.mx` o un
  subdominio suyo; cualquier otro valor queda `None` (nunca se enlaza).

La version del API viaja como parametro `api-version` porque `ClienteMeli`
sella sus cabeceras (solo Authorization) y es el cliente canonico de MeLi.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from urllib.parse import urlsplit

from app.meli.client import PaseVencidoError, ReputacionError

SITIO = "MLM"
RUTA_ADVERTISERS = "/advertising/advertisers"
API_VERSION = 2
LIMITE_PAGINA = 50
MAX_PAGINAS = 200
MAX_INTENTOS = 5
TOPE_ESPERA_S = 90.0
HOST_PERMALINK = "mercadolibre.com.mx"

# Conjunto EXACTO de metricas que Product Ads v2 acepta en `metrics=`. Se
# confirmo por GET real en produccion (2026-11-27/26, advertiser 103273):
# - `direct_units` / `indirect_units` NO existen: HTTP 400.
# - Los nombres reales son `direct_units_quantity` / `indirect_units_quantity`.
# - `sov` y `organic_units_quantity` se aceptan en `campaigns` y en `ads`.
# - `ads/search` con `aggregation_type=ITEM` sin `metrics` responde 400
#   ("The [metrics] field is required if you request aggregation") y
#   `campaigns/search` sin `metrics` responde 200 pero omite `cost`.
METRICAS_PRODUCT_ADS = (
    "cost",
    "direct_amount",
    "indirect_amount",
    "total_amount",
    "clicks",
    "prints",
    "units_quantity",
    "organic_units_quantity",
    "sov",
    "direct_units_quantity",
    "indirect_units_quantity",
)
_METRICAS_PARAM = ",".join(METRICAS_PRODUCT_ADS)


class FuenteMeliAdsError(Exception):
    """Fallo de la fuente de Product Ads. El mensaje nunca lleva secretos."""


def permalink_valido(valor: object) -> str | None:
    """`https://mercadolibre.com.mx/...` o subdominio; cualquier otro, None."""
    if not isinstance(valor, str):
        return None
    texto = valor.strip()
    if not texto:
        return None
    partes = urlsplit(texto)
    if partes.scheme != "https" or not partes.hostname:
        return None
    host = partes.hostname.lower()
    if host != HOST_PERMALINK and not host.endswith(f".{HOST_PERMALINK}"):
        return None
    return texto


def _id_mlm(datos: dict) -> str:
    """Resuelve el `advertiser_id` de MLM; sin MLM en la respuesta, aborta."""
    crudos = datos.get("advertisers")
    if not isinstance(crudos, list):
        crudos = datos.get("results")
    if not isinstance(crudos, list):
        raise FuenteMeliAdsError("advertisers?product_id=PADS no trae la lista de anunciantes")
    for entrada in crudos:
        if not isinstance(entrada, dict):
            continue
        sitio = entrada.get("site_id") or entrada.get("site") or entrada.get("siteId")
        if not isinstance(sitio, str) or sitio.strip().upper() != SITIO:
            continue
        crudo_id = entrada.get("advertiser_id") or entrada.get("id")
        if isinstance(crudo_id, bool) or crudo_id is None:
            continue
        texto = str(crudo_id).strip()
        if texto:
            return texto
    raise FuenteMeliAdsError(
        "advertisers?product_id=PADS no trae MLM: no se puede leer Product Ads (fail-closed)"
    )


def _total_pagina(datos: dict) -> int | None:
    paging = datos.get("paging")
    if not isinstance(paging, dict):
        return None
    total = paging.get("total")
    if isinstance(total, bool) or not isinstance(total, int) or total < 0:
        return None
    return total


class FuenteMeliAds:
    """Lectura paginada de Product Ads con backoff y fail-closed por estado."""

    def __init__(
        self,
        cliente: object,
        *,
        sitio: str = SITIO,
        dormir: Callable[[float], None] = time.sleep,
        max_intentos: int = MAX_INTENTOS,
        tope_espera: float = TOPE_ESPERA_S,
        max_paginas: int = MAX_PAGINAS,
    ) -> None:
        self._cliente = cliente
        self._sitio = sitio
        self._dormir = dormir
        self._max_intentos = max_intentos
        self._tope_espera = tope_espera
        self._max_paginas = max_paginas
        self._advertiser_id: str | None = None

    def _get(self, path: str, params: dict) -> dict:
        """GET con backoff acotado; 400/401/403 o agotamiento -> error sin parciales."""
        for intento in range(self._max_intentos):
            try:
                datos, _ = self._cliente.get(path, params)  # type: ignore[attr-defined]
                return datos
            except PaseVencidoError:
                raise FuenteMeliAdsError(
                    "Product Ads: 401 (pase del bridge vencido); fail-closed sin reintentar"
                ) from None
            except ReputacionError as exc:
                estado = getattr(self._cliente, "ultimo_estado", None)
                if estado in (401, 403):
                    raise FuenteMeliAdsError(
                        f"Product Ads: acceso rechazado ({estado}) en {path};"
                        " fail-closed sin reintentar"
                    ) from None
                if estado == 400:
                    # Peticion mal formada (p. ej. `metrics` ausente): reintentar
                    # cinco veces solo retrasa el mismo 400. Fail-closed ya.
                    raise FuenteMeliAdsError(
                        f"Product Ads: peticion rechazada (400) en {path};"
                        f" fail-closed sin reintentar: {exc}"
                    ) from None
                if intento + 1 >= self._max_intentos:
                    raise FuenteMeliAdsError(
                        f"Product Ads: agotados {self._max_intentos} intentos en {path}"
                        f" (ultimo estado {estado}): {exc}"
                    ) from None
                retry_after = getattr(self._cliente, "ultimo_retry_after", None)
                espera = max(
                    float(retry_after) if retry_after is not None else 0.0,
                    float(2 ** (intento + 1)),
                )
                self._dormir(min(self._tope_espera, espera))
        raise FuenteMeliAdsError(f"Product Ads: sin respuesta en {path}")  # inalcanzable

    def _pagina(self, path: str, params: dict) -> list[dict]:
        """Pagina COMPLETA y COHERENTE; cualquier inconsistencia aborta la corrida.

        Un total que cambia entre paginas, mas resultados que el total o una
        identidad repetida significan que la foto se movio mientras se leia:
        aceptarla dejaria fuera una entidad activa y una corrida posterior la
        tomaria como retirada (una pausa se cerraria como aplicada sin serlo).
        """
        resultados: list[dict] = []
        vistos: set[str] = set()
        total: int | None = None
        for _ in range(self._max_paginas):
            datos = self._get(path, {**params, "limit": LIMITE_PAGINA, "offset": len(resultados)})
            crudos = datos.get("results")
            if not isinstance(crudos, list):
                raise FuenteMeliAdsError(f"Product Ads {path}: respuesta sin lista de resultados")
            if any(not isinstance(fila, dict) for fila in crudos):
                raise FuenteMeliAdsError(f"Product Ads {path}: resultado no-objeto")
            for fila in crudos:
                identidad = fila.get("item_id") or fila.get("id")
                if isinstance(identidad, bool) or identidad is None:
                    continue
                texto = str(identidad).strip()
                if not texto:
                    continue
                if texto in vistos:
                    raise FuenteMeliAdsError(
                        f"paginacion con identidad repetida en {path}: {texto}"
                    )
                vistos.add(texto)
            paginas_total = _total_pagina(datos)
            if paginas_total is None:
                raise FuenteMeliAdsError(
                    f"paginacion inconsistente en {path}: pagina sin total valido"
                )
            if total is None:
                total = paginas_total
            elif paginas_total != total:
                raise FuenteMeliAdsError(
                    f"paginacion inconsistente en {path}: el total paso de {total}"
                    f" a {paginas_total}"
                )
            resultados.extend(crudos)
            if total is not None:
                if len(resultados) > total:
                    raise FuenteMeliAdsError(
                        f"paginacion inconsistente en {path}: {len(resultados)} resultados"
                        f" sobre un total de {total}"
                    )
                if len(resultados) == total:
                    return resultados
            if not crudos:
                break
        raise FuenteMeliAdsError(
            f"paginacion truncada en {path}: {len(resultados)} de {total} resultados"
        )

    def advertiser_id(self) -> str:
        if self._advertiser_id is None:
            datos = self._get(RUTA_ADVERTISERS, {"product_id": "PADS", "api-version": 1})
            self._advertiser_id = _id_mlm(datos)
        return self._advertiser_id

    def _ruta(self, recurso: str) -> str:
        return (
            f"/advertising/{self._sitio}/advertisers/{self.advertiser_id()}"
            f"/product_ads/{recurso}/search"
        )

    def campanas(self, desde, hasta) -> list[dict]:
        """Campanas con sus metricas del rango `desde..hasta` (ambos cerrados).

        Sin `metrics=` la API responde 200 pero omite `cost`, y la conciliacion
        `SUM(anuncio) == SUM(campana)` quedaria en rojo por un cero inventado.
        """
        return self._pagina(
            self._ruta("campaigns"),
            {
                "api-version": API_VERSION,
                "date_from": desde.isoformat(),
                "date_to": hasta.isoformat(),
                "metrics": _METRICAS_PARAM,
            },
        )

    def anuncios(self, desde, hasta) -> list[dict]:
        """Publicaciones agregadas por ITEM con sus metricas del rango.

        `aggregation_type=ITEM` exige `metrics=`; sin el, HTTP 400.
        """
        return self._pagina(
            self._ruta("ads"),
            {
                "api-version": API_VERSION,
                "date_from": desde.isoformat(),
                "date_to": hasta.isoformat(),
                "aggregation_type": "ITEM",
                "metrics": _METRICAS_PARAM,
            },
        )
