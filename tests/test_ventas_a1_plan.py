"""Tests puros de VENTAS 01 A1.2: reversas y desglose en ledger_plan.

Sin base de datos: `mapear_destino` y `plan_eventos` son funciones puras.
Cubre P5 y P6 del plan aprobado (diseno 2 y 3) con numeros inventados:

- P5: un cargo positivo entra con es_reversa solo si la fuente esta en la
  lista cerrada, trae pedido y ese pedido tiene un refund negativo en la misma
  copia y plataforma; el resto se rechaza y se cuenta como
  'positivo no identificado'; la venta <= 0 sigue como 'viola
  ledger_convencion_signos'.
- P6: desglose de la base de la venta (solo Amazon): MX da el ItemPrice
  exacto, US convierte con el cambio de contabilidad, promocion, envio con
  descuento, bloques de envio ausentes, y los casos sin desglose (sin
  ItemPrice, ilegible, monedas mezcladas o fuera de dominio, total <= 0,
  articulo u envio originales invalidos, total que no iguala al importe),
  contados en huecos['venta sin desglose'].
"""

from __future__ import annotations

import json
from collections import Counter
from datetime import date
from decimal import Decimal

import pytest

from app.ledger_plan import (
    DesgloseVenta,
    FilaOrigenLedger,
    _bloques_de_venta,
    _original_de,
    mapear_destino,
    plan_eventos,
)


def _bloque(monto: str, moneda: str = "MXN") -> dict:
    return {"CurrencyCode": moneda, "Amount": monto}


def _fila(**kw) -> FilaOrigenLedger:
    base = {
        "platform": "amazon",
        "order_id": "702-1",
        "event_type": "sale_gross",
        "fee_category": None,
        "sku": "SKU-1",
        "quantity": 1,
        "amount": 116.0,
        "currency": "MXN",
        "event_date": "2026-12-01 10:00:00",
        "cogs_at_sale": None,
        "raw_payload": json.dumps({"ItemPrice": _bloque("100.00"), "ItemTax": _bloque("16.00")}),
        "dedupe_key": "amazon|sale|1",
    }
    base.update(kw)
    return FilaOrigenLedger(**base)


def _venta(bloques: dict, *, amount: float, **kw) -> FilaOrigenLedger:
    return _fila(raw_payload=json.dumps(bloques), amount=amount, **kw)


def _reembolso(**kw) -> FilaOrigenLedger:
    base = {
        "event_type": "refund",
        "fee_category": "refund",
        "amount": -40.0,
        "quantity": None,
        "sku": None,
        "raw_payload": "{}",
        "dedupe_key": "amazon|refund|1",
    }
    base.update(kw)
    return _fila(**base)


def _cargo_positivo(**kw) -> FilaOrigenLedger:
    base = {
        "event_type": "fee",
        "fee_category": "referral_fee",
        "amount": 30.0,
        "quantity": None,
        "sku": None,
        "raw_payload": json.dumps({"source": "refund"}),
        "dedupe_key": "amazon|fee|1",
    }
    base.update(kw)
    return _fila(**base)


def _desglose(fila: FilaOrigenLedger) -> DesgloseVenta | None:
    ev = mapear_destino(fila)
    assert ev is not None
    return ev.desglose


# ---------------------------------------------------------------------------
# P5: reversas
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("fuente", ["refund", "fee_reversal", "audit_backfill_jun10"])
def test_p5_positivo_identificado_entra_con_su_signo(fuente):
    filas = [_reembolso(), _cargo_positivo(raw_payload=json.dumps({"source": fuente}))]
    eventos, skips, _ = plan_eventos(filas, listings={}, productos={})
    assert [(e.kind, e.amount, e.es_reversa) for e in eventos] == [
        ("refund", Decimal("-40.0000"), False),
        ("fee", Decimal("30.0000"), True),
    ]
    assert skips == Counter()


