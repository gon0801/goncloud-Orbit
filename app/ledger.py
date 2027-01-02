"""Ingesta del ledger desde la SQLite de contabilidad (ORBIT 06 0.6).

Fuente: snapshot READ-ONLY de `ledger_events` (mismo runbook `.backup()`
que costos). Destino: `ledger_event` de Orbit (rol ORBIT_DSN_INGEST). Este
modulo NUNCA escribe en contabilidad y no toca decision / apply_queue /
goals.

Decisiones selladas (plans/orbit-06.md, "Decisiones de la 0.6"):

1. Alcance Amazon y MeLi (M.2 abrio `meli`; antes excluida contada). `amazon`→`amazon_mx`.
2. Kind via MAPA_KIND (tabla): sale_gross→sale; refund→refund;
   fee+tax/isr_withheld→withholding; resto fee→fee (ads conserva etiqueta).
   La devolucion de MeLi sin categoria lleva fee_type 'refund' (ARREGLOS 03
   D-H: MeLi no manda la categoria y sin etiqueta el margen salia vacio).
3. Acceso `--sqlite` mode=ro.
4. Signo TAL CUAL; filas que violan ledger_convencion_signos → NO escritas
   (jamas voltear un fee+).
5. product_id: ASIN→listing (Amazon), SKU→product.odoo_sku o meli_sku_alias (MeLi);
   cogs_at_sale NO se ingiere. La publicacion vendida sale de la MISMA
   busqueda por ASIN en Amazon (resuelto_por 'asin'; una fila con otra se
   corrige y queda en ledger_reatribucion, VENTAS 01 D.1) y de
   `AtribuidorMeli` en MeLi.
6. Orden_id ''→NULL; ISR sin orden ENTRA. Llave unica: todas las filas traen
   dedupe_key (source_event_id); una fila sin ella se rechaza ('sin
   dedupe_key'). ON CONFLICT DO NOTHING sobre el indice de source_event_id.
7. event_date timestamp→DATE; no fusionar dedupe_keys distintos.
8. Desglose fiscal del raw_payload si CurrencyCode coincide; moneda = la
   del amount (amazon_us puede ser MXN). El desglose fiscal de US sigue
   vacio: sus bloques vienen en USD y esas columnas estan en la moneda del
   monto (guardar dolares ahi mezclaria monedas). ARREGLOS 03 D-I: el
   importe en dolares va aparte (amount_original, amount_original_currency,
   fx_fecha, ver `_original_de`); un cargo de US solo trae la moneda y el
   monto original queda NULL (no se inventa).

`python -m app.cli ingest ledger --sqlite RUTA`.
"""

from __future__ import annotations

import argparse
import logging
import os
import sqlite3
import sys
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import psycopg

from app.db import connect
from app.ingest_run import abrir_run, formato_skip_reason, sellar_fallo_seguro, sellar_run
from app.ledger_plan import (  # noqa: F401 - re-export estable de planificacion pura
    _BLOQUES_VENTA,
    _DESGLOSE_NO_CUADRA,
    _MAX_AMOUNT,
    _MAX_DECIMALES,
    _PLATAFORMA_ORIGEN,
    _SIN_ORIGINAL,
    MAPA_KIND,
    MONEDAS,
    EventoLedger,
    EventoLibro,
    FilaOrigenLedger,
    LedgerError,
    _ausencias,
    _desglose_del_libro,
    _desglose_negativo_en_payload,
    _dia,
    _grupos_de_copia,
    _importe_de_bloque,
    _lookup_kind,
    _marcas_sello,
    _money_from_payload,
    _motivo_skip_basico,
    _original_de,
    _parse_payload,
    _rows_skipped,
    mapear_destino,
    plan_eventos,
)
from app.meli.ledger import AtribuidorMeli
from app.meli.sku_map import mapa_sku_producto
from app.redaction import install_scrub_filter, scrub

logger = logging.getLogger(__name__)
install_scrub_filter(logger)

