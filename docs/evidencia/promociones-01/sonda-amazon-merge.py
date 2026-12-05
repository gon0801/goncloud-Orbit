"""Sonda de sellado del merge de precio rebajado de Amazon (PROMOCIONES 01, S7).

Ceremonia igual a `tools/precio_sonda.py` y a la sonda de Mercado Libre de S5:
por omision es **dry-run** (solo lecturas) e imprime la candidata, su
`productType`, `our_price`, la fecha de `lastUpdatedDate` y los CUATRO cuerpos
exactos de PATCH, sin escribir. Solo muta cuando se pasan juntos
`--acepto-mutacion-real` y `--go` no vacio.

Que sella, sobre UN SKU activo de Amazon MX de poca venta:

1. Antes de escribir:
   - elige el SKU activo (`BUYABLE`) con menos venta en 180 dias, precio de
     lista estable 30 dias y mayor a 100 MXN;
   - exige GET de Listings (`includedData=attributes,summaries`) HTTP 200 con
     `our_price` presente (Decimal, nunca float) y `descuento_estado` sin
     ventana vigente ni futura (`parsear_descuento`);
   - guarda `productType`, `our_price`, la moneda y
     `summaries[0].lastUpdatedDate`.
2. `merge` con una ventana FUTURA (manana 06:00Z a pasado manana 06:00Z) y
   sondeo acotado (hasta 10 min, cada 15 s) hasta ver la ventana Y el
   `our_price` inicial.
3. `replace` del motor (`construir_cuerpo_parche`) con `our_price + 0.01` y
   sondeo hasta ver EN EL MISMO GET el precio nuevo Y la ventana: eso prueba
   que el `replace` del motor ya se proceso y NO borro la ventana. Enseguida
   el `replace` de vuelta al `our_price` original, con sondeo hasta verlo
   restaurado y la ventana intacta.
4. `merge` con `"discounted_price": null` y sondeo hasta que no quede
   descuento Y el `our_price` sea identico al inicial.

La aceptacion de cada PATCH es `_estado_aceptado` (2xx con `submissionId` y
`status=ACCEPTED`), la misma que usa el motor.

`productType` de los cuerpos: `PRODUCT`, el valor que sella
`construir_cuerpo_parche` y que el motor manda hoy con respuestas ACCEPTED
reales (cambios 38/39/41/47/48 de `precio_cambio`, 2026-10-31 y 2026-11-03,
SKUs con `productType` STORAGE_BOX en Listings). El `productType` que reporta
Listings se imprime aparte, como evidencia.

Limpieza ante cualquier fallo: los pasos 2 a 4 van en `try ... finally`. Si se
intento el primer `merge`, el `finally` manda el `merge` con `null` (3
reintentos); si se INTENTO el paso 3, manda tambien el `replace` al
`our_price` original (3 reintentos, idempotente); y confirma con sondeo
acotado que no quedo descuento y que el precio volvio al inicial. Si algo
queda, la PRIMERA linea de la salida trae la instruccion manual para Seller
Central, el exit es distinto de 0 y hay que avisar al coordinador.

Toda la salida y todo cuerpo de respuesta pasan por `app.redaction.scrub`:
cero tokens LWA, secrets, claves AWS ni DSN en la evidencia. La ventana es
futura: nadie compra con descuento mientras corre la sonda.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import time
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

import httpx

from app.ceremonia import ErrorCeremonia, valida_ceremonia
from app.db import OrbitDbError, connect
from app.redaction import scrub
from app.spapi.client import (
    MERCADOS,
    VENDEDORES_PROPIOS,
    SpapiClient,
    SpapiError,
    construir_ruta_listings,
)
from app.spapi.listings import parsear_descuento, parsear_our_price
from app.spapi.precio_write import _estado_aceptado, construir_cuerpo_parche, construir_escritor

PLATAFORMA = "amazon_mx"
MERCADO = MERCADOS[PLATAFORMA]
MONEDA = "MXN"
# El mismo `productType` que manda el motor (sellado por A.4 y con ACCEPTED
# reales); Listings hoy no lo coteja con el productType de la publicacion.
PRODUCT_TYPE_PARCHE = "PRODUCT"

SEGUNDOS_SONDEO = 600.0
INTERVALO_SONDEO = 15.0
MAX_REINTENTOS_LIMPIEZA = 3
HORA_UTC_VENTANA = 6
PRECIO_MINIMO = Decimal("100")
PRECIO_MAXIMO = Decimal("3000")
DESCUENTO_SONDA = Decimal("1.00")
TOPE_CANDIDATAS = 10

AVISO_LEFTOVER = (
    "ALERTA: la sonda S7 NO pudo devolver el SKU {sku} (ASIN {asin}) a su estado inicial."
    " QUEDA un precio rebajado o un precio de lista distinto. Entra AHORA a Seller Central"
    " > Precios > Gestionar precios, busca {sku}: (1) borra el precio de oferta (precio"
    " rebajado) y (2) deja el precio de lista en {precio} MXN. La ventana de la sonda era"
    " FUTURA ({inicio} a {fin}): nadie compra con descuento mientras tanto, pero el precio"
    " de lista debe volver a {precio} MXN. Ultima lectura: {lectura}."
)

# Candidatas: SKU activo (BUYABLE) con la ultima foto de Listings sin descuento
# vigente ni futuro, precio de lista estable en 30 dias y con la menor venta
# (180 dias; desempata la venta historica y luego el precio mas bajo, que deja
# la menor exposicion al descuento de la sonda).
_SQL_CANDIDATAS = """
WITH ult AS (
    SELECT DISTINCT ON (seller_sku) seller_sku, asin, status, product_type,
           last_updated_date, observed_at, our_price, our_price_currency,
           descuento_estado
      FROM spapi_listing_estado_observation
     WHERE platform = %s AND seller_sku IS NOT NULL
     ORDER BY seller_sku, observed_at DESC
), estab AS (
    SELECT seller_sku, count(DISTINCT our_price) AS precios_distintos
      FROM spapi_listing_estado_observation
     WHERE platform = %s AND observed_at >= now() - interval '30 days'
     GROUP BY 1
), ventas AS (
    SELECT a.listing_id,
           sum(le.quantity) FILTER (WHERE le.event_date >= current_date - 180) AS unid_180d,
           sum(le.quantity) AS unid_total
      FROM ledger_event le
      JOIN ledger_event_atribucion a
        ON a.ledger_event_id = le.id AND a.platform = %s
     WHERE le.platform = %s AND le.kind = 'sale'
     GROUP BY 1
)
SELECT l.id, l.seller_sku, u.asin, u.product_type, u.our_price,
       coalesce(v.unid_180d, 0) AS unid_180d,
       coalesce(v.unid_total, 0) AS unid_total
  FROM ult u
  JOIN listing l ON l.platform = %s AND l.seller_sku = u.seller_sku
  LEFT JOIN ventas v ON v.listing_id = l.id
  LEFT JOIN estab e ON e.seller_sku = u.seller_sku
 WHERE u.our_price IS NOT NULL
   AND u.our_price_currency = %s
   AND u.our_price >= %s
   AND u.our_price <= %s
   AND u.status LIKE '%%BUYABLE%%'
   AND u.descuento_estado = 'ninguno'
   AND u.observed_at >= now() - interval '36 hours'
   AND coalesce(e.precios_distintos, 1) = 1
 ORDER BY unid_180d ASC, unid_total ASC, u.our_price ASC
 LIMIT %s
