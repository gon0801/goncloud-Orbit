#!/usr/bin/env bash
# PROMOCIONES 02 PR B: comprobacion de despliegue. SOLO LECTURA contra produccion.
#
# No escribe nada, no enciende modos, no dispara ingestas y no toca ninguna
# plataforma. Todo lo que sale de aqui es GET (item, promociones) o SELECT con
# `orbit_read`.
#
# Tiene dos partes:
#
#   Parte 1 (inmediata, al desplegar): dentro del contenedor `orbit-app-1`,
#     una vitrina de SOLO LECTURA (`MercadoMeli("meli", lector=...)`, sin
#     escritor ni fees) llama `estado_vivo` sobre 1 publicacion activa que NO
#     tiene promocion activa/pendiente vigente (`v_promo_vigente.estado IN
#     ('activa', 'pendiente')`; las invitaciones `candidata` no cuentan). Debe
#     devolver `en_promocion=False` y la
#     lectura de promociones (`/seller-promotions/items/<id>`) debe haber
#     respondido (200 o 404 = sin ofertas), solo con GET.
#
#   Parte 2 (corrida principal 13:10 UTC posterior al despliegue): la primera
#     corrida `cerrada` del dia con `decisiones > 0` de `meli`, con
#     `iniciada_at` posterior al despliegue, queda `cerrada` con
#     `decisiones > 0` y su total dentro de `max(+-10 %, +-5)` de la mediana de
#     las 7 corridas principales anteriores. El desglose por `resultado` y por
#     `en_promocion` (cotejado contra `v_promo_vigente`) se imprime como
#     evidencia, sin bloquear.
#
# Uso:
#   # al desplegar: solo Parte 1. Imprime el B_DESDE_UTC sugerido para despues.
#   B_SOLO_PARTE1=1 bash docs/evidencia/promociones-02/despliegue/b.sh
#   # tras las 13:10 UTC: Parte 1 + Parte 2 con el instante del despliegue
#   B_DESDE_UTC=2026-12-05T13:05:00Z bash docs/evidencia/promociones-02/despliegue/b.sh
#
# Variables:
#   B_HOST (goncloud), B_APP (orbit-app-1), B_DB (orbit-db-1),
#   B_SOLO_PARTE1 (1 = solo Parte 1), B_DESDE_UTC (instante del despliegue en
#   UTC; por defecto el inicio del dia UTC de hoy),
#   B_FECHA (AAAA-MM-DD, por defecto el dia UTC de ahora).
#
# Portable a GNU y BSD: sin `head -n -1`, sin comparar un `::text` con `t`;
# los booleanos se leen con `| tr -d '[:space:]'` y se comparan con `t`.
set -uo pipefail

HOST=${B_HOST:-goncloud}
APP=${B_APP:-orbit-app-1}
DB=${B_DB:-orbit-db-1}
SOLO_PARTE1=${B_SOLO_PARTE1:-0}
DESDE_UTC=${B_DESDE_UTC:-}
FECHA=${B_FECHA:-}
FALLOS=0

falla() { echo "FALLA: $*" >&2; FALLOS=$((FALLOS + 1)); }
ok() { echo "ok: $*"; }
nota() { echo "    $*"; }

q() {
    ssh "$HOST" "docker exec -i $DB psql -U orbit_read -d orbit -X -A -t -F '|' -v ON_ERROR_STOP=1"
}

echo "== PROMOCIONES 02 PR B: comprobacion de despliegue (solo lectura) =="

# ---------------------------------------------------------------------------
# Precondiciones: la 0109 (v_promo_vigente) y la 0108 (precio_original) ya estan
# ---------------------------------------------------------------------------
base_ok=$(q <<'SQL' | tr -d '[:space:]'
SELECT (to_regclass('public.v_promo_vigente') IS NOT NULL)
   AND (to_regclass('public.promo_observacion') IS NOT NULL)
   AND EXISTS (SELECT 1 FROM information_schema.columns
                WHERE table_schema = 'public'
                  AND table_name = 'meli_publicacion_observation'
                  AND column_name = 'precio_original_estado');
SQL
)
if [ "$base_ok" != "t" ]; then
    falla "faltan v_promo_vigente/promo_observacion o precio_original_estado (0108/0109)"
    echo "RESULTADO: FALLA (${FALLOS} hallazgo/s)"
    exit 1
fi
ok "0108 y 0109 aplicadas (v_promo_vigente y precio_original_estado)"

if [ -z "$FECHA" ]; then
    FECHA=$(q <<'SQL' | tr -d '[:space:]'
SELECT to_char((now() AT TIME ZONE 'UTC')::date, 'YYYY-MM-DD');
SQL
)
fi
if [ -z "$DESDE_UTC" ]; then
    DESDE_UTC="${FECHA}T00:00:00Z"
fi
echo "-- dia UTC evaluado: ${FECHA}"
echo "-- despliegue (B_DESDE_UTC) considerado desde: ${DESDE_UTC}"

