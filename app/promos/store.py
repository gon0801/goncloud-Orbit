"""Unico escritor de `promo_observacion` (PROMOCIONES 01 P3).

Append-only (Regla 5): la tabla tiene `prohibir_mutacion` en UPDATE/DELETE y en
TRUNCATE. Cada corrida inserta sus filas con su `ingest_run_id`; corregir un
dato es una corrida nueva, nunca un UPDATE.

Montos `money_amount` con su `currency` (Regla 4). Nada de `float`.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping, Sequence

import psycopg
from psycopg.types.json import Jsonb

from app.promos.modelo import OfertaPromo

# La llave incluye `fuente`: las dos lecturas de MeLi de la misma oferta se
# guardan por separado (una por ruta) y el `UNIQUE` de la tabla lo refleja.
_SQL_INSERT = """
INSERT INTO promo_observacion
    (ingest_run_id, platform, fuente, promo_ref, clave_oferta, tipo,
     es_invitacion, nombre, inicio, fin, limite_aceptar, externo, listing_id,
     estado, moneda, precio_lista, precio_promo, precio_min, precio_max,
     precio_sugerido, descuento_pct, descuento_monto, cargo_promocion, paga,
     plataforma_pct, vendedor_pct, stock_min, stock_max, ref_plataforma,
     crudo, observed_at)
VALUES
    (%(run_id)s, %(platform)s::platform, %(fuente)s, %(promo_ref)s,
     %(clave_oferta)s, %(tipo)s, %(es_invitacion)s, %(nombre)s, %(inicio)s,
     %(fin)s, %(limite_aceptar)s, %(externo)s, %(listing_id)s, %(estado)s,
     %(moneda)s::currency, %(precio_lista)s, %(precio_promo)s, %(precio_min)s,
     %(precio_max)s, %(precio_sugerido)s, %(descuento_pct)s,
     %(descuento_monto)s, %(cargo_promocion)s, %(paga)s, %(plataforma_pct)s,
     %(vendedor_pct)s, %(stock_min)s, %(stock_max)s, %(ref_plataforma)s,
     %(crudo)s, %(observed_at)s)
ON CONFLICT (ingest_run_id, platform, fuente, promo_ref, clave_oferta, externo)
DO NOTHING
RETURNING id
"""

_SQL_UNIVERSO = """
SELECT item_id FROM (
    SELECT DISTINCT ON (item_id) item_id, estado
      FROM meli_publicacion_observation
     ORDER BY item_id, observed_at DESC, id DESC
) ultima
 WHERE estado = 'active'
 ORDER BY item_id
"""

_SQL_LISTINGS = "SELECT external_id, id FROM listing WHERE platform = 'meli'"


def _parametros(oferta: OfertaPromo, run_id: int, observed_at: dt.datetime) -> dict:
    rango = oferta.rango
    financiamiento = oferta.financiamiento
    stock = oferta.stock_requerido
    return {
        "run_id": run_id,
        "platform": oferta.plataforma,
        "fuente": oferta.fuente,
        "promo_ref": oferta.promo_ref,
        "clave_oferta": oferta.clave_oferta,
        "tipo": oferta.tipo.codigo,
        "es_invitacion": oferta.tipo.es_invitacion,
        "nombre": oferta.nombre,
        "inicio": oferta.inicio,
        "fin": oferta.fin,
        "limite_aceptar": oferta.limite_aceptar,
        "externo": oferta.externo,
        "listing_id": oferta.listing_id,
        "estado": oferta.estado,
        "moneda": oferta.moneda,
        "precio_lista": oferta.precio_lista,
        "precio_promo": oferta.precio_promo,
        "precio_min": rango.minimo if rango else None,
        "precio_max": rango.maximo if rango else None,
        "precio_sugerido": rango.sugerido if rango else None,
        "descuento_pct": oferta.descuento,
        "descuento_monto": None,
        "cargo_promocion": oferta.cargo_promocion,
        "paga": financiamiento.paga,
        "plataforma_pct": financiamiento.plataforma_pct,
        "vendedor_pct": financiamiento.vendedor_pct,
        "stock_min": stock[0] if stock else None,
        "stock_max": stock[1] if stock else None,
        "ref_plataforma": oferta.ref_plataforma,
        "crudo": Jsonb(dict(oferta.crudo or {})),
        "observed_at": observed_at,
    }


def insertar(
    conn: psycopg.Connection,
    ofertas: Sequence[OfertaPromo],
    *,
    run_id: int,
    observed_at: dt.datetime,
) -> tuple[int, int]:
    """Inserta el lote de una corrida; devuelve `(escritos, duplicadas)`.

    `ON CONFLICT DO NOTHING` cubre una oferta repetida dentro de la misma
    lectura (dos paginas que se solapan): la corrida no revienta y la segunda
    copia se cuenta como duplicada, no como escrita. El llamador suma esas
    duplicadas a `rows_skipped` con su motivo (Regla 3/10).
    """
    escritos = 0
    with conn.transaction():
        for oferta in ofertas:
            fila = conn.execute(_SQL_INSERT, _parametros(oferta, run_id, observed_at)).fetchone()
            if fila is not None:
                escritos += 1
    return escritos, len(ofertas) - escritos


def universo_activo(conn: psycopg.Connection) -> list[str]:
    """Publicaciones activas segun la ultima observacion del catalogo de MeLi.

    Es el universo de la lectura 3; una publicacion inactiva queda fuera sin
    borrar su historia (Regla 5).
    """
    return [fila[0] for fila in conn.execute(_SQL_UNIVERSO).fetchall()]


def listings_por_externo(conn: psycopg.Connection) -> Mapping[str, int]:
    """`external_id` de MeLi (MLM<n>) -> `listing.id` interno, cuando existe."""
    return {externo: int(listing_id) for externo, listing_id in conn.execute(_SQL_LISTINGS)}
