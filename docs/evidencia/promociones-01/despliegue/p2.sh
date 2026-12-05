#!/usr/bin/env bash
# PROMOCIONES 01 P2: comprobacion de despliegue. SOLO LECTURA contra produccion.
#
# Se corre despues de la PRIMERA corrida principal del dia de cada plataforma
# posterior al despliegue. Comprobar ese tick es parte de la prueba, no una
# espera: si aun no existe, el script falla con un mensaje claro.
#
# Corrida principal = la PRIMERA corrida `cerrada` del dia UTC con
# `decisiones > 0` (los repasos de la misma fecha quedan fuera). Esta forma se
# confirmo el 2026-12-04 con `orbit_read`:
#   - 84 corridas cerradas en 14 dias por plataforma;
#   - exactamente 14 con `decisiones > 0`, una por dia y plataforma.
#
# Pasa si:
#   1) la corrida principal del dia esta `cerrada`;
#   2) `count(*) WHERE motivo = 'en_promocion'` de esa corrida da 0 (hoy no hay
#      promociones vigentes en ninguna plataforma, como se sondeo al disenar);
#   3) el total de decisiones de esa corrida (`decisiones`, el conteo de
#      `resultado` de la plataforma) queda dentro de +-10 % de la mediana de
#      las 7 corridas principales anteriores. El desglose por `resultado` se
#      imprime como evidencia, sin bloquear: la serie real del 2026-11-21 al
#      2026-12-04 muestra que `no_evaluado` varia de 0 a 17 en MeLi y de 7 a 38
#      en Amazon US segun si el insumo del dia llego, asi que un +-10 % por
#      cada motivo fallaria con el motor sano. El total por plataforma si es
#      estable (231 / 99 / 45).
#   4) Rendimiento: su duracion (`cerrada_at - iniciada_at`) no sube mas de
#      20 % sobre la mediana de las 7 principales anteriores.
#
# Uso: docs/evidencia/promociones-01/despliegue/p2.sh
# Variables: P1_HOST (goncloud), P1_APP (orbit-app-1), P1_DB (orbit-db-1),
#            P2_FECHA (AAAA-MM-DD, por defecto el dia UTC de ahora).
set -uo pipefail

HOST=${P1_HOST:-goncloud}
DB=${P1_DB:-orbit-db-1}
FECHA=${P2_FECHA:-}
FALLOS=0

falla() { echo "FALLA: $*" >&2; FALLOS=$((FALLOS + 1)); }
ok() { echo "ok: $*"; }
nota() { echo "    $*"; }

q() {
    ssh "$HOST" "docker exec -i $DB psql -U orbit_read -d orbit -X -A -t -F '|' -v ON_ERROR_STOP=1"
}

echo "== PROMOCIONES 01 P2: comprobacion de despliegue (solo lectura) =="

# ---------------------------------------------------------------------------
# 0. La 0108 esta aplicada (sin sus columnas P2 no tiene de donde leer)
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
    falla "la migracion 0108 no esta aplicada (faltan las columnas de P2)"
    echo "RESULTADO: FALLA (${FALLOS} hallazgo/s)"
    exit 1
fi
ok "0108 aplicada"

if [ -z "$FECHA" ]; then
    FECHA=$(q <<'SQL' | tr -d '[:space:]'
SELECT (now() AT TIME ZONE 'UTC')::date;
SQL
)
fi
echo "-- dia UTC evaluado: ${FECHA}"

SQL_PRINCIPALES="
WITH principales AS (
    SELECT id, platform, fecha, iniciada_at, cerrada_at, decisiones,
           row_number() OVER (PARTITION BY platform, fecha ORDER BY id) AS rn
      FROM precio_corrida
     WHERE estado = 'cerrada' AND decisiones > 0
)"


for plataforma in amazon_mx amazon_us meli; do
    echo "-- ${plataforma}: corrida principal de ${FECHA}"

    # -----------------------------------------------------------------------
    # 1. La corrida principal del dia existe y esta cerrada
    # -----------------------------------------------------------------------
    principal=$(q <<SQL
SELECT p.id, p.decisiones,
       round(extract(epoch FROM (p.cerrada_at - p.iniciada_at))::numeric, 1)
  FROM (
        SELECT c.id, c.platform, c.fecha, c.iniciada_at, c.cerrada_at, c.decisiones,
               row_number() OVER (PARTITION BY c.platform, c.fecha ORDER BY c.id) AS rn
          FROM precio_corrida c
         WHERE c.estado = 'cerrada' AND c.decisiones > 0
       ) p
 WHERE p.platform = '${plataforma}' AND p.fecha = '${FECHA}' AND p.rn = 1;
SQL
)
    IFS='|' read -r run_id run_decisiones run_segundos <<<"$principal"
    if [ -z "${run_id:-}" ]; then
        falla "${plataforma}: aun no hay corrida principal cerrada con decisiones > 0 el ${FECHA}"
        continue
    fi
    ok "${plataforma}: corrida principal id=${run_id} cerrada, decisiones=${run_decisiones}, ${run_segundos}s"

    # -----------------------------------------------------------------------
    # 2. Ninguna decision quedo en promocion en esa corrida
    # -----------------------------------------------------------------------
    en_promocion=$(q <<SQL | tr -d '[:space:]'
SELECT count(*) FROM precio_decision
 WHERE corrida_id = ${run_id} AND motivo = 'en_promocion';
SQL
)
    if [ "${en_promocion:-1}" -ne 0 ]; then
        falla "${plataforma}: ${en_promocion} decisiones en_promocion en la corrida ${run_id} (debe ser 0)"
    else
        ok "${plataforma}: 0 decisiones en_promocion (hoy no hay promociones vigentes)"
    fi

    # -----------------------------------------------------------------------
    # 3. Total de decisiones de la plataforma dentro de +-10 % (evidencia por
    #    resultado, sin bloquear; ver cabecera)
    # -----------------------------------------------------------------------
    decisiones_previas=$(q <<SQL
${SQL_PRINCIPALES},
hoy AS (
    SELECT id, decisiones FROM principales
     WHERE platform = '${plataforma}' AND fecha = '${FECHA}' AND rn = 1
),
previas AS (
    SELECT id, decisiones FROM principales
     WHERE platform = '${plataforma}' AND id < (SELECT id FROM hoy)
     ORDER BY id DESC LIMIT 7
)
SELECT (SELECT count(*) FROM previas),
       (SELECT decisiones FROM hoy),
       (SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY decisiones) FROM previas);
