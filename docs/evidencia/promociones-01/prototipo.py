"""PROMOCIONES 01: prototipo del evaluador sobre las invitaciones reales de Mercado Libre.

Lee meli_candidatas.csv y margenes.csv (los genera extraer.sh) y aplica la cuenta de la
seccion 6.2 del diseño: ganancia por pieza con la cuenta S4 vigente, escalando lo
proporcional al precio (columna fee_variable, ISR, retencion de IVA) y dejando fijo lo que
no cambia con el precio (costo, envio, fee_fijo). Imprime cada numero que cita el diseño.

Uso: python3 -I docs/evidencia/promociones-01/prototipo.py
"""

from __future__ import annotations

import collections
import csv
import sys
from decimal import Decimal
from pathlib import Path

DIR = Path(__file__).resolve().parent
UMBRAL_CARGO_FIJO_MELI = Decimal(299)  # debajo cambia el cargo fijo y el envio: hay que recotizar
DESFASE_MAXIMO = Decimal("0.01")  # S4 con otro precio que la invitacion = cuenta vieja
UMBRAL = Decimal("0.10")  # decision 1 del diseño (propuesta)

# Registro de tipos (seccion 6.1): quien paga por defecto. Lo que no esta aqui es "desconocido".
PAGA = {
    "DEAL": "vendedor", "LIGHTNING": "vendedor", "PRICE_DISCOUNT": "vendedor", "DOD": "vendedor",
    "VOLUME": "vendedor", "SELLER_COUPON_CAMPAIGN": "vendedor", "SELLER_CAMPAIGN": "vendedor",
    "MARKETPLACE_CAMPAIGN": "compartido", "SMART": "compartido", "PRICE_MATCHING": "compartido",
}


def dec(valor: str | None) -> Decimal | None:
    return Decimal(valor) if valor not in ("", None) else None


def evaluar(tipo: str, lista: Decimal | None, precio_promo: Decimal, plataforma_pct: Decimal | None,
            m: dict | None, base_rebate: str = "bruto") -> tuple[str, dict]:
    """Devuelve (veredicto, datos). base_rebate: "bruto" = el reembolso paga comision e impuestos
    como el precio (supuesto conservador); "neto" = entra limpio."""
    paga = PAGA.get(tipo, "desconocido")
    if paga == "desconocido":
        return "sin_datos", {"motivo": f"tipo {tipo} sin regla de quien paga"}
    if paga == "compartido" and plataforma_pct is None:
        return "sin_datos", {"motivo": "co-fondeada sin porcentaje"}
    if paga == "plataforma":
        pct = (plataforma_pct if plataforma_pct is not None else Decimal(100)) / 100
    elif paga == "compartido":
        pct = plataforma_pct / 100
    else:
        pct = Decimal(0)
    if m is None or m["estado"] != "disponible" or m["precio"] is None or m["costo"] is None:
        return "sin_datos", {"motivo": "sin cuenta S4 disponible"}
    if lista is None or lista <= 0:
        return "sin_datos", {"motivo": "sin precio de lista"}
    if abs(m["precio"] - lista) / lista > DESFASE_MAXIMO:
        return "sin_datos", {"motivo": f"S4 a {m['precio']} y la invitacion a {lista}"}
    if precio_promo < UMBRAL_CARGO_FIJO_MELI:
        return "sin_datos", {"motivo": "cruza 299: recotizar"}
    proporcional = (m["fee_var"] + m["isr"] + m["ret_iva"]) / m["precio"]
    fijos = m["costo"] + m["envio"] + m["fee_fijo"]
    rebate = (lista - precio_promo) * pct
    k0 = lista * (1 - proporcional) - fijos
    if k0 <= 0:
        return "sin_datos", {"motivo": "hoy ya pierde dinero"}
    if base_rebate == "bruto":
        k1 = (precio_promo + rebate) * (1 - proporcional) - fijos
    else:
        k1 = precio_promo * (1 - proporcional) + rebate - fijos
    datos = {"k0": k0, "k1": k1, "desc": 1 - precio_promo / lista}
    if k1 <= 0:
        return "pierdes_dinero", datos
    datos["alza"] = k0 / k1 - 1
    return ("te_cuesta_poco" if datos["alza"] <= UMBRAL else "te_cuesta_mucho"), datos


