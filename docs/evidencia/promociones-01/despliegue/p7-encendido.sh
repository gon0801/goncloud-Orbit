#!/usr/bin/env bash
# PROMOCIONES 01 P7: comprobacion del ENCENDIDO. SOLO LECTURA contra produccion.
#
# Lo corre el coordinador DESPUES de desplegar P7 y de que pase p7.sh, y despues
# de `python -m app.promos modo --platform amazon_mx --modo live --actor ...` y
# `--platform amazon_us`. No enciende nada: solo comprueba que la configuracion
# quedo en `live`, que `precio_modo_global` sigue en `shadow` y que la pantalla
# habilita «Aplicar». Cada precio rebajado real sigue siendo un clic de David.
#
# Pasa si:
#   1) `promos_escritura.amazon_mx` y `promos_escritura.amazon_us` valen `live`.
#   2) `precio_modo_global` sigue en `shadow` (el encendido de promociones no
#      toca el motor de precios).
#   3) GET /promociones?plataforma=amazon_mx responde 200 con
#      `data-modo-escritura="live"`, «Modo encendido» y «Aplicar» sin disabled.
#
# Uso: docs/evidencia/promociones-01/despliegue/p7-encendido.sh
# Variables: P7_HOST (goncloud), P7_DB (orbit-db-1), P7_BASE (http://127.0.0.1:8010).
set -uo pipefail

HOST=${P7_HOST:-goncloud}
DB=${P7_DB:-orbit-db-1}
BASE=${P7_BASE:-http://127.0.0.1:8010}
FALLOS=0
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

falla() { echo "FALLA: $*" >&2; FALLOS=$((FALLOS + 1)); }
ok() { echo "ok: $*"; }

q() {
    ssh "$HOST" "docker exec -i $DB psql -U orbit_read -d orbit -X -A -t -F '|' -v ON_ERROR_STOP=1"
}

echo "== PROMOCIONES 01 P7: comprobacion del encendido (solo lectura) =="

# ---------------------------------------------------------------------------
# 0. La configuracion vigente dice live en las dos plataformas
# ---------------------------------------------------------------------------
amazon_live=$(q <<'SQL' | tr -d '[:space:]'
SELECT (COALESCE(
          (SELECT settings -> 'promos_escritura' ->> 'amazon_mx'
             FROM config_version ORDER BY id DESC LIMIT 1),
          'off') = 'live')
       AND (COALESCE(
          (SELECT settings -> 'promos_escritura' ->> 'amazon_us'
             FROM config_version ORDER BY id DESC LIMIT 1),
          'off') = 'live');
SQL
)
if [ "$amazon_live" != "t" ]; then
    falla "promos_escritura.amazon_mx o amazon_us no vale live"
else
    ok "promos_escritura.amazon_mx = live y promos_escritura.amazon_us = live"
fi

# ---------------------------------------------------------------------------
# 1. El motor de precios no se toco
# ---------------------------------------------------------------------------
precio_shadow=$(q <<'SQL' | tr -d '[:space:]'
SELECT (COALESCE(
          (SELECT settings ->> 'precio_modo_global'
             FROM config_version ORDER BY id DESC LIMIT 1),
          'off') = 'shadow');
SQL
)
if [ "$precio_shadow" != "t" ]; then
    falla "precio_modo_global dejo de ser shadow: el encendido toco el motor"
else
    ok "precio_modo_global = shadow (intacto)"
fi

# ---------------------------------------------------------------------------
# 2. La pantalla habilita Aplicar
# ---------------------------------------------------------------------------
ssh "$HOST" "curl -sS -w '\n%{http_code}' '$BASE/promociones?plataforma=amazon_mx'" \
    >"$TMP/amazon.raw"
codigo=$(tail -n 1 "$TMP/amazon.raw" | tr -d '[:space:]')
head -n -1 "$TMP/amazon.raw" >"$TMP/amazon.html"
if [ "$codigo" != "200" ]; then
    falla "GET /promociones?plataforma=amazon_mx respondio ${codigo}"
else
    ok "GET /promociones?plataforma=amazon_mx -> 200"
    texto=$(tr '\n' ' ' <"$TMP/amazon.html")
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
        falla "no hay boton Aplicar en el formulario de Amazon"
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
