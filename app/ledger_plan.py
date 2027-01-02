"""Mapeo y planificacion pura de eventos de ledger (extraido de app/ledger.py, Fase 3.5).

Convierte filas crudas de `ledger_events` (contabilidad) en `EventoLedger`
validados, conteos de skips y huecos de cobertura sin tocar SQLite ni Postgres.
"""

from __future__ import annotations

import json
import math
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, NamedTuple

from app.dinero import FUERA_DE_RANGO, dinero_de_real
from app.optimizer.goals import MARGEN_RANCIO_DIAS

# (event_type, fee_category|None) -> (kind, fee_type_policy).
# fee_type_policy None -> fee_type NULL; "category" -> fee_category (o NULL).
# Fuera de la tabla (ARREGLOS 03 D-H): mapear_destino completa fee_type
# 'refund' para una devolucion de MeLi sin categoria (MeLi no la manda).
MAPA_KIND: dict[tuple[str, str | None], tuple[str, str | None]] = {
    ("sale_gross", None): ("sale", None),
    ("refund", None): ("refund", "category"),
    ("fee", "tax_withheld"): ("withholding", "category"),
    ("fee", "isr_withheld"): ("withholding", "category"),
    ("fee", None): ("fee", "category"),
}

_PLATAFORMA_ORIGEN = {
    "amazon": "amazon_mx",
    "amazon_us": "amazon_us",
    "meli": "meli",
}

MONEDAS = ("MXN", "USD")
_MAX_DECIMALES = Decimal("0.0001")
_MAX_AMOUNT = Decimal(10) ** 10

_FUENTES_REVERSA = frozenset({"refund", "fee_reversal", "audit_backfill_jun10"})
_TOLERANCIA_CUADRE = Decimal("0.01")
_PLATAFORMAS_AMAZON = ("amazon_mx", "amazon_us")
# Guarda de ausencias por plataforma (VENTAS 01, diseno 1).
_AUSENCIAS_MIN = 50
_AUSENCIAS_PCT = 1
_DESGLOSE_NO_CUADRA = "desglose no cuadra con el libro"
_MOTIVOS_DE_VENTA_ESCRITA = frozenset({"venta_sin_atribuir", _DESGLOSE_NO_CUADRA})


class LedgerError(Exception):
    """Error de la copia o de la ingesta del ledger (no se escribe nada)."""


@dataclass(frozen=True)
class FilaOrigenLedger:
    """Fila cruda de ledger_events tal cual viene de contabilidad."""

    platform: str
    order_id: str | None
    event_type: str
    fee_category: str | None
    sku: str | None
    quantity: int | None
    amount: float | None
    currency: str | None
    event_date: str | None
    cogs_at_sale: float | None
    raw_payload: str | None
    dedupe_key: str | None
    created_at: str | None = None


@dataclass(frozen=True)
class DesgloseVenta:
    """Venta sin impuesto ni envio y envio cobrado, en la moneda del libro y en la fuente."""

    articulo: Decimal
    envio_cobrado: Decimal
    articulo_original: Decimal
    envio_cobrado_original: Decimal
    moneda_original: str


@dataclass(frozen=True)
class EventoLedger:
    """Fila lista para ledger_event (sin ingest_run_id).

    `payload` no se persiste: viaja para el atribuidor (M.2: `item_id`
    de MeLi). `amount_original`, `amount_original_currency` y `fx_fecha`
    (ARREGLOS 03 D-I): importe antes de conversion, moneda original y dia
    de tasa exacta. `es_reversa` marca un cargo positivo identificado como
    reversa; `desglose` es None o la base de una venta de Amazon.
    `listing_id` no se persiste: es la publicacion del ASIN de la venta, la
    misma busqueda que fija `product_id` (VENTAS 01 D.1).
    """

    platform: str
    kind: str
    event_date: date
    order_id: str | None
    product_id: int | None
    quantity: int | None
    amount: Decimal
    amount_currency: str
    item_price: Decimal | None
    item_tax: Decimal | None
    shipping_price: Decimal | None
    shipping_tax: Decimal | None
    fee_type: str | None
    source_event_id: str
    amount_original: Decimal | None
    amount_original_currency: str | None
    fx_fecha: date | None
    payload: dict | None = None
    es_reversa: bool = False
    desglose: DesgloseVenta | None = None
    listing_id: int | None = None


