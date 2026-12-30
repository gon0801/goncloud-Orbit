"""Semilla de PROMOCIONES 01 P5 para las pruebas de base.

Inserta las filas reales que leen `leer_cuentas_para_promos`,
`v_promo_vigente` e `ingest_run`: producto y publicacion, la cuenta S4
completa (con sus referencias) y las observaciones de una corrida de
promociones. Sin atajos de esquema: los CHECK y FKs de la base se respetan.
"""

from __future__ import annotations

import datetime as dt

import psycopg
from psycopg.types.json import Jsonb

from app.promos.modelo import moneda_de


def corrida(
    conn: psycopg.Connection,
    *,
    platform: str = "meli",
    finished_at: dt.datetime,
    ok: bool = True,
    source: str | None = None,
) -> int:
    return conn.execute(
        "INSERT INTO ingest_run (source, platform, started_at, finished_at, ok)"
        " VALUES (%s, %s, %s, %s, %s) RETURNING id",
        (
            source or f"promos_{platform}",
            platform,
            finished_at - dt.timedelta(minutes=4),
            finished_at if ok else None,
            ok,
        ),
    ).fetchone()[0]


def cuenta(
    conn: psycopg.Connection,
    *,
    platform: str = "meli",
    external_id: str = "MLM1",
    sku: str = "SKU-1",
    nombre: str = "Producto de prueba",
    precio: str = "1189",
    fee_var: str = "300.0000",
    fee_fijo: str = "50.0000",
    costo: str = "120.0000",
    envio: str = "40.6800",
    isr: str = "20.0000",
    ret_iva: str = "19.5200",
    observada_en: dt.datetime,
    formula: str = "S4",
    estado: str = "disponible",
    canal: str | None = None,
    listing_id: int | None = None,
    sufijo: str = "",
    moneda: str | None = None,
) -> int:
    """Producto + publicacion + escenario con la cuenta; devuelve el listing.

    Con `listing_id` se agrega otro escenario a una publicacion existente (otra
    foto de la misma cuenta); `sufijo` separa los `source_event_id` unicos.
    `moneda` permite sembrar una fila con la moneda equivocada para probar la
    guarda de la Regla 4 (por defecto, la de la plataforma).
    """
    moneda = moneda or moneda_de(platform)
    canal = canal or ("meli" if platform == "meli" else "fba")
    run = corrida(
        conn,
        platform=platform,
        finished_at=observada_en,
        source=f"cuentas_{platform}{sufijo}",
    )
    crear = listing_id is None
    validado_en = observada_en - dt.timedelta(hours=1)
    run_costo = corrida(
        conn,
        platform=platform,
        finished_at=validado_en,
        source="accounting_sku_costs",
    )
    if crear:
        product_id = conn.execute(
            "INSERT INTO product (odoo_sku, name) VALUES (%s, %s) RETURNING id",
            (f"ODOO-{external_id}{sufijo}", nombre),
        ).fetchone()[0]
        listing_id = conn.execute(
            "INSERT INTO listing (product_id, platform, external_id, seller_sku)"
            " VALUES (%s, %s, %s, %s) RETURNING id",
            (product_id, platform, external_id, sku),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO sku_cost"
            " (product_id, cost_amount, cost_currency, includes_tax, valid_from, ingest_run_id)"
            " VALUES (%s, %s, %s, false, '2026-01-01', %s)",
            (product_id, costo, moneda, run_costo),
        )
    else:
        product_id = conn.execute(
            "SELECT product_id FROM listing WHERE id = %s", (listing_id,)
        ).fetchone()[0]
    if platform == "meli" and crear:
        conn.execute(
            "INSERT INTO listing_miembro"
            " (listing_id, platform, variante_ext, seller_sku, product_id, activo, visto_at)"
            " VALUES (%s, 'meli', '', %s, %s, true, %s)",
            (listing_id, sku, product_id, observada_en),
        )
        # PROMOCIONES 02 A1: la publicacion deja su precio de lista como
        # referencia del tope de descuento (precio_original_estado = ninguno).
        conn.execute(
            "INSERT INTO meli_publicacion_observation"
            " (item_id, metric_date, observed_at, estado, precio, moneda,"
            "  precio_original_estado, ingest_run_id)"
            " VALUES (%s, %s, %s, 'active', %s, %s, 'ninguno', %s)"
            " ON CONFLICT (item_id, observed_at) DO NOTHING",
            (external_id, observada_en.date(), observada_en, precio, moneda, run),
        )
    politica_id = conn.execute(
        "INSERT INTO estimacion_politica_version"
        " (created_at, label, universo, formula_version, settings, valid_from)"
        " VALUES (%s, %s, %s, %s, %s, '2026-01-01') RETURNING id",
        (
            observada_en - dt.timedelta(days=1),
            f"fixture-{external_id}{sufijo}",
            f"{platform}/{canal}",
            formula,
            Jsonb(
                {
                    "iva_divisor": "1.16",
                    "isr_tasa": "0.01",
                    "logistica": "5",
                    "precio_incluye_iva": True,
                    "fee_tax_amount_requiere_politica": True,
                    "referral_fee_iva_multiplicador": "1.16",
                    "retencion_iva_tasa": "0.08",
                }
            ),
        ),
    ).fetchone()[0]
    oferta_id = conn.execute(
        "INSERT INTO estimacion_oferta_observation"
        " (listing_id, platform, seller_sku, asin, canal, price_amount, price_currency,"
        "  fetched_at, observed_at, source_event_id, canonical_input, context_fingerprint,"
        "  ingest_run_id)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, '{}'::jsonb, %s, %s)"
        " RETURNING id",
        (
            listing_id,
            platform,
            sku,
            external_id,
            canal,
            precio,
            moneda,
            observada_en,
            observada_en,
            f"oferta-{external_id}{sufijo}",
            f"fp-{external_id}{sufijo}",
            run,
        ),
    ).fetchone()[0]
    fee_id = conn.execute(
        "INSERT INTO estimacion_fee_observation"
        " (oferta_observation_id, listing_id, platform, seller_sku, asin, canal,"
        "  quoted_price_amount, quoted_price_currency, total_fees, fee_details,"
        "  fees_estimated_at, fetched_at, observed_at, estado, source_event_id,"
        "  canonical_input, context_fingerprint, ingest_run_id)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, '[]'::jsonb, %s, %s, %s,"
        "  'success', %s, '{}'::jsonb, %s, %s) RETURNING id",
        (
            oferta_id,
            listing_id,
            platform,
            sku,
            external_id,
            canal,
            precio,
            moneda,
            "100.0000",
            observada_en,
            observada_en,
            observada_en,
            f"fee-{external_id}{sufijo}",
            f"fp-{external_id}{sufijo}",
            run,
        ),
    ).fetchone()[0]
    retencion = "retencion_iva" if formula == "S4" else "retencion_iva_conciliacion"
    componentes = [
        {
            "nombre": "precio_bruto",
            "importe_normalizado": str(precio),
            "moneda_normalizada": moneda,
        },
        {
            "nombre": "costo_normalizado",
            "importe_normalizado": str(costo),
            "moneda_normalizada": moneda,
        },
        {"nombre": "logistica", "importe_normalizado": str(envio), "moneda_normalizada": moneda},
        {"nombre": "isr", "importe_normalizado": str(isr), "moneda_normalizada": moneda},
        {
            "nombre": retencion,
            "importe_normalizado": str(ret_iva),
            "moneda_normalizada": moneda,
        },
    ]
    sku_cost_id = conn.execute(
        "SELECT id FROM sku_cost WHERE product_id = %s ORDER BY id LIMIT 1", (product_id,)
    ).fetchone()[0]
    conn.execute(
        "INSERT INTO estimacion_escenario"
        " (listing_id, platform, seller_sku, asin, canal, valoracion_date, observed_at,"
        "  politica_version_id, formula_version, oferta_observation_id, fee_observation_id,"
        "  sku_cost_id, costo_validation_run_id, costo_validated_at, moneda, contribucion,"
        "  contribucion_pct, estado, motivos, componentes, exclusiones, canonical_input,"
        "  context_fingerprint, source_event_id, fee_variable, fee_fijo,"
        "  miembro_product_id, logistica_origen, fee_cotizable)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,"
        "  %s, '[]'::jsonb, %s, '[]'::jsonb, '{}'::jsonb, %s, %s, %s, %s, %s,"
        "  'politica', true)",
        (
            listing_id,
            platform,
            sku,
            external_id,
            canal,
            observada_en.date(),
            observada_en,
            politica_id,
            formula,
            oferta_id,
            fee_id,
            sku_cost_id,
            run_costo,
            validado_en,
            moneda if estado == "disponible" else None,
            "500.0000" if estado == "disponible" else None,
            "42.0500" if estado == "disponible" else None,
            estado,
            Jsonb(componentes),
            f"fp-{external_id}{sufijo}",
            f"escenario-{external_id}{sufijo}",
            fee_var,
            fee_fijo,
            product_id,
        ),
    )
    return listing_id


