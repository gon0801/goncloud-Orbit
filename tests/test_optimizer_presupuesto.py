"""Pruebas unitarias de la politica pura de redistribucion de presupuesto (AUTO05-02)."""

from __future__ import annotations

import datetime as dt
import importlib.util
import sys
from decimal import Decimal
from pathlib import Path

import pytest

from app.optimizer.presupuesto import (
    Abstencion,
    CambioPresupuesto,
    CampanaBase,
    CasoPresupuesto,
    Dinero,
    EvidenciaMadura,
    LotePresupuesto,
    PoliticaPresupuesto,
    decide_redistribucion,
)
from app.optimizer.temporada_config import CampanaTopada

D = Decimal
EVALUADO_EL = dt.datetime(2026, 12, 13, 12, 0, tzinfo=dt.UTC)
OBSERVADO_EVIDENCIA = dt.datetime(2026, 12, 13, 11, 0, tzinfo=dt.UTC)
OBSERVADO_CONFIG = dt.datetime(2026, 12, 13, 11, 30, tzinfo=dt.UTC)
VENTANA_INICIO = dt.date(2026, 11, 27)
VENTANA_FIN = dt.date(2026, 12, 3)
_UTIL_DONANTE_DEF = D("0.70")
_CAMBIO_PCT_DEF = D("0.10")
_UTIL_REC_DEF = D("0.96")
_ACOS_REC_DEF = D("0.25")
_TARGET_DEF = D("0.35")


def _dinero(valor: str, moneda: str = "MXN") -> Dinero:
    return Dinero(D(valor), moneda)


def _politica(
    *,
    moneda: str = "MXN",
    pisos_y_techos: dict[int | str, tuple[Dinero, Dinero]] | None = None,
    topada: CampanaTopada | None = None,
    min_pedidos_maduros: int = 2,
    max_antiguedad_evidencia: dt.timedelta = dt.timedelta(hours=24),
    ventana_utilizacion_dias: int = 7,
    dias_subutilizacion_min: int = 5,
    max_utilizacion_donante: Decimal = _UTIL_DONANTE_DEF,
    max_cambio_pct: Decimal = _CAMBIO_PCT_DEF,
    max_cambio_abs_por_moneda: dict[str, Dinero] | None = None,
    max_movimiento_grupo: Dinero | None = None,
    max_total_grupo: Dinero | None = None,
) -> PoliticaPresupuesto:
    cambio_abs = max_cambio_abs_por_moneda or {
        "MXN": _dinero("100.00", "MXN"),
        "USD": _dinero("10.00", "USD"),
    }
    mov_grupo = max_movimiento_grupo or (
        _dinero("100.00", "MXN") if moneda == "MXN" else _dinero("10.00", "USD")
    )
    tot_grupo = max_total_grupo or (
        _dinero("2000.00", "MXN") if moneda == "MXN" else _dinero("200.00", "USD")
    )
    return PoliticaPresupuesto(
        topada=topada or CampanaTopada(pct=D("0.90"), dias=3),
        min_pedidos_maduros=min_pedidos_maduros,
        max_antiguedad_evidencia=max_antiguedad_evidencia,
        ventana_utilizacion_dias=ventana_utilizacion_dias,
        dias_subutilizacion_min=dias_subutilizacion_min,
        max_utilizacion_donante=max_utilizacion_donante,
        max_cambio_pct=max_cambio_pct,
        max_cambio_abs_por_moneda=cambio_abs,
        piso_y_techo_por_campana=pisos_y_techos or {},
        max_movimiento_grupo=mov_grupo,
        max_total_grupo=tot_grupo,
    )


def _caso(
    campana_id: int | str,
    *,
    grupo_id: int | str = 1,
    plataforma: str = "amazon_mx",
    presupuesto: str | None = "100.05",
    moneda: str | None = None,
    config_observation_id: int | None = 10,
    config_observada_el: dt.datetime | None = OBSERVADO_CONFIG,
    revision: str | None = "rev-1",
    estado: str = "ENABLED",
    dueno_del_campo: str = "auto05",
    con_evidencia: bool = True,
    ventana_inicio: dt.date = VENTANA_INICIO,
    ventana_fin: dt.date = VENTANA_FIN,
    observed_at: dt.datetime = OBSERVADO_EVIDENCIA,
    evaluado_el: dt.datetime = EVALUADO_EL,
    dias_topada: int | None = 5,
    utilizacion: Decimal | None = _UTIL_REC_DEF,
    gasto: str | None = "250.00",
    venta_atribuida: str | None = "1000.00",
    pedidos: int | None = 4,
    acos: Decimal | None = _ACOS_REC_DEF,
    target_acos: Decimal | None = _TARGET_DEF,
    ventana_utilizacion_dias: int | None = 7,
    dias_subutilizacion: int | None = 0,
    contenido_canonico: str = "E1",
) -> CasoPresupuesto:
    mon = moneda or ("MXN" if plataforma == "amazon_mx" else "USD")
    base = CampanaBase(
        campana_id=campana_id,
        grupo_id=grupo_id,
        plataforma=plataforma,
        presupuesto=None if presupuesto is None else _dinero(presupuesto, mon),
        config_observation_id=config_observation_id,
        config_observada_el=config_observada_el,
        revision=revision,
        estado=estado,
        dueno_del_campo=dueno_del_campo,
    )
    ev = None
    if con_evidencia:
        ev = EvidenciaMadura(
            campana_id=campana_id,
            moneda=mon,
            ventana_inicio=ventana_inicio,
            ventana_fin=ventana_fin,
            observed_at=observed_at,
            evaluado_el=evaluado_el,
            dias_topada=dias_topada,
            utilizacion=utilizacion,
            gasto=None if gasto is None else _dinero(gasto, mon),
            venta_atribuida=None if venta_atribuida is None else _dinero(venta_atribuida, mon),
            pedidos=pedidos,
            acos=acos,
            target_acos=target_acos,
            ventana_utilizacion_dias=ventana_utilizacion_dias,
            dias_subutilizacion=dias_subutilizacion,
            contenido_canonico=contenido_canonico,
        )
    return CasoPresupuesto(base=base, evidencia=ev)