class EventoLibro(NamedTuple):
    """Lo que el libro ya sabe de un evento para decidir si sigue contando."""

    id: int
    platform: str
    kind: str
    source_event_id: str
    order_id: str | None
    es_reversa: bool
    es_reembolso: bool
    ausente: bool
    de_esta_corrida: bool
    amount: Decimal
    amount_currency: str
    amount_original: Decimal | None
    fee_type: str | None = None
    product_id: int | None = None
    quantity: int | None = None

    @property
    def clave(self) -> tuple[str, str, str]:
        return self.platform, self.kind, self.source_event_id


def _dia(texto: str | None) -> date | None:
    if not isinstance(texto, str) or not texto:
        return None
    try:
        return datetime.fromisoformat(texto).date()
    except ValueError:
        return None


def _lookup_kind(event_type: str, fee_category: str | None) -> tuple[str, str | None] | None:
    """Resuelve (kind, fee_type) via MAPA_KIND. None = event_type desconocido."""
    event_type = (event_type or "").strip()
    if event_type == "sale_gross":
        kind, policy = MAPA_KIND[("sale_gross", None)]
        return kind, None if policy is None else fee_category
    if event_type == "refund":
        kind, policy = MAPA_KIND[("refund", None)]
        fee_type = (fee_category or None) if policy == "category" else None
        return kind, fee_type
    if event_type == "fee":
        exact = MAPA_KIND.get(("fee", fee_category))
        if exact is not None:
            kind, policy = exact
        else:
            kind, policy = MAPA_KIND[("fee", None)]
        fee_type = (fee_category or None) if policy == "category" else None
        return kind, fee_type
    return None


def _parse_payload(texto: str | None) -> dict[str, Any]:
    if not texto:
        return {}
    try:
        data = json.loads(texto)
    except (ValueError, TypeError):
        return {}
    return data if isinstance(data, dict) else {}


def _money_from_payload(payload: dict[str, Any], clave: str, moneda_amount: str) -> Decimal | None:
    """ItemPrice/ItemTax/... -> Decimal si CurrencyCode coincide; si no, NULL."""
    bloque = payload.get(clave)
    if not isinstance(bloque, dict):
        return None
    code = (bloque.get("CurrencyCode") or "").strip().upper()
    if code != moneda_amount:
        return None
    raw = bloque.get("Amount")
    if raw is None:
        return None
    monto, motivo = dinero_de_real(raw)
    if motivo is not None or monto is None or monto < 0:
        return None
    return monto


def _desglose_negativo_en_payload(payload: dict[str, Any], moneda_amount: str) -> int:
    """Cuenta bloques fiscales con CurrencyCode coincidente y Amount < 0."""
    n = 0
    for clave in ("ItemPrice", "ItemTax", "ShippingPrice", "ShippingTax"):
        bloque = payload.get(clave)
        if not isinstance(bloque, dict):
            continue
        code = (bloque.get("CurrencyCode") or "").strip().upper()
        if code != moneda_amount:
            continue
        raw = bloque.get("Amount")
        if raw is None:
            continue
        try:
            valor = Decimal(str(raw))
        except Exception:
            continue
        if valor.is_finite() and valor < 0:
            n += 1
    return n


# ARREGLOS 03 D-I: los ocho bloques del item de pedido de SP-API con los que
# contabilidad arma el precio bruto de la venta antes de pasarlo a pesos
# (goncloud-accounting scripts/sync_amazon.py, gross_price): +1 suma, -1 resta.
_BLOQUES_VENTA: tuple[tuple[str, int], ...] = (
    ("ItemPrice", 1),
    ("ItemTax", 1),
    ("ShippingPrice", 1),
    ("ShippingTax", 1),
    ("ShippingDiscount", -1),
    ("ShippingDiscountTax", -1),
    ("PromotionDiscount", -1),
    ("PromotionDiscountTax", -1),
)

_SIN_ORIGINAL: tuple[None, None, None] = (None, None, None)


