#!/usr/bin/env bash
# PROMOCIONES 01 P3: comprobacion de despliegue. SOLO LECTURA contra produccion.
#
# Lo corre el despliegue de la ola 2 despues de aplicar la 0109 y de disparar
# `python -m app.promos ingest --platform meli`. No corre `extraer.sh` ni
# `listings_descuentos.sh`: esos scripts sobrescriben salidas versionadas.
#
# Pasa si:
#   1) La ultima corrida `promos_meli` quedo `ok` y duro 5 minutos o menos
#      (debe terminar antes de la corrida de precios de las 13:10 UTC).
#   2) Sus `llamadas` caen entre `activas + 5` y `activas + 30`, con `activas`
#      tomadas de la ultima observacion `active` del catalogo de MeLi.
#   3) Los tipos y conteos de `v_promo_vigente` por fuente (`por_promocion` y
#      `por_publicacion`) cuadran con una relectura de solo lectura que hace el
#      mismo script con `ClienteMeli` dentro del contenedor, en memoria, sin
#      escribir archivos y sin llamar a Amazon.
#
# Uso: docs/evidencia/promociones-01/despliegue/p3.sh
# Variables: P3_HOST (goncloud), P3_APP (orbit-app-1), P3_DB (orbit-db-1).
set -uo pipefail

HOST=${P3_HOST:-goncloud}
APP=${P3_APP:-orbit-app-1}
DB=${P3_DB:-orbit-db-1}
LIMITE_SEGUNDOS=300
FALLOS=0

falla() { echo "FALLA: $*" >&2; FALLOS=$((FALLOS + 1)); }
ok() { echo "ok: $*"; }

q() {
    ssh "$HOST" "docker exec -i $DB psql -U orbit_read -d orbit -X -A -t -F '|' -v ON_ERROR_STOP=1"
}

echo "== PROMOCIONES 01 P3: comprobacion de despliegue (solo lectura) =="

# ---------------------------------------------------------------------------
# 0. La 0109 esta aplicada (sin tabla/vista no hay nada que comprobar)
# ---------------------------------------------------------------------------
aplicada=$(q <<'SQL' | tr -d '[:space:]'
SELECT (to_regclass('public.promo_observacion') IS NOT NULL
        AND to_regclass('public.v_promo_vigente') IS NOT NULL)::text;
SQL
)
if [ "$aplicada" != "t" ]; then
    falla "la migracion 0109 no esta aplicada (faltan promo_observacion o v_promo_vigente)"
    echo "RESULTADO: FALLA (${FALLOS} hallazgo/s)"
    exit 1
fi
ok "0109 aplicada"

# ---------------------------------------------------------------------------
# 1. Ultima corrida promos_meli: ok y rendimiento (<= 5 minutos)
# ---------------------------------------------------------------------------
echo "-- Ultima corrida promos_meli"
corrida=$(q <<'SQL'
SELECT id, ok, coalesce(llamadas, 0), extract(epoch FROM (finished_at - started_at))
  FROM ingest_run
 WHERE source = 'promos_meli'
 ORDER BY started_at DESC, id DESC
 LIMIT 1;
SQL
)
IFS='|' read -r run_id run_ok llamadas segundos <<<"$corrida"
if [ -z "${run_id:-}" ]; then
    falla "no hay ninguna corrida de promos_meli"
else
    echo "    corrida=${run_id} ok=${run_ok} llamadas=${llamadas} duracion=${segundos}s"
    if [ "$run_ok" != "t" ]; then
        falla "la ultima corrida promos_meli no quedo ok"
    fi
    caso=$(awk -v s="${segundos:-0}" -v tope="$LIMITE_SEGUNDOS" 'BEGIN {
        print (s > tope ? "lenta" : "ok")
    }')
    if [ "$caso" = "lenta" ]; then
        falla "la corrida duro ${segundos}s; el tope es ${LIMITE_SEGUNDOS}s (debe acabar antes de las 13:10 UTC)"
    else
        ok "rendimiento: ${segundos}s (tope ${LIMITE_SEGUNDOS}s)"
    fi
fi

# ---------------------------------------------------------------------------
# 2. Llamadas dentro de activas + 5 .. activas + 30
# ---------------------------------------------------------------------------
echo "-- Llamadas contra publicaciones activas"
activas=$(q <<'SQL' | tr -d '[:space:]'
SELECT count(*) FROM (
    SELECT DISTINCT ON (item_id) item_id, estado
      FROM meli_publicacion_observation
     ORDER BY item_id, observed_at DESC, id DESC
) ultima
 WHERE estado = 'active';
SQL
)
if [ -z "${activas:-}" ]; then
    falla "no se pudo contar el universo activo del catalogo de MeLi"
