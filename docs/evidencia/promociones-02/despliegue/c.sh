#!/usr/bin/env bash
# PROMOCIONES 02 PR C: comprobacion en vivo, 100% SOLO LECTURA.
#
# No hace POST a la API, no dispara ingestas, no escribe archivos versionados ni
# muta la base. Todo pasa por `ssh` al servidor: psql corre dentro de
# `orbit-db-1` con el rol `orbit_read` (socket local, sin password por TCP) y
# curl pega a la API por `127.0.0.1:8010`, igual que a.sh y b.sh. Asi corre
# igual desde Windows Git Bash que desde goncloud.
#
# Portable a GNU y BSD: sin `head -n -1`, sin comparar un `::text` con `t` y
# con `| tr -d '[:space:]'` para limpiar la salida de psql.
#
# Uso (desde la raiz del repo, en Git Bash o en goncloud):
#   unset OPENCODE_CONFIG_CONTENT && bash docs/evidencia/promociones-02/despliegue/c.sh
#
# Variables opcionales: C_HOST=goncloud C_DB=orbit-db-1
#   C_BASE=http://127.0.0.1:8010
#   C_DESDE_UTC=<instante del despliegue en UTC, p. ej. 2026-12-05T13:05:00Z>
#   (por defecto, el inicio del dia UTC de hoy)
#
# Comprueba:
#   a) GET /api/promos/simulador con un listing_id real de MeLi y
#      plataforma=amazon_us responde HTTP 422 (es un GET, solo lectura);
#   b) las corridas promos_meli, promos_amazon_mx y promos_amazon_us
#      posteriores al despliegue terminan ok;
#   c) toda corrida con rows_skipped > 0 tiene motivo (el CHECK
#      ingest_run_skip_explicado ya lo exige).

set -uo pipefail

HOST=${C_HOST:-goncloud}
DB=${C_DB:-orbit-db-1}
BASE=${C_BASE:-http://127.0.0.1:8010}
DESDE_UTC=${C_DESDE_UTC:-}
fallos=0

ok() { printf 'OK    %s\n' "$*"; }
mal() { printf 'FALLO %s\n' "$*"; fallos=$((fallos + 1)); }

# SELECT de solo lectura con `orbit_read` dentro de `orbit-db-1`: socket local,
# sin password por TCP. La consulta entra por stdin, como en a.sh y b.sh.
psql_ro() {
    printf '%s\n' "$1" |
        ssh "$HOST" "docker exec -i $DB psql -U orbit_read -d orbit -X -A -t -v ON_ERROR_STOP=1"
}

if [ -z "$DESDE_UTC" ]; then
    DESDE_UTC=$(psql_ro "SELECT to_char(date_trunc('day', now() AT TIME ZONE 'UTC'), 'YYYY-MM-DD\"T\"HH24:MI:SS\"Z\"')" | tr -d '[:space:]')
fi
printf -- '-- corridas posteriores al despliegue (C_DESDE_UTC): %s\n' "$DESDE_UTC"

# 1) El simulador rechaza un producto de otra plataforma (GET, solo lectura).
listing_meli=$(psql_ro "SELECT id FROM listing WHERE platform = 'meli' ORDER BY id LIMIT 1" | tr -d '[:space:]')
case "$listing_meli" in
    '' | *[!0-9]*)
        mal "no se pudo leer un listing_id real de MeLi ('${listing_meli}')"
        ;;
    *)
        codigo=$(ssh "$HOST" "curl -s -o /dev/null -w '%{http_code}' '$BASE/api/promos/simulador?plataforma=amazon_us&listing_id=${listing_meli}&descuento_pct=10'" | tr -d '[:space:]')
        if [ "$codigo" = "422" ]; then
            ok "simulador: el listing de MeLi ${listing_meli} con amazon_us responde 422"
        else
            mal "simulador: se esperaba 422 para el listing de MeLi ${listing_meli} con amazon_us (salio '${codigo}')"
        fi
        ;;
esac

# 2) Las tres corridas de promociones posteriores al despliegue terminan ok.
#    Se cuenta en SQL (entero), sin comparar un booleano convertido a texto.
for fuente in promos_meli promos_amazon_mx promos_amazon_us; do
    corridas=$(psql_ro "SELECT count(*) FROM ingest_run WHERE source = '$fuente' AND ok AND finished_at >= '$DESDE_UTC'" | tr -d '[:space:]')
    case "$corridas" in
        '' | *[!0-9]*)
            mal "${fuente}: no se pudo contar las corridas ok ('${corridas}')"
            ;;
        0)
            mal "${fuente}: aun no hay una corrida ok terminada despues de ${DESDE_UTC}"
            ;;
        *)
            ok "${fuente}: ${corridas} corrida(s) ok despues de ${DESDE_UTC}"
            ;;
    esac
    ultima=$(psql_ro "SELECT to_char(max(finished_at) AT TIME ZONE 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS\"Z\"') FROM ingest_run WHERE source = '$fuente' AND ok AND finished_at >= '$DESDE_UTC'" | tr -d '[:space:]')
    printf '      %s: ultima corrida ok %s\n' "$fuente" "${ultima:-sin corrida}"
done

# 3) Toda corrida con filas saltadas tiene su motivo (Regla 3/10; el CHECK
#    `ingest_run_skip_explicado` lo exige y aqui se certifica en la foto viva).
sin_motivo=$(psql_ro "SELECT count(*) FROM ingest_run WHERE rows_skipped > 0 AND skip_reason IS NULL" | tr -d '[:space:]')
case "$sin_motivo" in
    '' | *[!0-9]*)
        mal "rows_skipped: no se pudo contar las corridas sin motivo ('${sin_motivo}')"
        ;;
    0)
        ok "rows_skipped: toda corrida que cuenta filas saltadas explica su motivo"
        ;;
    *)
        mal "rows_skipped: ${sin_motivo} corrida(s) con filas saltadas sin motivo"
        ;;
esac

if [ "$fallos" -gt 0 ]; then
    printf '\n%s comprobacion(es) fallaron.\n' "$fallos"
    exit 1
fi
printf '\nTodas las comprobaciones de c.sh pasaron.\n'
