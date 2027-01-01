"""D.3(b): los source_event_id salen identicos antes y despues de unificar.

Los literales se congelaron con el codigo anterior (antes de juntar las
funciones de identidad). Si uno cambia, la ingesta duplicaria observaciones.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

from app.estimacion_fees import ResultadoCotizacion, construir_fee_outcome_canonical
from app.estimacion_insumos import construir_source_event_id
from app.estimacion_venta import DetalleFee, partir_fees

NOW = datetime(2026, 9, 8, 12, 0, 0, tzinfo=UTC)

CANON_OFERTA = {
    "asin": "B0EST01",
    "canal": "fba",
    "fetched_at": "2026-09-08T11:00:00+00:00",
    "fulfillment_channel": "AMAZON_NA",
    "marketplace_id": "A1AM78C64UM0Y8",
    "marketplace_name": "amazon_mx",
    "platform": "amazon_mx",
    "price": "116.0000",
    "price_currency": "MXN",
    "seller_sku": "SS-MX-1",
    "fuente": "bridge_amazon_listing_prices",
}
CANON_OFERTA_MELI = {
    "canal": "meli",
    "categoria_id": "MLM1440",
    "estado": "active",
    "fetched_at": "2026-09-08T11:00:00+00:00",
    "fuente": "meli_publicacion_observation",
    "item_id": "MLM1",
    "listing_id": 1,
    "listing_type_id": "gold_pro",
    "platform": "meli",
    "price": "116.0000",
    "price_currency": "MXN",
    "pub_obs_id": 10,
    "seller_sku": "SS-MELI-1",
}
CANON_ESCENARIO = {
    "fee_observation_id": 2,
    "oferta_observation_id": 1,
    "valoracion_date": "2026-09-08",
}
CANON_FEE_AMZ = {
    "asin": "B0EST01",
    "canal": "fba",
    "fetched_at": "2026-09-08T11:00:00+00:00",
    "is_amazon_fulfilled": True,
    "marketplace_id": "A1AM78C64UM0Y8",
    "oferta_source_event_id": "bridge-oferta:abc",
    "platform": "amazon_mx",
    "price_amount": "116.0000",
    "price_currency": "MXN",
    "seller_sku": "SS-MX-1",
}
CANON_FEE_MELI = {
    "canal": "meli",
    "categoria_id": "MLM1440",
    "fetched_at": "2026-09-08T11:00:00+00:00",
    "item_id": "MLM1",
    "listing_type_id": "gold_pro",
    "oferta_source_event_id": "meli-oferta:abc",
    "platform": "meli",
    "price_amount": "116.0000",
    "price_currency": "MXN",
    "seller_sku": "SS-MELI-1",
}


def test_source_event_id_congelados():
    assert (
        construir_source_event_id("bridge-oferta", CANON_OFERTA)
        == "bridge-oferta:dd8536e4660535f2a4096a963c71578e"
    )
    assert (
        construir_source_event_id("meli-oferta", CANON_OFERTA_MELI)
        == "meli-oferta:b4e9c8efd44632b06bef084df27e56c4"
    )
    assert (
        construir_source_event_id("escenario", CANON_ESCENARIO)
        == "escenario:d4a8e5b43f92ee1f1c32d50094528189"
    )
    assert (
        construir_source_event_id("pf-fee", CANON_FEE_AMZ)
        == "pf-fee:b41743417580fe901f9e7b9872507afc"
    )
    assert (
        construir_source_event_id("meli-fee", CANON_FEE_MELI)
        == "meli-fee:bba8838cbe04c4ca5a64880600700bfa"
    )


def test_fee_outcome_canonical_unificado_igual_a_antes():
    exito = ResultadoCotizacion(
        estado="success",
        total_fees=Decimal("15.0000"),
        fee_details=[{"fee_type": "ReferralFee", "final_fee": "15.0000"}],
        fees_estimated_at=NOW,
        error_code=None,
        fetched_at=NOW,
    )
    assert construir_fee_outcome_canonical(CANON_FEE_AMZ, exito, attempted_at=NOW) == {
        **CANON_FEE_AMZ,
        "outcome": "success",
        "fees_estimated_at": NOW.isoformat(),
        "total_fees": "15.0000",
        "fee_details": [{"fee_type": "ReferralFee", "final_fee": "15.0000"}],
    }
    error = ResultadoCotizacion(
        estado="error",
        total_fees=None,
        fee_details=[],
        fees_estimated_at=None,
        error_code="fee_item_error",
        fetched_at=NOW,
    )
    assert construir_fee_outcome_canonical(CANON_FEE_MELI, error, attempted_at=NOW) == {
        **CANON_FEE_MELI,
        "outcome": "error",
        "error_code": "fee_item_error",
        "attempted_at": NOW.isoformat(),
    }


def test_partir_fees_un_solo_con_tipo_como_dato():
    detalles = (
        DetalleFee(fee_type="ReferralFee", final_fee=Decimal("5.0000")),
        DetalleFee(fee_type="SaleFee", final_fee=Decimal("12.0000")),
        DetalleFee(fee_type="FBAFees", final_fee=Decimal("10.0000")),
    )
    assert partir_fees(detalles, Decimal("27.0000"), tipo="ReferralFee") == (
        Decimal("5.0000"),
        Decimal("22.0000"),
    )
    assert partir_fees(detalles, Decimal("27.0000"), tipo="SaleFee") == (
        Decimal("12.0000"),
        Decimal("15.0000"),
    )
    assert partir_fees(detalles, Decimal("27.0000"), tipo="SaleFeeFixed") == "fee_incompatible"
