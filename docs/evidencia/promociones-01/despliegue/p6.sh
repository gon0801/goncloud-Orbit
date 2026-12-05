#!/usr/bin/env bash
# PROMOCIONES 01 P6: comprobacion de despliegue. SOLO LECTURA contra produccion.
#
# Lo corre el despliegue de la ola 4 despues del build. No escribe nada, no
# enciende modos y no dispara ingestas.
#
# Pasa si:
#   1) La 0110 esta aplicada: existe `promo_accion` con sus tres triggers y sus
#      dos indices unicos.
#   2) `promo_accion` esta vacia (P6 se despliega con el modo apagado; los
#      primeros clics son de David, despues del encendido).
#   3) El modo efectivo de escritura de MeLi es `off`: la clave
#      `promos_escritura.meli` falta o vale `off` (la ausencia cuenta como off).
#   4) `GET /promociones` responde 200 con `data-modo-escritura="off"`, «Modo
#      apagado» y el boton «Aplicar» deshabilitado. «Salir» solo se comprueba
#      si hay filas en «Corriendo ahora» (hoy no hay).
#
# Uso: docs/evidencia/promociones-01/despliegue/p6.sh
# Variables: P6_HOST (goncloud), P6_DB (orbit-db-1), P6_BASE (http://127.0.0.1:8010).
set -uo pipefail

HOST=${P6_HOST:-goncloud}
DB=${P6_DB:-orbit-db-1}
BASE=${P6_BASE:-http://127.0.0.1:8010}
FALLOS=0
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

falla() { echo "FALLA: $*" >&2; FALLOS=$((FALLOS + 1)); }
ok() { echo "ok: $*"; }

q() {
    ssh "$HOST" "docker exec -i $DB psql -U orbit_read -d orbit -X -A -t -F '|' -v ON_ERROR_STOP=1"
}

echo "== PROMOCIONES 01 P6: comprobacion de despliegue (solo lectura) =="

# ---------------------------------------------------------------------------
# 0. La 0110 esta aplicada (booleanos de Postgres, sin cast a texto)
# ---------------------------------------------------------------------------
aplicada=$(q <<'SQL' | tr -d '[:space:]'
SELECT (to_regclass('public.promo_accion') IS NOT NULL
        AND EXISTS (SELECT 1 FROM pg_trigger
                     WHERE tgname = 'promo_accion_nacimiento' AND NOT tgisinternal)
        AND EXISTS (SELECT 1 FROM pg_trigger
                     WHERE tgname = 'promo_accion_sella_transicion' AND NOT tgisinternal)
        AND EXISTS (SELECT 1 FROM pg_trigger
                     WHERE tgname = 'promo_accion_append_only_truncate' AND NOT tgisinternal)
        AND EXISTS (SELECT 1 FROM pg_indexes
                     WHERE tablename = 'promo_accion'
                       AND indexname = 'promo_accion_pendiente_unico')
        AND EXISTS (SELECT 1 FROM pg_indexes
                     WHERE tablename = 'promo_accion'
                       AND indexname = 'promo_accion_efectiva_unica'));
SQL
)
if [ "$aplicada" != "t" ]; then
    falla "la migracion 0110 no esta aplicada (faltan tabla, triggers o indices)"
    echo "RESULTADO: FALLA (${FALLOS} hallazgo/s)"
    exit 1
fi
ok "0110 aplicada (promo_accion con triggers e indices)"

# ---------------------------------------------------------------------------
# 1. promo_accion vacia
# ---------------------------------------------------------------------------
vacia=$(q <<'SQL' | tr -d '[:space:]'
SELECT ((SELECT count(*) FROM promo_accion) = 0);
SQL
)
if [ "$vacia" != "t" ]; then
    falla "promo_accion no esta vacia en el despliegue: alguien escribio antes del encendido"
else
    ok "promo_accion vacia"
fi

# ---------------------------------------------------------------------------
# 2. Modo efectivo off (la ausencia de la clave cuenta como off)
# ---------------------------------------------------------------------------
modo_off=$(q <<'SQL' | tr -d '[:space:]'
SELECT (COALESCE(
          (SELECT settings -> 'promos_escritura' ->> 'meli'
             FROM config_version ORDER BY id DESC LIMIT 1),
          'off') = 'off');
SQL
)
if [ "$modo_off" != "t" ]; then
    falla "el modo efectivo de escritura de promociones no es off"
else
    ok "modo efectivo de escritura de MeLi: off"
fi

# ---------------------------------------------------------------------------
# 3. La pantalla con el modo apagado
# ---------------------------------------------------------------------------
ssh "$HOST" "curl -sS -w '\n%{http_code}' '$BASE/promociones'" >"$TMP/promociones.raw"
codigo=$(tail -n 1 "$TMP/promociones.raw" | tr -d '[:space:]')
head -n -1 "$TMP/promociones.raw" >"$TMP/promociones.html"
if [ "$codigo" != "200" ]; then
    falla "GET /promociones respondio ${codigo}"
else
    ok "GET /promociones -> 200"
    # Se colapsan los saltos de linea para mirar la etiqueta completa del boton.
    texto=$(tr '\n' ' ' <"$TMP/promociones.html")
    if printf '%s' "$texto" | grep -q 'data-modo-escritura="off"'; then
        ok "data-modo-escritura=off"
    else
        falla "la pantalla no declara data-modo-escritura=off"
    fi
    if printf '%s' "$texto" | grep -qi 'modo apagado'; then
        ok "motivo «Modo apagado» presente"
    else
        falla "la pantalla no muestra el motivo «Modo apagado»"
    fi
    if printf '%s' "$texto" | grep -qE '<button[^>]*data-accion-aplicar[^>]*disabled[^>]*>'; then
        ok "Aplicar deshabilitado"
    else
        falla "Aplicar no aparece deshabilitado con el modo apagado"
    fi
    salir=$(printf '%s' "$texto" | grep -oE '<button[^>]*data-accion-salir[^>]*>' | head -n 1)
    if [ -z "$salir" ]; then
        echo "nota: no hay filas en «Corriendo ahora»; Salir no se comprueba aqui"
    elif printf '%s' "$salir" | grep -q 'disabled'; then
        falla "Salir aparece deshabilitado con el modo apagado"
    else
        ok "Salir habilitado con el modo apagado"
    fi
fi

echo
if [ "$FALLOS" -ne 0 ]; then
    echo "RESULTADO: FALLA (${FALLOS} hallazgo/s)"
    exit 1
fi
echo "RESULTADO: OK"