def _importe_de_bloque(bloque: dict[str, Any]) -> Decimal | None:
    """Amount de un bloque de SP-API; None si falta o no es un numero usable."""
    raw = bloque.get("Amount")
    if raw is None or isinstance(raw, bool):
        return None
    try:
        valor = Decimal(str(raw))
    except (InvalidOperation, ValueError):
        return None
    if not valor.is_finite() or abs(valor) >= _MAX_AMOUNT:
        return None
    return valor


def _bloques_de_venta(
    payload: dict[str, Any],
) -> tuple[dict[str, Decimal] | None, str | None, Decimal | None]:
    """(bloques presentes, moneda, total con signo); bloques None si algo es ilegible.

    Un bloque ausente (o null) vale cero y no entra al diccionario de leidos.
    """
    codigo: str | None = None
    total = Decimal(0)
    leidos: dict[str, Decimal] = {}
    for clave, signo in _BLOQUES_VENTA:
        bloque = payload.get(clave)
        if bloque is None:
            continue
        if not isinstance(bloque, dict):
            return None, None, None
        code = bloque.get("CurrencyCode")
        if not isinstance(code, str) or code.strip().upper() not in MONEDAS:
            return None, None, None
        code = code.strip().upper()
        if codigo is not None and code != codigo:
            return None, None, None
        codigo = code
        valor = _importe_de_bloque(bloque)
        if valor is None:
            return None, None, None
        leidos[clave] = valor
        total += signo * valor
    if codigo is None:
        return None, None, None
    return leidos, codigo, total


def _original_de(
    payload: dict[str, Any], kind: str, moneda: str, dia: date
) -> tuple[Decimal | None, str | None, date | None]:
    """(amount_original, amount_original_currency, fx_fecha) del evento."""
    fx = dia if payload.get("fx_source") == "exact" else None
    if kind != "sale":
        origen = payload.get("orig_currency")
        if not isinstance(origen, str):
            return _SIN_ORIGINAL
        origen = origen.strip().upper()
        if origen not in MONEDAS or origen == moneda:
            return _SIN_ORIGINAL
        return None, origen, fx

    bloques, codigo, total = _bloques_de_venta(payload)
    if bloques is None or codigo is None or codigo == moneda:
        return _SIN_ORIGINAL
    assert total is not None
    total = total.quantize(_MAX_DECIMALES)
    if total <= 0 or total >= _MAX_AMOUNT:
        return None, codigo, fx
    return total, codigo, fx


def _desglose_de_venta(
    payload: dict[str, Any], *, plataforma: str, amount: Decimal, moneda: str
) -> DesgloseVenta | None:
    """Base de la venta de Amazon; None si no se puede calcular sin inventar."""
    if plataforma not in _PLATAFORMAS_AMAZON:
        return None
    bloques, codigo, total = _bloques_de_venta(payload)
    if bloques is None or codigo is None or total is None or "ItemPrice" not in bloques:
        return None
    total = total.quantize(_MAX_DECIMALES)
    if total <= 0:
        return None
    cero = Decimal(0)
    articulo_original = bloques["ItemPrice"] - bloques.get("PromotionDiscount", cero)
    envio_cobrado_original = bloques.get("ShippingPrice", cero) - bloques.get(
        "ShippingDiscount", cero
    )
    if articulo_original <= 0 or envio_cobrado_original < 0:
        return None
    if codigo == moneda and abs(total - amount) > _TOLERANCIA_CUADRE:
        return None
    return DesgloseVenta(
        articulo=(amount * articulo_original / total).quantize(_MAX_DECIMALES),
        envio_cobrado=(amount * envio_cobrado_original / total).quantize(_MAX_DECIMALES),
        articulo_original=articulo_original,
        envio_cobrado_original=envio_cobrado_original,
        moneda_original=codigo,
    )


