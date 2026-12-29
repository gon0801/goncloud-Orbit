"""MELI FIXES 02 Etapa 1 PR B: fallas 1.2, 1.3, 1.5 y menores de anuncios.

Todo entra por `evaluar_meli_ads`, `ejecutar_ciclo_meli_ads`,
`leer_propuestas_meli` y `GET /cortes`.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

import psycopg
import pytest
from helpers.pg import db_desde_template
from psycopg.types.json import Json
from test_fabrica_f2 import _skip_db
from test_meli_ads_campanas import (
    _anuncio_puro,
    _campana_pura,
    _dias,
    _entrada_pura,
)
from test_meli_ads_ciclo import (
    AHORA,
    AYER,
    _anuncio,
    _campana,
    _catalogo,
    _config,
    _ingesta,
    _siembra_margen_disponible_meli,
)
from test_meli_ads_fixes01b import _abierta, _ajuste, _meli
from test_meli_ads_ui import _cliente
from test_schema import _test_dsn

from app.meli_ads.ciclo import ejecutar_ciclo_meli_ads
from app.meli_ads.politica import PropuestaAbierta, evaluar_meli_ads


def _corrida(
    conn: psycopg.Connection,
    paso: int,
    *,
    ventas: str = "200",
    acos_target: str | None = "20",
    status: str = "active",
) -> None:
    """Corrida de ingesta: campana que gasta $3,000 en 30 dias y su anuncio."""
    run_id = _ingesta(conn, finished=AHORA + dt.timedelta(seconds=paso))
    _campana(
        conn,
        run_id,
        cost="100",
        ventas=ventas,
        acos_target=acos_target,
        status=status,
    )
    _anuncio(
        conn,
        run_id,
        cost="100",
        ventas=ventas,
        api_cost="3000",
        api_ventas=str(int(ventas) * 30),
    )


def _escenario(conn: psycopg.Connection, *, acos_target: str | None, margen: str = "20.0000"):
    _config(conn, "live")
    _corrida(conn, 0, acos_target=acos_target)
    _siembra_margen_disponible_meli(
        conn,
        "MLM1",
        formula_version="S4",
        contribucion_pct=margen,
        observed_at=AHORA - dt.timedelta(hours=10),
    )


def _ciclo(conn: psycopg.Connection) -> None:
    ejecutar_ciclo_meli_ads(conn, ahora=AHORA)


@_skip_db
def test_configurado_menor_que_el_calculado_baja_un_paso_y_no_sube(monkeypatch):
    with db_desde_template("orbit_meli_f2_baja", base=_test_dsn(), autocommit=True) as (conn, _):
        _escenario(conn, acos_target="12")
        _ciclo(conn)
        propuesta = _ajuste(conn)[0]

        assert _meli(conn)[propuesta]["acos_objetivo_pct"] == "10.20"
        _ciclo(conn)
        assert _meli(conn)[propuesta]["acos_objetivo_pct"] == "10.20"
        html = _cliente(conn, monkeypatch).get("/cortes").text
        assert "ROAS objetivo sugerido: 9.9 (equivale a ACoS 10.10 %)" in html
        assert "17.00 %" not in html


@_skip_db
def test_configurar_exactamente_lo_mostrado_cierra_y_menos_no():
    with db_desde_template("orbit_meli_f2_exacto", base=_test_dsn(), autocommit=True) as (conn, _):
        _escenario(conn, acos_target="17.5")
        _ciclo(conn)
        propuesta = _ajuste(conn)[0]
        assert _meli(conn)[propuesta]["acos_objetivo_pct"] == "17.00"

        _corrida(conn, 1, acos_target="17.01")
        _ciclo(conn)
        assert _ajuste(conn)[1] == "abierta"

        _corrida(conn, 2, acos_target="17.00")
        _ciclo(conn)
        assert _ajuste(conn)[1:] == ("aplicada_observada", "acos_target_configurado")


@pytest.mark.parametrize("margen", ["0", "-5"])
def test_margen_cero_o_negativo_pide_pausar_y_nunca_un_objetivo(margen):
    abierta = PropuestaAbierta(
        id=1,
        tipo="ajustar_acos_margen",
        nivel="campaign",
        entidad_id="C_MEDIO",
        modo="shadow",
        abierta_el=AHORA,
        valores_sugeridos={"acos_target": "17.00"},
    )
    base = {
        "campanas": (_campana_pura("C_MEDIO", dias=_dias(cost="100", ventas="200")),),
        "anuncios": (_anuncio_puro(dias=_dias(cost="100", ventas="200")),),
        "margenes": {"MLM1": Decimal(margen)},
    }

    nueva = evaluar_meli_ads(_entrada_pura(**base)).propuestas
    (propuesta,) = [p for p in nueva if p.tipo == "ajustar_acos_margen" and p.nivel == "campaign"]
    assert propuesta.valores_sugeridos == {"acos_target": None, "pausar": True}
    assert "pausar" in propuesta.accion_humana

    (refresco,) = evaluar_meli_ads(_entrada_pura(**base, abiertas=(abierta,))).refrescos
    assert refresco.acos_objetivo_pct is None
    assert "pausar" in refresco.accion_humana


@_skip_db
def test_ventana_en_cero_pide_pausar_bajar_el_objetivo_no_cierra_y_pausar_si(monkeypatch):
    with db_desde_template("orbit_meli_f2_cero", base=_test_dsn(), autocommit=True) as (conn, _):
        _escenario(conn, acos_target="20")
        _ciclo(conn)
        propuesta = _ajuste(conn)[0]

        _corrida(conn, 1, ventas="0")
        _ciclo(conn)
        assert "pausar" in _meli(conn)[propuesta]["texto"]
        assert _meli(conn)[propuesta]["acos_objetivo_pct"] is None
        assert "Revisa si conviene pausar" in _cliente(conn, monkeypatch).get("/cortes").text

        _corrida(conn, 2, ventas="0", acos_target="15")
        _ciclo(conn)
        assert _ajuste(conn)[1] == "abierta"

        _corrida(conn, 3, ventas="0", acos_target="15", status="paused")
        _ciclo(conn)
        assert _ajuste(conn)[1:] == ("aplicada_observada", "campana_pausada")


def _refresco_viejo(conn: psycopg.Connection, propuesta: int, *, objetivo, ventas: str) -> None:
    """Evaluacion guardada antes del despliegue: su refresco no trae `accion`."""
    refresco = {
        "propuesta_id": propuesta,
        "titulo": "Revisar ACoS sobre margen: Campana",
        "accion_humana": "Ajusta el ACoS objetivo de esta campaña en Mercado Libre Ads",
        "resumen": "Revision anterior.",
        "dinero_en_juego": "3000",
        "contexto": {"ventas_30d": ventas},
        "datos_completos": True,
        "acos_objetivo_pct": objetivo,
    }
    conn.execute(
        "INSERT INTO meli_ads_evaluacion (fecha_corte, decided_at, modo, politica, entrada,"
        " resultado) VALUES (%s, %s, 'live', 'meli_ads_v1', '{}', %s)",
        (AYER, AHORA, Json({"refrescos": {str(propuesta): refresco}})),
    )


def _abierta_de_campana(conn: psycopg.Connection, *, sugerido: str, antes: str) -> int:
    return _abierta(
        conn,
        tipo="ajustar_acos_margen",
        nivel="campaign",
        entidad_id="C1",
        valores={"acos_target": sugerido},
        snapshot={"acos_target": antes},
    )


@_skip_db
def test_objetivo_viejo_mayor_o_igual_al_configurado_no_se_muestra_ni_cierra():
    with db_desde_template("orbit_meli_f2_viejo", base=_test_dsn(), autocommit=True) as (conn, _):
        _escenario(conn, acos_target="12")
        propuesta = _abierta_de_campana(conn, sugerido="17.00", antes="12")
        # Sin refresco todavia: la apertura vieja tampoco muestra el 17.
        assert _meli(conn)[propuesta]["acos_objetivo_pct"] is None
        _refresco_viejo(conn, propuesta, objetivo="17.00", ventas="6000")
        assert _meli(conn)[propuesta]["acos_objetivo_pct"] is None

        _corrida(conn, 1, acos_target="11")
        _ciclo(conn)

        assert _ajuste(conn)[1] == "abierta"
        assert _meli(conn)[propuesta]["acos_objetivo_pct"] == "9.35"


@_skip_db
def test_refresco_viejo_sin_ventas_se_toma_como_pausar():
    with db_desde_template("orbit_meli_f2_vpausa", base=_test_dsn(), autocommit=True) as (conn, _):
        _escenario(conn, acos_target="20")
        propuesta = _abierta_de_campana(conn, sugerido="17.00", antes="20")
        _refresco_viejo(conn, propuesta, objetivo=None, ventas="0")

        _corrida(conn, 1, status="paused")
        _ciclo(conn)

        assert _ajuste(conn)[1:] == ("aplicada_observada", "campana_pausada")


@_skip_db
def test_refresco_viejo_con_ventas_se_toma_como_configurar():
    with db_desde_template("orbit_meli_f2_vconf", base=_test_dsn(), autocommit=True) as (conn, _):
        _escenario(conn, acos_target="17.5")
        propuesta = _abierta_de_campana(conn, sugerido="17.00", antes="17.5")
        _refresco_viejo(conn, propuesta, objetivo="17.00", ventas="6000")

        _corrida(conn, 1, acos_target="17")
        _ciclo(conn)

        assert _ajuste(conn)[1:] == ("aplicada_observada", "acos_target_configurado")


@_skip_db
def test_stock_de_mas_de_48_horas_no_se_usa_aunque_otra_publicacion_sea_reciente():
    with db_desde_template("orbit_meli_f2_stock", base=_test_dsn(), autocommit=True) as (conn, _):
        _config(conn)
        run_id = _ingesta(conn)
        _campana(conn, run_id)
        _anuncio(conn, run_id, "MLM1")
        _anuncio(conn, run_id, "MLM2")
        _catalogo(conn, "MLM1", stock=9, observed_at=AHORA - dt.timedelta(days=10))
        _catalogo(conn, "MLM2", stock=7, observed_at=AHORA - dt.timedelta(hours=1))

        _ciclo(conn)

        entrada = conn.execute(
            "SELECT entrada FROM meli_ads_evaluacion ORDER BY id DESC LIMIT 1"
        ).fetchone()[0]
        leido = {a["item_id"]: (a["catalogo_estado"], a["stock"]) for a in entrada["anuncios"]}
        assert leido == {"MLM1": (None, None), "MLM2": ("active", 7)}
        assert entrada["catalogo_disponible"] is True


@pytest.mark.parametrize("estado", ["paused", "idle", "hold", "deleted"])
def test_terminar_prueba_se_cierra_con_cualquier_estado_retirado(estado):
    abierta = PropuestaAbierta(
        id=1,
        tipo="terminar_prueba",
        nivel="item",
        entidad_id="MLM1",
        modo="shadow",
        abierta_el=AHORA,
    )
    entrada = _entrada_pura(anuncios=(_anuncio_puro(ad_status=estado),), abiertas=(abierta,))

    (cierre,) = evaluar_meli_ads(entrada).cierres

    assert (cierre.estado, cierre.cierre_motivo) == ("aplicada_observada", "anuncio_pausado")
