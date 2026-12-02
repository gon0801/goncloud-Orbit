"""MELI ADS 01 (bloque M3): politica pura de propuestas.

Sin base ni red: la entrada es un `Entrada` con `Decimal` y `None`. Cada caso
apunta a una regla del diseno aprobado (seccion 3.3) y a la fila 2 de la
matriz de fallos (margen por publicacion y campana).
"""

from __future__ import annotations

import datetime as dt
from dataclasses import replace
from decimal import Decimal

import pytest

from app.meli_ads.politica import (
    Anuncio,
    Campana,
    CierreReciente,
    Entrada,
    MetricaDia,
    PropuestaAbierta,
    detectar_cierres,
    entrada_como_json,
    evaluacion_como_json,
    evaluar_meli_ads,
    margen_ponderado_ventas,
    medir_resultado_14d,
)

FIN = dt.date(2026, 11, 28)


def _dias(
    n: int = 30,
    *,
    cost: str = "10",
    ventas: str = "0",
    clics: int = 0,
    budget: str | None = None,
    fin: dt.date = FIN,
) -> tuple[MetricaDia, ...]:
    return tuple(
        MetricaDia(
            fecha=fin - dt.timedelta(days=n - 1 - indice),
            cost=Decimal(cost),
            total_amount=Decimal(ventas),
            clicks=clics,
            budget_dia=None if budget is None else Decimal(budget),
        )
        for indice in range(n)
    )


def _campana(
    campaign_id: str = "C1",
    *,
    status: str = "active",
    budget: str | None = "240",
    acos_target: str | None = "20",
    dias: tuple[MetricaDia, ...] | None = None,
) -> Campana:
    return Campana(
        campaign_id=campaign_id,
        nombre=f"Campana {campaign_id}",
        status=status,
        budget=None if budget is None else Decimal(budget),
        acos_target=None if acos_target is None else Decimal(acos_target),
        dias=_dias() if dias is None else dias,
    )


def _anuncio(
    item_id: str = "MLM1",
    *,
    campaign_id: str | None = "C1",
    ad_status: str | None = "active",
    catalogo_estado: str | None = None,
    stock: int | None = None,
    dias: tuple[MetricaDia, ...] | None = None,
    cost_30d_api: str | None = None,
    total_30d_api: str | None = None,
) -> Anuncio:
    return Anuncio(
        item_id=item_id,
        campaign_id=campaign_id,
        titulo=f"Publicacion {item_id}",
        permalink=None,
        ad_status=ad_status,
        catalogo_estado=catalogo_estado,
        stock=stock,
        dias=_dias(ventas="0") if dias is None else dias,
        cost_30d_api=None if cost_30d_api is None else Decimal(cost_30d_api),
        total_amount_30d_api=None if total_30d_api is None else Decimal(total_30d_api),
    )


def _entrada(**cambios) -> Entrada:
    base = {
        "fecha_corte": FIN,
        "modo": "shadow",
        "campanas": (),
        "anuncios": (),
        "margenes": {},
        "ordenes_90d": {},
        "margen_disponible": True,
        "catalogo_disponible": True,
        "ledger_disponible": True,
    }
    base.update(cambios)
    return Entrada(**base)


def _propuestas(entrada: Entrada) -> dict[str, object]:
    return {f"{p.tipo}:{p.entidad_id}": p for p in evaluar_meli_ads(entrada).propuestas}


def test_subir_presupuesto_sugiere_20_por_ciento_y_soporta_acos_target_none():
    ventas = "1200"
    campana = _campana(acos_target=None, dias=_dias(cost="240", ventas=ventas, budget="240"))
    entrada = _entrada(
        campanas=(campana,),
        anuncios=(_anuncio(dias=_dias(cost="240", ventas=ventas, clics=10), campaign_id="C1"),),
        margenes={"MLM1": Decimal("30")},
    )
    propuestas = _propuestas(entrada)
    propuesta = propuestas["subir_presupuesto:C1"]
    assert propuesta.valores_sugeridos == {"budget": "288", "paso_pct": "20.00"}
    assert propuesta.dinero_en_juego == Decimal("288")
    assert propuesta.snapshot_antes["acos_target"] is None


def test_subir_presupuesto_usa_el_budget_historico_de_cada_dia():
    # 190 sobre 240 (vigente) es 79 %; sobre el budget historico de 200 es 95 %.
    dias = _dias(cost="190", ventas="1200", budget="200")
    entrada = _entrada(
        campanas=(_campana(dias=dias),),
        anuncios=(_anuncio(dias=_dias(cost="190", ventas="1200")),),
        margenes={"MLM1": Decimal("30")},
    )
    propuestas = _propuestas(entrada)
    assert "subir_presupuesto:C1" in propuestas

    sin_historico = _entrada(
        campanas=(_campana(dias=_dias(cost="190", ventas="1200")),),
        anuncios=(_anuncio(dias=_dias(cost="190", ventas="1200")),),
        margenes={"MLM1": Decimal("30")},
    )
    assert "subir_presupuesto:C1" not in _propuestas(sin_historico)
    motivos = evaluar_meli_ads(sin_historico).motivos
    assert motivos["subir_presupuesto:C1"] == "no_topa_presupuesto"


def test_subir_presupuesto_se_abstiene_sin_margen_fresco_o_con_cobertura_baja():
    campana = _campana(dias=_dias(cost="240", ventas="1200", budget="240"))
    anuncio = _anuncio(dias=_dias(cost="240", ventas="1200"))

    sin_margen = _entrada(
        campanas=(campana,),
        anuncios=(anuncio,),
        margenes={"MLM1": Decimal("30")},
        margen_disponible=False,
    )
    assert "subir_presupuesto:C1" not in _propuestas(sin_margen)

    # Solo el 10 % de las ventas de la campana tiene margen conocido.
    poca_cobertura = _entrada(
        campanas=(campana,),
        anuncios=(
            anuncio,
            _anuncio("MLM2", dias=_dias(cost="0", ventas="10800")),
        ),
        margenes={"MLM1": Decimal("30")},
    )
    assert "subir_presupuesto:C1" not in _propuestas(poca_cobertura)
    assert evaluar_meli_ads(poca_cobertura).motivos["subir_presupuesto:C1"] in (
        "cobertura_margen_baja",
        "acos_sobre_margen",
    )


def test_margen_ponderado_por_ventas_no_por_numero_de_publicaciones():
    margenes = {"MLM1": Decimal("40"), "MLM2": Decimal("0")}
    anuncios = (
        _anuncio("MLM1", dias=_dias(cost="100", ventas="1000")),
        _anuncio("MLM2", dias=_dias(cost="10", ventas="100")),
    )
    margen, cobertura = margen_ponderado_ventas("C1", anuncios, margenes)
    assert margen == Decimal("36.3636")
    assert cobertura == Decimal("1.0000")