def _par_mxn(
    *,
    grupo_id: int | str = 1,
    rec_id: int | str = 101,
    don_id: int | str = 102,
    rec_monto: str = "100.05",
    don_monto: str = "200.03",
    contenido: str = "E1",
) -> tuple[tuple[CasoPresupuesto, CasoPresupuesto], PoliticaPresupuesto]:
    rec = _caso(
        rec_id,
        grupo_id=grupo_id,
        plataforma="amazon_mx",
        presupuesto=rec_monto,
        config_observation_id=1001,
        revision=f"{rec_id}-r1",
        dias_topada=5,
        utilizacion=D("0.96"),
        gasto="250.00",
        venta_atribuida="1000.00",
        pedidos=4,
        acos=D("0.25"),
        target_acos=D("0.35"),
        dias_subutilizacion=0,
        contenido_canonico=contenido,
    )
    don = _caso(
        don_id,
        grupo_id=grupo_id,
        plataforma="amazon_mx",
        presupuesto=don_monto,
        config_observation_id=1002,
        revision=f"{don_id}-r1",
        dias_topada=0,
        utilizacion=D("0.55"),
        gasto="120.00",
        venta_atribuida="200.00",
        pedidos=1,
        acos=D("0.60"),
        target_acos=D("0.35"),
        dias_subutilizacion=6,
        contenido_canonico=contenido,
    )
    pol = _politica(
        moneda="MXN",
        pisos_y_techos={
            rec_id: (_dinero("1.00", "MXN"), _dinero("2000.00", "MXN")),
            don_id: (_dinero("1.00", "MXN"), _dinero("2000.00", "MXN")),
        },
    )
    return (rec, don), pol


def _par_usd(
    *,
    grupo_id: int | str = 2,
    rec_id: int | str = 201,
    don_id: int | str = 202,
    contenido: str = "US-E1",
) -> tuple[tuple[CasoPresupuesto, CasoPresupuesto], PoliticaPresupuesto]:
    rec = _caso(
        rec_id,
        grupo_id=grupo_id,
        plataforma="amazon_us",
        presupuesto="10.01",
        config_observation_id=2001,
        revision=f"{rec_id}-r1",
        dias_topada=5,
        utilizacion=D("0.96"),
        gasto="25.00",
        venta_atribuida="100.00",
        pedidos=4,
        acos=D("0.25"),
        target_acos=D("0.35"),
        dias_subutilizacion=0,
        contenido_canonico=contenido,
    )
    don = _caso(
        don_id,
        grupo_id=grupo_id,
        plataforma="amazon_us",
        presupuesto="20.01",
        config_observation_id=2002,
        revision=f"{don_id}-r1",
        dias_topada=0,
        utilizacion=D("0.55"),
        gasto="12.00",
        venta_atribuida="20.00",
        pedidos=1,
        acos=D("0.60"),
        target_acos=D("0.35"),
        dias_subutilizacion=6,
        contenido_canonico=contenido,
    )
    pol = _politica(
        moneda="USD",
        pisos_y_techos={
            rec_id: (_dinero("1.00", "USD"), _dinero("200.00", "USD")),
            don_id: (_dinero("1.00", "USD"), _dinero("200.00", "USD")),
        },
    )
    return (rec, don), pol


def test_un_par_conserva_total_y_centavos():
    # MXN 100.05 topada + 200.03 subutilizada -> 110.05 y 190.03; total 300.08.
    # Ademas verifica reduccion antes que aumento aunque rec_id < don_id.
    casos, pol = _par_mxn(rec_id=101, don_id=102)
    res = decide_redistribucion(
        casos, pol, modo="live", evidencia_consumida=False, lote_abierto=False
    )
    assert isinstance(res, LotePresupuesto)
    assert res.tipo == "redistribucion"
    assert res.moneda == "MXN"
    assert res.total_antes == _dinero("300.08", "MXN")
    assert res.total_despues == _dinero("300.08", "MXN")
    assert len(res.cambios) == 2

    primero, segundo = res.cambios
    assert isinstance(primero, CambioPresupuesto)
    assert primero.rol == "donante"
    assert primero.campana_id == 102
    assert primero.antes == _dinero("200.03", "MXN")
    assert primero.despues == _dinero("190.03", "MXN")
    assert primero.delta == D("-10.00")

    assert segundo.rol == "receptora"
    assert segundo.campana_id == 101
    assert segundo.antes == _dinero("100.05", "MXN")
    assert segundo.despues == _dinero("110.05", "MXN")
    assert segundo.delta == D("10.00")
    assert primero.delta + segundo.delta == D("0.00")


