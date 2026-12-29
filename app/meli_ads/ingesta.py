"""Ingesta diaria y backfill de Mercado Libre Product Ads (MELI ADS 01, M2).

Contrato (diseno aprobado, matriz de fallos fila 1):

- Ventana movil de `dias` dias CERRADOS en `America/Mexico_City` (`D-dias..D-1`;
  el dia local en curso jamas se escribe) por campana y por publicacion.
- Corrida normal (`source = 'meli_ads_detalle'`): metricas diarias + foto
  actual de configuracion/estado de cada entidad + agregado 30d del API por
  publicacion (`cost_30d_api`, `total_amount_30d_api`).
- `--backfill-dias N` (`source = 'meli_ads_backfill'`): solo metricas diarias
  historicas; NO escribe foto ni mueve `v_meli_ads_*_estado_actual` (cuyas
  vistas filtran por `source = 'meli_ads_detalle'`).
- `HTTP 200` con `0` campanas o `0` anuncios: rollback y `ok = false` (una
  foto vacia jamas cierra propuestas abiertas como ausentes).
- Conciliacion `SUM(anuncio) == SUM(campana)` por dia y metrica de dinero,
  tolerancia `$0.02`; un descuadre, o una fila sin `cost` o `total_amount`,
  revierte la corrida completa.
- Cada campana de las metricas queda en `ad_entity`, sin depender de la
  ingesta de contabilidad; un nombre ausente no borra el publicado y el
  backfill no renombra.
- Append-only con huella: se inserta una fila nueva solo cuando el SHA-256 de
  los campos metricos difiere de la fila vigente en `v_meli_ads_*_latest`; un
  dia estable no crece y un ciclo `A -> B -> A` si se inserta.
- Cero escrituras en `ads_metric_observation` ni `apply_queue`: el subsistema
  es propio y el alcance es solo lectura / propuestas.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import logging
import os
import sys
import time
import unicodedata
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

import psycopg

from app.db import connect
from app.dia_cerrado import dia_local
from app.ingest_run import abrir_run, formato_skip_reason, sellar_fallo_seguro, sellar_run
from app.meli_ads.fuente import (
    MAX_PAGINAS,
    FuenteMeliAds,
    FuenteMeliAdsError,
    permalink_valido,
)
from app.redaction import install_scrub_filter, scrub

logger = logging.getLogger(__name__)
install_scrub_filter(logger)

SOURCE_DETALLE = "meli_ads_detalle"
# Plazo de reloj de una corrida: peticiones, timeouts y esperas.
PLAZO_CORRIDA_S = 600
SOURCE_BACKFILL = "meli_ads_backfill"
DIAS_AGREGADO_API = 30
TOLERANCIA_CONCILIACION = Decimal("0.02")
MONEDA = "MXN"

_CAMPOS_DINERO = ("cost", "direct_amount", "indirect_amount", "total_amount", "sov")
# Nombre de la metrica en Product Ads v2 -> nombre interno (= columna SQL).
# `direct_units`/`indirect_units` NO existen en la API (400); las reales son
# `direct_units_quantity`/`indirect_units_quantity` (sonda GET 2026-11-27).
_CAMPOS_ENTEROS_API = (
    ("clicks", "clicks"),
    ("prints", "prints"),
    ("units_quantity", "units_quantity"),
    ("organic_units_quantity", "organic_units_quantity"),
    ("direct_units_quantity", "direct_units"),
    ("indirect_units_quantity", "indirect_units"),
)
_CAMPOS_ENTEROS = tuple(interno for _, interno in _CAMPOS_ENTEROS_API)

_SQL_CAMPANA = """
INSERT INTO meli_ads_campana_obs
    (campaign_id, metric_date, observed_at, nombre, cost, direct_amount,
     indirect_amount, total_amount, clicks, prints, units_quantity,
     organic_units_quantity, sov, moneda, ingest_run_id, huella_fila)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
