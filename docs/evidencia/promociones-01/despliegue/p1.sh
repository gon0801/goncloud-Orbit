#!/usr/bin/env bash
# PROMOCIONES 01 P1: comprobacion de despliegue. SOLO LECTURA contra produccion.
#
# Lo corre el despliegue de la ola 1 despues de aplicar la 0108 y de disparar
# las ingestas de solo lectura. NO corre extraer.sh ni listings_descuentos.sh:
# esos scripts sobrescriben salidas versionadas del repo.
#
# Pasa si:
#   1) MeLi: en las filas de la ultima corrida `meli_catalogo` ok,
#      `precio_original_estado` no es nulo y no hay ningun `ilegible`.
#   2) Amazon: en las filas de la ultima corrida `spapi_listings` ok por
#      plataforma, `descuento_estado` no es nulo, no hay ningun `ilegible`, y
#      `our_price` / `descuento_estado` / ventanas cuadran SKU por SKU con una
#      relectura de Listings hecha por este mismo script, en memoria y sin
#      escribir archivos. `our_price` queda lleno en todo SKU cuyo estado trae
#      precio (BUYABLE / DISCOVERABLE, medido el 2026-12-04: una entrada `ALL`
#      sin `our_price` deja el monto nulo; el SKU existe igual).
#   3) Rendimiento: duracion de la corrida de `spapi_listings` por plataforma
#      contra la mediana de las 7 corridas ok anteriores. Falla si sube mas
#      de 20 %.
#
# Uso: docs/evidencia/promociones-01/despliegue/p1.sh
# Variables: P1_HOST (goncloud), P1_APP (orbit-app-1), P1_DB (orbit-db-1).
set -uo pipefail

HOST=${P1_HOST:-goncloud}
APP=${P1_APP:-orbit-app-1}
DB=${P1_DB:-orbit-db-1}
FALLOS=0

falla() { echo "FALLA: $*" >&2; FALLOS=$((FALLOS + 1)); }
ok() { echo "ok: $*"; }
nota() { echo "    $*"; }

q() {
    ssh "$HOST" "docker exec -i $DB psql -U orbit_read -d orbit -X -A -t -F '|' -v ON_ERROR_STOP=1"
}

echo "== PROMOCIONES 01 P1: comprobacion de despliegue (solo lectura) =="

# ---------------------------------------------------------------------------
# 0. La 0108 esta aplicada (sin columnas no hay nada que comprobar)
# ---------------------------------------------------------------------------
aplicada=$(q <<'SQL' | tr -d '[:space:]'
SELECT (SELECT count(*) FROM information_schema.columns
         WHERE table_schema = 'public'
           AND table_name = 'meli_publicacion_observation'
           AND column_name = 'precio_original_estado') = 1
   AND (SELECT count(*) FROM information_schema.columns
         WHERE table_schema = 'public'
           AND table_name = 'spapi_listing_estado_observation'
           AND column_name = 'descuento_estado') = 1;
SQL
)
if [ "$aplicada" != "t" ]; then
    falla "la migracion 0108 no esta aplicada (faltan las columnas nuevas)"
    echo "RESULTADO: FALLA (${FALLOS} hallazgo/s)"
    exit 1
fi
ok "0108 aplicada"

# ---------------------------------------------------------------------------
# 1. Mercado Libre: precio_original en la ultima corrida ok del catalogo
# ---------------------------------------------------------------------------
echo "-- MeLi: ultima corrida ok de meli_catalogo"
meli=$(q <<'SQL'
WITH ultima AS (
    SELECT id FROM ingest_run
     WHERE source = 'meli_catalogo' AND ok
     ORDER BY started_at DESC, id DESC
     LIMIT 1
)
SELECT (SELECT count(*) FROM meli_publicacion_observation WHERE ingest_run_id = ultima.id),
       (SELECT count(*) FROM meli_publicacion_observation
         WHERE ingest_run_id = ultima.id AND precio_original_estado IS NULL),
       (SELECT count(*) FROM meli_publicacion_observation
         WHERE ingest_run_id = ultima.id AND precio_original_estado = 'ilegible'),
       (SELECT count(*) FROM meli_publicacion_observation
         WHERE ingest_run_id = ultima.id AND precio_original_estado = 'con_original')
  FROM ultima;
SQL
)
IFS='|' read -r meli_filas meli_sin_estado meli_ilegibles meli_con_original <<<"$meli"
echo "    corrida: filas=${meli_filas:-0} sin_estado=${meli_sin_estado:-?} ilegibles=${meli_ilegibles:-?} con_original=${meli_con_original:-?}"
if [ -z "${meli_filas:-}" ]; then
    falla "MeLi: no hay corrida ok de meli_catalogo (o la consulta no devolvio fila)"