def test_redondeo_half_even_en_centavos():
    # 10% de 100.15 = 10.015 -> ROUND_HALF_EVEN -> 10.02
    casos, pol = _par_mxn(rec_monto="100.15", don_monto="200.03")
    res = decide_redistribucion(
        casos, pol, modo="live", evidencia_consumida=False, lote_abierto=False
    )
    assert isinstance(res, LotePresupuesto)
    assert res.cambios[0].delta == D("-10.02")
    assert res.cambios[1].delta == D("10.02")
    assert res.total_antes == _dinero("300.18", "MXN")
    assert res.total_despues == _dinero("300.18", "MXN")


def test_monedas_y_grupos_no_se_compensan():
    casos_mx, pol_mx = _par_mxn()
    casos_us, pol_us = _par_usd()

    res_mx = decide_redistribucion(
        casos_mx, pol_mx, modo="live", evidencia_consumida=False, lote_abierto=False
    )
    res_us = decide_redistribucion(
        casos_us, pol_us, modo="live", evidencia_consumida=False, lote_abierto=False
    )
    assert isinstance(res_mx, LotePresupuesto)
    assert isinstance(res_us, LotePresupuesto)
    assert res_mx.moneda == "MXN"
    assert res_mx.total_antes == _dinero("300.08", "MXN")
    assert res_mx.total_despues == _dinero("300.08", "MXN")
    assert res_us.moneda == "USD"
    assert res_us.total_antes == _dinero("30.02", "USD")
    assert res_us.total_despues == _dinero("30.02", "USD")
    assert res_us.cambios[0].despues == _dinero("19.01", "USD")
    assert res_us.cambios[1].despues == _dinero("11.01", "USD")

    # Mezclar grupos o monedas en la misma llamada abstiene sin compensar.
    mezclado = decide_redistribucion(
        (casos_mx[0], casos_us[1]),
        pol_mx,
        modo="live",
        evidencia_consumida=False,
        lote_abierto=False,
    )
    assert isinstance(mezclado, Abstencion)
    assert mezclado.motivo == "grupo_o_moneda_mezclado"

    # Politica con moneda distinta al grupo abstiene.
    moneda_pol_distinta = decide_redistribucion(
        casos_mx, pol_us, modo="live", evidencia_consumida=False, lote_abierto=False
    )
    assert isinstance(moneda_pol_distinta, Abstencion)
    assert moneda_pol_distinta.motivo == "grupo_o_moneda_mezclado"

    # Dinero impide sumar o restar monedas distintas y rechaza float/subcentavos.
    with pytest.raises(ValueError):
        _ = _dinero("10.00", "MXN") + _dinero("1.00", "USD")
    with pytest.raises(ValueError):
        _ = _dinero("10.00", "MXN") - _dinero("1.00", "USD")
    with pytest.raises(TypeError):
        Dinero(10.0, "MXN")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        Dinero(D("10.005"), "MXN")