def test_pausar_fuga_exige_confirmacion_del_api_y_cobertura():
    campana = _campana()
    base = dict(cost="10", ventas="0", clics=5)  # $300 y 150 clics en 30 dias
    with_api = _entrada(
        campanas=(campana,),
        anuncios=(_anuncio(dias=_dias(**base), total_30d_api="0", cost_30d_api="300"),),
    )
    assert "pausar_fuga_30d:MLM1" in _propuestas(with_api)

    # El local dice $0 pero el API trae venta: atribucion tardia, se abstiene.
    con_venta_api = _entrada(
        campanas=(campana,),
        anuncios=(_anuncio(dias=_dias(**base), total_30d_api="250", cost_30d_api="300"),),
    )
    assert "pausar_fuga_30d:MLM1" not in _propuestas(con_venta_api)
    assert evaluar_meli_ads(con_venta_api).motivos["pausar_fuga_30d:MLM1"] == "venta_api"

    # Sin agregado del API no hay confirmacion: fail-closed.
    sin_api = _entrada(campanas=(campana,), anuncios=(_anuncio(dias=_dias(**base)),))
    assert "pausar_fuga_30d:MLM1" not in _propuestas(sin_api)

    # 24 dias observados no alcanzan la cobertura de 25.
    corta = _entrada(
        campanas=(campana,),
        anuncios=(_anuncio(dias=_dias(24, **base), total_30d_api="0", cost_30d_api="240"),),
    )
    assert "pausar_fuga_30d:MLM1" not in _propuestas(corta)


def test_ajustar_acos_de_anuncio_se_abstiene_con_desfase_de_api():
    campana = _campana()
    dias = _dias(cost="20", ventas="100")  # $600 gasto, $3,000 ventas, ACoS 20 %
    margenes = {"MLM1": Decimal("10")}  # exceso = 600 - 300 = $300

    ok = _entrada(
        campanas=(campana,),
        anuncios=(_anuncio(dias=dias, cost_30d_api="600", total_30d_api="3000"),),
        margenes=margenes,
    )
    propuesta = _propuestas(ok)["ajustar_acos_margen:MLM1"]
    assert propuesta.contexto["exceso_mxn"] == "300.0000"

    # El local difiere mas de $1 MXN del API: atribucion tardia, no se decide.
    desfase = _entrada(
        campanas=(campana,),
        anuncios=(_anuncio(dias=dias, cost_30d_api="600", total_30d_api="3005"),),
        margenes=margenes,
    )
    assert "ajustar_acos_margen:MLM1" not in _propuestas(desfase)
    assert evaluar_meli_ads(desfase).motivos["ajustar_acos_margen:MLM1"] == "desfase_api_ventas"


def test_ajustar_acos_de_campana_con_2000_y_cero_ventas_no_caduca():
    dias = _dias(cost="100", ventas="0")  # 30 x 100 = $3,000 y $0 ventas
    entrada = _entrada(campanas=(_campana(dias=dias),))
    propuesta = _propuestas(entrada)["ajustar_acos_margen:C1"]
    assert propuesta.valores_sugeridos == {"acos_target": None, "pausar": True}

    abierta = PropuestaAbierta(
        id=7,
        tipo="ajustar_acos_margen",
        nivel="campaign",
        entidad_id="C1",
        modo="shadow",
        abierta_el=dt.datetime(2026, 11, 1, tzinfo=dt.UTC),
        snapshot_antes={"acos_target": None},
        valores_sugeridos={"pausar": True},
    )
    cierres = detectar_cierres(_entrada(campanas=(_campana(dias=dias),), abiertas=(abierta,)))
    assert cierres == ()


def test_incluir_publicacion_respeta_anti_ping_pong_y_tope():
    anuncio = _anuncio(
        "MLM9",
        ad_status="paused",
        catalogo_estado="active",
        stock=12,
        dias=_dias(cost="0", ventas="0"),
    )
    base = {
        "campanas": (_campana(),),
        "anuncios": (anuncio,),
        "margenes": {"MLM9": Decimal("30")},
        "ordenes_90d": {"MLM9": 3},
    }
    assert "incluir_publicacion:MLM9" in _propuestas(_entrada(**base))

    # Pausada por fuga hace 10 dias: excluida 90 dias.
    bloqueada = _entrada(
        **base,
        cierres_recientes=(
            CierreReciente(
                tipo="pausar_fuga_30d",
                nivel="item",
                entidad_id="MLM9",
                estado="aplicada_observada",
                cerrada_el=FIN - dt.timedelta(days=10),
            ),
        ),
    )
    assert "incluir_publicacion:MLM9" not in _propuestas(bloqueada)

    # Cinco incluir abiertas ya consumieron el tope.
    abiertas = tuple(
        PropuestaAbierta(
            id=indice,
            tipo="incluir_publicacion",
            nivel="item",
            entidad_id=f"MLM{indice}",
            modo="shadow",
            abierta_el=dt.datetime(2026, 11, 1, tzinfo=dt.UTC),
        )
        for indice in range(5)
    )
    assert "incluir_publicacion:MLM9" not in _propuestas(_entrada(**base, abiertas=abiertas))

    # Sin ledger o sin catalogo frescos se abstiene.
    assert "incluir_publicacion:MLM9" not in _propuestas(_entrada(**base, ledger_disponible=False))
    sin_catalogo = _entrada(
        **{
            **base,
            "anuncios": (_anuncio("MLM9", ad_status="paused", catalogo_estado="active", stock=12),),
        },
        catalogo_disponible=False,
    )
    assert "incluir_publicacion:MLM9" not in _propuestas(sin_catalogo)


def test_ganadoras_detenidas_son_informativas_y_nunca_propuestas():
    anuncio = _anuncio(
        "MLM7",
        ad_status="hold",
        catalogo_estado="paused",
        stock=0,
        dias=_dias(cost="50", ventas="1500"),
    )
    evaluacion = evaluar_meli_ads(_entrada(anuncios=(anuncio,)))
    assert [bloqueo.causa for bloqueo in evaluacion.bloqueos] == ["sin_stock"]
    assert all(propuesta.entidad_id != "MLM7" for propuesta in evaluacion.propuestas)


