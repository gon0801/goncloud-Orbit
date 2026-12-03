"""Prototipo: estructura de campanas de Mercado Libre Product Ads (no es codigo de Orbit).

Modelo de ganancia por publicacion i con ACoS objetivo T:
    ventas_i(T) = V_i * (T / T0) ** e          (e = elasticidad de la venta al ACoS objetivo)
    ganancia_i(T) = ventas_i(T) * (m_i - T)     (m_i = margen de contribucion S4, sin ads)
El optimo por publicacion sale de derivar: T*_i = m_i * e / (1 + e).
=> el ACoS objetivo optimo es proporcional al margen: agrupar por margen es la forma
   natural; la pregunta es cuantos grupos y cuanto se pierde por redondear.

Para una campana que agrupa varias publicaciones con un solo T, se elige el T que maximiza
la suma de ganancias del grupo (busqueda en rejilla de 0.5 pp).
"""

from __future__ import annotations

import csv
import sys
from dataclasses import dataclass
from pathlib import Path

DIR = Path(__file__).parent
T0 = 25.0  # ACoS de referencia: entre las metas de CORE (22.2) y SCALE (28.6)
STOCK_MIN = 10
MARGEN_MIN = 25.0


@dataclass(frozen=True)
class Pub:
    item_id: str
    titulo: str
    margen: float
    peso: float  # potencial de venta relativo (V_i)
    stock: int
    con_historia: bool


def _f(x: str | None) -> float:
    return float(x) if x not in (None, "") else 0.0


def carga() -> list[Pub]:
    items = list(csv.DictReader(open(DIR / "items.csv")))
    ventas = {r["item_id"]: _f(r["ventas_63d"]) for r in csv.DictReader(open(DIR / "productos.csv"))}
    pubs = []
    for r in items:
        if not r["margen_pct"]:
            continue
        m = _f(r["margen_pct"])
        stock = int(r["stock"] or 0)
        hist = _f(r["ads_ventas"]) > 0
        # Potencial: venta por anuncios observada; sin historia, la venta total (organica)
        # con un piso igual a la mediana de las que si tienen historia / 4 (supuesto).
        peso = _f(r["ads_ventas"]) if hist else ventas.get(r["item_id"], 0.0)
        pubs.append(Pub(r["item_id"], r["titulo"], m, peso, stock, hist))
    con = sorted(p.peso for p in pubs if p.con_historia)
    piso = (con[len(con) // 2] / 4) if con else 1000.0
    return [Pub(p.item_id, p.titulo, p.margen, max(p.peso, piso), p.stock, p.con_historia) for p in pubs]


def ganancia(p: Pub, t: float, e: float) -> float:
    return p.peso * (t / T0) ** e * (p.margen - t) / 100.0


def mejor_t(grupo: list[Pub], e: float) -> tuple[float, float]:
    mejor = (0.0, float("-inf"))
    t = 5.0
    while t <= 60.0:
        g = sum(ganancia(p, t, e) for p in grupo)
        if g > mejor[1]:
            mejor = (t, g)
        t += 0.5
    return mejor


def partir(pubs: list[Pub], cortes: list[float]) -> list[list[Pub]]:
    grupos: list[list[Pub]] = [[] for _ in range(len(cortes) + 1)]
    for p in pubs:
        k = sum(1 for c in cortes if p.margen >= c)
        grupos[k].append(p)
    return [g for g in grupos if g]


def mejores_cortes(pubs: list[Pub], n_grupos: int, e: float) -> tuple[list[float], float]:
    """Cortes de margen (enteros) que maximizan la ganancia total con n grupos."""
    candidatos = sorted({int(p.margen) + 1 for p in pubs})
    if n_grupos == 1:
        return [], sum(mejor_t(pubs, e)[1] for _ in [0])
    import itertools

    mejor = ([], float("-inf"))
    for cortes in itertools.combinations(candidatos, n_grupos - 1):
        g = sum(mejor_t(gr, e)[1] for gr in partir(pubs, list(cortes)))
        if g > mejor[1]:
            mejor = (list(cortes), g)
    return mejor


def main() -> None:
    pubs = [p for p in carga() if p.stock >= STOCK_MIN and p.margen >= MARGEN_MIN]
    print(f"publicaciones elegibles (stock >= {STOCK_MIN}, margen >= {MARGEN_MIN}): {len(pubs)}")
    margenes = sorted(p.margen for p in pubs)
    print("margenes:", " ".join(f"{m:.0f}" for m in margenes))
    print()
    print("Perdida contra el optimo por publicacion (una campana por publicacion = 100 %)")
    print(f"{'e':>4} | {'T* tipico':>9} | {'1 campana':>18} | {'2 campanas':>26} | {'3 campanas':>30}")
    for e in (0.3, 0.6, 1.0, 1.5, 2.5):
        ideal = sum(ganancia(p, p.margen * e / (1 + e), e) for p in pubs)
        filas = []
        for n in (1, 2, 3):
            cortes, g = mejores_cortes(pubs, n, e)
            ts = [mejor_t(gr, e)[0] for gr in partir(pubs, cortes)]
            filas.append(f"{100 * g / ideal:5.1f}% T={'/'.join(f'{t:.1f}' for t in ts)} c={cortes}")
        print(f"{e:4.1f} | {50 * e / (1 + e):8.1f}% | " + " | ".join(filas))
    print()
    print("Una sola campana excluyendo margen < 40 (los 28-33 % fuera de anuncios):")
    for e in (0.6, 1.0, 1.5):
        ideal = sum(ganancia(p, p.margen * e / (1 + e), e) for p in pubs)
        altos = [p for p in pubs if p.margen >= 40]
        t, g = mejor_t(altos, e)
        print(f"  e={e}: {100 * g / ideal:5.1f}% del optimo (T={t:.1f})")


if __name__ == "__main__":
    sys.exit(main())