SQL
)
    IFS='|' read -r n_previas_dec actual_dec mediana_dec <<<"$decisiones_previas"
    if [ "${n_previas_dec:-0}" -lt 7 ]; then
        falla "${plataforma}: solo ${n_previas_dec} principales anteriores (se necesitan 7)"
    else
        caso=$(awk -v a="$actual_dec" -v m="$mediana_dec" 'BEGIN {
            if (m == "" || m == "\\N" || m <= 0) { print "sin_base"; exit }
            print (a > m * 1.10 || a < m * 0.90 ? "fuera" : "ok")
        }')
        case "$caso" in
        ok) ok "${plataforma}: ${actual_dec} decisiones contra mediana ${mediana_dec} de 7 principales (dentro de +-10 %)" ;;
        fuera)
            falla "${plataforma}: ${actual_dec} decisiones contra mediana ${mediana_dec} de 7 principales: fuera de +-10 %"
            ;;
        *) falla "${plataforma}: mediana de decisiones no evaluable (${mediana_dec})" ;;
        esac
    fi

    conteos=$(q <<SQL
${SQL_PRINCIPALES},
hoy AS (
    SELECT id FROM principales
     WHERE platform = '${plataforma}' AND fecha = '${FECHA}' AND rn = 1
),
previas AS (
    SELECT id FROM principales
     WHERE platform = '${plataforma}' AND id < (SELECT id FROM hoy)
     ORDER BY id DESC LIMIT 7
)
SELECT r.resultado,
       (SELECT count(*) FROM precio_decision d
         WHERE d.corrida_id = (SELECT id FROM hoy) AND d.resultado = r.resultado),
       (SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY n) FROM (
            SELECT (SELECT count(*) FROM precio_decision d
                     WHERE d.corrida_id = p.id AND d.resultado = r.resultado) AS n
              FROM previas p) x)
  FROM unnest(ARRAY['subir','bajar','mantener','no_evaluado',
                    'goal_inalcanzable','frenado']) AS r(resultado);
SQL
)
    while IFS='|' read -r resultado actual mediana; do
        [ -z "${resultado:-}" ] && continue
        nota "${resultado}: ${actual} (mediana ${mediana} de las 7 anteriores)"
    done <<<"$conteos"

    # -----------------------------------------------------------------------
    # 4. Rendimiento contra la mediana de las 7 principales anteriores
    # -----------------------------------------------------------------------
    rendimiento=$(q <<SQL
${SQL_PRINCIPALES},
hoy AS (
    SELECT id, extract(epoch FROM (cerrada_at - iniciada_at)) AS segundos
      FROM principales
     WHERE platform = '${plataforma}' AND fecha = '${FECHA}' AND rn = 1
),
previas AS (
    SELECT extract(epoch FROM (cerrada_at - iniciada_at)) AS segundos
      FROM principales
     WHERE platform = '${plataforma}' AND id < (SELECT id FROM hoy)
     ORDER BY id DESC LIMIT 7
)
SELECT (SELECT segundos FROM hoy),
       (SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY segundos) FROM previas),
       (SELECT count(*) FROM previas);
SQL
)
    IFS='|' read -r actual_seg mediana_seg n_previas_seg <<<"$rendimiento"
    if [ "${n_previas_seg:-0}" -lt 7 ]; then
        falla "${plataforma}: solo ${n_previas_seg} principales anteriores con duracion (se necesitan 7)"
        continue
    fi
    caso=$(awk -v u="$actual_seg" -v m="$mediana_seg" 'BEGIN {
        if (m <= 0) { print "sin_base"; exit }
        print (u > m * 1.20 ? "sube" : "ok")
    }')
    case "$caso" in
    ok) ok "${plataforma}: ${actual_seg}s contra mediana ${mediana_seg}s de 7 principales (dentro de 20 %)" ;;
    sube) falla "${plataforma}: ${actual_seg}s contra mediana ${mediana_seg}s; sube mas de 20 %" ;;
    *) falla "${plataforma}: mediana de duracion no evaluable (${mediana_seg})" ;;
    esac
done

echo
if [ "$FALLOS" -ne 0 ]; then
    echo "RESULTADO: FALLA (${FALLOS} hallazgo/s)"
    exit 1
fi
echo "RESULTADO: OK"
