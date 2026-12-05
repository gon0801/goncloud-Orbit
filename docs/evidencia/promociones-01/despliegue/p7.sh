#!/usr/bin/env bash
# PROMOCIONES 01 P7: comprobacion de despliegue. SOLO LECTURA contra produccion.
#
# Lo corre el despliegue de la ola 5 despues del build. No escribe nada, no
# enciende modos, no dispara ingestas y no toca ninguna plataforma.
#
# Pasa si:
#   1) La 0110 trae las columnas de la ventana de Amazon (`ventana_inicio` y
#      `ventana_fin`): P7 no lleva migracion propia.
#   2) El modo efectivo es `off` en `amazon_mx` y en `amazon_us` (clave ausente
#      u `off`; la ausencia cuenta como off).
#   3) `GET /promociones?plataforma=amazon_mx` responde 200 con el formulario
#      del precio rebajado, «Modo apagado», «Aplicar» deshabilitado y «Salir»
#      habilitado con su aviso de Seller Central.
#   4) MeLi queda intacto: su modo guardado (off o live) se conserva y la
#      pantalla lo declara (no rompe P6).
#
# Uso: docs/evidencia/promociones-01/despliegue/p7.sh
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

echo "== PROMOCIONES 01 P7: comprobacion de despliegue (solo lectura) =="

# ---------------------------------------------------------------------------
# 0. La 0110 tiene las columnas de la ventana (booleanos, sin cast a texto)
# ---------------------------------------------------------------------------
ventana=$(q <<'SQL' | tr -d '[:space:]'
SELECT (to_regclass('public.promo_accion') IS NOT NULL
        AND EXISTS (SELECT 1 FROM information_schema.columns
                     WHERE table_schema = 'public' AND table_name = 'promo_accion'
                       AND column_name = 'ventana_inicio')
        AND EXISTS (SELECT 1 FROM information_schema.columns
                     WHERE table_schema = 'public' AND table_name = 'promo_accion'
                       AND column_name = 'ventana_fin'));
SQL
)
if [ "$ventana" != "t" ]; then
    falla "la 0110 no tiene ventana_inicio/ventana_fin: P7 no puede funcionar"
    echo "RESULTADO: FALLA (${FALLOS} hallazgo/s)"
    exit 1
fi
ok "0110 con ventana_inicio y ventana_fin"

# ---------------------------------------------------------------------------
# 1. Modo efectivo off en las dos plataformas de Amazon
# ---------------------------------------------------------------------------
amazon_off=$(q <<'SQL' | tr -d '[:space:]'
SELECT (COALESCE(
          (SELECT settings -> 'promos_escritura' ->> 'amazon_mx'
             FROM config_version ORDER BY id DESC LIMIT 1),
          'off') = 'off')
       AND (COALESCE(
          (SELECT settings -> 'promos_escritura' ->> 'amazon_us'
             FROM config_version ORDER BY id DESC LIMIT 1),
          'off') = 'off');
SQL
)
if [ "$amazon_off" != "t" ]; then
    falla "el modo efectivo de Amazon no es off en amazon_mx y amazon_us"
else
    ok "modo efectivo de Amazon: off en amazon_mx y amazon_us"
fi

# ---------------------------------------------------------------------------
# 2. La pantalla de Amazon con el modo apagado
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
    for aguja in 'id="promos-amazon-form"' 'name="precio_rebajado"' 'name="inicio"' 'name="fin"'; do
        if printf '%s' "$texto" | grep -q "$aguja"; then
            ok "formulario: $aguja"
        else
            falla "falta en el formulario de Amazon: $aguja"
        fi
    done
    if printf '%s' "$texto" | grep -q 'data-modo-escritura="off"'; then
        ok "data-modo-escritura=off"
    else
        falla "la pantalla de Amazon no declara data-modo-escritura=off"
    fi
    if printf '%s' "$texto" | grep -qi 'modo apagado'; then
        ok "motivo «Modo apagado» presente"
    else
        falla "la pantalla de Amazon no muestra el motivo «Modo apagado»"
    fi
    if printf '%s' "$texto" | grep -qE '<button[^>]*data-accion-aplicar[^>]*disabled[^>]*>'; then
        ok "Aplicar deshabilitado"
    else
        falla "Aplicar no aparece deshabilitado con el modo apagado"
    fi
    salir=$(printf '%s' "$texto" | grep -oE '<button[^>]*data-accion-salir[^>]*>' | head -n 1)
    if [ -z "$salir" ]; then
        falla "no hay boton Salir en el formulario de Amazon"
    elif printf '%s' "$salir" | grep -q 'disabled'; then
        falla "Salir aparece deshabilitado con el modo apagado"
    else
        ok "Salir habilitado con el modo apagado"
    fi
    if printf '%s' "$texto" | grep -q 'Seller Central'; then
        ok "aviso de Seller Central presente"
    else
        falla "falta el aviso de que Salir quita tambien lo de Seller Central"
    fi
fi

# ---------------------------------------------------------------------------
# 3. MeLi intacto (P6 no se rompe): se compara contra SU modo guardado.
#    En produccion MeLi quedo en `live` al encender la ola 4; P7 no lo toca.
# ---------------------------------------------------------------------------
modo_meli=$(q <<'SQL' | tr -d '[:space:]'
SELECT COALESCE(
          (SELECT settings -> 'promos_escritura' ->> 'meli'
             FROM config_version ORDER BY id DESC LIMIT 1),
          'off');
SQL
)
case "$modo_meli" in
    off | live)
        ok "modo efectivo de MeLi: ${modo_meli} (P6 intacto)"
        ;;
    *)
        falla "el modo guardado de MeLi no es off ni live: '${modo_meli}'"
        modo_meli="off"
        ;;
esac

ssh "$HOST" "curl -sS -w '\n%{http_code}' '$BASE/promociones'" >"$TMP/meli.raw"
codigo_meli=$(tail -n 1 "$TMP/meli.raw" | tr -d '[:space:]')
head -n -1 "$TMP/meli.raw" >"$TMP/meli.html"
if [ "$codigo_meli" != "200" ]; then
    falla "GET /promociones respondio ${codigo_meli}"
else
    texto_meli=$(tr '\n' ' ' <"$TMP/meli.html")
    if printf '%s' "$texto_meli" | grep -q "data-modo-escritura=\"${modo_meli}\""; then
        ok "MeLi declara su modo guardado (data-modo-escritura=${modo_meli})"
    else
        falla "MeLi no declara data-modo-escritura=${modo_meli}, que es su modo guardado"
    fi
fi

echo
if [ "$FALLOS" -ne 0 ]; then
    echo "RESULTADO: FALLA (${FALLOS} hallazgo/s)"
    exit 1
fi
echo "RESULTADO: OK"
