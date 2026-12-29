"""Vigencia compartida de 48 h de `app.estimacion_reader` (MELI FIXES 01, falla 1).

La entrada real es `leer_cuentas_para_promos` contra PostgreSQL: una
fila que solo dice que no se pudo refrescar un insumo no tapa la cuenta fresca
en ninguna plataforma y un negativo real posterior si la invalida.
"""

from __future__ import annotations

import datetime as dt

import psycopg
from helpers.pg import db_desde_template
from helpers.promos01 import cuenta
from psycopg.types.json import Jsonb
from test_fabrica_f2 import _skip_db

from app.estimacion_reader import leer_cuentas_para_promos
from app.promos.evaluacion import CuentaBase, SinCuenta
from app.promos.lectura import carga_promociones

AHORA = dt.datetime(2026, 12, 28, 20, 0, tzinfo=dt.UTC)
EDAD_PURA = ("oferta_desactualizada",)


def _hace(horas: float) -> dt.datetime:
    return AHORA - dt.timedelta(hours=horas)


def _fila(
    conn: psycopg.Connection,
    listing_id: int,
    *,
    estado: str,
    motivos: tuple[str, ...],
    observed_at: dt.datetime,
    formula: str = "S3",
) -> None:
    """Fila no disponible, como la escribe la transicion negativa."""
    platform, external_id, sku = conn.execute(
        "SELECT platform, external_id, seller_sku FROM listing WHERE id = %s", (listing_id,)
    ).fetchone()
    huella = f"{listing_id}-{estado}-{'-'.join(motivos)}-{observed_at.isoformat()}"
    conn.execute(
        "INSERT INTO estimacion_escenario (listing_id, platform, seller_sku, asin, canal,"
        " valoracion_date, observed_at, formula_version, estado, motivos, canonical_input,"
        " context_fingerprint, source_event_id)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, '{}', %s, %s)",
        (
            listing_id,
            platform,
            sku,
            external_id,
            "meli" if platform == "meli" else "fba",
            observed_at.date(),
            observed_at,
            formula,
            estado,
            Jsonb(list(motivos)),
            f"fp-{huella}",
            f"ev-{huella}",
        ),
    )


def _publicacion_sin_cuenta(conn: psycopg.Connection, external_id: str) -> int:
    product_id = conn.execute(
        "INSERT INTO product (odoo_sku, name) VALUES (%s, 'Sin cuenta') RETURNING id",
        (f"SKU-{external_id}",),
    ).fetchone()[0]
    return conn.execute(
        "INSERT INTO listing (product_id, platform, external_id, seller_sku)"
        " VALUES (%s, 'meli', %s, %s) RETURNING id",
        (product_id, external_id, f"SKU-{external_id}"),
    ).fetchone()[0]


def _leer(conn: psycopg.Connection, listing_id: int) -> CuentaBase | SinCuenta:
    return leer_cuentas_para_promos(conn, [listing_id], as_of=AHORA)[listing_id]


@_skip_db
def test_oferta_desactualizada_pura_no_tapa_la_cuenta_fresca_de_meli():
    with db_desde_template("orbit_vig_fresca", autocommit=True) as (conn, _):
        lid = cuenta(conn, observada_en=_hace(8))
        _fila(
            conn,
            lid,
            estado="desactualizada",
            motivos=EDAD_PURA,
            observed_at=_hace(1),
        )

        leida = _leer(conn, lid)

        assert isinstance(leida, CuentaBase)
        assert leida.observada_en == _hace(8)
        promociones = carga_promociones(conn, "meli", ahora=AHORA)
        assert [p["listing_id"] for p in promociones["productos"]] == [lid]


@_skip_db
def test_negativo_real_posterior_invalida_aunque_luego_llegue_la_de_edad():
    casos = [
        ("incompleta", ("oferta_ausente",)),
        ("incompleta", ("costo_ausente",)),
        ("identidad_ambigua", ("identidad_ambigua",)),
        ("desactualizada", ("oferta_desactualizada", "costo_ausente")),
        ("desactualizada", ()),
    ]
    with db_desde_template("orbit_vig_negativo", autocommit=True) as (conn, _):
        for indice, (estado, motivos) in enumerate(casos):
            lid = cuenta(
                conn,
                external_id=f"MLM{indice}",
                sku=f"SKU-{indice}",
                sufijo=f"-{indice}",
                observada_en=_hace(8),
            )
            _fila(conn, lid, estado=estado, motivos=motivos, observed_at=_hace(3))
            _fila(conn, lid, estado="desactualizada", motivos=EDAD_PURA, observed_at=_hace(1))

            leida = _leer(conn, lid)

            assert isinstance(leida, SinCuenta), (estado, motivos)
            assert leida.estado == estado, (estado, motivos)


@_skip_db
def test_cuenta_de_mas_de_48h_sale_vencida_y_solo_edad_sigue_desactualizada():
    with db_desde_template("orbit_vig_vieja", autocommit=True) as (conn, _):
        vieja = cuenta(conn, observada_en=_hace(49))
        _fila(conn, vieja, estado="desactualizada", motivos=EDAD_PURA, observed_at=_hace(1))
        solo_edad = _publicacion_sin_cuenta(conn, "MLM2")
        _fila(conn, solo_edad, estado="desactualizada", motivos=EDAD_PURA, observed_at=_hace(1))

        leida = _leer(conn, vieja)
        assert isinstance(leida, SinCuenta)
        assert (leida.estado, leida.vencida, leida.observada_en) == ("disponible", True, _hace(49))
        assert _leer(conn, solo_edad) == SinCuenta(estado="desactualizada", observada_en=_hace(1))


@_skip_db
def test_amazon_conserva_la_cuenta_ante_una_oferta_desactualizada():
    with db_desde_template("orbit_vig_amazon", autocommit=True) as (conn, _):
        for indice, platform in enumerate(("amazon_mx", "amazon_us")):
            lid = cuenta(
                conn,
                platform=platform,
                external_id=f"B0AMZ{indice}",
                sku=f"AMZ-{indice}",
                sufijo=f"-{indice}",
                observada_en=_hace(8),
            )
            _fila(conn, lid, estado="desactualizada", motivos=EDAD_PURA, observed_at=_hace(1))

            leida = _leer(conn, lid)
            assert isinstance(leida, CuentaBase)
            assert leida.observada_en == _hace(8)
