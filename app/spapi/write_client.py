"""Cliente de escritura SP-API (REPRICING 01, A.3): la unica puerta de PATCH.

Compone un `SpapiClient` solo para el token (patron D5 de
`ProductFeesClient`: `_acceso()` + `invalidar_token()`) y hace su propio
HTTP. No hereda de `SpapiClient`, no usa `cliente_compartido`, no se
cachea: una instancia por operacion, con `platform` en vocabulario
cerrado y `seller_id` sellado a la instancia desde `VENDEDORES_PROPIOS`
(ningun metodo acepta otro).

Modos (PROMOCIONES 01 P7, permiso de reversa): `modo_confirmado == "live"`
abre la escritura completa; `modo_confirmado == "off"` solo acepta la
REVERSA del precio rebajado de Amazon: un unico `op: "merge"` sobre
`/attributes/purchasable_offer` cuyo unico contenido no-selector sea
`"discounted_price": None`. Cualquier otro cuerpo, o cualquier otro modo,
se rechaza con `MutationNotAllowedError` ANTES de tocar la red (Regla 7:
la reversa existe y funciona con el interruptor apagado).

Reintentos (nunca un loop): 401 -> un refresh forzado y un reintento;
429 -> un reintento honrando `Retry-After`; 5xx y error de red -> sin
reintento (una escritura repetida a ciegas es peor que un `error`).
Devuelve la respuesta tal cual (incluso 4xx/5xx): el llamador
(`app/spapi/precio_write.py`) sella `enviado | error`.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from decimal import Decimal

import httpx

from app.http_base import parse_retry_after_finito, validar_ruta_relativa
from app.spapi.client import (
    ESPERA_429_DEFAULT,
    ESPERA_429_MAX,
    MERCADOS,
    SP_API_BASE,
    VENDEDORES_PROPIOS,
    SpapiClient,
    SpapiError,
    SpapiNoPermitida,
    construir_ruta_listings,
)

PLATAFORMAS_ESCRITURA = frozenset(MERCADOS)
MODO_CONFIRMADO_LIVE = "live"
MODO_CONFIRMADO_OFF = "off"
MODOS_CONFIRMADOS = (MODO_CONFIRMADO_LIVE, MODO_CONFIRMADO_OFF)

# El unico contenido que se permite fuera de `live`: la reversa de la Regla 7
# (PROMOCIONES 01 P7). Los selectores identifican la oferta; el unico
# sub-atributo es `discounted_price` y tiene que ir en `None`.
_SELECTORES_REVERSA = frozenset({"marketplace_id", "currency", "audience"})
_LLAVES_PATCH = frozenset({"op", "path", "value"})
_RUTA_REVERSA = "/attributes/purchasable_offer"


class MutationNotAllowedError(SpapiError):
    """El cliente de escritura no se abre por defecto (fail-closed)."""


def validar_patch_listings(path: str, seller_id: str, sku: str) -> str:
    """Valida el unico PATCH permitido (falla antes de red).

    Mismas defensas que `validar_post_fees`: ruta relativa con `/`
    inicial, sin `://`, `?`, `#`, `%2f` ni `..`; prefijo exacto
    `/listings/2021-08-01/items/`; `seller_id` en `VENDEDORES_PROPIOS`;
    segmento del SKU exacto (percent-encoding completo). El verbo no se
    valida aqui: es estructural (el unico metodo publico manda PATCH).
    """
    validar_ruta_relativa(
        path,
        error_cls=SpapiNoPermitida,
        etiqueta="path listings",
        prohibir_query=True,
        prohibir_percent_barra=True,
    )
    if seller_id not in VENDEDORES_PROPIOS.values():
        raise SpapiNoPermitida(f"seller_id fuera de VENDEDORES_PROPIOS: {seller_id!r}")
    esperada = construir_ruta_listings(seller_id, sku)
    if path != esperada:
        raise SpapiNoPermitida(f"PATCH fuera de allowlist: {path}")
    return path


def _exigir_cuerpo_serializable(cuerpo, ruta: str = "$") -> None:
    """El cuerpo llega serializable a la red: ni `Decimal` ni `float` en
    ningun nivel (los importes van como `str`, patron `_decimal_a_json_number`
    de `estimacion_fees`; el encoder estandar los deformaria o reventaria)."""
    if isinstance(cuerpo, (Decimal, float)):
        raise ValueError(f"cuerpo no serializable en {ruta}: {type(cuerpo).__name__}")
    if isinstance(cuerpo, dict):
        for clave, valor in cuerpo.items():
            _exigir_cuerpo_serializable(valor, f"{ruta}.{clave}")
    elif isinstance(cuerpo, (list, tuple)):
        for i, valor in enumerate(cuerpo):
            _exigir_cuerpo_serializable(valor, f"{ruta}[{i}]")


def _es_merge_de_reversa(cuerpo: object) -> bool:
    """La unica escritura abierta fuera de `live` (PROMOCIONES 01 P7).

    Un solo PATCH `merge` sobre `/attributes/purchasable_offer`; cada entrada
    lleva los tres selectores y, como unico contenido no-selector,
    `discounted_price: None`. Un `replace`, un `op` distinto, otro `path` o un
    `discounted_price` con valor no pasan.
    """
    if not isinstance(cuerpo, dict):
        return False
    if set(cuerpo) - {"productType", "patches"}:
        return False
    patches = cuerpo.get("patches")
    if not isinstance(patches, list) or len(patches) != 1:
        return False
    patch = patches[0]
    if not isinstance(patch, dict) or set(patch) != _LLAVES_PATCH:
        return False
    if patch.get("op") != "merge" or patch.get("path") != _RUTA_REVERSA:
        return False
    value = patch.get("value")
    if not isinstance(value, list) or not value:
        return False
    for entrada in value:
        if not isinstance(entrada, dict):
            return False
        if set(entrada) - (_SELECTORES_REVERSA | {"discounted_price"}):
            return False
        if not set(entrada) >= _SELECTORES_REVERSA:
            return False
        if "discounted_price" not in entrada or entrada["discounted_price"] is not None:
            return False
    return True


def _espera_retry_after(resp: httpx.Response) -> float:
    segundos = parse_retry_after_finito(
        resp.headers.get("Retry-After"), techo=ESPERA_429_MAX, ahora_ts=time.time()
    )
    return ESPERA_429_DEFAULT if segundos is None else segundos


class SpapiWriteClient:
    """PATCH a Listings Items con scope sellado a la instancia."""

    def __init__(
        self,
        *,
        platform: str,
        modo_confirmado: str,
        lector: SpapiClient,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        timeout: float = 30.0,
    ) -> None:
        if platform not in PLATAFORMAS_ESCRITURA:
            raise ValueError(
                f"platform invalida: {platform!r} "
                f"(vocabulario cerrado: {sorted(PLATAFORMAS_ESCRITURA)})"
            )
        if modo_confirmado not in MODOS_CONFIRMADOS:
            raise MutationNotAllowedError(
                f"modo_confirmado={modo_confirmado!r}: el cliente de escritura "
                f"SOLO se construye en {MODOS_CONFIRMADOS} (fuera de 'live' solo "
                "se abre la reversa del precio rebajado de Amazon)"
            )
        logging.getLogger("httpx").setLevel(logging.WARNING)
        logging.getLogger("httpcore").setLevel(logging.WARNING)
        self._platform = platform
        self._modo = modo_confirmado
        self._seller_id = VENDEDORES_PROPIOS[MERCADOS[platform]]
        self._lector = lector
        self._transport = transport
        self._sleep = sleep
        self._timeout = timeout

    @property
    def seller_id(self) -> str:
        """Seller sellado a la instancia (solo lectura, r1-A7a)."""
        return self._seller_id

    @property
    def platform(self) -> str:
        """Mercado del escritor (solo lectura, r5-L1): quien llama lo
        coteja con la platform de la fila antes de escribir."""
        return self._platform

    def patch_listing(self, sku: str, cuerpo: dict) -> httpx.Response:
        """PATCH al item del seller sellado + SKU. Falla antes de red si la
        ruta no es la allowlist. 401/429: un reintento; lo demas, tal cual.
        El mercado va en el query `marketplaceIds` (obligatorio en Listings
        Items 2021-08-01): la ruta sigue sin `?`, el query va aparte."""
        ruta = validar_patch_listings(
            construir_ruta_listings(self._seller_id, sku), self._seller_id, sku
        )
        _exigir_cuerpo_serializable(cuerpo)
        if self._modo != MODO_CONFIRMADO_LIVE and not _es_merge_de_reversa(cuerpo):
            raise MutationNotAllowedError(
                f"modo_confirmado={self._modo!r}: fuera de 'live' el unico PATCH "
                "abierto es la reversa (merge con discounted_price=None)"
            )
        url = f"{SP_API_BASE}{ruta}"
        query = {"marketplaceIds": MERCADOS[self._platform]}
        token = self._lector.token_acceso()
        forzados = 0
        reintentos = 0
        with httpx.Client(transport=self._transport, timeout=self._timeout) as client:
            while True:
                resp = client.patch(
                    url, params=query, json=cuerpo, headers={"x-amz-access-token": token}
                )
                if resp.status_code == 401 and forzados < 1:
                    forzados += 1
                    token = self._lector.token_acceso(forzar=True, rechazado=token)
                    continue
                if resp.status_code == 429 and reintentos < 1:
                    reintentos += 1
                    self._sleep(_espera_retry_after(resp))
                    continue
                return resp
