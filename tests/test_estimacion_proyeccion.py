"""Wire S5 de estimacion: proyeccion pura y attach batch.

detalle siempre esta en el sobre. Vale None si estado==disponible o si
canonical_input.resultado no trae contribucion ni contribucion_pct numericos.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from test_schema import _postgres_obligatorio_ausente

CLAVES_S5 = (
    "estado",
    "motivos",
    "snapshot_id",
    "escenario",
    "moneda",
    "contribucion",
    "contribucion_pct",
    "base_porcentaje",
    "componentes",
    "exclusiones",
    "detalle",
)

CLAVES_COMPONENTE = (
    "nombre",
    "importe_original",
    "moneda_original",
    "importe_normalizado",
    "moneda_normalizada",
    "fuente",
    "fecha_fuente",
    "observed_at",
    "vigencia",
    "estado",
    "pertenencia",
)

STUB = {
    "estado": "incompleta",
    "motivos": ["escenario_ausente"],
    "snapshot_id": None,
    "escenario": {
        "unidad": "1",
        "canal": None,
        "fecha_valoracion": None,
        "version_formula": None,
        "version_politica": None,
        "precio_incluye_iva": None,
    },
    "moneda": None,
    "contribucion": None,
    "contribucion_pct": None,
    "base_porcentaje": "ingreso_normalizado",
    "componentes": [],
    "exclusiones": [],
    "detalle": None,
}

AS_OF = datetime(2026, 9, 8, 18, 0, tzinfo=UTC)
_skip_db = pytest.mark.skipif(_postgres_obligatorio_ausente(), reason="sin Postgres")


def _margen(**overrides):
    from app.estimacion_reader import MargenVigente

    datos = dict(
        listing_id=1,
        escenario_id=10,
        situacion="vigente",
        observada_en=datetime(2026, 9, 8, 12, 0, tzinfo=UTC),
        estado="disponible",
        motivos=(),
        formula_version="S3",
        contribucion=Decimal("42.5000"),
        contribucion_pct=Decimal("36.6379"),
        moneda="MXN",
        canal="fba",
        logistica_origen=None,
        componentes=[],
        fee_variable=None,
        fee_fijo=None,
        fee_observation_id=None,
        oferta_observation_id=None,
        valoracion_date=date(2026, 9, 8),
        politica_version_id=3,
        exclusiones=("ads",),
        canonical_input={
            "resultado": {
                "estado": "disponible",
                "contribucion": "42.5000",
                "contribucion_pct": "36.6379",
            }
        },
        procedencia=None,
    )
    datos.update(overrides)
    return MargenVigente(**datos)


def test_proyeccion_s5_stub_escenario_ausente():
    from app.estimacion_proyeccion import proyeccion_s5

    sobre = proyeccion_s5(None)
    assert sobre == STUB
    for clave in CLAVES_S5:
        assert clave in sobre


def test_proyeccion_s5_decimal_como_cadena_y_null_se_queda_null():
    from app.estimacion_proyeccion import proyeccion_s5

    sobre = proyeccion_s5(_margen())
    assert sobre["contribucion"] == "42.5000"
    assert sobre["contribucion_pct"] == "36.6379"
    assert isinstance(sobre["contribucion"], str)
    assert isinstance(sobre["contribucion_pct"], str)
    assert sobre["moneda"] == "MXN"
    assert sobre["snapshot_id"] == 10
    assert sobre["base_porcentaje"] == "ingreso_normalizado"
    assert sobre["detalle"] is None

    nulo = proyeccion_s5(
        _margen(
            situacion="invalidado",
            estado="incompleta",
            contribucion=None,
            contribucion_pct=None,
            moneda=None,
            canonical_input={"resultado": {"estado": "incompleta", "contribucion": None}},
        )
    )
    assert nulo["contribucion"] is None
    assert nulo["contribucion_pct"] is None
    assert nulo["moneda"] is None


def test_proyeccion_s5_en_us_el_pct_comparable_es_sobre_precio_del_articulo():
    """D.2: junto al ACoS, US muestra la ganancia sobre el precio del articulo.

    Caso de `test_estimacion_b2` (S4, US con envio cobrado): precio 100, envio
    5, ganancia 24.25. El guardado trae 23.0952 (% del ingreso normalizado,
    que es el que usa el motor de precios); la proyeccion de Fabrica publica
    24.2500, que es 23.0952 x (100 + 5) / 100.
    """
    from app.estimacion_proyeccion import proyeccion_s5

    margen = _margen(
        formula_version="S4",
        moneda="USD",
        contribucion=Decimal("24.2500"),
        contribucion_pct=Decimal("23.0952"),
        componentes=[
            {"nombre": "precio_bruto", "importe_normalizado": "100.0000"},
            {"nombre": "ingreso_normalizado", "importe_normalizado": "105.0000"},
            {"nombre": "envio_cobrado", "importe_normalizado": "5.0000"},
        ],
    )
    sobre = proyeccion_s5(margen)
    assert sobre["base_porcentaje"] == "precio_bruto"
    assert sobre["contribucion"] == "24.2500"
    assert sobre["contribucion_pct"] == "24.2500"
    assert margen.contribucion_pct == Decimal("23.0952")


def test_proyeccion_s5_sin_envio_cobrado_conserva_el_pct_guardado():
    """MX y US con envio en cero: el porcentaje sale igual, caracter por caracter."""
    from app.estimacion_proyeccion import proyeccion_s5

    mx = _margen(
        formula_version="S4",
        contribucion=Decimal("42.5000"),
        contribucion_pct=Decimal("36.6379"),
        componentes=[{"nombre": "precio_bruto", "importe_normalizado": "116.0000"}],
    )
    sobre = proyeccion_s5(mx)
    assert sobre["base_porcentaje"] == "precio_bruto"
    assert sobre["contribucion_pct"] == "36.6379"

    us_sin_cobro = _margen(
        formula_version="S4",
        moneda="USD",
        contribucion=Decimal("42.5000"),
        contribucion_pct=Decimal("36.6379"),
        componentes=[
            {"nombre": "precio_bruto", "importe_normalizado": "116.0000"},
            {"nombre": "envio_cobrado", "importe_normalizado": "0.0000"},
            {"nombre": "ingreso_normalizado", "importe_normalizado": "116.0000"},
        ],
    )
    assert proyeccion_s5(us_sin_cobro)["contribucion_pct"] == "36.6379"


def test_proyeccion_s5_con_envio_y_sin_precio_positivo_deja_el_pct_en_none():
    from app.estimacion_proyeccion import proyeccion_s5

    sin_precio = _margen(
        formula_version="S4",
        componentes=[{"nombre": "envio_cobrado", "importe_normalizado": "5.0000"}],
    )
    assert proyeccion_s5(sin_precio)["contribucion_pct"] is None

    precio_cero = _margen(
        formula_version="S4",
        componentes=[
            {"nombre": "precio_bruto", "importe_normalizado": "0.0000"},
            {"nombre": "envio_cobrado", "importe_normalizado": "5.0000"},
        ],
    )
    assert proyeccion_s5(precio_cero)["contribucion_pct"] is None


def test_proyeccion_s5_detalle_con_envio_cobrado_tambien_va_sobre_precio():
    """El numero congelado del detalle tiene la misma base y se convierte igual."""
    from app.estimacion_proyeccion import proyeccion_s5

    congelado = {
        "resultado": {
            "estado": "disponible",
            "contribucion": "24.2500",
            "contribucion_pct": "23.0952",
        }
    }
    con_envio = _margen(
        situacion="invalidado",
        formula_version="S4",
        moneda="USD",
        componentes=[
            {"nombre": "precio_bruto", "importe_normalizado": "100.0000"},
            {"nombre": "envio_cobrado", "importe_normalizado": "5.0000"},
        ],
        canonical_input=congelado,
    )
    detalle = proyeccion_s5(con_envio)["detalle"]
    assert detalle == {
        "contribucion": "24.2500",
        "contribucion_pct": "24.2500",
        "estado": "disponible",
    }

    sin_envio = _margen(
        situacion="invalidado",
        formula_version="S4",
        componentes=[{"nombre": "precio_bruto", "importe_normalizado": "100.0000"}],
        canonical_input=congelado,
    )
    assert proyeccion_s5(sin_envio)["detalle"]["contribucion_pct"] == "23.0952"


def test_proyeccion_s5_no_disponible_fuerza_principales_null():
    from app.estimacion_proyeccion import proyeccion_s5

    sobre = proyeccion_s5(
        _margen(
            situacion="invalidado",
            estado="desactualizada",
            motivos=("oferta_desactualizada",),
            contribucion=Decimal("42.5000"),
            contribucion_pct=Decimal("36.6379"),
            moneda="MXN",
            canonical_input={
                "resultado": {
                    "estado": "disponible",
                    "contribucion": "42.5000",
                    "contribucion_pct": "36.6379",
                }
            },
        )
    )
    assert sobre["contribucion"] is None
    assert sobre["contribucion_pct"] is None
    assert sobre["estado"] == "desactualizada"
    assert sobre["detalle"] == {
        "contribucion": "42.5000",
        "contribucion_pct": "36.6379",
        "estado": "disponible",
    }


def test_proyeccion_s5_detalle_omitido_si_no_hay_numero_congelado():
    from app.estimacion_proyeccion import proyeccion_s5

    sobre = proyeccion_s5(
        _margen(
            situacion="invalidado",
            estado="incompleta",
            contribucion=None,
            contribucion_pct=None,
            moneda=None,
            canonical_input={
                "resultado": {
                    "estado": "incompleta",
                    "contribucion": None,
                    "contribucion_pct": None,
                }
            },
        )
    )
    assert "detalle" in sobre
    assert sobre["detalle"] is None


def test_proyeccion_s5_no_inventa_procedencia_sin_refs():
    """Sin ProcedenciaRefs: solo fecha persistida y pertenencia; resto None."""
    from app.estimacion_proyeccion import proyeccion_s5

    observado = datetime(2026, 9, 8, 18, 0, tzinfo=UTC)
    sobre = proyeccion_s5(
        _margen(
            observada_en=observado,
            canonical_input={
                "entrada": {
                    "costo_validated_at": "2026-09-08T08:15:02+00:00",
                    "fx_rate_date": "2026-09-04",
                },
                "resultado": {"estado": "disponible", "contribucion": "42.5000"},
            },
            componentes=[
                {
                    "nombre": "isr",
                    "importe_original": "2.5000",
                    "moneda_original": "MXN",
                    "importe_normalizado": "2.5000",
                    "moneda_normalizada": "MXN",
                    "fuente": "politica",
                    "tasa": "0.025",
                    "pertenece_a_total": True,
                },
                {
                    "nombre": "fx",
                    "fecha": "2026-09-04",
                    "fuente": "nearest_prior",
                    "pertenece_a_total": False,
                },
                {"nombre": "costo_original", "pertenece_a_total": False},
                {"nombre": "fee_detalle:ReferralFee", "pertenece_a_total": False},
                {"nombre": "precio_bruto", "pertenece_a_total": True},
            ],
        )
    )
    isr, fx, costo, fee, precio = sobre["componentes"]
    for comp in (isr, fx, costo, fee, precio):
        assert set(CLAVES_COMPONENTE) <= set(comp)
        assert "tasa" not in comp
        assert "fecha" not in comp
        assert "pertenece_a_total" not in comp
        assert comp["observed_at"] is None
        assert comp["estado"] is None
    assert isr["fuente"] == "politica"
    assert isr["fecha_fuente"] is None
    assert isr["vigencia"] is None
    assert isr["pertenencia"] is True
    assert fx["fuente"] == "nearest_prior"
    assert fx["fecha_fuente"] == "2026-09-04"
    assert fx["vigencia"] is None
    assert fx["pertenencia"] is False
    assert costo["fuente"] is None
    assert costo["pertenencia"] is False
    assert costo["vigencia"] is None
    assert fee["fuente"] is None
    assert fee["pertenencia"] is False
    assert fee["vigencia"] is None
    assert precio["fuente"] is None
    assert precio["fecha_fuente"] is None
    assert precio["pertenencia"] is True
    assert sobre["escenario"] == {
        "unidad": "1",
        "canal": "fba",
        "fecha_valoracion": "2026-09-08",
        "version_formula": "S3",
        "version_politica": 3,
        "precio_incluye_iva": None,
    }
    assert sobre["exclusiones"] == ["ads"]


def test_proyeccion_s5_mapea_procedencia_desde_refs_reales():
    from app.estimacion_proyeccion import proyeccion_s5
    from app.estimacion_reader import (
        FUENTE_OFERTA,
        FUENTE_PRODUCT_FEES,
        FUENTE_SKU_COST,
        ProcedenciaRefs,
    )

    refs = ProcedenciaRefs(
        oferta_fetched_at=datetime(2026, 9, 8, 18, 35, 40, tzinfo=UTC),
        oferta_observed_at=datetime(2026, 9, 8, 18, 40, 0, tzinfo=UTC),
        fee_fees_estimated_at=datetime(2026, 9, 8, 19, 10, 55, tzinfo=UTC),
        fee_observed_at=datetime(2026, 9, 8, 19, 11, 0, tzinfo=UTC),
        costo_valid_from=date(2026, 8, 18),
        costo_valid_to=None,
        politica_valid_from=date(2026, 1, 1),
        politica_valid_to=None,
        politica_label="fixture-fba-mx",
    )
    sobre = proyeccion_s5(
        _margen(
            procedencia=refs,
            componentes=[
                {"nombre": "precio_bruto", "pertenece_a_total": True},
                {"nombre": "fee_total", "pertenece_a_total": True},
                {"nombre": "costo_original", "pertenece_a_total": True},
                {"nombre": "isr", "pertenece_a_total": True},
            ],
        )
    )
    precio, fee, costo, isr = sobre["componentes"]
    assert precio["fuente"] == FUENTE_OFERTA
    assert precio["fecha_fuente"] == refs.oferta_fetched_at.isoformat()
    assert precio["observed_at"] == refs.oferta_observed_at.isoformat()
    assert precio["vigencia"] is None
    assert precio["estado"] is None
    assert fee["fuente"] == FUENTE_PRODUCT_FEES
    assert fee["fecha_fuente"] == refs.fee_fees_estimated_at.isoformat()
    assert fee["observed_at"] == refs.fee_observed_at.isoformat()
    assert costo["fuente"] == FUENTE_SKU_COST
    assert costo["vigencia"] == "2026-08-18"
    assert costo["fecha_fuente"] is None
    assert costo["observed_at"] is None
    assert isr["fuente"] == "politica:fixture-fba-mx"
    assert isr["vigencia"] == "2026-01-01"
    assert isr["estado"] is None
    assert isr["pertenencia"] is True


def test_proyeccion_s5_fuente_null_sin_refs():
    from app.estimacion_proyeccion import proyeccion_s5

    sobre = proyeccion_s5(
        _margen(componentes=[{"nombre": "precio_bruto", "pertenece_a_total": True}])
    )
    assert sobre["componentes"][0]["fuente"] is None


def test_adjuntar_estimaciones_rechaza_as_of_naive():
    from app.estimacion_proyeccion import adjuntar_estimaciones

    with pytest.raises(ValueError, match="zona horaria"):
        adjuntar_estimaciones(object(), [1], as_of=datetime(2026, 9, 8, 12, 0, 0))


def test_adjuntar_estimaciones_stub_si_reader_omite(monkeypatch):
    from app.estimacion_proyeccion import adjuntar_estimaciones

    llamadas = []

    def fake_leer(conn, listing_ids, *, as_of):
        llamadas.append((list(listing_ids), as_of))
        return {}

    monkeypatch.setattr("app.estimacion_proyeccion.leer_margenes_vigentes", fake_leer)
    mapa = adjuntar_estimaciones(object(), [7, 8], as_of=AS_OF)
    assert llamadas == [([7, 8], AS_OF)]
    assert mapa[7] == STUB
    assert mapa[8] == STUB


def test_adjuntar_estimaciones_una_sola_llamada_a_leer_margenes_vigentes(monkeypatch):
    from app.estimacion_proyeccion import adjuntar_estimaciones

    llamadas = []

    def fake_leer(conn, listing_ids, *, as_of):
        llamadas.append(list(listing_ids))
        return {listing_ids[0]: _margen(escenario_id=11, listing_id=listing_ids[0])}

    monkeypatch.setattr("app.estimacion_proyeccion.leer_margenes_vigentes", fake_leer)
    mapa = adjuntar_estimaciones(object(), [11, 12], as_of=AS_OF)
    assert llamadas == [[11, 12]]
    assert mapa[11]["snapshot_id"] == 11
    assert mapa[12] == STUB


@_skip_db
def test_adjuntar_as_of_temprano_no_usa_filas_futuras():
    from psycopg.types.json import Json
    from test_estimacion_venta import NOW, _sembrar_listing, db_estimacion

    from app.estimacion_proyeccion import adjuntar_estimaciones

    corte = NOW + timedelta(minutes=30)
    futuro = NOW + timedelta(hours=2)
    with db_estimacion() as conn:
        _pid, lid = _sembrar_listing(conn)
        plat, sku, asin = conn.execute(
            "SELECT platform::text, seller_sku, external_id FROM listing WHERE id = %s",
            (lid,),
        ).fetchone()
        id_temprano = conn.execute(
            "INSERT INTO estimacion_escenario"
            " (listing_id, platform, seller_sku, asin, canal, valoracion_date, observed_at,"
            " formula_version, estado, motivos, componentes, exclusiones, canonical_input,"
            " context_fingerprint, source_event_id)"
            " VALUES (%s, %s, %s, %s, 'fba', %s, %s, 'S3', 'incompleta', %s, '[]'::jsonb,"
            " '[]'::jsonb, '{}'::jsonb, 'fp-temprano', 'evt-asof-temprano') RETURNING id",
            (lid, plat, sku, asin, NOW.date(), NOW + timedelta(seconds=1), Json(["temprano"])),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO estimacion_escenario"
            " (listing_id, platform, seller_sku, asin, canal, valoracion_date, observed_at,"
            " formula_version, estado, motivos, componentes, exclusiones, canonical_input,"
            " context_fingerprint, source_event_id)"
            " VALUES (%s, %s, %s, %s, 'fba', %s, %s, 'S3', 'incompleta', %s, '[]'::jsonb,"
            " '[]'::jsonb, '{}'::jsonb, 'fp-futuro', 'evt-asof-futuro')",
            (lid, plat, sku, asin, NOW.date(), futuro, Json(["futuro"])),
        )
        conn.commit()
        temprano = adjuntar_estimaciones(conn, [lid], as_of=corte)
        assert temprano[lid]["snapshot_id"] == id_temprano
        assert temprano[lid]["motivos"] == ["temprano"]
        tarde = adjuntar_estimaciones(conn, [lid], as_of=futuro + timedelta(minutes=1))
        assert tarde[lid]["motivos"] == ["futuro"]
        assert tarde[lid]["snapshot_id"] != id_temprano


@_skip_db
def test_adjuntar_estimaciones_us_con_envio_cobrado_publica_pct_sobre_precio():
    """El caso B2 por la funcion real de Fabrica: precio 100, envio 5, ganancia 24.25.

    El escenario guardado repite 23.0952 (% de 105, ingreso normalizado); el
    sobre de Fabrica publica 24.2500 (% de 100) para poder compararlo con el ACoS.
    """
    from test_estimacion_b2 import _sembrar_b4_us, _sembrar_escenario
    from test_precio02_escenario_fbm import NOW, _db

    from app.estimacion_proyeccion import adjuntar_estimaciones
    from app.estimacion_repository import persistir_escenario

    with _db() as conn:
        _pid, lid, oid, fid = _sembrar_b4_us(conn)
        esc = _sembrar_escenario(conn, lid=lid, oid=oid, fid=fid)
        assert esc.estado == "disponible"
        assert esc.contribucion_pct == Decimal("23.0952")
        persistir_escenario(conn, esc)
        guardado = conn.execute(
            "SELECT contribucion_pct FROM estimacion_escenario WHERE listing_id = %s",
            (lid,),
        ).fetchone()[0]
        sobre = adjuntar_estimaciones(conn, [lid], as_of=NOW)[lid]
    assert guardado == Decimal("23.0952")
    assert sobre["estado"] == "disponible"
    assert sobre["base_porcentaje"] == "precio_bruto"
    assert sobre["contribucion"] == "24.2500"
    assert sobre["contribucion_pct"] == "24.2500"
    assert sobre["escenario"]["precio_incluye_iva"] is False


def test_proyeccion_s5_escenario_dice_si_el_precio_trae_impuestos():
    from app.estimacion_proyeccion import proyeccion_s5
    from app.estimacion_reader import ProcedenciaRefs

    def flag(valor: bool):
        refs = ProcedenciaRefs(politica_settings={"precio_incluye_iva": valor})
        return proyeccion_s5(_margen(procedencia=refs))["escenario"]["precio_incluye_iva"]

    assert flag(True) is True
    assert flag(False) is False
    assert proyeccion_s5(_margen())["escenario"]["precio_incluye_iva"] is None