# ---------------------------------------------------------------------------
# PARTE 1: vitrina de solo lectura, estado_vivo sin promocion vigente
# ---------------------------------------------------------------------------
echo
echo "-- Parte 1: estado_vivo con lector unico sobre una publicacion activa"

salida_parte1=$(ssh "$HOST" "docker exec -i $APP python -" 2>&1 <<'PY'
import os
import sys
from urllib.parse import urlsplit, urlunsplit

import psycopg

from app.meli.client import ClienteMeli, MeliCredentials
from app.meli.precio_mercado import MercadoMeli

fallos = 0


def dsn_red(dsn):
    """La DSN del contenedor apunta a 127.0.0.1 (tunel del host); dentro de la
    red de docker la base es `orbit-db-1`. Solo se cambia el host."""
    partes = urlsplit(dsn)
    netloc = partes.netloc.replace("127.0.0.1", "orbit-db-1").replace("localhost", "orbit-db-1")
    return urlunsplit((partes.scheme, netloc, partes.path, partes.query, partes.fragment))


class LectorContador:
    """Envuelve el lector para certificar que la lectura de promociones salio
    y con que estado, sin abrir un segundo cliente HTTP. Solo expone GET."""

    def __init__(self, cliente):
        self._cliente = cliente
        self.promos = 0
        self.promos_estado = None
        self.items = 0

    def get(self, *args, **kwargs):
        self.items += 1
        return self._cliente.get(*args, **kwargs)

    def get_lista(self, *args, **kwargs):
        self.promos += 1
        try:
            return self._cliente.get_lista(*args, **kwargs)
        finally:
            self.promos_estado = self._cliente.ultimo_estado

    @property
    def ultimo_estado(self):
        return self._cliente.ultimo_estado

    def close(self):
        self._cliente.close()


dsn = dsn_red(os.environ["ORBIT_DSN_READ"])
mercado = None
try:
    lector = LectorContador(ClienteMeli(MeliCredentials.from_secrets_dir()))
    mercado = MercadoMeli("meli", lector=lector)  # vitrina: sin escritor ni fees
    # La conexion se mantiene abierta MIENTRAS corre el bucle: `unidades` hace
    # SELECT con esta misma `conn`. Cerrarla al salir del `with` antes de leer
    # la unidad dejaria `conn` cerrada y la Parte 1 nunca podria pasar.
    with psycopg.connect(dsn, connect_timeout=15) as conn:
        candidatos = conn.execute(
            "SELECT l.id, l.external_id"
            "  FROM listing l"
            "  JOIN (SELECT DISTINCT ON (item_id) item_id, estado"
            "          FROM meli_publicacion_observation"
            "         ORDER BY item_id, observed_at DESC, id DESC) o"
            "    ON o.item_id = l.external_id"
            " WHERE l.platform = 'meli' AND o.estado = 'active'"
            "   AND NOT EXISTS (SELECT 1 FROM v_promo_vigente v"
            "                    WHERE v.platform = 'meli' AND v.externo = l.external_id"
            "                      AND v.estado IN ('activa', 'pendiente'))"
            " ORDER BY l.id"
            " LIMIT 5"
        ).fetchall()
        if not candidatos:
            print(
                "FALLA: no hay ninguna publicacion activa sin promocion"
                " activa/pendiente en v_promo_vigente"
            )
            fallos += 1
        else:
            elegida = None
            for lid, externo in candidatos:
                unidad = mercado.unidades(conn, [lid]).get(lid)
                if unidad is None:
                    print(f"    {externo}: sin unidad (se omite)")
                    continue
                lector.promos = 0
                lector.promos_estado = None
                try:
                    estado = mercado.estado_vivo(unidad)
                except Exception as exc:  # PrecioVivoAusente u otro fallo del vivo
                    print(f"    {externo}: estado_vivo fallo: {type(exc).__name__}")
                    continue
                respondio = lector.promos >= 1 and lector.promos_estado in (200, 404)
                print(
                    f"    {externo}: en_promocion={estado.en_promocion}"
                    f" precio={estado.precio.valor}/{estado.precio.moneda}"
                    f" promos_leidas={lector.promos} promos_estado={lector.promos_estado}"
                )
                if estado.en_promocion is False and respondio:
                    elegida = externo
                    break
            if elegida is None:
                print("FALLA: ninguna publicacion activa sin promocion vigente devolvio"
                      " en_promocion=False con la lectura de promociones respondida")
                fallos += 1
            else:
                print(
                    f"ok: {elegida}: en_promocion=False y"
                    " /seller-promotions/items respondio (solo GET)"
                )
finally:
    if mercado is not None:
        mercado.cerrar()

sys.exit(1 if fallos else 0)
PY
)
rc_parte1=$?
printf '%s\n' "$salida_parte1"
if [ "$rc_parte1" -ne 0 ]; then
    falla "Parte 1: estado_vivo con lector unico no cumplio"
fi