"""


class Abortar(RuntimeError):
    """Fallo fail-closed de la sonda: mensaje al dueno, exit 2."""


class RechazoCandidata(Abortar):
    """La candidata no cumple una precondicion de lectura; se prueba la siguiente."""


class LecturaFallida(RuntimeError):
    """Un GET de Listings no respondio 200 o no dejo parsear el estado."""


class ContratoListing(LecturaFallida):
    """El GET respondio 200 pero no trae la forma esperada de Listings."""


@dataclass(frozen=True)
class Candidata:
    listing_id: int
    sku: str
    asin: str | None
    unid_180d: int
    unid_total: int
    product_type: str
    status: str
    last_updated_date: str
    our_price: Decimal
    moneda: str


@dataclass(frozen=True)
class EstadoGet:
    our_price: Decimal | None
    moneda: str | None
    ventanas: list[dict] | None
    descuento_estado: str
    product_type: str | None
    status: str | None
    last_updated_date: str | None


@dataclass(frozen=True)
class Plan:
    inicio: dt.datetime
    fin: dt.datetime
    descontado: Decimal
    subida: Decimal
    cuerpo_merge: dict
    cuerpo_subida: dict
    cuerpo_vuelta: dict
    cuerpo_null: dict


class Bitacora:
    """Acumula la salida para poder anteponer el aviso de estado leftover.

    El aviso tiene que quedar en la PRIMERA linea del archivo de evidencia y
    solo se sabe al final. Cada linea se acumula (y se emite al cerrar por
    stdout) y ademas se copia al stderr con `flush=True` en cuanto ocurre,
    para que la corrida larga nunca quede en silencio.
    """

    def __init__(self, vivo: bool = True) -> None:
        self.lineas: list[str] = []
        self.vivo = vivo

    def linea(self, texto: str = "") -> None:
        limpio = scrub(texto)
        self.lineas.append(limpio)
        if self.vivo:
            print(limpio, file=sys.stderr, flush=True)

    def emitir(self, alerta: str | None = None) -> None:
        if alerta:
            print(scrub(alerta), flush=True)
        for linea in self.lineas:
            print(linea, flush=True)


def _json(valor: object) -> str:
    return scrub(json.dumps(valor, ensure_ascii=False, sort_keys=True, default=str))


def _decimal(valor: object) -> Decimal | None:
    """Monto de la fuente como `Decimal`; invalido o no finito, `None`."""
    if valor is None or isinstance(valor, bool):
        return None
    try:
        numero = Decimal(str(valor).strip())
    except (InvalidOperation, ValueError):
        return None
    return numero if numero.is_finite() else None


def _monto(valor: Decimal | None) -> str:
    return "-" if valor is None else f"{valor:.2f}"


def _texto(valor: object) -> str | None:
    return valor.strip() if isinstance(valor, str) and valor.strip() else None


def _estado_texto(valor: object) -> str | None:
    if isinstance(valor, str):
        return _texto(valor)
    if isinstance(valor, list):
        formas = sorted({v.strip() for v in valor if isinstance(v, str) and v.strip()})
        return ",".join(formas) if formas else None
    return None


def _iso(momento: dt.datetime) -> str:
    return momento.astimezone(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _instante(valor: object) -> dt.datetime | None:
    if not isinstance(valor, str) or not valor.strip():
        return None
    texto = valor.strip()
    iso = texto[:-1] + "+00:00" if texto.endswith("Z") else texto
    try:
        momento = dt.datetime.fromisoformat(iso)
    except ValueError:
        return None
    if momento.tzinfo is None:
        momento = momento.replace(tzinfo=dt.UTC)
    return momento.astimezone(dt.UTC)


def _dsn_lectura() -> str:
    dsn = os.environ.get("ORBIT_DSN_READ")
    if not dsn:
        raise Abortar("ORBIT_DSN_READ no esta en el entorno (la sonda jamas usa admin)")
    return dsn


def _ceremonia(args) -> bool:
    try:
        return valida_ceremonia(acepto=args.acepto_mutacion_real, go=args.go, exige_huella=False)
    except ErrorCeremonia as exc:
        raise Abortar(str(exc)) from None


def _interpreta(cuerpo: object, ahora: dt.datetime) -> EstadoGet:
    if not isinstance(cuerpo, dict):
        raise ContratoListing("el GET no devolvio un objeto JSON")
    lote = cuerpo.get("summaries")
    if not isinstance(lote, list) or not lote:
        raise ContratoListing("el GET no trae summaries")
    resumen = next(
        (s for s in lote if isinstance(s, dict) and s.get("marketplaceId") == MERCADO),
        None,
    )
    if resumen is None:
        resumen = next((s for s in lote if isinstance(s, dict)), None)
    if resumen is None:
        raise ContratoListing("summaries sin ningun objeto")
    attributes = cuerpo.get("attributes")
    our_price, moneda = parsear_our_price(attributes)
    ventanas, descuento_estado = parsear_descuento(attributes, ahora=ahora)
    return EstadoGet(
        our_price=our_price,
        moneda=moneda,
        ventanas=ventanas,
        descuento_estado=descuento_estado,
        product_type=_texto(resumen.get("productType")),
        status=_estado_texto(resumen.get("status")),
        last_updated_date=_texto(resumen.get("lastUpdatedDate")),
    )


def _get_estado(lector, sku: str, ahora: dt.datetime) -> EstadoGet:
    ruta = construir_ruta_listings(VENDEDORES_PROPIOS[MERCADO], sku)
    params = {"marketplaceIds": MERCADO, "includedData": "attributes,summaries"}
    try:
        resp = lector.get(ruta, params=params)
    except SpapiError as exc:
        raise Abortar(f"GET Listings fallo: {scrub(str(exc))}") from None
    if resp.status_code in (401, 403):
        raise Abortar(f"acceso rechazado ({resp.status_code}) a Listings: pase vencido")
    if resp.status_code != 200:
        raise LecturaFallida(f"GET Listings HTTP {resp.status_code}")
    try:
        cuerpo = json.loads(resp.text, parse_float=Decimal)
    except ValueError:
        raise ContratoListing("GET Listings con cuerpo no JSON") from None
    return _interpreta(cuerpo, ahora)


def _sin_descuento(estado: EstadoGet) -> bool:
    return estado.descuento_estado == "ninguno" and not estado.ventanas


def _ventana_intacta(
    estado: EstadoGet, inicio: dt.datetime, fin: dt.datetime, valor: Decimal
) -> bool:
    if not estado.ventanas or len(estado.ventanas) != 1:
        return False
    ventana = estado.ventanas[0]
    return (
        _instante(ventana.get("start_at")) == inicio
        and _instante(ventana.get("end_at")) == fin
        and _decimal(ventana.get("value_with_tax")) == valor
    )


def _fila_a_candidata(fila: tuple) -> Candidata:
    listing_id, sku, asin, product_type, our_price, unid_180d, unid_total = fila
    precio = _decimal(our_price)
    if precio is None:
        raise RechazoCandidata(f"fila de {sku} sin our_price legible ({our_price!r})")
    return Candidata(
        listing_id=int(listing_id),
        sku=str(sku),
        asin=asin,
        unid_180d=int(unid_180d),
        unid_total=int(unid_total),
        product_type=str(product_type or ""),
        status="",
        last_updated_date="",
        our_price=precio,
        moneda=MONEDA,
    )


def _preflight(lector, candidata: Candidata, bitacora: Bitacora, ahora: dt.datetime) -> Candidata:
    estado = _get_estado(lector, candidata.sku, ahora)
    ruta = construir_ruta_listings(VENDEDORES_PROPIOS[MERCADO], candidata.sku)
    bitacora.linea(f"[paso1] GET {ruta} includedData=attributes,summaries -> HTTP 200")
    if "BUYABLE" not in (estado.status or ""):
        raise RechazoCandidata(f"status sin BUYABLE ({estado.status!r})")
    if estado.our_price is None or estado.moneda is None:
        raise RechazoCandidata("sin our_price con moneda en attributes")
    precio = estado.our_price
    if precio != precio.quantize(Decimal("0.01")):
        raise RechazoCandidata(f"our_price {precio} tiene mas de 2 decimales")
    if estado.moneda != MONEDA:
        raise RechazoCandidata(f"moneda {estado.moneda!r} distinta de {MONEDA}")
    if not _sin_descuento(estado):
        raise RechazoCandidata(
            f"descuento_estado={estado.descuento_estado} ventanas={len(estado.ventanas or [])}"
        )
    if not estado.product_type:
        raise RechazoCandidata("summaries sin productType")
    if not estado.last_updated_date:
        raise RechazoCandidata("summaries sin lastUpdatedDate")
    bitacora.linea(
        f"[paso1] productType(listings)={estado.product_type} status={estado.status}"
        f" lastUpdatedDate={estado.last_updated_date}"
    )
    bitacora.linea(
        f"[paso1] our_price={_monto(precio)} {estado.moneda}"
        f" descuento_estado={estado.descuento_estado}"
        f" ventanas={len(estado.ventanas or [])}"
    )
    return Candidata(
        listing_id=candidata.listing_id,
        sku=candidata.sku,
        asin=candidata.asin,
        unid_180d=candidata.unid_180d,
        unid_total=candidata.unid_total,
        product_type=estado.product_type,
        status=estado.status or "",
        last_updated_date=estado.last_updated_date,
        our_price=precio,
        moneda=estado.moneda,
    )


def _elige(conn, lector, bitacora: Bitacora, ahora: dt.datetime) -> Candidata:
    filas = conn.execute(
        _SQL_CANDIDATAS,
        (
            PLATAFORMA,
            PLATAFORMA,
            PLATAFORMA,
            PLATAFORMA,
            PLATAFORMA,
            MONEDA,
            PRECIO_MINIMO,
            PRECIO_MAXIMO,
            TOPE_CANDIDATAS,
        ),
    ).fetchall()
    if not filas:
        raise Abortar("no hay SKUs activos de Amazon MX con poca venta y sin descuento")
    bitacora.linea(
        f"[candidatas] {len(filas)} SKUs activos con poca venta, precio estable"
        " y descuento_estado=ninguno; se prueba de menor a mayor venta"
    )
    for fila in filas:
        candidata = _fila_a_candidata(fila)
        try:
            elegida = _preflight(lector, candidata, bitacora, ahora)
        except RechazoCandidata as exc:
            bitacora.linea(f"[descarta] sku={candidata.sku}: {scrub(str(exc))}")
            continue
        bitacora.linea(
            f"[candidata] listing={elegida.listing_id} sku={elegida.sku}"
            f" asin={elegida.asin} product_type={elegida.product_type}"
            f" unid_180d={elegida.unid_180d} unid_total={elegida.unid_total}"
            f" our_price={_monto(elegida.our_price)} {elegida.moneda}"
        )
        return elegida
    raise Abortar("ninguna candidata paso el preflight de Listings")


def _entrada_merge(moneda: str, discounted: object) -> list[dict]:
    return [
        {
            "marketplace_id": MERCADO,
            "currency": moneda,
            "audience": "ALL",
            "discounted_price": discounted,
        }
    ]


def _cuerpo_merge(moneda: str, discounted: object) -> dict:
    return {
        "productType": PRODUCT_TYPE_PARCHE,
        "patches": [
            {
                "op": "merge",
                "path": "/attributes/purchasable_offer",
                "value": _entrada_merge(moneda, discounted),
            }
        ],
    }


def _plan(candidata: Candidata, ahora: dt.datetime) -> Plan:
    dia = ahora.astimezone(dt.UTC).date()
    inicio = dt.datetime.combine(
        dia + dt.timedelta(days=1), dt.time(HORA_UTC_VENTANA), tzinfo=dt.UTC
    )
    fin = inicio + dt.timedelta(days=1)
    descontado = candidata.our_price - DESCUENTO_SONDA
    if descontado <= 0 or descontado >= candidata.our_price:
        raise Abortar(f"descuento invalido: {_monto(candidata.our_price)} -> {_monto(descontado)}")
    if descontado != descontado.quantize(Decimal("0.01")):
        raise Abortar(f"precio rebajado {descontado} no tiene 2 decimales")
    subida = candidata.our_price + Decimal("0.01")
    ventana = [
        {
            "schedule": [
                {
                    "start_at": _iso(inicio),
                    "end_at": _iso(fin),
                    "value_with_tax": _monto(descontado),
                }
            ]
        }
    ]
    return Plan(
        inicio=inicio,
        fin=fin,
        descontado=descontado,
        subida=subida,
        cuerpo_merge=_cuerpo_merge(candidata.moneda, ventana),
        cuerpo_subida=construir_cuerpo_parche(
            platform=PLATAFORMA,
            sku=candidata.sku,
            precio=subida,
            moneda=candidata.moneda,
        ),
        cuerpo_vuelta=construir_cuerpo_parche(
            platform=PLATAFORMA,
            sku=candidata.sku,
            precio=candidata.our_price,
            moneda=candidata.moneda,
        ),
        cuerpo_null=_cuerpo_merge(candidata.moneda, None),
    )


def _imprime_plan(candidata: Candidata, plan: Plan, bitacora: Bitacora) -> None:
    descuento = (DESCUENTO_SONDA / candidata.our_price * 100).quantize(Decimal("0.01"))
    bitacora.linea(f"[plan] ventana futura {_iso(plan.inicio)} -> {_iso(plan.fin)} (UTC)")
    bitacora.linea(
        f"[plan] descuento {_monto(candidata.our_price)} -> {_monto(plan.descontado)}"
        f" (-{_monto(DESCUENTO_SONDA)}, {descuento}%)"
    )
    bitacora.linea(
        f"[plan] productType de los cuerpos={PRODUCT_TYPE_PARCHE}"
        " (el mismo del motor; listings reporta " + candidata.product_type + ")"
    )
    bitacora.linea(f"[plan] PATCH 1/4 merge ventana = {_json(plan.cuerpo_merge)}")
    bitacora.linea(f"[plan] PATCH 2/4 replace subida = {_json(plan.cuerpo_subida)}")
    bitacora.linea(f"[plan] PATCH 3/4 replace vuelta = {_json(plan.cuerpo_vuelta)}")
    bitacora.linea(f"[plan] PATCH 4/4 merge null = {_json(plan.cuerpo_null)}")


def _patch(escritor, sku: str, cuerpo: dict, bitacora: Bitacora, etiqueta: str) -> bool:
    bitacora.linea(f"[{etiqueta}] PATCH cuerpo={_json(cuerpo)}")
    try:
        resp = escritor.patch_listing(sku, cuerpo)
    except (httpx.HTTPError, OSError, SpapiError) as exc:
        raise Abortar(f"PATCH {etiqueta} fallo: {scrub(str(exc))}") from None
    aceptado, ack = _estado_aceptado(resp)
    bitacora.linea(
        f"[{etiqueta}] HTTP {resp.status_code} aceptado={aceptado} respuesta={_json(ack)}"
    )
    return aceptado


def _describe(estado: EstadoGet | None) -> str:
    if estado is None:
        return "sin lectura"
    return (
        f"our_price={_monto(estado.our_price)} {estado.moneda or '-'}"
        f" descuento_estado={estado.descuento_estado}"
        f" ventanas={len(estado.ventanas or [])}"
    )


def _sondea(
    lector,
    sku: str,
    condicion,
    bitacora: Bitacora,
    titulo: str,
    ahora_fn,
    dormir,
    reloj,
) -> tuple[bool, EstadoGet | None]:
    """Sondeo acotado a `SEGUNDOS_SONDEO`; devuelve (logrado, ultima lectura)."""
    inicio = reloj()
    intento = 0
    ultimo: EstadoGet | None = None
    while True:
        intento += 1
        try:
            estado = _get_estado(lector, sku, ahora_fn())
        except LecturaFallida as exc:
            bitacora.linea(f"[{titulo}] sondeo {intento} lectura fallida: {scrub(str(exc))}")
            estado = None
        if estado is not None:
            logrado = condicion(estado)
            bitacora.linea(
                f"[{titulo}] sondeo {intento} t={reloj() - inicio:.0f}s"
                f" {_describe(estado)} -> {'OK' if logrado else 'aun no'}"
            )
            if logrado:
                return True, estado
            ultimo = estado
        if reloj() - inicio >= SEGUNDOS_SONDEO:
            return False, ultimo
        dormir(INTERVALO_SONDEO)


def _paso2(escritor, lector, candidata: Candidata, plan: Plan, bitacora, ahora_fn, dormir, reloj):
    if not _patch(escritor, candidata.sku, plan.cuerpo_merge, bitacora, "paso2"):
        raise Abortar("el merge de la ventana futura no fue aceptado")
    logrado, _ = _sondea(
        lector,
        candidata.sku,
        lambda e: (
            e.our_price == candidata.our_price
            and _ventana_intacta(e, plan.inicio, plan.fin, plan.descontado)
        ),
        bitacora,
        "paso2",
        ahora_fn,
        dormir,
        reloj,
    )
    if not logrado:
        raise Abortar("la ventana futura no aparecio en Listings en 10 minutos")


def _paso3(escritor, lector, candidata: Candidata, plan: Plan, bitacora, ahora_fn, dormir, reloj):
    if not _patch(escritor, candidata.sku, plan.cuerpo_subida, bitacora, "paso3-subida"):
        raise Abortar("el replace del motor con our_price + 0.01 no fue aceptado")
    logrado, _ = _sondea(
        lector,
        candidata.sku,
        lambda e: (
            e.our_price == plan.subida
            and _ventana_intacta(e, plan.inicio, plan.fin, plan.descontado)
        ),
        bitacora,
        "paso3",
        ahora_fn,
        dormir,
        reloj,
    )
    if not logrado:
        raise Abortar(
            "no se vio EN EL MISMO GET el our_price + 0.01 y la ventana futura en 10 minutos"
        )
    if not _patch(escritor, candidata.sku, plan.cuerpo_vuelta, bitacora, "paso3-vuelta"):
        raise Abortar("el replace de vuelta al our_price original no fue aceptado")
    logrado, _ = _sondea(
        lector,
        candidata.sku,
        lambda e: (
            e.our_price == candidata.our_price
            and _ventana_intacta(e, plan.inicio, plan.fin, plan.descontado)
        ),
        bitacora,
        "paso3-vuelta",
        ahora_fn,
        dormir,
        reloj,
    )
    if not logrado:
        raise Abortar("no se vio el our_price original con la ventana intacta en 10 minutos")


def _paso4(escritor, lector, candidata: Candidata, plan: Plan, bitacora, ahora_fn, dormir, reloj):
    if not _patch(escritor, candidata.sku, plan.cuerpo_null, bitacora, "paso4"):
        raise Abortar("el merge con discounted_price=null no fue aceptado")
    logrado, _ = _sondea(
        lector,
        candidata.sku,
        lambda e: e.our_price == candidata.our_price and _sin_descuento(e),
        bitacora,
        "paso4",
        ahora_fn,
        dormir,
        reloj,
    )
    if not logrado:
        raise Abortar("no se confirmo 'sin descuento y our_price original' en 10 minutos")


def _reintenta_patch(
    escritor, sku: str, cuerpo: dict, bitacora: Bitacora, etiqueta: str, dormir
) -> bool:
    """Hasta 3 PATCH identicos; True en cuanto uno queda ACCEPTED."""
    for intento in range(1, MAX_REINTENTOS_LIMPIEZA + 1):
        try:
            if _patch(escritor, sku, cuerpo, bitacora, f"{etiqueta}-intento-{intento}"):
                return True
        except Abortar as exc:
            bitacora.linea(f"[{etiqueta}] intento {intento} fallo: {scrub(str(exc))}")
        if intento < MAX_REINTENTOS_LIMPIEZA:
            dormir(INTERVALO_SONDEO)
    return False


def _limpia(
    escritor,
    lector,
    candidata: Candidata,
    plan: Plan,
    bitacora: Bitacora,
    ahora_fn,
    dormir,
    reloj,
    *,
    merge_intentado: bool,
    replace_intentado: bool,
) -> bool:
    """Limpieza incondicional: merge null + replace original + confirmacion."""
    if not merge_intentado and not replace_intentado:
        return _sin_descuento(_get_estado(lector, candidata.sku, ahora_fn()))
    bitacora.linea(
        f"[limpieza] sku={candidata.sku} merge_intentado={merge_intentado}"
        f" replace_intentado={replace_intentado}: se limpia SIEMPRE"
    )
    if merge_intentado and not _reintenta_patch(
        escritor, candidata.sku, plan.cuerpo_null, bitacora, "limpieza-merge-null", dormir
    ):
        bitacora.linea("[limpieza] el merge con null no fue aceptado tras 3 intentos")
    if replace_intentado and not _reintenta_patch(
        escritor,
        candidata.sku,
        plan.cuerpo_vuelta,
        bitacora,
        "limpieza-replace-original",
        dormir,
    ):
        bitacora.linea("[limpieza] el replace al precio original no fue aceptado tras 3 intentos")
    logrado, _ = _sondea(
        lector,
        candidata.sku,
        lambda e: e.our_price == candidata.our_price and _sin_descuento(e),
        bitacora,
        "limpieza-sondeo",
        ahora_fn,
        dormir,
        reloj,
    )
    return logrado


def _ultima_lectura(lector, candidata: Candidata, ahora_fn) -> str:
    try:
        return _describe(_get_estado(lector, candidata.sku, ahora_fn()))
    except (Abortar, LecturaFallida) as exc:
        return f"ilegible ({scrub(str(exc))})"


def _corre_vivo(
    escritor,
    lector,
    candidata: Candidata,
    plan: Plan,
    bitacora: Bitacora,
    ahora_fn,
    dormir,
    reloj,
) -> tuple[int, str | None]:
    """Pasos 2 a 4 dentro de try/finally; devuelve (exit, aviso_first_line)."""
    merge_intentado = False
    replace_intentado = False
    limpio_confirmado = False
    fallo: str | None = None
    try:
        merge_intentado = True
        _paso2(escritor, lector, candidata, plan, bitacora, ahora_fn, dormir, reloj)
        replace_intentado = True
        _paso3(escritor, lector, candidata, plan, bitacora, ahora_fn, dormir, reloj)
        _paso4(escritor, lector, candidata, plan, bitacora, ahora_fn, dormir, reloj)
        limpio_confirmado = True
    except Abortar as exc:
        fallo = scrub(str(exc))
        bitacora.linea(f"[error] {fallo}")
    except (httpx.HTTPError, OSError) as exc:
        fallo = f"red en los pasos 2-4: {scrub(str(exc))}"
        bitacora.linea(f"[error] {fallo}")
    finally:
        if not limpio_confirmado:
            try:
                limpio_confirmado = _limpia(
                    escritor,
                    lector,
                    candidata,
                    plan,
                    bitacora,
                    ahora_fn,
                    dormir,
                    reloj,
                    merge_intentado=merge_intentado,
                    replace_intentado=replace_intentado,
                )
            except Exception as exc:  # la limpieza nunca debe enmascarar el fallo
                bitacora.linea(f"[limpieza] fallo inesperado: {scrub(str(exc))}")

    if not limpio_confirmado:
        aviso = AVISO_LEFTOVER.format(
            sku=candidata.sku,
            asin=candidata.asin,
            precio=_monto(candidata.our_price),
            inicio=_iso(plan.inicio),
            fin=_iso(plan.fin),
            lectura=_ultima_lectura(lector, candidata, ahora_fn),
        )
        return 3, aviso
    if fallo:
        bitacora.linea(f"[limpieza] OK: estado devuelto al inicial, pero la sonda fallo: {fallo}")
        return 1, None
    bitacora.linea(
        f"[final] our_price={_monto(candidata.our_price)} {candidata.moneda}"
        " y sin discounted_price: estado identico al inicial"
    )
    return 0, None


def main(
    argv=None,
    *,
    lector=None,
    escritor=None,
    conn=None,
    ahora: dt.datetime | None = None,
    reloj=time.monotonic,
    dormir=time.sleep,
) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--acepto-mutacion-real", action="store_true")
    ap.add_argument("--go", default=None)
    args = ap.parse_args(argv)

    bitacora = Bitacora()
    propio_lector = lector is None
    propia_conn = conn is None
    try:
        mutar = _ceremonia(args)
        bitacora.linea(
            "== PROMOCIONES 01 S7: sonda de merge de precio rebajado de Amazon MX"
            f" ({'EN VIVO' if mutar else 'DRY-RUN'}) =="
        )
        if conn is None:
            conn = connect(_dsn_lectura(), autocommit=True)
        if lector is None:
            lector = SpapiClient()
        if ahora is not None:

            def ahora_fn():
                return ahora
        else:

            def ahora_fn():
                return dt.datetime.now(dt.UTC)

        candidata = _elige(conn, lector, bitacora, ahora_fn())
        plan = _plan(candidata, ahora_fn())
        _imprime_plan(candidata, plan, bitacora)

        if not mutar:
            bitacora.linea("[dry-run] sin --acepto-mutacion-real --go: no se escribe nada")
            bitacora.linea("== RESULTADO: OK (exit 0) ==")
            bitacora.emitir()
            return 0

        if escritor is None:
            escritor = construir_escritor(lector, PLATAFORMA, sleep=dormir)
        codigo, aviso = _corre_vivo(
            escritor, lector, candidata, plan, bitacora, ahora_fn, dormir, reloj
        )
        bitacora.linea(f"== RESULTADO: {'OK' if codigo == 0 else 'FALLA'} (exit {codigo}) ==")
        bitacora.emitir(alerta=aviso)
        return codigo
    except Abortar as exc:
        bitacora.linea(f"sonda: {scrub(str(exc))}")
        bitacora.linea("== RESULTADO: FALLA (exit 2) ==")
        bitacora.emitir()
        return 2
    except OrbitDbError as exc:
        bitacora.linea(f"sonda: {scrub(str(exc))}")
        bitacora.linea("== RESULTADO: FALLA (exit 2) ==")
        bitacora.emitir()
        return 2
    finally:
        if propio_lector and lector is not None:
            lector.close()
        if propia_conn and conn is not None:
            conn.close()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Abortar as exc:
        print(f"sonda-amazon-merge: {scrub(str(exc))}", file=sys.stderr)
        sys.exit(2)