def _motivo_skip_basico(fila: FilaOrigenLedger) -> str | None:
    plataforma = (fila.platform or "").strip()
    if plataforma not in _PLATAFORMA_ORIGEN:
        return f"plataforma fuera de dominio: {fila.platform}"
    if _lookup_kind(fila.event_type, fila.fee_category) is None:
        return "event_type desconocido"
    if (
        fila.amount is None
        or isinstance(fila.amount, bool)
        or not isinstance(fila.amount, (int, float))
    ):
        return "amount nulo o no finito"
    if not math.isfinite(fila.amount):
        return "amount nulo o no finito"
    if not isinstance(fila.currency, str) or fila.currency.strip().upper() not in MONEDAS:
        return f"moneda fuera de dominio (MXN/USD): {fila.currency}"
    if not isinstance(fila.event_date, str) or _dia(fila.event_date) is None:
        return "fecha ilegible (event_date)"
    monto, motivo = dinero_de_real(fila.amount)
    if monto is None:
        if motivo == FUERA_DE_RANGO:
            return "amount fuera de rango NUMERIC(14,4)"
        return "amount con mas de 4 decimales"
    if fila.dedupe_key is None or not str(fila.dedupe_key).strip():
        return "sin dedupe_key"
    return None


def _order_id_de(valor: Any) -> str | None:
    if valor is None:
        return None
    texto = str(valor).strip()
    return texto or None


def _pedidos_con_reembolso(
    filas: list[FilaOrigenLedger] | tuple[FilaOrigenLedger, ...],
) -> frozenset[tuple[str, str | None]]:
    """(plataforma, pedido) con un refund negativo que el planificador acepta."""
    return frozenset(
        (fila.platform.strip(), _order_id_de(fila.order_id))
        for fila in filas
        if (fila.event_type or "").strip() == "refund"
        and _motivo_skip_basico(fila) is None
        and fila.amount < 0
    )


def _es_reversa(
    fila: FilaOrigenLedger,
    kind: str,
    amount: Decimal,
    payload: dict[str, Any],
    con_reembolso: frozenset[tuple[str, str | None]],
) -> bool:
    """Cargo positivo con fuente de reversa y un refund valido del pedido en la copia."""
    if kind == "sale" or amount <= 0:
        return False
    fuente = payload.get("source")
    if not isinstance(fuente, str) or fuente not in _FUENTES_REVERSA:
        return False
    orden = _order_id_de(fila.order_id)
    return orden is not None and (fila.platform.strip(), orden) in con_reembolso


def _motivo_signo(kind: str, amount: Decimal, es_reversa: bool) -> str | None:
    """Motivo de skip si la fila rompe la convencion de signos; None si pasa."""
    if kind == "sale":
        return None if (amount > 0 and not es_reversa) else "viola ledger_convencion_signos"
    if amount <= 0 or es_reversa:
        return None
    return "positivo no identificado"


def mapear_destino(
    fila: FilaOrigenLedger,
    listings: dict[tuple[str, str], tuple[int, int]] | None = None,
    productos: dict[str, int] | None = None,
    *,
    es_reversa: bool = False,
) -> EventoLedger | None:
    """Fila cruda -> EventoLedger. None = skip (motivo via plan_eventos)."""
    if _motivo_skip_basico(fila) is not None:
        return None
    assert isinstance(fila.amount, (int, float)) and not isinstance(fila.amount, bool)
    assert isinstance(fila.currency, str)
    kind_fee = _lookup_kind(fila.event_type, fila.fee_category)
    assert kind_fee is not None
    kind, fee_type = kind_fee
    amount, _ = dinero_de_real(fila.amount)
    assert amount is not None
    payload = _parse_payload(fila.raw_payload)
    # D4: signo TAL CUAL; lo que viola el CHECK no se escribe ni se voltea.
    if _motivo_signo(kind, amount, es_reversa) is not None:
        return None

    plataforma = _PLATAFORMA_ORIGEN[fila.platform.strip()]
    if plataforma == "meli" and kind == "refund" and fee_type is None:
        fee_type = "refund"
    moneda = fila.currency.strip().upper()
    order_id = _order_id_de(fila.order_id)

    source_event_id = str(fila.dedupe_key).strip()

    quantity = fila.quantity
    if quantity is None and kind == "sale":
        qs = payload.get("QuantityShipped")
        if isinstance(qs, int):
            quantity = qs
        elif isinstance(qs, str) and qs.isdigit():
            quantity = int(qs)

    product_id = None
    listing_id = None
    if kind == "sale" and listings is not None:
        asin = payload.get("ASIN")
        if isinstance(asin, str) and asin.strip():
            # (producto, publicacion) de su ASIN: una sola busqueda (D.1).
            product_id, listing_id = listings.get((plataforma, asin.strip()), (None, None))
    if kind == "sale" and product_id is None and plataforma == "meli" and productos is not None:
        sku = fila.sku
        if isinstance(sku, str) and sku.strip():
            product_id = productos.get(sku.strip())

    # CHECK ledger_venta_con_cantidad: sale + product_id exige quantity > 0.
    if kind == "sale" and product_id is not None and (quantity is None or quantity <= 0):
        product_id = None
        listing_id = None

    dia = _dia(fila.event_date)
    assert dia is not None
    amount_original, moneda_original, fx_fecha = _original_de(payload, kind, moneda, dia)
    desglose = None
    if kind == "sale":
        desglose = _desglose_de_venta(payload, plataforma=plataforma, amount=amount, moneda=moneda)

    return EventoLedger(
        platform=plataforma,
        kind=kind,
        event_date=dia,
        order_id=order_id,
        product_id=product_id,
        quantity=quantity,
        amount=amount,
        amount_currency=moneda,
        item_price=_money_from_payload(payload, "ItemPrice", moneda),
        item_tax=_money_from_payload(payload, "ItemTax", moneda),
        shipping_price=_money_from_payload(payload, "ShippingPrice", moneda),
        shipping_tax=_money_from_payload(payload, "ShippingTax", moneda),
        fee_type=fee_type,
        source_event_id=source_event_id,
        amount_original=amount_original,
        amount_original_currency=moneda_original,
        fx_fecha=fx_fecha,
        payload=payload,
        es_reversa=es_reversa,
        desglose=desglose,
        listing_id=listing_id,
    )


