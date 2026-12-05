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

Tabla de respuestas (completa, nunca levanta por un estado HTTP: el llamador
sella con el acuse):

| Respuesta              | Estado devuelto      |
|------------------------|----------------------|
| 2xx                    | aceptada             |
| 400, 404, 409, otro 4xx| rechazada            |
| 401 / 403              | rechazada, sin reintento |
| 429                    | un reintento honrando Retry-After; si repite, rechazada con motivo |
| 5xx o timeout          | enviada_sin_acuse, sin reintento |
| cualquier otra         | enviada_sin_acuse    |
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

import httpx

from app.http_base import parse_retry_after_finito, validar_ruta_relativa
from app.meli.client import MELI_BASE, MeliCredentials, ReputacionError
from app.promos.modelo import TEXTO_TIPO_NO_APLICABLE, tipo_de
from app.redaction import install_scrub_filter, scrub

__all__ = [
    "AcusePromo",
    "MeliPromoWriteClient",
    "ModoPromoNoPermitido",
    "validar_item_promo",
]

logger = logging.getLogger(__name__)
install_scrub_filter(logger)

EstadoAcusePromo = Literal["aceptada", "rechazada", "enviada_sin_acuse"]

_MODO_LIVE = "live"
_MODOS_SALIR = ("off", "live")
_ITEM_ID = re.compile(r"^MLM\d+$")
_PROMO_ID = re.compile(r"^[A-Za-z0-9_-]+$")
_PROMO_TIPO = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")
_MAX_PRECIO = Decimal(10) ** 10
_ESPERA_429_DEFAULT = 1.0
_ESPERA_429_MAX = 60.0


class ModoPromoNoPermitido(ReputacionError):
    """La operacion no se abre con el modo pedido (fail-closed)."""


@dataclass(frozen=True)
class AcusePromo:
    """Respuesta de la plataforma a una accion, ya saneada."""

    estado: EstadoAcusePromo
    codigo: str | None
    motivo: str | None
    cuerpo: Mapping[str, object]
    estado_http: int | None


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


def _texto_precio(precio: Decimal) -> str:
    """Centavos exactos como literal (el JSON lleva numero, nunca float)."""
    if not isinstance(precio, Decimal) or not precio.is_finite():
        raise ValueError(f"precio invalido: {precio!r}")
    if precio <= 0 or abs(precio) >= _MAX_PRECIO:
        raise ValueError(f"precio fuera de rango: {precio!r}")
    if precio != precio.quantize(Decimal("0.01")):
        raise ValueError(f"precio excede centavos: {precio!r}")
    return format(precio, ".2f")


def _cuerpo_aceptar(precio: Decimal, promotion_id: str, promotion_type: str) -> bytes:
    """El cuerpo sellado de S5: `deal_price` numerico y las dos llaves de texto."""
    return (
        "{"
        f'"deal_price": {_texto_precio(precio)}, '
        f'"promotion_id": {json.dumps(promotion_id)}, '
        f'"promotion_type": {json.dumps(promotion_type)}'
        "}"
    ).encode()


def _saneado(valor: object) -> object:
    """JSON seguro para `acuse`: sin NUL, sin secretos y sin `float` (Regla 4)."""
    if isinstance(valor, str):
        return scrub(valor).replace("\x00", "")
    if isinstance(valor, Decimal):
        return format(valor, "f")
    if valor is None or isinstance(valor, bool):
        return valor
    if isinstance(valor, int):
        return valor
    if isinstance(valor, float):
        return str(Decimal(str(valor)))
    if isinstance(valor, dict):
        return {str(clave): _saneado(item) for clave, item in valor.items()}
    if isinstance(valor, (list, tuple)):
        return [_saneado(item) for item in valor]
    return scrub(str(valor))


def _cuerpo_respuesta(resp: httpx.Response) -> Mapping[str, object]:
    """Cuerpo JSON saneado; vacio o ilegible se ve como `_texto`."""
    try:
        datos = json.loads(resp.text, parse_float=Decimal)
    except (ValueError, TypeError):
        texto = scrub(resp.text or "")
        return {"_texto": texto}
    saneado = _saneado(datos)
    if isinstance(saneado, dict):
        return saneado
    return {"_valor": saneado}


def _espera_retry_after(resp: httpx.Response) -> float:
    segundos = parse_retry_after_finito(
        resp.headers.get("Retry-After"), techo=_ESPERA_429_MAX, ahora_ts=time.time()
    )
    return _ESPERA_429_DEFAULT if segundos is None else segundos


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
                except httpx.TimeoutException as exc:
                    logger.info("%s %s timeout (%s)", metodo, ruta, type(exc).__name__)
                    return AcusePromo(
                        estado="enviada_sin_acuse",
                        codigo=f"{metodo} {ruta} timeout",
                        motivo="la plataforma no respondio a tiempo",
                        cuerpo={},
                        estado_http=None,
                    )
                except httpx.HTTPError as exc:
                    logger.info("%s %s red (%s)", metodo, ruta, type(exc).__name__)
                    return AcusePromo(
                        estado="enviada_sin_acuse",
                        codigo=f"{metodo} {ruta} red",
                        motivo="fallo de red antes de un acuse",
                        cuerpo={},
                        estado_http=None,
                    )
                if resp.status_code == 429 and reintentos < 1:
                    reintentos += 1
                    self._sleep(_espera_retry_after(resp))
                    continue
                return self._acuse(resp, metodo, ruta, reintento_429=reintentos > 0)

    @staticmethod
    def _acuse(resp: httpx.Response, metodo: str, ruta: str, *, reintento_429: bool) -> AcusePromo:
        codigo = f"{metodo} {ruta} {resp.status_code}"
        cuerpo = _cuerpo_respuesta(resp)
        if 200 <= resp.status_code < 300:
            return AcusePromo(
                estado="aceptada",
                codigo=None,
                motivo=None,
                cuerpo=cuerpo,
                estado_http=resp.status_code,
            )
        if resp.status_code in (401, 403):
            return AcusePromo(
                estado="rechazada",
                codigo=codigo,
                motivo=(
                    "acceso rechazado: pase del bridge vencido o sin permiso"
                    if resp.status_code == 401
                    else "acceso rechazado: la cuenta no tiene permiso"
                ),
                cuerpo=cuerpo,
                estado_http=resp.status_code,
            )
        if resp.status_code == 429:
            motivo = (
                "la plataforma sigue limitando el ritmo tras un reintento"
                if reintento_429
                else "la plataforma limito el ritmo"
            )
            return AcusePromo(
                estado="rechazada",
                codigo=codigo,
                motivo=motivo,
                cuerpo=cuerpo,
                estado_http=resp.status_code,
            )
        if 400 <= resp.status_code < 500:
            return AcusePromo(
                estado="rechazada",
                codigo=codigo,
                motivo="la plataforma rechazo la accion",
                cuerpo=cuerpo,
                estado_http=resp.status_code,
            )
        if resp.status_code >= 500:
            return AcusePromo(
                estado="enviada_sin_acuse",
                codigo=codigo,
                motivo="la plataforma fallo al responder (5xx)",
                cuerpo=cuerpo,
                estado_http=resp.status_code,
            )
        return AcusePromo(
            estado="enviada_sin_acuse",
            codigo=codigo,
            motivo="respuesta fuera de la tabla",
            cuerpo=cuerpo,
            estado_http=resp.status_code,
        )
