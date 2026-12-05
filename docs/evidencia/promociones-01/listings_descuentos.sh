#!/usr/bin/env bash
# PROMOCIONES 01: recorre TODAS las publicaciones Amazon MX/US de `listing` con Listings Items
# (includedData=attributes, solo GET) y lista las que traen purchasable_offer.discounted_price,
# con sus fechas. Tarda unos 4 minutos. Salida: listings_descuentos.out.txt (sin CSV).
set -euo pipefail
DIR=$(cd "$(dirname "$0")" && pwd)
SKUS=$(ssh goncloud 'docker exec -i orbit-db-1 psql -U orbit_read -d orbit -X -A -t' <<'SQL' | paste -sd';' -
SELECT platform||':'||seller_sku FROM listing WHERE platform IN ('amazon_us','amazon_mx') AND seller_sku IS NOT NULL ORDER BY 1;
SQL
)
ssh goncloud "docker exec -i -e SKUS='$SKUS' orbit-app-1 sh -c 'cd /app && python -'" > "$DIR/listings_descuentos.out.txt" 2>&1 <<'PY'
import os, time, json, collections, datetime
from urllib.parse import quote
from app.spapi.client import SpapiClient, SP_API_BASE, MERCADOS, VENDEDORES_PROPIOS
c = SpapiClient(); h = {"x-amz-access-token": c._acceso()}; http = c._cliente_http()
ahora = datetime.datetime.now(datetime.UTC).isoformat()
cnt = collections.Counter()
for par in os.environ["SKUS"].split(";"):
    plat, sku = par.split(":", 1); mk = MERCADOS[plat]
    for _ in range(3):
        r = http.get(f"{SP_API_BASE}/listings/2021-08-01/items/{VENDEDORES_PROPIOS[mk]}/{quote(sku, safe='')}",
                     params={"marketplaceIds": mk, "includedData": "attributes"}, headers=h)
        if r.status_code != 429:
            break
        time.sleep(2)
    cnt[(plat, f"http{r.status_code}")] += 1
    po = (r.json().get("attributes") or {}).get("purchasable_offer") if r.status_code == 200 else None
    if "B2B" in {o.get("audience") for o in (po or [])}:
        cnt[(plat, "con_B2B")] += 1
    for o in po or []:
        for d in o.get("discounted_price") or []:
            for v in d.get("schedule") or []:
                vigente = (v.get("end_at") or "9999") > ahora
                cnt[(plat, "descuento_vigente_o_futuro" if vigente else "descuento_vencido")] += 1
                print(plat, sku, o.get("audience"), "lista", o.get("our_price"), "rebajado", v)
    time.sleep(0.25)
print("RESUMEN", ahora, dict(sorted(cnt.items())))
PY
grep RESUMEN "$DIR/listings_descuentos.out.txt"