SOURCE = "accounting_ledger_events"


@dataclass(frozen=True)
class ResultadoSync:
    """Outcome contable de la corrida (espejo de la ingest_run sellada)."""

    run_id: int
    ok: bool
    rows_written: int
    rows_skipped: int
    skip_reason: str | None
    filas_origen: int
    eventos_finales: int
    por_kind: dict[str, int]
    ventas_sin_asin: int = 0
    sin_listing_para_asin: int = 0
    venta_con_asin_sin_cantidad: int = 0
    desglose_fiscal_negativo_descartado: int = 0
    ventas_meli_sin_sku: int = 0
    ventas_meli_sin_producto: int = 0
    ventas_meli_sin_cantidad: int = 0
    reatribuidas: int = 0
    rango_min: date | None = None
    rango_max: date | None = None
    ausentes_nuevas: int = 0
    reaparecidas: int = 0
    reversas: int = 0
    desgloses: int = 0
    limite_ausencias: int | None = None


def leer_origen(ruta: Path | str) -> tuple[FilaOrigenLedger, ...]:
    """Lee ledger_events del snapshot. Abre con mode=ro."""
    ruta = Path(ruta)
    if not ruta.is_file():
        raise LedgerError(f"snapshot inexistente: {ruta}")
    try:
        con = sqlite3.connect(f"file:{ruta.as_posix()}?mode=ro", uri=True)
        try:
            return tuple(
                FilaOrigenLedger(
                    platform=fila[0] or "",
                    order_id=fila[1],
                    event_type=fila[2] or "",
                    fee_category=fila[3],
                    sku=fila[4],
                    quantity=fila[5],
                    amount=fila[6],
                    currency=fila[7],
                    event_date=fila[8],
                    cogs_at_sale=fila[9],
                    raw_payload=fila[10],
                    dedupe_key=fila[11],
                    created_at=fila[12],
                )
                for fila in con.execute(
                    "SELECT platform, order_id, event_type, fee_category, sku,"
                    " quantity, amount, currency, event_date, cogs_at_sale,"
                    " raw_payload, dedupe_key, created_at"
                    " FROM ledger_events"
                    " ORDER BY id"
                )
            )
        finally:
            con.close()
    except sqlite3.Error as exc:
        raise LedgerError(f"snapshot ilegible: {exc}") from exc


_formato_skip_reason = formato_skip_reason

_COLS = (
    "platform, kind, event_date, order_id, product_id, quantity,"
    " amount, amount_currency, item_price, item_tax, shipping_price,"
    " shipping_tax, fee_type, source_event_id, amount_original,"
    " amount_original_currency, fx_fecha, ingest_run_id, es_reversa"
)
_VALS = ", ".join(["%s"] * len(_COLS.split(",")))

# Indice parcial de la llave unica: el ON CONFLICT debe coincidir con el predicado.
_SQL_INSERT_SOURCE = f"""
INSERT INTO ledger_event ({_COLS})
VALUES ({_VALS})
ON CONFLICT (platform, kind, source_event_id)
 WHERE source_event_id IS NOT NULL
 DO NOTHING
RETURNING id
"""

_SQL_PRESENCIA = (
    "INSERT INTO ledger_presencia_evento (ledger_event_id, estado, ingest_run_id)"
    " VALUES (%s, %s, %s)"
)
_SQL_DESGLOSE = """
INSERT INTO ledger_venta_desglose
    (ledger_event_id, articulo, envio_cobrado, moneda, articulo_original,
     envio_cobrado_original, moneda_original, ingest_run_id)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
ON CONFLICT (ledger_event_id) DO NOTHING
"""
_SQL_COPIA = (
    "INSERT INTO ledger_copia (ingest_run_id, grupo, filas_leidas, max_created_at)"
    " VALUES (%s, %s, %s, %s)"
)


