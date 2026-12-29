"""MELI FIXES 03, PR B: puntos 1.1 (tarjeta de ACoS) y 1.5 (anuncios)."""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import replace
from decimal import ROUND_CEILING, ROUND_DOWN, ROUND_HALF_EVEN, ROUND_HALF_UP, Decimal

import pytest
from helpers.pg import db_desde_template
from test_fabrica_f2 import _skip_db
from test_meli_ads_ciclo import _margen_incompleta
from test_meli_ads_fixes01b import _configura_campana, _meli
from test_meli_ads_fixes02 import _ajuste, _corrida, _escenario
from test_meli_ads_ingesta import ApiFalsa, _cuenta, _metricas, _run_ok
from test_meli_ads_politica import _anuncio, _campana, _dias, _entrada
from test_meli_ads_ui import _cliente
from test_schema import _test_dsn

from app.meli_ads import acos
from app.meli_ads.ciclo import ejecutar_ciclo_meli_ads
from app.meli_ads.ingesta import ingestar_meli_ads
from app.meli_ads.politica import PropuestaAbierta, detectar_cierres, evaluar_meli_ads

CONFIGURADOS = ("28.57", "22.22", "44.44", "21.98")
MARGENES = range(15, 61)
REDONDEOS = (ROUND_HALF_UP, ROUND_HALF_EVEN, ROUND_CEILING, ROUND_DOWN)
AHORA = dt.datetime(2026, 11, 29, 20, 0, tzinfo=dt.UTC)
AYER = dt.date(2026, 11, 28)
VIEJO = dt.date(2026, 11, 25)


def _roas_en(texto: str) -> Decimal | None:
    hallado = re.search(r"ROAS objetivo[^0-9]*?en (\d+(?:\.\d+)?)", texto)
    return None if hallado is None else Decimal(hallado.group(1))


def _abierta_de_campana(sugeridos: dict, antes: str) -> PropuestaAbierta:
    return PropuestaAbierta(
        id=1,
        tipo="ajustar_acos_margen",
        nivel="campaign",
        entidad_id="C1",
        modo="shadow",
        abierta_el=AHORA,
        valores_sugeridos=sugeridos,
        snapshot_antes={"acos_target": antes},
    )


def _entrada_de_campana(
    *, configurado: str, margen: str | None = "20", ventas: str = "100", **cambios
):
    """Campana con $3,000 en 30 dias y ACoS 100 %: siempre sobre el margen."""
    base = {
        "campanas": (_campana(acos_target=configurado, dias=_dias(cost="100", ventas=ventas)),),
        "anuncios": (_anuncio(dias=_dias(cost="100", ventas=ventas)),),
        "margenes": {} if margen is None else {"MLM1": Decimal(margen)},
        "margen_disponible": margen is not None,
    }
    base.update(cambios)
    return _entrada(**base)


def _tarjeta_de_campana(entrada):
    (refresco,) = [r for r in evaluar_meli_ads(entrada).refrescos if r.propuesta_id == 1]
    return refresco


def _mostrado(refresco) -> acos.AccionAcos | None:
    guardado = {
        "accion": refresco.accion,
        "acos_objetivo_pct": None
        if refresco.acos_objetivo_pct is None
        else str(refresco.acos_objetivo_pct),
    }
    return acos.mostrado_en_refresco(guardado, None)


def _apertura(configurado: str, margen: str) -> PropuestaAbierta:
    (nueva,) = [
        p
        for p in evaluar_meli_ads(
            _entrada_de_campana(configurado=configurado, margen=margen)
        ).propuestas
        if p.tipo == "ajustar_acos_margen" and p.nivel == "campaign"
    ]
    return _abierta_de_campana(dict(nueva.valores_sugeridos), configurado)


@pytest.mark.parametrize("paso", ["0.01", "0.05", "0.1"])
def test_teclear_el_roas_mostrado_cierra_en_toda_la_malla(monkeypatch, paso):
    monkeypatch.setattr(acos, "PASO_ROAS", Decimal(paso), raising=False)
    fallos, casos = [], 0
    for configurado in CONFIGURADOS:
        for margen in MARGENES:
            casos += 1
            abierta = _apertura(configurado, str(margen))
            entrada = _entrada_de_campana(
                configurado=configurado, margen=str(margen), abiertas=(abierta,)
            )
            tarjeta = _tarjeta_de_campana(entrada)
            roas = _roas_en(tarjeta.accion_humana)
            if roas is None:
                fallos.append((configurado, margen, "la tarjeta no dice el ROAS"))
                continue
            assert Decimal(1) <= roas <= Decimal(35)
            assert Decimal(100) / roas < Decimal(configurado)
            for redondeo in REDONDEOS:
                tecleado = str((Decimal(100) / roas).quantize(Decimal("0.01"), redondeo))
                despues = replace(
                    _entrada_de_campana(
                        configurado=tecleado, margen=str(margen), abiertas=(abierta,)
                    ),
                    ultimo_mostrado={1: _mostrado(tarjeta)},
                )
                motivos = [c.cierre_motivo for c in detectar_cierres(despues)]
                if motivos != ["acos_target_configurado"]:
                    fallos.append((configurado, margen, roas, redondeo, motivos))
    assert casos == 184
    assert not fallos, f"{len(fallos)} fallos en {casos} casos: {fallos[:3]}"


