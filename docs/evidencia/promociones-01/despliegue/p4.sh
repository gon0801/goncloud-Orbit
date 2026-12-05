#!/usr/bin/env bash
# PROMOCIONES 01 P4: comprobacion de despliegue. SOLO LECTURA contra produccion.
#
# Lo corre el despliegue de la ola 3 despues de aplicar la 0109 y de disparar
# `python -m app.promos ingest --platform amazon_mx` y `... amazon_us`. No corre
# `extraer.sh` ni `listings_descuentos.sh`: esos scripts sobrescriben salidas
# versionadas.
#
# Pasa si:
#   1) La 0109 esta aplicada (sin tabla/vista no hay nada que comprobar).
#   2) Las ultimas corridas `promos_amazon_mx` y `promos_amazon_us` quedaron
#      `ok` y duraron 2 minutos o menos.
#   3) La fuente `amazon_promociones` de `v_promo_vigente` cuadra con una
#      relectura de solo lectura de `searchPromotions` en el mismo momento.
#   4) La fuente `amazon_listings` cuadra con las ventanas `vigente_o_futuro` de
#      la ultima observacion de `spapi_listing_estado_observation` por SKU.
#
# Uso: docs/evidencia/promociones-01/despliegue/p4.sh
# Variables: P4_HOST (goncloud), P4_APP (orbit-app-1), P4_DB (orbit-db-1).
set -uo pipefail

HOST=${P4_HOST:-goncloud}
APP=${P4_APP:-orbit-app-1}
DB=${P4_DB:-orbit-db-1}
LIMITE_SEGUNDOS=120
FALLOS=0

falla() { echo "FALLA: $*" >&2; FALLOS=$((FALLOS + 1)); }
ok() { echo "ok: $*"; }

q() {
    ssh "$HOST" "docker exec -i $DB psql -U orbit_read -d orbit -X -A -t -F '|' -v ON_ERROR_STOP=1"
}

echo "== PROMOCIONES 01 P4: comprobacion de despliegue (solo lectura) =="

# ---------------------------------------------------------------------------
# 0. La 0109 esta aplicada (booleano de Postgres, sin cast a texto)
# ---------------------------------------------------------------------------
aplicada=$(q <<'SQL' | tr -d '[:space:]'
SELECT (to_regclass('public.promo_observacion') IS NOT NULL
        AND to_regclass('public.v_promo_vigente') IS NOT NULL);
SQL
)
if [ "$aplicada" != "t" ]; then
    falla "la migracion 0109 no esta aplicada (faltan promo_observacion o v_promo_vigente)"
    echo "RESULTADO: FALLA (${FALLOS} hallazgo/s)"
    exit 1
fi
ok "0109 aplicada"

# ---------------------------------------------------------------------------
# 1. Ultimas corridas promos_amazon_mx y promos_amazon_us: ok y <= 2 minutos
# ---------------------------------------------------------------------------
for plataforma in amazon_mx amazon_us; do
    echo "-- Ultima corrida promos_${plataforma}"
    corrida=$(q <<SQL
SELECT id, ok, coalesce(llamadas, 0), extract(epoch FROM (finished_at - started_at))
  FROM ingest_run
 WHERE source = 'promos_${plataforma}'
 ORDER BY started_at DESC, id DESC
 LIMIT 1;
SQL
)
    IFS='|' read -r run_id run_ok llamadas segundos <<<"$corrida"
    if [ -z "${run_id:-}" ]; then
        falla "no hay ninguna corrida de promos_${plataforma}"
        continue
    fi
    echo "    corrida=${run_id} ok=${run_ok} llamadas=${llamadas} duracion=${segundos}s"
    if [ "$run_ok" != "t" ]; then
        falla "la ultima corrida promos_${plataforma} no quedo ok"
    fi
    caso=$(awk -v s="${segundos:-0}" -v tope="$LIMITE_SEGUNDOS" 'BEGIN {
        print (s > tope ? "lenta" : "ok")
    }')
    if [ "$caso" = "lenta" ]; then
        falla "promos_${plataforma} duro ${segundos}s; el tope es ${LIMITE_SEGUNDOS}s"
    else
        ok "promos_${plataforma}: rendimiento ${segundos}s (tope ${LIMITE_SEGUNDOS}s)"
    fi
done

