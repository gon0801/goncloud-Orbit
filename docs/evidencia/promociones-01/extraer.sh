#!/usr/bin/env bash
# PROMOCIONES 01: sondas de SOLO LECTURA y extraccion para prototipo.py.
# Uso: bash docs/evidencia/promociones-01/extraer.sh   (desde la raiz del repo, con ssh goncloud)
#
# Hace solo GET con los clientes que Orbit ya tiene en orbit-app-1 (pase del bridge para MeLi,
# LWA para SP-API). No escribe nada en Mercado Libre, Amazon ni en la base.
# Los CSV quedan junto a este script y no se versionan (.gitignore): son datos de produccion.
# El resumen legible queda en sonda.out.txt.
set -euo pipefail
DIR=$(cd "$(dirname "$0")" && pwd)
app_py() { ssh goncloud 'docker exec -i orbit-app-1 sh -c "cd /app && python -"'; }
psql_ro() { ssh goncloud 'docker exec -i orbit-db-1 psql -U orbit_read -d orbit -X -v ON_ERROR_STOP=1 --csv'; }

# 1) Mercado Libre: promociones del vendedor y candidatas de cada una (GET /seller-promotions, app_version=v2).
app_py > "$DIR/meli_candidatas.csv" 2> "$DIR/sonda_meli.err" <<'PY'
import csv, sys
from app.meli.client import MeliCredentials, ClienteMeli
c = ClienteMeli(MeliCredentials.from_secrets_dir(), max_intentos=1)
promos = {"results": []}
offset = 0
while True:  # paginado: hoy cabe en una pagina, pero no se asume
    d, _ = c.get("/seller-promotions/users/135734858", {"app_version": "v2", "limit": 50, "offset": offset})
    promos["results"] += d.get("results") or []
    total = (d.get("paging") or {}).get("total") or 0
    offset += 50
    if offset >= total or not d.get("results"):
        break
w = csv.writer(sys.stdout)
w.writerow(["promo", "tipo", "nombre", "inicio", "fin", "limite", "item", "status", "price",
            "original", "min", "max", "sugerido", "meli_pct", "seller_pct", "stock_min", "stock_max", "ref_id"])
for p in promos.get("results") or []:
    pid, tipo = p["id"], p["type"]
    params = {"promotion_type": tipo, "app_version": "v2", "limit": 50}
    filas = 0
    while True:
        d, _ = c.get(f"/seller-promotions/promotions/{pid}/items", params)
        res = d.get("results") or []
        for r in res:
            s = r.get("stock") or {}
            w.writerow([pid, tipo, p.get("name"), p.get("start_date"), p.get("finish_date"),
                        p.get("deadline_date"), r["id"], r.get("status"), r.get("price"),
                        r.get("original_price"), r.get("min_discounted_price"),
                        r.get("max_discounted_price"), r.get("suggested_discounted_price"),
                        r.get("meli_percentage"), r.get("seller_percentage"), s.get("min"), s.get("max"),
                        r.get("ref_id")])
            filas += 1
        sa = (d.get("paging") or {}).get("searchAfter")
        if not sa or not res:
            break
        params["search_after"] = sa
    if filas == 0:
        w.writerow([pid, tipo, p.get("name"), p.get("start_date"), p.get("finish_date"),
                    p.get("deadline_date"), "", "sin_candidatas", "", "", "", "", "", "", "", "", "", ""])
PY

# 1b) Mercado Libre por publicacion activa: /seller-promotions/items/{id} (responde una LISTA) y
#     original_price del item. Universo = ultima observacion `active` de meli_publicacion_observation.
ACTIVOS=$(psql_ro <<'SQL' | tail -n +2 | paste -sd, -
SELECT item_id FROM (SELECT DISTINCT ON (item_id) item_id, estado FROM meli_publicacion_observation
 ORDER BY item_id, observed_at DESC, id DESC) x WHERE estado='active' ORDER BY 1;
SQL
)
ssh goncloud "docker exec -i -e ACTIVOS=$ACTIVOS orbit-app-1 sh -c 'cd /app && python -'" > "$DIR/meli_por_item.csv" 2>> "$DIR/sonda_meli.err" <<'PY'
import csv, os, sys
from app.meli.client import MeliCredentials, ClienteMeli
cr = MeliCredentials.from_secrets_dir(); c = ClienteMeli(cr, max_intentos=1)
h = {"Authorization": "Bearer " + cr.access_token}
w = csv.writer(sys.stdout)
w.writerow(["item", "http", "tipo", "promo", "status", "price", "original", "min", "max", "sugerido",
            "meli_pct", "seller_pct", "ref_id", "item_original_price"])
