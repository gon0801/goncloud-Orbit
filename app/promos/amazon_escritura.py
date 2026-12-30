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
import time
from collections.abc import Callable, Mapping
from decimal import Decimal

import httpx
import psycopg

from app.http_base import texto_precio
from app.promos.acuse import AcusePromo, ReglasAcuse, acuse_de_respuesta, acuse_sin_respuesta
from app.spapi.client import MERCADOS, SpapiClient
from app.spapi.precio_write import _estado_aceptado
from app.spapi.write_client import SpapiWriteClient, _exigir_cuerpo_serializable

__all__ = [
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


def _iso(momento: dt.datetime) -> str:
    return momento.astimezone(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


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
    texto_precio(precio)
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
                        "value_with_tax": texto_precio(precio),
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
        raise AceptarAbierto(f"ya hay un Aplicar abierto del SKU {externo}: recarga la pantalla")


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
        raise SkuDesconocido(f"no hay lectura de Amazon del SKU {externo}: no se puede aplicar")
    observado, descuento_estado = fila
    if descuento_estado == "vigente_o_futuro":
        raise ListingsVigente(f"Amazon ya tiene un precio rebajado vigente o futuro para {externo}")
    if not isinstance(observado, dt.datetime):
        raise ListingsViejo(f"la lectura de Amazon de {externo} no tiene fecha")
    if observado.tzinfo is None:
        observado = observado.replace(tzinfo=dt.UTC)
    edad = ahora - observado.astimezone(dt.UTC)
    if edad > dt.timedelta(hours=HORAS_LISTINGS):
        horas = edad.total_seconds() / 3600
        raise ListingsViejo(
            f"la lectura de Amazon de {externo} tiene {horas:.1f} h (tope {HORAS_LISTINGS} h)"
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


def _motivo_del_cuerpo(cuerpo: Mapping[str, object]) -> str | None:
    issues = cuerpo.get("issues")
    if isinstance(issues, list) and issues:
        codigos = [
            str(item.get("code")) for item in issues if isinstance(item, dict) and item.get("code")
        ]
        if codigos:
            return "Amazon rechazó el cambio (códigos de Amazon: " + ", ".join(codigos[:3]) + ")"
    estado = cuerpo.get("status")
    if isinstance(estado, str) and estado:
        return "Amazon no aceptó el cambio"
    return None


def _rechazo_2xx(resp: httpx.Response, cuerpo: Mapping[str, object]) -> str | None:
    aceptado, _ack = _estado_aceptado(resp)
    if aceptado:
        return None
    return _motivo_del_cuerpo(cuerpo) or "Amazon respondió sin confirmar que aceptó el cambio"


_SIN_PERMISO = "acceso rechazado: la llave de Amazon no tiene permiso"
_REGLAS = ReglasAcuse(
    sin_tiempo="Amazon no respondió a tiempo",
    sin_red="falló la red antes de recibir respuesta",
    sin_permiso_401=_SIN_PERMISO,
    sin_permiso_403=_SIN_PERMISO,
    limite_429="Amazon sigue limitando el ritmo tras un reintento",
    fallo_5xx="Amazon falló al responder",
    no_reconocida="Amazon respondió algo que Orbit no reconoce",
    rechazo_2xx=_rechazo_2xx,
    motivo_4xx=lambda cuerpo: _motivo_del_cuerpo(cuerpo) or "Amazon rechazó la acción",
)


def ejecutar_merge(escritor: SpapiWriteClient, sku: str, cuerpo: dict) -> AcusePromo:
    """Manda el `merge` por la puerta sellada y clasifica la respuesta."""
    try:
        resp = escritor.patch_listing(sku, cuerpo)
    except httpx.HTTPError as exc:
        return acuse_sin_respuesta(exc, operacion="PATCH listings", reglas=_REGLAS)
    return acuse_de_respuesta(resp, operacion="PATCH listings", reglas=_REGLAS)