def test_p5_positivo_con_fuente_desconocida_se_rechaza_y_se_cuenta():
    filas = [_reembolso(), _cargo_positivo(raw_payload=json.dumps({"source": "otra"}))]
    eventos, skips, _ = plan_eventos(filas, listings={}, productos={})
    assert [e.kind for e in eventos] == ["refund"]
    assert skips == Counter({"positivo no identificado": 1})


def test_p5_positivo_sin_pedido_se_rechaza():
    filas = [_reembolso(), _cargo_positivo(order_id="   ")]
    eventos, skips, _ = plan_eventos(filas, listings={}, productos={})
    assert [e.kind for e in eventos] == ["refund"]
    assert skips["positivo no identificado"] == 1


def test_p5_positivo_sin_reembolso_en_la_copia_se_rechaza():
    filas = [
        _reembolso(order_id="702-2", dedupe_key="amazon|refund|otro"),
        _cargo_positivo(order_id="702-9"),
    ]
    eventos, skips, _ = plan_eventos(filas, listings={}, productos={})
    assert [e.kind for e in eventos] == ["refund"]
    assert skips["positivo no identificado"] == 1


def test_p5_reembolso_de_otra_plataforma_no_identifica_la_reversa():
    filas = [
        _reembolso(platform="meli", order_id="702-1", dedupe_key="meli|refund|1"),
        _cargo_positivo(platform="amazon", order_id="702-1"),
    ]
    eventos, skips, _ = plan_eventos(filas, listings={}, productos={})
    assert [e.platform for e in eventos] == ["meli"]
    assert skips["positivo no identificado"] == 1


def test_p5_reembolso_positivo_no_cuenta_como_reembolso():
    filas = [
        _reembolso(amount=40.0, dedupe_key="amazon|refund|pos"),
        _cargo_positivo(),
    ]
    eventos, skips, _ = plan_eventos(filas, listings={}, productos={})
    assert eventos == []
    assert skips == Counter({"positivo no identificado": 2})


def test_p5_venta_cero_o_negativa_sige_violando_signos():
    filas = [
        _fila(amount=0.0, dedupe_key="a"),
        _fila(amount=-10.0, dedupe_key="b"),
    ]
    eventos, skips, _ = plan_eventos(filas, listings={}, productos={})
    assert eventos == []
    assert skips == Counter({"viola ledger_convencion_signos": 2})


# ---------------------------------------------------------------------------
# P6: desglose de la base de la venta
# ---------------------------------------------------------------------------


def test_p6_mx_da_el_item_price_exacto():
    fila = _venta(
        {
            "ItemPrice": _bloque("1000.00"),
            "ItemTax": _bloque("160.00"),
            "ShippingPrice": _bloque("50.00"),
            "ShippingTax": _bloque("8.00"),
        },
        amount=1218.0,
    )
    assert _desglose(fila) == DesgloseVenta(
        articulo=Decimal("1000.0000"),
        envio_cobrado=Decimal("50.0000"),
        articulo_original=Decimal("1000.00"),
        envio_cobrado_original=Decimal("50.00"),
        moneda_original="MXN",
    )


def test_p6_us_bloques_en_dolares_e_importe_en_pesos():
    fila = _venta(
        {
            "ItemPrice": _bloque("120.00", "USD"),
            "ItemTax": _bloque("9.60", "USD"),
            "ShippingPrice": _bloque("5.00", "USD"),
            "ShippingTax": _bloque("0.40", "USD"),
            "PromotionDiscount": _bloque("10.00", "USD"),
        },
        amount=2332.5,
        currency="MXN",
        platform="amazon_us",
        dedupe_key="amazon_us|sale|1",
    )
    ev = mapear_destino(fila)
    assert ev is not None
    assert ev.platform == "amazon_us" and ev.amount_currency == "MXN"
    assert (ev.amount_original, ev.amount_original_currency) == (Decimal("125.0000"), "USD")
    assert ev.desglose == DesgloseVenta(
        articulo=Decimal("2052.6000"),
        envio_cobrado=Decimal("93.3000"),
        articulo_original=Decimal("110.00"),
        envio_cobrado_original=Decimal("5.00"),
        moneda_original="USD",
    )