for item in os.environ["ACTIVOS"].split(","):
    r = c._client.get(f"/seller-promotions/items/{item}", params={"app_version": "v2"}, headers=h)
    it = c._client.get(f"/items/{item}", params={"attributes": "original_price"}, headers=h)
    orig = it.json().get("original_price") if it.status_code == 200 else f"http{it.status_code}"
    filas = r.json() if r.status_code == 200 else []
    if not isinstance(filas, list):
        w.writerow([item, r.status_code, "NO_ES_LISTA", "", "", "", "", "", "", "", "", "", "", orig])
        continue
    if not filas:
        w.writerow([item, r.status_code, "", "", "sin_promos", "", "", "", "", "", "", "", "", orig])
    for f in filas:
        w.writerow([item, r.status_code, f.get("type"), f.get("id"), f.get("status"), f.get("price"),
                    f.get("original_price"), f.get("min_discounted_price"), f.get("max_discounted_price"),
                    f.get("suggested_discounted_price"), f.get("meli_percentage"), f.get("seller_percentage"),
                    f.get("ref_id"), orig])
PY

# 1c) Motor de precios: cambios reales (aplicado) frente a virtuales (shadow).
psql_ro > "$DIR/precio_cambio_resumen.csv" <<'SQL'
SELECT platform, aplicado, estado, count(*) n, max(created_at) ultimo FROM precio_cambio GROUP BY 1,2,3 ORDER BY 1,2,3;
SQL

# 2) Amazon: Promotions API v2025-12-01 (solo lectura; no tiene operaciones de alta) en MX y US,
#    y el esquema de purchasable_offer.discounted_price en Listings (precio de oferta con fechas).
app_py > "$DIR/sonda_amazon.txt" 2>&1 <<'PY'
import json, time
from app.spapi.client import SpapiClient, SP_API_BASE, MERCADOS
c = SpapiClient(); h = {"x-amz-access-token": c._acceso()}; http = c._cliente_http()
todos = "PROCESSING,UPCOMING,RUNNING,EXPIRED,FAILED,CANCELLING,CANCELLED"
for plat, mk in MERCADOS.items():
    r = http.get(SP_API_BASE + "/promotions/2025-12-01/promotions",
                 params={"marketplaceIds": mk, "statuses": todos, "revision": "ANY", "limit": 50}, headers=h)
    print(f"promociones {plat}: HTTP {r.status_code} tasa={r.headers.get('x-amzn-RateLimit-Limit')} {r.text[:200]}")
    time.sleep(11)  # 0.1 rps
r = http.get(SP_API_BASE + "/definitions/2020-09-01/productTypes/STORAGE_BOX",
             params={"marketplaceIds": MERCADOS["amazon_mx"], "requirements": "LISTING_OFFER_ONLY", "locale": "es_MX"}, headers=h)
esquema = http.get(r.json()["schema"]["link"]["resource"]).json()
po = esquema["properties"]["purchasable_offer"]["items"]["properties"]
dp = po["discounted_price"]["items"]["properties"]["schedule"]["items"]
print("purchasable_offer:", sorted(po))
print("discounted_price.schedule requiere:", dp["required"])
PY

# 2b) Amazon Listings con includedData=summaries,attributes sobre 3 SKUs reales por mercado:
#     forma de purchasable_offer (lista, audiencias) y si hay discounted_price.
SKUS=$(psql_ro <<'SQL' | tail -n +2 | paste -sd';' -
SELECT platform||':'||seller_sku FROM (SELECT platform, seller_sku, row_number() OVER (PARTITION BY platform ORDER BY id) n
  FROM listing WHERE platform IN ('amazon_mx','amazon_us') AND seller_sku IS NOT NULL) x WHERE n <= 3;
SQL
)
ssh goncloud "docker exec -i -e SKUS='$SKUS' orbit-app-1 sh -c 'cd /app && python -'" >> "$DIR/sonda_amazon.txt" 2>&1 <<'PY'
import os, time
from urllib.parse import quote
from app.spapi.client import SpapiClient, SP_API_BASE, MERCADOS, VENDEDORES_PROPIOS
c = SpapiClient(); h = {"x-amz-access-token": c._acceso()}; http = c._cliente_http()
for par in os.environ["SKUS"].split(";"):
    plat, sku = par.split(":", 1)
    mk = MERCADOS[plat]
    r = http.get(f"{SP_API_BASE}/listings/2021-08-01/items/{VENDEDORES_PROPIOS[mk]}/{quote(sku, safe='')}",
                 params={"marketplaceIds": mk, "includedData": "summaries,attributes"}, headers=h)
    po = (r.json().get("attributes") or {}).get("purchasable_offer") if r.status_code == 200 else None
    forma = [(o.get("audience"), sorted(k for k in o if k not in ("marketplace_id",)), "discounted_price" in o) for o in (po or [])]
    print(f"listings {plat}: HTTP {r.status_code} entradas={len(po or [])} {forma}")
    time.sleep(1)
