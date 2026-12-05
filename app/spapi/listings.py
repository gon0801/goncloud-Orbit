"""Pase diario de Listings Items 2021-08-01 (SP-API 01 A.4, D1/D4/D6).

Por cada seller_sku propio en `listing` (por plataforma, MX + US): una
llamada con `SpapiClient` al item (`sku` + `summaries`, E/0.3) y una fila
append-only en `spapi_listing_estado_observation` (migracion 0035), clave
`(seller_sku, platform, observed_at)`.

El estado sale de summaries[0] del marketplace pedido (si hay varios, el
que calza con el marketplaceId; sin summary = fila no escrita). `status`
se guarda TEXT tal cual (lista oficial OPEN/CLOSED/etc., sin enum
inventado).

PROMOCIONES 01 (0108): el pase pide tambien `attributes` y guarda
`our_price` con su moneda y las ventanas de `discounted_price` de la
entrada `ALL` del mercado, con `descuento_estado` (`ninguno`,
`solo_vencidos`, `vigente_o_futuro`, `ilegible`). El JSON se parsea con
`parse_float=Decimal` (regla 4: ningun float en un monto). Si `attributes`
no se puede leer, la fila se escribe igual con `ilegible`: el SKU no sale
del universo canonico.

Transacciones y fallos (patron pricing F1/F2): una transaccion por SKU,
error por SKU (404/403/5xx) = skip contado y la corrida sigue; racha de
fallos aborta con el mismo criterio de _vigilar_umbral.

Un numero, una fuente (D2): el bridge sigue mandando en precio/stock de
`listing`; esto es solo estado del listing. Ninguna escritura a Amazon.
"""

from __future__ import annotations

import argparse
import datetime
import logging
import time
from collections import Counter
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

import psycopg
from psycopg.types.json import Json

from app.redaction import install_scrub_filter
from app.spapi._ingesta import (
    MONEDAS_SPAPI,
    abrir_run_spapi,
    ejecutar_cli_spapi,
    ejecutar_con_politica_f2,
    formato_skip_reason,
    llamar_json_spapi,
    sellar_fallo_spapi,
    sellar_spapi,
    texto_limpio,
    vigilar_umbral,
)
from app.spapi._ingesta import (
    AvanceEntidad as _Avance,
)
from app.spapi.client import (
    MERCADOS,
    VENDEDORES_PROPIOS,
    CuboTasa,
    SpapiClient,
    SpapiNoPermitida,
    construir_ruta_listings,
)
from app.spapi.salud import evaluar_alertas

logger = logging.getLogger(__name__)
install_scrub_filter(logger)

SOURCE = "spapi_listings"
API_VERSION = "2021-08-01"

# Rate limit oficial de Listings (E/0.3: x-amzn-ratelimit-limit 5.0).
LISTINGS_TASA_SEG = 5.0
LISTINGS_BURST = 5

_SQL_UNIVERSO = (
    "SELECT DISTINCT seller_sku FROM listing"
    " WHERE platform = %s AND seller_sku IS NOT NULL AND btrim(seller_sku) <> ''"
    " ORDER BY 1"
)
_SQL_INSERTAR = """
INSERT INTO spapi_listing_estado_observation
    (seller_sku, asin, platform, status, product_type,
     last_updated_date, api_version, observed_at, ingest_run_id,
     our_price, our_price_currency, descuentos, descuento_estado)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
ON CONFLICT (seller_sku, platform, observed_at) DO NOTHING
"""

# Tope de cordura de un monto SP-API (mismo criterio que _ingesta).
_MAX_MONTO = Decimal(10) ** 10


class EstadoOmitido(Exception):
    """El SKU no deja fila; lleva el motivo contable del skip."""

    def __init__(self, motivo: str) -> None:
        super().__init__(motivo)
        self.motivo = motivo


class IngestaListingsError(Exception):
    """La corrida no pudo completarse (el sello ok=false queda cuando se puede)."""


@dataclass(frozen=True)
class EstadoParseado:
    seller_sku: str
    asin: str | None
    status: str | None
    product_type: str | None
    last_updated_date: datetime.datetime | None
    our_price: Decimal | None
    our_price_currency: str | None
    descuentos: list[dict] | None
    descuento_estado: str


