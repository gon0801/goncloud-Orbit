"""Cotizador MeLi (REPRICING 02 M.3).

`CotizadorMeli` cotiza por GET a `/sites/MLM/listing_prices` (conclusion 2
de M.0: separa porcentaje y fijo) y parte en variable/fijo. Sin red para
lo que el registro no trae; errores de plataforma son resultado, no
excepcion. Precio invalido falla fuerte, igual que `cotizar_a_precio`.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import httpx
import pytest

from app.estimacion_insumos import OfertaResuelta
from app.meli.client import ClienteMeli, MeliCredentials

AHORA = datetime(2026, 9, 8, 12, 0, 0, tzinfo=UTC)


def _creds() -> MeliCredentials:
    return MeliCredentials(access_token="tok")


def _oferta(**kwargs) -> OfertaResuelta:
    base = {
        "listing_id": 7,
        "platform": "meli",
        "seller_sku": "SKU-M3-A",
        "asin": "MLM123",
        "canal": "meli",
        "price_amount": Decimal("979.11"),
        "price_currency": "MXN",
        "fetched_at": AHORA,
        "canonical_input": {"categoria_id": "MLM1440", "listing_type_id": "gold_pro"},
        "context_fingerprint": "meli:979.11:MXN",
        "source_event_id": "meli-oferta:x",
    }
    base.update(kwargs)
    return OfertaResuelta(**base)


def _cliente(handler, **kwargs) -> ClienteMeli:
    kwargs.setdefault("backoff_base", 0.0)
    return ClienteMeli(_creds(), transport=httpx.MockTransport(handler), **kwargs, plazo_s=600)


RESPUESTA_M0 = {
    "currency_id": "MXN",
    "sale_fee_amount": 190.93,
    "sale_fee_details": {"percentage_fee": 19.5, "fixed_fee": 0, "gross_amount": 190.93},
    "listing_fee_amount": 0,
    "listing_fee_details": {"fixed_fee": 0, "gross_amount": 0},
}


def test_cotiza_por_listing_prices_y_parte_desde_montos():
    from app.meli.estimacion import CotizadorMeli

    vistas = []

    def handler(request: httpx.Request) -> httpx.Response:
        vistas.append(request)
        return httpx.Response(200, json=RESPUESTA_M0)

    cot = CotizadorMeli(_cliente(handler))
    res = cot.cotizar(_oferta(), Decimal("979.11"), ahora=lambda: AHORA)
    assert res.estado == "success"
    assert res.total_fees == Decimal("190.93")
    assert [(d["fee_type"], d["final_fee"]) for d in res.fee_details] == [
        ("SaleFee", "190.9300"),
        ("SaleFeeFixed", "0.0000"),
        ("ListingFee", "0.0000"),
    ]
    assert res.fees_estimated_at == res.fetched_at == AHORA
    assert len(vistas) == 1
    assert vistas[0].url.path == "/sites/MLM/listing_prices"
    params = dict(vistas[0].url.params)
    assert params == {
        "price": "979.11",
        "category_id": "MLM1440",
        "listing_type_id": "gold_pro",
    }


def test_cotiza_con_fijo_y_publicacion():
    from app.meli.estimacion import CotizadorMeli

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "currency_id": "MXN",
                "sale_fee_amount": 190.93,
                "sale_fee_details": {"percentage_fee": 19.0, "fixed_fee": 5},
                "listing_fee_amount": 2,
            },
        )

    cot = CotizadorMeli(_cliente(handler))
    res = cot.cotizar(_oferta(), Decimal("979.11"), ahora=lambda: AHORA)
    assert res.estado == "success"
    assert res.total_fees == Decimal("192.93")
    assert [(d["fee_type"], d["final_fee"]) for d in res.fee_details] == [
        ("SaleFee", "185.9300"),
        ("SaleFeeFixed", "5.0000"),
        ("ListingFee", "2.0000"),
    ]


def test_monto_con_mas_de_4_decimales_es_incompatible():
    from app.meli.estimacion import CotizadorMeli

    cuerpo = dict(RESPUESTA_M0)
    cuerpo["sale_fee_amount"] = 190.93666

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=cuerpo)

    cot = CotizadorMeli(_cliente(handler))
    res = cot.cotizar(_oferta(), Decimal("979.11"), ahora=lambda: AHORA)
    assert res.estado == "error"
    assert res.error_code == "fee_contrato_incompatible"


def test_universo_sin_cotizador_no_toca_red():
    from app.meli.estimacion import CotizadorMeli

    llamadas = []

    def handler(request: httpx.Request) -> httpx.Response:
        llamadas.append(request)
        return httpx.Response(200, json=RESPUESTA_M0)

    cot = CotizadorMeli(_cliente(handler))
    res = cot.cotizar(
        _oferta(platform="amazon_mx", canal="fba"), Decimal("979.11"), ahora=lambda: AHORA
    )
    assert res.estado == "error"
    assert res.error_code == "fee_universo_no_soportado"
    assert llamadas == []


def test_error_500_da_fee_error_sin_levantar():
    from app.meli.estimacion import CotizadorMeli

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"message": "x"})

    cot = CotizadorMeli(_cliente(handler, max_intentos=2))
    res = cot.cotizar(_oferta(), Decimal("979.11"), ahora=lambda: AHORA)
    assert res.estado == "error"
    assert res.error_code == "fee_error"
    assert res.total_fees is None


def test_respuesta_ilegible_da_contrato_incompatible():
    from app.meli.estimacion import CotizadorMeli

    for cuerpo in ({}, {"sale_fee_amount": "mucho"}, {"sale_fee_amount": 10}):

        def handler(request: httpx.Request, c=cuerpo) -> httpx.Response:
            return httpx.Response(200, json=c)

        cot = CotizadorMeli(_cliente(handler))
        res = cot.cotizar(_oferta(), Decimal("979.11"), ahora=lambda: AHORA)
        assert res.estado == "error"
        assert res.error_code == "fee_contrato_incompatible"


def test_listing_fee_ausente_o_moneda_distinta_es_incompatible():
    from app.meli.estimacion import CotizadorMeli

    sin_listing = dict(RESPUESTA_M0)
    del sin_listing["listing_fee_amount"]
    moneda_mala = dict(RESPUESTA_M0)
    moneda_mala["currency_id"] = "USD"
    for cuerpo in (sin_listing, moneda_mala, {"currency_id": "MXN"}):

        def handler(request: httpx.Request, c=cuerpo) -> httpx.Response:
            return httpx.Response(200, json=c)

        cot = CotizadorMeli(_cliente(handler))
        res = cot.cotizar(_oferta(), Decimal("979.11"), ahora=lambda: AHORA)
        assert res.estado == "error"
        assert res.error_code == "fee_contrato_incompatible"


def test_categoria_ausente_da_fee_incompatible_sin_red():
    from app.meli.estimacion import CotizadorMeli

    llamadas = []

    def handler(request: httpx.Request) -> httpx.Response:
        llamadas.append(request)
        return httpx.Response(200, json=RESPUESTA_M0)

    cot = CotizadorMeli(_cliente(handler))
    res = cot.cotizar(_oferta(canonical_input={}), Decimal("979.11"), ahora=lambda: AHORA)
    assert res.estado == "error"
    assert res.error_code == "fee_incompatible"
    assert llamadas == []


def test_precio_invalido_falla_fuerte():
    from app.meli.estimacion import CotizadorMeli

    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("no debe salir a red")

    cot = CotizadorMeli(_cliente(handler))
    for malo in (Decimal("0"), Decimal("-1"), Decimal("NaN"), "979.11", Decimal("979.111")):
        with pytest.raises(ValueError):
            cot.cotizar(_oferta(), malo, ahora=lambda: AHORA)


def test_partir_fees_salefee():
    from app.estimacion_venta import DetalleFee, partir_fees

    def det(tipo, monto):
        return DetalleFee(fee_type=tipo, final_fee=Decimal(monto))

    assert partir_fees(
        (det("SaleFee", "190.93"), det("SaleFeeFixed", "0"), det("ListingFee", "0")),
        Decimal("190.93"),
        tipo="SaleFee",
    ) == (Decimal("190.93"), Decimal("0"))
    assert partir_fees(
        (det("SaleFee", "100"), det("SaleFeeFixed", "5"), det("ListingFee", "2")),
        Decimal("107"),
        tipo="SaleFee",
    ) == (Decimal("100"), Decimal("7"))
    assert partir_fees((), Decimal("10"), tipo="SaleFee") == "fee_incompatible"
    assert (
        partir_fees((det("ListingFee", "10"),), Decimal("10"), tipo="SaleFee") == "fee_incompatible"
    )
    assert (
        partir_fees((det("SaleFee", "5"), det("SaleFee", "5")), Decimal("10"), tipo="SaleFee")
        == "fee_incompatible"
    )
    assert partir_fees((det("SaleFee", "0"),), Decimal("10"), tipo="SaleFee") == "fee_incompatible"


def test_canonica_fee_meli_sin_marketplace_y_estable():
    from app.estimacion_insumos import construir_source_event_id
    from app.meli.estimacion import construir_fee_canonical_input_meli

    canon = construir_fee_canonical_input_meli(_oferta())
    assert "marketplace_id" not in canon
    assert canon["categoria_id"] == "MLM1440"
    assert canon["listing_type_id"] == "gold_pro"
    assert construir_source_event_id("meli-fee", canon).startswith("meli-fee:")
    assert construir_source_event_id("meli-fee", canon) == construir_source_event_id(
        "meli-fee", dict(canon)
    )
    otro = construir_fee_canonical_input_meli(_oferta(price_amount=Decimal("100.00")))
    assert construir_source_event_id("meli-fee", otro) != construir_source_event_id(
        "meli-fee", canon
    )


# ------------------- ARREGLOS 03 P-G (la cotizacion conserva su evidencia)


def _arbol_meli_190_93():
    from app.estimacion_venta import DetalleFee

    return (
        DetalleFee(fee_type="SaleFee", final_fee=Decimal("190.9300"), tax_amount=None),
        DetalleFee(fee_type="SaleFeeFixed", final_fee=Decimal("0.0000"), tax_amount=None),
        DetalleFee(fee_type="ListingFee", final_fee=Decimal("0.0000"), tax_amount=None),
    )


def test_arreglos03_pg_fecha_original_y_desglose_viajan_completos():
    """P-G: fresca y cache usan el mismo constructor y conservan la
    evidencia. La fecha viaja ORIGINAL: una cotizacion guardada hace tres
    dias se lee con ESA fecha (nada de now() para rejuvenecerla), y el arbol
    llega entero en `Fees.detalle` con su suma igual al total."""
    from app.meli.precio_mercado import _cotizacion_de_arbol_meli
    from app.precio.tipos import Importe

    precio = Importe(Decimal("979.11"), "MXN")
    total = Decimal("190.93")
    detalles = _arbol_meli_190_93()
    vieja = datetime(2026, 9, 5, 3, 0, 0, tzinfo=UTC)  # tres dias antes que AHORA

    fresca = _cotizacion_de_arbol_meli(precio, total, detalles, AHORA)
    cache = _cotizacion_de_arbol_meli(precio, total, detalles, vieja)
    for cot, fecha in ((fresca, AHORA), (cache, vieja)):
        assert cot.error_code is None and cot.fees is not None
        assert cot.estimada_en == fecha, "la fecha de la fuente se conserva tal cual"
        assert cot.fees.detalle == detalles, "el arbol viaja completo en Fees.detalle"
        assert sum((d.final_fee for d in cot.fees.detalle), Decimal(0)) == cot.fees.total.valor
    # Fresca y cache con la MISMA fecha son equivalentes (mismo constructor).
    misma = _cotizacion_de_arbol_meli(precio, total, detalles, AHORA)
    assert fresca == misma


def test_arreglos03_pg_sin_fecha_o_suma_incoherente_no_hay_exito():
    """P-G: exito exige evidencia completa. Sin fecha de fuente o sin
    desglose, error explicito del puerto (y `_persistir_cotizacion` escribira
    `error`, jamas un success sin evidencia); con la suma distinta al total,
    `fee_no_concilia` como hoy."""
    from app.meli.precio_mercado import _cotizacion_de_arbol_meli
    from app.precio.tipos import Importe

    precio = Importe(Decimal("979.11"), "MXN")
    total = Decimal("190.93")
    detalles = _arbol_meli_190_93()
    sin_fecha = _cotizacion_de_arbol_meli(precio, total, detalles, None)
    assert (sin_fecha.error_code, sin_fecha.fees, sin_fecha.estimada_en) == (
        "fee_error:fee_sin_evidencia",
        None,
        None,
    )
    sin_arbol = _cotizacion_de_arbol_meli(precio, total, (), AHORA)
    assert (sin_arbol.error_code, sin_arbol.fees) == ("fee_error:fee_sin_evidencia", None)
    incoherente = _cotizacion_de_arbol_meli(precio, Decimal("999.99"), detalles, AHORA)
    assert (incoherente.error_code, incoherente.fees) == ("fee_error:fee_no_concilia", None)
