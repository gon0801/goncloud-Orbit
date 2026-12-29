"""Escritura del precio rebajado de Amazon (PROMOCIONES 01 P7, bloque 7).

Contrato SELLADO por la sonda S7
(`docs/evidencia/promociones-01/sonda-amazon-merge.out.txt`):

- PATCH `/listings/2021-08-01/items/{sellerId}/{sku}?marketplaceIds=...` con
  `productType=PRODUCT`, `op=merge`, `path=/attributes/purchasable_offer` y
  los selectores obligatorios (`marketplace_id`, `currency`,
  `audience="ALL"`).
- Poner descuento: `discounted_price=[{"schedule": [{"start_at", "end_at",
  "value_with_tax": "767.90"}]}]`, con el importe como texto de 2 decimales
  (Regla 4: nunca `float`).
- Quitar descuento (Salir, Regla 7): el mismo `merge` con
  `"discounted_price": null`. Ese cuerpo es el unico que `SpapiWriteClient`
  acepta fuera de `live`.

Aceptacion: `_estado_aceptado` (2xx con `submissionId` y `status=ACCEPTED`).
Un 200 con `INVALID` queda `rechazada`; 4xx, `rechazada`; 5xx o timeout,
`enviada_sin_acuse` sin reintento. Este modulo no escribe en la base: el
protocolo (`promo_accion`) vive en `app/promos/libro.py`.

Antes del clic, `valida_clic_aceptar` rechaza las tres causas del diseno
(seccion 8): Listings ya dice `vigente_o_futuro`, hay un `aceptar` abierto del
mismo SKU, o la lectura de Listings tiene mas de 36 h.
"""

from __future__ import annotations

import datetime as dt
import json
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

import httpx
import psycopg

from app.redaction import scrub
from app.spapi.client import MERCADOS, SpapiClient
from app.spapi.precio_write import _estado_aceptado
from app.spapi.write_client import SpapiWriteClient, _exigir_cuerpo_serializable

__all__ = [
    "AcuseAmazon",
    "AceptarAbierto",
    "ListingsViejo",
    "ListingsVigente",
    "RechazoDeClic",
    "SkuDesconocido",
    "aceptar_abierto",
    "construir_cuerpo_merge",
    "construir_escritor_promos",
    "ejecutar_merge",
    "valida_clic_aceptar",
    "validar_precio_y_ventana",
]

EstadoAcuseAmazon = Literal["aceptada", "rechazada", "enviada_sin_acuse"]

PRODUCT_TYPE_PARCHE = "PRODUCT"
RUTA_ATRIBUTO = "/attributes/purchasable_offer"
AUDIENCIA = "ALL"
HORAS_LISTINGS = 36
_PLATAFORMAS_AMAZON = ("amazon_mx", "amazon_us")

_SQL_ULTIMA_LISTA = """
SELECT observed_at, descuento_estado
  FROM spapi_listing_estado_observation
 WHERE platform = %s AND seller_sku = %s
 ORDER BY observed_at DESC, id DESC
 LIMIT 1
"""
_SQL_ACEPTAR_ABIERTO = """
SELECT 1
  FROM promo_accion
 WHERE platform = %s AND promo_ref = 'discounted_price' AND clave_oferta = ''
   AND externo = %s AND accion = 'aceptar'
   AND estado IN ('aceptada', 'enviada_sin_acuse')
 LIMIT 1
"""


class RechazoDeClic(Exception):
    """El clic no se convierte en fila `promo_accion`: se rechaza con motivo."""


class SkuDesconocido(RechazoDeClic):
    """No hay lectura de Listings de ese SKU: no se inventa la oferta."""


class ListingsVigente(RechazoDeClic):
    """Listings ya trae un descuento vigente o futuro para el SKU."""


class ListingsViejo(RechazoDeClic):
    """La ultima lectura de Listings tiene mas de 36 h."""


class AceptarAbierto(RechazoDeClic):
    """Ya hay un `aceptar` del mismo SKU en vuelo o efectivo."""


@dataclass(frozen=True)
class AcuseAmazon:
    """Respuesta de Listings Items a un PATCH, ya saneada."""

    estado: EstadoAcuseAmazon
    codigo: str | None
    motivo: str | None
    cuerpo: Mapping[str, object]
    estado_http: int | None


