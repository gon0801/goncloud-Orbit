"""Lo de Amazon de la escritura de precios (REPRICING 01 A.3 + 02 0.b).

El protocolo de `precio_cambio` (aplicar, revertir, cierre por observacion,
huerfanas) vive desde 0.b en `app/precio/cambios.py`; aqui queda la mitad
Amazon: el cuerpo del PATCH, el escritor default-deny y la lectura del
precio vivo. Este sigue siendo el UNICO importador de `write_client`.

La forma del cuerpo del PATCH quedo sellada por la sonda A.4 con ids reales:
`purchasable_offer` de Listings Items 2021-08-01, con el importe como string
decimal. Los tests todavia pueden inyectar `construir_cuerpo=`.

`leer_precio_vivo` usa el GET de ofertas de Pricing con `parsear_precios`
(parser ya probado en produccion). Sin oferta propia o sin moneda ->
`PrecioVivoAusente`: nunca un precio supuesto.

El cuerpo nunca se loguea: ni el del PATCH ni la respuesta cruda; el `ack`
que se guarda pasa por `scrub()` y los errores llevan metodo + ruta (sin
SKU) + status.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx

from app.precio.cambios import (
    CambioNoReversible,
    DecisionSinAccion,
    PrecioVivo,
    PrecioVivoAusente,
    PublicacionSinSku,
    ResultadoCambio,
    ResultadoReversion,
    aplicar,
    cerrar_huerfanas,
    cerrar_por_observacion,
    revertir,
)
from app.redaction import scrub
from app.spapi._ingesta import llamar_json_spapi
from app.spapi.client import (
    MERCADOS,
    VENDEDORES_PROPIOS,
    CuboTasa,
    SpapiClient,
    SpapiError,
    construir_ruta_listings,
    construir_ruta_ofertas,
)
from app.spapi.pricing import RUTA_COMPETITIVO, PrecioOmitido, parsear_precios
from app.spapi.write_client import SpapiWriteClient

logger = logging.getLogger(__name__)


def construir_escritor(
    lector: SpapiClient,
    platform: str,
    *,
    transport: httpx.BaseTransport | None = None,
    sleep: Callable[[float], None] = time.sleep,
    timeout: float = 30.0,
) -> SpapiWriteClient:
    """Un escritor por operacion (sin instancia compartida ni cache)."""
    return SpapiWriteClient(
        platform=platform,
        modo_confirmado="live",
        lector=lector,
        transport=transport,
        sleep=sleep,
        timeout=timeout,
    )


# Los dos sub-atributos de `purchasable_offer` que el `replace` del
# atributo podria perder (documentacion oficial "Manage purchasable offer"
# vs amzn/selling-partner-api-models#542; ver PENDIENTE en el PR).
_CAMPOS_LIMITE = ("minimum_seller_allowed_price", "maximum_seller_allowed_price")


def _monto_limite(valor: Any) -> Decimal | None:
    """Decimal del valor de un limite (el JSON llega con parse_float=Decimal);
    fuera de rango o ilegible = None: un limite roto no entra al cuerpo."""
    if isinstance(valor, bool) or valor is None:
        return None
    if isinstance(valor, Decimal):
        monto = valor
    elif isinstance(valor, (int, float, str)):
        try:
            monto = Decimal(str(valor))
        except (InvalidOperation, ValueError):
            return None
    else:
        return None
    if not monto.is_finite() or monto <= 0:
        return None
    return monto


def _limites_de_entrada(entrada: dict) -> dict:
    """Los limites que la entrada trae, normalizados a la forma del cuerpo
    del parche (importes como `str`, regla 4: ni Decimal ni float llegan a
    la serializacion del PATCH)."""
    limites: dict = {}
    for campo in _CAMPOS_LIMITE:
        crudo = entrada.get(campo)
        tramos: list[dict] = []
        if isinstance(crudo, list):
            for bloque in crudo:
                if not isinstance(bloque, dict):
                    continue
                horarios = bloque.get("schedule")
                if not isinstance(horarios, list):
                    continue
                for tramo in horarios:
                    if not isinstance(tramo, dict):
                        continue
                    monto = _monto_limite(tramo.get("value_with_tax"))
                    if monto is None:
                        continue
                    nuevo = {"value_with_tax": format(monto, ".2f")}
                    for clave in ("start_at", "end_at"):
                        if isinstance(tramo.get(clave), str) and tramo[clave]:
                            nuevo[clave] = tramo[clave]
                    tramos.append(nuevo)
        if tramos:
            limites[campo] = [{"schedule": tramos}]
    return limites


def _entrada_del_mercado(oferta: list, marketplace_id: str) -> dict | None:
    """La entrada `ALL` del mercado pedido dentro de `purchasable_offer`.

    Primero la que trae el selector `marketplace_id` con audience `ALL`
    (o sin audience, que su default es ALL); sin esa, la `ALL` sin
    selector. Nunca una entrada de otro mercado ni de otra audiencia (la
    B2B del mismo mercado incluida): el PATCH escribe la oferta `ALL` de
    este mercado, asi que sus limites se leen de esa misma entrada."""
    misma = [
        e
        for e in oferta
        if isinstance(e, dict)
        and e.get("marketplace_id") == marketplace_id
        and e.get("audience", "ALL") == "ALL"
    ]
    if misma:
        return misma[0]
    return next(
        (
            e
            for e in oferta
            if isinstance(e, dict)
            and e.get("marketplace_id") is None
            and e.get("audience", "ALL") == "ALL"
        ),
        None,
    )


def parsear_limites_oferta(attributes: Any, *, marketplace_id: str) -> dict:
    """Los `minimum/maximum_seller_allowed_price` vivos de la entrada `ALL`
    del marketplace, en la forma del cuerpo del parche.

    Sin atributos legibles o sin limites = vacio (no hay nada que
    conservar), nunca un limite inventado ni tomado de otra audiencia."""
    if not isinstance(attributes, dict):
        return {}
    oferta = attributes.get("purchasable_offer")
    if not isinstance(oferta, list):
        return {}
    entrada = _entrada_del_mercado(oferta, marketplace_id)
    if entrada is None:
        return {}
    return _limites_de_entrada(entrada)


def leer_limites_oferta(lector, *, platform: str, sku: str, limitador=None) -> dict:
    """Lee el item de Listings y devuelve los limites vivos de su oferta.

    Solo lectura (GET siempre permitido por el guard). Cualquier fallo
    (ruta, status, JSON, atributo ausente) devuelve vacio y queda en el log:
    el PATCH sigue sin limites y jamas tumba la escritura del precio. El
    importe conservado viaja como `str`; los limites de la lectura van al
    PATCH via `construir_cuerpo_parche(limites=...)`."""
    seller = VENDEDORES_PROPIOS[MERCADOS[platform]]
    try:
        ruta = construir_ruta_listings(seller, sku)
        cuerpo = llamar_json_spapi(
            lector,
            limitador,
            path=ruta,
            params={"marketplaceIds": MERCADOS[platform], "includedData": "attributes"},
            fuente="listings",
            clave=sku,
            error_cls=SpapiError,
            parse_float=Decimal,
        )
    except Exception as exc:
        logger.info("escribir limites ilegibles (%s): %s", type(exc).__name__, platform)
        return {}
    attributes = cuerpo.get("attributes") if isinstance(cuerpo, dict) else None
    return parsear_limites_oferta(attributes, marketplace_id=MERCADOS[platform])


def construir_cuerpo_parche(
    *,
    platform: str,
    sku: str,
    precio: Decimal,
    moneda: str,
    limites: dict | None = None,
) -> dict:
    """Cuerpo `purchasable_offer` aceptado por la sonda real A.4.

    `limites` son los `minimum/maximum_seller_allowed_price` que la
    publicacion ya trae (forma de `leer_limites_oferta`): viajan dentro del
    valor del `replace` para que actualizar el precio no los pierda (el
    tutorial oficial dice que `replace` no borra lo omitido, pero el issue
    #542 del modelo oficial reporta que si; sin demostracion por lectura,
    conservarlos es la defensa)."""
    oferta = {
        "currency": moneda,
        "audience": "ALL",
        "our_price": [{"schedule": [{"value_with_tax": format(precio, ".2f")}]}],
        "marketplace_id": MERCADOS[platform],
    }
    if limites:
        oferta.update(limites)
    return {
        "productType": "PRODUCT",
        "patches": [
            {
                "op": "replace",
                "path": "/attributes/purchasable_offer",
                "value": [oferta],
            }
        ],
    }


def leer_precio_vivo(
    lector: SpapiClient,
    *,
    platform: str,
    asin: str,
    limitador: CuboTasa | None = None,
) -> PrecioVivo:
    """Precio propio vivo por el GET de ofertas de Pricing + `parsear_precios`.

    Las ofertas se parsean primero con competitivo vacio: si traen la
    oferta propia, el competitivo ni se pide (r5-L2, cuota Pricing 0.5/s)
    y su falla nunca bloquea. Solo sin propia se pide el competitivo, y
    cualquier falla suya (no-200 o JSON malo) es respaldo vacio. Sin
    oferta propia en ninguno, non-200 u ofertas no JSON ->
    `PrecioVivoAusente`: un dato malo de la fuente no tumba la operacion.
    Con `limitador`, ambas lecturas consumen del mismo cubo (r6-C5).
    """
    if platform not in MERCADOS:
        raise ValueError(f"platform invalida: {platform!r}")
    marketplace = MERCADOS[platform]
    propio = VENDEDORES_PROPIOS[marketplace]
    ruta = construir_ruta_ofertas(asin)
    resp = lector.get(
        ruta,
        params={"MarketplaceId": marketplace, "ItemCondition": "New"},
        limitador=limitador,
    )
    if resp.status_code != 200:
        raise PrecioVivoAusente(f"pricing {asin} status={resp.status_code}")
    try:
        ofertas = resp.json()
    except ValueError:
        raise PrecioVivoAusente(f"pricing {asin} respuesta no JSON") from None
    try:
        parsed = parsear_precios(asin, ofertas, {"payload": []}, vendedor_propio=propio)
    except PrecioOmitido as exc:
        raise PrecioVivoAusente(f"pricing {asin} omitido: {exc.motivo}") from None
    if parsed.own_price is not None and parsed.own_currency is not None:
        return PrecioVivo(precio=parsed.own_price, moneda=parsed.own_currency)
    comp = lector.get(
        RUTA_COMPETITIVO,
        params={"MarketplaceId": marketplace, "ItemType": "Asin", "Asins": asin},
        limitador=limitador,
    )
    if comp.status_code != 200:
        # El competitivo es respaldo: su caida no bloquea; sin propia
        # sigue siendo ausente abajo.
        competitivas = {"payload": []}
    else:
        try:
            competitivas = comp.json()
        except ValueError:
            competitivas = {"payload": []}
    try:
        parsed = parsear_precios(asin, ofertas, competitivas, vendedor_propio=propio)
    except PrecioOmitido as exc:
        raise PrecioVivoAusente(f"pricing {asin} omitido: {exc.motivo}") from None
    if parsed.own_price is None or parsed.own_currency is None:
        raise PrecioVivoAusente(f"pricing {asin} sin oferta propia")
    return PrecioVivo(precio=parsed.own_price, moneda=parsed.own_currency)


__all__ = [
    "PrecioVivoAusente",
    "CambioNoReversible",
    "DecisionSinAccion",
    "PublicacionSinSku",
    "PrecioVivo",
    "ResultadoReversion",
    "ResultadoCambio",
    "aplicar",
    "revertir",
    "cerrar_huerfanas",
    "cerrar_por_observacion",
    "construir_escritor",
    "construir_cuerpo_parche",
    "leer_limites_oferta",
    "parsear_limites_oferta",
    "leer_precio_vivo",
    "_estado_aceptado",
    "_ruta_sin_sku",
    "_ack_saneado",
]


def _estado_aceptado(resp: httpx.Response) -> tuple[bool, Any]:
    try:
        cuerpo = resp.json()
    except ValueError:
        return False, None
    if not isinstance(cuerpo, dict):
        return False, cuerpo
    aceptado = (
        200 <= resp.status_code < 300
        and cuerpo.get("submissionId") is not None
        and cuerpo.get("status") == "ACCEPTED"
    )
    return aceptado, cuerpo


def _ack_saneado(resp: httpx.Response) -> dict:
    try:
        texto = resp.text
    except Exception:
        texto = ""
    return {"http_status": resp.status_code, "cuerpo": scrub(texto)[:2000]}


def _ruta_sin_sku(seller_id: str) -> str:
    return f"/listings/2021-08-01/items/{seller_id}"
