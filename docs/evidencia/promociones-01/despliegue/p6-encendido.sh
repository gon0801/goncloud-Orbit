#!/usr/bin/env bash
# PROMOCIONES 01 P6: comprobacion del ENCENDIDO. SOLO LECTURA contra produccion.
#
# Lo corre el coordinador DESPUES de desplegar P6 y de que pase p6.sh, y
# despues de `python -m app.promos modo --platform meli --modo live --actor ...`.
# No enciende nada: solo comprueba que la configuracion quedo en `live` y que la
# pantalla habilito los botones. Cada aceptacion o salida real sigue siendo un
# clic de David (decision 2).
#
# Pasa si:
#   1) `promos_escritura.meli` vale `live` en la config vigente.
#   2) GET /promociones responde 200 con `data-modo-escritura="live"`, «Modo
#      encendido» y «Aplicar» sin `disabled`.
#
# Uso: docs/evidencia/promociones-01/despliegue/p6-encendido.sh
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

echo "== PROMOCIONES 01 P6: comprobacion del encendido (solo lectura) =="

# ---------------------------------------------------------------------------
# 0. La configuracion vigente dice live
# ---------------------------------------------------------------------------
modo_live=$(q <<'SQL' | tr -d '[:space:]'
SELECT (COALESCE(
          (SELECT settings -> 'promos_escritura' ->> 'meli'
             FROM config_version ORDER BY id DESC LIMIT 1),
          'off') = 'live');
SQL
)
if [ "$modo_live" != "t" ]; then
    falla "promos_escritura.meli no vale live en la config vigente"
else
    ok "promos_escritura.meli = live"
fi

# ---------------------------------------------------------------------------
# 1. La pantalla habilito Aplicar
# ---------------------------------------------------------------------------
ssh "$HOST" "curl -sS -w '\n%{http_code}' '$BASE/promociones'" >"$TMP/promociones.raw"
codigo=$(tail -n 1 "$TMP/promociones.raw" | tr -d '[:space:]')
head -n -1 "$TMP/promociones.raw" >"$TMP/promociones.html"
if [ "$codigo" != "200" ]; then
    falla "GET /promociones respondio ${codigo}"
else
    ok "GET /promociones -> 200"
    texto=$(tr '\n' ' ' <"$TMP/promociones.html")
    if printf '%s' "$texto" | grep -q 'data-modo-escritura="live"'; then
        ok "data-modo-escritura=live"
    else
        falla "la pantalla no declara data-modo-escritura=live"
    fi
    if printf '%s' "$texto" | grep -qi 'modo encendido'; then
        ok "texto «Modo encendido» presente"
    else
        falla "la pantalla no muestra el texto de modo encendido"
    fi
    aplicar=$(printf '%s' "$texto" | grep -oE '<button[^>]*data-accion-aplicar[^>]*>' | head -n 1)
    if [ -z "$aplicar" ]; then
        falla "no hay boton Aplicar en las invitaciones abiertas"
    elif printf '%s' "$aplicar" | grep -q 'disabled'; then
        falla "Aplicar sigue deshabilitado con el modo live"
    else
        ok "Aplicar habilitado"
    fi
fi

echo
if [ "$FALLOS" -ne 0 ]; then
    echo "RESULTADO: FALLA (${FALLOS} hallazgo/s)"
    exit 1
fi
echo "RESULTADO: OK"
