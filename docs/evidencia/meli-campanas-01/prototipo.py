"""Prototipo MELI CAMPANAS 01 (no es codigo de Orbit). Lee los CSV de extraer.sh.

Imprime: (1) los hechos que cita el plan, cada uno calculado aqui; (2) cuanto de la
ganancia alcanzable logra 1, 2 o 3 campanas por margen, sin tope de presupuesto y con
varias formas de pesar las publicaciones; (3) lo mismo con el presupuesto topado.

Modelo por publicacion i con ACoS objetivo T (en %):
    ventas_i(T) = V_i * (T / T0) ** e      e = cuanto responde la venta al ACoS objetivo
    gasto_i(T)  = ventas_i(T) * T / 100
    ganancia_i  = ventas_i(T) * (m_i - T) / 100     m_i = margen S4 sin anuncios
Sin tope, el optimo de cada publicacion es T* = m_i * e / (1 + e).
Con tope B: max sum ganancia s.a. sum gasto <= B. Por publicacion se resuelve con un
multiplicador (lambda); por campana, con una rejilla de T por grupo.
"""

from __future__ import annotations

import csv
import itertools
from collections import Counter
from dataclasses import dataclass, replace
from pathlib import Path

DIR = Path(__file__).parent
T0 = 25.0
STOCK_MIN = 10
MARGEN_MIN = 25.0
REJILLA = [x / 2 for x in range(10, 121)]  # 5.0 .. 60.0 en pasos de 0.5
ELASTICIDADES = (0.6, 1.0, 1.5, 2.5)


def _f(x: str | None) -> float:
    return float(x) if x not in (None, "") else 0.0


def _csv(nombre: str) -> list[dict]:
    return list(csv.DictReader(open(DIR / nombre)))


@dataclass(frozen=True)
class Pub:
    item_id: str
    margen: float
    peso: float
    stock: int
    ventas_ads: float
    ventas_total: float


# --------------------------------------------------------------------------- hechos


def hechos(items: list[dict]) -> None:
    ventas63 = {r["item_id"]: _f(r["ventas_63d"]) for r in _csv("productos.csv")}
    camp = _csv("campanas.csv")
    sem = _csv("semanas.csv")
    ads = sum(_f(r["ads_ventas"]) for r in items)
    total = sum(ventas63.values())
    gastaron = [r for r in items if _f(r["cost"]) > 0]
    hold = [r for r in gastaron if r["ad_status"] == "hold"]
    print("== Hechos (63 dias, 2026-09-30 a 2026-12-01)")
    print(f"venta por anuncios {ads:,.0f} de {total:,.0f} ({100 * ads / total:.0f} %)")
    print(f"publicaciones que gastaron: {len(gastaron)} de {len(items)}; en hold hoy: {len(hold)}")
    print(f"venta por anuncios de las que estan en hold: {sum(_f(r['ads_ventas']) for r in hold):,.0f}")
    print("ultima semana:", sem[-1]["semana"], "gasto", round(_f(sem[-1]["cost"])), "publicaciones con gasto", sem[-1]["items_con_gasto"])
    for c in camp:
        dias = int(c["dias"] or 0)
        if not dias or not _f(c["cost"]):
            print(f"campana {c['nombre'] or c['campaign_id']}: {c['status']}, gasto 0 en {dias} dias")
            continue
        acos = 100 * _f(c["cost"]) / _f(c["ventas"])
        acos_d = 100 * _f(c["cost"]) / _f(c["directas"]) if _f(c["directas"]) else float("nan")
        print(f"campana {c['nombre']}: gasto/dia {_f(c['cost']) / dias:.1f} con presupuesto {_f(c['budget']):.0f}; "
              f"ACoS {acos:.1f} % (solo venta directa {acos_d:.1f} %), meta {_f(c['acos_target']):.1f} %")
    sin_camp = Counter(r["ad_status"] for r in items if not r["campana"])
    print("anuncios cuya campana no esta en el listado:", dict(sin_camp))
    # Rendimiento por peso gastado, con el margen de cada publicacion que gasto.
    print("ganancia por peso gastado (venta x margen - gasto) / gasto, por campana:")
    por_c: dict[str, list[float]] = {}
    for r in gastaron:
        if not r["margen_pct"]:
            continue
        m = _f(r["margen_pct"]) / 100
        t = por_c.setdefault(r["campana"], [0.0, 0.0, 0.0])
        t[0] += _f(r["ads_ventas"]) * m
        t[1] += _f(r["directas"]) * m
        t[2] += _f(r["cost"])
    for c, (g, gd, cost) in por_c.items():
        print(f"  {c}: {(g - cost) / cost:.2f} (solo venta directa {(gd - cost) / cost:.2f})")


# --------------------------------------------------------------------------- modelo


def carga(items: list[dict]) -> list[Pub]:
    ventas63 = {r["item_id"]: _f(r["ventas_63d"]) for r in _csv("productos.csv")}
    return [
        Pub(r["item_id"], _f(r["margen_pct"]), 0.0, int(r["stock"] or 0), _f(r["ads_ventas"]), ventas63.get(r["item_id"], 0.0))
        for r in items
        if r["margen_ok"] == "t" and r["margen_pct"]
    ]