def test_cierres_observan_el_efecto_y_no_caducan_por_dato_ausente():
    def abierta(tipo: str, entidad: str, *, nivel="campaign", snapshot=None):
        return PropuestaAbierta(
            id=1,
            tipo=tipo,
            nivel=nivel,
            entidad_id=entidad,
            modo="shadow",
            abierta_el=dt.datetime(2026, 11, 1, tzinfo=dt.UTC),
            snapshot_antes=snapshot or {},
        )

    # Presupuesto +10 %: aplicada_observada.
    subida = _entrada(
        campanas=(_campana(budget="288"),),
        abiertas=(abierta("subir_presupuesto", "C1", snapshot={"budget": "240"}),),
    )
    assert detectar_cierres(subida)[0].estado == "aplicada_observada"
    assert detectar_cierres(subida)[0].cierre_motivo == "presupuesto_subido"

    # Anuncio ausente de la ultima corrida ok: fuga aplicada.
    ausente = _entrada(abiertas=(abierta("pausar_fuga_30d", "MLM1", nivel="item"),))
    assert detectar_cierres(ausente)[0].cierre_motivo == "anuncio_ausente"

    # acos_target reducido >= 1 pp.
    acos = _entrada(
        campanas=(_campana(acos_target="18"),),
        abiertas=(abierta("ajustar_acos_margen", "C1", snapshot={"acos_target": "20"}),),
    )
    assert detectar_cierres(acos)[0].cierre_motivo == "acos_target_reducido"

    # Anuncio activado: incluir aplicada.
    activado = _entrada(
        campanas=(_campana(),),
        anuncios=(_anuncio("MLM9", ad_status="active"),),
        abiertas=(abierta("incluir_publicacion", "MLM9", nivel="item"),),
    )
    assert detectar_cierres(activado)[0].cierre_motivo == "anuncio_activado"

    # La condicion dejo de cumplirse: obsoleta (con margen fresco).
    dejo = _entrada(
        campanas=(_campana(dias=_dias(cost="10", ventas="100")),),
        abiertas=(abierta("subir_presupuesto", "C1", snapshot={"budget": "240"}),),
    )
    assert detectar_cierres(dejo)[0].estado == "obsoleta"

    # Sin margen fresco NO caduca nada mientras la campaña siga topando: la
    # unica dependencia que falla es el margen, no la condicion de presupuesto.
    sin_margen = _entrada(
        campanas=(_campana(dias=_dias(cost="240", ventas="1200", budget="240")),),
        margen_disponible=False,
        abiertas=(abierta("subir_presupuesto", "C1", snapshot={"budget": "240"}),),
    )
    assert detectar_cierres(sin_margen) == ()

    # Catalogo ilegible: la inclusion abierta permanece abierta.
    sin_catalogo = _entrada(
        anuncios=(_anuncio("MLM9", ad_status="paused", catalogo_estado=None),),
        catalogo_disponible=False,
        abiertas=(abierta("incluir_publicacion", "MLM9", nivel="item"),),
    )
    assert detectar_cierres(sin_catalogo) == ()


def test_cooldown_30_dias_tras_descarte_y_14_tras_aplicada():
    campana = _campana(dias=_dias(cost="240", ventas="1200", budget="240"))
    anuncio = _anuncio(dias=_dias(cost="240", ventas="1200"))
    margenes = {"MLM1": Decimal("30")}

    reciente = _entrada(
        campanas=(campana,),
        anuncios=(anuncio,),
        margenes=margenes,
        cierres_recientes=(
            CierreReciente(
                tipo="subir_presupuesto",
                nivel="campaign",
                entidad_id="C1",
                estado="descartada",
                cerrada_el=FIN - dt.timedelta(days=10),
            ),
        ),
    )
    assert "subir_presupuesto:C1" not in _propuestas(reciente)

    vieja = _entrada(
        campanas=(campana,),
        anuncios=(anuncio,),
        margenes=margenes,
        cierres_recientes=(
            CierreReciente(
                tipo="subir_presupuesto",
                nivel="campaign",
                entidad_id="C1",
                estado="descartada",
                cerrada_el=FIN - dt.timedelta(days=31),
            ),
        ),
    )
    assert "subir_presupuesto:C1" in _propuestas(vieja)


def test_medir_resultado_14d_exige_ventana_cerrada_y_excluye_el_dia_del_cierre():
    dias = tuple(
        MetricaDia(
            fecha=FIN - dt.timedelta(days=29 - indice),
            cost=Decimal("10"),
            total_amount=Decimal("100"),
            clicks=2,
        )
        for indice in range(30)
    )
    # Cierre hace 15 dias: la ventana posterior (14 dias DESPUES del cierre) ya
    # cerro y el dia del cierre no cuenta como "despues".
    medicion = medir_resultado_14d(dias, FIN - dt.timedelta(days=15), fecha_corte=FIN)
    assert medicion is not None
    assert medicion["despues"]["dias"] == 14
    assert medicion["despues"]["acos"] == "10.0000"
    assert medicion["antes"]["dias"] == 14

    # Cierre hace 12 dias: aun faltan dos fechas para cerrar la ventana. Con 11
    # dias observados NO se guarda una medicion que despues no se corrige.
    assert medir_resultado_14d(dias, FIN - dt.timedelta(days=12), fecha_corte=FIN) is None

    # Sin `fecha_corte` solo se evalua la cobertura (uso de la regla pura).
    assert medir_resultado_14d(dias, FIN - dt.timedelta(days=12)) is not None


def test_modo_invalido_y_freeze_decimal_a_texto():
    with pytest.raises(ValueError, match="modo"):
        evaluar_meli_ads(_entrada(modo="off"))
    entrada = _entrada(campanas=(_campana(budget="240"),))
    assert entrada_como_json(entrada)["campanas"][0]["budget"] == "240"
    evaluacion = evaluar_meli_ads(entrada)
    assert evaluacion_como_json(evaluacion)["politica"] == "meli_ads_v2"


def test_cooldown_usa_la_fecha_guardada_por_el_descarte():
    campana = _campana(dias=_dias(cost="240", ventas="1200", budget="240"))
    anuncio = _anuncio(dias=_dias(cost="240", ventas="1200"))
    margenes = {"MLM1": Decimal("30")}

    def cooldown(descartada_hasta: dt.date | None, cerrada_el: dt.date):
        return _entrada(
            campanas=(campana,),
            anuncios=(anuncio,),
            margenes=margenes,
            cierres_recientes=(
                CierreReciente(
                    tipo="subir_presupuesto",
                    nivel="campaign",
                    entidad_id="C1",
                    estado="descartada",
                    cerrada_el=cerrada_el,
                    descartada_hasta=descartada_hasta,
                ),
            ),
        )

    # Descartada con plazo personalizado de 120 dias: sigue bloqueada aunque
    # hayan pasado mas de 30 dias.
    assert "subir_presupuesto:C1" not in _propuestas(
        cooldown(FIN + dt.timedelta(days=80), FIN - dt.timedelta(days=40))
    )
    # Vencido el plazo guardado, vuelve a proponerse.
    assert "subir_presupuesto:C1" in _propuestas(
        cooldown(FIN - dt.timedelta(days=1), FIN - dt.timedelta(days=40))
    )
    # Sin fecha guardada (datos viejos) queda el cooldown de 30 dias.
    assert "subir_presupuesto:C1" not in _propuestas(cooldown(None, FIN - dt.timedelta(days=10)))


