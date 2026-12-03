"""Prototipo de la regla de asignacion MELI CAMPANAS 01 (no es codigo de Orbit).

Lee items.csv de extraer.sh y escribe asignacion.csv (no versionado) con, por
publicacion: grupo, campana destino, accion y motivo.
"""

from __future__ import annotations

import csv
from collections import Counter
from pathlib import Path

DIR = Path(__file__).parent
MARGEN_MIN, CORTE_SUBE, CORTE_BAJA, STOCK_MIN = 25.0, 40.0, 36.0, 10
GASTO_DIA_ANUNCIO = 38.0  # gasto mediano por dia de un anuncio que corre (prueba.out.txt)


def cupo_prueba() -> int:
    """Pruebas que paga el presupuesto sin gastar: presupuesto activo menos gasto promedio de 7 dias."""
    presupuesto = sum(float(c["budget"]) for c in csv.DictReader(open(DIR / "campanas.csv")) if c["status"] == "active")
    por_dia: dict[str, float] = {}
    for r in csv.DictReader(open(DIR / "diario.csv")):
        por_dia[r["metric_date"]] = por_dia.get(r["metric_date"], 0.0) + float(r["cost"] or 0)
    gasto7 = sum(por_dia[k] for k in sorted(por_dia)[-7:]) / 7
    return max(0, int((presupuesto - gasto7) // GASTO_DIA_ANUNCIO))
# Mapa de campanas (en Orbit viviria en config_version): grupo -> (campana, ROAS objetivo).
MAPA = {
    "alto": ("CORE_PROFIT_ARRAS", 4.5),  # ACoS 22.2 %: la meta que hoy rinde 1.56 por peso
    "medio": ("NEW_LAUNCH_ARRAS", 6.0),  # ACoS 16.7 %: se reactiva para este grupo
}
GRUPO_ACTUAL = {campana: grupo for grupo, (campana, _) in MAPA.items()}


def _f(x: str | None) -> float | None:
    return float(x) if x not in (None, "") else None


def grupo(margen: float, actual: str | None) -> str:
    """Histeresis: sube a alto con >= 40 %, baja a medio con < 36 %; entre ambos se queda."""
    if margen >= CORTE_SUBE:
        return "alto"
    if margen < CORTE_BAJA:
        return "medio"
    return actual or "medio"


def destino(r: dict) -> tuple[str, str, str]:
    """(grupo o estado, accion, motivo)."""
    m, stock = _f(r["margen_pct"]), int(r["stock"] or 0)
    if r["ad_status"] == "deleted":
        return "fuera", "fuera", "anuncio borrado"
    if m is None:
        return "esperar", "esperar", "sin margen S4 vigente"
    if m < MARGEN_MIN:
        return "fuera", "fuera", f"margen {m:.0f} % < 25 %"
    if r["cat_estado"] != "active" or stock < STOCK_MIN:
        return "esperar", "esperar", f"publicacion {r['cat_estado'] or 'sin foto'}, stock {stock}"
    corre = r["ad_status"] == "active" and r["camp_status"] == "active"
    # Sin ventas en 90 dias: entra a prueba en la campana de su margen (el cupo se reparte en main).
    prueba = int(r["ordenes_90d"] or 0) < 1 and not corre
    # idle = el anuncio no esta en ninguna campana: se asigna sin "esperar".
    actual = GRUPO_ACTUAL.get(r["campana"] or "") if r["ad_status"] != "idle" else None
    g = grupo(m, actual)
    campana = MAPA[g][0]
    if r["campana"] == campana:
        accion = "se queda" if corre else "activar aqui"
    else:
        accion = "mover y activar"
    if prueba:
        return g, "prueba", f"margen {m:.0f} %, sin ventas en 90 dias, contribucion {float(r['contrib_mxn'] or 0):.0f} por unidad"
    return g, accion, f"margen {m:.0f} %"


def main() -> None:
    items = list(csv.DictReader(open(DIR / "items.csv")))
    filas = []
    destinos = {r["item_id"]: destino(r) for r in items}
    # Cupo de prueba: las de mayor contribucion por unidad primero (lo que mas deja si vende).
    en_prueba = sorted((r for r in items if destinos[r["item_id"]][1] == "prueba"), key=lambda r: -float(r["contrib_mxn"] or 0))
    cupo = cupo_prueba()
    print(f"cupo de prueba hoy (presupuesto sin gastar / {GASTO_DIA_ANUNCIO:.0f} por dia): {cupo}")
    for k, r in enumerate(en_prueba):
        g, _, motivo = destinos[r["item_id"]]
        destinos[r["item_id"]] = (g, "entra a prueba" if k < cupo else "en fila de prueba", motivo)
    for r in items:
        g, accion, motivo = destinos[r["item_id"]]
        actual = r["campana"] or ("(sin campana)" if r["ad_status"] == "idle" else f"(fuera del listado: {r['campaign_id']})")
        filas.append((g, actual, MAPA[g][0] if g in MAPA else "-", accion, r["item_id"], r["ad_status"], motivo))
    with open(DIR / "asignacion.csv", "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["grupo", "campana_actual", "campana_nueva", "accion", "item_id", "ad_status", "motivo"])
        w.writerows(sorted(filas))
    print("por grupo/estado:", dict(Counter(f[0] for f in filas)))
    print("por accion:", dict(Counter(f[3] for f in filas)))
    for g, (campana, roas) in MAPA.items():
        sel = [f for f in filas if f[0] == g]
        print(f"{g:6s} -> {campana:18s} ROAS {roas} (ACoS {100 / roas:.1f} %) | {len(sel)} publicaciones; "
              f"vienen de {dict(Counter(f[1] for f in sel))}; acciones {dict(Counter(f[3] for f in sel))}")
    print("esperar:", dict(Counter(f[6].split(',')[0] for f in filas if f[0] == "esperar")))
    for a in ("entra a prueba", "en fila de prueba"):
        sel = [f for f in filas if f[3] == a]
        print(f"{a}: {len(sel)} por grupo {dict(Counter(f[0] for f in sel))}")


if __name__ == "__main__":
    main()