"""

_SQL_ANUNCIO = """
INSERT INTO meli_ads_anuncio_obs
    (item_id, metric_date, observed_at, campaign_id, titulo, permalink, cost,
     direct_amount, indirect_amount, total_amount, clicks, prints, direct_units,
     indirect_units, units_quantity, moneda, ingest_run_id, huella_fila)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
"""

_SQL_ESTADO_CAMPANA = """
INSERT INTO meli_ads_campana_estado_obs
    (campaign_id, observed_at, nombre, status, strategy, budget, acos_target,
     moneda, ingest_run_id)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
"""

_SQL_ESTADO_ANUNCIO = """
INSERT INTO meli_ads_anuncio_estado_obs
    (item_id, observed_at, campaign_id, titulo, permalink, ad_status, status_raw,
     recommended, total_amount_30d_api, cost_30d_api, moneda, ingest_run_id)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
"""

_SQL_ALTA_CAMPANA = """
INSERT INTO ad_entity (platform, kind, external_id, name)
VALUES ('meli', 'campaign', %s, %s)
ON CONFLICT (platform, kind, external_id) DO NOTHING
"""

_SQL_ALTA_O_RENOMBRE_CAMPANA = """
INSERT INTO ad_entity (platform, kind, external_id, name)
VALUES ('meli', 'campaign', %s, %s)
ON CONFLICT (platform, kind, external_id) DO UPDATE SET name = EXCLUDED.name
 WHERE EXCLUDED.name IS NOT NULL AND ad_entity.name IS DISTINCT FROM EXCLUDED.name