def _params(ev: EventoLedger, run_id: int) -> tuple:
    return (
        ev.platform,
        ev.kind,
        ev.event_date,
        ev.order_id,
        ev.product_id,
        ev.quantity,
        ev.amount,
        ev.amount_currency,
        ev.item_price,
        ev.item_tax,
        ev.shipping_price,
        ev.shipping_tax,
        ev.fee_type,
        ev.source_event_id,
        ev.amount_original,
        ev.amount_original_currency,
        ev.fx_fecha,
        run_id,
        ev.es_reversa,
    )


_SQL_ATRIBUIR = """
INSERT INTO ledger_event_atribucion
    (ledger_event_id, platform, listing_id, variante_ext, resuelto_por, ingest_run_id)
VALUES (%s, %s, %s, %s, %s, %s)
ON CONFLICT (ledger_event_id) DO NOTHING
"""

# Amazon (VENTAS 01 D.1): la publicacion es la de su ASIN. Si la fila escrita
# tiene otra se corrige y el trigger 0120 deja la auditoria en
# ledger_reatribucion; la que ya es correcta no se reescribe.
_SQL_ATRIBUIR_ASIN = """
INSERT INTO ledger_event_atribucion
    (ledger_event_id, platform, listing_id, variante_ext, resuelto_por, ingest_run_id)
VALUES (%s, %s, %s, NULL, 'asin', %s)
ON CONFLICT (ledger_event_id) DO UPDATE
   SET listing_id = EXCLUDED.listing_id, resuelto_por = EXCLUDED.resuelto_por
 WHERE ledger_event_atribucion.listing_id <> EXCLUDED.listing_id
"""

# VENTAS cierre 4: ligar la venta cuando aparece su mapeo. Producto -> otro
# producto solo en Amazon (la atribucion de MeLi sale del SKU, H-H4); sin
# producto -> producto en las tres plataformas. La fila destino tiene que
# tener cantidad: ledger_venta_con_cantidad (0001) la exige.
_SQL_REATRIBUIR = """
UPDATE ledger_event
   SET product_id = %s
 WHERE id = %s
   AND product_id IS DISTINCT FROM %s
   AND quantity IS NOT NULL AND quantity > 0
   AND (product_id IS NULL OR platform IN ('amazon_mx', 'amazon_us'))
"""


def _leer_libro(conn: psycopg.Connection, run_id: int) -> list[EventoLibro]:
    """Los eventos con llave y si hoy cuentan en v_ledger_vigente, con el
    producto y la cantidad guardados (para decidir la liga sin otra consulta)."""
    filas = conn.execute(
        "SELECT e.id, e.platform::text, e.kind::text, e.source_event_id, e.order_id,"
        " e.es_reversa, e.kind = 'refund' AND e.amount < 0, v.id IS NULL,"
        " e.ingest_run_id = %s, e.amount, e.amount_currency::text, e.amount_original,"
        " e.fee_type, e.product_id, e.quantity"
        " FROM ledger_event e LEFT JOIN v_ledger_vigente v ON v.id = e.id"
        " WHERE e.source_event_id IS NOT NULL",
        (run_id,),
    )
    return [EventoLibro(*fila) for fila in filas]


