#!/usr/bin/env bash
# PROMOCIONES 02 PR A: comprobacion en vivo, SOLO LECTURA.
#
# No hace POST a la API, no escribe archivos versionados y no muta la base.
# Todo pasa por `ssh` al servidor: psql corre dentro de `orbit-db-1` con el rol
# `orbit_read` (socket local, sin password por TCP), python dentro de
# `orbit-app-1` leyendo `ORBIT_DSN_READ` del propio contenedor, y curl contra
# la API por `127.0.0.1:8010`. Asi corre igual desde Windows Git Bash que
# desde goncloud.
#
# Portable a GNU y BSD: sin `head -n -1`, sin comparar un `::text` con `t` y
# con `| tr -d '[:space:]'` para limpiar la salida de psql.
#
# Uso (desde la raiz del repo, en Git Bash o en goncloud):
#   unset OPENCODE_CONFIG_CONTENT && bash docs/evidencia/promociones-02/despliegue/a.sh
#
# Variables opcionales: A_HOST=goncloud A_APP=orbit-app-1 A_DB=orbit-db-1
#   A_BASE=http://127.0.0.1:8010
#   PROMO_ACCION_ANTES=<conteo previo al despliegue>

set -uo pipefail

HOST=${A_HOST:-goncloud}
APP=${A_APP:-orbit-app-1}
DB=${A_DB:-orbit-db-1}
BASE=${A_BASE:-http://127.0.0.1:8010}
fallos=0

ok() { printf 'OK    %s\n' "$*"; }
mal() { printf 'FALLO %s\n' "$*"; fallos=$((fallos + 1)); }

# SELECT de solo lectura con `orbit_read` dentro de `orbit-db-1`: socket local,
# sin password por TCP. La consulta entra por stdin, como en b.sh y p6.sh.
psql_ro() {
    printf '%s\n' "$1" |
        ssh "$HOST" "docker exec -i $DB psql -U orbit_read -d orbit -X -A -t -v ON_ERROR_STOP=1"
}

# 1) La 0111 esta aplicada y el ledger no cambia de conteo por el despliegue.
actor=$(psql_ro "SELECT (SELECT count(*) FROM information_schema.columns WHERE table_schema = 'public' AND table_name = 'promo_accion' AND column_name = 'actor') = 1" | tr -d '[:space:]')
if [ "$actor" = "t" ]; then
    ok "0111 aplicada: promo_accion.actor existe"
else
    mal "0111 no aplicada: falta promo_accion.actor (salio '${actor}')"
fi

conteo=$(psql_ro "SELECT count(*) FROM promo_accion" | tr -d '[:space:]')
case "$conteo" in
    '' | *[!0-9]*)
        mal "promo_accion: no se pudo leer el conteo ('${conteo}')"
        ;;
    *)
        if [ -n "${PROMO_ACCION_ANTES:-}" ] && [ "$conteo" != "$PROMO_ACCION_ANTES" ]; then
            mal "promo_accion cambio de conteo: antes ${PROMO_ACCION_ANTES}, ahora ${conteo}"
        else
            ok "promo_accion: ${conteo} filas (el despliegue no escribe acciones)"
        fi
        ;;
esac

# 2) valida_tope es pura: rechaza igual a la referencia y 31 % abajo, acepta 10 %.
if ssh "$HOST" "docker exec -i $APP python -" <<'PY'
from decimal import Decimal
from app.promos.modelo import PrecioFueraDelTope, valida_tope
casos = [("100", False), ("69", False), ("90", True)]
for texto, debe_pasar in casos:
    try:
        valida_tope(Decimal(texto), Decimal("100"), "MXN", "MXN")
        paso = True
    except PrecioFueraDelTope:
        paso = False
    if paso != debe_pasar:
        raise SystemExit("tope " + texto + ": esperaba " + str(debe_pasar))
print("tope ok")
PY
then
    ok "valida_tope: rechaza 100 y 69, acepta 90 sobre 100"
else
    mal "valida_tope no se comporta como el plan"
fi

# 3) precio_de_referencia devuelve una referencia para 1 SKU de Amazon MX y
#    1 publicacion de MeLi activos (lectura con orbit_read). La DSN se lee del
#    propio contenedor y solo se cambia el host 127.0.0.1/localhost por
#    `orbit-db-1`, igual que b.sh, para no depender del DSN del shell.
if ssh "$HOST" "docker exec -i $APP python -" <<'PY'
import datetime as dt
import os
from urllib.parse import urlsplit, urlunsplit

from app.db import connect
from app.promos.referencia import SinReferencia, precio_de_referencia


def dsn_red(dsn):
    """La DSN del contenedor apunta a 127.0.0.1 (tunel del host); dentro de la
    red de docker la base es `orbit-db-1`. Solo se cambia el host."""
    partes = urlsplit(dsn)
    netloc = partes.netloc.replace("127.0.0.1", "orbit-db-1").replace("localhost", "orbit-db-1")
    return urlunsplit((partes.scheme, netloc, partes.path, partes.query, partes.fragment))


