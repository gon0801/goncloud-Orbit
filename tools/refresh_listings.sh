#!/bin/bash
# Refresco diario del mapa publicacion -> producto de Odoo desde el bridge.
# Runbook: docs/DEPLOY.md "Ingesta de listings desde el bridge (ORBIT 06 0.2)".
#
# Sin esta corrida, `listing.product_id` se queda con el mapeo del dia en que
# alguien la corrio a mano: del 2026-09-02 al 2026-12-13 Orbit siguio con los
# NH- que el bridge ya habia pasado a SET- (321 publicaciones), con el costo
# de la charola de Najera en vez de la China.
#
# Mismo patron que tools/refresh_costos.sh: snapshot UNICO por corrida
# (mktemp, 600 en el host, 644 dentro del contenedor para el UID 10001) y
# limpieza de snapshot y laterales -wal/-shm en host y contenedor.
#
# Despliegue (server goncloud): copia en /mnt/data/appdata/orbit/refresh_listings.sh,
# cron del usuario `gon`, FUERA del bloque "# === Orbit (" para que instalar ese
# bloque no lo quite (desplegar.sh no instala este script: ver docs/DEPLOY.md):
#   30 6 * * * /usr/local/bin/cron-avisa --nombre "Publicaciones de Amazon en Orbit" --cada 24 -- /bin/bash -c '/mnt/data/appdata/orbit/refresh_listings.sh' >> /mnt/data/appdata/orbit/logs/listings.log 2>&1
# 06:30 UTC: antes de ingest:structure (06:45), unico escritor de
# ad_entity.listing_id, para que una publicacion nueva quede ligada a su anuncio
# el mismo dia; y antes de costos (08:15) y de los ciclos 09:40/09:41. Toma el
# reporte de precios del bridge de las 00:35 (el de las 06:35 llega despues).
set -euo pipefail
SNAP=$(mktemp /tmp/bridge-snapshot.XXXXXXXX.db)
limpiar() {
  rm -f "$SNAP" "$SNAP-wal" "$SNAP-shm" 2>/dev/null || true
  docker exec -u 0 orbit-app-1 rm -f "$SNAP" "$SNAP-wal" "$SNAP-shm" 2>/dev/null || true
}
trap limpiar EXIT
python3 -c "import sqlite3; src=sqlite3.connect(\"file:/mnt/data/appdata/bridge/data/bridge.db?mode=ro\", uri=True); dst=sqlite3.connect(\"$SNAP\"); src.backup(dst); dst.close(); src.close()"
docker cp "$SNAP" orbit-app-1:"$SNAP"
docker exec -u 0 orbit-app-1 chmod 644 "$SNAP"
echo "$(date -u +%FT%TZ) ingest listings"
docker exec orbit-app-1 python -m app.cli ingest listings --sqlite "$SNAP"