"""

_SQL_ULTIMAS_CAMPANAS = (
    "SELECT campaign_id, metric_date, huella_fila FROM v_meli_ads_campana_latest"
)
_SQL_ULTIMAS_ANUNCIOS = "SELECT item_id, metric_date, huella_fila FROM v_meli_ads_anuncio_latest"


def _texto_persistible(texto: str | None) -> str | None:
    """Escapa NUL y controles (C0 y C1): PostgreSQL rechaza NUL en TEXT."""
    if texto is None:
        return None
    return "".join(
        f"\\x{ord(caracter):02x}" if unicodedata.category(caracter) == "Cc" else caracter
        for caracter in texto
    )


def _decimal(valor: object, campo: str) -> Decimal | None:
    """Monto del API: None cuando falta; basura, booleano o negativo aborta."""
    if valor is None:
        return None
    if isinstance(valor, bool):
        raise FuenteMeliAdsError(f"{campo}: booleano no es un monto ({valor!r})")
    try:
        numero = valor if isinstance(valor, Decimal) else Decimal(str(valor).strip())
    except (InvalidOperation, ValueError):
        raise FuenteMeliAdsError(f"{campo}: monto no numerico ({valor!r})") from None
    if not numero.is_finite() or numero < 0:
        raise FuenteMeliAdsError(f"{campo}: monto invalido ({valor!r})")
    return numero


def _entero(valor: object, campo: str) -> int | None:
    """Conteo del API: None cuando falta; no integral o negativo aborta."""
    if valor is None:
        return None
    if isinstance(valor, bool):
        raise FuenteMeliAdsError(f"{campo}: booleano no es un conteo ({valor!r})")
    if isinstance(valor, int):
        numero = valor
    elif isinstance(valor, Decimal) and valor == valor.to_integral_value():
        numero = int(valor)
    elif isinstance(valor, str) and valor.strip().isdigit():
        numero = int(valor.strip())
    else:
        raise FuenteMeliAdsError(f"{campo}: conteo no entero ({valor!r})")
    if numero < 0:
        raise FuenteMeliAdsError(f"{campo}: conteo negativo ({valor!r})")
    return numero


def _texto(valor: object) -> str | None:
    """Texto del API: solo string no vacio; cualquier otra cosa es None."""
    if not isinstance(valor, str):
        return None
    limpio = valor.strip()
    return limpio or None


def _identidad(valor: object, campo: str) -> str:
    """Identidad de MeLi (campaign_id / item_id): texto no vacio, sin bool."""
    if isinstance(valor, bool) or valor is None:
        raise FuenteMeliAdsError(f"{campo}: identidad invalida ({valor!r})")
    texto = str(valor).strip()
    if not texto:
        raise FuenteMeliAdsError(f"{campo}: identidad vacia")
    return texto


def _vista(item: dict) -> dict:
    """Las metricas viven en `metrics`; si no, en la raiz del objeto."""
    metricas = item.get("metrics")
    if metricas is None:
        return item
    if not isinstance(metricas, dict):
        raise FuenteMeliAdsError("metrics no es un objeto")
    return {**item, **metricas}


def _metricas(item: dict, contexto: str) -> dict:
    vista = _vista(item)
    salida: dict[str, object] = {}
    for campo in _CAMPOS_DINERO:
        salida[campo] = _decimal(vista.get(campo), f"{contexto}.{campo}")
    for nombre_api, interno in _CAMPOS_ENTEROS_API:
        salida[interno] = _entero(vista.get(nombre_api), f"{contexto}.{nombre_api}")
    return salida


def _texto_decimal(valor: Decimal | None) -> str | None:
    return None if valor is None else format(valor, "f")


def _huella(partes: list) -> str:
    """SHA-256 inequivoco de los campos metricos de una fila."""
    datos = json.dumps(partes, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(datos.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class FilaCampana:
    campaign_id: str
    metric_date: dt.date
    nombre: str | None
    metricas: dict
    huella: str

    def parametros(self, observed_at: dt.datetime, run_id: int) -> tuple:
        m = self.metricas
        return (
            self.campaign_id,
            self.metric_date,
            observed_at,
            self.nombre,
            m["cost"],
            m["direct_amount"],
            m["indirect_amount"],
            m["total_amount"],
            m["clicks"],
            m["prints"],
            m["units_quantity"],
            m["organic_units_quantity"],
            m["sov"],
            MONEDA,
            run_id,
            self.huella,
        )


@dataclass(frozen=True)
class FilaAnuncio:
    item_id: str
    metric_date: dt.date
    campaign_id: str | None
    titulo: str | None
    permalink: str | None
    metricas: dict
    huella: str

    def parametros(self, observed_at: dt.datetime, run_id: int) -> tuple:
        m = self.metricas
        return (
            self.item_id,
            self.metric_date,
            observed_at,
            self.campaign_id,
            self.titulo,
            self.permalink,
            m["cost"],
            m["direct_amount"],
            m["indirect_amount"],
            m["total_amount"],
            m["clicks"],
            m["prints"],
            m["direct_units"],
            m["indirect_units"],
            m["units_quantity"],
            MONEDA,
            run_id,
            self.huella,
        )


def _fila_campana(item: dict, dia: dt.date) -> FilaCampana:
    campaign_id = _identidad(item.get("id"), "campaign.id")
    metricas = _metricas(item, f"campana {campaign_id}")
    huella = _huella(
        [
            campaign_id,
            dia.isoformat(),
            MONEDA,
            *(_texto_decimal(metricas[c]) for c in _CAMPOS_DINERO),
            *(metricas[c] for c in _CAMPOS_ENTEROS),
        ]
    )
    return FilaCampana(
        campaign_id=campaign_id,
        metric_date=dia,
        nombre=_texto(item.get("name")),
        metricas=metricas,
        huella=huella,
    )


def _fila_anuncio(item: dict, dia: dt.date) -> FilaAnuncio:
    item_id = _identidad(item.get("item_id") or item.get("id"), "ad.item_id")
    campana = item.get("campaign_id")
    campaign_id = _identidad(campana, "ad.campaign_id") if campana not in (None, "") else None
    metricas = _metricas(item, f"anuncio {item_id}")
    huella = _huella(
        [
            item_id,
            dia.isoformat(),
            campaign_id,
            MONEDA,
            *(_texto_decimal(metricas[c]) for c in _CAMPOS_DINERO),
            *(metricas[c] for c in _CAMPOS_ENTEROS),
        ]
    )
    return FilaAnuncio(
        item_id=item_id,
        metric_date=dia,
        campaign_id=campaign_id,
        titulo=_texto(item.get("title")),
        permalink=permalink_valido(item.get("permalink")),
        metricas=metricas,
        huella=huella,
    )


class DescuadreError(FuenteMeliAdsError):
    """El dinero de un dia no es confiable: falta en una fila o no cuadra."""


def _concilia(dia: dt.date, campanas: list[FilaCampana], anuncios: list[FilaAnuncio]) -> None:
    """SUM(anuncio) == SUM(campana) por metrica de dinero (tolerancia $0.02).

    Un importe ausente no es cero: guardado como nulo taparia el gasto ya
    conocido del dia. Ese dia, o uno con totales distintos, no se escribe; si es
    el de corte, la corrida se revierte completa.
    """
    for campo in ("cost", "total_amount"):
        sin_dato = [f"campana {f.campaign_id}" for f in campanas if f.metricas[campo] is None]
        sin_dato += [f"anuncio {f.item_id}" for f in anuncios if f.metricas[campo] is None]
        if sin_dato:
            raise DescuadreError(f"fila sin {campo} de {dia.isoformat()}: {sin_dato[0]}")
        suma_campanas = sum((f.metricas[campo] for f in campanas), Decimal(0))
        suma_anuncios = sum((f.metricas[campo] for f in anuncios), Decimal(0))
        if abs(suma_anuncios - suma_campanas) > TOLERANCIA_CONCILIACION:
            raise DescuadreError(
                f"no concilia el {campo} de {dia.isoformat()}:"
                f" anuncios {suma_anuncios} vs campanas {suma_campanas}"
            )


def _agregado_30d(fuente: FuenteMeliAds, fin: dt.date) -> dict[str, tuple]:
    """Totales 30d del API por publicacion: confirman ceros y delatan rezago."""
    desde = fin - dt.timedelta(days=DIAS_AGREGADO_API - 1)
    anuncios = fuente.anuncios(desde, fin)
    if not anuncios:
        raise FuenteMeliAdsError("respuesta vacia: 0 anuncios (agregado 30d)")
    agregado: dict[str, tuple] = {}
    for item in anuncios:
        item_id = _identidad(item.get("item_id") or item.get("id"), "agregado30.item_id")
        metricas = _metricas(item, f"agregado30 {item_id}")
        agregado[item_id] = (metricas["cost"], metricas["total_amount"])
    return agregado


def _ultimas(conn: psycopg.Connection, sql: str) -> dict[tuple[str, dt.date], str]:
    return {(fila[0], fila[1]): fila[2] for fila in conn.execute(sql)}


def _estado_campanas(foto: list[dict], observed_at: dt.datetime, run_id: int) -> list[tuple]:
    filas: list[tuple] = []
    for item in foto:
        campaign_id = _identidad(item.get("id"), "estado.campaign.id")
        vista = _vista(item)
        filas.append(
            (
                campaign_id,
                observed_at,
                _texto(item.get("name")),
                _texto(item.get("status")),
                _texto(item.get("strategy")),
                _decimal(vista.get("budget"), f"estado {campaign_id}.budget"),
                _decimal(vista.get("acos_target"), f"estado {campaign_id}.acos_target"),
                MONEDA,
                run_id,
            )
        )
    return filas


def _estado_anuncios(
    foto: list[dict], agregado: dict[str, tuple], observed_at: dt.datetime, run_id: int
) -> list[tuple]:
    filas: list[tuple] = []
    for item in foto:
        item_id = _identidad(item.get("item_id") or item.get("id"), "estado.ad.item_id")
        campana = item.get("campaign_id")
        campaign_id = (
            _identidad(campana, "estado.ad.campaign_id") if campana not in (None, "") else None
        )
        cost_30d, total_30d = agregado.get(item_id, (None, None))
        filas.append(
            (
                item_id,
                observed_at,
                campaign_id,
                _texto(item.get("title")),
                permalink_valido(item.get("permalink")),
                _texto(item.get("ad_status")) or _texto(item.get("status")),
                _texto(item.get("status_raw")),
                item.get("recommended") if isinstance(item.get("recommended"), bool) else None,
                total_30d,
                cost_30d,
                MONEDA,
                run_id,
            )
        )
    return filas


def ingestar_meli_ads(
    conn: psycopg.Connection,
    cliente: object,
    *,
    ahora: dt.datetime,
    dias: int = 7,
    backfill_dias: int | None = None,
    dormir: Callable[[float], None] = time.sleep,
    max_paginas: int = MAX_PAGINAS,
) -> dict:
    """Ingesta atomica de metricas diarias (+ foto y 30d en la corrida normal).

    Un dia anterior al corte que no concilia no se escribe: conserva lo ya
    guardado y queda en `skip_reason`. Cualquier otro fallo (descuadre del corte,
    respuesta vacia, 401/403, paginacion truncada) deja cero filas y sella la
    `ingest_run` como `ok = false` con su motivo escapado.
    """
    if ahora.tzinfo is None or ahora.utcoffset() is None:
        raise ValueError("ahora debe ser tz-aware (UTC)")
    backfill = backfill_dias is not None
    ventana = int(backfill_dias) if backfill else int(dias)
    if ventana < 1:
        raise ValueError("la ventana debe ser de al menos 1 dia")
    source = SOURCE_BACKFILL if backfill else SOURCE_DETALLE
    fuente = FuenteMeliAds(cliente, dormir=dormir, max_paginas=max_paginas)
    fin = dia_local("meli", ahora) - dt.timedelta(days=1)
    inicio = fin - dt.timedelta(days=ventana - 1)

    with conn.transaction():
        run_id = abrir_run(conn, source)

    filas_campana: list[FilaCampana] = []
    filas_anuncio: list[FilaAnuncio] = []
    foto_campanas: list[dict] = []
    foto_anuncios: list[dict] = []
    sin_conciliar: dict[dt.date, str] = {}
    escritas = saltadas = estado_escritas = 0
    try:
        for indice in range(ventana):
            dia = inicio + dt.timedelta(days=indice)
            campanas = fuente.campanas(dia, dia)
            anuncios = fuente.anuncios(dia, dia)
            if not campanas:
                raise FuenteMeliAdsError("respuesta vacia: 0 campanas")
            if not anuncios:
                raise FuenteMeliAdsError("respuesta vacia: 0 anuncios")
            del_dia_campana = [_fila_campana(item, dia) for item in campanas]
            del_dia_anuncio = [_fila_anuncio(item, dia) for item in anuncios]
            try:
                _concilia(dia, del_dia_campana, del_dia_anuncio)
            except DescuadreError as exc:
                if dia == fin:
                    raise
                sin_conciliar[dia] = str(exc)
                continue
            filas_campana.extend(del_dia_campana)
            filas_anuncio.extend(del_dia_anuncio)
            if dia == fin:
                foto_campanas = campanas
                foto_anuncios = anuncios

        agregado = _agregado_30d(fuente, fin) if not backfill else {}

        with conn.transaction():
            ultimas_campanas = _ultimas(conn, _SQL_ULTIMAS_CAMPANAS)
            ultimas_anuncios = _ultimas(conn, _SQL_ULTIMAS_ANUNCIOS)
            for fila in filas_campana:
                if ultimas_campanas.get((fila.campaign_id, fila.metric_date)) == fila.huella:
                    saltadas += 1
                    continue
                conn.execute(_SQL_CAMPANA, fila.parametros(ahora, run_id))
                escritas += 1
            for fila in filas_anuncio:
                if ultimas_anuncios.get((fila.item_id, fila.metric_date)) == fila.huella:
                    saltadas += 1
                    continue
                conn.execute(_SQL_ANUNCIO, fila.parametros(ahora, run_id))
                escritas += 1
            nombres = {fila.campaign_id: fila.nombre for fila in filas_campana}
            alta = _SQL_ALTA_CAMPANA if backfill else _SQL_ALTA_O_RENOMBRE_CAMPANA
            for campaign_id in sorted(nombres):
                conn.execute(alta, (campaign_id, nombres[campaign_id]))
            if not backfill:
                for parametros in _estado_campanas(foto_campanas, ahora, run_id):
                    conn.execute(_SQL_ESTADO_CAMPANA, parametros)
                    estado_escritas += 1
                for parametros in _estado_anuncios(foto_anuncios, agregado, ahora, run_id):
                    conn.execute(_SQL_ESTADO_ANUNCIO, parametros)
                    estado_escritas += 1
            sellar_run(
                conn,
                run_id,
                ok=True,
                rows_written=escritas + estado_escritas,
                rows_skipped=saltadas,
                skip_reason=formato_skip_reason(
                    Counter(
                        {
                            "huella igual a la vigente (sin cambio)": saltadas,
                            **dict.fromkeys(sin_conciliar.values(), 1),
                        }
                    )
                ),
            )
    except BaseException as exc:
        sellar_fallo_seguro(
            conn,
            run_id,
            exc,
            rows_written=0,
            rows_skipped=0,
            motivo=_texto_persistible(scrub(str(exc)) or type(exc).__name__),
        )
        raise

    return {
        "source": source,
        "run_id": run_id,
        "fecha_corte": fin,
        "desde": inicio,
        "ok": True,
        "metricas_campana": len(filas_campana),
        "metricas_anuncio": len(filas_anuncio),
        "rows_written": escritas + estado_escritas,
        "rows_skipped": saltadas,
        "estado_escritas": estado_escritas,
        "dias_sin_conciliar": list(sin_conciliar),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.cli ingest meli-ads-detalle",
        description=(
            "Ingesta de Product Ads de Mercado Libre: ventana movil de dias"
            " cerrados + foto actual + agregado 30d del API (solo GET)."
        ),
        allow_abbrev=False,
    )
    parser.add_argument(
        "--dias", type=int, default=7, help="dias cerrados de la ventana movil (default 7)"
    )
    parser.add_argument(
        "--backfill-dias",
        type=int,
        default=None,
        help="relleno historico con source='meli_ads_backfill' (no mueve la foto de estado)",
    )
    args = parser.parse_args(argv)

    dsn = os.environ.get("ORBIT_DSN_INGEST")
    if not dsn:
        print(
            "ORBIT_DSN_INGEST no esta definido: no se puede ingerir MeLi Ads (fail-closed)",
            file=sys.stderr,
        )
        return 2
    if args.dias < 1 or (args.backfill_dias is not None and args.backfill_dias < 1):
        print("--dias y --backfill-dias deben ser enteros >= 1", file=sys.stderr)
        return 2

    cliente = None
    try:
        from app.meli.client import ClienteMeli, MeliCredentials

        # max_intentos=1: el backoff con Retry-After lo maneja FuenteMeliAds.
        cliente = ClienteMeli(
            MeliCredentials.from_secrets_dir(), max_intentos=1, plazo_s=PLAZO_CORRIDA_S
        )
        conn = connect(dsn)
        try:
            resumen = ingestar_meli_ads(
                conn,
                cliente,
                ahora=dt.datetime.now(dt.UTC),
                dias=args.dias,
                backfill_dias=args.backfill_dias,
            )
        finally:
            conn.close()
    except Exception as exc:
        print(
            "ingesta de MeLi Ads fallo (la ingest_run quedo sellada ok=false"
            f" cuando fue posible): {scrub(str(exc))}",
            file=sys.stderr,
        )
        return 1
    finally:
        if cliente is not None:
            cliente.close()

    print(f"== Ingesta de MeLi Ads ({resumen['source']}) ==")
    print(
        f"run_id={resumen['run_id']} ok=True fecha_corte={resumen['fecha_corte']}"
        f" desde={resumen['desde']}"
    )
    print(
        f"metricas: campana={resumen['metricas_campana']} anuncio={resumen['metricas_anuncio']}"
        f" escritas={resumen['rows_written']} saltadas={resumen['rows_skipped']}"
        f" foto={resumen['estado_escritas']}"
    )
    if resumen["dias_sin_conciliar"]:
        dias = ", ".join(dia.isoformat() for dia in resumen["dias_sin_conciliar"])
        print(f"sin conciliar (se conserva lo guardado): {dias}")
    return 0