dsn = dsn_red(os.environ["ORBIT_DSN_READ"])
ahora = dt.datetime.now(dt.UTC)
with connect(dsn) as conn:
    sku = conn.execute(
        "SELECT seller_sku FROM spapi_listing_estado_observation"
        " WHERE platform = %s AND our_price IS NOT NULL"
        "   AND observed_at >= %s ORDER BY observed_at DESC LIMIT 1",
        ("amazon_mx", ahora - dt.timedelta(hours=36)),
    ).fetchone()
    item = conn.execute(
        "SELECT item_id FROM meli_publicacion_observation"
        " WHERE precio IS NOT NULL AND observed_at >= %s"
        "   AND coalesce(precio_original_estado, %s) <> %s"
        " ORDER BY observed_at DESC LIMIT 1",
        (ahora - dt.timedelta(hours=36), "ninguno", "ilegible"),
    ).fetchone()
    if sku is None:
        raise SystemExit("sin SKU de Amazon MX con our_price de 36 h")
    if item is None:
        raise SystemExit("sin publicacion de MeLi con precio de 36 h")
    valor, moneda = precio_de_referencia(conn, "amazon_mx", sku[0], ahora)
    print("amazon_mx", sku[0], valor, moneda)
    valor, moneda = precio_de_referencia(conn, "meli", item[0], ahora)
    print("meli", item[0], valor, moneda)
PY
then
    ok "precio_de_referencia responde para Amazon MX y MeLi"
else
    mal "precio_de_referencia no devolvio referencia para Amazon MX y MeLi"
fi

# 4) GET /promociones?plataforma=meli: la cabecera muestra el tope (texto fijo,
#    no depende de que hoy haya un DEAL). Si hay «Aplicar», el texto del tope
#    con importe prueba que ese formulario tiene referencia; sin ese texto es
#    AVISO (lo cubre orbit-verify), nunca un fallo que detenga el despliegue.
html_meli=$(ssh "$HOST" "curl -fsS '$BASE/promociones?plataforma=meli'") || html_meli=""
case "$html_meli" in
    *"tope de 30 %"*) ok "meli: la pantalla muestra el tope de 30 %" ;;
    *) mal "meli: falta el texto del tope de 30 %" ;;
esac
case "$html_meli" in
    *'data-accion="aplicar"'*)
        case "$html_meli" in
            *'Tope: 30 % de descuento sobre $'*) ok "meli: hay un DEAL con referencia y Aplicar" ;;
            *) printf 'AVISO meli: hay Aplicar sin formulario con referencia; lo cubre orbit-verify\n' ;;
        esac
        ;;
    *) printf 'AVISO meli: hoy no hay DEAL aplicable; lo cubre orbit-verify\n' ;;
esac
case "$html_meli" in
    *"todavía no se puede aplicar desde Orbit"*)
        case "$html_meli" in
            *promo-no-aplicable*) ok "meli: los tipos no aplicables remiten al panel" ;;
            *) mal "meli: falta la marca de los tipos no aplicables" ;;
        esac
        ;;
    *) printf 'AVISO meli: hoy no hay tipos no aplicables visibles; lo cubre orbit-verify\n' ;;
esac

# 5) GET /promociones?plataforma=amazon_mx: tope visible; las filas
#    amazon_listings apuntan a precio-rebajado/salir; los cupones remiten a
#    Seller Central.
html_amazon=$(ssh "$HOST" "curl -fsS '$BASE/promociones?plataforma=amazon_mx'") || html_amazon=""
case "$html_amazon" in
    *"tope de 30 %"*) ok "amazon_mx: la pantalla muestra el tope de 30 %" ;;
    *) mal "amazon_mx: falta el texto del tope de 30 %" ;;
esac
case "$html_amazon" in
    *'class="promo-accion-form promo-salir"'*)
        case "$html_amazon" in
            *"/amazon_mx/precio-rebajado/salir"*) ok "amazon_mx: Salir apunta a precio-rebajado/salir" ;;
            *) mal "amazon_mx: Salir sin el endpoint de precio rebajado" ;;
        esac
        ;;
    *) printf 'AVISO amazon_mx: hoy no hay filas amazon_listings; lo cubre orbit-verify\n' ;;
esac
case "$html_amazon" in
    *"Cancélala desde Seller Central."*) ok "amazon_mx: los cupones remiten a Seller Central" ;;
    *) printf 'AVISO amazon_mx: hoy no hay filas amazon_promociones; lo cubre orbit-verify\n' ;;
esac

if [ "$fallos" -gt 0 ]; then
    printf '\n%s comprobacion(es) fallaron.\n' "$fallos"
    exit 1
fi
printf '\nTodas las comprobaciones de a.sh pasaron.\n'