PY

# 3) Margen S4 vigente por publicacion MeLi (misma regla que MELI ADS 01: ultima fila S4, solo si `disponible`).
psql_ro > "$DIR/margenes.csv" <<'SQL'
WITH m AS (
  SELECT DISTINCT ON (e.listing_id) e.listing_id, e.estado, e.componentes, e.fee_variable, e.fee_fijo, e.observed_at
    FROM estimacion_escenario e
   WHERE e.platform='meli' AND e.canal='meli' AND e.formula_version='S4'
   ORDER BY e.listing_id, e.observed_at DESC, e.id DESC
), comp AS (
  SELECT m.listing_id, m.estado, m.fee_variable fee_var, m.fee_fijo, m.observed_at,
         max((c->>'importe_normalizado')::numeric) FILTER (WHERE c->>'nombre'='precio_bruto') precio,
         max((c->>'importe_normalizado')::numeric) FILTER (WHERE c->>'nombre'='costo_normalizado') costo,
         max((c->>'importe_normalizado')::numeric) FILTER (WHERE c->>'nombre'='logistica') envio,
         max((c->>'importe_normalizado')::numeric) FILTER (WHERE c->>'nombre'='isr') isr,
         max((c->>'importe_normalizado')::numeric) FILTER (WHERE c->>'nombre'='retencion_iva') ret_iva
    FROM m CROSS JOIN LATERAL jsonb_array_elements(m.componentes) c
   GROUP BY 1,2,3,4,5
), ventas AS (
  SELECT a.listing_id, sum(le.quantity) FILTER (WHERE le.event_date >= current_date-180) unid_180d
    FROM ledger_event le JOIN ledger_event_atribucion a ON a.ledger_event_id=le.id AND a.platform='meli'
   WHERE le.platform='meli' AND le.kind='sale'
   GROUP BY 1
), meta AS (
  SELECT DISTINCT ON (d.listing_id) d.listing_id, d.goal
    FROM precio_decision d WHERE d.platform='meli' AND d.goal IS NOT NULL
   ORDER BY d.listing_id, d.decision_date DESC, d.id DESC
)
SELECT l.external_id item, l.seller_sku, comp.estado, comp.observed_at, comp.precio, comp.fee_var, comp.fee_fijo,
       comp.costo, comp.envio, comp.isr, comp.ret_iva, coalesce(ventas.unid_180d,0) unid_180d, meta.goal
  FROM listing l
  LEFT JOIN comp ON comp.listing_id=l.id
  LEFT JOIN ventas ON ventas.listing_id=l.id
  LEFT JOIN meta ON meta.listing_id=l.id
 WHERE l.platform='meli';
SQL

{
  echo "== Mercado Libre: promociones y candidatas"
  python3 -I -c "
import csv, collections
f=list(csv.DictReader(open('$DIR/meli_candidatas.csv')))
p=collections.OrderedDict()
for r in f: p.setdefault((r['promo'],r['tipo'],r['nombre'],r['limite']),[]).append(r)
for (pid,t,n,lim),rs in p.items():
    c=[r for r in rs if r['item']]
    print(f'{pid} {t} \"{n}\" limite={lim or \"-\"} candidatas={len(c)} meli_pct={sorted({r[\"meli_pct\"] for r in c if r[\"meli_pct\"]}) or \"-\"}')
"
  echo "== Mercado Libre por publicacion activa"
  python3 -I -c "
import csv, collections
f=list(csv.DictReader(open('$DIR/meli_por_item.csv')))
print('publicaciones', len({r['item'] for r in f}), 'http', dict(collections.Counter(r['http'] for r in f)))
print('filas por tipo/estado', dict(collections.Counter((r['tipo'], r['status']) for r in f)))
print('con original_price no nulo', len({r['item'] for r in f if r['item_original_price'] not in ('', 'None')}))
print('ref_id en', sum(1 for r in f if r['ref_id']), 'filas; meli_pct en', sum(1 for r in f if r['meli_pct']), 'filas')
g={(r['item'],r['ref_id']) for r in csv.DictReader(open('$DIR/meli_candidatas.csv')) if r['tipo']=='LIGHTNING'}
h={(r['item'],r['ref_id']) for r in f if r['tipo']=='LIGHTNING'}
print('relampago: ref_id igual en ambas lecturas', len(g & h), 'de', len(g), '(por promocion) y', len(h), '(por publicacion)')
"
  echo "== Motor de precios (precio_cambio)"
  cat "$DIR/precio_cambio_resumen.csv"
  echo "== Amazon"
  cat "$DIR/sonda_amazon.txt"
} > "$DIR/sonda.out.txt"
cat "$DIR/sonda.out.txt"