def _atribuir_ventas(
    conn: psycopg.Connection,
    ventas: list[EventoLedger],
    *,
    run_id: int,
    mapa: Mapping[tuple[str, str, str], int],
) -> Counter:
    """Atribuye toda venta del plan, tambien la ya ingerida: la primera
    corrida con publicacion llena la historia.

    Amazon: la publicacion es la de su ASIN, ya resuelta en el plan (sin ASIN
    o sin publicacion no hay `listing_id`) y una fila con otra se corrige.
    MeLi: la decide `AtribuidorMeli` con la conexion de la ingesta. Devuelve
    el contador de las que quedaron sin atribuir (van al skip_reason, no a
    rows_skipped)."""
    sin_atribuir: Counter = Counter()
    meli = AtribuidorMeli(conn)
    # El trigger de reatribucion lee esta marca local para sellar ingest_run_id.
    conn.execute("SELECT set_config('orbit.ingest_run_id', %s, true)", (str(run_id),))
    for ev in ventas:
        eid = mapa.get((ev.platform, ev.kind, ev.source_event_id))
        if ev.platform != "meli":
            if eid is None or ev.listing_id is None:
                sin_atribuir["venta_sin_atribuir"] += 1
                continue
            conn.execute(_SQL_ATRIBUIR_ASIN, (eid, ev.platform, ev.listing_id, run_id))
            continue
        try:
            atribucion = meli.atribuir(ev) if eid is not None else None
        except Exception as exc:
            logger.warning("atribucion de platform=%s reviento: %s", ev.platform, scrub(str(exc)))
            atribucion = None
        if atribucion is None:
            sin_atribuir["venta_sin_atribuir"] += 1
            continue
        conn.execute(
            _SQL_ATRIBUIR,
            (
                eid,
                ev.platform,
                atribucion.listing_id,
                atribucion.variante,
                atribucion.resuelto_por,
                run_id,
            ),
        )
    return sin_atribuir


def _reatribuir_ventas(
    conn: psycopg.Connection,
    ventas: list[EventoLedger],
    *,
    run_id: int,
    mapa: Mapping[tuple[str, str, str], int],
    guardado: Mapping[int, EventoLibro],
    huecos: Counter | None = None,
) -> int:
    """Liga la venta ya ingerida sin producto cuando ahora su mapeo la
    resuelve (VENTAS cierre 4) y corrige el product_id de las de Amazon cuando
    el mapa ASIN -> listing cambio desde la primera ingesta. El trigger
    ledger_solo_reatribuye escribe la auditoria en ledger_reatribucion.

    Producto -> otro producto solo en Amazon; sin producto -> producto en las
    tres plataformas; nunca producto -> sin producto (el mapa no decide, se
    conserva el viejo). La venta que ya tiene el producto que el mapeo
    resuelve no se consulta ni se escribe. Una venta guardada sin cantidad no
    se liga: queda sin producto y suma el hueco en `huecos` (lo dice el libro).
    Devuelve cuantas filas cambio.
    """
    cambiadas = 0
    # El trigger lee esta marca local para sellar ingest_run_id en la auditoria.
    conn.execute("SELECT set_config('orbit.ingest_run_id', %s, true)", (str(run_id),))
    for ev in ventas:
        if ev.kind != "sale" or ev.product_id is None:
            continue
        eid = mapa.get((ev.platform, ev.kind, ev.source_event_id))
        if eid is None:
            continue
        fila = guardado[eid]
        if fila.product_id == ev.product_id:
            continue
        cur = conn.execute(_SQL_REATRIBUIR, (ev.product_id, eid, ev.product_id))
        if cur.rowcount:
            cambiadas += cur.rowcount or 0
            continue
        if huecos is None or fila.product_id is not None:
            continue
        if fila.quantity is not None and fila.quantity > 0:
            continue
        clave = (
            "venta meli sin cantidad" if ev.platform == "meli" else "venta con ASIN sin cantidad"
        )
        huecos[clave] += 1
    return cambiadas