# ---------------------------------------------------------------------------
# 2. v_promo_vigente contra relecturas de solo lectura, en memoria y sin
#    archivos: searchPromotions para amazon_promociones y la ultima observacion
#    de Listings por SKU para amazon_listings.
# ---------------------------------------------------------------------------
echo "-- v_promo_vigente contra relectura de solo lectura (Amazon)"
salida=$(ssh "$HOST" "docker exec -i $APP python -" 2>&1 <<'PY'
import datetime
import os
import sys
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit, urlunsplit

import psycopg

from app.promos.amazon import LectorAmazon
from app.spapi.client import CuboTasa, SpapiClient

PLATAFORMAS = ("amazon_mx", "amazon_us")
MONEDA = {"amazon_mx": "MXN", "amazon_us": "USD"}
HORAS_LISTINGS = 36


def dsn_red(dsn):
    """La DSN del contenedor apunta a 127.0.0.1 (tunel del host); dentro de la
    red de docker la base es `orbit-db-1`. Solo se cambia el host."""
    partes = urlsplit(dsn)
    netloc = partes.netloc.replace("127.0.0.1", "orbit-db-1").replace("localhost", "orbit-db-1")
    return urlunsplit((partes.scheme, netloc, partes.path, partes.query, partes.fragment))


def instante(texto):
    if not isinstance(texto, str) or not texto.strip():
        return None
    limpio = texto.strip()
    if limpio.endswith("Z"):
        limpio = limpio[:-1] + "+00:00"
    try:
        momento = datetime.datetime.fromisoformat(limpio)
    except ValueError:
        return None
    if momento.tzinfo is None:
        momento = momento.replace(tzinfo=datetime.UTC)
    return momento.astimezone(datetime.UTC)


def clave_ventana(ventana):
    inicio = instante(ventana.get("start_at"))
    return inicio.isoformat() if inicio is not None else ""


ahora = datetime.datetime.now(datetime.UTC)
fallos = 0
dsn = dsn_red(os.environ["ORBIT_DSN_READ"])
with psycopg.connect(dsn, connect_timeout=15) as conn:
    for plataforma in PLATAFORMAS:
        # --- amazon_promociones: relectura de searchPromotions -------------
        cliente = SpapiClient()
        try:
            cubo = CuboTasa(
                sleep=cliente._sleep,
                clock=cliente._clock,
                capacidad=1,
                tasa=0.1,
            )
            lector = LectorAmazon(cliente, cubo=cubo)
            fila = conn.execute(
                "SELECT finished_at FROM ingest_run"
                " WHERE source = %s AND ok"
                " ORDER BY finished_at DESC NULLS LAST, id DESC LIMIT 1",
                ("promos_" + plataforma,),
            ).fetchone()
            update_after = fila[0] if fila else None
            promociones = lector.buscar(plataforma, update_after)
        finally:
            cliente.close()

        esperado_promos = set()
        for promo in promociones:
            promo_ref = promo.get("promotionId")
            if not isinstance(promo_ref, str) or not promo_ref.strip():
                print(f"FALLA: {plataforma}: promotionId vacio en la relectura")
                fallos += 1
                continue
            horario = promo.get("schedule") or {}
            fin = instante(horario.get("endDate")) if isinstance(horario, dict) else None
            if fin is None or fin >= ahora:
                esperado_promos.add(promo_ref)

        en_db_promos = {
            fila[0]
            for fila in conn.execute(
                "SELECT DISTINCT promo_ref FROM v_promo_vigente"
                " WHERE platform = %s AND fuente = 'amazon_promociones'",
                (plataforma,),
            ).fetchall()
        }
        if en_db_promos == esperado_promos:
            print(
                f"ok: {plataforma}: amazon_promociones cuadra con searchPromotions"
                f" ({len(esperado_promos)} promocion(es))"
            )
        else:
            print(
                f"FALLA: {plataforma}: amazon_promociones en v_promo_vigente"
                f" {sorted(en_db_promos)} != relectura {sorted(esperado_promos)}"
            )
            fallos += 1

        # --- amazon_listings: ventanas vigente_o_futuro ---------------------
        moneda = MONEDA[plataforma]
        filas = conn.execute(
            "SELECT seller_sku, descuentos, descuento_estado FROM ("
            "  SELECT DISTINCT ON (seller_sku)"
            "         seller_sku, observed_at, descuentos, descuento_estado"
            "    FROM spapi_listing_estado_observation"
            "   WHERE platform = %s AND observed_at >= %s"
            "   ORDER BY seller_sku, observed_at DESC, id DESC"
            ") ultima"
            " WHERE descuento_estado = 'vigente_o_futuro'",
            (plataforma, ahora - datetime.timedelta(hours=HORAS_LISTINGS)),
        ).fetchall()
        esperado_listings = set()
        for seller_sku, descuentos, _estado in filas:
            if not isinstance(descuentos, list):
                continue
            for ventana in descuentos:
                if not isinstance(ventana, dict):
                    continue
                if ventana.get("currency") != moneda:
                    continue
                fin = instante(ventana.get("end_at"))
                if fin is not None and fin < ahora:
                    continue
                try:
                    monto = Decimal(str(ventana.get("value_with_tax")))
                except (InvalidOperation, TypeError, ValueError):
                    continue
                if not monto.is_finite() or monto <= 0:
                    continue
                esperado_listings.add((seller_sku, clave_ventana(ventana)))

        en_db_listings = {
            (fila[0], fila[1])
            for fila in conn.execute(
                "SELECT externo, clave_oferta FROM v_promo_vigente"
                " WHERE platform = %s AND fuente = 'amazon_listings'",
                (plataforma,),
            ).fetchall()
        }
        if en_db_listings == esperado_listings:
            print(
                f"ok: {plataforma}: amazon_listings cuadra con las ventanas"
                f" vigente_o_futuro ({len(esperado_listings)} ventana(s))"
            )
        else:
            print(
                f"FALLA: {plataforma}: amazon_listings en v_promo_vigente"
                f" {sorted(en_db_listings)} != relectura {sorted(esperado_listings)}"
            )
            fallos += 1

print("RESULTADO_PYTHON:", "ok" if fallos == 0 else f"falla ({fallos})")
sys.exit(0 if fallos == 0 else 1)
PY
)
estado_python=$?
echo "$salida"
if [ "$estado_python" -ne 0 ]; then
    falla "la relectura de Amazon no cuadra con v_promo_vigente (ver arriba)"
fi

echo
if [ "$FALLOS" -ne 0 ]; then
    echo "RESULTADO: FALLA (${FALLOS} hallazgo/s)"
    exit 1
fi
echo "RESULTADO: OK"