def main() -> int:
    margenes = {}
    for r in csv.DictReader(open(DIR / "margenes.csv")):
        margenes[r["item"]] = {
            "estado": r["estado"],
            "sku": r["seller_sku"],
            "unid": int(r["unid_180d"] or 0),
            **{k: dec(r[k]) for k in ("precio", "fee_var", "fee_fijo", "costo", "envio", "isr", "ret_iva")},
        }
    cands = [r for r in csv.DictReader(open(DIR / "meli_candidatas.csv")) if r["item"]]
    items = {c["item"] for c in cands}
    print(f"candidatas: {len(cands)} filas, {len(items)} publicaciones")
    print(f"con cuenta S4 disponible: {sum(1 for i in items if (margenes.get(i) or {}).get('estado') == 'disponible')}")
    for tipo in sorted({c["tipo"] for c in cands}):
        maxdesc = [1 - dec(c["min"]) / dec(c["original"]) for c in cands if c["tipo"] == tipo]
        print(f"  {tipo}: descuento maximo permitido {min(maxdesc) * 100:.1f}-{max(maxdesc) * 100:.1f} %")
    for etiqueta, campo in (("sugerido por MeLi", "sugerido"), ("descuento minimo", "max")):
        print(f"\n== precio {etiqueta}")
        conteo = collections.Counter()
        filas = []
        for c in cands:
            m = margenes.get(c["item"])
            v, d = evaluar(c["tipo"], dec(c["original"]), dec(c[campo]), dec(c["meli_pct"]), m)
            conteo[(c["tipo"], v)] += 1
            if "k0" in d:
                filas.append((m["unid"], c, v, d))
        for (tipo, v), n in sorted(conteo.items()):
            print(f"  {tipo:10} {v:15} {n}")
        for tipo in sorted({c["tipo"] for _, c, _, _ in filas}):
            al = [d["alza"] for _, c, _, d in filas if c["tipo"] == tipo and "alza" in d]
            ds = [d["desc"] for _, c, _, d in filas if c["tipo"] == tipo]
            print(f"  {tipo:10} descuento {min(ds) * 100:.0f}-{max(ds) * 100:.0f} %;"
                  f" venta extra necesaria {min(al) * 100:.0f}-{max(al) * 100:.0f} %")
        print("  -- las que mas venden (180 d), con cuenta:")
        for unid, c, v, d in sorted(filas, key=lambda x: -x[0])[:8]:
            alza = f"{d['alza'] * 100:.0f} %" if "alza" in d else "-"
            print(f"  {c['tipo']:9} {margenes[c['item']]['sku'][:34]:34} unid={unid:3} lista={c['original']:>6}"
                  f" promo={Decimal(c[campo]):8.2f} desc={d['desc'] * 100:4.1f} % gana {d['k0']:7.2f} -> {d['k1']:7.2f}"
                  f"  alza necesaria {alza:>6}  {v}")
    # Sensibilidad: el DEAL al precio sugerido en la publicacion que mas vende, si fuera co-fondeado,
    # con las dos bases posibles del reembolso (supuesto sin comprobar, seccion 11 del diseño).
    top = max((c for c in cands if c["tipo"] == "DEAL" and (margenes.get(c["item"]) or {}).get("estado") == "disponible"),
              key=lambda c: margenes[c["item"]]["unid"])
    print(f"\n== si fuera co-fondeada: {margenes[top['item']]['sku']} de {top['original']} a {top['sugerido']}")
    for pct in (0, 25, 50, 75):
        for base in ("bruto", "neto"):
            v, d = evaluar("MARKETPLACE_CAMPAIGN", dec(top["original"]), dec(top["sugerido"]), Decimal(pct),
                           margenes[top["item"]], base)
            print(f"  MeLi pone {pct:2} % (reembolso {base}): gana {d['k1']:7.2f} por pieza,"
                  f" alza necesaria {d.get('alza', 0) * 100:5.1f} % -> {v}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