def sync_ledger(
    conn: psycopg.Connection,
    ruta_sqlite: Path | str,
    *,
    ausencias_hasta: int | None = None,
) -> ResultadoSync:
    """Corre la ingesta completa y sella su ingest_run.

    Patron costs/listings: abrir run en txn propia, trabajo en otra, sello
    al final. El snapshot se lee dentro de la corrida abierta: una copia
    ilegible sella ok=false con su motivo. Sin SELECT antes de la primera
    transaccion (bug corridas 35/36).
    """
    with conn.transaction():
        run_id = abrir_run(conn, SOURCE)

    insertadas = 0
    por_kind: Counter = Counter()
    eventos: list[EventoLedger] = []
    skips: Counter = Counter()
    huecos: Counter = Counter()
    reversas = desgloses = 0
    try:
        origen = leer_origen(ruta_sqlite)
        with conn.transaction():
            listings = {
                (plataforma, external_id): (product_id, listing_id)
                for plataforma, external_id, product_id, listing_id in conn.execute(
                    "SELECT platform, external_id, product_id, id FROM listing"
                )
            }
            # Solo ventas de MeLi, y solo filas nuevas: el ledger inserta con
            # `ON CONFLICT`, asi que un alias nuevo no reescribe historia.
            productos = mapa_sku_producto(conn)
            eventos, skips, huecos = plan_eventos(origen, listings=listings, productos=productos)
            for ev in eventos:
                fila = conn.execute(_SQL_INSERT_SOURCE, _params(ev, run_id)).fetchone()
                if fila is None:
                    skips["conflicto dedupe"] += 1
                    continue
                insertadas += 1
                por_kind[ev.kind] += 1
                reversas += ev.es_reversa
            libro = _leer_libro(conn, run_id)
            por_clave = {ev.clave: ev for ev in libro}
            mapa = {clave: ev.id for clave, ev in por_clave.items()}
            por_id = {ev.id: ev for ev in libro}
            ausentes, reaparecidas = _ausencias(origen, libro, ausencias_hasta)
            for eid in ausentes:
                conn.execute(_SQL_PRESENCIA, (eid, "ausente", run_id))
            for eid in reaparecidas:
                conn.execute(_SQL_PRESENCIA, (eid, "presente", run_id))
            for ev in eventos:
                if ev.desglose is None:
                    continue
                en_libro = por_clave[(ev.platform, ev.kind, ev.source_event_id)]
                d = _desglose_del_libro(ev, en_libro)
                if d is None:
                    skips[_DESGLOSE_NO_CUADRA] += 1
                    continue
                cur = conn.execute(
                    _SQL_DESGLOSE,
                    (
                        en_libro.id,
                        d.articulo,
                        d.envio_cobrado,
                        ev.amount_currency,
                        d.articulo_original,
                        d.envio_cobrado_original,
                        d.moneda_original,
                        run_id,
                    ),
                )
                desgloses += cur.rowcount or 0
            ventas = [ev for ev in eventos if ev.kind == "sale"]
            tiene_tabla_atrib = (
                conn.execute("SELECT to_regclass('public.ledger_event_atribucion')").fetchone()[0]
                is not None
            )
            if tiene_tabla_atrib:
                skips.update(_atribuir_ventas(conn, ventas, run_id=run_id, mapa=mapa))
            reatribuidas = _reatribuir_ventas(
                conn, ventas, run_id=run_id, mapa=mapa, guardado=por_id, huecos=huecos
            )
            copias = _grupos_de_copia(origen)
            for grupo, filas_leidas, max_created_at in copias:
                conn.execute(_SQL_COPIA, (run_id, grupo, filas_leidas, max_created_at))
            marcas = _marcas_sello(copias, ausencias_hasta)
            skip_reason = "; ".join(filter(None, [_formato_skip_reason(skips), *marcas])) or None
            sellar_run(
                conn,
                run_id,
                ok=True,
                rows_written=insertadas,
                rows_skipped=_rows_skipped(skips),
                skip_reason=skip_reason,
            )
    except BaseException as exc:
        sellar_fallo_seguro(conn, run_id, exc)
        raise

    fechas = [ev.event_date for ev in eventos]
    return ResultadoSync(
        run_id=run_id,
        ok=True,
        rows_written=insertadas,
        rows_skipped=_rows_skipped(skips),
        skip_reason=skip_reason,
        filas_origen=len(origen),
        eventos_finales=len(eventos),
        por_kind=dict(por_kind),
        ventas_sin_asin=huecos["venta sin ASIN"],
        sin_listing_para_asin=huecos["sin listing para ASIN"],
        venta_con_asin_sin_cantidad=huecos["venta con ASIN sin cantidad"],
        desglose_fiscal_negativo_descartado=huecos["desglose_fiscal_negativo_descartado"],
        ventas_meli_sin_sku=huecos["venta meli sin sku"],
        ventas_meli_sin_producto=huecos["venta meli sin producto"],
        ventas_meli_sin_cantidad=huecos["venta meli sin cantidad"],
        reatribuidas=reatribuidas,
        rango_min=min(fechas) if fechas else None,
        rango_max=max(fechas) if fechas else None,
        ausentes_nuevas=len(ausentes),
        reaparecidas=len(reaparecidas),
        reversas=reversas,
        desgloses=desgloses,
        limite_ausencias=ausencias_hasta,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.cli ingest ledger",
        description=(
            "Ingresa el ledger (ventas + fees + refunds + withholdings) desde"
            " un snapshot read-only de la SQLite de contabilidad"
            " (runbook: docs/DEPLOY.md, 'Ingesta del ledger')."
        ),
    )
    parser.add_argument(
        "--sqlite",
        required=True,
        help="ruta del snapshot (producido con la API .backup(); ver runbook)",
    )
    parser.add_argument(
        "--ausencias-hasta",
        type=int,
        default=None,
        help="limite de ausencias nuevas por plataforma solo en esta corrida (entero positivo)",
    )
    args = parser.parse_args(argv)
    if args.ausencias_hasta is not None and args.ausencias_hasta <= 0:
        print("--ausencias-hasta debe ser un entero positivo", file=sys.stderr)
        return 2

    dsn = os.environ.get("ORBIT_DSN_INGEST")
    if not dsn:
        print(
            "ORBIT_DSN_INGEST no esta definido: no se puede ingerir ledger (fail-closed)",
            file=sys.stderr,
        )
        return 2
    ruta = Path(args.sqlite)
    try:
        conn = connect(dsn)
        try:
            resultado = sync_ledger(conn, ruta, ausencias_hasta=args.ausencias_hasta)
        finally:
            conn.close()
    except Exception as exc:
        print(
            "ingesta del ledger fallo (la ingest_run quedo sellada ok=false cuando"
            f" fue posible): {scrub(str(exc))}",
            file=sys.stderr,
        )
        return 1

    print(f"== Ingesta del ledger desde contabilidad ({SOURCE}) ==")
    print(
        f"run_id={resultado.run_id} ok={resultado.ok}"
        f" rows_written={resultado.rows_written} rows_skipped={resultado.rows_skipped}"
        f" reatribuidas={resultado.reatribuidas}"
    )
    print(
        f"origen={resultado.filas_origen} planificados={resultado.eventos_finales}"
        f" por_kind={resultado.por_kind}"
    )
    print(f"ventana: rango_min={resultado.rango_min} rango_max={resultado.rango_max}")
    print(
        f"ausencias: ausentes_nuevas={resultado.ausentes_nuevas}"
        f" reaparecidas={resultado.reaparecidas} ausencias_hasta={resultado.limite_ausencias}"
        f" reversas={resultado.reversas} desgloses={resultado.desgloses}"
    )
    print(
        f"cobertura_producto: venta_sin_ASIN={resultado.ventas_sin_asin}"
        f" sin_listing={resultado.sin_listing_para_asin}"
        f" asin_sin_cantidad={resultado.venta_con_asin_sin_cantidad}"
        f" meli_sin_sku={resultado.ventas_meli_sin_sku}"
        f" meli_sin_producto={resultado.ventas_meli_sin_producto}"
        f" meli_sin_cantidad={resultado.ventas_meli_sin_cantidad}"
    )
    if resultado.desglose_fiscal_negativo_descartado:
        print(
            f"desglose_fiscal_negativo_descartado={resultado.desglose_fiscal_negativo_descartado}"
        )
    if resultado.skip_reason:
        print(f"skips: {resultado.skip_reason}")
    return 0