def test_la_apertura_dice_el_roas_y_el_acos_equivalente():
    (nueva,) = [
        p
        for p in evaluar_meli_ads(_entrada_de_campana(configurado="28.57", margen="15")).propuestas
        if p.nivel == "campaign"
    ]
    assert nueva.accion_humana == (
        "Pon el ROAS objetivo de esta campaña en 7.9 (equivale a ACoS 12.66 %) en Mercado Libre Ads"
    )
    assert nueva.valores_sugeridos == {"acos_target": "12.75"}


def test_objetivo_que_exige_mas_de_35x_pide_pausar():
    (nueva,) = [
        p
        for p in evaluar_meli_ads(_entrada_de_campana(configurado="28.57", margen="3")).propuestas
        if p.nivel == "campaign"
    ]
    assert nueva.valores_sugeridos == {"acos_target": None, "pausar": True}
    assert "el objetivo no puede bajar más" in nueva.resumen


@pytest.mark.parametrize("sin_dato", ["margen", "ventas"])
def test_ciclo_sin_dato_conserva_el_objetivo_pedido(sin_dato):
    abierta = _abierta_de_campana({"acos_target": "25.50"}, "28.57")
    if sin_dato == "margen":
        entrada = _entrada_de_campana(configurado="28.57", margen=None, abiertas=(abierta,))
    else:
        entrada = _entrada_de_campana(
            configurado="28.57",
            margen="30",
            abiertas=(abierta,),
            campanas=(_campana(acos_target="28.57", dias=()),),
        )
    primera = _tarjeta_de_campana(
        replace(entrada, ultimo_mostrado={1: acos.AccionAcos("configurar", Decimal("25.50"))})
    )
    assert primera.acos_objetivo_pct == Decimal("25.50")
    assert _roas_en(primera.accion_humana) == Decimal("4.0")
    assert "Sin dato nuevo" in primera.resumen
    segunda = _tarjeta_de_campana(replace(entrada, ultimo_mostrado={1: _mostrado(primera)}))
    assert segunda.acos_objetivo_pct == Decimal("25.50")
    despues = replace(
        entrada,
        campanas=(replace(entrada.campanas[0], acos_target=Decimal("25.00")),),
        ultimo_mostrado={1: _mostrado(segunda)},
    )
    assert [c.cierre_motivo for c in detectar_cierres(despues)] == ["acos_target_configurado"]


def test_ciclo_sin_dato_conserva_la_pausa_pedida_y_solo_pausar_cierra():
    abierta = _abierta_de_campana({"acos_target": None, "pausar": True}, "28.57")
    entrada = _entrada_de_campana(configurado="28.57", margen=None, abiertas=(abierta,))
    entrada = replace(entrada, ultimo_mostrado={1: acos.PAUSAR})
    tarjeta = _tarjeta_de_campana(entrada)
    assert tarjeta.accion == "pausar"
    assert "pausar" in tarjeta.accion_humana
    assert "Sin dato nuevo" in tarjeta.resumen

    bajo = replace(
        entrada,
        campanas=(replace(entrada.campanas[0], acos_target=Decimal("5")),),
        ultimo_mostrado={1: _mostrado(tarjeta)},
    )
    assert detectar_cierres(bajo) == ()
    pausada = replace(bajo, campanas=(replace(bajo.campanas[0], status="paused"),))
    assert [c.cierre_motivo for c in detectar_cierres(pausada)] == ["campana_pausada"]


