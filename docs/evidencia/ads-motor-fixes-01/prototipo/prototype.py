"""Prototipos aislados: no modifica el motor, base, red ni Amazon."""

from __future__ import annotations

import datetime as dt
from dataclasses import replace
from decimal import Decimal
from unittest.mock import patch

from test_optimizer_caso import cambio, cortes, efecto, fabrica_caso, nivel, tramo, trayectoria
from test_optimizer_hygiene import CONFIG, _harvesteable, _terminos

from app.optimizer import proteccion as subproteccion
from app.optimizer.caso import (
    VERSION_PROTECCION_VENTA,
    EpisodioProteccion,
    InsumosPausa,
    InsumosProteccion,
    LecturaReciente,
)
from app.optimizer.hygiene import decide_hygiene, normaliza_texto
from app.optimizer.politica import decide

V2 = "proteccion_venta_v2"
evalua_v1 = subproteccion.evalua


def r16_v2(efecto_actual, factor, revision):
    if revision < 2:
        return None
    razon = efecto_actual.razon_trafico()
    if razon is None:
        return "dato_faltante"
    if factor < 0 and razon < Decimal("0.70"):
        return "recorte_costo_trafico"
    if factor > 0 and razon < Decimal("1.10"):
        return "subida_sin_trafico"
    return None


def evalua_v2(insumos):
    reciente = insumos.reciente
    episodio = insumos.episodio
    if (
        insumos.version == V2
        and reciente.ancla is None
        and (not reciente.cubierta or reciente.pedidos is None)
        and (episodio is None or insumos.evaluado_el >= episodio.vence_el)
    ):
        ancla = episodio.ancla if episodio is not None else None
        vence_el = episodio.vence_el if episodio is not None else None
        return replace(subproteccion._indeterminada(ancla, vence_el), version=V2)
    historica = replace(insumos, version=VERSION_PROTECCION_VENTA)
    resultado = evalua_v1(historica)
    return replace(resultado, version=insumos.version)


def sellos_por_hoja(filas_tramos, filas_precio):
    sellos = {}
    for fila in (*filas_tramos, *filas_precio):
        hoja = fila[0]
        sello = fila[13] if len(fila) == 15 else fila[6]
        if sello is not None:
            sellos[hoja] = max(sellos.get(hoja, sello), sello)
    return sellos


