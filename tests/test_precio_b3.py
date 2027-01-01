"""Bloque B.3: el precio objetivo usa la misma cuenta (envio cobrado).

B5: propiedad de la forma cerrada con `cobrado`, y dos casos con P* a mano.
B6: por `app.cli precio` con una cuenta de US: decision, `m_actual` e `i_valor`
contra el calculo a mano; cobro cero se evalua; cuenta vieja sin el componente
`envio_cobrado` sale `envio_sin_historia` y no mueve precio.
B8: `leer_cuentas_para_promos` + `evaluar` con cobro fijo, contra calculo a mano.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import replace
from decimal import Decimal
from itertools import product

import pytest
from helpers.pg import db_desde_template
from psycopg.types.json import Json
from test_precio_corrida import SETTINGS as _SETTINGS_CORRIDA
from test_schema import _postgres_obligatorio_ausente

from app.estimacion_reader import leer_cuenta, leer_cuentas_para_promos, leer_margenes_vigentes
from app.estimacion_repository import persistir_escenario, sembrar_escenario_desde_refs
from app.precio.objetivo import ErrorObjetivo, margen_a_precio, precio_estrella
from app.precio.tipos import Importe
from app.promos.evaluacion import CuentaBase, evaluar
from app.promos.modelo import Financiamiento, OfertaPromo, tipo_de

_skip_sin_pg = pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)


# ---------------------------------------------------------------------------
# B5: propiedad de la forma cerrada con cobrado
# ---------------------------------------------------------------------------


def test_b5_margen_a_precio_inverso_de_precio_estrella_en_la_malla():
    for costo, fijo, envio, isr, goal, ref, cobrado, (iva, incluye) in product(
        (Decimal("10"), Decimal("25.50")),
        (Decimal("0"), Decimal("5")),
        (Decimal("0"), Decimal("10")),
        (Decimal("0"), Decimal("0.0207"), Decimal("0.05")),
        (Decimal("0.10"), Decimal("0.30")),
        (Decimal("0.05"), Decimal("0.15")),
        (Decimal("0"), Decimal("3"), Decimal("7")),
        ((Decimal("1"), False), (Decimal("1.16"), True)),
    ):
        a = Decimal("1") - isr - goal
        divisor = iva if incluye else Decimal("1")
        numerador = costo + fijo + envio - cobrado * a
        denominador = a / divisor - ref
        if numerador <= 0 or denominador <= 0:
            with pytest.raises(ErrorObjetivo, match="margen_imposible"):
                precio_estrella(
                    costo,
                    fijo,
                    envio,
                    isr,
                    goal,
                    iva,
                    incluye,
                    ref,
                    cobrado=cobrado,
                )
            continue
        x = precio_estrella(
            costo,
            fijo,
            envio,
            isr,
            goal,
            iva,
            incluye,
            ref,
            cobrado=cobrado,
        )
        assert x > 0
        m = margen_a_precio(x, costo, ref, fijo, envio, isr, iva, incluye, cobrado=cobrado)
        assert abs(m - goal) <= Decimal("1e-12")


def test_b5_precio_estrella_a_mano_con_cobro():
    # US: C=10, fijo=2, L=3, r=0.10, goal=0.40, d=1, ref=0.25, E=4.
    # P* = (10 + 2 + 3 - 4*(1 - 0.10 - 0.40)) / ((1 - 0.10 - 0.40)/1 - 0.25)
    #    = (15 - 2) / (0.50 - 0.25) = 13 / 0.25 = 52.
    x = precio_estrella(
        Decimal("10"),
        Decimal("2"),
        Decimal("3"),
        Decimal("0.10"),
        Decimal("0.40"),
        Decimal("1"),
        False,
        Decimal("0.25"),
        cobrado=Decimal("4"),
    )
    assert x == Decimal("52")
    assert margen_a_precio(
        x,
        Decimal("10"),
        Decimal("0.25"),
        Decimal("2"),
        Decimal("3"),
        Decimal("0.10"),
        Decimal("1"),
        False,
        cobrado=Decimal("4"),
    ) == Decimal("0.40")


def test_b5_precio_estrella_a_mano_en_pesos_con_cobro_cero():
    # MX: C=20, fijo=5, L=15, r=0.05, goal=0.25, d=1.25, ref=0.16, E=0.
    # P* = (20 + 5 + 15) / ((1 - 0.05 - 0.25)/1.25 - 0.16) = 40 / 0.40 = 100.
    x = precio_estrella(
        Decimal("20"),
        Decimal("5"),
        Decimal("15"),
        Decimal("0.05"),
        Decimal("0.25"),
        Decimal("1.25"),
        True,
        Decimal("0.16"),
        cobrado=Decimal("0"),
    )
    assert x == Decimal("100")
    assert margen_a_precio(
        x,
        Decimal("20"),
        Decimal("0.16"),
        Decimal("5"),
        Decimal("15"),
        Decimal("0.05"),
        Decimal("1.25"),
        True,
        cobrado=Decimal("0"),
    ) == Decimal("0.25")


def test_b5_numerador_no_positivo_da_margen_imposible():
    # C=1, E=2: C + fijo + L - E*(1 - r - goal) = 1 - 2*0.90 = -0.80 <= 0.
    with pytest.raises(ErrorObjetivo, match="margen_imposible"):
        precio_estrella(
            Decimal("1"),
            Decimal("0"),
            Decimal("0"),
            Decimal("0"),
            Decimal("0.10"),
            Decimal("1"),
            False,
            Decimal("0"),
            cobrado=Decimal("2"),
        )


# ---------------------------------------------------------------------------
# Siembra US para B6 y B8 (base canonica completa)
# ---------------------------------------------------------------------------

_SKU = "SS-B3-US"
_EXT = "B0B3US001"


def _sembrar_us(
    conn,
    *,
    cobro: str = "5.0000",
    con_componente_cobro: bool = True,
    goal: str = "0.2300",
):
    from datetime import timedelta

    hoy = conn.execute("SELECT (now() AT TIME ZONE 'UTC')::date").fetchone()[0]
    ahora = conn.execute("SELECT now()").fetchone()[0]
    pid = conn.execute(
        "INSERT INTO product (odoo_sku, name) VALUES (%s, 'Producto B3 US') RETURNING id",
        (f"P-{_SKU}",),
    ).fetchone()[0]
    lid = conn.execute(
        "INSERT INTO listing (product_id, platform, external_id, seller_sku)"
        " VALUES (%s, 'amazon_us', %s, %s) RETURNING id",
        (pid, _EXT, _SKU),
    ).fetchone()[0]
    run_costo = conn.execute(
        "INSERT INTO ingest_run (source, started_at, finished_at, ok)"
        " VALUES ('accounting_sku_costs', %s, %s, true) RETURNING id",
        (ahora, ahora),
    ).fetchone()[0]
    conn.execute(
        "INSERT INTO sku_cost (product_id, cost_amount, cost_currency, includes_tax,"
        " valid_from, ingest_run_id)"
        " VALUES (%s, 20.0000, 'USD', false, %s, %s)",
        (pid, hoy - timedelta(days=30), run_costo),
    )
    fp = f"fp-{_SKU}"
    oid = conn.execute(
        "INSERT INTO estimacion_oferta_observation"
        " (listing_id, platform, seller_sku, asin, canal, price_amount, price_currency,"
        "  fetched_at, observed_at, source_event_id, canonical_input, context_fingerprint)"
        " VALUES (%s, 'amazon_us', %s, %s, 'fbm', 100.0000, 'USD', %s, %s, %s,"
        "  '{}'::jsonb, %s) RETURNING id",
        (lid, _SKU, _EXT, ahora, ahora, f"oferta-{_SKU}", fp),
    ).fetchone()[0]
    fid = conn.execute(
        "INSERT INTO estimacion_fee_observation"
        " (oferta_observation_id, listing_id, platform, seller_sku, asin, canal,"
        "  quoted_price_amount, quoted_price_currency, total_fees, fee_details,"
        "  fees_estimated_at, fetched_at, observed_at, estado, source_event_id,"
        "  canonical_input, context_fingerprint)"
        " VALUES (%s, %s, 'amazon_us', %s, %s, 'fbm', 100.0000, 'USD', 15.0000, %s,"
        "  %s, %s, %s, 'success', %s, '{}'::jsonb, %s) RETURNING id",
        (
            oid,
            lid,
            _SKU,
            _EXT,
            Json([{"fee_type": "ReferralFee", "final_fee": "15.0000"}]),
            ahora,
            ahora,
            ahora,
            f"fee-{_SKU}",
            fp,
        ),
    ).fetchone()[0]
    # La base canonica trae la politica US S4 de 0100: se cierra antes de la
    # politica simple de esta prueba (mismo dia, intervalo vacio si hace falta).
    conn.execute(
        "UPDATE estimacion_politica_version SET valid_to = GREATEST(valid_from, %s)"
        " WHERE universo = 'amazon_us/fbm' AND valid_to IS NULL",
        (hoy,),
    )
    conn.execute(
        "INSERT INTO estimacion_politica_version"
        " (created_at, label, universo, formula_version, settings, valid_from)"
        " VALUES (%s, %s, 'amazon_us/fbm', 'S4', %s, %s)",
        (
            ahora,
            f"pol-{_SKU}",
            Json(
                {
                    "iva_divisor": "1",
                    "isr_tasa": "0.10",
                    "retencion_iva_tasa": "0.05",
                    "referral_fee_iva_multiplicador": "1",
                    "logistica": "0",
                    "logistica_semantica": "L sale de precio_envio_muestra, no de esta constante",
                    "precio_incluye_iva": False,
                    "fee_tax_amount_requiere_politica": True,
                }
            ),
            hoy - timedelta(days=30),
        ),
    )
    conn.execute(
        "INSERT INTO precio_envio_muestra (product_id, platform, canal, ventana_desde,"
        " ventana_hasta, envios, percentil, valor, valor_currency, mediana,"
        " mediana_currency, p90, p90_currency, maximo, maximo_currency, origen,"
        " familia_id, donantes, regla_version, cobrado_n, cobrado_mediana,"
        " cobrado_mediana_currency)"
        " VALUES (%s, 'amazon_us', 'fbm', %s, %s, 4, 'mediana', 30.0000, 'USD',"
        "  30.0000, 'USD', 30.0000, 'USD', 30.0000, 'USD', 'propio', NULL, NULL,"
        "  'b1.0', 4, %s, 'USD')",
        (pid, hoy - timedelta(days=30), hoy, Decimal(cobro)),
    )
    observado = conn.execute("SELECT now()").fetchone()[0]
    esc = sembrar_escenario_desde_refs(
        conn,
        listing_id=lid,
        oferta_observation_id=oid,
        fee_observation_id=fid,
        valoracion_date=hoy,
        observed_at=observado,
    )
    assert esc.estado == "disponible"
    if not con_componente_cobro:
        esc = replace(
            esc,
            componentes=[c for c in esc.componentes if c["nombre"] != "envio_cobrado"],
        )
    persistir_escenario(conn, esc)
    conn.execute(
        "INSERT INTO precio_goal (listing_id, platform, margen_goal_pct, mode,"
        " valid_from, creado_por)"
        " VALUES (%s, 'amazon_us', %s, 'shadow', %s, 'test')",
        (lid, Decimal(goal), hoy - timedelta(days=30)),
    )
    conn.execute(
        "INSERT INTO spapi_price_observation (asin, platform, metric_date, observed_at,"
        " own_listing_price, own_listing_currency, buy_box_is_own)"
        " VALUES (%s, 'amazon_us', %s, %s, 100.0000, 'USD', true)",
        (_EXT, hoy, observado),
    )
    conn.execute(
        "INSERT INTO spapi_listing_estado_observation (seller_sku, platform, status,"
        " api_version, observed_at, our_price, our_price_currency, descuento_estado)"
        " VALUES (%s, 'amazon_us', 'BUYABLE', '2021-08-01', %s, NULL, NULL, 'ninguno')",
        (_SKU, observado),
    )
    settings = {
        **_SETTINGS_CORRIDA,
        "precio_modo_global": "shadow",
        "precio_modo_universo": {"amazon_us/fbm": "shadow"},
    }
    conn.execute(
        "INSERT INTO config_version (label, settings) VALUES ('b3-us', %s)",
        (Json(settings),),
    )
    despues = conn.execute("SELECT now()").fetchone()[0]
    return lid, observado, despues


def _corre_cli(monkeypatch, capsys, dsn: str) -> str:
    import app.cli as cli_mod
    from app import precio_avisos

    monkeypatch.setenv("ORBIT_DSN_DECIDE", dsn)
    monkeypatch.setattr(cli_mod, "_clientes_precio", lambda platform: (None, None, None, None))
    monkeypatch.setattr(precio_avisos, "avisar_precio", lambda *a, **k: None)
    codigo = cli_mod.main(["precio", "--platform", "amazon_us"])
    salida = capsys.readouterr()
    assert codigo == 0, salida.err
    return salida.out


@_skip_sin_pg
def test_b6_cli_precio_us_con_cobro_decision_a_mano(monkeypatch, capsys):
    # P=100, E=5 -> I=105; F=15; C=20; L=30; retenciones 10%+5% de 105 = 15.75;
    # contribucion = 105 - 20 - 15 - 30 - 15.75 = 24.25;
    # m_actual = 24.25 / 105 = 0.230952... -> NUMERIC(8,4) 0.2310.
    with db_desde_template("orbit_b3_b6", autocommit=True) as (conn, dsn):
        lid, observado, despues = _sembrar_us(conn)
        cuenta = leer_cuenta(conn, lid, as_of=despues)
        assert not isinstance(cuenta, str) and cuenta is not None
        assert cuenta.iva_divisor == Decimal("1")
        assert cuenta.precio_incluye_iva is False
        assert cuenta.componentes.ingreso == Importe(Decimal("105.0000"), "USD")
        assert cuenta.componentes.envio_cobrado == Importe(Decimal("5.0000"), "USD")
        _corre_cli(monkeypatch, capsys, dsn)
        fila = conn.execute(
            "SELECT resultado, motivo, m_actual, i_valor, i_currency::text, p_actual,"
            " c_valor, f_valor, l_valor, r_valor"
            " FROM precio_decision WHERE listing_id = %s ORDER BY id DESC LIMIT 1",
            (lid,),
        ).fetchone()
        assert fila == (
            "mantener",
            "en_tolerancia",
            Decimal("0.2310"),
            Decimal("105.0000"),
            "USD",
            Decimal("100.0000"),
            Decimal("20.0000"),
            Decimal("15.0000"),
            Decimal("30.0000"),
            Decimal("15.7500"),
        )


@_skip_sin_pg
def test_b6_cobro_cero_la_publicacion_se_evalua(monkeypatch, capsys):
    # E=0: I=100; retenciones 15% de 100 = 15; contribucion = 100-20-15-30-15 = 20;
    # m_actual = 20/100 = 0.2000, goal 0.20 -> mantener en_tolerancia.
    with db_desde_template("orbit_b3_b6_cero", autocommit=True) as (conn, dsn):
        lid, _observado, _despues = _sembrar_us(conn, cobro="0.0000", goal="0.2000")
        _corre_cli(monkeypatch, capsys, dsn)
        fila = conn.execute(
            "SELECT resultado, motivo, m_actual, i_valor, i_currency::text"
            " FROM precio_decision WHERE listing_id = %s ORDER BY id DESC LIMIT 1",
            (lid,),
        ).fetchone()
        assert fila == (
            "mantener",
            "en_tolerancia",
            Decimal("0.2000"),
            Decimal("100.0000"),
            "USD",
        )


@_skip_sin_pg
def test_b6_cuenta_vieja_sin_componente_da_envio_sin_historia(monkeypatch, capsys):
    with db_desde_template("orbit_b3_b6_vieja", autocommit=True) as (conn, dsn):
        lid, _observado, despues = _sembrar_us(conn, con_componente_cobro=False)
        assert leer_cuenta(conn, lid, as_of=despues) == "envio_sin_historia"
        margen = leer_margenes_vigentes(conn, [lid], as_of=despues)[lid]
        assert margen.situacion == "invalidado"
        assert margen.estado == "incompleta"
        assert margen.motivos == ("envio_sin_historia",)
        _corre_cli(monkeypatch, capsys, dsn)
        filas = conn.execute(
            "SELECT resultado, motivo FROM precio_decision WHERE listing_id = %s",
            (lid,),
        ).fetchall()
        assert filas == [("no_evaluado", "envio_sin_historia")]
        assert (
            conn.execute(
                "SELECT count(*) FROM precio_decision"
                " WHERE listing_id = %s AND resultado IN ('subir', 'bajar', 'mantener')",
                (lid,),
            ).fetchone()[0]
            == 0
        )
        assert conn.execute("SELECT count(*) FROM precio_cambio").fetchone()[0] == 0


# ---------------------------------------------------------------------------
# B8: promociones con envio cobrado y cobro fijo
# ---------------------------------------------------------------------------


def _oferta_cupon_us(cargo: str = "2") -> OfertaPromo:
    tipo = tipo_de("amazon_us", "COUPON")
    return OfertaPromo(
        plataforma="amazon_us",
        fuente="amazon_listings",
        promo_ref="COUPON",
        clave_oferta="",
        tipo=tipo,
        nombre=None,
        inicio=None,
        fin=None,
        limite_aceptar=None,
        externo=_EXT,
        listing_id=1,
        estado="candidata",
        moneda="USD",
        precio_lista=Decimal("100"),
        precio_promo=None,
        rango=None,
        descuento=None,
        cargo_promocion=Decimal(cargo),
        financiamiento=Financiamiento("vendedor", None, None),
        stock_requerido=None,
        ref_plataforma=None,
    )


def test_b8_ganancia_hoy_y_promocion_con_cobro_fijo_a_mano():
    # CuentaBase: P=100, C=20, L=30, fee_fijo=0, proporcional=0.30,
    # envio_cobrado neto=4.25 -> fijos = 20+30+0-4.25 = 45.75.
    # hoy = 100*0.70 - 45.75 = 24.25; promo 90 con cargo 2: 90*0.70 - 45.75 - 2 = 15.25.
    base = CuentaBase(
        moneda="USD",
        precio=Decimal("100"),
        costo=Decimal("20"),
        envio=Decimal("30"),
        fee_fijo=Decimal("0"),
        proporcional=Decimal("0.30"),
        envio_cobrado=Decimal("4.25"),
        observada_en=dt.datetime(2026, 9, 8, 11, 0, tzinfo=dt.UTC),
    )
    ahora = dt.datetime(2026, 9, 8, 12, 0, tzinfo=dt.UTC)
    res = evaluar(_oferta_cupon_us(), base, Decimal("90"), ahora=ahora)
    assert res.ganancia_hoy == Decimal("24.25")
    assert res.ganancia_promo == Decimal("15.25")
    assert res.cargo == Decimal("2")
    assert res.venta_extra == Decimal("24.25") / Decimal("15.25") - 1
    assert res.veredicto == "te_cuesta_mucho"


@_skip_sin_pg
def test_b8_leer_cuentas_para_promos_usa_envio_cobrado_neto():
    # Cuenta US de _sembrar_us: ingreso=105, retenciones=15.75 -> tasa 0.15;
    # retencion del articulo = 15.75 * 100/105 = 15.00;
    # proporcional = (fee_variable 15 + 15) / 100 = 0.30;
    # envio_cobrado neto = 5 * (1 - 0.15) = 4.25.
    with db_desde_template("orbit_b3_b8", autocommit=True) as (conn, _dsn):
        lid, _observado, despues = _sembrar_us(conn)
        base = leer_cuentas_para_promos(conn, [lid], as_of=despues)[lid]
        assert isinstance(base, CuentaBase)
        assert base.moneda == "USD"
        assert base.precio == Decimal("100.0000")
        assert base.costo == Decimal("20.0000")
        assert base.envio == Decimal("30.0000")
        assert base.fee_fijo == Decimal("0.0000")
        assert base.proporcional == Decimal("0.30")
        assert base.envio_cobrado == Decimal("4.2500")
        res = evaluar(_oferta_cupon_us("2"), base, Decimal("90"), ahora=despues)
        assert res.ganancia_hoy == Decimal("24.2500")
        assert res.ganancia_promo == Decimal("15.2500")
        assert res.cargo == Decimal("2")
        assert res.venta_extra == Decimal("24.2500") / Decimal("15.2500") - 1