else
    meli_ok=1
    if [ "$meli_filas" -eq 0 ]; then
        falla "MeLi: la ultima corrida ok no escribio observaciones"
        meli_ok=0
    fi
    if [ "$meli_sin_estado" -ne 0 ]; then
        falla "MeLi: ${meli_sin_estado} filas sin precio_original_estado (debe ser 0)"
        meli_ok=0
    fi
    if [ "$meli_ilegibles" -ne 0 ]; then
        falla "MeLi: ${meli_ilegibles} filas ilegibles (debe ser 0)"
        meli_ok=0
    fi
    if [ "$meli_ok" -eq 1 ]; then
        ok "MeLi: precio_original_estado completo y sin ilegibles (${meli_filas} filas, ${meli_con_original} con original)"
    fi
fi

# ---------------------------------------------------------------------------
# 2. Amazon: our_price y ventanas contra una relectura de Listings en memoria
# ---------------------------------------------------------------------------
echo "-- Amazon: relectura de Listings y comparacion SKU por SKU"
salida_amazon=$(ssh "$HOST" "docker exec -i $APP python -" 2>&1 <<'PY'
import collections
import datetime
import os
import sys
import time
from decimal import Decimal
from urllib.parse import quote, urlsplit, urlunsplit

import psycopg

from app.spapi.client import MERCADOS, SP_API_BASE, VENDEDORES_PROPIOS, SpapiClient

MONEDAS = ("MXN", "USD")
TOKENS_COMPRABLES = ("BUYABLE", "DISCOVERABLE")
fallos = 0


def dsn_red(dsn):
    """La DSN del contenedor apunta a 127.0.0.1 (tunel del host); dentro de la
    red de docker la base es `orbit-db-1`. Solo se cambia el host."""
    partes = urlsplit(dsn)
    netloc = partes.netloc.replace("127.0.0.1", "orbit-db-1").replace("localhost", "orbit-db-1")
    return urlunsplit((partes.scheme, netloc, partes.path, partes.query, partes.fragment))


def instante(valor):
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


def monto(valor):
    if isinstance(valor, bool) or valor is None:
        return None
    try:
        numero = Decimal(str(valor))
    except Exception:
        return None
    return numero if numero.is_finite() else None


def leer_esperado(cuerpo, marketplace_id, ahora):
    """(status, our_price, moneda, ventanas, descuento_estado) segun Amazon."""
    summaries = [
        s for s in (cuerpo.get("summaries") or []) if isinstance(s, dict)
        and s.get("marketplaceId") == marketplace_id
    ]
    status = None
    if summaries:
        bruto = summaries[0].get("status")
        if isinstance(bruto, list):
            status = ",".join(sorted(v.strip() for v in bruto if isinstance(v, str) and v.strip()))
        elif isinstance(bruto, str):
            status = bruto

    attributes = cuerpo.get("attributes")
    entrada = None
    if isinstance(attributes, dict):
        oferta = attributes.get("purchasable_offer")
        if isinstance(oferta, list):
            entrada = next(
                (o for o in oferta if isinstance(o, dict) and o.get("audience") == "ALL"), None
            )
    precio = None
    moneda = None
    ventanas = None
    estado = "ninguno"
    if entrada is not None:
        cruda_moneda = entrada.get("currency")
        if isinstance(cruda_moneda, str) and cruda_moneda.strip() in MONEDAS:
            moneda = cruda_moneda.strip()
        precios = entrada.get("our_price")
        if isinstance(precios, list):
            for bloque in precios:
                if not isinstance(bloque, dict):
                    continue
                for tramo in bloque.get("schedule") or []:
                    if not isinstance(tramo, dict):
                        continue
                    valor = monto(tramo.get("value_with_tax"))
                    if valor is not None and valor > 0:
                        if moneda is not None:
                            precio = valor
                        break
                if precio is not None:
                    break

        descuento = entrada.get("discounted_price")
        if descuento is not None:
            ilegible = not isinstance(descuento, list)
            lista = []
            if not ilegible:
                for bloque in descuento:
                    if not isinstance(bloque, dict):
                        ilegible = True
                        break
                    horarios = bloque.get("schedule")
                    if horarios is None:
                        continue
                    if not isinstance(horarios, list):
                        ilegible = True
                        break
                    for tramo in horarios:
                        if not isinstance(tramo, dict):
                            ilegible = True
                            break
                        valor = monto(tramo.get("value_with_tax"))
                        if valor is None or valor <= 0:
                            ilegible = True
                            break
                        inicio, ok_inicio = instante(tramo.get("start_at"))
                        fin, ok_fin = instante(tramo.get("end_at"))
                        if not ok_inicio or not ok_fin:
                            ilegible = True
                            break
                        lista.append(
                            (
                                fin,
                                {
                                    "start_at": inicio.isoformat() if inicio else None,
                                    "end_at": fin.isoformat() if fin else None,
                                    "value_with_tax": str(valor),
                                    "currency": moneda,
                                },
                            )
                        )
                    if ilegible:
                        break
            if ilegible:
                estado = "ilegible"
            elif lista:
                estado = "solo_vencidos"
                if any(fin is None or fin >= ahora for fin, _ in lista):
                    estado = "vigente_o_futuro"
                ventanas = [ventana for _, ventana in lista]
    if not isinstance(attributes, dict):
        # Sin `attributes` no se puede leer el descuento: ilegible, igual que
        # la ingesta. En produccion el bloque siempre viene.
        estado = "ilegible"
        ventanas = None
    return status, precio, moneda, ventanas, estado


dsn = dsn_red(os.environ["ORBIT_DSN_READ"])
cliente = SpapiClient()
cabeceras = {"x-amz-access-token": cliente._acceso()}
http = cliente._cliente_http()

with psycopg.connect(dsn, connect_timeout=15) as conn:
    for plataforma in ("amazon_mx", "amazon_us"):
        marketplace_id = MERCADOS[plataforma]
        corrida = conn.execute(
            "SELECT id FROM ingest_run"
            " WHERE source = 'spapi_listings' AND platform = %s AND ok"
            " ORDER BY started_at DESC, id DESC LIMIT 1",
            (plataforma,),
        ).fetchone()
        if corrida is None:
            print(f"FALLA: {plataforma}: no hay corrida ok de spapi_listings")
            fallos += 1
            continue
        run_id = corrida[0]
        filas = {
            fila[0]: fila[1:]
            for fila in conn.execute(
                "SELECT seller_sku, status, our_price, our_price_currency, descuentos,"
                " descuento_estado"
                " FROM spapi_listing_estado_observation WHERE ingest_run_id = %s",
                (run_id,),
            ).fetchall()
        }
        if not filas:
            print(f"FALLA: {plataforma}: la corrida {run_id} no escribio observaciones")
            fallos += 1
            continue
        run_nulos = conn.execute(
            "SELECT count(*) FROM spapi_listing_estado_observation"
            " WHERE ingest_run_id = %s AND descuento_estado IS NULL",
            (run_id,),
        ).fetchone()[0]
        if run_nulos:
            print(f"FALLA: {plataforma}: {run_nulos} filas sin descuento_estado")
            fallos += 1
        ilegibles = sum(1 for f in filas.values() if f[4] == "ilegible")
        if ilegibles:
            print(f"FALLA: {plataforma}: {ilegibles} filas ilegibles")
            fallos += 1

        # El estado de las ventanas se juzga al `observed_at` de la propia
        # corrida, no al reloj de ahora: si una ventana vence entre la ingesta
        # y esta comprobacion, la fila guardada sigue siendo la correcta.
        momento = conn.execute(
            "SELECT min(observed_at) FROM spapi_listing_estado_observation"
            " WHERE ingest_run_id = %s",
            (run_id,),
        ).fetchone()[0]
        ahora = momento or datetime.datetime.now(datetime.UTC)
        estado_por_status = collections.Counter()
        sin_precio = []
        desacuerdos = []
        for sku in sorted(filas):
            for _ in range(3):
                respuesta = http.get(
                    f"{SP_API_BASE}/listings/2021-08-01/items/"
                    f"{VENDEDORES_PROPIOS[marketplace_id]}/{quote(sku, safe='')}",
                    params={
                        "marketplaceIds": marketplace_id,
                        "includedData": "summaries,attributes",
                    },
                    headers=cabeceras,
                )
                if respuesta.status_code != 429:
                    break
                time.sleep(2)
            # Cubo de Listings: 1 llamada cada 0.2 s sin pasar de 5/s.
            time.sleep(0.2)
            if respuesta.status_code != 200:
                print(f"FALLA: {plataforma}/{sku}: Listings http{respuesta.status_code}")
                fallos += 1
                continue
            status, precio, moneda, ventanas, estado = leer_esperado(
                respuesta.json(), marketplace_id, ahora
            )
            comprable = isinstance(status, str) and any(
                token in status for token in TOKENS_COMPRABLES
            )
            estado_por_status[(status or "sin_status", "con_precio" if precio is not None else "sin_precio")] += 1
            if comprable and precio is None:
                sin_precio.append((sku, status))
            db_status, db_precio, db_moneda, db_ventanas, db_estado = filas[sku]
            problemas = []
            if (db_precio is None) != (precio is None):
                problemas.append(f"our_price {db_precio!r} != {precio!r}")
            elif precio is not None and Decimal(db_precio) != precio:
                problemas.append(f"our_price {db_precio} != {precio}")
            if db_moneda != moneda:
                problemas.append(f"moneda {db_moneda!r} != {moneda!r}")
            if db_estado != estado:
                problemas.append(f"descuento_estado {db_estado!r} != {estado!r}")
            if (db_ventanas or None) != (ventanas or None):
                problemas.append(f"ventanas {db_ventanas!r} != {ventanas!r}")
            if problemas:
                desacuerdos.append((sku, problemas))

        print(f"    {plataforma}: corrida={run_id} filas={len(filas)}")
        for clave in sorted(estado_por_status):
            print(f"    {plataforma} status={clave[0]} {clave[1]}={estado_por_status[clave]}")
        if sin_precio:
            print(
                f"    {plataforma}: SKUs 'comprables' sin our_price en la API "
                f"(Amazon no lo manda; la columna queda NULL): {len(sin_precio)}"
            )
            for sku, status in sin_precio:
                print(f"      {sku} status={status}")
        if desacuerdos:
            for sku, problemas in desacuerdos:
                print(f"FALLA: {plataforma}/{sku}: " + "; ".join(problemas))
            fallos += len(desacuerdos)
        else:
            print(f"ok: {plataforma}: our_price, moneda, ventanas y estado cuadran SKU por SKU")

print("RESULTADO_AMAZON:", "ok" if fallos == 0 else f"falla ({fallos})")
sys.exit(0 if fallos == 0 else 1)
PY
)
estado_amazon=$?
echo "$salida_amazon"
if [ "$estado_amazon" -ne 0 ]; then
    falla "Amazon: la comparacion con Listings encontro diferencias (ver arriba)"