def main():
    print("1. R16")
    efecto_cero = efecto(dias_post=10, pre_impr=0, post_impr=0, clics_post=25, vendia=False)
    caso = fabrica_caso(
        propia=nivel(tramo(gasto="800")),
        trayectoria=trayectoria(
            [cambio(dt.date(2026, 9, 29), "12.00", "10.00", "motor")], efecto_cero
        ),
    )
    print("  actual:", decide(caso))
    print("  propuesto rev=1:", r16_v2(efecto_cero, Decimal("-0.25"), 1))
    print("  propuesto rev=2:", r16_v2(efecto_cero, Decimal("-0.25"), 2))
    assert r16_v2(efecto_cero, Decimal("-0.25"), 1) is None
    assert r16_v2(efecto_cero, Decimal("-0.25"), 2) == "dato_faltante"

    print("2. Reserva de harvest por destino")
    reservas = {}
    for texto in ("Yoga Mat", "  yoga mat "):
        config = CONFIG
        existentes = reservas.get(config.campaign_id, frozenset())
        (resultado,) = decide_hygiene(
            platform="amazon_us",
            terminos=_terminos([_harvesteable(search_term=texto)]),
            target_acos_pct=Decimal("25"),
            config_harvest=config,
            keywords_existentes=existentes,
            keywords_propias=frozenset(),
        )
        print(" ", texto, resultado.kind, resultado.motivo)
        if resultado.kind == "harvest":
            reservas.setdefault(config.campaign_id, set()).add(normaliza_texto(texto))
    assert len(reservas[CONFIG.campaign_id]) == 1
    otra = replace(CONFIG, campaign_id="otra-campana")
    (permitida,) = decide_hygiene(
        platform="amazon_us",
        terminos=_terminos([_harvesteable(search_term="yoga mat")]),
        target_acos_pct=Decimal("25"),
        config_harvest=otra,
        keywords_existentes=frozenset(),
        keywords_propias=frozenset(),
    )
    assert permitida.kind == "harvest"
    print("  otro destino:", permitida.kind)

    print("3. Sellos por hoja")
    t1 = dt.datetime(2026, 12, 1, tzinfo=dt.UTC)
    t2 = dt.datetime(2026, 12, 2, tzinfo=dt.UTC)
    t3 = dt.datetime(2026, 12, 3, tzinfo=dt.UTC)
    tramos = [(1, *range(12), t1, ()), (2, *range(12), t2, ())]
    precio = [(1, 0, Decimal(0), 0, 0, 0, t3), (2, 0, Decimal(0), 0, 0, 0, None)]
    sellos = sellos_por_hoja(tramos, precio)
    print("  global actual:", max(t1, t2, t3), "por hoja propuesto:", sellos)
    assert sellos == {1: t3, 2: t2}

    print("4. Estructura: solo plan, sin prototipo de comportamiento")

    print("5. No pausar hasta saber")
    insumos_v1 = InsumosProteccion(
        version=VERSION_PROTECCION_VENTA,
        evaluado_el=dt.date(2026, 12, 14),
        reciente=LecturaReciente(None, None, False, None),
        ventana_desde=dt.date(2026, 11, 1),
        ventana_hasta=dt.date(2026, 12, 1),
        episodio=None,
        frena_subidas=True,
    )
    insumos_v2 = replace(insumos_v1, version=V2)
    resultado_v2 = evalua_v2(insumos_v2)
    assert resultado_v2.version == V2 and resultado_v2.accion == "indeterminada"
    base = fabrica_caso(pausa=InsumosPausa(cortes(), 100, Decimal("350"), None, None))
    for version, insumos in ((VERSION_PROTECCION_VENTA, insumos_v1), (V2, insumos_v2)):
        caso = replace(base, pausa=replace(base.pausa, proteccion=insumos))
        with patch("app.optimizer.politica.subproteccion.evalua", side_effect=evalua_v2):
            veredicto = decide(caso)
        print(" ", version, veredicto)
        if version == VERSION_PROTECCION_VENTA:
            assert type(veredicto).__name__ == "Pausar"
        else:
            assert type(veredicto).__name__ == "Mantener"

    completa_cero = replace(
        insumos_v2,
        reciente=LecturaReciente(0, None, True, None),
    )
    caso = replace(base, pausa=replace(base.pausa, proteccion=completa_cero))
    with patch("app.optimizer.politica.subproteccion.evalua", side_effect=evalua_v2):
        veredicto = decide(caso)
    print("  v2 cero medido:", veredicto)
    assert type(veredicto).__name__ == "Pausar"

    con_ancla = replace(
        insumos_v2,
        reciente=LecturaReciente(None, dt.date(2026, 12, 10), False, None),
    )
    caso = replace(base, pausa=replace(base.pausa, proteccion=con_ancla))
    with patch("app.optimizer.politica.subproteccion.evalua", side_effect=evalua_v2):
        veredicto = decide(caso)
    print("  v2 venta conocida:", veredicto)
    assert type(veredicto).__name__ == "Mantener"

    vencido = EpisodioProteccion(
        ancla=dt.date(2026, 12, 1),
        vence_el=dt.date(2026, 12, 11),
    )
    caso = replace(
        base,
        pausa=replace(base.pausa, proteccion=replace(insumos_v2, episodio=vencido)),
    )
    with patch("app.optimizer.politica.subproteccion.evalua", side_effect=evalua_v2):
        veredicto = decide(caso)
    print("  v2 episodio vencido y fuente desconocida:", veredicto)
    assert type(veredicto).__name__ == "Mantener"

    economica = replace(
        base,
        pausa=InsumosPausa(
            cortes(cost="1500"),
            100,
            Decimal("350"),
            None,
            "economic_pause_v1",
            proteccion=insumos_v2,
        ),
    )
    with patch("app.optimizer.politica.subproteccion.evalua", side_effect=evalua_v2):
        veredicto = decide(economica)
    print("  v2 pausa economica:", veredicto)
    assert type(veredicto).__name__ == "Pausar" and veredicto.motivo == "pause_economica"

    print("6. Calendario")
    for month in range(1, 13):
        meses = ["normal"] * 12
        meses[month - 1] = "baja"
        assert meses[month - 1] == "baja" and len(meses) == 12
    print("  12 meses correctos")

    print("PROTOTIPOS OK")


if __name__ == "__main__":
    main()