@dataclass(frozen=True)
class ResultadoIngesta:
    run_id: int
    ok: bool
    escritas: int
    omitidas: int
    skip_reason: str | None
    asins_vistos: int
    llamadas: int
    segundos: float


_texto = texto_limpio


def _estado_texto(valor: Any) -> str | None:
    # SP-API define status como lista ([BUYABLE, DISCOVERABLE]), pero tambien
    # se tolera escalar; el join ordenado garantiza determinismo.
    if isinstance(valor, str):
        return _texto(valor)
    if isinstance(valor, list):
        formas = sorted({v.strip() for v in valor if isinstance(v, str) and v.strip()})
        return ",".join(formas) if formas else None
    return None


def _parsear_tiempo(valor: Any) -> datetime.datetime | None:
    # lastUpdatedDate ISO (E/0.3 no pino el formato exacto; se acepta lo que
    # fromisoformat entiende, con Zulu). Ilegible = NULL (regla 3), no omit.
    if not isinstance(valor, str) or not valor.strip():
        return None
    texto = valor.strip()
    iso = texto[:-1] + "+00:00" if texto.endswith("Z") else texto
    try:
        momento = datetime.datetime.fromisoformat(iso)
    except ValueError:
        return None
    if momento.tzinfo is None:
        momento = momento.replace(tzinfo=datetime.UTC)
    return momento.astimezone(datetime.UTC)


def _moneda_valida(valor: Any) -> str | None:
    """Moneda de SP-API que el esquema admite (MXN/USD); si no, None."""
    if not isinstance(valor, str):
        return None
    limpio = valor.strip()
    return limpio if limpio in MONEDAS_SPAPI else None


def _monto(valor: Any) -> Decimal | None:
    """Decimal de un monto del JSON (con `parse_float=Decimal` ya viene asi).

    Nunca un float en el camino: un `float` solo se convierte via `str`, que
    conserva lo que Amazon mando. Fuera de rango = None (regla 3).
    """
    if isinstance(valor, bool) or valor is None:
        return None
    if isinstance(valor, Decimal):
        monto = valor
    elif isinstance(valor, (int, float, str)):
        try:
            monto = Decimal(str(valor))
        except (InvalidOperation, ValueError):
            return None
    else:
        return None
    if not monto.is_finite() or abs(monto) >= _MAX_MONTO:
        return None
    return monto


def _instante(valor: Any) -> tuple[datetime.datetime | None, bool]:
    """(instante UTC, legible). Ausente/NULL = (None, True): ventana abierta."""
    if valor is None:
        return None, True
    if not isinstance(valor, str) or not valor.strip():
        return None, False
    texto = valor.strip()
    iso = texto[:-1] + "+00:00" if texto.endswith("Z") else texto
    try:
        momento = datetime.datetime.fromisoformat(iso)
    except ValueError:
        return None, False
    if momento.tzinfo is None:
        momento = momento.replace(tzinfo=datetime.UTC)
    return momento.astimezone(datetime.UTC), True


def _entrada_all(attributes: Any) -> tuple[dict | None, bool]:
    """Entrada `ALL` del mercado dentro de `purchasable_offer` (E/0.3).

    `attributes` ausente o de otra forma = no se pudo leer (`ilegible`): la
    fila se escribe igual y el SKU no sale del universo. Una entrada `ALL`
    valida sin `purchasable_offer` (7 SKUs `DISCOVERABLE` en la sonda del
    2026-12-04) si es `ninguno`: no hay descuento que leer.
    """
    if not isinstance(attributes, dict):
        return None, False
    oferta = attributes.get("purchasable_offer")
    if oferta is None:
        return None, True
    if not isinstance(oferta, list):
        return None, False
    for entrada in oferta:
        if isinstance(entrada, dict) and entrada.get("audience") == "ALL":
            return entrada, True
    return None, True