def test_p6_promocion_descuenta_del_articulo():
    fila = _venta(
        {
            "ItemPrice": _bloque("100.00"),
            "ItemTax": _bloque("16.00"),
            "PromotionDiscount": _bloque("10.00"),
            "PromotionDiscountTax": _bloque("1.60"),
        },
        amount=104.4,
    )
    assert _desglose(fila) == DesgloseVenta(
        articulo=Decimal("90.0000"),
        envio_cobrado=Decimal("0.0000"),
        articulo_original=Decimal("90.00"),
        envio_cobrado_original=Decimal("0"),
        moneda_original="MXN",
    )


def test_p6_envio_con_descuento():
    fila = _venta(
        {
            "ItemPrice": _bloque("100.00"),
            "ItemTax": _bloque("16.00"),
            "ShippingPrice": _bloque("20.00"),
            "ShippingTax": _bloque("1.60"),
            "ShippingDiscount": _bloque("5.00"),
            "ShippingDiscountTax": _bloque("0.80"),
        },
        amount=131.8,
    )
    assert _desglose(fila) == DesgloseVenta(
        articulo=Decimal("100.0000"),
        envio_cobrado=Decimal("15.0000"),
        articulo_original=Decimal("100.00"),
        envio_cobrado_original=Decimal("15.00"),
        moneda_original="MXN",
    )


def test_p6_sin_bloques_de_envio_valen_cero():
    fila = _venta(
        {"ItemPrice": _bloque("100.00"), "ItemTax": _bloque("16.00")},
        amount=116.0,
    )
    assert _desglose(fila) == DesgloseVenta(
        articulo=Decimal("100.0000"),
        envio_cobrado=Decimal("0.0000"),
        articulo_original=Decimal("100.00"),
        envio_cobrado_original=Decimal("0"),
        moneda_original="MXN",
    )


def test_p6_sin_item_price_no_hay_desglose():
    filas = [
        _venta({"ItemTax": _bloque("16.00")}, amount=16.0, dedupe_key="sin-ip"),
        _venta(
            {"ItemPrice": None, "ItemTax": _bloque("16.00")},
            amount=16.0,
            dedupe_key="ip-null",
        ),
    ]
    eventos, _, huecos = plan_eventos(filas, listings={}, productos={})
    assert [e.desglose for e in eventos] == [None, None]
    assert huecos["venta sin desglose"] == 2


def test_p6_bloque_ilegible_no_hay_desglose():
    filas = [
        _venta(
            {"ItemPrice": _bloque("100.00"), "ItemTax": {"CurrencyCode": "MXN", "Amount": "x"}},
            amount=116.0,
            dedupe_key="ilegible-1",
        ),
        _venta(
            {"ItemPrice": _bloque("100.00"), "ItemTax": "16.00"},
            amount=116.0,
            dedupe_key="ilegible-2",
        ),
    ]
    eventos, _, huecos = plan_eventos(filas, listings={}, productos={})
    assert [e.desglose for e in eventos] == [None, None]
    assert huecos["venta sin desglose"] == 2


def test_p6_monedas_mezcladas_o_fuera_de_dominio_no_hay_desglose():
    mezclada = _venta(
        {"ItemPrice": _bloque("100.00"), "ItemTax": _bloque("16.00", "USD")},
        amount=116.0,
        dedupe_key="mezcla",
    )
    fuera_de_dominio = _venta(
        {"ItemPrice": _bloque("100.00", "EUR")}, amount=116.0, dedupe_key="eur"
    )
    assert _desglose(mezclada) is None
    assert _desglose(fuera_de_dominio) is None


def test_p6_total_cero_no_hay_desglose():
    fila = _venta(
        {"ItemPrice": _bloque("100.00"), "PromotionDiscount": _bloque("100.00")},
        amount=100.0,
        dedupe_key="total-cero",
    )
    assert _desglose(fila) is None


