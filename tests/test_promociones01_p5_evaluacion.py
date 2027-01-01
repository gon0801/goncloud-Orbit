"""PROMOCIONES 01 P5: el evaluador puro y su paridad con el prototipo.

La paridad es obligatoria: `prototipo.evaluar` (docs/evidencia/promociones-01)
y `app.promos.evaluacion.evaluar` deben dar el mismo veredicto en cada caso de
`tests/fixtures/promociones01_casos.json`. Asi el prototipo y el codigo no
pueden divergir (plan P5).
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import json
from decimal import Decimal
from pathlib import Path

import pytest

from app.promos.evaluacion import (
    CuentaBase,
    Evaluacion,
    SinCuenta,
    evaluar,
)
from app.promos.modelo import Financiamiento, OfertaPromo, moneda_de, tipo_de

RAIZ = Path(__file__).resolve().parents[1]
FIXTURE = RAIZ / "tests" / "fixtures" / "promociones01_casos.json"
PROTOTIPO = RAIZ / "docs" / "evidencia" / "promociones-01" / "prototipo.py"

CASOS = json.loads(FIXTURE.read_text(encoding="utf-8"))


def _prototipo():
    spec = importlib.util.spec_from_file_location("prototipo_promos_p5", PROTOTIPO)
    modulo = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(modulo)
    return modulo


def _ahora() -> dt.datetime:
    return dt.datetime.fromisoformat(CASOS["ahora"])


def _observada() -> dt.datetime:
    return dt.datetime.fromisoformat(CASOS["observada_en"])


def _cuenta(caso: dict) -> CuentaBase | None:
    datos = caso["cuenta"]
    if datos is None:
        return None
    precio = Decimal(datos["precio"])
    proporcional = (
        Decimal(datos["fee_var"]) + Decimal(datos["isr"]) + Decimal(datos["ret_iva"])
    ) / precio
    return CuentaBase(
        moneda="MXN",
        precio=precio,
        costo=Decimal(datos["costo"]),
        envio=Decimal(datos["envio"]),
        fee_fijo=Decimal(datos["fee_fijo"]),
        proporcional=proporcional,
        observada_en=_observada(),
    )


def _oferta(caso: dict) -> OfertaPromo:
    plataforma = caso["plataforma"]
    tipo = tipo_de(plataforma, caso["tipo"])
    pct = caso.get("plataforma_pct")
    return OfertaPromo(
        plataforma=plataforma,
        fuente="por_promocion",
        promo_ref=caso["tipo"],
        clave_oferta="",
        tipo=tipo,
        nombre=caso["nombre"],
        inicio=None,
        fin=None,
        limite_aceptar=None,
        externo="MLM1",
        listing_id=1,
        estado="candidata",
        moneda=moneda_de(plataforma),
        precio_lista=Decimal(caso["lista"]) if caso["lista"] is not None else None,
        precio_promo=None,
        rango=None,
        descuento=None,
        cargo_promocion=None,
        financiamiento=Financiamiento(
            paga=caso.get("paga", tipo.paga_por_defecto),
            plataforma_pct=None if pct is None else Decimal(pct),
            vendedor_pct=None,
        ),
        stock_requerido=None,
        ref_plataforma=None,
    )


def _margen(caso: dict) -> dict | None:
    datos = caso["cuenta"]
    if datos is None:
        return None
    return {
        "estado": "disponible",
        "precio": Decimal(datos["precio"]),
        "fee_var": Decimal(datos["fee_var"]),
        "fee_fijo": Decimal(datos["fee_fijo"]),
        "costo": Decimal(datos["costo"]),
        "envio": Decimal(datos["envio"]),
        "isr": Decimal(datos["isr"]),
        "ret_iva": Decimal(datos["ret_iva"]),
    }


@pytest.mark.parametrize("caso", CASOS["casos"], ids=[c["nombre"] for c in CASOS["casos"]])
def test_paridad_contra_el_prototipo(caso):
    """Mismo veredicto en el prototipo y en el codigo, caso por caso."""
    prototipo = _prototipo()
    pct = caso.get("plataforma_pct")
    veredicto_prototipo, _ = prototipo.evaluar(
        caso["tipo"],
        None if caso["lista"] is None else Decimal(caso["lista"]),
        Decimal(caso["precio"]),
        None if pct is None else Decimal(pct),
        _margen(caso),
    )
    resultado = evaluar(
        _oferta(caso),
        _cuenta(caso),
        Decimal(caso["precio"]),
        Decimal(CASOS["umbral"]),
        ahora=_ahora(),
    )
    assert isinstance(resultado, Evaluacion)
    assert resultado.veredicto == veredicto_prototipo
    assert resultado.veredicto == caso["esperado"]


def test_edad_47_horas_vale_y_49_no():
    """La cuenta madura a las 48 h: 47 vale, 49 se rechaza (diseno 6.2)."""
    caso = next(c for c in CASOS["casos"] if c["nombre"] == "deal_sugerido_set_car")
    base = _cuenta(caso)
    oferta = _oferta(caso)
    ahora = _ahora()
    valida = evaluar(
        oferta,
        CuentaBase(**{**base.__dict__, "observada_en": ahora - dt.timedelta(hours=47)}),
        Decimal(caso["precio"]),
        ahora=ahora,
    )
    assert valida.veredicto == "te_cuesta_mucho"
    vencida = evaluar(
        oferta,
        CuentaBase(**{**base.__dict__, "observada_en": ahora - dt.timedelta(hours=49)}),
        Decimal(caso["precio"]),
        ahora=ahora,
    )
    assert vencida.veredicto == "sin_datos"
    assert vencida.motivo == "cuenta_vieja"

    lector_vencida = evaluar(
        oferta,
        SinCuenta(estado="disponible", observada_en=ahora, vencida=True),
        Decimal("980"),
        ahora=ahora,
    )
    assert lector_vencida.motivo == "cuenta_vieja"


def test_plataforma_sin_porcentaje_toma_el_100():
    """Quien paga `plataforma` sin porcentaje se evalua como 100 % (6.2)."""
    caso = next(c for c in CASOS["casos"] if c["nombre"] == "deal_sugerido_set_car")
    oferta = _oferta(caso)
    oferta = OfertaPromo(
        **{
            **oferta.__dict__,
            "financiamiento": Financiamiento("plataforma", None, None),
        }
    )
    sin_pct = evaluar(oferta, _cuenta(caso), Decimal("980"), ahora=_ahora())
    con_pct = evaluar(
        OfertaPromo(
            **{
                **oferta.__dict__,
                "financiamiento": Financiamiento("plataforma", Decimal(100), None),
            }
        ),
        _cuenta(caso),
        Decimal("980"),
        ahora=_ahora(),
    )
    assert sin_pct.reembolso == con_pct.reembolso == Decimal("209.00")
    assert sin_pct.veredicto == con_pct.veredicto


def test_desfase_contra_el_precio_promocional_activo():
    """Una promocion activa siembra la cuenta con el precio promocional."""
    caso = next(c for c in CASOS["casos"] if c["nombre"] == "deal_sugerido_set_car")
    oferta = _oferta(caso)
    activa = OfertaPromo(
        **{
            **oferta.__dict__,
            "estado": "activa",
            "precio_promo": Decimal("980"),
        }
    )
    base = _cuenta(caso)
    cuenta_promo = CuentaBase(**{**base.__dict__, "precio": Decimal("980")})
    resultado = evaluar(activa, cuenta_promo, Decimal("980"), ahora=_ahora())
    assert resultado.veredicto == "te_cuesta_mucho"
    # 980 esta a 17.6 % de la lista: sin la rama promocional seria desfase.
    assert resultado.motivo is None


def test_umbral_del_10_por_ciento_incluye_el_limite():
    """`venta_extra <= umbral` es «te cuesta poco» (decision 1)."""
    base = CuentaBase(
        moneda="MXN",
        precio=Decimal("1100"),
        costo=Decimal(0),
        envio=Decimal(0),
        fee_fijo=Decimal(0),
        proporcional=Decimal(0),
        observada_en=_observada(),
    )
    oferta = OfertaPromo(
        plataforma="meli",
        fuente="por_promocion",
        promo_ref="DEAL",
        clave_oferta="",
        tipo=tipo_de("meli", "DEAL"),
        nombre=None,
        inicio=None,
        fin=None,
        limite_aceptar=None,
        externo="MLM1",
        listing_id=1,
        estado="candidata",
        moneda="MXN",
        precio_lista=Decimal("1100"),
        precio_promo=None,
        rango=None,
        descuento=None,
        cargo_promocion=None,
        financiamiento=Financiamiento("vendedor", None, None),
        stock_requerido=None,
        ref_plataforma=None,
    )
    en_el_limite = evaluar(oferta, base, Decimal("1000"), ahora=_ahora())
    assert en_el_limite.venta_extra == Decimal("0.1")
    assert en_el_limite.veredicto == "te_cuesta_poco"
    arriba = evaluar(oferta, base, Decimal("999.9"), ahora=_ahora())
    assert arriba.veredicto == "te_cuesta_mucho"


def test_299_solo_aplica_a_mercado_libre():
    caso = next(c for c in CASOS["casos"] if c["nombre"] == "sin_datos_cruza_299")
    oferta_amazon = _oferta(
        {**caso, "plataforma": "amazon_mx", "tipo": "PRICE_DISCOUNT", "paga": "vendedor"}
    )
    resultado = evaluar(oferta_amazon, _cuenta(caso), Decimal("250"), ahora=_ahora())
    assert resultado.motivo != "cruza_299"
    assert resultado.veredicto in ("te_cuesta_poco", "te_cuesta_mucho")


def test_cargo_por_unidad_del_cupon_entra_por_pieza():
    """El cargo por canje de un cupon de Amazon descuenta la ganancia."""
    base = CuentaBase(
        moneda="MXN",
        precio=Decimal("1000"),
        costo=Decimal("200"),
        envio=Decimal("100"),
        fee_fijo=Decimal("50"),
        proporcional=Decimal("0.2"),
        observada_en=_observada(),
    )
    tipo = tipo_de("amazon_mx", "COUPON")
    assert tipo.cargo == "por_unidad"
    oferta = OfertaPromo(
        plataforma="amazon_mx",
        fuente="amazon_listings",
        promo_ref="COUPON",
        clave_oferta="",
        tipo=tipo,
        nombre=None,
        inicio=None,
        fin=None,
        limite_aceptar=None,
        externo="SKU-1",
        listing_id=1,
        estado="candidata",
        moneda="MXN",
        precio_lista=Decimal("1000"),
        precio_promo=None,
        rango=None,
        descuento=None,
        cargo_promocion=Decimal("15"),
        financiamiento=Financiamiento("vendedor", None, None),
        stock_requerido=None,
        ref_plataforma=None,
    )
    con_cargo = evaluar(oferta, base, Decimal("900"), ahora=_ahora())
    sin_cargo = evaluar(
        OfertaPromo(**{**oferta.__dict__, "cargo_promocion": None}),
        base,
        Decimal("900"),
        ahora=_ahora(),
    )
    assert con_cargo.cargo == Decimal("15")
    assert con_cargo.ganancia_promo == sin_cargo.ganancia_promo - Decimal("15")


def test_b8_envio_cobrado_neto_y_cupon_a_mano():
    """El envio cobrado ya neto se resta de los fijos; el cupon cobra por pieza."""
    # fijos = C 20 + L 30 + fee_fijo 0 - envio_cobrado neto 4.25 = 45.75.
    # hoy = 100*(1-0.30) - 45.75 = 24.25; promo 90 con cargo 2: 63 - 45.75 - 2 = 15.25.
    base = CuentaBase(
        moneda="USD",
        precio=Decimal("100"),
        costo=Decimal("20"),
        envio=Decimal("30"),
        fee_fijo=Decimal("0"),
        proporcional=Decimal("0.30"),
        envio_cobrado=Decimal("4.25"),
        observada_en=_observada(),
    )
    oferta = OfertaPromo(
        plataforma="amazon_us",
        fuente="amazon_listings",
        promo_ref="COUPON",
        clave_oferta="",
        tipo=tipo_de("amazon_us", "COUPON"),
        nombre=None,
        inicio=None,
        fin=None,
        limite_aceptar=None,
        externo="B0B8US",
        listing_id=1,
        estado="candidata",
        moneda="USD",
        precio_lista=Decimal("100"),
        precio_promo=None,
        rango=None,
        descuento=None,
        cargo_promocion=Decimal("2"),
        financiamiento=Financiamiento("vendedor", None, None),
        stock_requerido=None,
        ref_plataforma=None,
    )
    res = evaluar(oferta, base, Decimal("90"), ahora=_ahora())
    assert res.ganancia_hoy == Decimal("24.25")
    assert res.ganancia_promo == Decimal("15.25")
    assert res.cargo == Decimal("2")
    assert res.venta_extra == Decimal("24.25") / Decimal("15.25") - 1