def _ventanas(
    entrada: dict, moneda: str | None
) -> tuple[list[tuple[datetime.datetime | None, dict]] | None, bool]:
    """Ventanas de `discounted_price` normalizadas y su fin (para el estado).

    Forma normalizada (jsonb): `[{start_at, end_at, value_with_tax, currency}]`.
    `value_with_tax` va como TEXTO: un numero JSON volveria a float y la regla
    4 prohibe floats en un monto.
    """
    crudo = entrada.get("discounted_price")
    if crudo is None:
        return None, True
    if not isinstance(crudo, list):
        return None, False
    ventanas: list[tuple[datetime.datetime | None, dict]] = []
    for bloque in crudo:
        if not isinstance(bloque, dict):
            return None, False
        horarios = bloque.get("schedule")
        if horarios is None:
            continue
        if not isinstance(horarios, list):
            return None, False
        for tramo in horarios:
            if not isinstance(tramo, dict):
                return None, False
            monto = _monto(tramo.get("value_with_tax"))
            if monto is None or monto <= 0:
                return None, False
            inicio, inicio_ok = _instante(tramo.get("start_at"))
            fin, fin_ok = _instante(tramo.get("end_at"))
            if not inicio_ok or not fin_ok:
                return None, False
            ventanas.append(
                (
                    fin,
                    {
                        "start_at": inicio.isoformat() if inicio is not None else None,
                        "end_at": fin.isoformat() if fin is not None else None,
                        "value_with_tax": str(monto),
                        "currency": moneda,
                    },
                )
            )
    return ventanas, True


def parsear_descuento(
    attributes: Any, *, ahora: datetime.datetime
) -> tuple[list[dict] | None, str]:
    """(ventanas normalizadas, `descuento_estado`) de la entrada ALL.

    `vigente_o_futuro` cubre la ventana vigente, la programada y la que no
    trae `end_at` (sin fin, no se puede probar que termino). Una ventana sin
    `start_at` sigue siendo legible: el fin es lo que decide el estado.
    """
    entrada, legible = _entrada_all(attributes)
    if not legible:
        return None, "ilegible"
    if entrada is None:
        return None, "ninguno"
    moneda = _moneda_valida(entrada.get("currency"))
    ventanas, ventanas_ok = _ventanas(entrada, moneda)
    if not ventanas_ok:
        return None, "ilegible"
    if not ventanas:
        return None, "ninguno"
    estado = "solo_vencidos"
    for fin, _ in ventanas:
        if fin is None or fin >= ahora:
            estado = "vigente_o_futuro"
            break
    return [ventana for _, ventana in ventanas], estado


def parsear_our_price(attributes: Any) -> tuple[Decimal | None, str | None]:
    """(precio de lista, moneda) de `our_price`; sin monto o sin moneda = None.

    Un monto sin moneda no entra (regla 4): se guarda NULL en las dos
    columnas, nunca un numero suelto.
    """
    entrada, legible = _entrada_all(attributes)
    if not legible or entrada is None:
        return None, None
    moneda = _moneda_valida(entrada.get("currency"))
    crudo = entrada.get("our_price")
    if not isinstance(crudo, list):
        return None, None
    for bloque in crudo:
        if not isinstance(bloque, dict):
            continue
        horarios = bloque.get("schedule")
        if not isinstance(horarios, list):
            continue
        for tramo in horarios:
            if not isinstance(tramo, dict):
                continue
            monto = _monto(tramo.get("value_with_tax"))
            if monto is None or monto <= 0:
                continue
            if moneda is None:
                return None, None
            return monto, moneda
    return None, None


def parsear_estado(
    sku: str,
    cuerpo: Any,
    *,
    marketplace_id: str,
    ahora: datetime.datetime | None = None,
) -> EstadoParseado:
    """Normaliza el item de Listings al estado del marketplace pedido (E/0.3).

    Sin summaries, o sin summary de ese marketplace = EstadoOmitido
    ("sin_summary"): la fila no se escribe. `ahora` decide vigencia de las
    ventanas de descuento y por defecto es el reloj; la ingesta le pasa su
    `observed_at` para que la fila sea determinista.
    """
    cont = cuerpo if isinstance(cuerpo, dict) else None
    if cont is None:
        raise IngestaListingsError("contrato inesperado: sin summaries")
    lote = cont.get("summaries")
    if lote is None:
        raise EstadoOmitido("sin_summary")
    if not isinstance(lote, list):
        raise IngestaListingsError("contrato inesperado: sin summaries")
    resumen = next(
        (s for s in lote if isinstance(s, dict) and s.get("marketplaceId") == marketplace_id),
        None,
    )
    if resumen is None:
        raise EstadoOmitido("sin_summary")
    momento = ahora or datetime.datetime.now(datetime.UTC)
    if momento.tzinfo is None:
        momento = momento.replace(tzinfo=datetime.UTC)
    attributes = cont.get("attributes")
    our_price, our_price_currency = parsear_our_price(attributes)
    descuentos, descuento_estado = parsear_descuento(attributes, ahora=momento)
    return EstadoParseado(
        seller_sku=sku,
        asin=_texto(resumen.get("asin")),
        status=_estado_texto(resumen.get("status")),
        product_type=_texto(resumen.get("productType")),
        last_updated_date=_parsear_tiempo(resumen.get("lastUpdatedDate")),
        our_price=our_price,
        our_price_currency=our_price_currency,
        descuentos=descuentos,
        descuento_estado=descuento_estado,
    )