def test_p6_articulo_original_no_positivo_o_envio_negativo_no_hay_desglose():
    articulo = _venta(
        {
            "ItemPrice": _bloque("10.00"),
            "PromotionDiscount": _bloque("20.00"),
            "ShippingPrice": _bloque("50.00"),
        },
        amount=40.0,
        dedupe_key="articulo-neg",
    )
    envio = _venta(
        {"ItemPrice": _bloque("100.00"), "ShippingDiscount": _bloque("5.00")},
        amount=95.0,
        dedupe_key="envio-neg",
    )
    assert _desglose(articulo) is None
    assert _desglose(envio) is None


def test_p6_total_distinto_del_importe_en_misma_moneda_no_hay_desglose():
    fila = _venta({"ItemPrice": _bloque("100.00")}, amount=110.0, dedupe_key="no-cuadra")
    eventos, _, huecos = plan_eventos([fila], listings={}, productos={})
    assert eventos[0].desglose is None
    assert huecos["venta sin desglose"] == 1

    # La tolerancia es de un centavo: justo un centavo si cuadra.
    borde = _venta({"ItemPrice": _bloque("100.00")}, amount=100.01, dedupe_key="borde")
    assert _desglose(borde) is not None


def test_p6_meli_no_tiene_desglose_ni_cuenta_en_huecos():
    fila = _venta(
        {"ItemPrice": _bloque("100.00")},
        amount=100.0,
        platform="meli",
        dedupe_key="meli|sale|1",
    )
    eventos, _, huecos = plan_eventos([fila], listings={}, productos={})
    assert eventos[0].platform == "meli"
    assert eventos[0].desglose is None
    assert huecos["venta sin desglose"] == 0


def test_p6_venta_amazon_con_desglose_no_cuenta_en_huecos():
    _, _, huecos = plan_eventos([_fila()], listings={}, productos={})
    assert huecos["venta sin desglose"] == 0


# ---------------------------------------------------------------------------
# _original_de sigue igual y comparte el recorrido de los bloques
# ---------------------------------------------------------------------------


def test_a12_bloques_de_venta_devuelve_leidos_moneda_y_total():
    bloques, moneda, total = _bloques_de_venta(
        {
            "ItemPrice": _bloque("120.00", "USD"),
            "PromotionDiscount": _bloque("10.00", "USD"),
            "ShippingPrice": None,
        }
    )
    assert bloques == {
        "ItemPrice": Decimal("120.00"),
        "PromotionDiscount": Decimal("10.00"),
    }
    assert moneda == "USD"
    assert total == Decimal("110.00")
    assert _bloques_de_venta({"ItemTax": {"CurrencyCode": "MXN", "Amount": "x"}}) == (
        None,
        None,
        None,
    )
    assert _bloques_de_venta({}) == (None, None, None)


def test_a12_original_de_devuelve_lo_mismo_que_antes():
    dia = date(2026, 12, 1)
    usd = {
        "ItemPrice": _bloque("120.00", "USD"),
        "ItemTax": _bloque("9.60", "USD"),
        "ShippingPrice": _bloque("5.00", "USD"),
        "ShippingTax": _bloque("0.40", "USD"),
        "PromotionDiscount": _bloque("10.00", "USD"),
        "fx_source": "exact",
    }
    assert _original_de(usd, "sale", "MXN", dia) == (Decimal("125.0000"), "USD", dia)
    assert _original_de(usd, "sale", "USD", dia) == (None, None, None)
    mezcla = {"ItemPrice": _bloque("10.00", "USD"), "ItemTax": _bloque("1.00", "MXN")}
    assert _original_de(mezcla, "sale", "MXN", dia) == (None, None, None)
    sin_total = {"ItemPrice": _bloque("0.00", "USD")}
    assert _original_de(sin_total, "sale", "MXN", dia) == (None, "USD", None)
    cargo = _original_de({"orig_currency": "USD", "fx_source": "exact"}, "fee", "MXN", dia)
    assert cargo == (None, "USD", dia)
