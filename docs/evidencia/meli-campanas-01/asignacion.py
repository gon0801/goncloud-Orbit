"""Prototipo de la regla de asignacion MELI CAMPANAS 01 (no es codigo de Orbit).

Lee items.csv y altas.csv de extraer.sh y escribe asignacion.csv (no versionado) con, por
publicacion: grupo, campana destino, accion y motivo.
"""

from __future__ import annotations

import csv
from collections import Counter
from pathlib import Path

DIR = Path(__file__).parent
MARGEN_MIN, CORTE_SUBE, CORTE_BAJA, STOCK_MIN = 25.0, 40.0, 36.0, 10
VENTANA_LANZAMIENTO = 60  # dias de publicada; en Orbit saldria de date_created, aqui de la primera observacion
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


def destino(r: dict, dias: int | None) -> tuple[str, str, str]:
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
    # La regla de >= 1 venta en 90 dias es de incluir_publicacion: no saca a un anuncio que ya corre.
    # Una publicacion nueva no puede tener ventas previas: dentro de su ventana entra sin ese requisito.
    nueva = dias is not None and dias <= VENTANA_LANZAMIENTO
    if int(r["ordenes_90d"] or 0) < 1 and not corre and not nueva:
        return "sin_ventas", "sin_ventas", "sin ventas en 90 dias (regla vigente de MELI ADS 01)"
    # idle = el anuncio no esta en ninguna campana: se asigna sin "esperar".
    actual = GRUPO_ACTUAL.get(r["campana"] or "") if r["ad_status"] != "idle" else None
    g = grupo(m, actual)
    campana = MAPA[g][0]
    if r["campana"] == campana:
        accion = "se queda" if corre else "activar aqui"
    else:
        accion = "mover y activar"
    lanzamiento = f", lanzamiento dia {dias} de {VENTANA_LANZAMIENTO}" if nueva and int(r["ordenes_90d"] or 0) < 1 else ""
    return g, accion, f"margen {m:.0f} %{lanzamiento}"


def main() -> None:
    items = list(csv.DictReader(open(DIR / "items.csv")))
    filas_altas = list(csv.DictReader(open(DIR / "altas.csv")))
    # Lo observado desde el primer dia ya existia antes: su edad real se desconoce y supera la ventana.
    inicio = min(r["primera_obs"] for r in filas_altas)
    altas = {r["item_id"]: int(r["dias_desde_primera"]) for r in filas_altas if r["primera_obs"] > inicio}
    filas = []
    for r in items:
        g, accion, motivo = destino(r, altas.get(r["item_id"]))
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
    print("en lanzamiento (sin ventas aun, dentro de la ventana):", sum(1 for f in filas if "lanzamiento" in f[6]))
    sv = [f for f in filas if f[0] == "sin_ventas"]
    print(f"sin ventas 90 dias (decision aparte): {len(sv)}")


if __name__ == "__main__":
    main()
