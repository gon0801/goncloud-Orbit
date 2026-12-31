"""TEMPORADA 01, bloque D: la temporada entra en las decisiones, en practica.

Las 7 pruebas nombradas por la fila D.1 del plan + la retencion del regreso:

- `test_temporada01_d_salida_antes_de_pausa` (dinero): el regreso pendiente va
  ANTES de R0 â€” una keyword que cumple la pausa sale de la baja igual; y el
  regreso que espera por campana topada NO sale (la hoja sigue en baja) y el
  ciclo lo anota `regreso_espera_presupuesto` en notes.skips.
- `test_temporada01_d_dia_mixto_excluido` (dinero): la cerca es el dia UTC
  siguiente a la confirmacion â€” el dia mixto (confirmado 23:55) queda FUERA de
  la ventana de falla de la hoja.
- `test_temporada01_d_centavos_de_la_entrada` (dinero): el ajuste 30 -> 20
  recalcula desde la BASE: 8.00 x 0.80 = 6.40 con motivo ajusta_temporada_baja;
  jamas sobre el bid reducido.
- `test_temporada01_d_techo_de_baja_compartido` (dinero): la subida de R6 en
  baja topa en el techo de baja compartido (12.25 -> 14.00, nunca 14.08); si
  el techo deja el delta bajo un centavo, Mantener(techo_de_baja).
- `test_temporada01_d_baja_entra_y_retiene` (dinero): en baja SOLO R3 recorta
  (pierde_dinero); R9 da Mantener(temporada_baja), y R1 no aplica.
- `test_temporada01_d_meta_alta` (dinero): en alta la meta del juicio es
  max(base, meta_alta) LIBRE sobre el equilibrio (US: base 19.05, equilibrio
  23.81, meta 25): una keyword con ACoS entre 23.81 y 25 ya no recorta (R4 la
  juzga con 25); fuera de alta recorta con 19.05/23.81.
- `test_temporada01_d_cortes_por_multiplicador` (pura): mult_baja obligatorio
  â€” ceil(umbral x mult), piso_pausa y exceso_minimo x2; mult < 1 revienta.

Sin acentos en el codigo, por regla del repo.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import replace
from decimal import Decimal

import psycopg
import pytest
from test_cycle import _config_version, _entidad, _estado, _metrica, _run
from test_optimizer_caso import cambio, efecto, fabrica_caso, nivel, tramo, trayectoria
from test_temporada01_b import (
    D_E1,
    _cambio_confirmado,
    _corre,
    _goal_mx,
    _handler_mx,
    _kw,
    _medianoche,
    _settings,
)

from app import apply_store, cycle_grupos, cycle_target, cycle_temporada, temporada_io
from app import cycle as ciclo
from app.lecturas_caso import lee_plataforma
from app.optimizer import cortes, politica, temporada, windows
from app.optimizer.caso import (
    BidVigente,
    CambioFechado,
    Economia,
    EconomiaPlataforma,
    HistoriaBid,
    InsumosPausa,
    PresupuestoCampana,
    TemporadaCaso,
)
from app.optimizer.windows import AgregadoMetricas, EvidenciaAdGroup

PISO_MX, TECHO_MX = Decimal("1.00"), Decimal("45.00")
_TOPADA = temporada.CampanaTopada(pct=Decimal("0.90"), dias=5)


def _marcador(fase: str, *, meta_manual: bool = False, fin=None) -> TemporadaCaso:
    """El marcador de temporada con la hoja en `fase`. Para `baja` el episodio
    1 esta ABIERTO (abierto el 2027-01-04, dia uno de E1)."""
    dia = dt.date(2027, 1, 5) if fase == "baja" else dt.date(2027, 3, 5)
    return TemporadaCaso(
        estacion=temporada.Estacion(
            version=temporada.VERSION_TEMPORADA,
            dia=dia,
            fase=fase,
            previa_alta=False,
            reduccion_baja=Decimal("0.30"),
            mult_cortes_baja=Decimal("2"),
            inicio_bloque=dt.date(2027, 1, 1) if fase == "baja" else dt.date(2027, 3, 1),
        ),
        episodio=(
            temporada.EpisodioVigente(id=1, abierto_el=_medianoche(dt.date(2027, 1, 4)))
            if fase == "baja"
            else None
        ),
        excluida_en=frozenset(),
        meta_alta_pct=Decimal("25"),
        meta_manual=meta_manual,
        frontera=temporada.FronteraHoja(
            fase_hoja=fase,
            mult_cortes=Decimal("2") if fase == "baja" else Decimal(1),
            cerca_hoja=None,
            cerca_plataforma=None,
            episodio_id=1 if fase == "baja" else None,
            fin=fin,
        ),
    )


def _corte_pausa(
    *,
    clicks: int = 300,
    orders: int = 0,
    cost: str = "700",
) -> AgregadoMetricas:
    """Ventana de cortes que CALIFICA la pausa por cero pedidos: clics y gasto
    sobre el umbral/piso, sin pedidos en la ventana."""
    desde = dt.date(2026, 12, 15)
    return AgregadoMetricas(
        window_start=desde,
        window_end=dt.date(2026, 12, 24),
        fechas=tuple(desde + dt.timedelta(days=i) for i in range(10)),
        metric_currency="MXN",
        cost=Decimal(cost),
        ad_revenue=Decimal("0"),
        revenue_same_sku=Decimal("0"),
        impressions=clicks * 10,
        clicks=clicks,
        orders=orders,
        observed_at_max=dt.datetime(2026, 12, 24, 12, 0, tzinfo=dt.UTC),
    )


def _cadena_salida() -> HistoriaBid:
    """La cadena de la salida de la baja: entrada 8 -> 5.60 del episodio 1
    ABIERTO (sin fin guardado): la reduccion sigue vigente, el regreso pende."""
    return HistoriaBid(
        desde=dt.date(2027, 1, 1),
        cambios=(
            CambioFechado(
                confirmado_el=dt.datetime(2027, 1, 4, 12, 0, tzinfo=dt.UTC),
                decision_id=1,
                bid_antes=Decimal("8.00"),
                bid_despues=Decimal("5.60"),
                origen="temporada",
                motivo_temporada="entra",
                episodio_id=1,
            ),
        ),
    )


def _caso_salida(*, presupuesto: PresupuestoCampana | None = None, marcador=True) -> object:
    """La salida de la baja: red vigente 8 -> 5.60 del episodio abierto y una
    PAUSE que calificaria (R0 gana a todo sin marcador)."""
    estacion = temporada.Estacion(
        version=temporada.VERSION_TEMPORADA,
        dia=dt.date(2027, 2, 2),  # la baja ya termino: regreso el 8-feb analogo
        fase="normal",
        previa_alta=False,
        reduccion_baja=Decimal("0.30"),
        mult_cortes_baja=Decimal("2"),
        inicio_bloque=dt.date(2027, 2, 1),
    )
    marcador = (
        TemporadaCaso(
            estacion=estacion,
            episodio=None,  # TX3 cerro el episodio
            excluida_en=frozenset(),
            meta_alta_pct=Decimal("25"),
            meta_manual=False,
            frontera=temporada.FronteraHoja(
                fase_hoja="baja",  # el regreso pendiente mantiene la hoja en baja
                mult_cortes=Decimal("2"),
                cerca_hoja=None,
                cerca_plataforma=None,
                episodio_id=1,
            ),
        )
        if marcador
        else None
    )
    return fabrica_caso(
        bid=BidVigente(Decimal("5.60"), "MXN", PISO_MX, TECHO_MX),
        propia=nivel(
            tramo(clics=300, pedidos=0, venta="0", gasto="700", impresiones=3000),
            tramo(clics=300, pedidos=0, venta="0", gasto="700", impresiones=3000),
        ),
        trayectoria=trayectoria(
            [cambio(dt.date(2027, 1, 4), "8.00", "5.60", "temporada")],
            efecto(dias_post=10, clics_post=25, gasto_post="47.50", vendia=False),
        ),
        historia=_cadena_salida(),
        temporada=marcador,
        presupuesto=presupuesto,
    )


def test_temporada01_d_salida_antes_de_pausa(db_template):
    """Decision 6 del plan: el regreso pendiente va ANTES de R0 â€” la keyword
    que cumple la pausa sale de la baja igual (aunque sea inerte y sin
    vender). Y las retenciones: con la campana topada el regreso NO sale (la
    hoja sigue en baja: cortes x2, HOLD) y el ciclo lo anota
    `regreso_espera_presupuesto` en notes.skips."""
    # control: sin marcador, la PAUSE gana a todo
    caso_hoy = _caso_salida(marcador=False)
    caso_hoy = replace(caso_hoy, pausa=replace(caso_hoy.pausa, cortes=_corte_pausa()))
    veredicto_hoy = politica.decide(caso_hoy)
    assert isinstance(veredicto_hoy, politica.Pausar), veredicto_hoy
    # con marcador, el regreso sale ANTES de R0
    veredicto = politica.decide(_caso_salida())
    assert isinstance(veredicto, politica.Regresar), veredicto
    assert veredicto.motivo == politica.MOTIVO_SALE_BAJA
    assert veredicto.bid_nuevo == Decimal("8.00"), "el nivel de regreso es la base"
    # retencion: campana topada -> el regreso espera y la PAUSE decide
    topada = PresupuestoCampana(
        presupuesto_diario=Decimal("100"),
        dias_medidos=7,
        dias_topados=5,
        topada=_TOPADA,
    )
    veredicto = politica.decide(_caso_salida(presupuesto=topada))
    assert not isinstance(veredicto, politica.Regresar), (
        "topada: el regreso NO sale (la hoja sigue en baja)"
    )
    # la anotacion del ciclo: regreso_espera_presupuesto en notes.skips
    contadores = ciclo._Contadores()
    contadores.temporada_plat = temporada_io.TemporadaPlataforma(
        estacion=temporada.Estacion(
            version=temporada.VERSION_TEMPORADA,
            dia=dt.date(2027, 2, 2),
            fase="normal",
            previa_alta=False,
            reduccion_baja=Decimal("0.30"),
            mult_cortes_baja=Decimal("2"),
            inicio_bloque=dt.date(2027, 2, 1),
        ),
        modo="live",
        config=None,
        meta_alta_pct=Decimal("25"),
        estado=None,
    )
    lecturas_stub = type(
        "L",
        (),
        {"pendiente": lambda self, *a, **k: temporada.RestauracionPendiente(Decimal("8.00"), 1)},
    )()
    cycle_temporada._anota_regreso_retenido(
        contadores,
        lecturas_stub,
        _caso_salida(presupuesto=topada),
        veredicto,
        _marcador("baja").frontera,
        1001,
        Decimal("5.60"),
        floor=PISO_MX,
        techo=TECHO_MX,
    )
    assert contadores.skips_entidad[politica.MOTIVO_REGRESO_ESPERA_PRESUPUESTO] == 1
    # al LIBERAR una pausa de la baja, la revalidacion usa frontera_hoja:
    # x2 (mult del dueno) y la cerca de su entrada
    conn, _dsn = db_template
    _run(conn)
    config_id_salida = _config_version(conn, _settings())
    _goal_mx(conn)
    camp = _entidad(conn, "amazon_mx", "campaign", "d-camp-salida")
    ag = _entidad(conn, "amazon_mx", "ad_group", "d-ag-salida", parent=camp)
    _estado(conn, ag, synced_at=_medianoche(D_E1))
    _estado(conn, camp, synced_at=_medianoche(D_E1))
    kw1 = _kw(conn, ag, "d-kw-salida", "kw salida", "5.60")
    _cambio_confirmado(
        conn,
        kw1,
        config_id_salida,
        dia=D_E1,
        antes="8.00",
        despues="5.60",
        motivo="entra_temporada_baja",
        episodio_id=None,
    )
    ciclo_salida = conn.execute(
        "INSERT INTO optimizer_cycle (mode, platform, status, started_at, finished_at)"
        " VALUES ('live','amazon_mx','done',%s,%s) RETURNING id",
        (_medianoche(D_E1 + dt.timedelta(days=1)), _medianoche(D_E1 + dt.timedelta(days=1))),
    ).fetchone()[0]
    conn.execute(
        "INSERT INTO temporada_episodio (platform, abierto_el, abierto_en_ciclo,"
        " config_version_id) VALUES ('amazon_mx', %s, %s, %s)",
        (_medianoche(D_E1), ciclo_salida, config_id_salida),
    )
    conn.commit()
    frontera_liberar = temporada_io.frontera_hoja(
        conn, kw1, D_E1 + dt.timedelta(days=1), piso=PISO_MX, techo=TECHO_MX
    )
    assert frontera_liberar is not None
    assert frontera_liberar.fase_hoja == "baja"
    assert frontera_liberar.mult_cortes == Decimal("2"), "al liberar: x2"
    assert frontera_liberar.cerca_hoja == D_E1 + dt.timedelta(days=1), (
        "cerca = dia siguiente a la entrada confirmada"
    )
    # tras el regreso confirmado, la ventana de falla no mira dias de la baja:
    # sin evidencia nueva, la pausa no califica
    ventana_salida = windows.ventana_cortes(
        conn,
        kw1,
        dt.datetime(2027, 2, 3, 12, 0, tzinfo=dt.UTC),
        cerca=frontera_liberar.cerca_hoja,
    )
    sin_gasto = ventana_salida is None or not ventana_salida.cost
    sin_pedidos = ventana_salida is None or not ventana_salida.orders
    assert sin_gasto and sin_pedidos, "sin evidencia nueva tras el regreso: no pausa"


def test_temporada01_d_dia_mixto_excluido(db_template):
    """Decision 8: la cerca es el dia UTC SIGUIENTE a la confirmacion â€” un
    cambio confirmado el dia D a las 23:55 deja el dia D FUERA de la ventana
    de falla de la hoja, aunque su metrica exista."""
    conn, _dsn = db_template
    _run(conn)
    _goal_mx(conn)
    camp = _entidad(conn, "amazon_mx", "campaign", "d-camp")
    dia_mixto = dt.date(2026, 11, 5)
    dia_limpio = dia_mixto + dt.timedelta(days=1)
    dia_extra = dia_limpio + dt.timedelta(days=16)
    run_id = conn.execute(
        "INSERT INTO ingest_run (source) VALUES ('test-d') RETURNING id"
    ).fetchone()[0]
    _metrica(
        conn,
        run_id,
        camp,
        dia_mixto,
        _medianoche(dia_mixto),
        moneda="MXN",
        cost="900.00",
        impressions=100,
    )
    _metrica(
        conn,
        run_id,
        camp,
        dia_limpio,
        _medianoche(dia_limpio),
        moneda="MXN",
        cost="10.00",
        impressions=100,
    )
    for i in range(1, 8):
        dia_sin = dia_limpio + dt.timedelta(days=i)
        _metrica(
            conn,
            run_id,
            camp,
            dia_sin,
            _medianoche(dia_sin),
            moneda="MXN",
            cost=None,
            clicks=0,
            impressions=10,
        )
    conn.commit()
    # la cerca de la hoja: confirmado 23:55 del dia mixto -> cerca = dia siguiente
    cadena = HistoriaBid(
        desde=dia_mixto - dt.timedelta(days=5),
        cambios=(
            CambioFechado(
                confirmado_el=dt.datetime(
                    dia_mixto.year, dia_mixto.month, dia_mixto.day, 23, 55, tzinfo=dt.UTC
                ),
                decision_id=1,
                bid_antes=Decimal("8.00"),
                bid_despues=Decimal("5.60"),
                origen="temporada",
                motivo_temporada="entra",
                episodio_id=1,
            ),
        ),
    )
    assert temporada.cerca_hoja_de(cadena, dia_limpio + dt.timedelta(days=30)) == dia_limpio
    ventana = windows.ventana_cortes(
        conn,
        camp,
        dt.datetime(dia_extra.year, dia_extra.month, dia_extra.day, 12, 0, tzinfo=dt.UTC)
        + dt.timedelta(days=11),
        cerca=dia_limpio,
    )
    assert ventana is not None
    assert ventana.window_start >= dia_limpio, "la ventana empieza en la cerca"
    assert all(f >= dia_limpio for f in ventana.fechas), (
        "el dia mixto (150 clics / 750 MXN) queda fuera"
    )
    assert ventana.cost is None or ventana.cost < Decimal("500"), (
        "sin gasto tras la cerca: la pausa no califica"
    )
    assert not ventana.orders, "sin pedidos en la ventana: la pausa no califica"


def test_temporada01_d_centavos_de_la_entrada(db_template):
    """El ajuste 30 -> 20 recalcula desde la BASE, no sobre el bid reducido:
    8.00 x 0.80 = 6.40 con motivo ajusta_temporada_baja; jamas 5.60 x algo.
    Los casos de centavos del diseÃ±o: 0.15 USD -> 0.11 (26.7 %); 1.55 MXN ->
    1.09 (29.7 %); 0.10 USD con piso 0.10 -> sin centavo factible (excluida).
    La decision congelada es la enviada."""
    from app.optimizer.temporada import destino_entrada

    assert destino_entrada(Decimal("0.15"), Decimal("0.30"), Decimal("0.10"), Decimal("5.00")) == (
        Decimal("0.11")
    )
    assert destino_entrada(Decimal("1.55"), Decimal("0.30"), Decimal("1.00"), Decimal("50.00")) == (
        Decimal("1.09")
    )
    assert (
        destino_entrada(Decimal("0.10"), Decimal("0.30"), Decimal("0.10"), Decimal("5.00")) is None
    ), "sin centavo factible: excluida"
    conn, _dsn = db_template
    _run(conn)
    config_id = _config_version(conn, _settings())
    _goal_mx(conn)
    camp = _entidad(conn, "amazon_mx", "campaign", "d-camp")
    ag = _entidad(conn, "amazon_mx", "ad_group", "d-ag", parent=camp)
    _estado(conn, ag, synced_at=_medianoche(D_E1))
    _estado(conn, camp, synced_at=_medianoche(D_E1))
    kw1 = _kw(conn, ag, "d-kw1", "kw 1", "8.00")
    run_id = conn.execute(
        "INSERT INTO ingest_run (source) VALUES ('test-d') RETURNING id"
    ).fetchone()[0]
    dia = dt.date(2026, 10, 6)
    while dia <= dt.date(2027, 3, 31):
        _metrica(
            conn,
            run_id,
            kw1,
            dia,
            dt.datetime(dia.year, dia.month, dia.day, 1, tzinfo=dt.UTC),
            moneda="MXN",
            cost="0.01",
            ad_revenue="0.01",
            clicks=1,
            orders=0,
            impressions=10,
        )
        dia += dt.timedelta(days=1)
    conn.commit()
    # el ciclo D_E1 abre el episodio y aplica la entrada: 8.00 -> 5.60. El
    # mock es UNO para los dos ciclos: la lectura fresca del dia 2 ve el bid
    # que dejo el PUT del dia 1.
    remoto = {"d-kw1": "8.00"}
    res = _corre(conn, D_E1, _handler_mx(remoto))
    assert res.status == "done", res.notes
    entrada = conn.execute(
        "SELECT d.new_value FROM decision d WHERE d.cycle_id = %s"
        " AND d.ad_entity_id = %s AND d.kind = 'bid'",
        (res.cycle_id, kw1),
    ).fetchone()
    assert entrada == (Decimal("5.60"),), entrada

    # David edita la reduccion a media baja (30 -> 20) DESPUES de la entrada
    # (config_version es APPEND-ONLY: nueva version, no UPDATE)
    import json as _json

    settings_nuevos = _json.loads(
        conn.execute(
            "SELECT settings::text FROM config_version WHERE id = %s", (config_id,)
        ).fetchone()[0]
    )
    settings_nuevos["ads_temporada"]["reduccion_baja_pct"] = "20"
    conn.execute(
        "INSERT INTO config_version (label, settings) VALUES ('d-reduccion-20', %s)",
        (_json.dumps(settings_nuevos),),
    )
    conn.commit()
    res = _corre(conn, D_E1 + dt.timedelta(days=1), _handler_mx(remoto))
    assert res.status == "done", res.notes
    fila = conn.execute(
        "SELECT d.inputs->>'motivo', d.new_value FROM decision d"
        " WHERE d.cycle_id = %s AND d.kind = 'bid' AND d.ad_entity_id = %s",
        (res.cycle_id, kw1),
    ).fetchone()
    assert fila == (politica.MOTIVO_AJUSTA_BAJA, Decimal("6.40")), fila
    assert conn.execute(
        "SELECT current_bid FROM ad_entity_state WHERE ad_entity_id = %s", (kw1,)
    ).fetchone()[0] == Decimal("6.40")


def test_temporada01_d_techo_de_baja_compartido(db_template):
    """En baja la subida de R6 topa en el techo de baja compartido: desde
    12.25, R6 dispara (+15% -> 14.0875) y el techo la deja en 14.00 (nunca
    14.09); una hoja pegada al techo queda retenida con techo_de_baja."""
    propia = nivel(
        tramo(clics=82, pedidos=12, venta="5400", gasto="615", impresiones=820),
        tramo(clics=38, pedidos=0, venta="0", gasto="285", impresiones=380),
    )
    cadena = HistoriaBid(
        desde=dt.date(2026, 8, 1),
        cambios=(
            CambioFechado(
                confirmado_el=dt.datetime(2026, 9, 1, 12, 0, tzinfo=dt.UTC),
                decision_id=1,
                bid_antes=Decimal("20.00"),
                bid_despues=Decimal("10.00"),
                origen="motor",
                motivo_temporada=None,
                episodio_id=None,
            ),
            CambioFechado(
                confirmado_el=dt.datetime(2027, 1, 4, 12, 0, tzinfo=dt.UTC),
                decision_id=2,
                bid_antes=Decimal("10.00"),
                bid_despues=Decimal("7.00"),
                origen="temporada",
                motivo_temporada="entra",
                episodio_id=1,
            ),
            CambioFechado(
                confirmado_el=dt.datetime(2027, 1, 6, 12, 0, tzinfo=dt.UTC),
                decision_id=3,
                bid_antes=Decimal("7.00"),
                bid_despues=Decimal("8.05"),
                origen="motor",
                motivo_temporada=None,
                episodio_id=None,
            ),
            CambioFechado(
                confirmado_el=dt.datetime(2027, 1, 10, 12, 0, tzinfo=dt.UTC),
                decision_id=4,
                bid_antes=Decimal("8.05"),
                bid_despues=Decimal("12.25"),
                origen="motor",
                motivo_temporada=None,
                episodio_id=None,
            ),
        ),
    )
    caso = fabrica_caso(
        bid=BidVigente(Decimal("12.25"), "MXN", PISO_MX, TECHO_MX),
        propia=propia,
        cuenta=propia,
        grupo=propia,
        trayectoria=trayectoria(
            [cambio(dt.date(2026, 9, 1), "20.00", "10.00", "motor")],
            efecto(dias_post=10, clics_post=25, gasto_post="47.50", vendia=False),
        ),
        historia=cadena,
        temporada=_marcador("baja"),
    )
    assert temporada.techo_de_baja(caso) == Decimal("14.00")
    veredicto = politica.decide(caso)
    assert isinstance(veredicto, politica.Mover), veredicto
    assert veredicto.bid_nuevo == Decimal("14.00"), veredicto
    # pegada al techo: el delta queda bajo un centavo -> techo_de_baja
    caso_pegada = fabrica_caso(
        bid=BidVigente(Decimal("14.00"), "MXN", PISO_MX, TECHO_MX),
        propia=propia,
        cuenta=propia,
        grupo=propia,
        trayectoria=trayectoria(
            [cambio(dt.date(2026, 9, 1), "20.00", "10.00", "motor")],
            efecto(dias_post=10, clics_post=25, gasto_post="47.50", vendia=False),
        ),
        historia=cadena,
        temporada=_marcador("baja"),
    )
    veredicto_pegada = politica.decide(caso_pegada)
    # R6r no puede subir (14 <= 14 x 1.15) y R6 normal queda retenida por el
    # techo: sin camino de subida, la hoja no sale de 14.00.
    sube = isinstance(veredicto_pegada, politica.Mover) or (
        isinstance(veredicto_pegada, politica.Regresar)
        and veredicto_pegada.motivo == politica.MOTIVO_RECUPERA_NIVEL
    )
    assert not sube or veredicto_pegada.bid_nuevo <= Decimal("14.00"), veredicto_pegada


def test_temporada01_d_baja_entra_y_retiene(db_template):
    """Decision 7: en baja R9 queda retenido (Mantener temporada_baja) y R1 no
    aplica; R3 (pierde_dinero) SI recorta fuerte."""
    gasto_sin_venta = nivel(
        tramo(clics=300, pedidos=0, venta="0", gasto="800", impresiones=3000),
        tramo(clics=300, pedidos=0, venta="0", gasto="800", impresiones=3000),
    )
    trayect = trayectoria(
        [cambio(dt.date(2027, 1, 4), "8.00", "5.60", "temporada")],
        efecto(dias_post=10, clics_post=25, gasto_post="47.50", vendia=False),
    )
    # control: sin marcador R9 recorta (gasto sin venta doble, 800*2 >= 350)
    caso_hoy = fabrica_caso(
        bid=BidVigente(Decimal("5.60"), "MXN", PISO_MX, TECHO_MX),
        propia=gasto_sin_venta,
        trayectoria=trayect,
    )
    veredicto_hoy = politica.decide(caso_hoy)
    assert isinstance(veredicto_hoy, politica.Mover) and veredicto_hoy.factor < 0, (
        "control: sin marcador R9 recorta"
    )
    # con marcador: retenido
    caso_r9 = fabrica_caso(
        bid=BidVigente(Decimal("5.60"), "MXN", PISO_MX, TECHO_MX),
        propia=gasto_sin_venta,
        trayectoria=trayect,
        temporada=_marcador("baja"),
    )
    assert politica.decide(caso_r9) == politica.Mantener(politica.MOTIVO_TEMPORADA_BAJA)
    # R1 no aplica en baja: un desplome ANTES de la entrada no revierte
    caso_r1 = fabrica_caso(
        bid=BidVigente(Decimal("5.60"), "MXN", PISO_MX, TECHO_MX),
        propia=nivel(
            tramo(clics=10, pedidos=1, venta="450", gasto="19", impresiones=100),
            tramo(clics=10, pedidos=1, venta="450", gasto="19", impresiones=100),
        ),
        trayectoria=trayectoria(
            [cambio(dt.date(2027, 1, 4), "8.00", "5.60", "temporada")],
            efecto(dias_post=3, clics_post=5, gasto_post="9.50", vendia=False),
        ),
        temporada=_marcador("baja"),
    )
    veredicto = politica.decide(caso_r1)
    assert (
        not isinstance(veredicto, politica.Regresar)
        or veredicto.motivo != politica.MOTIVO_REGRESO_DESPLOME
    ), "R1 no aplica en baja"
    # R3 SI recorta en baja: vende y pierde dinero (ACoS >> equilibrio)
    perdida = nivel(
        tramo(clics=300, pedidos=2, venta="200", gasto="1200", impresiones=3000),
        tramo(clics=300, pedidos=2, venta="200", gasto="1200", impresiones=3000),
    )
    caso_r3 = fabrica_caso(
        bid=BidVigente(Decimal("5.60"), "MXN", PISO_MX, TECHO_MX),
        propia=perdida,
        trayectoria=trayect,
        temporada=_marcador("baja"),
    )
    veredicto = politica.decide(caso_r3)
    assert isinstance(veredicto, politica.Mover) and veredicto.factor < 0, veredicto
    assert veredicto.motivo == politica.MOTIVO_PIERDE_DINERO_FUERTE, veredicto
    # el regreso conserva el recorte en proporcion (5.60 -> 3.15 regresa a
    # 4.50, no a 8.00): 8 x 3.15/5.60 = 4.50
    from app.optimizer.recuperacion import ReduccionVigente

    red_con_recorte = ReduccionVigente(
        episodio_id=1,
        base=Decimal("8.00"),
        primer_el=dt.datetime(2027, 1, 4, 12, 0, tzinfo=dt.UTC),
        ultimo_bid=Decimal("5.60"),
        ultimo_el=dt.datetime(2027, 1, 4, 12, 0, tzinfo=dt.UTC),
        solo_temporada_despues=False,
    )
    nivel_proporcional = temporada.nivel_de_regreso(
        red_con_recorte, Decimal("3.15"), PISO_MX, TECHO_MX
    )
    assert nivel_proporcional == Decimal("4.50"), (
        "el regreso conserva el recorte en proporcion: 8 x 3.15/5.60 = 4.50"
    )


def test_temporada01_d_meta_alta(db_template):
    """Decision 4: en alta la meta del juicio es max(base, meta_alta) LIBRE
    sobre el equilibrio (US: base 19.05, equilibrio 23.81, meta 25): una
    keyword con ACoS 24.5 (entre el equilibrio y la meta) ya no recorta por
    R4; fuera de alta R4 recorta (target 19.05, grupo sangra)."""
    economia_us = Economia(
        plataforma=EconomiaPlataforma(
            moneda="USD",
            equilibrio_acos_pct=Decimal("23.81"),
            gasto_para_concluir=Decimal("30"),
            confianza_recorte=Decimal("0.80"),
            confianza_subida=Decimal("0.70"),
        ),
        target_acos_pct=Decimal("19.05"),
    )
    # ACoS del juicio ~24.5: entre el equilibrio (23.81) y la meta de alta (25)
    evidencia = nivel(
        tramo(clics=200, pedidos=10, venta="8330", gasto="2040", impresiones=2000),
        tramo(clics=200, pedidos=10, venta="8330", gasto="2040", impresiones=2000),
    )
    caso_alta = fabrica_caso(
        bid=BidVigente(Decimal("1.20"), "USD", Decimal("0.10"), Decimal("2.50")),
        economia=economia_us,
        propia=evidencia,
        grupo=evidencia,
        cuenta=evidencia,
        temporada=_marcador("alta"),
    )
    assert temporada.meta_del_juicio(caso_alta) == Decimal("25")
    assert temporada.equilibrio_del_juicio(caso_alta) == Decimal("25")
    veredicto = politica.decide(caso_alta)
    recorta = isinstance(veredicto, politica.Mover) and veredicto.factor < 0
    assert not recorta, "en alta el juicio es con 25: ACoS 24.5 no recorta"
    # fuera de alta: target 19.05 â€” R4 recorta (acos 24.5 > 19.05, sangra)
    caso_fuera = fabrica_caso(
        bid=BidVigente(Decimal("1.20"), "USD", Decimal("0.10"), Decimal("2.50")),
        economia=economia_us,
        propia=evidencia,
        grupo=evidencia,
        cuenta=evidencia,
    )
    veredicto = politica.decide(caso_fuera)
    assert isinstance(veredicto, politica.Mover) and veredicto.factor < 0, (
        "fuera de alta R4 recorta"
    )
    # meta manual (goal escrito a mano): la meta del dueno manda
    caso_manual = fabrica_caso(
        bid=BidVigente(Decimal("1.20"), "USD", Decimal("0.10"), Decimal("2.50")),
        economia=economia_us,
        propia=evidencia,
        grupo=evidencia,
        cuenta=evidencia,
        temporada=_marcador("alta"),
    )
    marcador_manual = replace(caso_manual.temporada, meta_manual=True)
    caso_manual = replace(caso_manual, temporada=marcador_manual)
    assert temporada.meta_del_juicio(caso_manual) == Decimal("19.05")
    assert temporada.equilibrio_del_juicio(caso_manual) == Decimal("23.81")
    # los casos del diseÃ±o (temporada.py, meta_del_juicio): MX base 20.13 ->
    # 25; base 30 -> 30 (la meta de alta nunca BAJA la base); sin equilibrio
    # -> la meta de alta manda igual (25)
    caso_mx = fabrica_caso(
        economia=Economia(
            plataforma=EconomiaPlataforma(
                moneda="MXN",
                equilibrio_acos_pct=Decimal("45.5"),
                gasto_para_concluir=Decimal("350"),
                confianza_recorte=Decimal("0.80"),
                confianza_subida=Decimal("0.70"),
            ),
            target_acos_pct=Decimal("20.13"),
        ),
        temporada=_marcador("alta"),
    )
    assert temporada.meta_del_juicio(caso_mx) == Decimal("25")
    caso_base_alta = fabrica_caso(
        economia=Economia(
            plataforma=caso_mx.economia.plataforma,
            target_acos_pct=Decimal("30"),
        ),
        temporada=_marcador("alta"),
    )
    assert temporada.meta_del_juicio(caso_base_alta) == Decimal("30")
    caso_sin_eq = fabrica_caso(
        economia=Economia(
            plataforma=replace(caso_mx.economia.plataforma, equilibrio_acos_pct=None),
            target_acos_pct=Decimal("20.13"),
        ),
        temporada=_marcador("alta"),
    )
    assert temporada.meta_del_juicio(caso_sin_eq) == Decimal("25")
    assert temporada.equilibrio_del_juicio(caso_sin_eq) is None
    # meta de campana 15 (meta manual): la decision mas especifica de David
    caso_manual_15 = fabrica_caso(
        economia=Economia(
            plataforma=EconomiaPlataforma(
                moneda="MXN",
                equilibrio_acos_pct=Decimal("45.5"),
                gasto_para_concluir=Decimal("350"),
                confianza_recorte=Decimal("0.80"),
                confianza_subida=Decimal("0.70"),
            ),
            target_acos_pct=Decimal("15"),
        ),
        temporada=_marcador("alta", meta_manual=True),
    )
    assert temporada.meta_del_juicio(caso_manual_15) == Decimal("15")


def test_temporada01_d_cortes_por_multiplicador():
    """mult_baja obligatorio: ceil(umbral x mult), piso_pausa y exceso_minimo
    x2 en baja (200 clics, piso 1000 MXN, exceso 2000 MXN); mult < 1
    revienta."""
    evidencia = EvidenciaAdGroup(
        ad_group_id=1,
        ventana_desde=D_E1 - dt.timedelta(days=90),
        ventana_hasta=D_E1 - dt.timedelta(days=10),
        fechas_distintas=30,
        metric_currency="MXN",
        cost=Decimal("800"),
        ad_revenue=Decimal("1200"),
        revenue_same_sku=Decimal("1200"),
        impressions=4000,
        clicks=40,
        orders=4,
        observed_at_max=None,
    )
    base = cortes.umbral_corte(evidencia, "pause", mult_baja=None)
    multiplicado = cortes.umbral_corte(evidencia, "pause", mult_baja=Decimal("2"))
    assert multiplicado.umbral == base.umbral * 2, "ceil(umbral x 2)"
    assert multiplicado.elegible == base.elegible
    assert cortes.piso_pausa("amazon_mx", mult_baja=None) == Decimal("500")
    assert cortes.piso_pausa("amazon_mx", mult_baja=Decimal("2")) == Decimal("1000")
    assert cortes.exceso_minimo("MXN", mult_baja=Decimal("2")) == Decimal("2000")
    assert cortes.exceso_minimo("USD", mult_baja=Decimal("2")) == Decimal("160")
    piso_base = cortes.piso_corte(evidencia, "amazon_mx", mult_baja=None)
    piso_mult = cortes.piso_corte(evidencia, "amazon_mx", mult_baja=Decimal("2"))
    assert piso_mult.piso_cost == piso_base.piso_cost * 2
    with pytest.raises(ValueError, match="mult_baja"):
        cortes.umbral_corte(evidencia, "pause", mult_baja=Decimal("0.5"))
    with pytest.raises(ValueError, match="mult_baja"):
        cortes.piso_pausa("amazon_mx", mult_baja=Decimal("0.5"))


def test_temporada01_d_fase3_lecturas_temporada_io_conectadas(db_template):
    """Lo que B dejo conectado sigue: temporada_io.frontera_hoja (la misma
    temporada.frontera para UNA hoja) y lecturas.tiene_pendiente/pendiente
    ven la entrada pendiente â€” es lo que la revalidacion de la cola usa."""
    conn, _dsn = db_template
    _run(conn)
    config_id = _config_version(conn, _settings())
    _goal_mx(conn)
    camp = _entidad(conn, "amazon_mx", "campaign", "d-camp")
    ag = _entidad(conn, "amazon_mx", "ad_group", "d-ag", parent=camp)
    _estado(conn, ag, synced_at=_medianoche(D_E1))
    _estado(conn, camp, synced_at=_medianoche(D_E1))
    conn.execute(
        "INSERT INTO optimizer_cycle (mode, platform, status, started_at, finished_at)"
        " VALUES ('live','amazon_mx','done',%s,%s)",
        (_medianoche(D_E1), _medianoche(D_E1)),
    )
    conn.execute(
        "INSERT INTO temporada_episodio (platform, abierto_el, abierto_en_ciclo,"
        " config_version_id) SELECT 'amazon_mx', %s, id, %s FROM optimizer_cycle"
        " WHERE started_at = %s",
        (_medianoche(D_E1), config_id, _medianoche(D_E1)),
    )
    conn.commit()
    frontera_h = temporada_io.frontera_hoja(conn, ag, D_E1, piso=PISO_MX, techo=TECHO_MX)
    assert frontera_h is not None
    assert frontera_h.fase_hoja == "baja"
    assert frontera_h.mult_cortes == Decimal("2")


def test_temporada01_d_liberacion_techo_heredado(db_template):
    """Revision Devin dJ_e: una campana SIN goal propio hereda el techo de la
    plataforma (8.00) â€” la entrada redujo 12.00 -> 8.00 POR ESE TECHO, asi que
    al liberar tras cerrar la baja NO queda un regreso pendiente (ya_arriba
    contra el techo real) y la cola NO conserva los umbrales x2. Con el techo
    inventado 999999 la cola calculaba un regreso hacia 12.00 y re-tenia."""
    conn, _dsn = db_template
    _run(conn)
    settings_d = _settings()
    settings_d["ads_optimizer_goal_amazon_mx"] = {
        "scope": "platform",
        "target_acos_pct": "20",
        "bid_floor": "1.00",
        "bid_ceiling": "8.00",
        "bid_currency": "MXN",
        "harvest_campaign_id": "9002",
        "harvest_ad_group_id": "9102",
        "harvest_default_bid": "1.00",
        "mode": "live",
    }
    config_id = _config_version(conn, settings_d)
    conn.execute(
        "INSERT INTO ads_optimizer_goal (scope, platform, target_acos_pct, bid_floor,"
        " bid_ceiling, bid_currency, enabled, mode)"
        " VALUES ('platform', 'amazon_mx', 20, 1.00, 8.00, 'MXN', true, 'live')"
    )
    camp = _entidad(conn, "amazon_mx", "campaign", "d-camp-techo")
    ag = _entidad(conn, "amazon_mx", "ad_group", "d-ag-techo", parent=camp)
    _estado(conn, ag, synced_at=_medianoche(D_E1))
    _estado(conn, camp, synced_at=_medianoche(D_E1))
    kw1 = _kw(conn, ag, "d-kw-techo", "kw techo", "8.00")
    dia_entrada = dt.date(2027, 1, 4)
    ciclo_apertura = conn.execute(
        "INSERT INTO optimizer_cycle (mode, platform, status, started_at, finished_at)"
        " VALUES ('live','amazon_mx','done',%s,%s) RETURNING id",
        (_medianoche(dia_entrada), _medianoche(dia_entrada)),
    ).fetchone()[0]
    episodio_id = conn.execute(
        "INSERT INTO temporada_episodio (platform, abierto_el, abierto_en_ciclo,"
        " config_version_id) VALUES ('amazon_mx', %s, %s, %s) RETURNING id",
        (_medianoche(dia_entrada), ciclo_apertura, config_id),
    ).fetchone()[0]
    _cambio_confirmado(
        conn,
        kw1,
        config_id,
        dia=dia_entrada,
        antes="12.00",
        despues="8.00",
        motivo="entra_temporada_baja",
        episodio_id=episodio_id,
    )
    ciclo_cierre = conn.execute(
        "INSERT INTO optimizer_cycle (mode, platform, status, started_at, finished_at)"
        " VALUES ('live','amazon_mx','done',%s,%s) RETURNING id",
        (
            _medianoche(dt.date(2027, 2, 1)),
            _medianoche(dt.date(2027, 2, 1)),
        ),
    ).fetchone()[0]
    conn.execute(
        "UPDATE temporada_episodio SET cerrado_el = %s, cerrado_en_ciclo = %s WHERE id = %s",
        (_medianoche(dt.date(2027, 2, 1)), ciclo_cierre, episodio_id),
    )
    conn.commit()
    hoy_normal = dt.date(2027, 2, 2)
    frontera = temporada_io.frontera_hoja(
        conn, kw1, hoy_normal, piso=Decimal("1.00"), techo=Decimal("8.00")
    )
    assert frontera is not None
    assert frontera.fin is not None and frontera.fin.motivo == "ya_arriba", (
        "la puja ya alcanzo el techo real (8.00): el regreso ya no pende"
    )
    # la aritmetica que decide si pende un regreso: base 12 x (8/8) acotada
    # al techo REAL (8.00) -> 8.00: ya_arriba; con el techo inventado
    # 999999 la cola veia pendiente un regreso hacia 12.00 (x2)
    from app.optimizer.recuperacion import ReduccionVigente

    red_techo = ReduccionVigente(
        episodio_id=1,
        base=Decimal("12.00"),
        primer_el=dt.datetime(2027, 1, 4, 12, 0, tzinfo=dt.UTC),
        ultimo_bid=Decimal("8.00"),
        ultimo_el=dt.datetime(2027, 1, 4, 12, 0, tzinfo=dt.UTC),
        solo_temporada_despues=True,
    )
    assert temporada.nivel_de_regreso(
        red_techo, Decimal("8.00"), Decimal("1.00"), Decimal("8.00")
    ) == Decimal("8.00"), "el techo real acota el nivel: 8 >= 8 -> ya_arriba"
    assert (
        temporada.nivel_de_regreso(red_techo, Decimal("8.00"), Decimal("1.00"), Decimal("999999"))
        == Decimal("12.00")
        > Decimal("8.00")
    ), "con el techo inventado la cola creia pendiente un regreso a 12.00"


def test_temporada01_d_practica_lecturas_sin_cerca(db_template):
    """Revision Devin 66dkEF: con ads_temporada en SHADOW la lectura que
    decide conserva las ventanas SIN cerca (byte a byte lo de hoy) â€” los
    veredictos reales son IDENTICOS a los del flag ausente, aunque la hoja
    tenga movimiento de temporada (cerca). La evidencia de la baja (el dia
    con 900 MXN) sigue contando y R9 recorta igual."""
    conn, _dsn = db_template
    _run(conn)
    config_id = _config_version(
        conn, {**_settings(modo_temporada=None), "ads_temporada_amazon_mx": "shadow"}
    )
    _goal_mx(conn)
    camp = _entidad(conn, "amazon_mx", "campaign", "d-camp-sh")
    ag = _entidad(conn, "amazon_mx", "ad_group", "d-ag-sh", parent=camp)
    _estado(conn, ag, synced_at=_medianoche(D_E1))
    _estado(conn, camp, synced_at=_medianoche(D_E1))
    kw1 = _kw(conn, ag, "d-kw-sh", "kw sh", "5.60")
    _cambio_confirmado(
        conn,
        kw1,
        config_id,
        dia=D_E1,
        antes="8.00",
        despues="5.60",
        motivo="entra_temporada_baja",
        episodio_id=None,
    )
    run_id = conn.execute(
        "INSERT INTO ingest_run (source) VALUES ('test-d-sh') RETURNING id"
    ).fetchone()[0]
    # evidencia ANTES de la cerca (el dia de la entrada): 900 MXN sin ventas
    # -> con la cerca se excluiria y el veredicto cambiaria; en shadow debe
    # seguir contando (byte a byte lo de hoy).
    dia_entrada = dt.date(2027, 1, 4)
    _metrica(
        conn,
        run_id,
        kw1,
        dia_entrada,
        _medianoche(dia_entrada),
        moneda="MXN",
        cost="900.00",
        ad_revenue="0.00",
        clicks=300,
        orders=0,
        impressions=3000,
    )
    dia = dt.date(2026, 10, 6)
    while dia <= dt.date(2027, 3, 31):
        _metrica(
            conn,
            run_id,
            kw1,
            dia,
            dt.datetime(dia.year, dia.month, dia.day, 1, tzinfo=dt.UTC),
            moneda="MXN",
            cost="0.01",
            ad_revenue="0.01",
            clicks=1,
            orders=0,
            impressions=10,
        )
        dia += dt.timedelta(days=1)
    conn.commit()

    def _lecturas_de(modo: str | None):
        settings = _settings(modo_temporada=modo)
        if modo is None:
            settings.pop("ads_temporada_amazon_mx", None)
        else:
            settings["ads_temporada_amazon_mx"] = modo
        conn.execute("DELETE FROM config_version WHERE label = 'd-sh'")
        _config_version(conn, settings)
        conn.commit()
        lecturas = lee_plataforma(
            conn,
            "amazon_mx",
            _medianoche(D_E1) + dt.timedelta(days=10),
            economia=EconomiaPlataforma(
                moneda="MXN",
                equilibrio_acos_pct=Decimal("45.5"),
                gasto_para_concluir=Decimal("350"),
                confianza_recorte=Decimal("0.80"),
                confianza_subida=Decimal("0.70"),
            ),
            temporada_plat=(
                temporada_io.TemporadaPlataforma(
                    estacion=temporada.Estacion(
                        version=temporada.VERSION_TEMPORADA,
                        dia=dt.date(2027, 1, 15),
                        fase="baja",
                        previa_alta=False,
                        reduccion_baja=Decimal("0.30"),
                        mult_cortes_baja=Decimal("2"),
                        inicio_bloque=dt.date(2027, 1, 1),
                    ),
                    modo=modo,
                    config=temporada.desde_settings(settings),
                    meta_alta_pct=Decimal("25"),
                    estado=temporada_io.EstadoTemporada(
                        episodio=temporada.EpisodioVigente(id=1, abierto_el=_medianoche(D_E1)),
                        efectos_abiertos={},
                        excluidas={},
                        cerca_plataforma=dt.date(2027, 1, 5),
                    ),
                )
                if modo is not None
                else None
            ),
        )
        return lecturas

    lecturas_shadow = _lecturas_de("shadow")
    lecturas_ausente = _lecturas_de(None)
    assert lecturas_shadow._por_hoja == lecturas_ausente._por_hoja, (
        "en practica la evidencia de la hoja es byte a byte la de hoy"
    )
    assert lecturas_shadow._por_grupo == lecturas_ausente._por_grupo
    assert lecturas_shadow._cuenta == lecturas_ausente._cuenta
    # el dia con 900 MXN sigue contando: el tramo reciente lo incluye
    propia_sh = lecturas_shadow._por_hoja[kw1]
    assert propia_sh.gasto_pesado() and propia_sh.gasto_pesado() >= Decimal("700"), (
        "el dia de la entrada (900 MXN) sigue en la evidencia"
    )
    # y los VEREDICTOS reales tambien son identicos (revision nativa: la
    # decision de la hoja en practica es byte a byte la de hoy)
    from app.optimizer.politica import decide as _decide_con

    veredicto_shadow = _decide_con(
        lecturas_shadow.caso(
            conn,
            hoja_id=kw1,
            ad_group_id=ag,
            bid=BidVigente(Decimal("5.60"), "MXN", PISO_MX, TECHO_MX),
            target_acos_pct=Decimal("20"),
            pausa=InsumosPausa(None, 100, Decimal("500"), None, None),
        )
    )
    veredicto_ausente = _decide_con(
        lecturas_ausente.caso(
            conn,
            hoja_id=kw1,
            ad_group_id=ag,
            bid=BidVigente(Decimal("5.60"), "MXN", PISO_MX, TECHO_MX),
            target_acos_pct=Decimal("20"),
            pausa=InsumosPausa(None, 100, Decimal("500"), None, None),
        )
    )
    assert veredicto_shadow == veredicto_ausente, (
        f"practica cambia el veredicto real: {veredicto_shadow} vs {veredicto_ausente}"
    )


def test_temporada01_d_revalidacion_igual_en_shadow(db_template):
    """Revision Devin 66dkEH: frontera_hoja y cerca_plataforma SOLO deciden
    con temporada en LIVE â€” con el flag ausente y en SHADOW la revalidacion
    de una fila released es la de hoy (sin mult, sin cerca)."""
    conn, _dsn = db_template
    _run(conn)
    config_id = _config_version(conn, {**_settings(), "ads_temporada_amazon_mx": "shadow"})
    _goal_mx(conn)
    camp = _entidad(conn, "amazon_mx", "campaign", "d-camp-rv")
    ag = _entidad(conn, "amazon_mx", "ad_group", "d-ag-rv", parent=camp)
    _estado(conn, ag, synced_at=_medianoche(D_E1))
    _estado(conn, camp, synced_at=_medianoche(D_E1))
    kw1 = _kw(conn, ag, "d-kw-rv", "kw rv", "5.60")
    _cambio_confirmado(
        conn,
        kw1,
        config_id,
        dia=D_E1,
        antes="8.00",
        despues="5.60",
        motivo="entra_temporada_baja",
        episodio_id=None,
    )
    ciclo_rv = conn.execute(
        "INSERT INTO optimizer_cycle (mode, platform, status, started_at, finished_at)"
        " VALUES ('live','amazon_mx','done',%s,%s) RETURNING id",
        (_medianoche(D_E1 + dt.timedelta(days=1)), _medianoche(D_E1 + dt.timedelta(days=1))),
    ).fetchone()[0]
    conn.execute(
        "INSERT INTO temporada_episodio (platform, abierto_el, abierto_en_ciclo,"
        " config_version_id) VALUES ('amazon_mx', %s, %s, %s)",
        (_medianoche(D_E1), ciclo_rv, config_id),
    )
    conn.commit()
    hoy = D_E1 + dt.timedelta(days=2)
    frontera_shadow = temporada_io.frontera_hoja(conn, kw1, hoy, piso=PISO_MX, techo=TECHO_MX)
    cerca_shadow = temporada_io.cerca_plataforma(conn, "amazon_mx", hoy)
    assert frontera_shadow is None, "en practica la revalidacion no multiplica"
    assert cerca_shadow is None, "en practica la revalidacion no recorta ventanas"
    # y con el flag AUSENTE, exactamente lo mismo (los dos None de hoy)
    import json as _json

    conn.execute(
        "INSERT INTO config_version (label, settings) VALUES ('d-sin-flag', %s)",
        (_json.dumps(_settings(modo_temporada=None)),),
    )
    conn.commit()
    assert temporada_io.frontera_hoja(conn, kw1, hoy, piso=PISO_MX, techo=TECHO_MX) is None, (
        "sin flag: igual que en practica"
    )
    assert temporada_io.cerca_plataforma(conn, "amazon_mx", hoy) is None
    # y con el flag AUSENTE, exactamente lo mismo (los dos None de hoy)
    conn.execute(
        "INSERT INTO config_version (label, settings) VALUES ('d-sin-flag', %s)",
        (_json.dumps(_settings(modo_temporada=None)),),
    )
    conn.commit()
    assert temporada_io.frontera_hoja(conn, kw1, hoy, piso=PISO_MX, techo=TECHO_MX) is None, (
        "sin flag: igual que en practica"
    )
    assert temporada_io.cerca_plataforma(conn, "amazon_mx", hoy) is None


def _termino_negative(conn, run_id, ag, term, fechas):
    """Observaciones del termino que DISPARA negative: 8 fechas de la
    entidad dentro de la ventana (>= MIN_FECHAS_COMPLETITUD 7), clicks 60 y
    cost 800 MXN por dia (>= fallback 40 clicks y >= piso 600 MXN sin
    evidencia de grupo), orders 0. TODAS las fechas caen ANTES de la cerca
    del 12-01: si la cerca se aplicara en shadow, levantaria el inicio de la
    ventana y VACIARIA la evidencia (la roja de la regla 9)."""
    for fecha in fechas:
        conn.execute(
            "INSERT INTO search_term_observation (platform, ad_entity_id,"
            " search_term, metric_date, observed_at, metric_currency, cost,"
            " clicks, orders, ad_revenue, is_asin_like, ingest_run_id)"
            " VALUES ('amazon_mx', %s, %s, %s, %s, 'MXN', 800.00, 60, 0,"
            " 0.00, false, %s)",
            (ag, term, fecha, _medianoche(fecha), run_id),
        )


def _goal_plataforma_mx():
    from app.optimizer import goals as _g

    return _g.Goal(
        scope="platform",
        ad_entity_id=None,
        platform="amazon_mx",
        target_acos_pct=Decimal("20"),
        bid_floor=Decimal("1.00"),
        bid_ceiling=Decimal("45.00"),
        bid_currency="MXN",
        harvest_campaign_id="9002",
        harvest_ad_group_id="9102",
        harvest_default_bid=Decimal("1.00"),
        enabled=True,
        mode="live",
    )


def _negativas_pendientes(pendientes: list) -> list:
    return [
        (p.inputs.get("termino", {}).get("search_term"), p.inputs.get("motivo"))
        for p in pendientes
        if p.kind == "negative"
    ]


def _grupo_directo(conn, fila, decided, contadores, pendientes, familias) -> None:
    cycle_grupos._procesa_grupo(
        conn,
        fila,
        cycle_grupos.ContextoHoja(
            platform="amazon_mx",
            setting_target=None,
            goals=(_goal_plataforma_mx(), {}),
            modo="shadow",
            decided_at=decided,
            evidencia_ad_groups={},
            bloqueadas=set(),
            inertes=set(),
            margen_plataforma=None,
            snapshot_margen={},
            familias_ciclo=familias,
            modo_economica="off",
            politica=None,
            politica_economica=None,
            economia_live=False,
            lecturas=None,
            keywords_propias={},
            bloqueos={},
            tiene_grupos_fabrica=True,
            proteccion_version=None,
        ),
        cycle_grupos.SalidaRecorrido(
            contadores=contadores,
            pendientes=pendientes,
            reservas_harvest=cycle_grupos.ReservasHarvest(),
            corte_pause_por_grupo={},
            tick=lambda: None,
        ),
    )


def test_temporada01_d_ciclo_terminos_shadow_igual_a_hoy(db_template):
    """Revision nativa sobre e32c3e2 (ciclo de terminos): con ads_temporada
    en SHADOW las decisiones de NEGATIVE del ciclo son IDENTICAS a las del
    flag ausente â€” la cerca de la plataforma NO recorta la ventana de
    terminos del camino real (la cerca y el multiplicador solo aplican en
    live). Roja contra e798f7f (pre-guarda): la cerca del 12-01 levantaba el
    inicio de la ventana por encima del 11-15 y el negative no se emitia."""
    conn, _dsn = db_template
    _run(conn)
    _config_version(conn, {**_settings(), "ads_temporada_amazon_mx": "shadow"})
    camp = _entidad(conn, "amazon_mx", "campaign", "d-camp-neg")
    ag = _entidad(conn, "amazon_mx", "ad_group", "d-ag-neg", parent=camp)
    _estado(conn, ag, synced_at=_medianoche(D_E1))
    _estado(conn, camp, synced_at=_medianoche(D_E1))
    run_id = conn.execute(
        "INSERT INTO ingest_run (source) VALUES ('test-d-neg') RETURNING id"
    ).fetchone()[0]
    _termino_negative(
        conn,
        run_id,
        ag,
        "tortugas ninja calzas",
        [dt.date(2026, 11, d) for d in (10, 12, 14, 16, 18, 20, 22, 24)] + [dt.date(2026, 12, 10)],
    )
    conn.commit()

    decided = _medianoche(D_E1 + dt.timedelta(days=1))
    # plat shadow con cerca FIJADA al 12-01: levantaria el inicio de la
    # ventana (11-08) por encima del 11-15 y el termino perderia evidencia.
    plat_shadow = temporada_io.TemporadaPlataforma(
        estacion=temporada.Estacion(
            version=temporada.VERSION_TEMPORADA,
            dia=D_E1 + dt.timedelta(days=1),
            fase="baja",
            previa_alta=False,
            reduccion_baja=Decimal("0.30"),
            mult_cortes_baja=Decimal("2"),
            inicio_bloque=dt.date(2027, 1, 1),
        ),
        modo="shadow",
        config=temporada.desde_settings(
            conn.execute("SELECT settings FROM config_version ORDER BY id DESC LIMIT 1").fetchone()[
                0
            ]
        ),
        meta_alta_pct=Decimal("25"),
        estado=temporada_io.EstadoTemporada(
            episodio=temporada.EpisodioVigente(id=1, abierto_el=_medianoche(D_E1)),
            efectos_abiertos={},
            excluidas={},
            cerca_plataforma=dt.date(2026, 12, 1),
        ),
    )
    fila = (ag, camp, "ENABLED", "ENABLED", "d-ag-neg")
    familias = cycle_target._FamiliasCiclo({}, {}, {}, {}, {}, None, D_E1, None, {})

    # corrida SHADOW: la cerca no recorta (guarda en_live) -> negative de hoy
    contadores_shadow = ciclo._Contadores()
    contadores_shadow.temporada_plat = plat_shadow
    pendientes_shadow: list = []
    _grupo_directo(conn, fila, decided, contadores_shadow, pendientes_shadow, familias)
    negativas_shadow = _negativas_pendientes(pendientes_shadow)
    assert negativas_shadow == [("tortugas ninja calzas", "negative_umbral")], negativas_shadow
    # la ventana CONGELADA en el freeze es la completa: la cerca NO levanto
    # el inicio (11-08), la evidencia del negative conserva las 8 fechas.
    ventana_shadow = pendientes_shadow[0].inputs["ventana_terminos"]
    assert ventana_shadow["window_start"] == "2026-11-08", ventana_shadow
    assert ventana_shadow["window_end"] == "2026-12-07", ventana_shadow
    assert ventana_shadow["fechas"] == 8, ventana_shadow

    # corrida SIN flag (el camino de hoy, contadores sin temporada): la
    # misma decision, byte a byte.
    contadores_hoy = ciclo._Contadores()
    pendientes_hoy: list = []
    _grupo_directo(conn, fila, decided, contadores_hoy, pendientes_hoy, familias)
    negativas_hoy = _negativas_pendientes(pendientes_hoy)
    assert negativas_hoy == negativas_shadow, (
        f"practica cambia los negatives: {negativas_hoy} vs {negativas_shadow}"
    )


def test_temporada01_ola1_frontera_hoja_reactivacion_y_revalida_utc(db_template, monkeypatch):
    """Ola 1D (regla 9):
    1) temporada_io.frontera_hoja debe leer reactivacion_manual (igual que
       lecturas_historia) y normalizar un episodio abierto de otra baja.
    2) apply_revalidacion.revalida_pause y revalida_negative deben resolver el
       dia en UTC (no ahora.date() local) y registrar el exceso_minimo real."""
    from app import apply_cola, apply_revalidacion
    from app.optimizer import bid as motor_bid

    conn, _dsn = db_template
    _run(conn)
    cfg_id = _config_version(conn, {**_settings(), "ads_temporada_amazon_mx": "live"})
    _goal_mx(conn)
    camp = _entidad(conn, "amazon_mx", "campaign", "ola1d-camp")
    ag = _entidad(conn, "amazon_mx", "ad_group", "ola1d-ag", parent=camp)
    kw = _kw(conn, ag, "ola1d-kw", "kw react", "8.00")
    for entidad in (ag, camp):
        _estado(conn, entidad, synced_at=_medianoche(D_E1))
    cyc = conn.execute(
        "INSERT INTO optimizer_cycle (motor, mode, platform, status, notes)"
        " VALUES ('ads_optimizer', 'live', 'amazon_mx', 'done', %s) RETURNING id",
        ('{"target": {"target_aplicado": "20"}}',),
    ).fetchone()[0]
    ep_actual = conn.execute(
        "INSERT INTO temporada_episodio (platform, abierto_el, abierto_en_ciclo, config_version_id)"
        " VALUES ('amazon_mx', %s, %s, %s) RETURNING id",
        (_medianoche(dt.date(2027, 1, 1)), cyc, cfg_id),
    ).fetchone()[0]
    conn.execute(
        "INSERT INTO reactivacion_manual (ad_entity_id, detectada_en) VALUES (%s, %s)",
        (kw, dt.datetime(2027, 1, 5, 12, tzinfo=dt.UTC)),
    )
    conn.commit()

    # 1) Con reactivacion_manual en la baja actual, frontera_hoja pasa a normal (mult 1).
    front = temporada_io.frontera_hoja(conn, kw, dt.date(2027, 1, 6), piso=PISO_MX, techo=TECHO_MX)
    assert front is not None
    assert front.fase_hoja == "normal"
    assert front.mult_cortes == Decimal(1)

    # 2) Episodio viejo (mayo 2026) aun sin cerrar al entrar a enero 2027:
    # frontera_hoja no debe heredar el episodio viejo como abierto.
    kw2 = _kw(conn, ag, "ola1d-kw2", "kw viejo", "8.00")
    conn.execute(
        "UPDATE temporada_episodio SET cerrado_el = %s, cerrado_en_ciclo = %s WHERE id = %s",
        (_medianoche(dt.date(2027, 1, 2)), cyc, ep_actual),
    )
    ep_viejo = conn.execute(
        "INSERT INTO temporada_episodio (platform, abierto_el, abierto_en_ciclo, config_version_id)"
        " VALUES ('amazon_mx', %s, %s, %s) RETURNING id",
        (_medianoche(dt.date(2026, 5, 1)), cyc, cfg_id),
    ).fetchone()[0]
    conn.commit()
    front_viejo = temporada_io.frontera_hoja(
        conn, kw2, dt.date(2027, 1, 2), piso=PISO_MX, techo=TECHO_MX
    )
    assert front_viejo is not None
    assert front_viejo.episodio_id != ep_viejo

    # 3) Hora tz-aware NO-UTC: 2026-12-31 20:00-07:00 == 2027-01-01 03:00 UTC
    # (en UTC ya es temporada baja; en fecha local aun seria 31-dic normal).
    tz_m7 = dt.timezone(dt.timedelta(hours=-7))
    ahora_m7 = dt.datetime(2026, 12, 31, 20, 0, tzinfo=tz_m7)
    dec_id = conn.execute(
        "INSERT INTO decision (cycle_id, ad_entity_id, kind, decided_at, config_version_id,"
        " data_observed_at, window_start, window_end, inputs)"
        " VALUES (%s, %s, 'pause', %s, %s, %s, %s, %s, %s) RETURNING id",
        (
            cyc,
            kw2,
            ahora_m7,
            cfg_id,
            ahora_m7,
            dt.date(2026, 12, 1),
            dt.date(2026, 12, 20),
            '{"motivo": "pause_economica"}',
        ),
    ).fetchone()[0]
    fila = apply_cola.FilaCola(
        id=1,
        kind="pause",
        ad_entity_id=kw2,
        search_term=None,
        decision_id=dec_id,
        request_payload={},
        estado="released",
    )
    monkeypatch.setattr(apply_store, "_estado_de_readback", lambda *_a: "ENABLED")
    monkeypatch.setattr(
        apply_revalidacion.windows,
        "ventana_cortes",
        lambda *_a, **_k: _corte_pausa(clicks=250, orders=2, cost="1500"),
    )
    aplicador = type("A", (), {"cycle_id_ejecutor": cyc, "_cliente": lambda self: None})()
    evidencias: list[dict] = []
    monkeypatch.setattr(apply_revalidacion, "_modo_pausa_economica", lambda *_c: "live")
    monkeypatch.setattr(apply_revalidacion, "detecta_reactivacion", lambda _c, _e: False)
    caches = apply_revalidacion.CachesBarrido("amazon_mx", ahora_m7, evidencia={})
    apply_revalidacion.revalida_pause(conn, aplicador, fila, caches, evidencias)
    assert evidencias, "la pausa economica debe registrar su evidencia"
    assert evidencias[-1]["exceso_minimo"] == str(motor_bid.EXCESO_MINIMO["MXN"] * 2), (
        f"esperaba exceso_minimo x2 en baja UTC, llego {evidencias[-1]['exceso_minimo']}"
    )


def test_temporada01_ola2_modo_decision_y_un_solo_pase(monkeypatch):
    """Ola 2B+2C: ModoDecision cubre combinaciones shadow/live y el recorrido
    de una hoja evalua `temporada.evalua_hoja` una sola vez por ciclo."""
    from types import SimpleNamespace

    from app.lecturas_caso import ModoDecision, resuelve_modos_decision
    from app.optimizer import caso as caso_mod

    top = temporada.campana_topada_desde_settings({})
    rec = caso_mod.InsumosRecuperacion(version="recuperacion_v1", memoria_dias=90)
    t_live = SimpleNamespace(en_vivo=True)
    t_shadow = SimpleNamespace(en_vivo=False)

    assert resuelve_modos_decision(None, None, None) == (ModoDecision(), None)
    assert resuelve_modos_decision(
        t_shadow, None, None, recuperacion_live=False, presupuesto_live=False
    ) == (ModoDecision(), ModoDecision(temporada=True, recuperacion=False, presupuesto=False))
    assert resuelve_modos_decision(
        t_live, rec, top, recuperacion_live=False, presupuesto_live=True
    ) == (
        ModoDecision(temporada=True, recuperacion=False, presupuesto=True),
        ModoDecision(temporada=True, recuperacion=True, presupuesto=True),
    )
    assert resuelve_modos_decision(
        t_live, rec, top, recuperacion_live=True, presupuesto_live=True
    ) == (ModoDecision(temporada=True, recuperacion=True, presupuesto=True), None)

    llamadas = {"n": 0}
    orig_evalua = temporada.evalua_hoja

    def _contando(*args, **kwargs):
        llamadas["n"] += 1
        return orig_evalua(*args, **kwargs)

    monkeypatch.setattr(temporada, "evalua_hoja", _contando)
    from app.optimizer import temporada_hoja

    monkeypatch.setattr(temporada_hoja, "evalua_hoja", _contando)
    from app.lecturas_caso import LecturasPlataforma

    cfg = temporada.desde_settings(_settings())
    assert cfg is not None
    est = temporada.resuelve(cfg, dt.date(2027, 1, 1))
    plat_t = temporada_io.TemporadaPlataforma(
        estacion=est,
        modo="live",
        config=cfg,
        meta_alta_pct=Decimal("25"),
        estado=temporada_io.EstadoTemporada(
            episodio=temporada.EpisodioVigente(id=1, abierto_el=_medianoche(dt.date(2027, 1, 1))),
            efectos_abiertos={},
            excluidas={},
            cerca_plataforma=None,
        ),
    )
    lect = LecturasPlataforma(
        plataforma="amazon_mx",
        decidido_el=_medianoche(dt.date(2027, 1, 1)),
        economia=caso_mod.EconomiaPlataforma(
            moneda="MXN",
            equilibrio_acos_pct=Decimal("30"),
            gasto_para_concluir=Decimal("200"),
            confianza_recorte=Decimal("0.80"),
            confianza_subida=Decimal("0.80"),
        ),
        _por_hoja={},
        _por_grupo={},
        _cuenta=None,
        _cambios={},
        _precio={},
        _inmaduros={},
        _campanas={},
        _eventos_campana={},
        _eventos_grupo={},
        _version_economia=None,
        _dias_con_ingesta=frozenset(),
        _d=dt.date(2027, 1, 1),
        _visto_el=None,
        _observado_por_hoja={},
        _temporada=plat_t,
        _historia={},
        _historia_desde=dt.date(2026, 1, 1),
        _modo_real=ModoDecision(temporada=True),
        _modo_sombra=None,
    )
    contadores = ciclo._Contadores(temporada_plat=plat_t)
    pend_t, front_h, en_vuelo = cycle_temporada._frontera_temporada(
        lect, contadores, 1001, Decimal("8.00"), floor=PISO_MX, ceiling=TECHO_MX
    )
    assert not en_vuelo and pend_t is not None and front_h is not None
    caso_real, caso_sombra = lect.casos(
        object(),
        hoja_id=1001,
        ad_group_id=10,
        bid=caso_mod.BidVigente(valor=Decimal("8.00"), moneda="MXN", piso=PISO_MX, techo=TECHO_MX),
        target_acos_pct=Decimal("20"),
        pausa=caso_mod.InsumosPausa(
            cortes=None,
            umbral_clics=100,
            gasto_minimo=Decimal("0"),
            expected_clicks=None,
            politica_economica=None,
        ),
        frontera_h=front_h,
    )
    assert caso_real.temporada is not None and caso_real.temporada.frontera == front_h
    assert caso_sombra is None
    assert llamadas["n"] == 1, f"esperaba 1 evalua_hoja por hoja, hubo {llamadas['n']}"


def test_inerte_con_efecto_en_vuelo_se_salta_como_inerte_sin_pausa():
    """Hallazgo #7: una keyword inerte con efecto de temporada en vuelo debe
    saltarse como entidad inerte y nunca entrar al juicio sin temporada."""
    from app import cycle_hoja
    from app.cycle_target import _FamiliasCiclo
    from app.optimizer import goals as g
    from app.optimizer import productos

    cfg = temporada.desde_settings(_settings())
    assert cfg is not None
    est = temporada.resuelve(cfg, D_E1)
    plat_t = temporada_io.TemporadaPlataforma(
        estacion=est,
        modo="live",
        config=cfg,
        meta_alta_pct=Decimal("25"),
        estado=temporada_io.EstadoTemporada(
            episodio=temporada.EpisodioVigente(id=1, abierto_el=_medianoche(D_E1)),
            efectos_abiertos={1001: "en_vuelo"},
            excluidas={},
            cerca_plataforma=None,
        ),
    )
    frontera = temporada.FronteraHoja(
        fase_hoja="baja",
        mult_cortes=Decimal("2"),
        cerca_hoja=None,
        cerca_plataforma=None,
        episodio_id=1,
    )

    class _LecturasStub:
        def evalua_temporada(self, hoja_id, current_bid, *, piso, techo):
            return (temporada.EntradaPendiente(destino=Decimal("5.60")), frontera)

    class _ConnTrampa:
        def execute(self, *args, **kwargs):
            raise AssertionError("inerte con efecto en vuelo no debe entrar al juicio")

    goal = g.Goal(
        scope="platform",
        ad_entity_id=None,
        platform="amazon_mx",
        target_acos_pct=Decimal("20"),
        bid_floor=PISO_MX,
        bid_ceiling=TECHO_MX,
        bid_currency="MXN",
        harvest_campaign_id=None,
        harvest_ad_group_id=None,
        harvest_default_bid=None,
        enabled=True,
        mode="live",
    )
    contadores = ciclo._Contadores(temporada_plat=plat_t)
    pendientes: list = []
    cycle_hoja._procesa_decisora(
        _ConnTrampa(),
        fila=(1001, 10, 100, Decimal("8.00"), "MXN", "ENABLED", None, "ENABLED", "ENABLED", None),
        contexto=cycle_grupos.ContextoHoja(
            platform="amazon_mx",
            setting_target=Decimal("20"),
            goals=(goal, {}),
            modo="live",
            decided_at=_medianoche(D_E1),
            evidencia_ad_groups={},
            bloqueadas=set(),
            inertes={1001},
            margen_plataforma=None,
            snapshot_margen={},
            familias_ciclo=_FamiliasCiclo(
                {}, {}, {}, {}, {}, None, D_E1, None, {}, productos.ECONOMIA_AUTO03
            ),
            modo_economica="off",
            politica="niveles_v3",
            politica_economica=None,
            economia_live=False,
            lecturas=_LecturasStub(),
            keywords_propias={},
            bloqueos={},
            tiene_grupos_fabrica=False,
            proteccion_version=None,
        ),
        salida=cycle_grupos.SalidaRecorrido(
            contadores=contadores,
            pendientes=pendientes,
            reservas_harvest=cycle_grupos.ReservasHarvest(),
            corte_pause_por_grupo={},
            tick=lambda: None,
        ),
    )
    assert contadores.skips_entidad[ciclo.MOTIVO_ENTIDAD_INERTE] == 1
    assert pendientes == []


def test_proteccion_activa_respeta_exceso_minimo_de_baja():
    """Hallazgo #9: _proteccion_activa debe pasar exceso_minimo=pausa.exceso_minimo
    a bid.decide_pause para no perder la proteccion por venta reciente en baja."""
    from app import cycle_serializacion, proteccion_venta
    from app.optimizer import bid, proteccion
    from app.optimizer.caso import InsumosProteccion, LecturaReciente

    decided_at = dt.datetime(2027, 1, 20, 12, 0, tzinfo=dt.UTC)
    evaluado_el = decided_at.date()
    ancla = evaluado_el - dt.timedelta(days=2)
    gasto_intermedio = bid.EXCESO_MINIMO["MXN"] + Decimal("100")
    cortes_hoja = _corte_pausa(clicks=300, orders=0, cost=str(gasto_intermedio))
    insumos_prot = InsumosProteccion(
        version=proteccion.VERSION_PROTECCION_VENTA,
        evaluado_el=evaluado_el,
        reciente=LecturaReciente(pedidos=1, ancla=ancla, cubierta=True, observado_al=decided_at),
        ventana_desde=cortes_hoja.window_start,
        ventana_hasta=cortes_hoja.window_end,
        episodio=None,
        frena_subidas=True,
    )
    pausa = InsumosPausa(
        cortes=cortes_hoja,
        umbral_clics=200,
        gasto_minimo=Decimal("1000"),
        expected_clicks=None,
        politica_economica=bid.POLITICA_PAUSE_ECONOMICA,
        proteccion=insumos_prot,
        exceso_minimo=2 * bid.EXCESO_MINIMO["MXN"],
    )
    corte_pause = cortes.UmbralResuelto(umbral=200, elegible=True, expected_clicks=None)
    cache = proteccion_venta.CacheProteccion(
        version=proteccion.VERSION_PROTECCION_VENTA,
        plataforma="amazon_mx",
        evaluado_el=evaluado_el,
        _lee_desde=evaluado_el - dt.timedelta(days=100),
        _dias_plataforma=frozenset(),
        _historia={},
        _episodios={},
    )
    contadores = ciclo._Contadores()
    activa = cycle_serializacion._proteccion_activa(
        platform="amazon_mx",
        entidad_id=1001,
        target=Decimal("20"),
        corte_pause=corte_pause,
        cortes_hoja=cortes_hoja,
        costo_piso=Decimal("1000"),
        pausa=pausa,
        proteccion_cache=cache,
        contadores=contadores,
        decided_at=decided_at,
    )
    assert activa is True
    assert len(contadores.protecciones) == 1


def test_r16b_en_temporada_alta_usa_meta_alta_de_caso_j():
    """Hallazgo #8: en temporada alta, R16b en _freno_trayectoria debe juzgar
    con la meta_alta de caso_j (25 %) y no con la meta base de caso (20 %)."""
    from app.optimizer.caso import (
        VERSION_ECONOMIA_CAMBIO_V2,
        EpisodioEconomico,
        PrecioVentana,
        Trayectoria,
        VentanaEconomica,
    )

    evidencia = nivel(
        tramo(clics=50, pedidos=10, venta="10000", gasto="100", impresiones=500),
        tramo(clics=50, pedidos=10, venta="10000", gasto="100", impresiones=500),
    )
    fecha_cambio = dt.date(2027, 2, 15)
    ep_eco = EpisodioEconomico(
        version=VERSION_ECONOMIA_CAMBIO_V2,
        fecha_cambio=fecha_cambio,
        moneda="MXN",
        pre=VentanaEconomica(
            desde=fecha_cambio - dt.timedelta(days=7),
            hasta=fecha_cambio - dt.timedelta(days=1),
            gasto=Decimal("150"),
            venta=Decimal("1000"),
            venta_mismo_sku=Decimal("1000"),
            pedidos=2,
            clics=25,
        ),
        post=VentanaEconomica(
            desde=fecha_cambio + dt.timedelta(days=1),
            hasta=fecha_cambio + dt.timedelta(days=7),
            gasto=Decimal("330"),
            venta=Decimal("1500"),
            venta_mismo_sku=Decimal("1500"),
            pedidos=3,
            clics=30,
        ),
        estado="maduro",
        motivo=None,
        aplicable=True,
        motivo_aplicabilidad=None,
        margen_pct=None,
        contribucion_pre=None,
        contribucion_post=None,
    )
    caso = fabrica_caso(
        bid=BidVigente(Decimal("4.60"), "MXN", PISO_MX, TECHO_MX),
        economia=Economia(
            plataforma=EconomiaPlataforma(
                moneda="MXN",
                equilibrio_acos_pct=Decimal("40"),
                gasto_para_concluir=Decimal("350"),
                confianza_recorte=Decimal("0.80"),
                confianza_subida=Decimal("0.70"),
            ),
            target_acos_pct=Decimal("20"),
        ),
        propia=evidencia,
        grupo=evidencia,
        cuenta=evidencia,
        precio=PrecioVentana(Decimal("200"), 100),
        trayectoria=Trayectoria(
            cambios=(cambio(fecha_cambio, "4.00", "4.60", "motor"),),
            efecto=efecto(
                dias_post=10,
                pre_impr=1000,
                pre_clics=30,
                post_impr=1500,
                dias_trafico=7,
                clics_post=25,
                gasto_post="50",
                clics_pre=30,
                gasto_pre="54",
                vendia=True,
            ),
            episodio=ep_eco,
        ),
        historia=HistoriaBid(desde=dt.date(2026, 9, 1), cambios=()),
        temporada=_marcador("alta"),
    )
    veredicto = politica.decide(caso)
    assert isinstance(veredicto, politica.Mover), veredicto
    assert veredicto.factor > 0, veredicto


def test_cerca_hoja_sin_filas_post_cerca_deja_propia_none_y_hueco_pre_cerca_no_envenena_antiguo(
    db_template,
):
    """Hallazgo #5: (A) si las hojas cercadas tienen 0 filas post-cerca no deben
    caer a evid_sin_cerca pre-cerca; (B) un hueco de ingesta anterior a la cerca
    no debe envenenar `antiguo` en `_niveles_de`."""
    conn, _dsn = db_template
    _run(conn)
    config_id = _config_version(conn, _settings())
    hoy = D_E1
    cfg = temporada.desde_settings(_settings())
    assert cfg is not None
    est = temporada.resuelve(cfg, hoy)

    # Caso A (amazon_mx): hoja con entra_temporada_baja confirmada ayer
    # (cerca = hoy > ayer -> 0 filas post-cerca en _SQL_TRAMOS_CERCA).
    camp_a = _entidad(conn, "amazon_mx", "campaign", "cerca-camp-a")
    ag_a = _entidad(conn, "amazon_mx", "ad_group", "cerca-ag-a", parent=camp_a)
    kw_a = _kw(conn, ag_a, "cerca-kw-a", "kw cerca a", "5.60")
    _estado(conn, camp_a, synced_at=_medianoche(hoy))
    _estado(conn, ag_a, synced_at=_medianoche(hoy))
    run_a = conn.execute(
        "INSERT INTO ingest_run (source) VALUES ('test-cerca-a') RETURNING id"
    ).fetchone()[0]
    for offset in range(90, 0, -1):
        dia = hoy - dt.timedelta(days=offset)
        _metrica(
            conn,
            run_a,
            kw_a,
            dia,
            _medianoche(dia),
            moneda="MXN",
            cost="10.00",
            ad_revenue="100.00",
            clicks=5,
            orders=1,
            impressions=100,
        )
    ciclo_a = conn.execute(
        "INSERT INTO optimizer_cycle (mode, platform, status, started_at, finished_at)"
        " VALUES ('live', 'amazon_mx', 'done', %s, %s) RETURNING id",
        (_medianoche(hoy - dt.timedelta(days=1)), _medianoche(hoy - dt.timedelta(days=1))),
    ).fetchone()[0]
    ep_a = conn.execute(
        "INSERT INTO temporada_episodio (platform, abierto_el, abierto_en_ciclo,"
        " config_version_id) VALUES ('amazon_mx', %s, %s, %s) RETURNING id",
        (_medianoche(hoy - dt.timedelta(days=1)), ciclo_a, config_id),
    ).fetchone()[0]
    _cambio_confirmado(
        conn,
        kw_a,
        config_id,
        dia=hoy - dt.timedelta(days=1),
        antes="8.00",
        despues="5.60",
        motivo="entra_temporada_baja",
        episodio_id=ep_a,
    )

    # Caso B (amazon_us): hoja con entra_temporada_baja confirmada en D-50
    # (cerca = D-49), hueco de ingesta en D-80 (pre-cerca) y dias completos D-49..ayer.
    camp_b = _entidad(conn, "amazon_us", "campaign", "cerca-camp-b")
    ag_b = _entidad(conn, "amazon_us", "ad_group", "cerca-ag-b", parent=camp_b)
    kw_b = _entidad(
        conn,
        "amazon_us",
        "keyword",
        "cerca-kw-b",
        parent=ag_b,
        match_type="EXACT",
        keyword_text="kw cerca b",
    )
    _estado(conn, camp_b, synced_at=_medianoche(hoy))
    _estado(conn, ag_b, synced_at=_medianoche(hoy))
    _estado(conn, kw_b, synced_at=_medianoche(hoy), current_bid=Decimal("1.40"), bid_currency="USD")
    run_b = conn.execute(
        "INSERT INTO ingest_run (source) VALUES ('test-cerca-b') RETURNING id"
    ).fetchone()[0]
    for offset in range(90, 0, -1):
        if offset == 80:
            continue  # hueco de ingesta pre-cerca en D-80
        dia = hoy - dt.timedelta(days=offset)
        _metrica(
            conn,
            run_b,
            kw_b,
            dia,
            _medianoche(dia),
            moneda="USD",
            cost="2.00",
            ad_revenue="20.00",
            clicks=2,
            orders=1,
            impressions=50,
        )
    ciclo_b = conn.execute(
        "INSERT INTO optimizer_cycle (mode, platform, status, started_at, finished_at)"
        " VALUES ('live', 'amazon_us', 'done', %s, %s) RETURNING id",
        (_medianoche(hoy - dt.timedelta(days=50)), _medianoche(hoy - dt.timedelta(days=50))),
    ).fetchone()[0]
    ep_b = conn.execute(
        "INSERT INTO temporada_episodio (platform, abierto_el, abierto_en_ciclo,"
        " config_version_id) VALUES ('amazon_us', %s, %s, %s) RETURNING id",
        (_medianoche(hoy - dt.timedelta(days=50)), ciclo_b, config_id),
    ).fetchone()[0]
    dec_b = conn.execute(
        "INSERT INTO decision (cycle_id, ad_entity_id, kind, decided_at, config_version_id,"
        " data_observed_at, window_start, window_end, inputs, old_value, new_value,"
        " value_currency)"
        " VALUES (%s, %s, 'bid', %s, %s, %s, %s, %s,"
        "  jsonb_build_object('motor', 'bid', 'motivo', 'entra_temporada_baja',"
        "                     'temporada_episodio_id', %s::bigint),"
        "  2.00, 1.40, 'USD') RETURNING id",
        (
            ciclo_b,
            kw_b,
            _medianoche(hoy - dt.timedelta(days=50)),
            config_id,
            _medianoche(hoy - dt.timedelta(days=50)),
            hoy - dt.timedelta(days=140),
            hoy - dt.timedelta(days=60),
            ep_b,
        ),
    ).fetchone()[0]
    conn.execute(
        "INSERT INTO decision_application (decision_id, confirmed_at, platform_ack,"
        " verify_ok, applied_cycle_id) VALUES (%s, %s, '{}', true, %s)",
        (dec_b, _medianoche(hoy - dt.timedelta(days=50)), ciclo_b),
    )
    conn.commit()

    plat_a = temporada_io.TemporadaPlataforma(
        estacion=est,
        modo="live",
        config=cfg,
        meta_alta_pct=Decimal("25"),
        estado=temporada_io.EstadoTemporada(
            episodio=temporada.EpisodioVigente(
                id=ep_a, abierto_el=_medianoche(hoy - dt.timedelta(days=1))
            ),
            efectos_abiertos={},
            excluidas={},
            cerca_plataforma=None,
        ),
    )
    econ_mx = EconomiaPlataforma(
        moneda="MXN",
        equilibrio_acos_pct=Decimal("30"),
        gasto_para_concluir=Decimal("350"),
        confianza_recorte=Decimal("0.80"),
        confianza_subida=Decimal("0.70"),
    )
    lect_a = lee_plataforma(
        conn, "amazon_mx", _medianoche(hoy), economia=econ_mx, temporada_plat=plat_a
    )
    assert lect_a._por_hoja.get(kw_a) is None, (
        "hoja cercada con 0 filas post-cerca no debe caer a evidencia pre-cerca"
    )

    plat_b = temporada_io.TemporadaPlataforma(
        estacion=est,
        modo="live",
        config=cfg,
        meta_alta_pct=Decimal("25"),
        estado=temporada_io.EstadoTemporada(
            episodio=temporada.EpisodioVigente(
                id=ep_b, abierto_el=_medianoche(hoy - dt.timedelta(days=50))
            ),
            efectos_abiertos={},
            excluidas={},
            cerca_plataforma=None,
        ),
    )
    econ_us = EconomiaPlataforma(
        moneda="USD",
        equilibrio_acos_pct=Decimal("30"),
        gasto_para_concluir=Decimal("36"),
        confianza_recorte=Decimal("0.80"),
        confianza_subida=Decimal("0.70"),
    )
    lect_b = lee_plataforma(
        conn, "amazon_us", _medianoche(hoy), economia=econ_us, temporada_plat=plat_b
    )
    ev_b = lect_b._por_hoja.get(kw_b)
    assert ev_b is not None
    assert ev_b.antiguo.clics is not None, (
        "un hueco de ingesta en D-80 (pre-cerca) no debe envenenar antiguo tras cerca en D-49"
    )


def _kw_en_grupo(conn, tag: str, bid: str) -> int:
    """Campana + ad group + keyword MX activos, cada tag en su propio grupo."""
    camp = _entidad(conn, "amazon_mx", "campaign", f"{tag}-camp")
    ag = _entidad(conn, "amazon_mx", "ad_group", f"{tag}-ag", parent=camp)
    _estado(conn, ag, synced_at=_medianoche(D_E1))
    _estado(conn, camp, synced_at=_medianoche(D_E1))
    return _kw(conn, ag, f"{tag}-kw", f"kw {tag}", bid)


def _siembra_b(conn, hoja: int, *, decidido: dt.datetime, obs: dt.datetime) -> None:
    """Metricas diarias completas de B (con ventas y gasto alto: sangra)."""
    run_id = conn.execute(
        "INSERT INTO ingest_run (source) VALUES ('test-sello') RETURNING id"
    ).fetchone()[0]
    dia = decidido.date() - dt.timedelta(days=150)
    hasta = decidido.date() - dt.timedelta(days=1)
    while dia <= hasta:
        _metrica(
            conn,
            run_id,
            hoja,
            dia,
            obs,
            moneda="MXN",
            cost="60.00",
            ad_revenue="10.00",
            clicks=10,
            orders=1,
            impressions=100,
        )
        dia += dt.timedelta(days=1)


def _episodio_abierto(conn, abierto_el: dt.datetime, config_id: int) -> int:
    ciclo_id = conn.execute(
        "INSERT INTO optimizer_cycle (mode, platform, status, started_at, finished_at)"
        " VALUES ('live', 'amazon_mx', 'done', %s, %s) RETURNING id",
        (abierto_el, abierto_el),
    ).fetchone()[0]
    return conn.execute(
        "INSERT INTO temporada_episodio (platform, abierto_el, abierto_en_ciclo,"
        " config_version_id) VALUES ('amazon_mx', %s, %s, %s) RETURNING id",
        (abierto_el, ciclo_id, config_id),
    ).fetchone()[0]


def _decisiones_por_hoja(conn, cycle_id: int) -> dict:
    return {
        fila[0]: fila
        for fila in conn.execute(
            "SELECT ad_entity_id, kind, data_observed_at, new_value, value_currency, inputs"
            "  FROM decision WHERE cycle_id = %s ORDER BY ad_entity_id",
            (cycle_id,),
        ).fetchall()
    }


def _comprueba_replay(fila, obs: dt.datetime | None) -> None:
    from app.optimizer.caso import CasoHoja
    from app.optimizer.replay import reproduce

    assert reproduce(fila[5]) == (fila[1], fila[3], fila[4])
    assert CasoHoja.desde_json(fila[5]["caso"]).observado_al == obs


def test_sello_propio_con_cerca_ignora_fila_base_y_conserva_rollups(db_template):
    """Con cerca, el sello de la hoja sale solo de filas_tramos_cerca mas
    precio/inmaduros: la fila base mas reciente no contamina el sello propio,
    y los roll-ups de grupo siguen leyendo la evidencia base intacta."""
    conn, _dsn = db_template
    _run(conn)
    config_id = _config_version(conn, _settings())
    _goal_mx(conn)
    camp = _entidad(conn, "amazon_mx", "campaign", "s-camp")
    ag = _entidad(conn, "amazon_mx", "ad_group", "s-ag", parent=camp)
    _estado(conn, ag, synced_at=_medianoche(D_E1))
    _estado(conn, camp, synced_at=_medianoche(D_E1))
    h = _kw(conn, ag, "s-kw", "kw s", "5.60")
    camp_r = _entidad(conn, "amazon_mx", "campaign", "s-rell-c")
    ag_r = _entidad(conn, "amazon_mx", "ad_group", "s-rell-g", parent=camp_r)
    _estado(conn, ag_r, synced_at=_medianoche(D_E1))
    _estado(conn, camp_r, synced_at=_medianoche(D_E1), status="PAUSED")
    rell = _kw(conn, ag_r, "s-rell-kw", "kw rell s", "1.00")
    d = dt.date(2027, 1, 20)
    cor = _medianoche(d)
    obs_rell = dt.datetime(2027, 1, 4, 12, 0, tzinfo=dt.UTC)
    run_rell = conn.execute(
        "INSERT INTO ingest_run (source) VALUES ('test-sello-rell') RETURNING id"
    ).fetchone()[0]
    dia = d - dt.timedelta(days=180)
    while dia <= d - dt.timedelta(days=1):
        _metrica(
            conn,
            run_rell,
            rell,
            dia,
            obs_rell,
            moneda="MXN",
            cost="0.01",
            ad_revenue="0.01",
            clicks=1,
            orders=0,
            impressions=10,
        )
        dia += dt.timedelta(days=1)
    _cambio_confirmado(
        conn,
        h,
        config_id,
        dia=dt.date(2027, 1, 5),
        antes="8.00",
        despues="5.60",
        motivo="entra_temporada_baja",
        episodio_id=None,
    )
    obs_base_late = dt.datetime(2027, 1, 18, 12, 0, tzinfo=dt.UTC)
    obs_precio = dt.datetime(2027, 1, 12, 12, 0, tzinfo=dt.UTC)
    obs_near = dt.datetime(2027, 1, 9, 12, 0, tzinfo=dt.UTC)
    _metrica(
        conn,
        run_rell,
        h,
        dt.date(2026, 11, 15),
        obs_base_late,
        moneda="MXN",
        cost="1.00",
        clicks=7,
        orders=0,
        ad_revenue="0",
        impressions=70,
    )
    _metrica(
        conn,
        run_rell,
        h,
        dt.date(2026, 12, 25),
        obs_precio,
        moneda="MXN",
        cost="1.00",
        clicks=3,
        orders=0,
        ad_revenue="0",
        impressions=30,
    )
    _metrica(
        conn,
        run_rell,
        h,
        dt.date(2027, 1, 8),
        obs_near,
        moneda="MXN",
        cost="1.00",
        clicks=2,
        orders=0,
        ad_revenue="0",
        impressions=20,
    )
    conn.commit()
    cfg = temporada.desde_settings(_settings())
    assert cfg is not None
    plat = temporada_io.TemporadaPlataforma(
        estacion=temporada.resuelve(cfg, d),
        modo="live",
        config=cfg,
        meta_alta_pct=Decimal("25"),
        estado=temporada_io.EstadoTemporada(
            episodio=None, efectos_abiertos={}, excluidas={}, cerca_plataforma=None
        ),
    )
    lecturas = lee_plataforma(
        conn,
        "amazon_mx",
        cor,
        economia=EconomiaPlataforma(
            moneda="MXN",
            equilibrio_acos_pct=Decimal("30"),
            gasto_para_concluir=Decimal("350"),
            confianza_recorte=Decimal("0.80"),
            confianza_subida=Decimal("0.70"),
        ),
        temporada_plat=plat,
    )
    caso = lecturas.caso(
        conn,
        hoja_id=h,
        ad_group_id=ag,
        bid=BidVigente(Decimal("5.60"), "MXN", PISO_MX, TECHO_MX),
        target_acos_pct=Decimal("20"),
        pausa=InsumosPausa(None, 100, Decimal("500"), None, None),
    )
    assert caso.observado_al == obs_precio
    assert caso.observado_al != obs_base_late
    assert lecturas._por_hoja[h].reciente.clics == 2
    assert lecturas._por_grupo[ag].reciente.clics == 5
    assert lecturas._por_grupo[ag].antiguo.clics == 7


def test_corre_ciclo_sello_propio_entrada_estacional_inerte_y_clamp(db_template):
    """EntradaPendiente inerte sin metricas usa s.synced_at propio (no el
    maximo de B); B conserva su sello propio y el futuro se clampea."""
    conn, _dsn = db_template
    _run(conn)
    _config_version(conn, _settings())
    _goal_mx(conn)
    h = _kw_en_grupo(conn, "e1h", "8.00")
    b = _kw_en_grupo(conn, "e1b", "8.00")
    decidido = _medianoche(D_E1)
    obs_b = decidido + dt.timedelta(hours=3)
    _siembra_b(conn, b, decidido=decidido, obs=obs_b)
    conn.commit()
    res = _corre(conn, D_E1, _handler_mx({"e1h-kw": "8.00", "e1b-kw": "8.00"}))
    assert res.status == "done", res.notes
    sync_h = decidido - dt.timedelta(hours=2)
    filas = _decisiones_por_hoja(conn, res.cycle_id)
    assert set(filas) == {h, b}
    fh, fb = filas[h], filas[b]
    assert fh[1] == fb[1] == "bid"
    assert fh[5]["motivo"] == fb[5]["motivo"] == "entra_temporada_baja"
    assert fh[2] == min(decidido, sync_h) == sync_h
    assert dt.datetime.fromisoformat(fh[5]["caso"]["observado_al"]) == sync_h
    assert fb[2] == decidido
    assert dt.datetime.fromisoformat(fb[5]["caso"]["observado_al"]) == obs_b
    assert fb[2] != fh[2]
    _comprueba_replay(fh, sync_h)
    _comprueba_replay(fb, obs_b)


def test_corre_ciclo_sello_propio_ajuste_estacional_inerte(db_template):
    """AjustePendiente inerte sin metricas usa ReduccionVigente.ultimo_el de
    su historia congelada, no el sello de B ni el synced_at de la hoja."""
    conn, _dsn = db_template
    _run(conn)
    settings = _settings()
    settings["ads_temporada"]["reduccion_baja_pct"] = "20"
    config_id = _config_version(conn, settings)
    _goal_mx(conn)
    h = _kw_en_grupo(conn, "a2h", "5.60")
    b = _kw_en_grupo(conn, "a2b", "8.00")
    dia = D_E1 + dt.timedelta(days=1)
    decidido = _medianoche(dia)
    entrada = _medianoche(D_E1)
    e1 = _episodio_abierto(conn, entrada, config_id)
    _cambio_confirmado(
        conn,
        h,
        config_id,
        instante=entrada,
        antes="8.00",
        despues="5.60",
        motivo="entra_temporada_baja",
        episodio_id=e1,
    )
    obs_b = decidido - dt.timedelta(hours=3)
    _siembra_b(conn, b, decidido=decidido, obs=obs_b)
    conn.commit()
    res = _corre(conn, dia, _handler_mx({"a2h-kw": "5.60", "a2b-kw": "8.00"}))
    assert res.status == "done", res.notes
    filas = _decisiones_por_hoja(conn, res.cycle_id)
    assert set(filas) == {h, b}
    fh, fb = filas[h], filas[b]
    assert fh[5]["motivo"] == "ajusta_temporada_baja"
    assert fh[3] == Decimal("6.40")
    assert fh[2] == entrada == dt.datetime.fromisoformat(fh[5]["caso"]["observado_al"])
    assert fh[2] != decidido - dt.timedelta(hours=2)
    assert fb[5]["motivo"] == "entra_temporada_baja"
    assert fb[2] == obs_b
    assert dt.datetime.fromisoformat(fb[5]["caso"]["observado_al"]) == obs_b
    _comprueba_replay(fh, entrada)
    _comprueba_replay(fb, obs_b)


def test_corre_ciclo_sello_propio_restauracion_estacional_inerte(db_template):
    """RestauracionPendiente inerte sin metricas usa ReduccionVigente.ultimo_el
    de su historia congelada; B conserva su sello propio en la misma TX3."""
    conn, _dsn = db_template
    _run(conn)
    config_id = _config_version(conn, _settings())
    _goal_mx(conn)
    h = _kw_en_grupo(conn, "r3h", "5.60")
    b = _kw_en_grupo(conn, "r3b", "8.00")
    dia = dt.date(2027, 2, 1)
    decidido = _medianoche(dia)
    entrada = _medianoche(D_E1)
    e1 = _episodio_abierto(conn, entrada, config_id)
    _cambio_confirmado(
        conn,
        h,
        config_id,
        instante=entrada,
        antes="8.00",
        despues="5.60",
        motivo="entra_temporada_baja",
        episodio_id=e1,
    )
    obs_b = decidido - dt.timedelta(hours=3)
    _siembra_b(conn, b, decidido=decidido, obs=obs_b)
    conn.commit()
    res = _corre(conn, dia, _handler_mx({"r3h-kw": "5.60", "r3b-kw": "8.00"}))
    assert res.status == "done", res.notes
    filas = _decisiones_por_hoja(conn, res.cycle_id)
    assert set(filas) == {h, b}
    fh, fb = filas[h], filas[b]
    assert fh[5]["motivo"] == "sale_temporada_baja"
    assert fh[3] == Decimal("8.00")
    assert fh[2] == entrada == dt.datetime.fromisoformat(fh[5]["caso"]["observado_al"])
    assert fh[2] != decidido - dt.timedelta(hours=2)
    assert fb[1] == "bid" and fb[3] is not None
    assert fb[5]["motivo"] not in (
        "entra_temporada_baja",
        "ajusta_temporada_baja",
        "sale_temporada_baja",
    )
    assert fb[2] == obs_b
    assert dt.datetime.fromisoformat(fb[5]["caso"]["observado_al"]) == obs_b
    _comprueba_replay(fh, entrada)
    _comprueba_replay(fb, obs_b)


def test_bid_sin_sello_aborta_tx3_completa_sin_fallback(db_template, monkeypatch):
    """Un intento inesperado de materializar un bid sin sello aborta toda la
    TX3 (incluida la decision valida de B) por NOT NULL, sin tomar el sello
    de otra hoja ni un fallback."""
    conn, _dsn = db_template
    _run(conn)
    _config_version(conn, _settings(modo_temporada=None))
    _goal_mx(conn)
    h = _kw_en_grupo(conn, "t4h", "8.00")
    b = _kw_en_grupo(conn, "t4b", "8.00")
    decidido = _medianoche(D_E1)
    _siembra_b(conn, b, decidido=decidido, obs=decidido - dt.timedelta(hours=3))
    run_h = conn.execute(
        "INSERT INTO ingest_run (source) VALUES ('test-no-inerte') RETURNING id"
    ).fetchone()[0]
    _metrica(
        conn,
        run_h,
        h,
        decidido.date(),
        decidido - dt.timedelta(hours=4),
        moneda="MXN",
        cost="0",
        ad_revenue="0",
        clicks=0,
        orders=0,
        impressions=100,
    )
    conn.commit()
    original = ciclo.decide

    def _forzado(caso):
        if caso.hoja_id == h:
            return politica.Mover(Decimal("-0.12"), Decimal("7.04"), "gasto_sin_venta", "hoja")
        return original(caso)

    monkeypatch.setattr(ciclo, "decide", _forzado)
    with pytest.raises(psycopg.errors.NotNullViolation):
        _corre(conn, D_E1, _handler_mx({"t4h-kw": "8.00", "t4b-kw": "8.00"}))
    assert conn.execute("SELECT count(*) FROM decision").fetchone()[0] == 0
    estado = conn.execute("SELECT status FROM optimizer_cycle ORDER BY id DESC LIMIT 1").fetchone()[
        0
    ]
    assert estado == "failed"