def test_incluir_abierta_caduca_si_pierde_stock_o_margen():
    def abierta() -> PropuestaAbierta:
        return PropuestaAbierta(
            id=3,
            tipo="incluir_publicacion",
            nivel="item",
            entidad_id="MLM9",
            modo="shadow",
            abierta_el=dt.datetime(2026, 11, 1, tzinfo=dt.UTC),
        )

    base = {
        "margenes": {"MLM9": Decimal("30")},
        "ordenes_90d": {"MLM9": 3},
        "abiertas": (abierta(),),
    }
    # El stock cayo por debajo del minimo: la propuesta ya no aplica y deja de
    # ocupar el cupo de cinco.
    sin_stock = _entrada(
        **base,
        anuncios=(_anuncio("MLM9", ad_status="paused", catalogo_estado="active", stock=3),),
    )
    cierres = detectar_cierres(sin_stock)
    assert [(c.estado, c.cierre_motivo) for c in cierres] == [
        ("obsoleta", "condicion_ya_no_se_cumple")
    ]

    # El margen de la publicacion desaparecio: NO se puede reevaluar, no caduca.
    sin_margen = _entrada(
        **{**base, "margenes": {}},
        anuncios=(_anuncio("MLM9", ad_status="paused", catalogo_estado="active", stock=20),),
    )
    assert detectar_cierres(sin_margen) == ()


def test_cobertura_de_margen_de_campana_usa_las_ventas_totales():
    """Un anuncio retirado no puede inflar la cobertura (sus ventas cuentan)."""
    campana = _campana(dias=_dias(cost="240", ventas="1200", budget="240"))
    # El anuncio vivo solo aporta $1,000 de las $36,000 que vendio la campana.
    poco = tuple(
        MetricaDia(
            fecha=FIN - dt.timedelta(days=29 - indice),
            cost=Decimal("0"),
            total_amount=Decimal("1000" if indice == 0 else "0"),
            clicks=1,
        )
        for indice in range(30)
    )
    anuncio = _anuncio(dias=poco)
    entrada = _entrada(campanas=(campana,), anuncios=(anuncio,), margenes={"MLM1": Decimal("30")})
    assert "subir_presupuesto:C1" not in _propuestas(entrada)
    assert evaluar_meli_ads(entrada).motivos["subir_presupuesto:C1"] == "cobertura_margen_baja"


def test_ultimos_siete_dias_del_tope_son_calendario():
    """Huecos recientes no dejan que topes viejos justifiquen un aumento."""
    topped = _dias(25, cost="240", ventas="1200", budget="240", fin=FIN - dt.timedelta(days=5))
    hueco = tuple(
        MetricaDia(fecha=FIN - dt.timedelta(days=4) + dt.timedelta(days=indice))
        for indice in range(5)
    )
    entrada = _entrada(
        campanas=(_campana(dias=topped + hueco),),
        anuncios=(_anuncio(dias=_dias(30, cost="240", ventas="1200")),),
        margenes={"MLM1": Decimal("30")},
    )
    assert "subir_presupuesto:C1" not in _propuestas(entrada)
    # Con cinco dias sin dato la semana no se puede juzgar: no se abre nada y
    # el motivo es indeterminado (no un rechazo probado).
    assert evaluar_meli_ads(entrada).motivos["subir_presupuesto:C1"] == "semana_incompleta"

    # Semana completa por debajo del minimo: rechazo normal por cobertura.
    completa = _dias(30, cost="10", ventas="1200", budget="240")
    sin_topes = _entrada(
        campanas=(_campana(dias=completa),),
        anuncios=(_anuncio(dias=_dias(30, cost="240", ventas="1200")),),
        margenes={"MLM1": Decimal("30")},
    )
    assert "subir_presupuesto:C1" not in _propuestas(sin_topes)
    assert evaluar_meli_ads(sin_topes).motivos["subir_presupuesto:C1"] == "no_topa_presupuesto"


def test_cierre_no_caduca_cuando_no_se_puede_reevaluar():
    """Abstenciones por dato faltante no son condiciones incumplidas."""
    abierta = PropuestaAbierta(
        id=5,
        tipo="ajustar_acos_margen",
        nivel="item",
        entidad_id="MLM1",
        modo="shadow",
        abierta_el=dt.datetime(2026, 11, 1, tzinfo=dt.UTC),
        snapshot_antes={"margen_pct": "10"},
    )
    # Margen global fresco, pero la publicacion no tiene margen propio.
    sin_margen_item = _entrada(
        campanas=(_campana(),),
        anuncios=(_anuncio("MLM1", dias=_dias(cost="20", ventas="100")),),
        margenes={},
        abiertas=(abierta,),
    )
    assert detectar_cierres(sin_margen_item) == ()

    # Cobertura insuficiente tampoco caduca una propuesta de presupuesto.
    subir = PropuestaAbierta(
        id=6,
        tipo="subir_presupuesto",
        nivel="campaign",
        entidad_id="C1",
        modo="shadow",
        abierta_el=dt.datetime(2026, 11, 1, tzinfo=dt.UTC),
        snapshot_antes={"budget": "240"},
    )
    poca_cobertura = _entrada(
        campanas=(_campana(dias=_dias(10, cost="240", ventas="1200", budget="240")),),
        abiertas=(subir,),
    )
    assert detectar_cierres(poca_cobertura) == ()

    # Una condicion realmente falsa si caduca.
    dejo = _entrada(
        campanas=(_campana(dias=_dias(cost="10", ventas="100")),),
        abiertas=(subir,),
    )
    assert [c.estado for c in detectar_cierres(dejo)] == ["obsoleta"]


def test_reactivacion_no_escapa_del_bloqueo_de_la_pausa_del_mismo_ciclo():
    """El cierre de fuga de ESTA corrida ya bloquea la inclusion de 90 dias."""
    abierta = PropuestaAbierta(
        id=21,
        tipo="pausar_fuga_30d",
        nivel="item",
        entidad_id="MLM1",
        modo="shadow",
        abierta_el=dt.datetime(2026, 11, 1, tzinfo=dt.UTC),
    )
    anuncio = _anuncio(
        "MLM1",
        ad_status="idle",
        catalogo_estado="active",
        stock=20,
        dias=_dias(cost="0", ventas="0"),
    )
    entrada = _entrada(
        campanas=(_campana(),),
        anuncios=(anuncio,),
        margenes={"MLM1": Decimal("30")},
        ordenes_90d={"MLM1": 3},
        abiertas=(abierta,),
    )
    evaluacion = evaluar_meli_ads(entrada)
    assert [(c.estado, c.cierre_motivo) for c in evaluacion.cierres] == [
        ("aplicada_observada", "anuncio_retirado")
    ]
    assert "incluir_publicacion:MLM1" not in {
        f"{p.tipo}:{p.entidad_id}" for p in evaluacion.propuestas
    }


