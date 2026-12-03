"""Mide con datos de la cuenta los numeros de la prueba para publicaciones sin ventas.

Lee diario.csv (un dia por anuncio, 2026-09-30 en adelante), items.csv y asignacion.csv de extraer.sh.
Decisiones y criterio, escritos antes de correr:
  1. Duracion: dias para que una publicacion que convierte como las que ya venden en la cuenta
     tenga 95 % de probabilidad de al menos 1 venta propia, con los clics por dia que recibe un anuncio.
  2. Cuantas pruebas: si un anuncio junto esos clics sin vender, cuantos vendieron despues.
  3. Cuantas a la vez: lugares libres bajo el tope de 30 anuncios por campana de Mercado Libre,
     y cuanto del presupuesto se llevan.
"""
from __future__ import annotations

import csv
import math
from collections import defaultdict
from pathlib import Path
from statistics import median

DIR = Path(__file__).parent
f = lambda x: float(x or 0)
dias = defaultdict(list)
for r in csv.DictReader(open(DIR / "diario.csv")):
    dias[r["item_id"]].append(r)

# 1. Conversion: clics por venta propia (direct_units) en 63 dias.
tot_c = sum(f(r["clicks"]) for v in dias.values() for r in v)
tot_u = sum(f(r["direct_units"]) for v in dias.values() for r in v)
tot_cost = sum(f(r["cost"]) for v in dias.values() for r in v)
por_ad = []
for item, v in dias.items():
    c, u = sum(f(r["clicks"]) for r in v), sum(f(r["direct_units"]) for r in v)
    if u >= 1 and c >= 30:
        por_ad.append((c / u, item, c, u))
por_ad.sort()
print(f"== 1. Conversion (63 dias, {len(dias)} anuncios)")
print(f"toda la cuenta: {tot_c:.0f} clics, {tot_u:.0f} ventas propias -> {tot_c / tot_u:.0f} clics por venta; costo por clic {tot_cost / tot_c:.2f}")
print(f"anuncios que vendieron (>= 30 clics): {len(por_ad)}; clics por venta: mediana {median(x[0] for x in por_ad):.0f}, rango {por_ad[0][0]:.0f} a {por_ad[-1][0]:.0f}")
print("   clics por venta de cada uno:", " ".join(f"{x[0]:.0f}" for x in por_ad))

# Clics y gasto por dia de un anuncio corriendo (dia con impresiones).
corriendo = [r for v in dias.values() for r in v if f(r["prints"]) > 0]
cpd = median(f(r["clicks"]) for r in corriendo)
gpd = median(f(r["cost"]) for r in corriendo)
print(f"dias corriendo: {len(corriendo)}; por dia, mediana {cpd:.0f} clics y {gpd:.0f} pesos de gasto")
cpv_med = median(x[0] for x in por_ad)
for nombre, cpv in (("mediana de las que venden", cpv_med), ("toda la cuenta", tot_c / tot_u)):
    p = 1 / cpv
    n95 = math.log(0.05) / math.log(1 - p)
    print(f"95 % de vender al menos 1 ({nombre}, 1 venta cada {cpv:.0f} clics): {n95:.0f} clics = {n95 / cpd:.0f} dias a {cpd:.0f} clics/dia, costo {n95 * tot_cost / tot_c:,.0f}")

# Comprobacion: clics acumulados (desde 2026-09-30) hasta la primera venta propia de cada anuncio que vendio.
primeras = []
for v in dias.values():
    acum = 0.0
    for r in v:
        acum += f(r["clicks"])
        if f(r["direct_units"]) > 0:
            primeras.append(acum)
            break
primeras.sort()
print("\n== Clics hasta la primera venta propia, anuncios que vendieron:", " ".join(f"{x:.0f}" for x in primeras))
print(f"   con 260 clics o menos: {sum(1 for x in primeras if x <= 260)} de {len(primeras)}")

# 2. Anuncios que juntaron N clics sin vender: cuantos vendieron despues.
print("\n== 2. Anuncios que juntaron N clics sin vender: cuantos vendieron despues")
for n in (50, 100, 150, 200):
    llegaron = despues = 0
    for v in dias.values():
        acum, vendio_antes = 0.0, False
        for k, r in enumerate(v):
            if f(r["direct_units"]) > 0 and acum < n:
                vendio_antes = True
                break
            acum += f(r["clicks"])
            if acum >= n:
                llegaron += 1
                despues += any(f(x["direct_units"]) > 0 for x in v[k + 1:])
                break
    print(f"   {n} clics sin venta: {llegaron} anuncios; vendieron despues: {despues}")

# 3. Cuantas a la vez: presupuesto que hoy queda sin gastar / gasto diario de un anuncio corriendo.
campanas = list(csv.DictReader(open(DIR / "campanas.csv")))
presupuesto = sum(f(c["budget"]) for c in campanas if c["status"] == "active")
por_dia = defaultdict(float)
for v in dias.values():
    for r in v:
        por_dia[r["metric_date"]] += f(r["cost"])
ult7 = sorted(por_dia)[-7:]
gasto7 = sum(por_dia[k] for k in ult7) / 7
print("\n== 3. Presupuesto sin gastar")
print("gasto por dia, ultimos 7:", " ".join(f"{k[5:]}:{por_dia[k]:.0f}" for k in ult7))
print(f"presupuesto diario de las campanas activas {presupuesto:.0f}; gasto promedio 7 dias {gasto7:.0f}; sin gastar {presupuesto - gasto7:.0f}"
      f" -> caben {int((presupuesto - gasto7) // gpd)} pruebas a {gpd:.0f} pesos por dia cada una")
print(f"ultimo dia ({ult7[-1]}): sin gastar {presupuesto - por_dia[ult7[-1]]:.0f} -> {int((presupuesto - por_dia[ult7[-1]]) // gpd)} pruebas")
