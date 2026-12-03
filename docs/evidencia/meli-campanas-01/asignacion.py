"""Prototipo de la regla de asignacion (no es codigo de Orbit): publicacion -> campana."""
from __future__ import annotations
import csv, collections
from pathlib import Path

DIR = Path(__file__).parent
MARGEN_MIN, CORTE_SUBE, CORTE_BAJA, PRECIO_PREMIUM, STOCK_MIN = 25.0, 40.0, 36.0, 1200.0, 10
CAMPANAS = {  # destino -> (campana existente que se reutiliza, ROAS objetivo = 100/ACoS)
    "alto_premium": ("SCALE_ML_ARRAS", 3.5),     # ACoS 28.6 %: se queda como hoy
    "alto_accesible": ("NEW_LAUNCH_ARRAS", 3.5),  # hoy pausada, sin gasto en 63 dias: se reutiliza
    "medio": ("CORE_PROFIT_ARRAS", 5.5),          # ACoS 18 % (hoy 22.2 %)
}
GRUPO_DE = {"SCALE_ML_ARRAS": "alto", "NEW_LAUNCH_ARRAS": "alto", "CORE_PROFIT_ARRAS": None}

def f(x): return float(x) if x not in (None, "") else None

def grupo(margen: float, actual: str | None) -> str:
    """Histeresis: sube a alto con >= 40, baja a medio con < 36; entre ambos, se queda."""
    if margen >= CORTE_SUBE: return "alto"
    if margen < CORTE_BAJA: return "medio"
    return actual or ("alto" if margen >= 38 else "medio")

def destino(r: dict, precio: float | None) -> tuple[str, str]:
    m, stock = f(r["margen_pct"]), int(r["stock"] or 0)
    if r["ad_status"] == "deleted": return "fuera", "anuncio borrado"
    if m is None: return "esperar", "sin margen S4"
    if m < MARGEN_MIN: return "fuera", f"margen {m:.0f} % < 25 %"
    if r["cat_estado"] != "active" or stock < STOCK_MIN:
        return "esperar", f"sin stock suficiente ({stock})" if r["cat_estado"] in ("active", "paused") else f"publicacion {r['cat_estado']}"
    g = grupo(m, GRUPO_DE.get(r["campana"] or ""))
    if g == "medio": return "medio", f"margen {m:.0f} %"
    return ("alto_premium" if (precio or 0) >= PRECIO_PREMIUM else "alto_accesible"), f"margen {m:.0f} %, precio ${precio:,.0f}"

def main():
    it = list(csv.DictReader(open(DIR / "items.csv")))
    precio = {r["item_id"]: f(r["precio"]) for r in csv.DictReader(open(DIR / "precios.csv"))}
    filas, conteo, movs = [], collections.Counter(), collections.Counter()
    for r in it:
        d, motivo = destino(r, precio.get(r["item_id"]))
        actual = r["campana"] or f"(sin campana: {r['campaign_id']})"
        nueva = CAMPANAS[d][0] if d in CAMPANAS else d
        accion = ("se queda" if nueva == actual and r["ad_status"] == "active" else
                  "activar aqui" if nueva == actual else
                  "mover y activar" if d in CAMPANAS else d)
        conteo[d] += 1; movs[accion] += 1
        filas.append((d, actual, nueva, accion, r["item_id"], motivo, r["titulo"]))
    with open(DIR / "asignacion.csv", "w", newline="") as fh:
        w = csv.writer(fh); w.writerow(["destino", "campana_actual", "campana_nueva", "accion", "item_id", "motivo", "titulo"]); w.writerows(sorted(filas))
    print("por destino:", dict(conteo)); print("por accion:", dict(movs))
    for d in ("alto_premium", "alto_accesible", "medio"):
        g = [x for x in filas if x[0] == d]
        de = collections.Counter(x[1] for x in g)
        print(f"{d:15s} -> {CAMPANAS[d][0]:18s} ROAS {CAMPANAS[d][1]} | {len(g)} publicaciones; vienen de {dict(de)}")
    esperar = [x for x in filas if x[0] == "esperar"]
    print("esperar (vuelven al tener stock/margen):", len(esperar), collections.Counter(x[5].split(' (')[0] for x in esperar))


if __name__ == "__main__":
    main()