def test_fuga_aplicada_con_idle_deleted_y_sin_estado():
    """El diseno cierra la fuga como aplicada con None/idle/paused/deleted."""
    for estado in ("idle", "deleted", "paused", "hold", None):
        abierta = PropuestaAbierta(
            id=11,
            tipo="pausar_fuga_30d",
            nivel="item",
            entidad_id="MLM1",
            modo="shadow",
            abierta_el=dt.datetime(2026, 11, 1, tzinfo=dt.UTC),
        )
        anuncio = _anuncio("MLM1", ad_status=estado, dias=_dias(cost="10", ventas="0"))
        entrada = _entrada(campanas=(_campana(),), anuncios=(anuncio,), abiertas=(abierta,))
        cierres = detectar_cierres(entrada)
        assert [(c.estado, c.cierre_motivo) for c in cierres] == [
            ("aplicada_observada", "anuncio_retirado")
        ], estado

    # El ajuste de ACoS de un anuncio tambien observa el retiro.
    for estado in ("idle", "deleted", "paused", None):
        abierta = PropuestaAbierta(
            id=12,
            tipo="ajustar_acos_margen",
            nivel="item",
            entidad_id="MLM1",
            modo="shadow",
            abierta_el=dt.datetime(2026, 11, 1, tzinfo=dt.UTC),
        )
        anuncio = _anuncio("MLM1", ad_status=estado, dias=_dias(cost="20", ventas="100"))
        entrada = _entrada(campanas=(_campana(),), anuncios=(anuncio,), abiertas=(abierta,))
        assert [c.cierre_motivo for c in detectar_cierres(entrada)] == ["anuncio_retirado"], estado


def test_tope_de_inclusion_prioriza_por_impacto_y_es_determinista():
    """Con mas de cinco candidatas, entran las de mayor contribucion estimada."""
    anuncios = tuple(
        _anuncio(
            f"MLM{indice}",
            ad_status="paused",
            catalogo_estado="active",
            stock=20,
            dias=_dias(cost="0", ventas="0"),
        )
        for indice in range(1, 8)
    )
    # Impacto = margen x ordenes; MLM7 es el mayor y MLM1 el menor.
    margenes = {f"MLM{indice}": Decimal("30") + Decimal(indice) for indice in range(1, 8)}
    ordenes = {f"MLM{indice}": indice for indice in range(1, 8)}

    def abiertas(primera: Entrada) -> list[str]:
        return [
            propuesta.entidad_id
            for propuesta in evaluar_meli_ads(primera).propuestas
            if propuesta.tipo == "incluir_publicacion"
        ]

    campanas = (_campana(),)
    entrada = _entrada(campanas=campanas, anuncios=anuncios, margenes=margenes, ordenes_90d=ordenes)
    seleccion = abiertas(entrada)
    assert len(seleccion) == 5
    assert set(seleccion) == {"MLM7", "MLM6", "MLM5", "MLM4", "MLM3"}
    # Determinista aunque la foto llegue en otro orden.
    assert (
        abiertas(
            _entrada(
                campanas=campanas,
                anuncios=tuple(reversed(anuncios)),
                margenes=margenes,
                ordenes_90d=ordenes,
            )
        )
        == seleccion
    )

    # Dos cupos ya ocupados dejan solo tres.
    dos_abiertas = tuple(
        PropuestaAbierta(
            id=indice,
            tipo="incluir_publicacion",
            nivel="item",
            entidad_id=f"MLM{indice}",
            modo="shadow",
            abierta_el=dt.datetime(2026, 11, 1, tzinfo=dt.UTC),
            snapshot_antes={"campaign_id": "C1"},
            valores_sugeridos={"ad_status": "active", "campaign_id": "C1"},
        )
        for indice in (1, 2)
    )
    con_cupos = _entrada(
        campanas=campanas,
        anuncios=anuncios,
        margenes=margenes,
        ordenes_90d=ordenes,
        abiertas=dos_abiertas,
    )
    assert set(abiertas(con_cupos)) == {"MLM7", "MLM6", "MLM5"}


def test_prioridad_por_contribucion_monetaria_no_por_porcentaje():
    """El orden del cupo usa pesos aportados (contribucion x pedidos)."""
    anuncios = tuple(
        _anuncio(
            item,
            ad_status="paused",
            catalogo_estado="active",
            stock=20,
            dias=_dias(cost="0", ventas="0"),
        )
        for item in ("MLMA", "MLMB")
    )
    margenes = {"MLMA": Decimal("40"), "MLMB": Decimal("30")}
    ordenes = {"MLMA": 10, "MLMB": 10}
    contribuciones = {"MLMA": Decimal("100"), "MLMB": Decimal("1000")}

    entrada = _entrada(
        campanas=(_campana(),),
        anuncios=anuncios,
        margenes=margenes,
        ordenes_90d=ordenes,
        contribuciones_mxn=contribuciones,
        abiertas=(
            # Cuatro cupos ya usados: queda UNO para estas dos candidatas.
            *(
                PropuestaAbierta(
                    id=indice,
                    tipo="incluir_publicacion",
                    nivel="item",
                    entidad_id=f"OTRO{indice}",
                    modo="shadow",
                    abierta_el=dt.datetime(2026, 11, 1, tzinfo=dt.UTC),
                )
                for indice in range(4)
            ),
        ),
    )
    seleccion = [
        propuesta.entidad_id
        for propuesta in evaluar_meli_ads(entrada).propuestas
        if propuesta.tipo == "incluir_publicacion"
    ]
    # MLMA tiene el mayor porcentaje (40 %), pero MLMB aporta mas pesos.
    assert seleccion == ["MLMB"]