def plan_eventos(
    filas: list[FilaOrigenLedger] | tuple[FilaOrigenLedger, ...],
    *,
    listings: dict[tuple[str, str], tuple[int, int]],
    productos: dict[str, int],
) -> tuple[list[EventoLedger], Counter, Counter]:
    """Filas crudas -> eventos listos + skips (no escritos) + huecos producto."""
    eventos: list[EventoLedger] = []
    skips: Counter = Counter()
    huecos: Counter = Counter()
    con_reembolso = _pedidos_con_reembolso(filas)
    for fila in filas:
        motivo = _motivo_skip_basico(fila)
        if motivo is not None:
            skips[motivo] += 1
            continue
        assert isinstance(fila.amount, (int, float)) and not isinstance(fila.amount, bool)
        kind_fee = _lookup_kind(fila.event_type, fila.fee_category)
        assert kind_fee is not None
        kind, _ = kind_fee
        amount, _ = dinero_de_real(fila.amount)
        assert amount is not None
        es_reversa = _es_reversa(
            fila, kind, amount, _parse_payload(fila.raw_payload), con_reembolso
        )
        motivo_signo = _motivo_signo(kind, amount, es_reversa)
        if motivo_signo is not None:
            skips[motivo_signo] += 1
            continue
        ev = mapear_destino(fila, listings=listings, productos=productos, es_reversa=es_reversa)
        assert ev is not None
        payload = ev.payload or {}
        huecos["desglose_fiscal_negativo_descartado"] += _desglose_negativo_en_payload(
            payload, ev.amount_currency
        )
        if ev.kind == "sale" and ev.platform in _PLATAFORMAS_AMAZON and ev.desglose is None:
            huecos["venta sin desglose"] += 1
        if ev.kind == "sale" and ev.platform != "meli":
            asin = payload.get("ASIN")
            if not (isinstance(asin, str) and asin.strip()):
                huecos["venta sin ASIN"] += 1
            else:
                asin_s = asin.strip()
                qty_ok = ev.quantity is not None and ev.quantity > 0
                if listings.get((ev.platform, asin_s)) is None:
                    huecos["sin listing para ASIN"] += 1
                elif not qty_ok:
                    huecos["venta con ASIN sin cantidad"] += 1
        if ev.kind == "sale" and ev.platform == "meli":
            sku = fila.sku
            if not (isinstance(sku, str) and sku.strip()):
                huecos["venta meli sin sku"] += 1
            elif productos.get(sku.strip()) is None:
                huecos["venta meli sin producto"] += 1
            elif ev.quantity is None or ev.quantity <= 0:
                huecos["venta meli sin cantidad"] += 1
        eventos.append(ev)
    return eventos, skips, huecos