def test_none_inmaduro_stale_o_total_desconocido_abstiene():
    casos, pol = _par_mxn()
    rec, don = casos

    # Presupuesto None -> total_desconocido
    sin_presup = _caso(102, presupuesto=None, dias_topada=0, utilizacion=D("0.55"))
    res = decide_redistribucion(
        (rec, sin_presup), pol, modo="live", evidencia_consumida=False, lote_abierto=False
    )
    assert isinstance(res, Abstencion)
    assert res.motivo == "total_desconocido"

    # Configuracion incompleta (config_observation_id o config_observada_el o revision None)
    sin_cfg = _caso(102, presupuesto="200.03", config_observada_el=None)
    res_cfg = decide_redistribucion(
        (rec, sin_cfg), pol, modo="live", evidencia_consumida=False, lote_abierto=False
    )
    assert isinstance(res_cfg, Abstencion)
    assert res_cfg.motivo == "total_desconocido"

    # Evidencia None en la unica receptora -> inelegible (nunca cero) -> sin_receptora
    rec_sin_ev = _caso(101, presupuesto="100.05", con_evidencia=False)
    res_ev = decide_redistribucion(
        (rec_sin_ev, don), pol, modo="live", evidencia_consumida=False, lote_abierto=False
    )
    assert isinstance(res_ev, Abstencion)
    assert res_ev.motivo == "sin_receptora"

    # Inmaduro: ventana_fin con solo 9 dias de maduracion (minimo 10)
    inmaduro_fin = EVALUADO_EL.date() - dt.timedelta(days=9)
    rec_inm = _caso(
        101,
        presupuesto="100.05",
        ventana_inicio=inmaduro_fin - dt.timedelta(days=6),
        ventana_fin=inmaduro_fin,
    )
    don_inm = _caso(
        102,
        presupuesto="200.03",
        ventana_inicio=inmaduro_fin - dt.timedelta(days=6),
        ventana_fin=inmaduro_fin,
        dias_topada=0,
        utilizacion=D("0.55"),
        dias_subutilizacion=6,
    )
    res_inm = decide_redistribucion(
        (rec_inm, don_inm), pol, modo="live", evidencia_consumida=False, lote_abierto=False
    )
    assert isinstance(res_inm, Abstencion)
    assert res_inm.motivo == "sin_receptora"

    # Stale: observed_at mas antiguo que max_antiguedad_evidencia (24h)
    rec_stale = _caso(
        101,
        presupuesto="100.05",
        observed_at=EVALUADO_EL - dt.timedelta(hours=25),
    )
    res_stale = decide_redistribucion(
        (rec_stale, don), pol, modo="live", evidencia_consumida=False, lote_abierto=False
    )
    assert isinstance(res_stale, Abstencion)
    assert res_stale.motivo == "sin_receptora"

    # Campos economicos None en receptora (pedidos, dias_topada, target_acos, venta_atribuida)
    for kwargs in (
        {"pedidos": None},
        {"dias_topada": None},
        {"target_acos": None},
        {"gasto": None, "venta_atribuida": None, "acos": None},
    ):
        rec_mal = _caso(101, presupuesto="100.05", **kwargs)
        r = decide_redistribucion(
            (rec_mal, don), pol, modo="live", evidencia_consumida=False, lote_abierto=False
        )
        assert isinstance(r, Abstencion)
        assert r.motivo == "sin_receptora"

    # Campos de subutilizacion None en donante
    base_don = {
        "presupuesto": "200.03",
        "dias_topada": 0,
        "utilizacion": D("0.55"),
        "dias_subutilizacion": 6,
    }
    for override in (
        {"utilizacion": None},
        {"dias_subutilizacion": None},
        {"ventana_utilizacion_dias": None},
    ):
        don_mal = _caso(102, **{**base_don, **override})
        r = decide_redistribucion(
            (rec, don_mal), pol, modo="live", evidencia_consumida=False, lote_abierto=False
        )
        assert isinstance(r, Abstencion)
        assert r.motivo == "sin_donante"


def test_evidencia_deficiente_contamina_solo_a_su_campana():
    (rec, don), _ = _par_mxn(rec_id=101, don_id=102)
    tercera_sin_ev = _caso(103, presupuesto="50.00", con_evidencia=False)
    pol = _politica(
        moneda="MXN",
        pisos_y_techos={
            101: (_dinero("1.00", "MXN"), _dinero("2000.00", "MXN")),
            102: (_dinero("1.00", "MXN"), _dinero("2000.00", "MXN")),
            103: (_dinero("1.00", "MXN"), _dinero("2000.00", "MXN")),
        },
    )
    res = decide_redistribucion(
        (rec, don, tercera_sin_ev),
        pol,
        modo="live",
        evidencia_consumida=False,
        lote_abierto=False,
    )
    assert isinstance(res, LotePresupuesto)
    assert res.total_antes == _dinero("350.08", "MXN")
    assert res.total_despues == _dinero("350.08", "MXN")
    assert [c.campana_id for c in res.cambios] == [102, 101]


def test_donante_solo_subutilizacion_sostenida_no_mal_acos():
    (rec, _), pol = _par_mxn()
    # Mal ACoS pero alta utilizacion (95%): NO puede ser donante.
    mal_acos_alta_util = _caso(
        102,
        presupuesto="200.03",
        dias_topada=0,
        utilizacion=D("0.95"),
        gasto="600.00",
        venta_atribuida="1000.00",
        pedidos=1,
        acos=D("0.60"),
        target_acos=D("0.35"),
        dias_subutilizacion=0,
    )
    res = decide_redistribucion(
        (rec, mal_acos_alta_util),
        pol,
        modo="live",
        evidencia_consumida=False,
        lote_abierto=False,
    )
    assert isinstance(res, Abstencion)
    assert res.motivo == "sin_donante"

    # Baja utilizacion pero menos dias de los requeridos (4 < 5): NO es donante.
    pocos_dias = _caso(
        102,
        presupuesto="200.03",
        dias_topada=0,
        utilizacion=D("0.55"),
        dias_subutilizacion=4,
    )
    res2 = decide_redistribucion(
        (rec, pocos_dias), pol, modo="live", evidencia_consumida=False, lote_abierto=False
    )
    assert isinstance(res2, Abstencion)
    assert res2.motivo == "sin_donante"


def test_lote_abierto_bloquea_tambien_evidencia_nueva():
    casos_viejos, pol = _par_mxn(contenido="E1")
    casos_nuevos, _ = _par_mxn(contenido="E2")

    res1 = decide_redistribucion(
        casos_viejos, pol, modo="live", evidencia_consumida=False, lote_abierto=True
    )
    res2 = decide_redistribucion(
        casos_nuevos, pol, modo="live", evidencia_consumida=False, lote_abierto=True
    )
    assert isinstance(res1, Abstencion)
    assert res1.motivo == "lote_abierto_requiere_reconciliacion"
    assert isinstance(res2, Abstencion)
    assert res2.motivo == "lote_abierto_requiere_reconciliacion"