fi

# ---------------------------------------------------------------------------
# 3. Rendimiento de spapi_listings por plataforma (medianas de las 7 anteriores)
# ---------------------------------------------------------------------------
echo "-- Rendimiento de spapi_listings por plataforma"
for plataforma in amazon_mx amazon_us; do
    rendimiento=$(q <<SQL
WITH ultima AS (
    SELECT id, started_at, finished_at
      FROM ingest_run
     WHERE source = 'spapi_listings' AND platform = '${plataforma}'
       AND ok AND finished_at IS NOT NULL
     ORDER BY started_at DESC, id DESC
     LIMIT 1
), previas AS (
    SELECT extract(epoch FROM (finished_at - started_at)) AS segundos
      FROM ingest_run
     WHERE source = 'spapi_listings' AND platform = '${plataforma}'
       AND ok AND finished_at IS NOT NULL
       AND id < (SELECT id FROM ultima)
     ORDER BY started_at DESC, id DESC
     LIMIT 7
)
SELECT (SELECT extract(epoch FROM (finished_at - started_at)) FROM ultima),
       (SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY segundos) FROM previas),
       (SELECT count(*) FROM previas);
SQL
)
    IFS='|' read -r ultima_seg mediana_seg previas <<<"$rendimiento"
    if [ -z "${ultima_seg:-}" ]; then
        falla "${plataforma}: sin corrida ok con duracion"
        continue
    fi
    if [ "${previas:-0}" -lt 7 ]; then
        falla "${plataforma}: solo ${previas} corridas ok anteriores (se necesitan 7 para la mediana)"
        continue
    fi
    caso=$(awk -v u="$ultima_seg" -v m="$mediana_seg" 'BEGIN {
        if (m <= 0) { print "sin_base"; exit }
        print (u > m * 1.20 ? "sube" : "ok")
    }')
    case "$caso" in
    ok)
        ok "${plataforma}: ${ultima_seg}s contra mediana ${mediana_seg}s de 7 corridas (dentro de 20 %)"
        ;;
    sube)
        falla "${plataforma}: ${ultima_seg}s contra mediana ${mediana_seg}s de 7 corridas; sube mas de 20 %"
        ;;
    *)
        falla "${plataforma}: mediana no evaluable (${mediana_seg})"
        ;;
    esac
done

echo
if [ "$FALLOS" -ne 0 ]; then
    echo "RESULTADO: FALLA (${FALLOS} hallazgo/s)"
    exit 1
fi
echo "RESULTADO: OK"
