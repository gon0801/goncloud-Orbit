"""PROMOCIONES 01 P1: parser de ventanas de `discounted_price` y montos Decimal.

Formas tomadas de la sonda real del 2026-12-04 (`listings_descuentos.out.txt`
y `sonda.out.txt`):
- una sola entrada `ALL` con `our_price` y sin `discounted_price`;
- `ALL` + `B2B` (solo un SKU de US trae B2B; se ignora);
- ventanas vencidas, futuras y sin `end_at`;
- `value_with_tax` ilegible.

Regla 4: ningun monto viaja como float; `llamar_json_spapi` parsea con
`Decimal` cuando el pase lo pide (solo Listings).
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from app.spapi import _ingesta, listings

AHORA = datetime(2026, 12, 4, 12, 0, 0, tzinfo=UTC)
MID_MX = "A1AM78C64UM0Y8"
_SIN_VALOR = object()


def _tramo(inicio: str | None, fin: str | None, valor) -> dict:
    tramo: dict = {}
    if inicio is not None:
        tramo["start_at"] = inicio
    if fin is not None:
        tramo["end_at"] = fin
    if valor is not _SIN_VALOR:
        tramo["value_with_tax"] = valor
    return tramo


def _entrada(
    *,
    audiencia: str = "ALL",
    moneda: str | None = "MXN",
    our_price: object = "1295.86",
    tramos: list | None = None,
) -> dict:
    entrada: dict = {"audience": audiencia, "marketplace_id": MID_MX}
    if moneda is not None:
        entrada["currency"] = moneda
    if our_price is not None:
        entrada["our_price"] = [{"schedule": [{"value_with_tax": our_price}]}]
    if tramos is not None:
        entrada["discounted_price"] = [{"schedule": tramos}]
    return entrada


def _attributes(entradas: list) -> dict:
    return {"purchasable_offer": entradas}


def _cuerpo(attributes: dict | None, *, sku: str = "SKU-P1") -> dict:
    cuerpo = {
        "sku": sku,
        "summaries": [
            {
                "marketplaceId": MID_MX,
                "asin": "B0P1TEST01",
                "productType": "PRODUCT",
                "status": ["BUYABLE", "DISCOVERABLE"],
                "lastUpdatedDate": "2026-12-04T11:00:00Z",
            }
        ],
    }
    if attributes is not None:
        cuerpo["attributes"] = attributes
    return cuerpo


def test_una_sola_entrada_all_con_our_price_da_ninguno():
    estado = listings.parsear_estado(
        "SKU-P1", _cuerpo(_attributes([_entrada()])), marketplace_id=MID_MX, ahora=AHORA
    )
    assert estado.our_price == Decimal("1295.86")
    assert estado.our_price_currency == "MXN"
    assert estado.descuentos is None
    assert estado.descuento_estado == "ninguno"


def test_all_mas_b2b_solo_lee_la_entrada_all():
    b2b = _entrada(
        audiencia="B2B",
        our_price="1000.00",
        tramos=[_tramo("2024-03-19T06:00:00Z", "2024-03-21T06:00:00Z", 688.0)],
    )
    all_ = _entrada(our_price="1295.86")
    estado = listings.parsear_estado(
        "SKU-P1", _cuerpo(_attributes([b2b, all_])), marketplace_id=MID_MX, ahora=AHORA
    )
    assert estado.our_price == Decimal("1295.86")
    assert estado.descuento_estado == "ninguno"
    assert estado.descuentos is None


def test_ventana_vencida_da_solo_vencidos():
    entrada = _entrada(
        tramos=[_tramo("2024-03-19T06:00:00Z", "2024-03-21T06:00:00Z", 688.0)],
    )
    estado = listings.parsear_estado(
        "SKU-P1", _cuerpo(_attributes([entrada])), marketplace_id=MID_MX, ahora=AHORA
    )
    assert estado.descuento_estado == "solo_vencidos"
    assert estado.descuentos == [
        {
            "start_at": "2024-03-19T06:00:00+00:00",
            "end_at": "2024-03-21T06:00:00+00:00",
            "value_with_tax": "688.0",
            "currency": "MXN",
        }
    ]


def test_ventana_futura_da_vigente_o_futuro():
    entrada = _entrada(
        tramos=[_tramo("2027-01-01T06:00:00Z", "2027-01-03T06:00:00Z", "980.00")],
    )
    estado = listings.parsear_estado(
        "SKU-P1", _cuerpo(_attributes([entrada])), marketplace_id=MID_MX, ahora=AHORA
    )
    assert estado.descuento_estado == "vigente_o_futuro"
    assert estado.descuentos is not None
    assert estado.descuentos[0]["value_with_tax"] == "980.00"
    assert isinstance(estado.descuentos[0]["value_with_tax"], str)


def test_ventana_sin_end_at_da_vigente_o_futuro():
    entrada = _entrada(tramos=[_tramo("2026-12-03T06:00:00Z", None, "980.00")])
    estado = listings.parsear_estado(
        "SKU-P1", _cuerpo(_attributes([entrada])), marketplace_id=MID_MX, ahora=AHORA
    )
    assert estado.descuento_estado == "vigente_o_futuro"
    assert estado.descuentos is not None
    assert estado.descuentos[0]["end_at"] is None


def test_value_with_tax_ilegible_da_ilegible_y_la_fila_se_escribe():
    entrada = _entrada(tramos=[_tramo("2024-03-19T06:00:00Z", "2024-03-21T06:00:00Z", "no-numero")])
    estado = listings.parsear_estado(
        "SKU-P1", _cuerpo(_attributes([entrada])), marketplace_id=MID_MX, ahora=AHORA
    )
    # La fila existe igual (status y our_price legibles); solo el descuento es
    # ilegible. Asi el SKU no sale del universo canonico (diseno, seccion 7).
    assert estado.descuento_estado == "ilegible"
    assert estado.descuentos is None
    assert estado.status == "BUYABLE,DISCOVERABLE"
    assert estado.our_price == Decimal("1295.86")


def test_attributes_que_no_es_diccionario_da_ilegible():
    estado = listings.parsear_estado(
        "SKU-P1", _cuerpo("atributos rotos"), marketplace_id=MID_MX, ahora=AHORA
    )
    assert estado.descuento_estado == "ilegible"
    assert estado.our_price is None


def test_attributes_ausente_da_ilegible():
    # Sin `attributes` no se puede leer el descuento: fila igual, estado
    # ilegible (diseno, seccion 7). En produccion el bloque siempre viene.
    estado = listings.parsear_estado("SKU-P1", _cuerpo(None), marketplace_id=MID_MX, ahora=AHORA)
    assert estado.descuento_estado == "ilegible"
    assert estado.status == "BUYABLE,DISCOVERABLE"


def test_entrada_all_sin_purchasable_offer_es_ninguno():
    # 7 SKUs reales `DISCOVERABLE` traen attributes pero sin purchasable_offer.
    estado = listings.parsear_estado(
        "SKU-P1", _cuerpo({"variation_theme": []}), marketplace_id=MID_MX, ahora=AHORA
    )
    assert estado.descuento_estado == "ninguno"
    assert estado.our_price is None


def test_our_price_sin_moneda_no_entra():
    entrada = _entrada(moneda=None)
    estado = listings.parsear_estado(
        "SKU-P1", _cuerpo(_attributes([entrada])), marketplace_id=MID_MX, ahora=AHORA
    )
    assert estado.our_price is None
    assert estado.our_price_currency is None


def test_our_price_llega_como_decimal_desde_el_json_real():
    # JSON crudo (float 1295.86) parseado con Decimal: no hay perdida binaria
    # ni un float en el camino (regla 4).
    entrada = _entrada(our_price=1295.86)
    atributos = json.loads(json.dumps(_attributes([entrada])))
    estado = listings.parsear_estado(
        "SKU-P1", _cuerpo(atributos), marketplace_id=MID_MX, ahora=AHORA
    )
    assert isinstance(estado.our_price, Decimal)
    assert estado.our_price == Decimal("1295.86")


class _Respuesta:
    def __init__(self, carga: object) -> None:
        self.status_code = 200
        self._texto = json.dumps(carga)

    def json(self, **kwargs):
        return json.loads(self._texto, **kwargs)


class _Cliente:
    def __init__(self, carga: object) -> None:
        self._carga = carga

    def get(self, path: str, params: dict | None = None, limitador: object = None):
        return _Respuesta(self._carga)


def test_llamar_json_spapi_con_parse_float_devuelve_decimal():
    cuerpo = _attributes([_entrada(our_price=1295.86)])
    dato = _ingesta.llamar_json_spapi(
        _Cliente(cuerpo),
        None,  # cubo: el cliente falso no lo usa
        path="/listings",
        params={},
        fuente="listings",
        clave="SKU-P1",
        error_cls=RuntimeError,
        parse_float=Decimal,
    )
    valor = dato["purchasable_offer"][0]["our_price"][0]["schedule"][0]["value_with_tax"]
    assert isinstance(valor, Decimal)
    assert valor == Decimal("1295.86")


def test_llamar_json_spapi_sin_parse_float_conserva_el_comportamiento():
    cuerpo = _attributes([_entrada(our_price=1295.86)])
    dato = _ingesta.llamar_json_spapi(
        _Cliente(cuerpo),
        None,
        path="/listings",
        params={},
        fuente="listings",
        clave="SKU-P1",
        error_cls=RuntimeError,
    )
    valor = dato["purchasable_offer"][0]["our_price"][0]["schedule"][0]["value_with_tax"]
    assert isinstance(valor, float)


@pytest.mark.parametrize("moneda", ["EUR", "", 7])
def test_moneda_fuera_del_esquema_no_entra(moneda):
    entrada = _entrada()
    entrada["currency"] = moneda
    estado = listings.parsear_estado(
        "SKU-P1", _cuerpo(_attributes([entrada])), marketplace_id=MID_MX, ahora=AHORA
    )
    assert estado.our_price is None
    assert estado.our_price_currency is None