def test_evidencia_consumida_y_clave_estable():
    casos1, pol = _par_mxn(contenido="E1")
    res_cons = decide_redistribucion(
        casos1, pol, modo="live", evidencia_consumida=True, lote_abierto=False
    )
    assert isinstance(res_cons, Abstencion)
    assert res_cons.motivo == "evidencia_ya_consumida"

    # Cambiar revision y observed_at sin cambiar valores mantiene evidencia_sha256.
    lote1 = decide_redistribucion(
        casos1, pol, modo="live", evidencia_consumida=False, lote_abierto=False
    )
    assert isinstance(lote1, LotePresupuesto)

    casos_otra_rev = (
        _caso(
            101,
            presupuesto="100.05",
            config_observation_id=9991,
            config_observada_el=OBSERVADO_CONFIG + dt.timedelta(minutes=5),
            revision="101-r2",
            observed_at=OBSERVADO_EVIDENCIA + dt.timedelta(minutes=10),
            dias_topada=5,
            utilizacion=D("0.96"),
            gasto="250.00",
            venta_atribuida="1000.00",
            pedidos=4,
            acos=D("0.25"),
            target_acos=D("0.35"),
            dias_subutilizacion=0,
            contenido_canonico="E1",
        ),
        _caso(
            102,
            presupuesto="200.03",
            config_observation_id=9992,
            config_observada_el=OBSERVADO_CONFIG + dt.timedelta(minutes=5),
            revision="102-r2",
            observed_at=OBSERVADO_EVIDENCIA + dt.timedelta(minutes=10),
            dias_topada=0,
            utilizacion=D("0.55"),
            gasto="120.00",
            venta_atribuida="200.00",
            pedidos=1,
            acos=D("0.60"),
            target_acos=D("0.35"),
            dias_subutilizacion=6,
            contenido_canonico="E1",
        ),
    )
    lote2 = decide_redistribucion(
        casos_otra_rev, pol, modo="live", evidencia_consumida=False, lote_abierto=False
    )
    assert isinstance(lote2, LotePresupuesto)
    assert lote2.evidencia_sha256 == lote1.evidencia_sha256
    assert lote2.huella != lote1.huella  # cambia revision base -> nueva huella de escritura

    # Corregir un valor de evidencia si cambia evidencia_sha256.
    casos_corregidos, _ = _par_mxn(contenido="E2")
    lote3 = decide_redistribucion(
        casos_corregidos, pol, modo="live", evidencia_consumida=False, lote_abierto=False
    )
    assert isinstance(lote3, LotePresupuesto)
    assert lote3.evidencia_sha256 != lote1.evidencia_sha256


def test_shadow_no_libera_y_live_crea_lote_nuevo():
    casos, pol = _par_mxn()
    lote_shadow = decide_redistribucion(
        casos, pol, modo="shadow", evidencia_consumida=False, lote_abierto=False
    )
    lote_live = decide_redistribucion(
        casos, pol, modo="live", evidencia_consumida=False, lote_abierto=False
    )
    res_off = decide_redistribucion(
        casos, pol, modo="off", evidencia_consumida=False, lote_abierto=False
    )

    assert isinstance(lote_shadow, LotePresupuesto)
    assert lote_shadow.modo_origen == "shadow"
    assert lote_shadow.liberado_live is False

    assert isinstance(lote_live, LotePresupuesto)
    assert lote_live.modo_origen == "live"
    assert lote_live.liberado_live is True
    assert lote_live.huella != lote_shadow.huella

    assert isinstance(res_off, Abstencion)
    assert res_off.motivo == "off_sin_lote"

    with pytest.raises(ValueError):
        decide_redistribucion(
            casos, pol, modo="auto", evidencia_consumida=False, lote_abierto=False
        )


def test_ventanas_congeladas_y_ventana_comun():
    t_cfg_rec = dt.datetime(2026, 12, 13, 10, 30, tzinfo=dt.UTC)
    t_ev_rec = dt.datetime(2026, 12, 13, 11, 0, tzinfo=dt.UTC)
    t_cfg_don = dt.datetime(2026, 12, 13, 11, 15, tzinfo=dt.UTC)
    t_ev_don = dt.datetime(2026, 12, 13, 10, 10, tzinfo=dt.UTC)  # el minimo global

    rec = _caso(101, presupuesto="100.05", config_observada_el=t_cfg_rec, observed_at=t_ev_rec)
    don = _caso(
        102,
        presupuesto="200.03",
        config_observada_el=t_cfg_don,
        observed_at=t_ev_don,
        dias_topada=0,
        utilizacion=D("0.55"),
        dias_subutilizacion=6,
    )
    pol = _politica(
        moneda="MXN",
        pisos_y_techos={
            101: (_dinero("1.00", "MXN"), _dinero("2000.00", "MXN")),
            102: (_dinero("1.00", "MXN"), _dinero("2000.00", "MXN")),
        },
    )
    lote = decide_redistribucion(
        (rec, don), pol, modo="live", evidencia_consumida=False, lote_abierto=False
    )
    assert isinstance(lote, LotePresupuesto)
    assert lote.window_start == VENTANA_INICIO
    assert lote.window_end == VENTANA_FIN
    assert lote.data_observed_at == t_ev_don
    assert lote.casos == (rec, don)
    for cambio in lote.cambios:
        assert cambio.window_start == VENTANA_INICIO
        assert cambio.window_end == VENTANA_FIN
        assert cambio.data_observed_at == t_ev_don

    # Ventanas distintas entre casos -> abstiene por ventana_no_comun
    don_otra_ventana = _caso(
        102,
        presupuesto="200.03",
        ventana_inicio=VENTANA_INICIO - dt.timedelta(days=1),
        ventana_fin=VENTANA_FIN - dt.timedelta(days=1),
        dias_topada=0,
        utilizacion=D("0.55"),
        dias_subutilizacion=6,
    )
    res_dist = decide_redistribucion(
        (rec, don_otra_ventana),
        pol,
        modo="live",
        evidencia_consumida=False,
        lote_abierto=False,
    )
    assert isinstance(res_dist, Abstencion)
    assert res_dist.motivo == "ventana_no_comun"