def test_rechazo_definitivo_gana_sobre_dato_faltante():
    """Un requisito comprobado como falso cierra aunque falte otro dato."""
    abierta_subir = PropuestaAbierta(
        id=30,
        tipo="subir_presupuesto",
        nivel="campaign",
        entidad_id="C1",
        modo="shadow",
        abierta_el=dt.datetime(2026, 11, 1, tzinfo=dt.UTC),
        snapshot_antes={"budget": "240"},
    )
    topped = [
        MetricaDia(
            fecha=FIN - dt.timedelta(days=indice),
            cost=Decimal("240"),
            total_amount=Decimal("650"),
            clicks=10,
            budget_dia=Decimal("240"),
        )
        for indice in range(7, 29)
    ]
    semana = [
        MetricaDia(
            fecha=FIN - dt.timedelta(days=indice),
            cost=Decimal("240"),
            total_amount=Decimal("650"),
            clicks=10,
            budget_dia=Decimal("240"),
        )
        for indice in (6, 5, 4, 3)
    ]
    abajo = [
        MetricaDia(
            fecha=FIN - dt.timedelta(days=indice),
            cost=Decimal("10"),
            total_amount=Decimal("650"),
            clicks=10,
            budget_dia=Decimal("240"),
        )
        for indice in (2, 1)
    ]
    # Semana incompleta, pero el ACoS (240/650 = 36.9 %) supera el objetivo 20 %.
    dias = tuple(sorted(topped + semana + abajo, key=lambda d: d.fecha))
    campana = _campana(dias=dias, budget="240", acos_target="20")
    anuncios = (_anuncio(dias=_dias(30, cost="240", ventas="1950")),)
    sin_abierta = _entrada(campanas=(campana,), anuncios=anuncios, margenes={"MLM1": Decimal("50")})
    assert evaluar_meli_ads(sin_abierta).motivos["subir_presupuesto:C1"] == ("acos_sobre_target")
    con_abierta = _entrada(
        campanas=(campana,),
        anuncios=anuncios,
        margenes={"MLM1": Decimal("50")},
        abiertas=(abierta_subir,),
    )
    assert [c.estado for c in detectar_cierres(con_abierta)] == ["obsoleta"]

    # Inclusion: stock ausente no oculta un margen comprobado por debajo del 25 %.
    abierta_incluir = PropuestaAbierta(
        id=31,
        tipo="incluir_publicacion",
        nivel="item",
        entidad_id="MLM9",
        modo="shadow",
        abierta_el=dt.datetime(2026, 11, 1, tzinfo=dt.UTC),
    )
    sin_stock_margen_bajo = _entrada(
        anuncios=(_anuncio("MLM9", ad_status="paused", catalogo_estado="active", stock=None),),
        margenes={"MLM9": Decimal("15")},
        ordenes_90d={"MLM9": 3},
        abiertas=(abierta_incluir,),
    )
    assert [c.estado for c in detectar_cierres(sin_stock_margen_bajo)] == ["obsoleta"]


def test_inclusion_abierta_no_caduca_con_fuentes_rancias():
    """Catalogo o margen de mas de 48 h no cierran una inclusion abierta."""

    def abierta() -> PropuestaAbierta:
        return PropuestaAbierta(
            id=40,
            tipo="incluir_publicacion",
            nivel="item",
            entidad_id="MLM9",
            modo="shadow",
            abierta_el=dt.datetime(2026, 11, 1, tzinfo=dt.UTC),
        )

    # Catalogo rancio con la ultima foto en paused y stock 3: no caduca.
    catalogo_rancio = _entrada(
        anuncios=(_anuncio("MLM9", ad_status="paused", catalogo_estado="paused", stock=3),),
        margenes={"MLM9": Decimal("30")},
        ordenes_90d={"MLM9": 3},
        abiertas=(abierta(),),
        catalogo_disponible=False,
    )
    assert detectar_cierres(catalogo_rancio) == ()

    # Margen rancio al 15 %: no caduca.
    margen_rancio = _entrada(
        anuncios=(_anuncio("MLM9", ad_status="paused", catalogo_estado="active", stock=20),),
        margenes={"MLM9": Decimal("15")},
        ordenes_90d={"MLM9": 3},
        abiertas=(abierta(),),
        margen_disponible=False,
    )
    assert detectar_cierres(margen_rancio) == ()

    # Un rechazo de una fuente INDEPENDIENTE y fresca si gana: margen fresco 15 %
    # con el catalogo rancio.
    margen_fresco = _entrada(
        anuncios=(_anuncio("MLM9", ad_status="paused", catalogo_estado="paused", stock=3),),
        margenes={"MLM9": Decimal("15")},
        ordenes_90d={"MLM9": 3},
        abiertas=(abierta(),),
        catalogo_disponible=False,
    )
    assert [c.estado for c in detectar_cierres(margen_fresco)] == ["obsoleta"]

    # Y stock bajo con catalogo fresco y margen rancio.
    stock_fresco = _entrada(
        anuncios=(_anuncio("MLM9", ad_status="paused", catalogo_estado="active", stock=3),),
        margenes={},
        ordenes_90d={"MLM9": 3},
        abiertas=(abierta(),),
        margen_disponible=False,
    )
    assert [c.estado for c in detectar_cierres(stock_fresco)] == ["obsoleta"]


def test_ordenes_ausentes_con_ledger_fresco_son_cero_pedidos():
    """Con el ledger fresco, una clave ausente son cero pedidos, no un hueco."""

    def abierta() -> PropuestaAbierta:
        return PropuestaAbierta(
            id=41,
            tipo="incluir_publicacion",
            nivel="item",
            entidad_id="MLM9",
            modo="shadow",
            abierta_el=dt.datetime(2026, 11, 1, tzinfo=dt.UTC),
        )

    base = {
        "anuncios": (_anuncio("MLM9", ad_status="paused", catalogo_estado="active", stock=20),),
        "margenes": {"MLM9": Decimal("30")},
        "ordenes_90d": {},
    }
    # Pedido fuera de la ventana de 90 dias: cero pedidos, la propuesta caduca.
    assert [c.estado for c in detectar_cierres(_entrada(**base, abiertas=(abierta(),)))] == [
        "obsoleta"
    ]
    # Tampoco se abre una nueva inclusion para ese item.
    assert "incluir_publicacion:MLM9" not in _propuestas(_entrada(**base))
    assert (
        evaluar_meli_ads(_entrada(**base)).motivos["incluir_publicacion:MLM9"] == "sin_ventas_90d"
    )
    # Con el ledger rancio el criterio queda indeterminado y la abierta se conserva.
    assert detectar_cierres(_entrada(**base, abiertas=(abierta(),), ledger_disponible=False)) == ()


def test_semana_incompleta_no_caduca_una_propuesta_abierta():
    """Un dia sin datos puede ser el quinto tope que falta: no se cierra."""
    topped = [
        MetricaDia(
            fecha=FIN - dt.timedelta(days=indice),
            cost=Decimal("240"),
            total_amount=Decimal("1200"),
            clicks=10,
            budget_dia=Decimal("240"),
        )
        for indice in range(7, 29)
    ]
    seis_semanas = [
        MetricaDia(
            fecha=FIN - dt.timedelta(days=indice),
            cost=Decimal("240"),
            total_amount=Decimal("1200"),
            clicks=10,
            budget_dia=Decimal("240"),
        )
        for indice in (6, 5, 4, 3)
    ]
    abajo = [
        MetricaDia(
            fecha=FIN - dt.timedelta(days=indice),
            cost=Decimal("10"),
            total_amount=Decimal("1200"),
            clicks=10,
            budget_dia=Decimal("240"),
        )
        for indice in (2, 1)
    ]
    # 26 topes de 28 dias observados; la semana FIN-6..FIN tiene 4 topes,
    # 2 dias abajo y FIN sin observar: aun podria llegar a 5.
    dias = tuple(sorted(topped + seis_semanas + abajo, key=lambda d: d.fecha))

    abierta = PropuestaAbierta(
        id=13,
        tipo="subir_presupuesto",
        nivel="campaign",
        entidad_id="C1",
        modo="shadow",
        abierta_el=dt.datetime(2026, 11, 1, tzinfo=dt.UTC),
        snapshot_antes={"budget": "240"},
    )
    entrada = _entrada(
        campanas=(_campana(dias=dias, budget="240", acos_target=None),),
        anuncios=(_anuncio(dias=_dias(30, cost="240", ventas="1200")),),
        margenes={"MLM1": Decimal("30")},
        abiertas=(abierta,),
    )
    # Sin la propuesta abierta, la regla se abstiene por semana incompleta.
    sin_abierta = _entrada(
        campanas=(_campana(dias=dias, budget="240", acos_target=None),),
        anuncios=(_anuncio(dias=_dias(30, cost="240", ventas="1200")),),
        margenes={"MLM1": Decimal("30")},
    )
    assert "subir_presupuesto:C1" not in _propuestas(sin_abierta)
    assert evaluar_meli_ads(sin_abierta).motivos["subir_presupuesto:C1"] == "semana_incompleta"
    assert detectar_cierres(entrada) == ()