def _universo(conn: psycopg.Connection, platform: str) -> list[str]:
    filas = conn.execute(_SQL_UNIVERSO, (platform,)).fetchall()
    return [r[0] for r in filas if isinstance(r[0], str) and r[0].strip()]


def _llamar(client: SpapiClient, cubo: CuboTasa, *, path: str, params: dict, sku: str) -> Any:
    return llamar_json_spapi(
        client,
        cubo,
        path=path,
        params=params,
        fuente="listings",
        clave=sku,
        error_cls=IngestaListingsError,
        # Regla 4: el unico pase que parsea montos con Decimal.
        parse_float=Decimal,
    )


def _vigilar_umbral(
    sku: str,
    fallos: int,
    racha: int,
    vistos: int,
    ultimo_status: int | None,
    *,
    total: int | None = None,
) -> None:
    vigilar_umbral(
        sku,
        fallos,
        racha,
        vistos,
        ultimo_status,
        fuente="listings",
        error_cls=IngestaListingsError,
        total=total,
    )


def _fila_insert(
    estado: EstadoParseado,
    *,
    platform: str,
    observed_at: datetime.datetime,
    run_id: int,
) -> tuple:
    return (
        estado.seller_sku,
        estado.asin,
        platform,
        estado.status,
        estado.product_type,
        estado.last_updated_date,
        API_VERSION,
        observed_at,
        run_id,
        estado.our_price,
        estado.our_price_currency,
        Json(estado.descuentos) if estado.descuentos is not None else None,
        estado.descuento_estado,
    )


_formato_skip_reason = formato_skip_reason


def _procesar_sku(
    conn: psycopg.Connection,
    client: SpapiClient,
    cubo: CuboTasa,
    *,
    sku: str,
    seller_id: str,
    marketplace_id: str,
    platform: str,
    momento: datetime.datetime,
    run_id: int,
    av: _Avance,
) -> None:
    """Un SKU: una llamada, parseo y su propia transaccion de INSERT."""
    try:
        ruta = construir_ruta_listings(seller_id, sku)
    except SpapiNoPermitida:
        av.skips["sku_invalido"] += 1
        return
    av.vistas += 1

    def _leer() -> EstadoParseado:
        av.llamadas += 1
        cuerpo = _llamar(
            client,
            cubo,
            path=ruta,
            params={
                "marketplaceIds": marketplace_id,
                "includedData": "summaries,attributes",
            },
            sku=sku,
        )
        return parsear_estado(
            sku,
            cuerpo,
            marketplace_id=marketplace_id,
            ahora=momento,
        )

    ok, estado = ejecutar_con_politica_f2(
        clave=sku,
        fuente="listings",
        error_cls=IngestaListingsError,
        omitido_cls=EstadoOmitido,
        av=av,
        obtener_y_parsear=_leer,
        vigilar=_vigilar_umbral,
    )
    if not ok:
        return
    with conn.transaction():
        cur = conn.execute(
            _SQL_INSERTAR,
            _fila_insert(estado, platform=platform, observed_at=momento, run_id=run_id),
        )
    if cur.rowcount == 1:
        av.escritas += 1
    else:
        av.skips["duplicada"] += 1
    av.racha = 0


_sellar = sellar_spapi