if [ "$SOLO_PARTE1" = "1" ]; then
    echo
    echo "-- Para la Parte 2 (tras las 13:10 UTC) corre:"
    ahora_utc=$(q <<'SQL' | tr -d '[:space:]'
SELECT to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"');
SQL
)
    echo "   B_DESDE_UTC=${ahora_utc} bash docs/evidencia/promociones-02/despliegue/b.sh"
    if [ "$FALLOS" -ne 0 ]; then
        echo "RESULTADO: FALLA (${FALLOS} hallazgo/s)"
        exit 1
    fi
    echo "RESULTADO: OK (Parte 1)"
    exit 0
fi

# ---------------------------------------------------------------------------
# PARTE 2: la corrida principal del dia posterior al despliegue
# ---------------------------------------------------------------------------
echo
echo "-- Parte 2: corrida principal de meli del ${FECHA} posterior a ${DESDE_UTC}"

principal=$(q <<SQL
WITH principales AS (
    SELECT id, platform, fecha, iniciada_at, cerrada_at, decisiones,
           row_number() OVER (PARTITION BY platform, fecha ORDER BY id) AS rn
      FROM precio_corrida
     WHERE estado = 'cerrada' AND decisiones > 0
)
SELECT id, decisiones,
       to_char(iniciada_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"')
  FROM principales
 WHERE platform = 'meli' AND fecha = '${FECHA}' AND rn = 1
   AND iniciada_at > '${DESDE_UTC}';
SQL
)
IFS='|' read -r run_id run_decisiones run_iniciada <<<"$principal"
if [ -z "${run_id:-}" ]; then
    falla "meli: aun no hay corrida principal cerrada con decisiones > 0 el ${FECHA} iniciada despues de ${DESDE_UTC}"
fi

if [ -n "${run_id:-}" ]; then
    ok "meli: corrida principal id=${run_id} cerrada, decisiones=${run_decisiones}, inicio=${run_iniciada}"

    # Total de decisiones contra max(+-10 %, +-5) de la mediana de 7 anteriores.
    base=$(q <<SQL
WITH principales AS (
    SELECT id, platform, fecha, decisiones,
           row_number() OVER (PARTITION BY platform, fecha ORDER BY id) AS rn
      FROM precio_corrida
     WHERE estado = 'cerrada' AND decisiones > 0
),
hoy AS (
    SELECT id FROM principales
     WHERE platform = 'meli' AND fecha = '${FECHA}' AND rn = 1
),
previas AS (
    SELECT decisiones FROM principales
     WHERE platform = 'meli' AND id < (SELECT id FROM hoy)
     ORDER BY id DESC LIMIT 7
)
SELECT (SELECT count(*) FROM previas),
       (SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY decisiones) FROM previas);
SQL
)
    IFS='|' read -r n_previas mediana <<<"$base"
    if [ "${n_previas:-0}" -lt 7 ]; then
        falla "meli: solo ${n_previas:-0} principales anteriores (se necesitan 7)"
    else
        tolerancia=$(awk -v m="$mediana" 'BEGIN { t = m * 0.10; if (t < 5) t = 5; printf "%.4f", t }')
        dentro=$(awk -v a="$run_decisiones" -v m="$mediana" -v t="$tolerancia" 'BEGIN {
            d = a - m; if (d < 0) d = -d;
            print (d <= t + 0.0001 ? "si" : "no")
        }')
        if [ "$dentro" = "si" ]; then
            ok "meli: ${run_decisiones} decisiones contra mediana ${mediana} de 7 principales (tolerancia ${tolerancia} = max(10 %, 5))"
        else
            falla "meli: ${run_decisiones} decisiones contra mediana ${mediana} de 7 principales; fuera de max(+-10 %, +-5) (tolerancia ${tolerancia})"
        fi
    fi

    # Desglose por resultado: evidencia, no bloquea.
    echo "   desglose por resultado (evidencia, no bloquea):"
    desglose=$(q <<SQL
SELECT resultado, count(*)
  FROM precio_decision
 WHERE corrida_id = ${run_id}
 GROUP BY resultado
 ORDER BY resultado;
SQL
)
    while IFS='|' read -r resultado actual; do
        [ -z "${resultado:-}" ] && continue
        nota "${resultado}: ${actual}"
    done <<<"$desglose"

    # Desglose por en_promocion cotejado contra v_promo_vigente: evidencia.
    echo "   en_promocion vs v_promo_vigente (evidencia, no bloquea):"
    en_prom=$(q <<SQL | tr -d '[:space:]'
SELECT count(*) FROM precio_decision
 WHERE corrida_id = ${run_id} AND motivo = 'en_promocion';
SQL
)
    vigentes=$(q <<'SQL' | tr -d '[:space:]'
SELECT count(DISTINCT externo) FROM v_promo_vigente
 WHERE platform = 'meli' AND estado IN ('activa', 'pendiente');
SQL
)
    nota "decisiones en_promocion en la corrida ${run_id}: ${en_prom}"
    nota "publicaciones de meli en v_promo_vigente ahora: ${vigentes}"
fi

echo
if [ "$FALLOS" -ne 0 ]; then
    echo "RESULTADO: FALLA (${FALLOS} hallazgo/s)"
    exit 1
fi
echo "RESULTADO: OK"