def pesos(pubs: list[Pub], forma: str) -> list[Pub]:
    if forma == "iguales":
        return [replace(p, peso=1.0) for p in pubs]
    if forma == "observado":  # venta por anuncios, si no la total; sin piso (minimo 1 peso)
        return [replace(p, peso=max(p.ventas_ads or p.ventas_total, 1.0)) for p in pubs]
    # "piso": la de arriba con piso = mediana/4 de las que tienen historia de anuncios
    con = sorted(p.ventas_ads for p in pubs if p.ventas_ads > 0)
    piso = con[len(con) // 2] / 4 if con else 1.0
    return [replace(p, peso=max(p.ventas_ads or p.ventas_total, piso)) for p in pubs]


def ventas(p: Pub, t: float, e: float) -> float:
    return p.peso * (t / T0) ** e


def ganancia(p: Pub, t: float, e: float) -> float:
    return ventas(p, t, e) * (p.margen - t) / 100


def gasto(p: Pub, t: float, e: float) -> float:
    return ventas(p, t, e) * t / 100


def partir(pubs: list[Pub], cortes: tuple[int, ...]) -> list[list[Pub]]:
    grupos: list[list[Pub]] = [[] for _ in range(len(cortes) + 1)]
    for p in pubs:
        grupos[sum(1 for c in cortes if p.margen >= c)].append(p)
    return [g for g in grupos if g]


def mejor_sin_tope(grupos: list[list[Pub]], e: float) -> tuple[float, list[float]]:
    total, ts = 0.0, []
    for g in grupos:
        t = max(REJILLA, key=lambda t: sum(ganancia(p, t, e) for p in g))
        total += sum(ganancia(p, t, e) for p in g)
        ts.append(t)
    return total, ts


def ideal_sin_tope(pubs: list[Pub], e: float) -> float:
    return sum(ganancia(p, p.margen * e / (1 + e), e) for p in pubs)


def mejores_cortes(pubs: list[Pub], n: int, e: float, evalua) -> tuple[tuple[int, ...], float, list[float]]:
    candidatos = sorted({int(p.margen) + 1 for p in pubs})
    mejor = ((), float("-inf"), [])
    for cortes in itertools.combinations(candidatos, n - 1):
        g, ts = evalua(partir(pubs, cortes), e)
        if g > mejor[1]:
            mejor = (cortes, g, ts)
    return mejor


def con_tope(b: float):
    """Evaluador de campanas con tope de gasto total b (rejilla de T por grupo)."""

    def evalua(grupos: list[list[Pub]], e: float) -> tuple[float, list[float]]:
        tabla = [[(t, sum(ganancia(p, t, e) for p in g), sum(gasto(p, t, e) for p in g)) for t in REJILLA[::2]] for g in grupos]
        mejor = (float("-inf"), [])
        for combo in itertools.product(*tabla):
            if sum(c[2] for c in combo) <= b:
                g = sum(c[1] for c in combo)
                if g > mejor[0]:
                    mejor = (g, [c[0] for c in combo])
        return mejor

    return evalua


def ideal_con_tope(pubs: list[Pub], e: float, b: float) -> float:
    """Optimo por publicacion con tope: cada una maximiza ganancia - lambda * gasto."""

    def elige(lam: float) -> tuple[float, float]:
        g = s = 0.0
        for p in pubs:
            t = max(REJILLA, key=lambda t: ganancia(p, t, e) - lam * gasto(p, t, e))
            g += ganancia(p, t, e)
            s += gasto(p, t, e)
        return g, s

    lo, hi = 0.0, 50.0
    for _ in range(40):
        mid = (lo + hi) / 2
        if elige(mid)[1] > b:
            lo = mid
        else:
            hi = mid
    return elige(hi)[0]


def main() -> None:
    items = _csv("items.csv")
    hechos(items)
    base = carga(items)
    elegibles = [p for p in base if p.stock >= STOCK_MIN and p.margen >= MARGEN_MIN]
    print(f"\npublicaciones con margen S4 vigente: {len(base)}; elegibles hoy (stock >= {STOCK_MIN}, margen >= {MARGEN_MIN:.0f}): {len(elegibles)}")
    print("margenes elegibles:", " ".join(f"{p.margen:.0f}" for p in sorted(elegibles, key=lambda p: p.margen)))

    variantes = {
        "elegibles, peso con piso": pesos(elegibles, "piso"),
        "elegibles, pesos iguales": pesos(elegibles, "iguales"),
        "con ganadoras sin stock, peso observado": pesos([p for p in base if p.margen >= MARGEN_MIN], "observado"),
    }
    print("\n== Sin tope de presupuesto: % de la ganancia del optimo por publicacion")
    for nombre, pubs in variantes.items():
        print(f"-- {nombre} ({len(pubs)} publicaciones)")
        for e in ELASTICIDADES:
            ideal = ideal_sin_tope(pubs, e)
            fila = []
            for n in (1, 2, 3):
                cortes, g, ts = mejores_cortes(pubs, n, e, mejor_sin_tope)
                fila.append(f"{n}: {100 * g / ideal:5.1f}% T={'/'.join(f'{t:.1f}' for t in ts)} corte={list(cortes)}")
            print(f"  e={e}: " + " | ".join(fila))

    print("\n== Con tope: presupuesto = fraccion del gasto optimo sin tope de 1 campana")
    pubs = variantes["elegibles, peso con piso"]
    for e in (1.0, 1.5):
        _, ts1 = mejor_sin_tope([pubs], e)
        gasto1 = sum(gasto(p, ts1[0], e) for p in pubs)
        for frac in (0.5, 0.8):
            b = gasto1 * frac
            ideal = ideal_con_tope(pubs, e, b)
            fila = []
            for n in (1, 2):
                cortes, g, ts = mejores_cortes(pubs, n, e, con_tope(b))
                fila.append(f"{n}: {100 * g / ideal:5.1f}% T={'/'.join(f'{t:.1f}' for t in ts)} corte={list(cortes)}")
            print(f"  e={e} tope {int(frac * 100)} %: " + " | ".join(fila))


if __name__ == "__main__":
    main()