def ejecutar_ingesta(
    conn: psycopg.Connection,
    client: SpapiClient,
    *,
    platform: str,
    ahora: datetime.datetime | None = None,
    max_skus: int | None = None,
    seller_id: str | None = None,
) -> ResultadoIngesta:
    """Un pase diario por el universo y sello de su ingest_run.

    Nada se ejecuta antes del primer `with conn.transaction()`. Una
    llamada por SKU (~5/s); HTTP sin transaccion abierta, INSERT por SKU
    en la suya, sello en la suya.
    """
    if platform not in MERCADOS:
        raise IngestaListingsError(f"plataforma desconocida: {platform!r}")
    momento = ahora or datetime.datetime.now(datetime.UTC)
    if momento.tzinfo is None:
        momento = momento.replace(tzinfo=datetime.UTC)
    marketplace_id = MERCADOS[platform]
    propio = seller_id or VENDEDORES_PROPIOS.get(marketplace_id)
    if propio is None:
        raise IngestaListingsError(f"sin sellerId para {platform}")
    inicio = time.monotonic()

    run_id = abrir_run_spapi(conn, SOURCE, platform)

    av = _Avance()
    try:
        with conn.transaction():
            universo = _universo(conn, platform)
        if max_skus is not None:
            if max_skus < 1:
                raise IngestaListingsError("--max-skus debe ser >= 1")
            universo = universo[:max_skus]
        av.total = len(universo)
        # Reloj y espera salen del cliente (inyectables en tests).
        cubo = CuboTasa(
            sleep=client._sleep,
            clock=client._clock,
            capacidad=LISTINGS_BURST,
            tasa=LISTINGS_TASA_SEG,
        )
        for sku in universo:
            _procesar_sku(
                conn,
                client,
                cubo,
                sku=sku,
                seller_id=propio,
                marketplace_id=marketplace_id,
                platform=platform,
                momento=momento,
                run_id=run_id,
                av=av,
            )
        motivo = _formato_skip_reason(av.skips)
        with conn.transaction():
            _sellar(
                conn,
                run_id,
                ok=True,
                escritas=av.escritas,
                skips=av.skips,
                motivo=motivo,
                llamadas=av.llamadas,
            )
        # A.5: alertas en flanco, FUERA de la transaccion del sello
        # (fail-silent: jamas rompe la ingesta).
        evaluar_alertas(conn, SOURCE, platform, run_id)
    except BaseException as exc:
        sellar_fallo_spapi(
            conn,
            run_id,
            exc,
            source=SOURCE,
            platform=platform,
            escritas=av.escritas,
            skips=av.skips,
            llamadas=av.llamadas,
        )
        raise
    segundos = time.monotonic() - inicio
    return ResultadoIngesta(
        run_id=run_id,
        ok=True,
        escritas=av.escritas,
        omitidas=sum(v for v in av.skips.values() if v > 0),
        skip_reason=_formato_skip_reason(Counter({k: v for k, v in av.skips.items() if v > 0})),
        asins_vistos=av.vistas,
        llamadas=av.llamadas,
        segundos=segundos,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.cli ingest spapi_listings",
        description=(
            "Pase diario de Listings Items 2021-08-01 a "
            "spapi_listing_estado_observation (runbook: docs/DEPLOY.md). "
            "Solo lectura contra Amazon."
        ),
    )
    parser.add_argument(
        "--platform",
        required=True,
        choices=sorted(MERCADOS),
        help="mercado a ingerir (MX o US)",
    )
    parser.add_argument(
        "--max-skus", type=int, default=None, help="tope de SKUs (por defecto: todos)"
    )
    parser.add_argument(
        "--seller-id",
        default=None,
        help="seller propio del marketplace (por defecto: el verificado en A.3)",
    )
    args = parser.parse_args(argv)
    codigo, resultado = ejecutar_cli_spapi(
        source=SOURCE,
        cliente_factory=SpapiClient,
        correr=lambda conn, client: ejecutar_ingesta(
            conn,
            client,
            platform=args.platform,
            max_skus=args.max_skus,
            seller_id=args.seller_id,
        ),
    )
    if codigo != 0 or resultado is None:
        return codigo
    print(
        f"spapi_listings {args.platform}: run={resultado.run_id} "
        f"escritas={resultado.escritas} omitidas={resultado.omitidas} "
        f"skus={resultado.asins_vistos} llamadas={resultado.llamadas} "
        f"segundos={resultado.segundos:.1f}"
    )
    return 0