def _iso(momento: dt.datetime) -> str:
    return momento.astimezone(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _texto_precio(precio: Decimal) -> str:
    """Importe como texto de 2 decimales exactos (el JSON lleva string)."""
    if not isinstance(precio, Decimal) or not precio.is_finite():
        raise ValueError(f"precio invalido: {precio!r}")
    if precio <= 0:
        raise ValueError(f"precio debe ser positivo: {precio!r}")
    if precio != precio.quantize(Decimal("0.01")):
        raise ValueError(f"precio excede centavos: {precio!r}")
    return format(precio, ".2f")


def _exigir_instante(valor: object, etiqueta: str) -> dt.datetime:
    if not isinstance(valor, dt.datetime):
        raise ValueError(f"{etiqueta} debe ser una fecha con hora")
    if valor.tzinfo is None or valor.utcoffset() is None:
        raise ValueError(f"{etiqueta} debe incluir zona horaria")
    return valor.astimezone(dt.UTC)


def validar_precio_y_ventana(
    precio: Decimal, inicio: dt.datetime, fin: dt.datetime
) -> tuple[Decimal, dt.datetime, dt.datetime]:
    """Precio de 2 decimales y una ventana UTC con `fin > inicio`."""
    _texto_precio(precio)
    inicio_utc = _exigir_instante(inicio, "inicio")
    fin_utc = _exigir_instante(fin, "fin")
    if fin_utc <= inicio_utc:
        raise ValueError("fin debe ser posterior a inicio")
    return precio, inicio_utc, fin_utc


def construir_cuerpo_merge(
    *,
    platform: str,
    moneda: str,
    inicio: dt.datetime | None = None,
    fin: dt.datetime | None = None,
    precio: Decimal | None = None,
    quitar: bool = False,
) -> dict:
    """El cuerpo de S7: un `merge` sobre `purchasable_offer`.

    Con `quitar=True` va `discounted_price: None` (la reversa). Sin quitar,
    exige la ventana y el precio; el importe viaja como texto de 2 decimales.
    Pasa `_exigir_cuerpo_serializable` antes de devolverse.
    """
    if platform not in _PLATAFORMAS_AMAZON:
        raise ValueError(f"platform fuera de Amazon: {platform!r}")
    if moneda not in ("MXN", "USD"):
        raise ValueError(f"moneda invalida: {moneda!r}")
    if quitar:
        discounted: object = None
    else:
        if precio is None or inicio is None or fin is None:
            raise ValueError("poner descuento exige precio, inicio y fin")
        precio, inicio_utc, fin_utc = validar_precio_y_ventana(precio, inicio, fin)
        discounted = [
            {
                "schedule": [
                    {
                        "start_at": _iso(inicio_utc),
                        "end_at": _iso(fin_utc),
                        "value_with_tax": _texto_precio(precio),
                    }
                ]
            }
        ]
    cuerpo = {
        "productType": PRODUCT_TYPE_PARCHE,
        "patches": [
            {
                "op": "merge",
                "path": RUTA_ATRIBUTO,
                "value": [
                    {
                        "marketplace_id": MERCADOS[platform],
                        "currency": moneda,
                        "audience": AUDIENCIA,
                        "discounted_price": discounted,
                    }
                ],
            }
        ],
    }
    _exigir_cuerpo_serializable(cuerpo)
    return cuerpo


def aceptar_abierto(
    conn: psycopg.Connection,
    *,
    plataforma: str,
    externo: str,
) -> None:
    """Un `aceptar` efectivo (aceptada o enviada sin acuse) bloquea otro.

    Las `pendiente` NO se miran aqui: son de `libro.registra`, que las cierra
    como huerfanas pasados 5 minutos (PROMOCIONES 02 A4).
    """
    if conn.execute(_SQL_ACEPTAR_ABIERTO, (plataforma, externo)).fetchone() is not None:
        raise AceptarAbierto(f"ya hay un Aplicar abierto del SKU {externo!r}: recarga la pantalla")


def valida_clic_aceptar(
    conn: psycopg.Connection,
    *,
    plataforma: str,
    externo: str,
    ahora: dt.datetime,
) -> None:
    """Las lecturas de Listings del clic de "Aplicar" (diseno, seccion 8).

    Rechaza SKU sin lectura, descuento `vigente_o_futuro` y lectura de mas de
    36 h. El `aceptar` abierto vive en `aceptar_abierto`, despues de cerrar
    la huerfana, dentro de `libro.registra` (PROMOCIONES 02 A4).
    """
    fila = conn.execute(_SQL_ULTIMA_LISTA, (plataforma, externo)).fetchone()
    if fila is None:
        raise SkuDesconocido(f"no hay lectura de Listings del SKU {externo!r}: no se puede aplicar")
    observado, descuento_estado = fila
    if descuento_estado == "vigente_o_futuro":
        raise ListingsVigente(
            f"Listings ya trae un precio rebajado vigente o futuro para {externo!r}"
        )
    if not isinstance(observado, dt.datetime):
        raise ListingsViejo(f"la lectura de Listings de {externo!r} no tiene fecha")
    if observado.tzinfo is None:
        observado = observado.replace(tzinfo=dt.UTC)
    edad = ahora - observado.astimezone(dt.UTC)
    if edad > dt.timedelta(hours=HORAS_LISTINGS):
        horas = edad.total_seconds() / 3600
        raise ListingsViejo(
            f"la lectura de Listings de {externo!r} tiene {horas:.1f} h (tope {HORAS_LISTINGS} h)"
        )


def construir_escritor_promos(
    platform: str,
    modo: str,
    *,
    transport: httpx.BaseTransport | None = None,
    sleep: Callable[[float], None] = time.sleep,
    timeout: float = 30.0,
) -> SpapiWriteClient:
    """Un escritor por operacion con el modo vigente (solo reversa en `off`)."""
    return SpapiWriteClient(
        platform=platform,
        modo_confirmado=modo,
        lector=SpapiClient(),
        transport=transport,
        sleep=sleep,
        timeout=timeout,
    )


def _saneado(valor: object) -> object:
    """JSON seguro para `acuse`: sin NUL, sin secretos y sin `float` (Regla 4)."""
    if isinstance(valor, str):
        return scrub(valor).replace("\x00", "")
    if isinstance(valor, Decimal):
        return format(valor, "f")
    if valor is None or isinstance(valor, (bool, int)):
        return valor
    if isinstance(valor, float):
        return str(Decimal(str(valor)))
    if isinstance(valor, dict):
        return {str(clave): _saneado(item) for clave, item in valor.items()}
    if isinstance(valor, (list, tuple)):
        return [_saneado(item) for item in valor]
    return scrub(str(valor))


def _cuerpo_respuesta(resp: httpx.Response) -> Mapping[str, object]:
    try:
        datos = json.loads(resp.text, parse_float=Decimal)
    except (ValueError, TypeError):
        return {"_texto": scrub(resp.text or "")}
    saneado = _saneado(datos)
    if isinstance(saneado, dict):
        return saneado
    return {"_valor": saneado}


def _motivo_del_cuerpo(cuerpo: Mapping[str, object]) -> str | None:
    issues = cuerpo.get("issues")
    if isinstance(issues, list) and issues:
        codigos = [
            str(item.get("code")) for item in issues if isinstance(item, dict) and item.get("code")
        ]
        if codigos:
            return "Amazon rechazo el cambio: " + ", ".join(codigos[:3])
    estado = cuerpo.get("status")
    if isinstance(estado, str) and estado:
        return f"Amazon respondio {estado}"
    return None


def ejecutar_merge(escritor: SpapiWriteClient, sku: str, cuerpo: dict) -> AcuseAmazon:
    """Manda el `merge` por la puerta sellada y clasifica la respuesta."""
    try:
        resp = escritor.patch_listing(sku, cuerpo)
    except httpx.TimeoutException:
        return AcuseAmazon(
            estado="enviada_sin_acuse",
            codigo="PATCH listings timeout",
            motivo="Amazon no respondio a tiempo",
            cuerpo={},
            estado_http=None,
        )
    except httpx.HTTPError:
        return AcuseAmazon(
            estado="enviada_sin_acuse",
            codigo="PATCH listings red",
            motivo="fallo de red antes de un acuse",
            cuerpo={},
            estado_http=None,
        )
    aceptado, _ack = _estado_aceptado(resp)
    cuerpo_resp = _cuerpo_respuesta(resp)
    codigo = f"PATCH listings {resp.status_code}"
    if aceptado:
        return AcuseAmazon(
            estado="aceptada",
            codigo=None,
            motivo=None,
            cuerpo=cuerpo_resp,
            estado_http=resp.status_code,
        )
    if 200 <= resp.status_code < 300:
        return AcuseAmazon(
            estado="rechazada",
            codigo=codigo,
            motivo=_motivo_del_cuerpo(cuerpo_resp)
            or "Amazon respondio 2xx sin submissionId ACCEPTED",
            cuerpo=cuerpo_resp,
            estado_http=resp.status_code,
        )
    if resp.status_code in (401, 403):
        return AcuseAmazon(
            estado="rechazada",
            codigo=codigo,
            motivo="acceso rechazado: el pase de Listings no tiene permiso",
            cuerpo=cuerpo_resp,
            estado_http=resp.status_code,
        )
    if resp.status_code == 429:
        return AcuseAmazon(
            estado="rechazada",
            codigo=codigo,
            motivo="Amazon sigue limitando el ritmo tras un reintento",
            cuerpo=cuerpo_resp,
            estado_http=resp.status_code,
        )
    if 400 <= resp.status_code < 500:
        return AcuseAmazon(
            estado="rechazada",
            codigo=codigo,
            motivo=_motivo_del_cuerpo(cuerpo_resp) or "Amazon rechazo la accion",
            cuerpo=cuerpo_resp,
            estado_http=resp.status_code,
        )
    if resp.status_code >= 500:
        return AcuseAmazon(
            estado="enviada_sin_acuse",
            codigo=codigo,
            motivo="Amazon fallo al responder (5xx)",
            cuerpo=cuerpo_resp,
            estado_http=resp.status_code,
        )
    return AcuseAmazon(
        estado="enviada_sin_acuse",
        codigo=codigo,
        motivo="respuesta fuera de la tabla",
        cuerpo=cuerpo_resp,
        estado_http=resp.status_code,
    )
