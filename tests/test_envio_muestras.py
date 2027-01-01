"""Job diario de muestras de envio (REPRICING 02 F.2, seccion O).

Lee los cargos `shipping_fee` de la ventana, mapea cada orden a su unico
producto por las ventas de la misma orden y escribe una `precio_envio_muestra`
por producto con publicacion. Solo inserta si la muestra cambio: correrlo dos
veces el mismo dia no escribe nada la segunda.

B.1: en US el costo va en dolares con la tasa de cada dia del cargo y la
muestra guarda el envio cobrado al cliente (suma del desglose de sus ventas).
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from test_precio02_base import _db, _dsn_base, _dsn_de_db
from test_schema import _postgres_obligatorio_ausente

from app.envio_muestras import main, refrescar_muestras

_skip_sin_pg = pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)

HOY = date(2026, 10, 1)
DIA = date(2026, 9, 1)
VIEJO = date(2026, 1, 5)

_SETTINGS = {
    "precio_modo_global": "shadow",
    "precio_modo_universo": {"amazon_us/fbm": "shadow"},
    "precio_goal_min_pct": "0.10",
    "precio_goal_max_pct": "0.60",
    "precio_freno_dias_error": 3,
    "precio_catalogo_max_dias_sin_reportar": 3,
    "precio_aviso_dias_sin_evaluar": 3,
    "precio_fusible_frac": "0.50",
    "precio_fusible_min_movimientos": 10,
    "precio_insumo_salto_pct": "0.05",
    "precio_insumo_salto_frac": "0.30",
    "precio_corte_errores_consecutivos": 5,
    "precio_senal_trafico_min": 200,
    "precio_cohorte_caida_pct": "0.25",
    "precio_envio_ventana_dias": 180,
}


def _run(conn) -> int:
    return conn.execute("INSERT INTO ingest_run (source) VALUES ('f2') RETURNING id").fetchone()[0]


def _config(conn) -> None:
    from psycopg.types.json import Json

    conn.execute(
        "INSERT INTO config_version (label, settings) VALUES ('b1', %s)",
        (Json(_SETTINGS),),
    )


def _corre_main(monkeypatch, capsys, conn, plataforma: str, canal: str) -> str:
    monkeypatch.setenv("ORBIT_DSN_DECIDE", _dsn_de_db(_dsn_base(), conn.info.dbname))
    codigo = main(["--platform", plataforma, "--canal", canal])
    capturado = capsys.readouterr()
    assert codigo == 0, capturado.err
    return capturado.out


def _dia_semana(hoy: date, weekday: int, *, al_menos: int) -> date:
    base = hoy - timedelta(days=al_menos)
    return base - timedelta(days=(base.weekday() - weekday) % 7)


def _fx(conn, dia: date, tasa: str) -> None:
    conn.execute(
        "INSERT INTO fx_rate (rate_date, base_currency, quote_currency, rate)"
        " VALUES (%s, 'USD', 'MXN', %s)",
        (dia, Decimal(tasa)),
    )


def _producto_us(conn, sku: str) -> tuple[int, int]:
    pid = conn.execute(
        "INSERT INTO product (odoo_sku, name) VALUES (%s, 'Producto B.1') RETURNING id",
        (sku,),
    ).fetchone()[0]
    lid = conn.execute(
        "INSERT INTO listing (product_id, platform, external_id, seller_sku)"
        " VALUES (%s, 'amazon_us', %s, %s) RETURNING id",
        (pid, f"US{sku}", sku),
    ).fetchone()[0]
    return pid, lid


def _familia_us(conn, slug: str, productos: list[int]) -> int:
    fid = conn.execute(
        "INSERT INTO familia (platform, nombre, slug) VALUES ('amazon_us', %s, %s) RETURNING id",
        (slug, slug),
    ).fetchone()[0]
    for pid in productos:
        conn.execute(
            "INSERT INTO producto_familia (product_id, platform, familia_id)"
            " VALUES (%s, 'amazon_us', %s)",
            (pid, fid),
        )
    return fid


def _venta_us(conn, run: int, *, orden: str, producto: int | None, dia: date, n: int = 0) -> int:
    origen = f"v|amazon_us|{orden}|{producto}"
    if n:
        origen = f"{origen}|{n}"
    return conn.execute(
        "INSERT INTO ledger_event (platform, kind, event_date, order_id, product_id,"
        " quantity, amount, amount_currency, source_event_id, ingest_run_id)"
        " VALUES ('amazon_us', 'sale', %s, %s, %s, 1, 100.0, 'MXN', %s, %s) RETURNING id",
        (dia, orden, producto, origen, run),
    ).fetchone()[0]


def _desglose(
    conn,
    evento: int,
    run: int,
    *,
    cobro: str,
    moneda_libro: str = "MXN",
    moneda_original: str = "USD",
) -> None:
    conn.execute(
        "INSERT INTO ledger_venta_desglose (ledger_event_id, articulo, envio_cobrado,"
        " moneda, articulo_original, envio_cobrado_original, moneda_original, ingest_run_id)"
        " VALUES (%s, 100, %s, %s, 100, %s, %s, %s)",
        (evento, Decimal(cobro), moneda_libro, Decimal(cobro), moneda_original, run),
    )


def _cargo_us(
    conn,
    run: int,
    *,
    orden: str,
    fuente: str,
    monto: str,
    dia: date,
    n: int = 0,
    reversa: bool = False,
) -> int:
    if fuente == "shipping_label":
        origen = f"amazon|shipping_label|{orden}|{dia.isoformat()}"
    else:
        subtipo = {
            "labman_label": "LabmanLabelPurchase",
            "mfn_postage": "MFNPostageFee",
            "shipping_hb": "ShippingHB",
            "otros": "ShippingChargeback",
        }[fuente]
        origen = f"amazon|finance|fee|{orden}|SKU-B1|{subtipo}"
    if n:
        origen = f"{origen}|{n}"
    if reversa:
        origen = f"{origen}|reversa"
    return conn.execute(
        "INSERT INTO ledger_event (platform, kind, event_date, order_id, amount,"
        " amount_currency, fee_type, source_event_id, ingest_run_id, es_reversa)"
        " VALUES ('amazon_us', 'fee', %s, %s, %s, 'MXN', 'shipping_fee', %s, %s, %s)"
        " RETURNING id",
        (dia, orden, Decimal(monto), origen, run, reversa),
    ).fetchone()[0]


def _venta(conn, run: int, *, orden: str, producto: int | None, dia: date = DIA) -> None:
    conn.execute(
        "INSERT INTO ledger_event (platform, kind, event_date, order_id, product_id,"
        " quantity, amount, amount_currency, source_event_id, ingest_run_id)"
        " VALUES ('amazon_mx', 'sale', %s, %s, %s, 1, 980.0, 'MXN', %s, %s)",
        (dia, orden, producto, f"v|{orden}|{producto}", run),
    )


def _cargo(
    conn,
    run: int,
    *,
    orden: str,
    fuente: str,
    monto: str,
    dia: date = DIA,
    n: int = 0,
) -> None:
    if fuente == "shipping_label":
        origen = f"amazon|shipping_label|{orden}|{dia.isoformat()}"
    else:
        subtipo = {
            "labman_label": "LabmanLabelPurchase",
            "mfn_postage": "MFNPostageFee",
            "shipping_hb": "ShippingHB",
            "otros": "ShippingChargeback",
        }[fuente]
        origen = f"amazon|finance|fee|{orden}|SKU-F2|{subtipo}"
    if n:
        origen = f"{origen}|{n}"
    conn.execute(
        "INSERT INTO ledger_event (platform, kind, event_date, order_id, amount,"
        " amount_currency, fee_type, source_event_id, ingest_run_id)"
        " VALUES ('amazon_mx', 'fee', %s, %s, %s, 'MXN', 'shipping_fee', %s, %s)",
        (dia, orden, Decimal(monto), origen, run),
    )


def _familia(conn, slug: str, productos: list[int]) -> int:
    fid = conn.execute(
        "INSERT INTO familia (platform, nombre, slug) VALUES ('amazon_mx', %s, %s) RETURNING id",
        (slug, slug),
    ).fetchone()[0]
    for pid in productos:
        conn.execute(
            "INSERT INTO producto_familia (product_id, platform, familia_id)"
            " VALUES (%s, 'amazon_mx', %s)",
            (pid, fid),
        )
    return fid


def _muestras(conn, pid: int | None = None) -> list[tuple]:
    where = "" if pid is None else " WHERE product_id = %s"
    params = () if pid is None else (pid,)
    return conn.execute(
        "SELECT product_id, platform, canal, origen, valor, valor_currency, envios,"
        " donantes, familia_id, ventana_desde, ventana_hasta, mediana, p90, maximo,"
        " regla_version, percentil, excl_multiproducto, excl_sin_producto, cargos_otros,"
        " cobrado_n, cobrado_mediana, cobrado_mediana_currency"
        f" FROM precio_envio_muestra{where} ORDER BY id",
        params,
    ).fetchall()


def _producto(conn, sku: str) -> tuple[int, int]:
    pid = conn.execute(
        "INSERT INTO product (odoo_sku, name) VALUES (%s, 'Producto F.2') RETURNING id",
        (sku,),
    ).fetchone()[0]
    lid = conn.execute(
        "INSERT INTO listing (product_id, platform, external_id, seller_sku)"
        " VALUES (%s, 'amazon_mx', %s, %s) RETURNING id",
        (pid, f"B0{sku}", sku),
    ).fetchone()[0]
    return pid, lid


@_skip_sin_pg
def test_orden_propia_da_muestra_propia():
    with _db() as conn:
        pid, _lid = _producto(conn, "SKU-F2-P1")
        run = _run(conn)
        _venta(conn, run, orden="702-f2-p1", producto=pid)
        _cargo(conn, run, orden="702-f2-p1", fuente="shipping_label", monto="-450")
        _cargo(conn, run, orden="702-f2-p1", fuente="labman_label", monto="-449")
        _cargo(conn, run, orden="702-f2-p1", fuente="shipping_hb", monto="-80")
        excl = refrescar_muestras(conn, "amazon_mx", "fbm", hoy=HOY, ventana_dias=180)
        assert (excl.ordenes_multiproducto, excl.ordenes_sin_producto, excl.cargos_otros) == (
            0,
            0,
            0,
        )
        (fila,) = _muestras(conn, pid)
        assert fila[3] == "propio"
        assert (fila[4], fila[5]) == (Decimal("530.0000"), "MXN")
        assert fila[6] == 1
        assert fila[7] is None
        assert fila[8] is None
        assert (fila[9], fila[10]) == (date(2026, 4, 4), date(2026, 9, 30))
        assert fila[11] == Decimal("530.0000")
        assert fila[14] == "b1.0"
        assert fila[15] == "mediana"
        assert (fila[19], fila[20], fila[21]) == (None, None, None)


@_skip_sin_pg
def test_orden_multiproducto_no_entra_y_se_cuenta():
    with _db() as conn:
        p1, _l1 = _producto(conn, "SKU-F2-M1")
        p2, _l2 = _producto(conn, "SKU-F2-M2")
        run = _run(conn)
        _venta(conn, run, orden="702-f2-m", producto=p1)
        _venta(conn, run, orden="702-f2-m", producto=p2)
        _cargo(conn, run, orden="702-f2-m", fuente="mfn_postage", monto="-91")
        excl = refrescar_muestras(conn, "amazon_mx", "fbm", hoy=HOY, ventana_dias=180)
        assert excl.ordenes_multiproducto == 1
        assert _muestras(conn) == []


@_skip_sin_pg
def test_orden_sin_producto_se_cuenta():
    with _db() as conn:
        _producto(conn, "SKU-F2-S1")
        run = _run(conn)
        _venta(conn, run, orden="702-f2-s", producto=None)
        _cargo(conn, run, orden="702-f2-s", fuente="mfn_postage", monto="-91")
        excl = refrescar_muestras(conn, "amazon_mx", "fbm", hoy=HOY, ventana_dias=180)
        assert excl.ordenes_sin_producto == 1
        assert _muestras(conn) == []


@_skip_sin_pg
def test_cargo_otros_se_cuenta_y_no_entra_al_costo():
    with _db() as conn:
        pid, _lid = _producto(conn, "SKU-F2-O1")
        run = _run(conn)
        _venta(conn, run, orden="702-f2-o", producto=pid)
        _cargo(conn, run, orden="702-f2-o", fuente="mfn_postage", monto="-91")
        _cargo(conn, run, orden="702-f2-o", fuente="otros", monto="-44")
        excl = refrescar_muestras(conn, "amazon_mx", "fbm", hoy=HOY, ventana_dias=180)
        assert excl.cargos_otros == 1
        (fila,) = _muestras(conn, pid)
        assert (fila[3], fila[4]) == ("propio", Decimal("91.0000"))
        assert fila[18] == 1


@_skip_sin_pg
def test_sin_propios_con_familia_da_familia():
    with _db() as conn:
        p1, _l1 = _producto(conn, "SKU-F2-F1")
        p2, _l2 = _producto(conn, "SKU-F2-F2")
        p3, _l3 = _producto(conn, "SKU-F2-F3")
        fid = _familia(conn, "f2_hermanos", [p1, p2, p3])
        run = _run(conn)
        _venta(conn, run, orden="702-f2-f2", producto=p2)
        _cargo(conn, run, orden="702-f2-f2", fuente="mfn_postage", monto="-100")
        _venta(conn, run, orden="702-f2-f3", producto=p3)
        _cargo(conn, run, orden="702-f2-f3", fuente="mfn_postage", monto="-200")
        refrescar_muestras(conn, "amazon_mx", "fbm", hoy=HOY, ventana_dias=180)
        (fila,) = _muestras(conn, p1)
        assert fila[3] == "familia"
        assert fila[4] == Decimal("150.0000")
        assert fila[7] == 2
        assert fila[8] == fid


@_skip_sin_pg
def test_sin_familia_da_marketplace():
    with _db() as conn:
        p1, _l1 = _producto(conn, "SKU-F2-K1")
        p2, _l2 = _producto(conn, "SKU-F2-K2")
        run = _run(conn)
        _venta(conn, run, orden="702-f2-k2", producto=p2)
        _cargo(conn, run, orden="702-f2-k2", fuente="mfn_postage", monto="-120")
        refrescar_muestras(conn, "amazon_mx", "fbm", hoy=HOY, ventana_dias=180)
        (fila,) = _muestras(conn, p1)
        assert fila[3] == "marketplace"
        assert fila[4] == Decimal("120.0000")
        assert fila[7] == 1
        assert fila[8] is None


@_skip_sin_pg
def test_sin_envios_en_el_universo_no_hay_muestra():
    with _db() as conn:
        _producto(conn, "SKU-F2-N1")
        _run(conn)
        excl = refrescar_muestras(conn, "amazon_mx", "fbm", hoy=HOY, ventana_dias=180)
        assert (excl.ordenes_multiproducto, excl.ordenes_sin_producto, excl.cargos_otros) == (
            0,
            0,
            0,
        )
        assert _muestras(conn) == []


@_skip_sin_pg
def test_segunda_corrida_no_escribe():
    with _db() as conn:
        pid, _lid = _producto(conn, "SKU-F2-D1")
        run = _run(conn)
        _venta(conn, run, orden="702-f2-d", producto=pid)
        _cargo(conn, run, orden="702-f2-d", fuente="mfn_postage", monto="-91")
        refrescar_muestras(conn, "amazon_mx", "fbm", hoy=HOY, ventana_dias=180)
        refrescar_muestras(conn, "amazon_mx", "fbm", hoy=HOY, ventana_dias=180)
        assert len(_muestras(conn, pid)) == 1


@_skip_sin_pg
def test_muestra_cambiada_agrega_fila():
    with _db() as conn:
        pid, _lid = _producto(conn, "SKU-F2-C1")
        run = _run(conn)
        _venta(conn, run, orden="702-f2-c1", producto=pid)
        _cargo(conn, run, orden="702-f2-c1", fuente="mfn_postage", monto="-100")
        refrescar_muestras(conn, "amazon_mx", "fbm", hoy=HOY, ventana_dias=180)
        _venta(conn, run, orden="702-f2-c2", producto=pid)
        _cargo(conn, run, orden="702-f2-c2", fuente="mfn_postage", monto="-300")
        refrescar_muestras(conn, "amazon_mx", "fbm", hoy=HOY, ventana_dias=180)
        filas = _muestras(conn, pid)
        assert [f[4] for f in filas] == [Decimal("100.0000"), Decimal("200.0000")]


@_skip_sin_pg
def test_fuera_de_ventana_no_entra():
    with _db() as conn:
        pid, _lid = _producto(conn, "SKU-F2-V1")
        run = _run(conn)
        _venta(conn, run, orden="702-f2-v", producto=pid, dia=VIEJO)
        _cargo(conn, run, orden="702-f2-v", fuente="mfn_postage", monto="-91", dia=VIEJO)
        refrescar_muestras(conn, "amazon_mx", "fbm", hoy=HOY, ventana_dias=180)
        assert _muestras(conn) == []


def test_main_sin_dsn_sale_2(monkeypatch):
    monkeypatch.delenv("ORBIT_DSN_DECIDE", raising=False)
    assert main(["--platform", "amazon_mx", "--canal", "fbm"]) == 2


@_skip_sin_pg
def test_meli_cubre_cada_miembro_activo():
    # El escenario meli se cuenta por miembro activo: el miembro que no es el
    # producto de la publicacion tambien necesita su muestra.
    with _db() as conn:
        principal, variante, inactiva = (
            conn.execute(
                "INSERT INTO product (odoo_sku, name) VALUES (%s, 'Producto F.2') RETURNING id",
                (sku,),
            ).fetchone()[0]
            for sku in ("SKU-F2-ML-A", "SKU-F2-ML-B", "SKU-F2-ML-C")
        )
        lid = conn.execute(
            "INSERT INTO listing (product_id, platform, external_id, seller_sku)"
            " VALUES (%s, 'meli', 'MLM-F2-1', 'SKU-F2-ML-A') RETURNING id",
            (principal,),
        ).fetchone()[0]
        for pid, sku, activo in (
            (principal, "SKU-F2-ML-A", True),
            (variante, "SKU-F2-ML-B", True),
            (inactiva, "SKU-F2-ML-C", False),
        ):
            conn.execute(
                "INSERT INTO listing_miembro"
                " (listing_id, platform, variante_ext, seller_sku, product_id, activo, visto_at)"
                " VALUES (%s, 'meli', %s, %s, %s, %s, now())",
                (lid, f"v-{sku}", sku, pid, activo),
            )
        run = _run(conn)
        conn.execute(
            "INSERT INTO ledger_event (platform, kind, event_date, order_id, product_id,"
            " quantity, amount, amount_currency, source_event_id, ingest_run_id)"
            " VALUES ('meli', 'sale', %s, 'ML-F2-1', %s, 1, 980.0, 'MXN', 'v|ML-F2-1', %s)",
            (DIA, principal, run),
        )
        conn.execute(
            "INSERT INTO ledger_event (platform, kind, event_date, order_id, amount,"
            " amount_currency, fee_type, source_event_id, ingest_run_id)"
            " VALUES ('meli', 'fee', %s, 'ML-F2-1', -120, 'MXN', 'shipping_fee',"
            " 'meli|fee|ML-F2-1|envio', %s)",
            (DIA, run),
        )
        refrescar_muestras(conn, "meli", "meli", hoy=HOY, ventana_dias=180)
        filas = _muestras(conn)
        por_producto = {f[0]: (f[3], f[4]) for f in filas}
        assert por_producto == {
            principal: ("propio", Decimal("120.0000")),
            variante: ("marketplace", Decimal("120.0000")),
        }
        assert all((f[19], f[20], f[21]) == (None, None, None) for f in filas)


@_skip_sin_pg
def test_b1_costo_en_dolares_con_la_tasa_de_cada_dia(monkeypatch, capsys):
    # B1: cada cargo en pesos se convierte con la tasa de SU dia (USD->MXN
    # mas reciente hasta ese dia, antiguedad maxima 3). El sabado usa la del
    # viernes y el lunes tambien (3 dias); el martes (4 dias) no entra y se
    # cuenta. La tasa de hoy es 100 y NO se usa.
    # Cuenta a mano: A 100/10=10, B 400/20=20, C 600/20=30, D 200/20=10.
    # Valores [10,10,20,30]: mediana 15, p90 y maximo 30, 4 pedidos.
    hoy = datetime.now(UTC).date()
    sabado = _dia_semana(hoy, 5, al_menos=9)
    viernes = sabado - timedelta(days=1)
    jueves = viernes - timedelta(days=1)
    lunes = viernes + timedelta(days=3)
    martes = viernes + timedelta(days=4)
    with _db() as conn:
        _config(conn)
        pid, _lid = _producto_us(conn, "SKU-B1-US")
        run = _run(conn)
        _fx(conn, jueves, "10")
        _fx(conn, viernes, "20")
        _fx(conn, hoy, "100")
        for orden, dia, monto in (
            ("b1-a", jueves, "100"),
            ("b1-b", viernes, "400"),
            ("b1-c", sabado, "600"),
            ("b1-d", lunes, "200"),
            ("b1-e", martes, "200"),
        ):
            evento = _venta_us(conn, run, orden=orden, producto=pid, dia=dia)
            _desglose(conn, evento, run, cobro="2")
            _cargo_us(conn, run, orden=orden, fuente="mfn_postage", monto=f"-{monto}", dia=dia)
        salida = _corre_main(monkeypatch, capsys, conn, "amazon_us", "fbm")
        assert "sin_tasa=1" in salida
        (fila,) = _muestras(conn, pid)
        assert (fila[3], fila[4], fila[5]) == ("propio", Decimal("15.0000"), "USD")
        assert fila[6] == 4
        assert fila[11] == Decimal("15.0000")
        assert fila[12] == Decimal("30.0000")
        assert fila[13] == Decimal("30.0000")
        assert fila[14] == "b1.0"
        assert fila[19] == 4
        assert (fila[20], fila[21]) == (Decimal("2.0000"), "USD")


@_skip_sin_pg
def test_b2_etiqueta_por_dos_caminos_una_vez_y_reversa_no_cuenta(monkeypatch, capsys):
    # B2: shipping_label y labman_label son la misma etiqueta (max, una vez)
    # mas ShippingHB; una reversa positiva no cuenta.
    # Costo: max(400, 300) + 100 = 500 MXN / 20 = 25 USD.
    hoy = datetime.now(UTC).date()
    dia = hoy - timedelta(days=5)
    with _db() as conn:
        _config(conn)
        pid, _lid = _producto_us(conn, "SKU-B2-US")
        run = _run(conn)
        _fx(conn, dia, "20")
        evento = _venta_us(conn, run, orden="b2-1", producto=pid, dia=dia)
        _desglose(conn, evento, run, cobro="5")
        _cargo_us(conn, run, orden="b2-1", fuente="shipping_label", monto="-400", dia=dia)
        _cargo_us(conn, run, orden="b2-1", fuente="labman_label", monto="-300", dia=dia)
        _cargo_us(conn, run, orden="b2-1", fuente="shipping_hb", monto="-100", dia=dia)
        _cargo_us(
            conn, run, orden="b2-1", fuente="mfn_postage", monto="1000", dia=dia, reversa=True
        )
        _corre_main(monkeypatch, capsys, conn, "amazon_us", "fbm")
        (fila,) = _muestras(conn, pid)
        assert (fila[3], fila[4], fila[5]) == ("propio", Decimal("25.0000"), "USD")
        assert fila[6] == 1
        assert (fila[20], fila[21]) == (Decimal("5.0000"), "USD")


@_skip_sin_pg
def test_b3_mismos_pedidos_para_costo_y_cobro_en_las_tres_escalas(monkeypatch, capsys):
    # B3: sin desglose fuera y contado; cobro cero dentro; dos lineas de la
    # misma orden suman su cobro. Costo y cobro salen de los mismos pedidos
    # en propio, familia y marketplace.
    # p1: Y (costo 200/20=10, cobro 0) y Z (costo 600/20=30, cobro 3+4=7):
    #     propio costo 20, cobro 3.5, 2 pedidos. X sin desglose queda fuera.
    # p2: W (costo 400/20=20, cobro 6): propio 20 y 6.
    # p3 (familia con p2): familia costo 20, cobro 6, 1 pedido, 1 donante.
    # p4 (marketplace): costo mediana de [20,20]=20; cobro de [3.5,6]=4.75.
    hoy = datetime.now(UTC).date()
    dia = hoy - timedelta(days=5)
    with _db() as conn:
        _config(conn)
        p1, _l1 = _producto_us(conn, "SKU-B3-P1")
        p2, _l2 = _producto_us(conn, "SKU-B3-P2")
        p3, _l3 = _producto_us(conn, "SKU-B3-P3")
        p4, _l4 = _producto_us(conn, "SKU-B3-P4")
        _familia_us(conn, "b3_familia", [p2, p3])
        run = _run(conn)
        _fx(conn, dia, "20")
        _venta_us(conn, run, orden="b3-x", producto=p1, dia=dia)
        _cargo_us(conn, run, orden="b3-x", fuente="mfn_postage", monto="-200", dia=dia)
        ev_y = _venta_us(conn, run, orden="b3-y", producto=p1, dia=dia)
        _desglose(conn, ev_y, run, cobro="0")
        _cargo_us(conn, run, orden="b3-y", fuente="mfn_postage", monto="-200", dia=dia)
        ev_z1 = _venta_us(conn, run, orden="b3-z", producto=p1, dia=dia, n=1)
        _desglose(conn, ev_z1, run, cobro="3")
        ev_z2 = _venta_us(conn, run, orden="b3-z", producto=p1, dia=dia, n=2)
        _desglose(conn, ev_z2, run, cobro="4")
        _cargo_us(conn, run, orden="b3-z", fuente="mfn_postage", monto="-600", dia=dia)
        ev_w = _venta_us(conn, run, orden="b3-w", producto=p2, dia=dia)
        _desglose(conn, ev_w, run, cobro="6")
        _cargo_us(conn, run, orden="b3-w", fuente="mfn_postage", monto="-400", dia=dia)
        salida = _corre_main(monkeypatch, capsys, conn, "amazon_us", "fbm")
        assert "sin_desglose=1" in salida
        filas = {f[0]: f for f in _muestras(conn)}
        assert filas[p1][3] == "propio"
        assert (filas[p1][4], filas[p1][5]) == (Decimal("20.0000"), "USD")
        assert filas[p1][6] == 2
        assert filas[p1][19] == 2
        assert (filas[p1][20], filas[p1][21]) == (Decimal("3.5000"), "USD")
        assert filas[p2][3] == "propio"
        assert (filas[p2][4], filas[p2][20]) == (Decimal("20.0000"), Decimal("6.0000"))
        assert filas[p3][3] == "familia"
        assert (filas[p3][4], filas[p3][5]) == (Decimal("20.0000"), "USD")
        assert (filas[p3][6], filas[p3][7]) == (1, 1)
        assert filas[p3][19] == 1
        assert (filas[p3][20], filas[p3][21]) == (Decimal("6.0000"), "USD")
        assert filas[p4][3] == "marketplace"
        assert (filas[p4][4], filas[p4][5]) == (Decimal("20.0000"), "USD")
        assert (filas[p4][6], filas[p4][7]) == (3, 2)
        assert filas[p4][19] == 3
        assert (filas[p4][20], filas[p4][21]) == (Decimal("4.7500"), "USD")


@_skip_sin_pg
def test_b1_repetir_no_escribe_y_cambiar_solo_el_cobro_si(monkeypatch, capsys):
    hoy = datetime.now(UTC).date()
    dia = hoy - timedelta(days=5)
    with _db() as conn:
        _config(conn)
        pid, _lid = _producto_us(conn, "SKU-B1-REP")
        run = _run(conn)
        _fx(conn, dia, "20")
        ev = _venta_us(conn, run, orden="b1-rep", producto=pid, dia=dia)
        _desglose(conn, ev, run, cobro="4")
        _cargo_us(conn, run, orden="b1-rep", fuente="mfn_postage", monto="-400", dia=dia)
        _corre_main(monkeypatch, capsys, conn, "amazon_us", "fbm")
        _corre_main(monkeypatch, capsys, conn, "amazon_us", "fbm")
        filas = _muestras(conn, pid)
        assert len(filas) == 1
        assert (filas[0][4], filas[0][20]) == (Decimal("20.0000"), Decimal("4.0000"))
        # Una linea mas en la misma orden cambia solo el cobro (4 -> 7).
        ev2 = _venta_us(conn, run, orden="b1-rep", producto=pid, dia=dia, n=2)
        _desglose(conn, ev2, run, cobro="3")
        _corre_main(monkeypatch, capsys, conn, "amazon_us", "fbm")
        filas = _muestras(conn, pid)
        assert len(filas) == 2
        assert filas[0][6] == filas[1][6] == 1
        assert filas[0][4] == filas[1][4] == Decimal("20.0000")
        assert filas[0][20] == Decimal("4.0000")
        assert filas[1][20] == Decimal("7.0000")


@_skip_sin_pg
def test_b1_mediana_de_5_decimales_repetir_no_escribe(monkeypatch, capsys):
    # Dos pedidos con promedio de 5 decimales: costo (10.0000, 10.0001) ->
    # 10.00005; cobro (2.0000, 2.0001) -> 2.00005. La base guarda 4
    # decimales: la muestra se cuantiza al armarla y la segunda corrida no
    # inserta otra fila.
    hoy = datetime.now(UTC).date()
    dia = hoy - timedelta(days=5)
    with _db() as conn:
        _config(conn)
        pid, _lid = _producto_us(conn, "SKU-B1-5DEC")
        run = _run(conn)
        _fx(conn, dia, "1")
        for orden, monto, cobro in (
            ("b1-dec-1", "-10.0000", "2.0000"),
            ("b1-dec-2", "-10.0001", "2.0001"),
        ):
            evento = _venta_us(conn, run, orden=orden, producto=pid, dia=dia)
            _desglose(conn, evento, run, cobro=cobro)
            _cargo_us(conn, run, orden=orden, fuente="mfn_postage", monto=monto, dia=dia)
        _corre_main(monkeypatch, capsys, conn, "amazon_us", "fbm")
        _corre_main(monkeypatch, capsys, conn, "amazon_us", "fbm")
        filas = _muestras(conn, pid)
        assert len(filas) == 1
        assert filas[0][4] == Decimal("10.0000")
        assert filas[0][20] == Decimal("2.0000")