def test_limites_campana_movimiento_y_total_grupo():
    casos, _ = _par_mxn()

    # Receptora en su techo -> limites_sin_capacidad
    pol_techo = _politica(
        moneda="MXN",
        pisos_y_techos={
            101: (_dinero("1.00", "MXN"), _dinero("100.05", "MXN")),
            102: (_dinero("1.00", "MXN"), _dinero("2000.00", "MXN")),
        },
    )
    res = decide_redistribucion(
        casos, pol_techo, modo="live", evidencia_consumida=False, lote_abierto=False
    )
    assert isinstance(res, Abstencion)
    assert res.motivo == "limites_sin_capacidad"

    # max_movimiento_grupo acota a 4.50 MXN
    pol_mov = _politica(
        moneda="MXN",
        pisos_y_techos={
            101: (_dinero("1.00", "MXN"), _dinero("2000.00", "MXN")),
            102: (_dinero("1.00", "MXN"), _dinero("2000.00", "MXN")),
        },
        max_movimiento_grupo=_dinero("4.50", "MXN"),
    )
    res_mov = decide_redistribucion(
        casos, pol_mov, modo="live", evidencia_consumida=False, lote_abierto=False
    )
    assert isinstance(res_mov, LotePresupuesto)
    assert res_mov.cambios[0].delta == D("-4.50")
    assert res_mov.cambios[1].delta == D("4.50")

    # total_antes > max_total_grupo -> total_actual_sobre_limite
    pol_tot = _politica(
        moneda="MXN",
        pisos_y_techos={
            101: (_dinero("1.00", "MXN"), _dinero("2000.00", "MXN")),
            102: (_dinero("1.00", "MXN"), _dinero("2000.00", "MXN")),
        },
        max_total_grupo=_dinero("250.00", "MXN"),
    )
    res_tot = decide_redistribucion(
        casos, pol_tot, modo="live", evidencia_consumida=False, lote_abierto=False
    )
    assert isinstance(res_tot, Abstencion)
    assert res_tot.motivo == "total_actual_sobre_limite"

    # Sin piso/techo definido -> limites_incompletos
    pol_sin_lim = _politica(moneda="MXN", pisos_y_techos={})
    res_sin = decide_redistribucion(
        casos, pol_sin_lim, modo="live", evidencia_consumida=False, lote_abierto=False
    )
    assert isinstance(res_sin, Abstencion)
    assert res_sin.motivo == "limites_incompletos"


def test_determinismo_independiente_del_orden_de_entrada():
    casos, pol = _par_mxn()
    lote_a = decide_redistribucion(
        casos, pol, modo="live", evidencia_consumida=False, lote_abierto=False
    )
    lote_b = decide_redistribucion(
        (casos[1], casos[0]), pol, modo="live", evidencia_consumida=False, lote_abierto=False
    )
    assert lote_a == lote_b


def test_campana_inactiva_y_otro_dueno():
    (rec, don), _ = _par_mxn()
    # Pausada en primera posicion y con evidencia de otra ventana: no contamina nada.
    pausada = _caso(
        99,
        presupuesto=None,
        estado="PAUSED",
        ventana_inicio=VENTANA_INICIO - dt.timedelta(days=30),
        ventana_fin=VENTANA_FIN - dt.timedelta(days=30),
    )
    daypart = _caso(104, presupuesto="80.00", dueno_del_campo="dayparting")
    pol = _politica(
        moneda="MXN",
        pisos_y_techos={
            101: (_dinero("1.00", "MXN"), _dinero("2000.00", "MXN")),
            102: (_dinero("1.00", "MXN"), _dinero("2000.00", "MXN")),
            104: (_dinero("1.00", "MXN"), _dinero("2000.00", "MXN")),
        },
    )
    lote = decide_redistribucion(
        (pausada, rec, don, daypart),
        pol,
        modo="live",
        evidencia_consumida=False,
        lote_abierto=False,
    )
    assert isinstance(lote, LotePresupuesto)
    # Total activo incluye rec + don + daypart (excluye pausada), y daypart no se toca.
    assert lote.total_antes == _dinero("380.08", "MXN")
    assert lote.total_despues == _dinero("380.08", "MXN")
    assert lote.window_start == VENTANA_INICIO
    assert lote.window_end == VENTANA_FIN
    assert [c.campana_id for c in lote.cambios] == [102, 101]


