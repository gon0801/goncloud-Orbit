"""Puerta sellada de escritura de promociones de Mercado Libre (PROMOCIONES 01 P6).

Espejo de `app/meli/write_client.py`: NO hereda de `ClienteMeli` (que sigue
GET-only) y hace su propio HTTP. Nunca lee credenciales (vienen inyectadas ni
cachea nada: una instancia por operacion.

Contrato SELLADO por la sonda S5 (2026-12-05,
`docs/evidencia/promociones-01/sonda-meli-escritura.out.txt`):

- Aceptar: `POST /seller-promotions/items/{id}` con `app_version=v2` en la
  query y el cuerpo `{"deal_price": <numero>, "promotion_id": "...",
  "promotion_type": "..."}` -> 201 (2xx = aceptada).
- Salir: `DELETE /seller-promotions/items/{id}` con `promotion_type`,
  `promotion_id` y `app_version=v2` en `params=` (la ruta sigue con
  `prohibir_query=True`) -> 200 con cuerpo vacio.
- `/marketplace/seller-promotions/...` da 403 y NO se usa.

Permisos por operacion (seccion 8 del diseno): "aceptar" exige `live`; "salir"
es la reversa de la Regla 7 y funciona en `off` y en `live`.

Nunca levanta por un estado HTTP: el llamador sella con el acuse, cuya tabla
vive en `app/promos/acuse.py`. Aqui solo el reintento unico ante 429,
honrando Retry-After.
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Callable, Mapping
from decimal import Decimal

import httpx

from app.http_base import espera_429 as _espera_retry_after
from app.http_base import texto_precio, validar_ruta_relativa
from app.meli.client import MELI_BASE, MeliCredentials, ReputacionError
from app.promos.acuse import AcusePromo, ReglasAcuse, acuse_de_respuesta, acuse_sin_respuesta
from app.promos.modelo import TEXTO_TIPO_NO_APLICABLE, tipo_de
from app.redaction import install_scrub_filter

__all__ = [
    "AcusePromo",
    "MeliPromoWriteClient",
    "ModoPromoNoPermitido",
    "validar_item_promo",
]

logger = logging.getLogger(__name__)
install_scrub_filter(logger)

_MODO_LIVE = "live"
_MODOS_SALIR = ("off", "live")
_ITEM_ID = re.compile(r"^MLM\d+$")
_PROMO_ID = re.compile(r"^[A-Za-z0-9_-]+$")
_PROMO_TIPO = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")


class ModoPromoNoPermitido(ReputacionError):
    """La operacion no se abre con el modo pedido (fail-closed)."""


_REGLAS = ReglasAcuse(
    sin_tiempo="la plataforma no respondió a tiempo",
    sin_red="falló la red antes de recibir respuesta",
    sin_permiso_401="acceso rechazado: pase del bridge vencido o sin permiso",
    sin_permiso_403="acceso rechazado: la cuenta no tiene permiso",
    limite_429="la plataforma sigue limitando el ritmo tras un reintento",
    fallo_5xx="la plataforma falló al responder",
    no_reconocida="la plataforma respondió algo que Orbit no reconoce",
    rechazo_2xx=lambda _resp, _cuerpo: None,
    motivo_4xx=lambda _cuerpo: "la plataforma rechazó la acción",
)


def validar_item_promo(item_id: str) -> str:
    """Id de publicacion del vendedor MX: `MLM<digitos>` exacto."""
    if not isinstance(item_id, str) or not _ITEM_ID.match(item_id):
        raise ValueError(f"item_id invalido para promociones: {item_id!r}")
    return item_id


def _validar_promo(promotion_id: str, promotion_type: str) -> tuple[str, str]:
    if not isinstance(promotion_id, str) or not _PROMO_ID.match(promotion_id):
        raise ValueError(f"promotion_id invalido: {promotion_id!r}")
    if not isinstance(promotion_type, str) or not _PROMO_TIPO.match(promotion_type):
        raise ValueError(f"promotion_type invalido: {promotion_type!r}")
    return promotion_id, promotion_type


def _exigir_tipo_aplicable(promotion_type: str) -> None:
    """Solo los tipos con `se_puede_aplicar` llegan a la red (PROMOCIONES 02 A2)."""
    if not tipo_de("meli", promotion_type).se_puede_aplicar:
        raise ValueError(TEXTO_TIPO_NO_APLICABLE)


def _cuerpo_aceptar(precio: Decimal, promotion_id: str, promotion_type: str) -> bytes:
    """El cuerpo sellado de S5: `deal_price` numerico y las dos llaves de texto."""
    return (
        "{"
        f'"deal_price": {texto_precio(precio)}, '
        f'"promotion_id": {json.dumps(promotion_id)}, '
        f'"promotion_type": {json.dumps(promotion_type)}'
        "}"
    ).encode()


class MeliPromoWriteClient:
    """POST de aceptacion y DELETE de salida, con el permiso por operacion."""

    def __init__(
        self,
        *,
        creds: MeliCredentials,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        timeout: float = 30.0,
    ) -> None:
        logging.getLogger("httpx").setLevel(logging.WARNING)
        logging.getLogger("httpcore").setLevel(logging.WARNING)
        self._creds = creds
        self._transport = transport
        self._sleep = sleep
        self._timeout = timeout

    def close(self) -> None:
        """Sin estado que cerrar (el HTTP se abre por llamada)."""

    def aceptar(
        self,
        item_id: str,
        promotion_id: str,
        promotion_type: str,
        precio: Decimal,
        modo: str,
    ) -> AcusePromo:
        """POST de aceptacion; exige `live` antes de tocar la red."""
        if modo != _MODO_LIVE:
            raise ModoPromoNoPermitido(
                f'modo={modo!r}: "aceptar" SOLO se abre en {_MODO_LIVE!r} (fail-closed)'
            )
        validar_item_promo(item_id)
        promotion_id, promotion_type = _validar_promo(promotion_id, promotion_type)
        _exigir_tipo_aplicable(promotion_type)
        ruta = f"/seller-promotions/items/{item_id}"
        validar_ruta_relativa(ruta, error_cls=ValueError, etiqueta="ruta MeLi promociones")
        cuerpo = _cuerpo_aceptar(precio, promotion_id, promotion_type)
        return self._enviar(
            "POST",
            ruta,
            params={"app_version": "v2"},
            content=cuerpo,
            content_type="application/json",
        )

    def salir(
        self,
        item_id: str,
        promotion_id: str,
        promotion_type: str,
        modo: str,
    ) -> AcusePromo:
        """DELETE de salida; funciona en `off` y en `live` (Regla 7)."""
        if modo not in _MODOS_SALIR:
            raise ValueError(f"modo invalido para salir: {modo!r}")
        validar_item_promo(item_id)
        promotion_id, promotion_type = _validar_promo(promotion_id, promotion_type)
        _exigir_tipo_aplicable(promotion_type)
        ruta = f"/seller-promotions/items/{item_id}"
        # La query viaja por `params=`; la ruta misma no admite query.
        validar_ruta_relativa(
            ruta,
            error_cls=ValueError,
            etiqueta="ruta MeLi promociones",
            prohibir_query=True,
        )
        return self._enviar(
            "DELETE",
            ruta,
            params={
                "promotion_type": promotion_type,
                "promotion_id": promotion_id,
                "app_version": "v2",
            },
        )

    def _enviar(
        self,
        metodo: str,
        ruta: str,
        *,
        params: Mapping[str, str],
        content: bytes | None = None,
        content_type: str | None = None,
    ) -> AcusePromo:
        headers = {"Authorization": "Bearer " + self._creds.access_token}
        if content_type is not None:
            headers["Content-Type"] = content_type
        operacion = f"{metodo} {ruta}"
        reintentos = 0
        with httpx.Client(
            base_url=MELI_BASE, transport=self._transport, timeout=self._timeout
        ) as client:
            while True:
                try:
                    if metodo == "POST":
                        resp = client.post(ruta, params=params, content=content, headers=headers)
                    elif metodo == "DELETE":
                        resp = client.delete(ruta, params=params, headers=headers)
                    else:  # pragma: no cover - el cliente solo expone estos dos verbos
                        raise ValueError(f"metodo no soportado en la puerta: {metodo!r}")
                except httpx.HTTPError as exc:
                    causa = "timeout" if isinstance(exc, httpx.TimeoutException) else "red"
                    logger.info("%s %s (%s)", operacion, causa, type(exc).__name__)
                    return acuse_sin_respuesta(exc, operacion=operacion, reglas=_REGLAS)
                if resp.status_code == 429 and reintentos < 1:
                    reintentos += 1
                    self._sleep(_espera_retry_after(resp))
                    continue
                return acuse_de_respuesta(resp, operacion=operacion, reglas=_REGLAS)
