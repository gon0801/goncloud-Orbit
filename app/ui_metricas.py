"""Agregados de presentacion desde la fuente del dashboard, sin nuevas consultas.

RESUMEN-ADS-02: las sumas, la cobertura y el ACoS salen de la MISMA agregacion
del Resumen (`app.dashboard_resumen`); aqui solo se formatea a la presentacion
que ya consumian las plantillas (dinero a 2 decimales, clics enteros).
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal, InvalidOperation

from app.dashboard_resumen import acos_texto, agrega_filas, roas_texto, variacion
from app.etiquetas import etiqueta as etiqueta_de
from app.formato import fecha_corta as _fecha_corta


def _dec(valor) -> Decimal | None:
    if valor is None or isinstance(valor, bool):
        return None
    try:
        dec = Decimal(str(valor))
    except (InvalidOperation, ValueError):
        return None
    return dec if dec.is_finite() else None


def _fmt_dinero(valor: Decimal | None) -> str:
    if valor is None:
        return "—"
    return f"${valor:,.2f}"


def _fmt_entero(valor: int | Decimal | None) -> str:
    if valor is None:
        return "—"
    return f"{round(Decimal(str(valor))):,}"


def _fmt_pct(valor: Decimal) -> str:
    return f"{valor:.2f} %"


def _total(filas: list[dict], campo: str) -> Decimal | None:
    valores = [Decimal(str(f[campo])) for f in filas if f.get(campo) is not None]
    return sum(valores, Decimal(0)) if valores else None


def kpis_inertes(items: list[dict]) -> dict:
    """Gasto observado separado por moneda; antiguedad desconocida explicita."""
    monedas = sorted({i["moneda"] for i in items if i.get("moneda")})
    gasto = {}
    for moneda in monedas:
        total = _total([i for i in items if i.get("moneda") == moneda], "gasto_90d")
        gasto[moneda] = f"{total:.2f}" if total is not None else None
    return {
        "hojas": len(items),
        "en_espera": sum(i.get("en_espera") is True for i in items),
        "sin_antiguedad": sum(i.get("en_espera") is None for i in items),
        "gasto": gasto,
    }


def _spark_paths(series: list[dict]) -> tuple[str, str]:
    """Rutas SVG (linea y area) para ma7.ad_revenue en viewBox 280x34."""
    n = len(series)
    if n == 0:
        return "", ""
    puntos: list[tuple[int, Decimal | None]] = [
        (i, _dec((f.get("ma7") or {}).get("ad_revenue"))) for i, f in enumerate(series)
    ]
    presentes = [v for _, v in puntos if v is not None]
    if not presentes:
        return "", ""
    max_v = max(presentes)
    ancho = Decimal("280")
    alto_util = Decimal("26")
    y_base = Decimal("30")
    segmentos: list[list[tuple[Decimal, Decimal]]] = []
    actual: list[tuple[Decimal, Decimal]] = []
    for idx, val in puntos:
        if val is None:
            if actual:
                segmentos.append(actual)
                actual = []
            continue
        x = Decimal(0) if n == 1 else (Decimal(idx) * ancho / Decimal(n - 1))
        y = y_base if max_v <= 0 else y_base - (val / max_v) * alto_util
        actual.append((x.quantize(Decimal("0.1")), y.quantize(Decimal("0.1"))))
    if actual:
        segmentos.append(actual)
    partes_linea: list[str] = []
    partes_area: list[str] = []
    for seg in segmentos:
        if len(seg) == 1:
            x0, y0 = seg[0]
            partes_linea.append(f"M{x0},{y0} L{x0},{y0}")
            continue
        trazo = " L".join(f"{x},{y}" for x, y in seg)
        partes_linea.append(f"M{trazo}")
        partes_area.append(f"M{trazo} L{seg[-1][0]},34 L{seg[0][0]},34 Z")
    return " ".join(partes_linea), " ".join(partes_area)


def _dias_gasto_sin_venta(series: list[dict]) -> list[dict]:
    salida: list[dict] = []
    for fila in series:
        cost = _dec(fila.get("cost"))
        rev = _dec(fila.get("ad_revenue"))
        if cost is not None and cost > 0 and rev is not None and rev == 0:
            salida.append(fila)
    return salida


def _dias_gasto_sin_venta_cerrados(series: list[dict]) -> tuple[list[dict], int]:
    """Dias con gasto y cero ventas que ya no pueden recibir ventas atribuidas.

    Devuelve los dias cerrados y cuantos se dejaron fuera por estar inmaduros.
    Un dia inmaduro aun puede recibir ventas, asi que no cuenta como "sin ventas".
    """
    todos = _dias_gasto_sin_venta(series)
    cerrados = [fila for fila in todos if fila.get("inmaduro") is not True]
    return cerrados, len(todos) - len(cerrados)


def _totales_filas(filas: list[dict], dias_rango: int) -> dict:
    agregado = agrega_filas(filas)
    alineado = agregado.dinero_alineado
    return {
        "cost": f"{agregado.cost:.4f}" if agregado.cost is not None else None,
        "ad_revenue": f"{agregado.ad_revenue:.4f}" if agregado.ad_revenue is not None else None,
        "clicks": agregado.clicks,
        "orders": agregado.orders,
        "acos": acos_texto(agregado.cost, agregado.ad_revenue) if alineado else None,
        "roas": roas_texto(agregado.cost, agregado.ad_revenue) if alineado else None,
        "sin_ventas": (
            agregado.ad_revenue is not None
            and agregado.ad_revenue == 0
            and agregado.dias_ad_revenue == dias_rango
        ),
        "dias_con_dato": agregado.dias_con_dato,
        "dias_cost": agregado.dias_cost,
        "dias_ad_revenue": agregado.dias_ad_revenue,
        "dias_clicks": agregado.dias_clicks,
        "dinero_alineado": alineado,
    }


def _picos_ma7(series: list[dict]) -> dict | None:
    con_cost = [
        (fila, _dec((fila.get("ma7") or {}).get("cost")))
        for fila in series
        if _dec((fila.get("ma7") or {}).get("cost")) is not None
    ]
    con_cost = [(f, v) for f, v in con_cost if v is not None and v > 0]
    if len(con_cost) < 2:
        return None
    pico_f, pico_c = max(con_cost, key=lambda par: par[1])
    ult_f, ult_c = con_cost[-1]
    if ult_c >= pico_c or pico_f.get("fecha", "") >= ult_f.get("fecha", ""):
        return None
    caida_pct = ((ult_c - pico_c) / pico_c * Decimal(100)).quantize(Decimal("0.1"))
    con_rev = [
        (fila, _dec((fila.get("ma7") or {}).get("ad_revenue")))
        for fila in series
        if _dec((fila.get("ma7") or {}).get("ad_revenue")) is not None
    ]
    pico_rf, pico_r = max(con_rev, key=lambda par: par[1]) if con_rev else (None, None)
    ult_r = _dec((ult_f.get("ma7") or {}).get("ad_revenue"))
    return {
        "pico_cost": pico_c.quantize(Decimal("0.01")),
        "fecha_pico_cost": pico_f.get("fecha"),
        "ult_cost": ult_c.quantize(Decimal("0.01")),
        "fecha_ult_cost": ult_f.get("fecha"),
        "caida_pct": caida_pct,
        "pico_rev": pico_r.quantize(Decimal("0.01")) if pico_r is not None else None,
        "fecha_pico_rev": pico_rf.get("fecha") if pico_rf else None,
        "ult_rev": ult_r.quantize(Decimal("0.01")) if ult_r is not None else None,
    }


def _estado_tarjeta(
    cost: Decimal | None,
    rev: Decimal | None,
    acos: Decimal | None,
    meta: Decimal | None,
    rev_pct: Decimal | None,
    acos_pp: Decimal | None,
    sin_ventas: bool,
    cobertura_completa: bool,
) -> tuple[str, str, str]:
    if cost is None and rev is None:
        return "Sin dato", "status-neutral", "#64748B"
    if meta is not None:
        if acos is not None and acos <= meta:
            return "Bien", "status-good", "#0F766E"
        return "Atención", "status-warn", "#D97706"
    if rev_pct is not None and acos_pp is not None:
        if rev_pct > 0 and acos_pp < 0:
            return "Bien", "status-good", "#0F766E"
        return "Atención", "status-warn", "#D97706"
    if sin_ventas or not cobertura_completa:
        return "Atención", "status-warn", "#D97706"
    return "Sin dato", "status-neutral", "#64748B"


def _delta_mini(
    delta: Decimal | None,
    previo_txt: str | None,
    sufijo: str,
    *,
    neutro: bool = False,
    motivo: str | None = None,
    dias_con_dato: int | None = None,
    dias: int | None = None,
    dias_con_dato_previos: int | None = None,
    dias_previos: int | None = None,
) -> tuple[str, str]:
    """Diferencia con el periodo anterior (o por que no se puede comparar).

    Sin delta y con cifra previa, el texto nombra el periodo incompleto con
    el conteo de la metrica de la tarjeta: «antes X, con N de M dias» si falta
    en el anterior; «este periodo tiene N de M dias; antes X» si falta en el
    actual; ambos si faltan en los dos.
    """
    if delta is not None:
        clase = "flat" if neutro else ("up" if delta > 0 else "down" if delta < 0 else "flat")
        pref = "▲ +" if delta > 0 else "▼ " if delta < 0 else ""
        return clase, f"{pref}{delta}{sufijo}"
    if previo_txt is not None:
        if motivo in ("cobertura_distinta", "cobertura_incompleta"):
            actual_incompleto = (
                dias is not None and dias_con_dato is not None and dias_con_dato < dias
            )
            previo_incompleto = (
                dias_previos is not None
                and dias_con_dato_previos is not None
                and dias_con_dato_previos < dias_previos
            )
            if actual_incompleto or previo_incompleto:
                partes: list[str] = []
                if actual_incompleto:
                    partes.append(f"este periodo tiene {dias_con_dato} de {dias} días")
                if previo_incompleto:
                    partes.append(
                        f"antes {previo_txt}, con {dias_con_dato_previos} de {dias_previos} días"
                    )
                else:
                    partes.append(f"antes {previo_txt}")
                return "flat", "; ".join(partes)
        if motivo:
            return "flat", f"antes {previo_txt} ({etiqueta_de(motivo, 'motivo_variacion')})"
        return "flat", f"antes {previo_txt}"
    if motivo:
        return "flat", etiqueta_de(motivo, "motivo_variacion")
    return "flat", "sin comparación"


def _dias_texto(cantidad: int) -> str:
    return "día" if cantidad == 1 else "días"


def _frase_tarjeta(
    *,
    bloque: Mapping,
    cost: Decimal | None,
    rev: Decimal | None,
    acos: Decimal | None,
    meta: Decimal | None,
    rev_pct: Decimal | None,
    acos_pp: Decimal | None,
    series: list[dict],
) -> str:
    moneda = bloque.get("moneda", "")
    cov = bloque.get("coverage") or {}
    if cost is None and rev is None:
        return "Sin observaciones de gasto ni ventas atribuidas en la ventana seleccionada."
    if meta is not None:
        if acos is not None and acos <= meta:
            return (
                f"ACoS en {_fmt_pct(acos)} cumple la meta configurada ({_fmt_pct(meta)}), "
                f"con {_fmt_dinero(rev)} {moneda} en ventas atribuidas."
            )
        if acos is not None:
            return (
                f"ACoS en {_fmt_pct(acos)} supera la meta configurada ({_fmt_pct(meta)}) "
                f"por {(acos - meta).quantize(Decimal('0.01'))} puntos."
            )
        if (bloque.get("totals") or {}).get("sin_ventas"):
            return f"Sin ventas atribuidas frente a la meta de {_fmt_pct(meta)}."
        return (
            f"Faltan datos de algunos días: no se puede comparar el ACoS "
            f"con la meta de {_fmt_pct(meta)}."
        )
    if rev_pct is not None and acos_pp is not None:
        if rev_pct > 0 and acos_pp < 0:
            return (
                f"Las ventas subieron +{rev_pct}% y el ACoS bajó {acos_pp} puntos "
                "respecto al periodo anterior."
            )
        if rev_pct < 0:
            dias_sv, recientes = _dias_gasto_sin_venta_cerrados(series)
            gasto_sv = sum((_dec(d.get("cost")) or Decimal(0) for d in dias_sv), Decimal(0))
            coletilla = ", sin contar los días recientes" if recientes else ""
            extra = (
                f" Hubo {len(dias_sv)} {_dias_texto(len(dias_sv))} con gasto y cero ventas "
                f"({_fmt_dinero(gasto_sv)} {moneda}){coletilla}."
                if dias_sv
                else ""
            )
            signo = "+" if acos_pp > 0 else ""
            return (
                f"Las ventas bajaron {abs(rev_pct)} % y el ACoS cambió "
                f"{signo}{acos_pp} puntos vs el periodo anterior.{extra}"
            )
        return (
            f"Las ventas subieron +{rev_pct}%, pero el ACoS subió "
            f"+{acos_pp} puntos respecto al periodo anterior."
        )
    return (
        f"Cobertura del periodo: {cov.get('dias_con_dato', 0)}/{bloque.get('dias', 0)} "
        "días con dato."
    )


def _tarjeta_canal(nombre: str, bloque: Mapping, meta_str: str | None) -> dict:
    totals = bloque.get("totals") or {}
    comp = bloque.get("comparison") or {}
    prev_totals = comp.get("totals") or {}
    var = comp.get("variacion") or {}
    cov = bloque.get("coverage") or {}
    series = list(bloque.get("series") or [])
    moneda = bloque.get("moneda", "")

    acos = _dec(totals.get("acos"))
    rev = _dec(totals.get("ad_revenue"))
    cost = _dec(totals.get("cost"))
    meta = _dec(meta_str)
    rev_pct = _dec(var.get("ad_revenue_pct"))
    cost_pct = _dec(var.get("cost_pct"))
    clicks_pct = _dec(var.get("clicks_pct"))
    acos_pp = _dec(var.get("acos_pp"))
    roas_delta = _dec(var.get("roas_delta"))
    motivos = var.get("motivo_por_metrica") or {}

    estado_texto, estado_clase, color_spark = _estado_tarjeta(
        cost,
        rev,
        acos,
        meta,
        rev_pct,
        acos_pp,
        bool(totals.get("sin_ventas")),
        cov.get("completo") is not False,
    )

    if acos_pp is None:
        motivo_acos = motivos.get("acos_pp")
        acos_delta_clase = "delta-neutral"
        acos_delta_texto = (
            etiqueta_de(motivo_acos, "motivo_variacion") if motivo_acos else "sin comparación"
        )
    elif acos_pp > 0:
        acos_delta_clase, acos_delta_texto = "delta-up-bad", f"▲ +{acos_pp} puntos"
    elif acos_pp < 0:
        acos_delta_clase, acos_delta_texto = "delta-down-good", f"▼ {acos_pp} puntos"
    else:
        acos_delta_clase, acos_delta_texto = "delta-neutral", "0.00 puntos"

    prev_rev = _dec(prev_totals.get("ad_revenue"))
    dias_actuales = bloque.get("dias") or comp.get("dias")
    dias_previos = comp.get("dias") or dias_actuales
    v_clase, v_texto = _delta_mini(
        rev_pct,
        _fmt_dinero(prev_rev) if prev_rev is not None else None,
        "%",
        motivo=motivos.get("ad_revenue_pct"),
        dias_con_dato=totals.get("dias_ad_revenue"),
        dias=dias_actuales,
        dias_con_dato_previos=prev_totals.get("dias_ad_revenue"),
        dias_previos=dias_previos,
    )
    prev_cost = _dec(prev_totals.get("cost"))
    g_clase, g_texto = _delta_mini(
        cost_pct,
        _fmt_dinero(prev_cost) if prev_cost is not None else None,
        "%",
        neutro=True,
        motivo=motivos.get("cost_pct"),
        dias_con_dato=totals.get("dias_cost"),
        dias=dias_actuales,
        dias_con_dato_previos=prev_totals.get("dias_cost"),
        dias_previos=dias_previos,
    )
    c_clase, c_texto = _delta_mini(
        clicks_pct,
        None,
        "%",
        neutro=True,
        motivo=motivos.get("clicks_pct"),
        dias_con_dato=totals.get("dias_clicks"),
        dias=dias_actuales,
        dias_con_dato_previos=prev_totals.get("dias_clicks"),
        dias_previos=dias_previos,
    )
    prev_roas = prev_totals.get("roas")
    r_clase, r_texto = _delta_mini(
        roas_delta,
        f"{prev_roas}×" if prev_roas is not None else None,
        "×",
        motivo=motivos.get("roas_delta"),
        dias_con_dato=totals.get("dias_pares"),
        dias=dias_actuales,
        dias_con_dato_previos=prev_totals.get("dias_pares"),
        dias_previos=dias_previos,
    )
    orders = totals.get("orders")
    orders_delta_texto = None if orders is None else "sin comparación"
    frase = _frase_tarjeta(
        bloque=bloque,
        cost=cost,
        rev=rev,
        acos=acos,
        meta=meta,
        rev_pct=rev_pct,
        acos_pp=acos_pp,
        series=series,
    )
    linea_svg, area_svg = _spark_paths(series)
    dias_sv, recientes_sv = _dias_gasto_sin_venta_cerrados(series)
    gasto_sv = sum((_dec(d.get("cost")) or Decimal(0) for d in dias_sv), Decimal(0))
    return {
        "nombre": nombre,
        "etiqueta": etiqueta_de(nombre, "plataforma"),
        "moneda": moneda,
        "meta_acos": meta_str,
        "estado_texto": estado_texto,
        "estado_clase": estado_clase,
        "color_spark": color_spark,
        "acos_delta_clase": acos_delta_clase,
        "acos_delta_texto": acos_delta_texto,
        "ventas_delta_clase": v_clase,
        "ventas_delta_texto": v_texto,
        "gasto_delta_clase": g_clase,
        "gasto_delta_texto": g_texto,
        "clicks_delta_clase": c_clase,
        "clicks_delta_texto": c_texto,
        "roas_delta_clase": r_clase,
        "roas_delta_texto": r_texto,
        "orders_delta_texto": orders_delta_texto,
        "spark_linea": linea_svg,
        "spark_area": area_svg,
        "frase": frase,
        "dias_gasto_sin_venta": len(dias_sv) if series else None,
        "dias_gasto_sin_venta_recientes": recientes_sv,
        "gasto_sin_venta_texto": _fmt_dinero(gasto_sv) if dias_sv else None,
    }


def _item_gasto_sin_venta(
    nombre: str, bloque: Mapping, conv_por_canal: Mapping[str, Decimal]
) -> tuple[Decimal, dict] | None:
    series = list(bloque.get("series") or [])
    dias_sv = _dias_gasto_sin_venta(series)
    if not dias_sv:
        return None
    etiqueta = etiqueta_de(nombre, "plataforma")
    moneda = bloque.get("moneda", "")
    tot = bloque.get("totals") or {}
    mad = bloque.get("maduracion") or {}
    gasto_sv = sum((_dec(d.get("cost")) or Decimal(0) for d in dias_sv), Decimal(0))
    cost_total = _dec(tot.get("cost"))
    pct_sv = (
        (gasto_sv / cost_total * Decimal(100)).quantize(Decimal("0.1"))
        if cost_total and cost_total > 0
        else Decimal(0)
    )
    evidencia = (
        f"{len(dias_sv)} de {bloque.get('dias', len(series))} días tuvieron gasto "
        f"y $0.00 en ventas atribuidas ({_fmt_dinero(gasto_sv)} {moneda}, "
        f"{pct_sv}% del gasto del periodo)."
    )
    if nombre in conv_por_canal:
        conv = conv_por_canal[nombre]
        contraste = (
            f" frente a {conv_por_canal['amazon_mx']}% en Amazon MX"
            if nombre != "amazon_mx" and "amazon_mx" in conv_por_canal
            else ""
        )
        evidencia += (
            f" La conversión clic → orden fue {conv}% "
            f"({_fmt_entero(tot.get('orders'))} órdenes / "
            f"{_fmt_entero(tot.get('clicks'))} clics){contraste}."
        )
    caveat = None
    if mad.get("aplica"):
        n_inm = sum(1 for d in dias_sv if d.get("inmaduro"))
        vent = mad.get("ventana_inmaduros") or {}
        if n_inm > 0 and vent.get("desde") and vent.get("hasta"):
            caveat = (
                f"Ojo: {n_inm} de esos {len(dias_sv)} días son del "
                f"{_fecha_corta(vent['desde'])} al {_fecha_corta(vent['hasta'])} "
                "y aún pueden cambiar; Amazon puede atribuir ventas hasta 7 días "
                "después del clic."
            )
    enlaces = (
        [
            ("Ver gasto sin venta →", f"/gasto-sin-venta?plataforma={nombre}"),
            ("Búsquedas que gastan sin vender →", f"/busquedas-sin-venta?plataforma={nombre}"),
        ]
        if nombre in ("amazon_mx", "amazon_us")
        else [("Ver campañas →", "/campanas")]
    )
    return pct_sv, {
        "canal": nombre,
        "titulo": f"Gasto sin venta en {etiqueta}",
        "evidencia": evidencia,
        "caveat": caveat,
        "enlaces": enlaces,
    }


def _item_caida_ma7(nombre: str, bloque: Mapping) -> tuple[Decimal, dict] | None:
    series = list(bloque.get("series") or [])
    picos = _picos_ma7(series)
    if picos is None or picos["caida_pct"] > Decimal("-10.0"):
        return None
    etiqueta = etiqueta_de(nombre, "plataforma")
    mad = bloque.get("maduracion") or {}
    evidencia = (
        f"La media de 7 días de gasto pasó de {_fmt_dinero(picos['pico_cost'])}/día "
        f"({_fecha_corta(picos['fecha_pico_cost'])}) a {_fmt_dinero(picos['ult_cost'])}/día "
        f"({_fecha_corta(picos['fecha_ult_cost'])}), {picos['caida_pct']}%."
    )
    if picos["pico_rev"] is not None and picos["ult_rev"] is not None:
        evidencia += (
            f" Las ventas atribuidas medias bajaron de "
            f"{_fmt_dinero(picos['pico_rev'])}/día ({_fecha_corta(picos['fecha_pico_rev'])}) "
            f"a {_fmt_dinero(picos['ult_rev'])}/día."
        )
    caveat = None
    if nombre == "meli":
        caveat = "El último día puede ajustarse entre 24 y 48 horas después del cierre."
    elif mad.get("aplica"):
        vent = mad.get("ventana_inmaduros") or {}
        if vent.get("desde") and vent.get("hasta"):
            caveat = (
                f"Las cifras del {_fecha_corta(vent['desde'])} "
                f"al {_fecha_corta(vent['hasta'])} aún pueden cambiar."
            )
    return abs(picos["caida_pct"]), {
        "canal": nombre,
        "titulo": f"Caída de gasto en {etiqueta}",
        "evidencia": evidencia,
        "caveat": caveat,
        "enlaces": [("Ver campañas →", "/campanas")],
    }


def _item_ultima_semana(nombre: str, bloque: Mapping) -> tuple[Decimal, dict] | None:
    series = list(bloque.get("series") or [])
    if len(series) < 14:
        return None
    prev7 = _totales_filas(series[-14:-7], 7)
    ult7 = _totales_filas(series[-7:], 7)
    var7 = variacion(ult7, prev7)
    c_ult, r_ult = _dec(ult7.get("cost")), _dec(ult7.get("ad_revenue"))
    c_prev, r_prev = _dec(prev7.get("cost")), _dec(prev7.get("ad_revenue"))
    if (
        c_ult is None
        or r_ult is None
        or c_prev is None
        or r_prev is None
        or (c_ult == 0 and c_prev == 0)
    ):
        return None
    etiqueta = etiqueta_de(nombre, "plataforma")
    moneda = bloque.get("moneda", "")
    mad = bloque.get("maduracion") or {}
    r_pct = _dec(var7.get("ad_revenue_pct"))
    c_pct = _dec(var7.get("cost_pct"))
    a_pp = _dec(var7.get("acos_pp"))
    r_txt = f" ({'+' if r_pct and r_pct > 0 else ''}{r_pct}%)" if r_pct is not None else ""
    c_txt = f" ({'+' if c_pct and c_pct > 0 else ''}{c_pct}%)" if c_pct is not None else ""
    acos_txt = ""
    if prev7.get("acos") is not None and ult7.get("acos") is not None:
        signo_a = "+" if a_pp and a_pp > 0 else ""
        pp_txt = f" ({signo_a}{a_pp} puntos)" if a_pp is not None else ""
        verbo = "subiendo" if (a_pp or Decimal(0)) >= 0 else "bajando"
        acos_txt = f", {verbo} el ACoS de {prev7['acos']}% a {ult7['acos']}%{pp_txt}"
    evidencia = (
        f"En los últimos 7 días ({_fecha_corta(series[-7]['fecha'])} a "
        f"{_fecha_corta(series[-1]['fecha'])}) vs "
        f"los 7 previos ({_fecha_corta(series[-14]['fecha'])} a "
        f"{_fecha_corta(series[-8]['fecha'])}), las "
        f"ventas fueron {_fmt_dinero(r_ult)} vs {_fmt_dinero(r_prev)} {moneda}"
        f"{r_txt} y el gasto {_fmt_dinero(c_ult)} vs {_fmt_dinero(c_prev)} "
        f"{moneda}{c_txt}{acos_txt}."
    )
    caveat = None
    if mad.get("aplica"):
        vent = mad.get("ventana_inmaduros") or {}
        if vent.get("desde") and vent.get("hasta"):
            caveat = (
                f"Las cifras del {_fecha_corta(vent['desde'])} al "
                f"{_fecha_corta(vent['hasta'])} aún pueden cambiar; espera unos días "
                "antes de mover mucho las pujas."
            )
    cambio_pct = abs(c_pct) if c_pct is not None else Decimal(0)
    return cambio_pct, {
        "canal": nombre,
        "titulo": f"{etiqueta}, última semana",
        "evidencia": evidencia,
        "caveat": caveat,
        "enlaces": [("Ver decisiones recientes →", "/decisiones")],
    }


def _que_revisar(canales: Mapping[str, Mapping]) -> list[dict]:
    """Construye la lista priorizada 'Que revisar' desde el contrato."""
    items_sv: list[tuple[Decimal, dict]] = []
    items_caida: list[tuple[Decimal, dict]] = []
    items_sem: list[tuple[Decimal, dict]] = []

    conv_por_canal: dict[str, Decimal] = {}
    for nombre, bloque in canales.items():
        tot = bloque.get("totals") or {}
        orders, clicks = tot.get("orders"), tot.get("clicks")
        if orders is not None and clicks is not None and clicks > 0:
            conv_por_canal[nombre] = (Decimal(orders) / Decimal(clicks) * Decimal(100)).quantize(
                Decimal("0.01")
            )

    for nombre, bloque in canales.items():
        sv = _item_gasto_sin_venta(nombre, bloque, conv_por_canal)
        if sv is not None:
            items_sv.append(sv)
        caida = _item_caida_ma7(nombre, bloque)
        if caida is not None:
            items_caida.append(caida)
        sem = _item_ultima_semana(nombre, bloque)
        if sem is not None:
            items_sem.append(sem)

    items_sv.sort(key=lambda par: par[0], reverse=True)
    items_caida.sort(key=lambda par: par[0], reverse=True)
    items_sem.sort(key=lambda par: par[0], reverse=True)

    if len(canales) == 1:
        combinados = (
            [it for _, it in items_sv] + [it for _, it in items_caida] + [it for _, it in items_sem]
        )
        return combinados[:3]

    usados: set[str] = set()
    seleccionados: list[dict] = []
    for lista in (items_sv, items_caida, items_sem):
        for _, item in lista:
            if item["canal"] not in usados:
                seleccionados.append(item)
                usados.add(item["canal"])
                break
    for lista in (items_sv, items_caida, items_sem):
        for _, item in lista:
            if len(seleccionados) < 3 and item not in seleccionados:
                seleccionados.append(item)
    return seleccionados


def vista_resumen(contrato: Mapping) -> dict:
    """Datos derivados de presentacion para resumen.html (sin SQL ni inventos)."""
    canales = contrato.get("canales") or {}
    metas = dict(contrato.get("metas_acos") or {})
    tarjetas = {
        nombre: _tarjeta_canal(nombre, bloque, metas.get(nombre))
        for nombre, bloque in canales.items()
    }
    primer_comp = next(
        (
            b.get("comparison")
            for b in canales.values()
            if isinstance(b, Mapping) and b.get("comparison")
        ),
        None,
    )
    return {
        "tarjetas": tarjetas,
        "que_revisar": _que_revisar(canales),
        "comparison_ventana": primer_comp,
    }
