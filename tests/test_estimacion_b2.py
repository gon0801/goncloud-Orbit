"""Bloque B.2: la estimacion suma el envio cobrado de US; identidad MX/MeLi.

B4 por la funcion real `sembrar_escenario_desde_refs` con Postgres: muestra
en pesos, sin cobro o ausente deja `envio_sin_historia`; muestra completa da
el ingreso con cobro y la retencion sobre el total (cuenta a mano); cobro
cero da cuenta disponible con su componente en cero.

Identidad: con `envio_cobrado` None, `calcular_contribucion` da lo mismo que
antes en MX (fba y fbm) y MeLi: mismos componentes, orden, valores y motivos.
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from test_estimacion_s4_caja_real import _FECHA as _FECHA_S4
from test_estimacion_s4_caja_real import POL_S4_AMZ_FBA, POL_S4_AMZ_FBM, POL_S4_MELI
from test_precio02_escenario_fbm import (
    NOW,
    VALORACION,
    _costo,
    _db,
    _fee,
    _listing,
    _muestra,
    _oferta,
    _politica,
)
from test_schema import _postgres_obligatorio_ausente

from app.estimacion_repository import sembrar_escenario_desde_refs
from app.estimacion_venta import DetalleFee, EntradaCalculo, calcular_contribucion

_skip_sin_pg = pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)

_POLITICA_B4_US = {
    "universo": "amazon_us/fbm",
    "formula_version": "S4",
    "iva_divisor": "1",
    "isr_tasa": "0.10",
    "retencion_iva_tasa": "0.05",
    "referral_fee_iva_multiplicador": "1",
    "logistica": "0",
    "logistica_semantica": "L sale de precio_envio_muestra, no de esta constante",
    "precio_incluye_iva": False,
    "fee_tax_amount_requiere_politica": True,
}


def _sembrar_b4_us(
    conn, *, muestra: bool = True, moneda: str = "USD", cobro: str | None = "5.0000"
):
    pid, lid = _listing(conn, plataforma="amazon_us", sku="SS-B4-US", asin="B0B4US001")
    _costo(conn, pid, monto="20.0000", moneda="USD")
    oid = _oferta(
        conn,
        lid,
        plataforma="amazon_us",
        canal="fbm",
        sku="SS-B4-US",
        asin="B0B4US001",
        precio="100.0000",
        moneda="USD",
        evento="evt-b4-oferta",
    )
    fid = _fee(
        conn,
        oid,
        lid,
        plataforma="amazon_us",
        canal="fbm",
        sku="SS-B4-US",
        asin="B0B4US001",
        precio="100.0000",
        moneda="USD",
        total="15.0000",
        detalles=[{"fee_type": "ReferralFee", "final_fee": "15.0000"}],
        evento="evt-b4-fee",
    )
    _politica(
        conn,
        universo="amazon_us/fbm",
        settings=_POLITICA_B4_US,
        label="b4-us",
        formula_version="S4",
    )
    if muestra:
        _muestra(
            conn,
            pid,
            plataforma="amazon_us",
            valor="30.0000",
            moneda=moneda,
            cobrado=cobro,
            regla_version="b1.0",
        )
    return pid, lid, oid, fid


def _sembrar_escenario(conn, *, lid: int, oid: int, fid: int):
    return sembrar_escenario_desde_refs(
        conn,
        listing_id=lid,
        oferta_observation_id=oid,
        fee_observation_id=fid,
        valoracion_date=VALORACION,
        observed_at=NOW,
    )


@_skip_sin_pg
@pytest.mark.parametrize(
    "muestra_kwargs",
    (
        {"moneda": "MXN", "cobro": "5.0000"},
        {"moneda": "USD", "cobro": None},
        {"muestra": False},
    ),
)
def test_b4_muestra_en_pesos_sin_cobro_o_ausente_da_envio_sin_historia(muestra_kwargs):
    with _db() as conn:
        _pid, lid, oid, fid = _sembrar_b4_us(conn, **muestra_kwargs)
        esc = _sembrar_escenario(conn, lid=lid, oid=oid, fid=fid)
        assert esc.estado == "incompleta"
        assert "envio_sin_historia" in esc.motivos
        assert esc.moneda is None
        assert esc.canonical_input["entrada"]["envio_cobrado"] is None


@_skip_sin_pg
def test_b4_muestra_completa_suma_cobro_y_retiene_sobre_el_total():
    with _db() as conn:
        _pid, lid, oid, fid = _sembrar_b4_us(conn)
        esc = _sembrar_escenario(conn, lid=lid, oid=oid, fid=fid)
        assert esc.estado == "disponible"
        assert esc.motivos == ()
        assert esc.moneda == "USD"
        # Cuenta a mano: P=100, E=5 -> ingreso 105; F=15; C=20; L=30;
        # ISR 10% de 105 = 10.50; RetIVA 5% de 105 = 5.25;
        # contribucion 105 - 20 - 15 - 30 - 10.50 - 5.25 = 24.25.
        assert esc.contribucion == Decimal("24.2500")
        assert esc.contribucion_pct == Decimal("23.0952")
        nombres = [c["nombre"] for c in esc.componentes]
        assert nombres == [
            "precio_bruto",
            "ingreso_normalizado",
            "envio_cobrado",
            "fee_total",
            "fee_detalle:ReferralFee",
            "costo_original",
            "costo_normalizado",
            "logistica",
            "isr",
            "retencion_iva",
        ]
        comp = {c["nombre"]: c for c in esc.componentes}
        assert comp["precio_bruto"]["importe_normalizado"] == "100.0000"
        assert comp["ingreso_normalizado"]["importe_normalizado"] == "105.0000"
        assert comp["envio_cobrado"]["importe_normalizado"] == "5.0000"
        assert comp["fee_total"]["importe_normalizado"] == "15.0000"
        assert comp["costo_normalizado"]["importe_normalizado"] == "20.0000"
        assert comp["logistica"]["importe_normalizado"] == "30.0000"
        assert comp["isr"]["importe_normalizado"] == "10.5000"
        assert comp["retencion_iva"]["importe_normalizado"] == "5.2500"
        assert esc.canonical_input["entrada"]["envio_cobrado"] == "5.0000"


@_skip_sin_pg
def test_b4_cobro_cero_da_cuenta_disponible_con_componente_en_cero():
    with _db() as conn:
        _pid, lid, oid, fid = _sembrar_b4_us(conn, cobro="0.0000")
        esc = _sembrar_escenario(conn, lid=lid, oid=oid, fid=fid)
        assert esc.estado == "disponible"
        assert esc.motivos == ()
        # P=100, E=0: ingreso 100; ISR 10; RetIVA 5;
        # contribucion 100 - 20 - 15 - 30 - 10 - 5 = 20.
        assert esc.contribucion == Decimal("20.0000")
        assert esc.contribucion_pct == Decimal("20.0000")
        comp = {c["nombre"]: c for c in esc.componentes}
        assert comp["envio_cobrado"]["importe_normalizado"] == "0.0000"
        assert comp["ingreso_normalizado"]["importe_normalizado"] == "100.0000"
        assert esc.canonical_input["entrada"]["envio_cobrado"] == "0.0000"


def _comp(c):
    return (
        c.nombre,
        None if c.importe_original is None else str(c.importe_original),
        c.moneda_original,
        None if c.importe_normalizado is None else str(c.importe_normalizado),
        c.moneda_normalizada,
        None if c.tasa is None else str(c.tasa),
        None if c.fecha is None else c.fecha.isoformat(),
        c.fuente,
        c.pertenece_a_total,
    )


def _resumen(entrada: EntradaCalculo, pol, universo: str):
    res = calcular_contribucion(entrada, pol, valoracion_date=_FECHA_S4, universo_esperado=universo)
    return (
        res.estado,
        res.motivos,
        res.moneda,
        str(res.contribucion) if res.contribucion is not None else None,
        str(res.contribucion_pct) if res.contribucion_pct is not None else None,
        str(res.ingreso_normalizado) if res.ingreso_normalizado is not None else None,
        str(res.logistica) if res.logistica is not None else None,
        str(res.isr) if res.isr is not None else None,
        str(res.retencion_iva) if res.retencion_iva is not None else None,
        tuple(_comp(c) for c in res.componentes),
    )


def _entrada_mx_fbm(**over) -> EntradaCalculo:
    base = dict(
        precio_bruto=Decimal("989.0000"),
        precio_moneda="MXN",
        costo_original=Decimal("242.4700"),
        costo_moneda="MXN",
        costo_includes_tax=False,
        fee_total=Decimal("127.8900"),
        fee_estado="success",
        fee_detalles=(DetalleFee(fee_type="ReferralFee", final_fee=Decimal("127.8900")),),
        moneda_base="MXN",
        logistica=Decimal("91.0000"),
        logistica_origen="propio",
    )
    base.update(over)
    return EntradaCalculo(**base)


def _entrada_mx_fba(**over) -> EntradaCalculo:
    base = dict(
        precio_bruto=Decimal("1488.0000"),
        precio_moneda="MXN",
        costo_original=Decimal("309.8200"),
        costo_moneda="MXN",
        costo_includes_tax=False,
        fee_total=Decimal("256.4100"),
        fee_estado="success",
        fee_detalles=(
            DetalleFee(fee_type="ReferralFee", final_fee=Decimal("192.4100")),
            DetalleFee(fee_type="FBAFees", final_fee=Decimal("64.0000")),
        ),
        moneda_base="MXN",
        logistica=Decimal("0.0000"),
        logistica_origen="politica",
    )
    base.update(over)
    return EntradaCalculo(**base)


def _entrada_meli(**over) -> EntradaCalculo:
    base = dict(
        precio_bruto=Decimal("979.1100"),
        precio_moneda="MXN",
        costo_original=Decimal("126.2100"),
        costo_moneda="MXN",
        costo_includes_tax=False,
        fee_total=Decimal("190.9300"),
        fee_estado="success",
        fee_detalles=(DetalleFee(fee_type="SaleFee", final_fee=Decimal("190.9300")),),
        moneda_base="MXN",
        logistica=Decimal("84.5000"),
        logistica_origen="propio",
    )
    base.update(over)
    return EntradaCalculo(**base)


def test_identidad_mx_fbm_envio_cobrado_none():
    res = _resumen(_entrada_mx_fbm(), POL_S4_AMZ_FBM, "amazon_mx/fbm")
    assert res[:9] == (
        "disponible",
        (),
        "MXN",
        "417.6560",
        "42.2301",
        "989.0000",
        "91.0000",
        "21.3147",
        "68.2069",
    )
    assert res[9] == (
        ("precio_bruto", "989.0000", "MXN", "989.0000", "MXN", None, None, None, True),
        ("ingreso_normalizado", None, None, "989.0000", "MXN", None, None, None, True),
        ("fee_total", "127.8900", "MXN", "148.3524", "MXN", "1.16", None, None, True),
        ("fee_iva_referral", None, None, "20.4624", "MXN", "0.16", None, None, False),
        ("fee_detalle:ReferralFee", None, None, "127.8900", "MXN", None, None, None, False),
        ("costo_original", "242.4700", "MXN", None, None, None, None, None, True),
        ("costo_normalizado", "242.4700", "MXN", "242.4700", "MXN", None, None, None, True),
        ("logistica", None, None, "91.0000", "MXN", None, None, "propio", True),
        ("isr", None, None, "21.3147", "MXN", None, None, None, True),
        ("retencion_iva", None, None, "68.2069", "MXN", None, None, None, True),
    )


def test_identidad_mx_fba_envio_cobrado_none():
    res = _resumen(_entrada_mx_fba(), POL_S4_AMZ_FBA, "amazon_mx/fba")
    assert res[:9] == (
        "disponible",
        (),
        "MXN",
        "756.2947",
        "50.8263",
        "1488.0000",
        "0.0000",
        "32.0690",
        "102.6207",
    )
    assert res[9] == (
        ("precio_bruto", "1488.0000", "MXN", "1488.0000", "MXN", None, None, None, True),
        ("ingreso_normalizado", None, None, "1488.0000", "MXN", None, None, None, True),
        ("fee_total", "256.4100", "MXN", "287.1956", "MXN", "1.16", None, None, True),
        ("fee_iva_referral", None, None, "30.7856", "MXN", "0.16", None, None, False),
        ("fee_detalle:ReferralFee", None, None, "192.4100", "MXN", None, None, None, False),
        ("fee_detalle:FBAFees", None, None, "64.0000", "MXN", None, None, None, False),
        ("costo_original", "309.8200", "MXN", None, None, None, None, None, True),
        ("costo_normalizado", "309.8200", "MXN", "309.8200", "MXN", None, None, None, True),
        ("logistica", None, None, "0.0000", "MXN", None, None, "politica", True),
        ("isr", None, None, "32.0690", "MXN", None, None, None, True),
        ("retencion_iva", None, None, "102.6207", "MXN", None, None, None, True),
    )


def test_identidad_meli_envio_cobrado_none():
    res = _resumen(_entrada_meli(), POL_S4_MELI, "meli/meli")
    assert res[:9] == (
        "disponible",
        (),
        "MXN",
        "488.8437",
        "49.9273",
        "979.1100",
        "84.5000",
        "21.1015",
        "67.5248",
    )
    assert res[9] == (
        ("precio_bruto", "979.1100", "MXN", "979.1100", "MXN", None, None, None, True),
        ("ingreso_normalizado", None, None, "979.1100", "MXN", None, None, None, True),
        ("fee_total", None, None, "190.9300", "MXN", None, None, None, True),
        ("fee_detalle:SaleFee", None, None, "190.9300", "MXN", None, None, None, False),
        ("costo_original", "126.2100", "MXN", None, None, None, None, None, True),
        ("costo_normalizado", "126.2100", "MXN", "126.2100", "MXN", None, None, None, True),
        ("logistica", None, None, "84.5000", "MXN", None, None, "propio", True),
        ("isr", None, None, "21.1015", "MXN", None, None, None, True),
        ("retencion_iva", None, None, "67.5248", "MXN", None, None, None, True),
    )


def test_identidad_incompleta_mx_y_meli_mismos_componentes_y_motivos():
    motivos = ("logistica_fbm_pendiente", "costo_ausente")
    fbm = _resumen(
        _entrada_mx_fbm(costo_original=None, costo_moneda=None, motivos_entrada=motivos),
        POL_S4_AMZ_FBM,
        "amazon_mx/fbm",
    )
    fba = _resumen(
        _entrada_mx_fba(costo_original=None, costo_moneda=None, motivos_entrada=motivos),
        POL_S4_AMZ_FBA,
        "amazon_mx/fba",
    )
    meli = _resumen(
        _entrada_meli(costo_original=None, costo_moneda=None, motivos_entrada=motivos),
        POL_S4_MELI,
        "meli/meli",
    )
    assert fbm[:9] == (
        "incompleta",
        motivos,
        None,
        None,
        None,
        "989.0000",
        "91.0000",
        "21.3147",
        "68.2069",
    )
    assert fba[:9] == (
        "incompleta",
        motivos,
        None,
        None,
        None,
        "1488.0000",
        "0.0000",
        "32.0690",
        "102.6207",
    )
    assert meli[:9] == (
        "incompleta",
        motivos,
        None,
        None,
        None,
        "979.1100",
        "84.5000",
        "21.1015",
        "67.5248",
    )
    assert tuple(c[0] for c in fbm[9]) == (
        "precio_bruto",
        "ingreso_normalizado",
        "fee_total",
        "fee_iva_referral",
        "fee_detalle:ReferralFee",
        "logistica",
        "isr",
        "retencion_iva",
    )
    assert tuple(c[0] for c in fba[9]) == (
        "precio_bruto",
        "ingreso_normalizado",
        "fee_total",
        "fee_iva_referral",
        "fee_detalle:ReferralFee",
        "fee_detalle:FBAFees",
        "logistica",
        "isr",
        "retencion_iva",
    )
    assert tuple(c[0] for c in meli[9]) == (
        "precio_bruto",
        "ingreso_normalizado",
        "fee_total",
        "fee_detalle:SaleFee",
        "logistica",
        "isr",
        "retencion_iva",
    )
