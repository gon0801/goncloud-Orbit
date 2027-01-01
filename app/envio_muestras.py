"""Job diario de muestras de envio (REPRICING 02 F.2, seccion O).

Rol `app_decide`, unico escritor de `precio_envio_muestra`. Se corre asi:

    python -m app.envio_muestras --platform amazon_mx --canal fbm

Lee los cargos `shipping_fee` de la ventana (`precio_envio_ventana_dias`,
dias cerrados `[hoy-ventana, hoy-1]`), sin las reversas (`es_reversa`: una
devolucion de la guia no cambia lo que costo mandar el paquete), mapea cada
orden a su unico producto
por las ventas de la misma orden y escribe una muestra por producto con
publicacion en la plataforma (en MeLi, tambien por miembro activo). Solo
inserta si la muestra cambio respecto de su ultima fila: append-only sin
filas repetidas.

Mapeo de orden estricto: todas las ventas de la orden con el MISMO producto
no nulo. Una venta sin producto contamina a `sin_producto` (podria ser otro
producto compartiendo el envio); dos productos distintos a
`multiproducto`. Las ordenes sin etiqueta (HB solo, chargebacks) no entran
por regla y no se cuentan en `Exclusiones`: esos contadores son resultados
de mapeo, no de regla.

Costo y cobro salen de los mismos pedidos. Cada cargo en una moneda distinta
a la de venta se convierte con la tasa de SU `event_date` (la fila USD->MXN
mas reciente hasta ese dia, con antiguedad maxima `fx_max_dias`); sin tasa el
pedido no entra y se cuenta en `sin_tasa`. En un universo con `cobra_envio`,
el pedido entra solo si TODAS sus ventas tienen desglose en la moneda de
venta; su cobro es la suma de `envio_cobrado_original` (cero es un dato) y
sin desglose se cuenta en `sin_desglose`.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import psycopg

from app.db import connect, settings_vigentes, tx_durable
from app.estimacion_universo import Universo, universo_de
from app.precio.config import leer_config_motor
from app.precio.envio import (
    CargoEnvio,
    Exclusiones,
    MuestraNueva,
    OrdenMedida,
    clasificar_cargo,
    costo_de_orden,
    resolver_envio,
)
from app.precio.tipos import Importe
from app.redaction import scrub

logger = logging.getLogger(__name__)

__all__ = ["refrescar_muestras", "main"]

# La tasa de cambio se resuelve en la misma consulta, por el dia del cargo:
# la fila base->moneda de venta mas reciente hasta su event_date, con la
# antiguedad maxima del universo (fx_max_dias; NULL = no hay tasa).
_SQL_CARGOS = (
    "SELECT c.order_id, c.source_event_id, c.fee_type, c.amount, c.amount_currency,"
    " c.event_date,"
    " CASE WHEN c.amount_currency = %s::currency THEN NULL ELSE ("
    "   SELECT f.rate FROM fx_rate f"
    "   WHERE f.base_currency = %s::currency AND f.quote_currency = c.amount_currency"
    "   AND f.rate_date <= c.event_date AND f.rate_date >= c.event_date - %s::int"
    "   ORDER BY f.rate_date DESC LIMIT 1) END"
    " FROM v_ledger_vigente c"
    " WHERE c.platform = %s AND c.kind = 'fee' AND c.fee_type = 'shipping_fee'"
    " AND NOT c.es_reversa"
    " AND c.event_date BETWEEN %s AND %s"
)
# El cobro de una venta es el de su desglose en la moneda de venta; sin esa
# fila, NULL (el pedido no entra al universo que cobra envio).
_SQL_VENTAS = (
    "SELECT l.order_id, l.product_id,"
    " CASE WHEN d.ledger_event_id IS NOT NULL AND d.moneda_original = %s::currency"
    "      THEN d.envio_cobrado_original END"
    " FROM v_ledger_vigente l"
    " LEFT JOIN ledger_venta_desglose d ON d.ledger_event_id = l.id"
    " WHERE l.platform = %s AND l.kind = 'sale' AND l.event_date BETWEEN %s AND %s"
    " AND l.order_id IS NOT NULL"
)
# MeLi cuenta el escenario por miembro activo (v_precio_unidad_miembro): sin
# su muestra, la publicacion con variantes sale `envio_sin_historia`.
_SQL_PRODUCTOS = (
    "SELECT product_id FROM listing WHERE platform = %s AND product_id IS NOT NULL"
    " UNION"
    " SELECT product_id FROM v_precio_unidad_miembro"
    " WHERE platform = %s AND product_id IS NOT NULL"
)
_SQL_FAMILIAS = "SELECT product_id, familia_id FROM producto_familia WHERE platform = %s"
_SQL_ULTIMA = (
    "SELECT origen, valor, valor_currency, envios, donantes, familia_id,"
    " ventana_desde, ventana_hasta, mediana, mediana_currency, p90, p90_currency,"
    " maximo, maximo_currency, regla_version, cobrado_n, cobrado_mediana,"
    " cobrado_mediana_currency"
    " FROM precio_envio_muestra"
    " WHERE product_id = %s AND platform = %s AND canal = %s"
    " ORDER BY calculada_at DESC, id DESC LIMIT 1"
)
_SQL_INSERT = (
    "INSERT INTO precio_envio_muestra (product_id, platform, canal, ventana_desde,"
    " ventana_hasta, envios, percentil, valor, valor_currency, mediana,"
    " mediana_currency, p90, p90_currency, maximo, maximo_currency, origen,"
    " familia_id, donantes, regla_version, excl_multiproducto, excl_sin_producto,"
    " cargos_otros, cobrado_n, cobrado_mediana, cobrado_mediana_currency)"
    " VALUES (%s, %s, %s, %s, %s, %s, 'mediana', %s, %s, %s, %s, %s, %s, %s, %s,"
    " %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
)


def _medidas(
    conn: psycopg.Connection, universo: Universo, desde: date, hasta: date
) -> tuple[dict[str, OrdenMedida], Exclusiones]:
    plataforma = universo.plataforma
    cargos_por_orden: dict[str, list[CargoEnvio]] = {}
    otros = 0
    sin_producto = 0
    ordenes_sin_tasa: set[str] = set()
    for order_id, source, fee_type, monto, moneda, dia, tasa in conn.execute(
        _SQL_CARGOS,
        (
            universo.moneda_venta,
            universo.moneda_venta,
            universo.fx_max_dias,
            plataforma,
            desde,
            hasta,
        ),
    ):
        fuente = clasificar_cargo(source, fee_type, plataforma)
        if fuente == "otros":
            otros += 1
            continue
        if order_id is None:
            sin_producto += 1
            continue
        importe = Importe(abs(monto), moneda)
        if moneda != universo.moneda_venta:
            if tasa is None:
                ordenes_sin_tasa.add(order_id)
                continue
            importe = Importe(
                (abs(monto) / tasa).quantize(Decimal("0.0001")), universo.moneda_venta
            )
        cargos_por_orden.setdefault(order_id, []).append(
            CargoEnvio(orden=order_id, fuente=fuente, importe=importe, dia=dia)
        )
    productos_por_orden: dict[str, list[int | None]] = {}
    cobros_por_orden: dict[str, list[Decimal | None]] = {}
    for order_id, product_id, cobro in conn.execute(
        _SQL_VENTAS, (universo.moneda_venta, plataforma, desde, hasta)
    ):
        productos_por_orden.setdefault(order_id, []).append(product_id)
        cobros_por_orden.setdefault(order_id, []).append(cobro)
    medidas: dict[str, OrdenMedida] = {}
    multiproducto = 0
    sin_tasa = 0
    sin_desglose = 0
    for orden in set(cargos_por_orden) | ordenes_sin_tasa:
        cargos = cargos_por_orden.get(orden, [])
        ventas = productos_por_orden.get(orden, [])
        if not ventas or any(pid is None for pid in ventas):
            sin_producto += 1
            continue
        unicos = set(ventas)
        if len(unicos) > 1:
            multiproducto += 1
            continue
        if orden in ordenes_sin_tasa:
            sin_tasa += 1
            continue
        costo = costo_de_orden(cargos)
        if costo is None:
            continue
        cobro: Importe | None = None
        if universo.cobra_envio:
            cobros = cobros_por_orden.get(orden, [])
            if not cobros or any(c is None for c in cobros):
                sin_desglose += 1
                continue
            total = Decimal(0)
            for c in cobros:
                assert c is not None
                total += c
            cobro = Importe(total, universo.moneda_venta)
        medidas[orden] = OrdenMedida(
            orden=orden,
            product_id=unicos.pop(),
            costo=costo,
            dia=cargos[0].dia,
            cobro=cobro,
        )
    return medidas, Exclusiones(multiproducto, sin_producto, otros, sin_tasa, sin_desglose)


def _igual(ultima: tuple, muestra: MuestraNueva) -> bool:
    p90 = None if muestra.p90 is None else muestra.p90.valor
    p90_moneda = None if muestra.p90 is None else muestra.p90.moneda
    cobro = None if muestra.cobro is None else muestra.cobro.valor
    cobro_moneda = None if muestra.cobro is None else muestra.cobro.moneda
    return ultima == (
        muestra.origen,
        muestra.valor.valor,
        muestra.valor.moneda,
        muestra.envios,
        muestra.donantes,
        muestra.familia_id,
        muestra.ventana[0],
        muestra.ventana[1],
        muestra.mediana.valor,
        muestra.mediana.moneda,
        p90,
        p90_moneda,
        muestra.maximo.valor,
        muestra.maximo.moneda,
        muestra.regla_version,
        None if muestra.cobro is None else muestra.envios,
        cobro,
        cobro_moneda,
    )


def refrescar_muestras(
    conn: psycopg.Connection,
    plataforma: str,
    canal: str,
    *,
    hoy: date,
    ventana_dias: int,
) -> Exclusiones:
    """Todo o nada por corrida; devuelve lo que no entro, contado."""
    universo = universo_de(plataforma, canal)
    if universo is None:
        raise ValueError(f"universo no registrado: {plataforma}/{canal}")
    desde = hoy - timedelta(days=ventana_dias)
    hasta = hoy - timedelta(days=1)
    with tx_durable(conn):
        medidas, excl = _medidas(conn, universo, desde, hasta)
        por_producto: dict[int, list[OrdenMedida]] = {}
        for medida in medidas.values():
            por_producto.setdefault(medida.product_id, []).append(medida)
        productos = [
            fila[0] for fila in conn.execute(_SQL_PRODUCTOS, (plataforma, plataforma)).fetchall()
        ]
        familias = {pid: fid for pid, fid in conn.execute(_SQL_FAMILIAS, (plataforma,)).fetchall()}
        por_familia: dict[int, list[int]] = {}
        for pid, fid in familias.items():
            por_familia.setdefault(fid, []).append(pid)
        todas = list(medidas.values())
        for pid in sorted(productos):
            fid = familias.get(pid)
            hermanas = [
                m
                for hermano in por_familia.get(fid, ())
                if hermano != pid
                for m in por_producto.get(hermano, [])
            ]
            muestra = resolver_envio(
                pid,
                propias=por_producto.get(pid, []),
                hermanas=hermanas,
                familia_id=fid,
                marketplace=todas,
                plataforma=plataforma,
                canal=canal,
                ventana=(desde, hasta),
            )
            if muestra is None:
                continue
            ultima = conn.execute(_SQL_ULTIMA, (pid, plataforma, canal)).fetchone()
            if ultima is not None and _igual(ultima, muestra):
                continue
            conn.execute(
                _SQL_INSERT,
                (
                    muestra.product_id,
                    muestra.plataforma,
                    muestra.canal,
                    muestra.ventana[0],
                    muestra.ventana[1],
                    muestra.envios,
                    muestra.valor.valor,
                    muestra.valor.moneda,
                    muestra.mediana.valor,
                    muestra.mediana.moneda,
                    None if muestra.p90 is None else muestra.p90.valor,
                    None if muestra.p90 is None else muestra.p90.moneda,
                    muestra.maximo.valor,
                    muestra.maximo.moneda,
                    muestra.origen,
                    muestra.familia_id,
                    muestra.donantes,
                    muestra.regla_version,
                    excl.ordenes_multiproducto,
                    excl.ordenes_sin_producto,
                    excl.cargos_otros,
                    None if muestra.cobro is None else muestra.envios,
                    None if muestra.cobro is None else muestra.cobro.valor,
                    None if muestra.cobro is None else muestra.cobro.moneda,
                ),
            )
    return excl


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.envio_muestras",
        description="Muestras diarias de costo de envio por producto (REPRICING 02 F.2).",
    )
    parser.add_argument("--platform", required=True)
    parser.add_argument("--canal", required=True)
    parser.add_argument("--ventana-dias", type=int, default=None)
    args = parser.parse_args(argv)

    universo = universo_de(args.platform, args.canal)
    if universo is None or universo.envio != "muestra":
        print(
            f"universo {args.platform}/{args.canal} sin muestras (fba usa politica, no job)",
            file=sys.stderr,
        )
        return 2

    dsn = os.environ.get("ORBIT_DSN_DECIDE")
    if not dsn:
        print(
            "ORBIT_DSN_DECIDE no esta definido: no se puede muestrear (fail-closed)",
            file=sys.stderr,
        )
        return 2

    try:
        conn = connect(dsn)
        try:
            with conn.transaction():
                settings = settings_vigentes(conn)
            if settings is None:
                print("sin config_version: no se puede muestrear", file=sys.stderr)
                return 1
            ventana = args.ventana_dias
            if ventana is None:
                ventana = leer_config_motor(settings).envio_ventana_dias
            elif not 30 <= ventana <= 365:
                print(f"ventana fuera de cota 30-365: {ventana}", file=sys.stderr)
                return 2
            hoy = datetime.now(UTC).date()
            excl = refrescar_muestras(
                conn, args.platform, args.canal, hoy=hoy, ventana_dias=ventana
            )
        finally:
            conn.close()
    except Exception as exc:
        print(f"muestras fallaron: {scrub(str(exc))}", file=sys.stderr)
        return 1

    print(
        f"== Muestras de envio {args.platform}/{args.canal} =="
        f" multiproducto={excl.ordenes_multiproducto}"
        f" sin_producto={excl.ordenes_sin_producto} otros={excl.cargos_otros}"
        f" sin_tasa={excl.ordenes_sin_tasa}"
        f" sin_desglose={excl.ordenes_sin_desglose}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