def test_bordes_acos_exacto_duplicados_y_segunda_receptora():
    (_, don), _ = _par_mxn()
    # ACoS exacto sin division: venta=0 no divide por cero y excluye; 35.01/100 > 0.35 excluye.
    rec_cero_venta = _caso(
        101, presupuesto="100.05", gasto="10.00", venta_atribuida="0.00", acos=None
    )
    rec_sobre_meta = _caso(
        101, presupuesto="100.05", gasto="35.01", venta_atribuida="100.00", acos=None
    )
    rec_en_meta = _caso(
        101, presupuesto="100.05", gasto="35.00", venta_atribuida="100.00", acos=None
    )
    pol = _politica(
        moneda="MXN",
        pisos_y_techos={
            101: (_dinero("1.00", "MXN"), _dinero("2000.00", "MXN")),
            102: (_dinero("1.00", "MXN"), _dinero("2000.00", "MXN")),
            103: (_dinero("1.00", "MXN"), _dinero("2000.00", "MXN")),
        },
    )
    for rec_bad in (rec_cero_venta, rec_sobre_meta):
        r = decide_redistribucion(
            (rec_bad, don), pol, modo="live", evidencia_consumida=False, lote_abierto=False
        )
        assert isinstance(r, Abstencion)
        assert r.motivo == "sin_receptora"

    r_ok = decide_redistribucion(
        (rec_en_meta, don), pol, modo="live", evidencia_consumida=False, lote_abierto=False
    )
    assert isinstance(r_ok, LotePresupuesto)

    # Primera receptora en techo -> elige deterministamente la segunda receptora con espacio.
    rec_techo = _caso(101, presupuesto="100.05", gasto="100.00", venta_atribuida="1000.00")
    rec_libre = _caso(103, presupuesto="100.05", gasto="250.00", venta_atribuida="1000.00")
    pol2 = _politica(
        moneda="MXN",
        pisos_y_techos={
            101: (_dinero("1.00", "MXN"), _dinero("100.05", "MXN")),
            102: (_dinero("1.00", "MXN"), _dinero("2000.00", "MXN")),
            103: (_dinero("1.00", "MXN"), _dinero("2000.00", "MXN")),
        },
    )
    r2 = decide_redistribucion(
        (rec_techo, don, rec_libre),
        pol2,
        modo="live",
        evidencia_consumida=False,
        lote_abierto=False,
    )
    assert isinstance(r2, LotePresupuesto)
    assert [c.campana_id for c in r2.cambios] == [102, 103]

    # Observacion de config futura respecto a evaluado_el -> ventana_no_comun.
    rec_futura = _caso(
        101, presupuesto="100.05", config_observada_el=EVALUADO_EL + dt.timedelta(minutes=5)
    )
    r_fut = decide_redistribucion(
        (rec_futura, don), pol, modo="live", evidencia_consumida=False, lote_abierto=False
    )
    assert isinstance(r_fut, Abstencion)
    assert r_fut.motivo == "ventana_no_comun"

    # campana_id duplicado lanza ValueError.
    with pytest.raises(ValueError, match="duplicado"):
        decide_redistribucion(
            (rec_en_meta, rec_en_meta),
            pol,
            modo="live",
            evidencia_consumida=False,
            lote_abierto=False,
        )


def test_validacion_tipos_politica_sin_defaults_live():
    # Sin argumentos debe fallar: no existen defaults live.
    with pytest.raises(TypeError):
        PoliticaPresupuesto()  # type: ignore[call-arg]

    base_kwargs = {
        "topada": CampanaTopada(pct=D("0.90"), dias=3),
        "min_pedidos_maduros": 2,
        "max_antiguedad_evidencia": dt.timedelta(hours=24),
        "ventana_utilizacion_dias": 7,
        "dias_subutilizacion_min": 5,
        "max_utilizacion_donante": D("0.70"),
        "max_cambio_pct": D("0.10"),
        "max_cambio_abs_por_moneda": {"MXN": _dinero("100.00", "MXN")},
        "piso_y_techo_por_campana": {101: (_dinero("1.00", "MXN"), _dinero("2000.00", "MXN"))},
        "max_movimiento_grupo": _dinero("100.00", "MXN"),
        "max_total_grupo": _dinero("2000.00", "MXN"),
    }

    # Float prohibido en proporciones
    with pytest.raises(TypeError):
        PoliticaPresupuesto(**{**base_kwargs, "max_cambio_pct": 0.10})  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        PoliticaPresupuesto(
            **{**base_kwargs, "max_utilizacion_donante": 0.70}  # type: ignore[arg-type]
        )

    # Bool prohibido donde va int
    with pytest.raises(TypeError):
        PoliticaPresupuesto(
            **{**base_kwargs, "min_pedidos_maduros": True}  # type: ignore[arg-type]
        )

    # dias_subutilizacion_min > ventana_utilizacion_dias
    with pytest.raises(ValueError):
        PoliticaPresupuesto(**{**base_kwargs, "dias_subutilizacion_min": 8})

    # max_antiguedad_evidencia <= 0
    with pytest.raises(ValueError):
        PoliticaPresupuesto(**{**base_kwargs, "max_antiguedad_evidencia": dt.timedelta(0)})

    # piso > techo
    with pytest.raises(ValueError):
        PoliticaPresupuesto(
            **{
                **base_kwargs,
                "piso_y_techo_por_campana": {
                    101: (_dinero("500.00", "MXN"), _dinero("100.00", "MXN"))
                },
            }
        )

    # Monedas inconsistentes entre max_movimiento_grupo y max_total_grupo
    with pytest.raises(ValueError):
        PoliticaPresupuesto(**{**base_kwargs, "max_total_grupo": _dinero("200.00", "USD")})