def _rows_skipped(skips: Counter) -> int:
    """Solo lo no escrito: `venta_sin_atribuir` y el desglose omitido son de
    ventas que si estan en el libro; van al skip_reason, no a rows_skipped."""
    return sum(n for motivo, n in skips.items() if motivo not in _MOTIVOS_DE_VENTA_ESCRITA)


def _instante_utc(texto: str | None) -> datetime | None:
    """created_at de la fuente: TEXT en UTC, con espacio o ISO con +00:00."""
    if not isinstance(texto, str) or not texto.strip():
        return None
    try:
        instante = datetime.fromisoformat(texto.strip())
    except ValueError:
        return None
    return instante.astimezone(UTC) if instante.tzinfo else instante.replace(tzinfo=UTC)


def _grupos_de_copia(
    origen: tuple[FilaOrigenLedger, ...],
) -> list[tuple[str, int, datetime | None]]:
    """(grupo, filas leidas, mayor created_at): amazon sin publicidad, meli todo."""
    grupos: dict[str, list[FilaOrigenLedger]] = {"amazon": [], "meli": []}
    for fila in origen:
        plataforma = (fila.platform or "").strip()
        ads = (fila.event_type or "").strip() == "fee" and fila.fee_category == "ads"
        if plataforma in ("amazon", "amazon_us") and not ads:
            grupos["amazon"].append(fila)
        elif plataforma == "meli":
            grupos["meli"].append(fila)
    copia = []
    for grupo, filas in grupos.items():
        instantes = [t for t in map(_instante_utc, (f.created_at for f in filas)) if t]
        copia.append((grupo, len(filas), max(instantes) if instantes else None))
    return copia


def _marcas_sello(
    copias: list[tuple[str, int, datetime | None]], ausencias_hasta: int | None
) -> list[str]:
    """Marcas del skip_reason: ausencias_hasta y fuente congelada por grupo."""
    marcas = []
    if ausencias_hasta is not None:
        marcas.append(f"ausencias_hasta={ausencias_hasta}")
    hoy = datetime.now(UTC).date()
    for grupo, _filas, max_created_at in copias:
        if max_created_at is None:
            marcas.append(f"fuente congelada {grupo}: sin fecha")
        elif max_created_at.date() < hoy - timedelta(days=MARGEN_RANCIO_DIAS):
            marcas.append(
                f"fuente congelada {grupo}: ultimo dato {max_created_at.date().isoformat()}"
            )
    return marcas


def _desglose_del_libro(ev: EventoLedger, libro: EventoLibro) -> DesgloseVenta | None:
    """Base de la venta con el importe del libro, que no se edita.

    Contabilidad recalcula el tipo de cambio de ventas de US ya ingeridas: la
    proporcion de sus bloques sigue valiendo. None si cambio la venta misma.
    """
    if ev.amount_currency != libro.amount_currency:
        return None
    if libro.amount_original not in (None, ev.amount_original):
        return None
    return _desglose_de_venta(
        ev.payload or {},
        plataforma=ev.platform,
        amount=libro.amount,
        moneda=libro.amount_currency,
    )


# VENTAS cierre 2: la pareja cerrada de un cargo provisional con su
# definitiva. La llave dice el tipo: segunda parte `fee_estimate` (la
# definitiva es otra llave que no sea `fee_estimate` ni etiqueta provisional)
# o ultimo tramo `LabmanLabelPurchase`/`LabmanLabelChargeBack` (la definitiva
# tiene segunda parte `shipping_label`). Se piden mismo platform, order_id,
# kind y fee_type.
_LABEL_PROVISIONAL = frozenset({"LabmanLabelPurchase", "LabmanLabelChargeBack"})

Reemplazos = dict[str, set[tuple[str, str, str | None, str | None]]]


def _provisional(source_event_id: str) -> str | None:
    """'fee_estimate' | 'etiqueta' si la llave es un cargo provisional."""
    partes = source_event_id.split("|")
    if len(partes) >= 2 and partes[1] == "fee_estimate":
        return "fee_estimate"
    if partes[-1] in _LABEL_PROVISIONAL:
        return "etiqueta"
    return None