else
    minimo=$((activas + 5))
    maximo=$((activas + 30))
    echo "    activas=${activas} llamadas=${llamadas:-?} rango=[${minimo}, ${maximo}]"
    if [ "${llamadas:-0}" -lt "$minimo" ] || [ "${llamadas:-0}" -gt "$maximo" ]; then
        falla "llamadas=${llamadas:-0} fuera del rango [${minimo}, ${maximo}] (activas + 5 .. activas + 30)"
    else
        ok "llamadas dentro del rango"
    fi
fi

# ---------------------------------------------------------------------------
# 3. Tipos y conteos de v_promo_vigente por fuente contra una relectura en
#    memoria con ClienteMeli (solo lectura, sin archivos, sin Amazon)
# ---------------------------------------------------------------------------
echo "-- v_promo_vigente contra relectura de solo lectura con ClienteMeli"
salida=$(ssh "$HOST" "docker exec -i $APP python -" 2>&1 <<'PY'
import collections
import os
import sys
from urllib.parse import urlsplit, urlunsplit

import psycopg

from app.meli.client import ClienteMeli, MeliCredentials
from app.promos.meli import LectorMeli

FUENTES = ("por_promocion", "por_publicacion")


def dsn_red(dsn):
    """La DSN del contenedor apunta a 127.0.0.1 (tunel del host); dentro de la
    red de docker la base es `orbit-db-1`. Solo se cambia el host."""
    partes = urlsplit(dsn)
    netloc = partes.netloc.replace("127.0.0.1", "orbit-db-1").replace("localhost", "orbit-db-1")
    return urlunsplit((partes.scheme, netloc, partes.path, partes.query, partes.fragment))


fallos = 0
dsn = dsn_red(os.environ["ORBIT_DSN_READ"])
with psycopg.connect(dsn, connect_timeout=15) as conn:
    activos = [
        fila[0]
        for fila in conn.execute(
            "SELECT item_id FROM ("
            "  SELECT DISTINCT ON (item_id) item_id, estado"
            "    FROM meli_publicacion_observation"
            "   ORDER BY item_id, observed_at DESC, id DESC"
            ") u WHERE estado = 'active' ORDER BY item_id"
        ).fetchall()
    ]
    listings = {
        externo: int(listing_id)
        for externo, listing_id in conn.execute(
            "SELECT external_id, id FROM listing WHERE platform = 'meli'"
        ).fetchall()
    }
    en_base = {
        (fuente, tipo): n
        for fuente, tipo, n in conn.execute(
            "SELECT fuente, tipo, count(*) FROM v_promo_vigente"
            " WHERE platform = 'meli' GROUP BY 1, 2"
        ).fetchall()
    }

if not activos:
    print("FALLA: el catalogo no tiene publicaciones activas de MeLi")
    sys.exit(1)

cliente = ClienteMeli(MeliCredentials.from_secrets_dir(), max_intentos=1)
try:
    lectura = LectorMeli(cliente).leer(activos, listings)
finally:
    cliente.close()

esperado = collections.Counter()
unicas = {}
for oferta in lectura.ofertas:
    # La ingesta dedupe por la llave del UNIQUE dentro de su fuente.
    unicas.setdefault(
        (oferta.fuente, oferta.promo_ref, oferta.clave_oferta, oferta.externo), oferta
    )
for oferta in unicas.values():
    esperado[(oferta.fuente, oferta.tipo.codigo)] += 1

print(f"    activas={len(activos)} ofertas releidas={len(lectura.ofertas)}"
      f" llamadas={lectura.llamadas} saltos={dict(lectura.saltos)}")
for fuente in FUENTES:
    en_db = {tipo: n for (f, tipo), n in en_base.items() if f == fuente}
    relectura = {tipo: n for (f, tipo), n in esperado.items() if f == fuente}
    if en_db == relectura:
        print(f"ok: {fuente}: tipos y conteos cuadran {dict(sorted(en_db.items()))}")
    else:
        print(
            f"FALLA: {fuente}: en v_promo_vigente {dict(sorted(en_db.items()))}"
            f" != relectura {dict(sorted(relectura.items()))}"
        )
        fallos += 1
for conocida in set(en_base) | set(esperado):
    if conocida[0] not in FUENTES:
        print(f"FALLA: fuente inesperada en MeLi: {conocida[0]}")
        fallos += 1

print("RESULTADO_PYTHON:", "ok" if fallos == 0 else f"falla ({fallos})")
sys.exit(0 if fallos == 0 else 1)
PY
)
estado_python=$?
echo "$salida"
if [ "$estado_python" -ne 0 ]; then
    falla "la relectura con ClienteMeli no cuadra con v_promo_vigente (ver arriba)"
fi

echo
if [ "$FALLOS" -ne 0 ]; then
    echo "RESULTADO: FALLA (${FALLOS} hallazgo/s)"
    exit 1
fi
echo "RESULTADO: OK"