def test_stock_ausente_no_caduca_la_inclusion_abierta():
    abierta = PropuestaAbierta(
        id=14,
        tipo="incluir_publicacion",
        nivel="item",
        entidad_id="MLM9",
        modo="shadow",
        abierta_el=dt.datetime(2026, 11, 1, tzinfo=dt.UTC),
    )
    sin_stock = _entrada(
        anuncios=(_anuncio("MLM9", ad_status="paused", catalogo_estado="active", stock=None),),
        margenes={"MLM9": Decimal("30")},
        ordenes_90d={"MLM9": 3},
        abiertas=(abierta,),
    )
    assert detectar_cierres(sin_stock) == ()
    # Con stock conocido por debajo del umbral si caduca.
    con_stock_bajo = _entrada(
        anuncios=(_anuncio("MLM9", ad_status="paused", catalogo_estado="active", stock=3),),
        margenes={"MLM9": Decimal("30")},
        ordenes_90d={"MLM9": 3},
        abiertas=(abierta,),
    )
    assert [c.estado for c in detectar_cierres(con_stock_bajo)] == ["obsoleta"]


# --- Campana donde activar (caso real del 2026-11-29: 4 de 5 inclusiones en
# NEW_LAUNCH_ARRAS, pausada, sin decir campana) -------------------------------

_PAUSADA = "NEW_LAUNCH"
_CORE = "CORE_PROFIT"
_SCALE = "SCALE_ML"


def _campanas_reales() -> tuple[Campana, ...]:
    return (
        _campana(_PAUSADA, status="paused", acos_target="44.44"),
        _campana(_CORE, acos_target="22.22"),
        _campana(_SCALE, acos_target="28.57"),
    )


def _detenida(item_id: str = "MLM9", *, campaign_id: str = _PAUSADA, ad_status="paused"):
    return _anuncio(
        item_id,
        campaign_id=campaign_id,
        ad_status=ad_status,
        catalogo_estado="active",
        stock=90,
        dias=_dias(cost="0", ventas="0"),
    )


def _inclusion(entrada: Entrada, item_id: str = "MLM9"):
    return _propuestas(entrada).get(f"incluir_publicacion:{item_id}")


def test_campana_pausada_propone_moverla_a_la_activa_que_cabe_en_el_margen():
    def con_margen(margen: str) -> Entrada:
        return _entrada(
            campanas=_campanas_reales(),
            anuncios=(_detenida(),),
            margenes={"MLM9": Decimal(margen)},
            ordenes_90d={"MLM9": 3},
        )

    # 44.78 % x 0.85 = 38.1: caben las dos activas; gana la de mas alcance.
    alta = _inclusion(con_margen("44.7824"))
    assert alta.valores_sugeridos == {"ad_status": "active", "campaign_id": _SCALE}
    assert "Campana NEW_LAUNCH (pausada)" in alta.accion_humana
    assert "a la campaña Campana SCALE_ML" in alta.accion_humana
    assert alta.titulo.startswith("Mover a Campana SCALE_ML y activar")

    # 32.13 % x 0.85 = 27.3: SCALE (28.57) se come el margen; va a CORE.
    media = _inclusion(con_margen("32.1339"))
    assert media.valores_sugeridos["campaign_id"] == _CORE

    # 25 % x 0.85 = 21.25: ninguna activa cabe; no propone reactivarla donde
    # no anuncia.
    evaluacion = evaluar_meli_ads(con_margen("25"))
    assert not [p for p in evaluacion.propuestas if p.tipo == "incluir_publicacion"]
    assert evaluacion.motivos["incluir_publicacion:MLM9"] == "sin_campana_destino"


def test_campana_activa_que_cabe_se_queda_y_la_propuesta_la_nombra():
    entrada = _entrada(
        campanas=_campanas_reales(),
        anuncios=(_detenida(campaign_id=_SCALE),),
        margenes={"MLM9": Decimal("49.2382")},
        ordenes_90d={"MLM9": 3},
    )
    propuesta = _inclusion(entrada)
    assert propuesta.valores_sugeridos["campaign_id"] == _SCALE
    assert propuesta.accion_humana == (
        "Activa esta publicación en la campaña Campana SCALE_ML de Mercado Libre Ads"
    )
    assert propuesta.titulo.startswith("Activar en Campana SCALE_ML:")


def test_anuncio_activo_en_campana_pausada_no_cuenta_como_aplicado():
    base = {
        "campanas": _campanas_reales(),
        "margenes": {"MLM9": Decimal("44")},
        "ordenes_90d": {"MLM9": 3},
    }
    abierta = PropuestaAbierta(
        id=7,
        tipo="incluir_publicacion",
        nivel="item",
        entidad_id="MLM9",
        modo="live",
        abierta_el=dt.datetime(2026, 11, 29, tzinfo=dt.UTC),
        snapshot_antes={"campaign_id": _PAUSADA},
        valores_sugeridos={"ad_status": "active", "campaign_id": _SCALE},
    )
    # Lo activaron dentro de la campana pausada: sigue sin anunciar.
    en_pausada = _entrada(**base, anuncios=(_detenida(ad_status="active"),), abiertas=(abierta,))
    assert detectar_cierres(en_pausada) == ()
    # Lo movieron a una activa y lo activaron: aplicada.
    movido = _entrada(
        **base,
        anuncios=(_detenida(campaign_id=_SCALE, ad_status="active"),),
        abiertas=(abierta,),
    )
    assert [c.cierre_motivo for c in detectar_cierres(movido)] == ["anuncio_activado"]