def _no_gasta_tope(ev: EventoLibro, reemplazos: Reemplazos) -> bool:
    """Un cargo provisional ausente cuya definitiva queda en el libro con esta
    copia no gasta el tope: mismo platform, order_id, kind y fee_type."""
    if ev.kind != "fee":
        return False
    pareja = _provisional(ev.source_event_id)
    if pareja is None:
        return False
    return (ev.platform, ev.kind, ev.fee_type, ev.order_id) in reemplazos[pareja]


def _ausencias(
    origen: tuple[FilaOrigenLedger, ...],
    libro: list[EventoLibro],
    ausencias_hasta: int | None,
) -> tuple[list[int], list[int]]:
    """Guarda de la copia y eventos a marcar ausente o reaparecido.

    La copia solo dice que llaves siguen viniendo; que es cada evento lo dice
    el libro. Un evento cuenta si su llave viene y, si es reversa, si tambien
    viene la de un reembolso negativo del libro para su pedido.

    Falla entera (LedgerError) si la copia no trae filas, si una plataforma
    con eventos vivos trae cero filas o si las ausencias nuevas por plataforma
    pasan de max(50, 1 % de sus vivos), salvo ausencias_hasta en esta corrida.
    Lo insertado en esta corrida no sube ese limite. Un cargo provisional con
    su definitiva en el libro de esta corrida se marca ausente igual, pero no
    gasta el tope (VENTAS cierre 2). Solo reemplaza un cargo que de verdad
    queda en el libro con esta copia: una fila que la corrida descarta no
    reemplaza nada.
    """
    if not origen:
        raise LedgerError("copia vacia: ledger_events sin filas")
    llaves: set[tuple[str, str, str]] = set()
    filas: Counter = Counter()
    for fila in origen:
        plataforma = _PLATAFORMA_ORIGEN.get((fila.platform or "").strip())
        if plataforma is None:
            continue
        filas[plataforma] += 1
        kind = _lookup_kind(fila.event_type, fila.fee_category)
        dedupe = "" if fila.dedupe_key is None else str(fila.dedupe_key).strip()
        if kind is not None and dedupe:
            llaves.add((plataforma, kind[0], dedupe))
    con_reembolso = {
        (ev.platform, ev.order_id) for ev in libro if ev.es_reembolso and ev.clave in llaves
    }

    def _cuenta(ev: EventoLibro) -> bool:
        return ev.clave in llaves and (
            not ev.es_reversa or (ev.platform, ev.order_id) in con_reembolso
        )

    # Definitivas vigentes con esta copia, por (plataforma, kind, fee_type,
    # order_id); lo que queda fuera del libro (signo invalido, fila sin
    # cantidad...) no reemplaza a nadie.
    reemplazos: Reemplazos = {"fee_estimate": set(), "etiqueta": set()}
    for ev in libro:
        if ev.kind != "fee" or _provisional(ev.source_event_id) is not None or not _cuenta(ev):
            continue
        partes = ev.source_event_id.split("|")
        if len(partes) < 2:
            continue
        clave = (ev.platform, ev.kind, ev.fee_type, ev.order_id)
        reemplazos["fee_estimate"].add(clave)
        if partes[1] == "shipping_label":
            reemplazos["etiqueta"].add(clave)

    vivos: Counter = Counter()
    nuevas: Counter = Counter()
    ausentes: list[int] = []
    reaparecidas: list[int] = []
    for ev in libro:
        cuenta = _cuenta(ev)
        if ev.ausente:
            if cuenta:
                reaparecidas.append(ev.id)
            continue
        vivos[ev.platform] += not ev.de_esta_corrida
        if not cuenta:
            ausentes.append(ev.id)
            if not _no_gasta_tope(ev, reemplazos):
                nuevas[ev.platform] += 1
    for plataforma, n in vivos.items():
        if not filas[plataforma]:
            raise LedgerError(f"copia sin filas para la plataforma {plataforma}")
        limite = (
            ausencias_hasta
            if ausencias_hasta is not None
            else max(_AUSENCIAS_MIN, n * _AUSENCIAS_PCT // 100)
        )
        if nuevas[plataforma] > limite:
            raise LedgerError(
                f"ausencias nuevas en {plataforma}: {nuevas[plataforma]} > limite {limite}"
            )
    return ausentes, reaparecidas