def test_paridad_exacta_contra_prototipo():
    ruta = Path(__file__).resolve().parent.parent / "docs/evidencia/auto-05/prototipo/prototype.py"
    spec = importlib.util.spec_from_file_location("auto05_prototipo", ruta)
    assert spec and spec.loader
    proto = importlib.util.module_from_spec(spec)
    sys.modules["auto05_prototipo"] = proto
    spec.loader.exec_module(proto)

    # Escenario mxn_usd del prototipo vs politica pura
    for grupo, _plat, moneda, rec_id, don_id, par_fn in (
        ("MX", "amazon_mx", "MXN", "MX-TOPE", "MX-DON", _par_mxn),
        ("US", "amazon_us", "USD", "US-TOPE", "US-DON", _par_usd),
    ):
        campanas_proto = proto.par(grupo, moneda)
        mem = proto.estado(campanas_proto)
        dec_proto = proto.planear(mem, campanas_proto, grupo, moneda, "live")
        assert dec_proto.lote is not None

        casos_pol, pol = par_fn(grupo_id=grupo, rec_id=rec_id, don_id=don_id)
        lote_pol = decide_redistribucion(
            casos_pol, pol, modo="live", evidencia_consumida=False, lote_abierto=False
        )
        assert isinstance(lote_pol, LotePresupuesto)
        assert lote_pol.total_antes.valor == dec_proto.lote.total_antes.valor
        assert lote_pol.total_despues.valor == dec_proto.lote.total_despues.valor
        assert lote_pol.moneda == dec_proto.lote.moneda
        destinos_proto = {c.cid: c.despues.valor for c in dec_proto.lote.cambios}
        destinos_pol = {c.campana_id: c.despues.valor for c in lote_pol.cambios}
        assert destinos_pol == destinos_proto

    # Escenario datos_limites y modos del prototipo vs politica pura
    (rec, don), pol = _par_mxn(grupo_id="D", rec_id="D-TOPE", don_id="D-DON")
    ausente_p = proto.par("D", "MXN")
    ausente_p[0] = proto.replace(ausente_p[0], evidencia=None)
    dec_aus_p = proto.planear(proto.estado(ausente_p), ausente_p, "D", "MXN", "live")
    dec_aus_r = decide_redistribucion(
        (_caso("D-TOPE", grupo_id="D", presupuesto="100.05", con_evidencia=False), don),
        pol,
        modo="live",
        evidencia_consumida=False,
        lote_abierto=False,
    )
    assert isinstance(dec_aus_r, Abstencion) and dec_aus_r.motivo == dec_aus_p.motivo

    techo_p = proto.par("T", "MXN")
    techo_p[0] = proto.replace(techo_p[0], techo=D("100.05"))
    dec_techo_p = proto.planear(proto.estado(techo_p), techo_p, "T", "MXN", "live")
    casos_t, _ = _par_mxn(grupo_id="T", rec_id="T-TOPE", don_id="T-DON")
    pol_t = _politica(
        moneda="MXN",
        pisos_y_techos={
            "T-TOPE": (_dinero("1.00", "MXN"), _dinero("100.05", "MXN")),
            "T-DON": (_dinero("1.00", "MXN"), _dinero("2000.00", "MXN")),
        },
    )
    dec_techo_r = decide_redistribucion(
        casos_t, pol_t, modo="live", evidencia_consumida=False, lote_abierto=False
    )
    assert isinstance(dec_techo_r, Abstencion) and dec_techo_r.motivo == dec_techo_p.motivo

    desc_p = proto.par("N", "MXN")
    desc_p[1] = proto.replace(desc_p[1], presupuesto=None)
    dec_desc_p = proto.planear(proto.estado(desc_p), desc_p, "N", "MXN", "live")
    dec_desc_r = decide_redistribucion(
        (rec, _caso("D-DON", grupo_id="D", presupuesto=None)),
        pol,
        modo="live",
        evidencia_consumida=False,
        lote_abierto=False,
    )
    assert isinstance(dec_desc_r, Abstencion) and dec_desc_r.motivo == dec_desc_p.motivo

    off_p = proto.planear(
        proto.estado(proto.par("L", "MXN")), proto.par("L", "MXN"), "L", "MXN", "off"
    )
    off_r = decide_redistribucion(
        (rec, don), pol, modo="off", evidencia_consumida=False, lote_abierto=False
    )
    assert isinstance(off_r, Abstencion) and off_r.motivo == off_p.motivo
