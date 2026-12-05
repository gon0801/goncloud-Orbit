#!/usr/bin/env bash
# PROMOCIONES 01 P5: comprobacion de despliegue. SOLO LECTURA contra produccion.
#
# Lo corre el despliegue de la ola 3 despues del build. No escribe nada ni corre
# ingestas: la pantalla lee la ultima foto que ya dejo P3/P4.
#
# Pasa si:
#   1) La 0109 esta aplicada (sin tabla/vista no hay nada que comprobar).
#   2) GET /promociones responde 200 en meli, amazon_mx y amazon_us.
#   3) Los conteos por promocion de la pagina cuadran con v_promo_vigente
#      (misma llave de deduplicacion que el modelo de vista: clave_oferta + externo).
#   4) El tiempo de /promociones contra /cortes, medido en la misma corrida, no pasa
#      de 1.5 s.
#
# Uso: docs/evidencia/promociones-01/despliegue/p5.sh
# Variables: P5_HOST (goncloud), P5_DB (orbit-db-1), P5_BASE (http://127.0.0.1:8010).
set -uo pipefail

HOST=${P5_HOST:-goncloud}
DB=${P5_DB:-orbit-db-1}
BASE=${P5_BASE:-http://127.0.0.1:8010}
LIMITE_SEGUNDOS=1.5
PLATAFORMAS="meli amazon_mx amazon_us"
FALLOS=0
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

falla() { echo "FALLA: $*" >&2; FALLOS=$((FALLOS + 1)); }
ok() { echo "ok: $*"; }

q() {
    ssh "$HOST" "docker exec -i $DB psql -U orbit_read -d orbit -X -A -t -F '|' -v ON_ERROR_STOP=1"
}

echo "== PROMOCIONES 01 P5: comprobacion de despliegue (solo lectura) =="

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
# 1 y 2. GET /promociones por plataforma y conteos contra v_promo_vigente
# ---------------------------------------------------------------------------
for plataforma in $PLATAFORMAS; do
    echo "-- ${plataforma}"
    ssh "$HOST" "curl -sS -w '\n%{http_code}' '$BASE/promociones?plataforma=${plataforma}'" \
        >"$TMP/${plataforma}.raw"
    codigo=$(tail -n 1 "$TMP/${plataforma}.raw" | tr -d '[:space:]')
    head -n -1 "$TMP/${plataforma}.raw" >"$TMP/${plataforma}.html"
    if [ "$codigo" != "200" ]; then
        falla "GET /promociones?plataforma=${plataforma} respondio ${codigo}"
        continue
    fi
    ok "GET /promociones?plataforma=${plataforma} -> 200"

    # El mismo contrato que pinta la plantilla: una fila por promocion abierta.
    grep -o 'data-promocion="[^"]*" data-estado="candidata" data-ofertas="[0-9]*"' \
        "$TMP/${plataforma}.html" \
        | sed -E 's/data-promocion="([^"]*)" data-estado="candidata" data-ofertas="([0-9]*)"/\1|\2/' \
        | sort >"$TMP/${plataforma}.pagina"

    # La misma fusion que `app/promos/lectura.py` (fusionar): una oferta por
    # (promo_ref, clave_oferta, externo) con el estado mas vivo. Sin esto, una
    # oferta leida por las dos rutas de MeLi (una `candidata` y otra `activa`)
    # contaria en la pagina como 0 (el estado fusionado no es candidata) pero en
    # SQL como 1, y el script daria un falso negativo.
    q <<SQL | sort >"$TMP/${plataforma}.db"
WITH fusionada AS (
    SELECT DISTINCT ON (promo_ref, clave_oferta, externo)
           promo_ref, clave_oferta, externo, estado, es_invitacion
      FROM v_promo_vigente
     WHERE platform = '${plataforma}'
     ORDER BY promo_ref, clave_oferta, externo,
              CASE estado
                  WHEN 'activa' THEN 5
                  WHEN 'pendiente' THEN 4
                  WHEN 'candidata' THEN 3
                  WHEN 'terminada' THEN 2
                  ELSE 1
              END DESC
)
SELECT promo_ref || '|' || count(DISTINCT clave_oferta || '|' || externo)
  FROM fusionada
 WHERE es_invitacion
   AND estado = 'candidata'
 GROUP BY promo_ref;
SQL

    if diff -u "$TMP/${plataforma}.db" "$TMP/${plataforma}.pagina" >"$TMP/${plataforma}.diff"; then
        ok "${plataforma}: conteos por promocion cuadran con v_promo_vigente ($(grep -c . "$TMP/${plataforma}.db") promocion(es))"
    else
        sed 's/^/    /' "$TMP/${plataforma}.diff" >&2
        falla "${plataforma}: los conteos de la pagina no cuadran con v_promo_vigente"
    fi
done

# ---------------------------------------------------------------------------
# 3. Rendimiento: /promociones contra /cortes en la misma corrida
# ---------------------------------------------------------------------------
tiempo() {
    ssh "$HOST" "curl -sS -o /dev/null -w '%{time_total}' '${BASE}$1'"
}
t_promos=$(tiempo "/promociones?plataforma=meli")
t_cortes=$(tiempo "/cortes")
echo "-- tiempo de respuesta: /promociones=${t_promos}s /cortes=${t_cortes}s (tope ${LIMITE_SEGUNDOS}s)"
if awk -v t="$t_promos" -v tope="$LIMITE_SEGUNDOS" 'BEGIN { exit !(t > tope) }'; then
    falla "/promociones tardo ${t_promos}s; el tope es ${LIMITE_SEGUNDOS}s"
else
    ok "/promociones dentro del tope (${t_promos}s)"
fi

echo
if [ "$FALLOS" -ne 0 ]; then
    echo "RESULTADO: FALLA (${FALLOS} hallazgo/s)"
    exit 1
fi
echo "RESULTADO: OK"