def promo(
    conn: psycopg.Connection,
    *,
    run_id: int,
    platform: str = "meli",
    fuente: str = "por_promocion",
    promo_ref: str = "P-MLM1",
    tipo: str = "DEAL",
    nombre: str | None = "Descuentos Navideños",
    externo: str = "MLM1",
    clave_oferta: str = "",
    listing_id: int | None = None,
    estado: str = "candidata",
    es_invitacion: bool = True,
    precio_lista: str | None = "1189",
    precio_promo: str | None = None,
    precio_min: str | None = "470.84",
    precio_max: str | None = "1129.54",
    precio_sugerido: str | None = "980.00",
    inicio: dt.datetime | None = None,
    fin: dt.datetime | None = None,
    limite_aceptar: dt.datetime | None = None,
    paga: str = "vendedor",
    plataforma_pct: str | None = None,
    observed_at: dt.datetime,
) -> int:
    return conn.execute(
        "INSERT INTO promo_observacion"
        " (ingest_run_id, platform, fuente, promo_ref, clave_oferta, tipo, es_invitacion,"
        "  nombre, inicio, fin, limite_aceptar, externo, listing_id, estado, moneda,"
        "  precio_lista, precio_promo, precio_min, precio_max, precio_sugerido,"
        "  descuento_pct, cargo_promocion, paga, plataforma_pct, vendedor_pct,"
        "  ref_plataforma, crudo, observed_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,"
        "  %s, %s, %s, NULL, NULL, %s, %s, NULL, NULL, '{}'::jsonb, %s) RETURNING id",
        (
            run_id,
            platform,
            fuente,
            promo_ref,
            clave_oferta,
            tipo,
            es_invitacion,
            nombre,
            inicio,
            fin,
            limite_aceptar,
            externo,
            listing_id,
            estado,
            moneda_de(platform),
            precio_lista,
            precio_promo,
            precio_min,
            precio_max,
            precio_sugerido,
            paga,
            plataforma_pct,
            observed_at,
        ),
    ).fetchone()[0]