def test_inclusion_abierta_sin_campana_se_reabre_con_ella_el_mismo_ciclo():
    vieja = PropuestaAbierta(
        id=10,
        tipo="incluir_publicacion",
        nivel="item",
        entidad_id="MLM9",
        modo="live",
        abierta_el=dt.datetime(2026, 11, 29, tzinfo=dt.UTC),
        valores_sugeridos={"ad_status": "active"},
    )
    entrada = _entrada(
        modo="live",
        campanas=_campanas_reales(),
        anuncios=(_detenida(),),
        margenes={"MLM9": Decimal("44")},
        ordenes_90d={"MLM9": 3},
        abiertas=(vieja,),
    )
    evaluacion = evaluar_meli_ads(entrada)
    assert [(c.propuesta_id, c.estado) for c in evaluacion.cierres] == [(10, "obsoleta")]
    nueva = _inclusion(entrada)
    assert nueva.valores_sugeridos["campaign_id"] == _SCALE

    # Con la misma campana destino no se toca.
    vigente = replace(
        vieja,
        snapshot_antes={"campaign_id": _PAUSADA},
        valores_sugeridos={"ad_status": "active", "campaign_id": _SCALE},
    )
    estable = replace(entrada, abiertas=(vigente,))
    assert evaluar_meli_ads(estable).cierres == ()
    assert _inclusion(estable) is None


def _abierta_mover(origen: str = _PAUSADA, destino: str = _SCALE) -> PropuestaAbierta:
    return PropuestaAbierta(
        id=20,
        tipo="incluir_publicacion",
        nivel="item",
        entidad_id="MLM9",
        modo="live",
        abierta_el=dt.datetime(2026, 11, 29, tzinfo=dt.UTC),
        snapshot_antes={"campaign_id": origen},
        valores_sugeridos={"ad_status": "active", "campaign_id": destino},
    )


def test_activarla_en_otra_campana_no_es_el_traslado_pedido():
    """Revision Devin #838: activarla en su campana de origen (activa pero con
    un ACoS que se come el margen) no cumple el traslado."""
    campanas = (
        _campana(_PAUSADA, acos_target="44.44"),  # activa, pero no cabe en 32 %
        _campana(_CORE, acos_target="22.22"),
    )
    entrada = _entrada(
        campanas=campanas,
        anuncios=(_detenida(ad_status="active"),),
        margenes={"MLM9": Decimal("32")},
        ordenes_90d={"MLM9": 3},
        abiertas=(_abierta_mover(destino=_CORE),),
    )
    assert [c.cierre_motivo for c in detectar_cierres(entrada)] != ["anuncio_activado"]


def test_ya_movida_pero_pausada_reabre_con_el_texto_de_activar():
    """Revision Devin #838: si ya esta en el destino, pausada, la propuesta deja
    de pedir que la muevan y pide activarla ahi."""
    entrada = _entrada(
        modo="live",
        campanas=_campanas_reales(),
        anuncios=(_detenida(campaign_id=_SCALE),),
        margenes={"MLM9": Decimal("44")},
        ordenes_90d={"MLM9": 3},
        abiertas=(_abierta_mover(),),
    )
    evaluacion = evaluar_meli_ads(entrada)
    assert [(c.propuesta_id, c.estado) for c in evaluacion.cierres] == [(20, "obsoleta")]
    assert _inclusion(entrada).titulo.startswith("Activar en Campana SCALE_ML:")


def test_anuncio_en_campana_pausada_no_recibe_ajuste_de_acos():
    """Revision Devin #838: en campana pausada no gasta; pedir bajar su ACoS y a
    la vez moverlo y activarlo seria contradictorio."""
    anuncio = _anuncio(
        "MLM9",
        campaign_id=_PAUSADA,
        ad_status="active",
        catalogo_estado="active",
        stock=90,
        dias=_dias(cost="40", ventas="60"),
        cost_30d_api="1200",
        total_30d_api="1800",
    )
    evaluacion = evaluar_meli_ads(
        _entrada(
            campanas=_campanas_reales(),
            anuncios=(anuncio,),
            margenes={"MLM9": Decimal("44")},
            ordenes_90d={"MLM9": 3},
        )
    )
    tipos = {p.tipo for p in evaluacion.propuestas if p.entidad_id == "MLM9"}
    assert tipos == {"incluir_publicacion"}
    assert evaluacion.motivos["ajustar_acos_margen:MLM9"] == "anuncio_no_activo"


def test_destino_sin_acos_objetivo_no_cierra_la_abierta():
    """Revision Devin #838: si a la campana activa le falta el ACoS objetivo no
    se sabe si cabe; la abierta se conserva (regla 3)."""
    campanas = (
        _campana(_PAUSADA, status="paused", acos_target="44.44"),
        _campana(_SCALE, acos_target=None),
    )
    entrada = _entrada(
        campanas=campanas,
        anuncios=(_detenida(),),
        margenes={"MLM9": Decimal("44")},
        ordenes_90d={"MLM9": 3},
        abiertas=(_abierta_mover(),),
    )
    assert detectar_cierres(entrada) == ()


def test_ajuste_obsoleto_no_bloquea_el_traslado_90_dias():
    """Revision Devin #838 (ronda 2): pausar la campana deja obsoleto el ajuste
    de ACoS del anuncio; eso no fue una pausa observada y no puede esconder la
    sugerencia de moverlo durante 90 dias. Una pausa aplicada si la bloquea."""

    def con_cierre(estado: str) -> Entrada:
        return _entrada(
            campanas=_campanas_reales(),
            anuncios=(_detenida(ad_status="active"),),
            margenes={"MLM9": Decimal("44")},
            ordenes_90d={"MLM9": 3},
            cierres_recientes=(
                CierreReciente(
                    tipo="ajustar_acos_margen",
                    nivel="item",
                    entidad_id="MLM9",
                    estado=estado,
                    cerrada_el=FIN - dt.timedelta(days=1),
                ),
            ),
        )

    assert _inclusion(con_cierre("obsoleta")).valores_sugeridos["campaign_id"] == _SCALE
    assert _inclusion(con_cierre("aplicada_observada")) is None


def test_campana_fuera_del_listado_no_cierra_el_ajuste_de_acos():
    """Revision Devin #838 (ronda 2): si la ingesta no trae la campana del
    anuncio, no hay prueba de que dejo de anunciar; el ajuste abierto sigue."""
    anuncio = _anuncio(
        "MLM9",
        campaign_id="DESCONOCIDA",
        ad_status="active",
        dias=_dias(cost="40", ventas="60"),
        cost_30d_api="1200",
        total_30d_api="1800",
    )
    abierta = PropuestaAbierta(
        id=30,
        tipo="ajustar_acos_margen",
        nivel="item",
        entidad_id="MLM9",
        modo="live",
        abierta_el=dt.datetime(2026, 11, 29, tzinfo=dt.UTC),
    )
    entrada = _entrada(
        campanas=_campanas_reales(),
        anuncios=(anuncio,),
        margenes={"MLM9": Decimal("44")},
        abiertas=(abierta,),
    )
    assert detectar_cierres(entrada) == ()