@_skip_db
def test_ciclo_sin_margen_conserva_lo_pedido_y_cierra_al_teclear_el_roas(monkeypatch):
    with db_desde_template("orbit_meli_f3_roas", base=_test_dsn(), autocommit=True) as (conn, _):
        _escenario(conn, acos_target="28.57", margen="30.0000")
        ejecutar_ciclo_meli_ads(conn, ahora=AHORA)
        propuesta = _ajuste(conn)[0]
        assert _meli(conn)[propuesta]["acos_objetivo_pct"] == "25.50"
        html = _cliente(conn, monkeypatch).get("/cortes").text
        assert "ROAS objetivo sugerido: 4.0 (equivale a ACoS 25.00 %)" in html

        _margen_incompleta(conn, "MLM1", observed_at=AHORA - dt.timedelta(hours=1))
        ejecutar_ciclo_meli_ads(conn, ahora=AHORA)
        tarjeta = _meli(conn)[propuesta]
        assert tarjeta["acos_objetivo_pct"] == "25.50"
        assert _roas_en(tarjeta["texto"]) == Decimal("4.0")
        assert "Sin dato nuevo" in tarjeta["resumen"]

        _configura_campana(conn, 1, acos_target="25.00")
        ejecutar_ciclo_meli_ads(conn, ahora=AHORA)
        assert _ajuste(conn)[1:] == ("aplicada_observada", "acos_target_configurado")


@_skip_db
def test_pausa_pedida_sin_margen_solo_cierra_al_pausar():
    with db_desde_template("orbit_meli_f3_pausa", base=_test_dsn(), autocommit=True) as (conn, _):
        _escenario(conn, acos_target="20")
        _corrida(conn, 1, ventas="0")
        ejecutar_ciclo_meli_ads(conn, ahora=AHORA)
        assert _ajuste(conn)[1] == "abierta"

        _margen_incompleta(conn, "MLM1", observed_at=AHORA - dt.timedelta(hours=1))
        _corrida(conn, 2, ventas="200")
        ejecutar_ciclo_meli_ads(conn, ahora=AHORA)
        _configura_campana(conn, 3, acos_target="5")
        ejecutar_ciclo_meli_ads(conn, ahora=AHORA)
        assert _ajuste(conn)[1] == "abierta"

        _configura_campana(conn, 4, acos_target="5", status="paused")
        ejecutar_ciclo_meli_ads(conn, ahora=AHORA)
        assert _ajuste(conn)[1:] == ("aplicada_observada", "campana_pausada")


def _api_un_dia(dias: tuple[dt.date, ...] = (AYER,), *, sin_campo: str | None = None) -> ApiFalsa:
    api = ApiFalsa().campana("C1").anuncio("MLM1")
    for dia in dias:
        api.dia("C1", dia, _metricas(cost="10", total="100"))
        api.dia("MLM1", dia, _metricas(cost="10", total="100"))
    return api


class _SinCampo:
    """Quita una metrica de las filas de un dia: cuadra en cero y hoy pasa como `ok`."""

    def __init__(self, api: ApiFalsa, dia: dt.date, campo: str) -> None:
        self.api, self.dia, self.campo = api, dia, campo

    def get(self, path, params=None):
        respuesta, cuando = self.api.get(path, params)
        del_dia = (params or {}).get("date_from") == self.dia.isoformat()
        if del_dia and path.endswith(("/campaigns/search", "/ads/search")):
            for fila in respuesta["results"]:
                fila["metrics"].pop(self.campo)
        return respuesta, cuando


@_skip_db
@pytest.mark.parametrize("campo", ["cost", "total_amount"])
def test_fila_sin_importe_en_el_dia_de_corte_falla_la_corrida(campo):
    with db_desde_template("orbit_meli_f3_nulo", base=_test_dsn(), autocommit=True) as (conn, _):
        ingestar_meli_ads(conn, _api_un_dia(), ahora=AHORA, dias=1)
        cliente = _SinCampo(_api_un_dia(), AYER, campo)
        with pytest.raises(Exception, match=f"sin {campo}"):
            ingestar_meli_ads(conn, cliente, ahora=AHORA, dias=1)

        assert not _run_ok(conn)
        motivo = conn.execute(
            "SELECT skip_reason FROM ingest_run ORDER BY id DESC LIMIT 1"
        ).fetchone()[0]
        assert f"sin {campo}" in motivo
        assert conn.execute("SELECT cost, ad_revenue FROM v_meli_campana_dia").fetchall() == [
            (Decimal("10.0000"), Decimal("100.0000"))
        ]


@_skip_db
def test_fila_sin_cost_en_un_dia_anterior_salta_el_dia_y_conserva_lo_guardado():
    with db_desde_template("orbit_meli_f3_viejo", base=_test_dsn(), autocommit=True) as (conn, _):
        api = _api_un_dia((VIEJO, AYER))
        ingestar_meli_ads(conn, api, ahora=AHORA, dias=7)

        resumen = ingestar_meli_ads(conn, _SinCampo(api, VIEJO, "cost"), ahora=AHORA, dias=7)

        assert resumen["dias_sin_conciliar"] == [VIEJO]
        motivo = conn.execute(
            "SELECT skip_reason FROM ingest_run ORDER BY id DESC LIMIT 1"
        ).fetchone()[0]
        assert "sin cost" in motivo and VIEJO.isoformat() in motivo
        assert conn.execute(
            "SELECT cost FROM v_meli_campana_dia WHERE metric_date = %s", (VIEJO,)
        ).fetchone() == (Decimal("10.0000"),)


def _entidades(conn) -> list[tuple]:
    return conn.execute(
        "SELECT external_id, name FROM ad_entity WHERE platform = 'meli' AND kind = 'campaign'"
        " ORDER BY external_id"
    ).fetchall()


@_skip_db
def test_campana_nueva_se_ve_sin_contabilidad_con_el_rol_de_ingesta():
    with db_desde_template("orbit_meli_f3_alta", base=_test_dsn(), autocommit=True) as (conn, _):
        api = _api_un_dia()
        conn.execute("SET ROLE app_ingest")
        ingestar_meli_ads(conn, api, ahora=AHORA, dias=1)
        ingestar_meli_ads(conn, api, ahora=AHORA, dias=1)
        conn.execute("RESET ROLE")

        assert _entidades(conn) == [("C1", "Campana C1")]
        assert _cuenta(conn, "v_meli_campana_dia") == 1

        api.campanas["C1"]["nombre"] = "Renombrada"
        conn.execute("SET ROLE app_ingest")
        ingestar_meli_ads(conn, api, ahora=AHORA, dias=1)
        conn.execute("RESET ROLE")
        assert _entidades(conn) == [("C1", "Renombrada")]


@_skip_db
def test_fila_mas_nueva_sin_nombre_no_borra_el_publicado_y_el_backfill_no_renombra():
    with db_desde_template("orbit_meli_f3_nombre", base=_test_dsn(), autocommit=True) as (conn, _):
        api = _api_un_dia((VIEJO, AYER))
        ingestar_meli_ads(conn, api, ahora=AHORA, dias=7)

        api.campanas["C1"]["nombre"] = ""
        ingestar_meli_ads(conn, api, ahora=AHORA, dias=7)
        assert _entidades(conn) == [("C1", "Campana C1")]

        api.campanas["C1"]["nombre"] = "Historico"
        ingestar_meli_ads(conn, api, ahora=AHORA, backfill_dias=7)
        assert _entidades(conn) == [("C1", "Campana C1")]


@_skip_db
def test_el_backfill_da_de_alta_la_campana_que_no_existia():
    with db_desde_template("orbit_meli_f3_back", base=_test_dsn(), autocommit=True) as (conn, _):
        ingestar_meli_ads(conn, _api_un_dia(), ahora=AHORA, backfill_dias=1)
        assert _entidades(conn) == [("C1", "Campana C1")]


@pytest.mark.parametrize("guardado", ["0", "-4.25"])
def test_objetivo_viejo_en_cero_o_negativo_pide_pausar_sin_romper(guardado):
    assert acos.mostrado_en_apertura({"acos_target": guardado}, "20") == acos.PAUSAR


@pytest.mark.parametrize(
    ("objetivo", "roas"), [("10.00", "10.0"), ("10", "10.0"), ("5.00", "20.0")]
)
def test_roas_redondo_no_sale_en_notacion_cientifica(objetivo, roas):
    assert str(acos.roas_para(Decimal(objetivo))) == roas
    assert f" en {roas} (equivale a ACoS " in acos.pedir_roas(Decimal(objetivo))


@pytest.mark.parametrize("paso", ["0.01", "0.05", "0.1"])
def test_todo_roas_del_rango_se_escribe_en_decimal(monkeypatch, paso):
    monkeypatch.setattr(acos, "PASO_ROAS", Decimal(paso))
    vistos = set()
    # Todo objetivo de dos decimales que cabe entre 1x y 35x.
    for centesimas in range(286, 10001):
        roas = acos.roas_para(Decimal(centesimas).scaleb(-2))
        vistos.add(str(roas))
        assert str(acos.acos_de_roas(roas)).count("E") == 0
    assert [texto for texto in vistos if "E" in texto] == []
    assert {Decimal(1), Decimal(10), Decimal(20), Decimal(25)} <= {Decimal(t) for t in vistos}
