"""MELI FIXES 01 PR B: fallas 2, 3 y 4 de MeLi Ads.

Falla 2: las abiertas se refrescan en cada ciclo (foto de apertura intacta).
Falla 3: el ajuste de campana cierra aunque no hubiera ventas ni ACoS previo.
Falla 4: la prueba recien iniciada protege de la fuga en el mismo ciclo.

Todo entra por `evaluar_meli_ads`, `ejecutar_ciclo_meli_ads`,
`leer_propuestas_meli` y `GET /cortes`.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

import psycopg
from helpers.pg import db_desde_template
from psycopg.rows import dict_row
from psycopg.types.json import Json
from test_fabrica_f2 import _skip_db
from test_meli_ads_campanas import (
    MAPA_CRUDO,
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
    _evaluacion,
    _ingesta,
    _siembra_margen_disponible_meli,
)
from test_meli_ads_ui import _cliente
from test_schema import _test_dsn

from app.meli_ads.ciclo import ejecutar_ciclo_meli_ads
from app.meli_ads.lectura import leer_propuestas_meli
from app.meli_ads.politica import PropuestaAbierta, evaluar_meli_ads

# ---------------------------------------------------------------------------
# Semillas
# ---------------------------------------------------------------------------


def _abierta(
    conn: psycopg.Connection,
    *,
    tipo: str,
    nivel: str = "item",
    entidad_id: str = "MLM1",
    modo: str = "live",
    valores: dict | None = None,
    snapshot: dict | None = None,
    contexto: dict | None = None,
    resumen: str = "Publicacion activa con stock 24",
) -> int:
    return conn.execute(
        "INSERT INTO meli_ads_propuesta (tipo, nivel, entidad_id, modo, estado, titulo,"
        " accion_humana, resumen, dinero_en_juego, moneda, snapshot_antes, valores_sugeridos,"
        " contexto, evaluacion_id, abierta_el)"
        " VALUES (%s, %s, %s, %s, 'abierta', 'Titulo de apertura', 'Activa esta publicacion',"
        " %s, 111, 'MXN', %s, %s, %s, %s, %s) RETURNING id",
        (
            tipo,
            nivel,
            entidad_id,
            modo,
            resumen,
            Json(snapshot or {}),
            Json(valores or {}),
            Json(contexto or {}),
            _evaluacion(conn, modo),
            AHORA - dt.timedelta(days=26),
        ),
    ).fetchone()[0]


def _estados(conn: psycopg.Connection) -> dict[int, tuple[str, str | None]]:
    return {
        fila[0]: (fila[1], fila[2])
        for fila in conn.execute("SELECT id, estado, cierre_motivo FROM meli_ads_propuesta")
    }


def _foto_origen(conn: psycopg.Connection) -> list[tuple]:
    return conn.execute(
        "SELECT id, titulo, resumen, dinero_en_juego, snapshot_antes, valores_sugeridos, contexto"
        " FROM meli_ads_propuesta ORDER BY id"
    ).fetchall()


def _margen_nuevo(conn: psycopg.Connection, item_id: str, pct: str, horas: int) -> None:
    """Nueva fila append-only de estimacion: la vigente copiada con otro margen."""
    with conn.cursor(row_factory=dict_row) as cur:
        fila = cur.execute(
            "SELECT e.* FROM estimacion_escenario e JOIN listing l ON l.id = e.listing_id"
            " WHERE l.external_id = %s ORDER BY e.observed_at DESC, e.id DESC LIMIT 1",
            (item_id,),
        ).fetchone()
    del fila["id"]
    observado = AHORA - dt.timedelta(hours=horas)
    fila.update(
        contribucion_pct=Decimal(pct),
        observed_at=observado,
        source_event_id=f"{fila['source_event_id']}-{pct}-{horas}",
    )
    for clave, valor in fila.items():
        if isinstance(valor, (dict, list)):
            fila[clave] = Json(valor)
    columnas = ", ".join(fila)
    marcas = ", ".join(["%s"] * len(fila))
    conn.execute(
        f"INSERT INTO estimacion_escenario ({columnas}) VALUES ({marcas})", list(fila.values())
    )


def _configura_campana(
    conn: psycopg.Connection,
    paso: int,
    *,
    acos_target: str | None = None,
    status: str = "active",
) -> None:
    """Corrida nueva de ingesta con la misma foto y la campana reconfigurada."""
    anterior = conn.execute(
        "SELECT id FROM ingest_run WHERE source = 'meli_ads_detalle' AND ok"
        " ORDER BY finished_at DESC, id DESC LIMIT 1"
    ).fetchone()[0]
    nuevo = _ingesta(conn, finished=AHORA + dt.timedelta(seconds=paso))
    despues = AHORA + dt.timedelta(seconds=paso)
    conn.execute(
        "INSERT INTO meli_ads_campana_estado_obs (campaign_id, observed_at, nombre, status,"
        " strategy, budget, acos_target, moneda, ingest_run_id)"
        " SELECT campaign_id, %s, nombre, %s, strategy, budget, %s, moneda, %s"
        "   FROM meli_ads_campana_estado_obs WHERE ingest_run_id = %s",
        (despues, status, None if acos_target is None else Decimal(acos_target), nuevo, anterior),
    )
    conn.execute(
        "INSERT INTO meli_ads_anuncio_estado_obs (item_id, observed_at, campaign_id, titulo,"
        " permalink, ad_status, status_raw, recommended, total_amount_30d_api, cost_30d_api,"
        " moneda, ingest_run_id)"
        " SELECT item_id, %s, campaign_id, titulo, permalink, ad_status, status_raw,"
        "        recommended, total_amount_30d_api, cost_30d_api, moneda, %s"
        "   FROM meli_ads_anuncio_estado_obs WHERE ingest_run_id = %s",
        (despues, nuevo, anterior),
    )


def _venta(conn: psycopg.Connection, item_id: str) -> None:
    listing_id, product_id = conn.execute(
        "SELECT id, product_id FROM listing WHERE external_id = %s", (item_id,)
    ).fetchone()
    run_id = conn.execute(
        "INSERT INTO ingest_run (source) VALUES ('prueba_ledger') RETURNING id"
    ).fetchone()[0]
    evento = conn.execute(
        "INSERT INTO ledger_event (platform, kind, event_date, product_id, quantity, amount,"
        " amount_currency, observed_at, ingest_run_id)"
        " VALUES ('meli', 'sale', %s, %s, 1, 500, 'MXN', %s, %s) RETURNING id",
        (AYER, product_id, AHORA, run_id),
    ).fetchone()[0]
    conn.execute(
        "INSERT INTO ledger_event_atribucion (ledger_event_id, platform, listing_id,"
        " resuelto_por, ingest_run_id) VALUES (%s, 'meli', %s, 'externo_unico', %s)",
        (evento, listing_id, run_id),
    )


def _meli(conn: psycopg.Connection) -> dict[int, dict]:
    return {p["id"]: p for p in leer_propuestas_meli(conn, ahora=AHORA)["abiertas"]}


# ---------------------------------------------------------------------------
# Falla 2: refresco de abiertas
# ---------------------------------------------------------------------------

_TIPOS_ABIERTAS = (
    ("subir_presupuesto", "campaign", "C_ALTO", {"budget": "288"}),
    ("pausar_fuga_30d", "item", "MLM1", {}),
    ("ajustar_acos_margen", "item", "MLM2", {"acos_objetivo_pct": "30"}),
    ("ajustar_acos_margen", "campaign", "C_MEDIO", {"acos_target": "17.00"}),
    ("incluir_publicacion", "item", "MLM3", {"campaign_id": "C_ALTO", "grupo": "alto"}),
    ("mover_campana", "item", "MLM4", {"campaign_id": "C_ALTO", "grupo": "alto"}),
    ("iniciar_prueba", "item", "MLM5", {"campaign_id": "C_ALTO", "grupo": "alto"}),
    ("terminar_prueba", "item", "MLM6", {"ad_status": "paused"}),
)


def _abiertas_puras() -> tuple[PropuestaAbierta, ...]:
    return tuple(
        PropuestaAbierta(
            id=indice,
            tipo=tipo,
            nivel=nivel,
            entidad_id=entidad,
            modo="shadow",
            abierta_el=AHORA,
            valores_sugeridos=valores,
        )
        for indice, (tipo, nivel, entidad, valores) in enumerate(_TIPOS_ABIERTAS, start=1)
    )


def test_refresca_los_siete_tipos_y_sin_fuentes_dice_sin_dato_actual():
    anuncios = tuple(
        _anuncio_puro(
            f"MLM{i}",
            campaign_id="C_MEDIO" if i != 3 else None,
            ad_status="paused" if i in (3, 5) else "active",
            dias=_dias(cost="20", ventas="0", clicks=10),
        )
        for i in range(1, 7)
    )
    entrada = _entrada_pura(
        anuncios=anuncios,
        campanas=(
            _campana_pura("C_ALTO", dias=_dias(cost="240", ventas="1200")),
            _campana_pura("C_MEDIO", dias=_dias(cost="100", ventas="300")),
        ),
        margenes={},
        margen_disponible=False,
        catalogo_disponible=False,
        ledger_disponible=False,
        historial_disponible=False,
        abiertas=_abiertas_puras(),
    )

    refrescos = {r.propuesta_id: r for r in evaluar_meli_ads(entrada).refrescos}

    assert sorted(refrescos) == list(range(1, 9))
    for numero in (1, 3, 4, 5, 6, 7):
        assert refrescos[numero].datos_completos is False, numero
        assert "sin dato actual" in refrescos[numero].resumen, numero
    assert refrescos[2].contexto["clics_30d"] == 300
    assert refrescos[2].dinero_en_juego == Decimal("600")
    assert refrescos[5].contexto["stock"] is None
    assert refrescos[5].contexto["margen_pct"] is None
    assert refrescos[5].contexto["ordenes_90d"] is None
    assert refrescos[4].acos_objetivo_pct is None
    assert refrescos[1].contexto["margen_ponderado"] is None


def test_refresco_de_ajuste_de_campana_recalcula_el_objetivo_y_la_pausa_sin_ventas_no():
    abierta = PropuestaAbierta(
        id=9,
        tipo="ajustar_acos_margen",
        nivel="campaign",
        entidad_id="C_ALTO",
        modo="shadow",
        abierta_el=AHORA,
        valores_sugeridos={"acos_target": "12.00"},
    )
    entrada = _entrada_pura(
        campanas=(_campana_pura("C_ALTO", dias=_dias(cost="100", ventas="200")),),
        anuncios=(_anuncio_puro(campaign_id="C_ALTO", dias=_dias(cost="100", ventas="200")),),
        margenes={"MLM1": Decimal("40")},
        abiertas=(abierta,),
    )
    (refresco,) = evaluar_meli_ads(entrada).refrescos
    assert refresco.acos_objetivo_pct == Decimal("34.00")
    assert "Margen ponderado: 40.00 %" in refresco.resumen
    assert refresco.datos_completos is True

    sin_ventas = _entrada_pura(
        campanas=(_campana_pura("C_ALTO", dias=_dias(cost="100", ventas="0")),),
        anuncios=(),
        abiertas=(abierta,),
    )
    (refresco,) = evaluar_meli_ads(sin_ventas).refrescos
    assert refresco.acos_objetivo_pct is None
    assert "sin una sola venta" in refresco.resumen


def _escenario_inclusion(conn: psycopg.Connection, *, catalogo_hace: dt.timedelta) -> int:
    _config(conn, "live")
    run_id = _ingesta(conn)
    _campana(conn, run_id, cost="10", ventas="100")
    _anuncio(conn, run_id, cost="0", ventas="0", clicks=0, ad_status="paused")
    _catalogo(conn, "MLM1", stock=16, observed_at=AHORA - catalogo_hace)
    _siembra_margen_disponible_meli(conn, "MLM1", formula_version="S4", contribucion_pct="30.0000")
    _venta(conn, "MLM1")
    return _abierta(
        conn,
        tipo="incluir_publicacion",
        valores={"ad_status": "active"},
        contexto={"stock": 24, "margen_pct": "55", "ordenes_90d": 9},
    )


@_skip_db
def test_ciclo_refresca_y_cortes_muestra_datos_de_hoy_sin_tocar_la_apertura(monkeypatch):
    with db_desde_template("orbit_meli_fx_ref", base=_test_dsn(), autocommit=True) as (conn, _):
        propuesta = _escenario_inclusion(conn, catalogo_hace=dt.timedelta(hours=1))
        antes = _foto_origen(conn)

        ejecutar_ciclo_meli_ads(conn, ahora=AHORA)

        assert _foto_origen(conn) == antes
        tarjeta = _meli(conn)[propuesta]
        assert tarjeta["datos_actualizados"] is True
        assert tarjeta["resumen"] == "Stock: 16. Margen: 30.00 %. Órdenes en 90 días: 1."
        assert tarjeta["titulo"].startswith("Activar publicación: ")
        assert tarjeta["texto"] == "Activa esta publicación en Mercado Libre Ads"

        html = _cliente(conn, monkeypatch).get("/cortes").text
        assert "Stock: 16." in html
        assert "stock 24" not in html
        assert "data-meli-abierta-desde" in html
        assert "Abierta desde el 3 nov" in html
        assert "data-meli-sin-refresco" not in html


@_skip_db
def test_dato_faltante_no_recicla_el_numero_de_apertura(monkeypatch):
    with db_desde_template("orbit_meli_fx_falta", base=_test_dsn(), autocommit=True) as (conn, _):
        propuesta = _escenario_inclusion(conn, catalogo_hace=dt.timedelta(days=4))

        ejecutar_ciclo_meli_ads(conn, ahora=AHORA)

        tarjeta = _meli(conn)[propuesta]
        assert tarjeta["datos_actualizados"] is True
        assert tarjeta["resumen"] == (
            "Stock: sin dato actual. Margen: 30.00 %. Órdenes en 90 días: 1."
        )
        html = _cliente(conn, monkeypatch).get("/cortes").text
        assert "Stock: sin dato actual." in html
        assert "stock 24" not in html


@_skip_db
def test_abierta_sin_refresco_todavia_lo_dice_y_conserva_la_apertura(monkeypatch):
    with db_desde_template("orbit_meli_fx_viejo", base=_test_dsn(), autocommit=True) as (conn, _):
        propuesta = _escenario_inclusion(conn, catalogo_hace=dt.timedelta(hours=1))

        tarjeta = _meli(conn)[propuesta]
        assert tarjeta["datos_actualizados"] is False
        assert tarjeta["resumen"] == "Publicacion activa con stock 24"
        html = _cliente(conn, monkeypatch).get("/cortes").text
        assert "data-meli-sin-refresco" in html
        assert "Abierta desde el 3 nov" in html


# ---------------------------------------------------------------------------
# Falla 3: cierre del ajuste de campana
# ---------------------------------------------------------------------------


def _escenario_campana(conn: psycopg.Connection, *, ventas: str, margen: str) -> None:
    """Campana que gasta $3,000 en 30 dias, sin ACoS objetivo configurado."""
    _config(conn, "live")
    run_id = _ingesta(conn)
    _campana(conn, run_id, cost="100", ventas=ventas, acos_target=None)
    _anuncio(
        conn, run_id, cost="100", ventas=ventas, api_cost="3000", api_ventas=str(int(ventas) * 30)
    )
    if ventas != "0":
        _siembra_margen_disponible_meli(
            conn,
            "MLM1",
            formula_version="S4",
            contribucion_pct=margen,
            observed_at=AHORA - dt.timedelta(hours=10),
        )


def _ajuste(conn: psycopg.Connection) -> tuple[int, str, str | None]:
    return conn.execute(
        "SELECT id, estado, cierre_motivo FROM meli_ads_propuesta"
        " WHERE tipo = 'ajustar_acos_margen' AND nivel = 'campaign'"
    ).fetchone()


@_skip_db
def test_pausar_la_campana_sin_ventas_cierra_como_aplicada():
    with db_desde_template("orbit_meli_fx_pausa", base=_test_dsn(), autocommit=True) as (conn, _):
        _escenario_campana(conn, ventas="0", margen="0")
        ejecutar_ciclo_meli_ads(conn, ahora=AHORA)
        assert _ajuste(conn)[1] == "abierta"

        _configura_campana(conn, 1, status="paused")
        ejecutar_ciclo_meli_ads(conn, ahora=AHORA)

        assert _ajuste(conn)[1:] == ("aplicada_observada", "campana_pausada")


@_skip_db
def test_campana_sin_ventas_y_sin_pausar_no_cierra_ni_rompe_el_ciclo():
    with db_desde_template("orbit_meli_fx_nulo", base=_test_dsn(), autocommit=True) as (conn, _):
        _escenario_campana(conn, ventas="0", margen="0")
        ejecutar_ciclo_meli_ads(conn, ahora=AHORA)
        _configura_campana(conn, 1, acos_target="10")

        ejecutar_ciclo_meli_ads(conn, ahora=AHORA)
        resultado = ejecutar_ciclo_meli_ads(conn, ahora=AHORA)

        assert resultado["evaluacion_id"] is not None
        assert _ajuste(conn)[1] == "abierta"


@_skip_db
def test_configurar_el_acos_mostrado_cierra_aunque_el_margen_de_hoy_baje():
    with db_desde_template("orbit_meli_fx_dos", base=_test_dsn(), autocommit=True) as (conn, _):
        _escenario_campana(conn, ventas="200", margen="20.0000")
        ejecutar_ciclo_meli_ads(conn, ahora=AHORA)
        propuesta = _ajuste(conn)[0]
        assert _meli(conn)[propuesta]["acos_objetivo_pct"] == "17.00"

        _configura_campana(conn, 1, acos_target="17")
        _margen_nuevo(conn, "MLM1", "19.9400", horas=8)
        # Una evaluacion posterior de OTRO modo no cuenta como lo mostrado.
        conn.execute(
            "INSERT INTO meli_ads_evaluacion (fecha_corte, decided_at, modo, politica, entrada,"
            " resultado) VALUES (%s, %s, 'shadow', 'meli_ads_v1', '{}', %s)",
            (AYER, AHORA, Json({"refrescos": {str(propuesta): {"acos_objetivo_pct": "5.00"}}})),
        )
        ejecutar_ciclo_meli_ads(conn, ahora=AHORA)

        assert _ajuste(conn)[1:] == ("aplicada_observada", "acos_target_configurado")


@_skip_db
def test_compara_contra_el_ultimo_objetivo_mostrado_que_bajo():
    with db_desde_template("orbit_meli_fx_baja", base=_test_dsn(), autocommit=True) as (conn, _):
        _escenario_campana(conn, ventas="200", margen="20.0000")
        ejecutar_ciclo_meli_ads(conn, ahora=AHORA)
        propuesta = _ajuste(conn)[0]
        _margen_nuevo(conn, "MLM1", "15.0000", horas=8)
        ejecutar_ciclo_meli_ads(conn, ahora=AHORA)
        assert _meli(conn)[propuesta]["acos_objetivo_pct"] == "12.75"

        _configura_campana(conn, 1, acos_target="17")
        ejecutar_ciclo_meli_ads(conn, ahora=AHORA)
        assert _ajuste(conn)[1] == "abierta"

        _configura_campana(conn, 2, acos_target="12.75")
        ejecutar_ciclo_meli_ads(conn, ahora=AHORA)
        assert _ajuste(conn)[1:] == ("aplicada_observada", "acos_target_configurado")


@_skip_db
def test_compara_contra_el_ultimo_objetivo_mostrado_que_subio():
    with db_desde_template("orbit_meli_fx_sube", base=_test_dsn(), autocommit=True) as (conn, _):
        _escenario_campana(conn, ventas="200", margen="20.0000")
        ejecutar_ciclo_meli_ads(conn, ahora=AHORA)
        propuesta = _ajuste(conn)[0]
        _margen_nuevo(conn, "MLM1", "30.0000", horas=8)
        ejecutar_ciclo_meli_ads(conn, ahora=AHORA)
        assert _meli(conn)[propuesta]["acos_objetivo_pct"] == "25.50"

        _configura_campana(conn, 1, acos_target="25.5")
        ejecutar_ciclo_meli_ads(conn, ahora=AHORA)
        assert _ajuste(conn)[1:] == ("aplicada_observada", "acos_target_configurado")


# ---------------------------------------------------------------------------
# Falla 4: proteccion de la prueba en el mismo ciclo
# ---------------------------------------------------------------------------


def _iniciar(id_propuesta: int, item_id: str) -> PropuestaAbierta:
    return PropuestaAbierta(
        id=id_propuesta,
        tipo="iniciar_prueba",
        nivel="item",
        entidad_id=item_id,
        modo="shadow",
        abierta_el=AHORA,
        valores_sugeridos={"campaign_id": "C_ALTO", "grupo": "alto"},
    )


def test_prueba_iniciada_en_el_ciclo_protege_de_la_fuga():
    anuncio = _anuncio_puro(
        campaign_id="C_ALTO",
        dias=_dias(cost="20", ventas="0", clicks=10),
    )
    entrada = _entrada_pura(
        anuncios=(anuncio,),
        margenes={"MLM1": Decimal("45")},
        abiertas=(_iniciar(1, "MLM1"),),
    )

    evaluacion = evaluar_meli_ads(entrada)

    assert [(c.tipo, c.estado) for c in evaluacion.cierres] == [
        ("iniciar_prueba", "aplicada_observada")
    ]
    assert [p.tipo for p in evaluacion.propuestas if p.entidad_id == "MLM1"] == []


def test_prueba_recien_aplicada_no_cuenta_doble_en_el_cupo():
    paradas = tuple(
        _anuncio_puro(
            f"MLM{i}",
            campaign_id=None,
            ad_status="paused",
            stock=20,
            dias_60=_dias(cost="150"),
        )
        for i in (2, 3)
    )
    entrada = _entrada_pura(
        anuncios=(_anuncio_puro(campaign_id="C_ALTO", dias_60=_dias(cost="150")), *paradas),
        margenes={"MLM1": Decimal("45"), "MLM2": Decimal("45"), "MLM3": Decimal("45")},
        ordenes_90d={},
        abiertas=(_iniciar(1, "MLM1"),),
    )

    evaluacion = evaluar_meli_ads(entrada)

    assert sorted(p.entidad_id for p in evaluacion.propuestas if p.tipo == "iniciar_prueba") == [
        "MLM2",
        "MLM3",
    ]


@_skip_db
def test_ciclo_no_abre_la_fuga_ni_al_iniciar_la_prueba_ni_despues():
    with db_desde_template("orbit_meli_fx_prueba", base=_test_dsn(), autocommit=True) as (conn, _):
        _config(conn, "live")
        conn.execute(
            "INSERT INTO config_version (label, settings) VALUES ('mapa', %s)",
            (Json({"meli_ads_propuestas_modo": "live", "meli_campanas": MAPA_CRUDO}),),
        )
        run_id = _ingesta(conn)
        _campana(conn, run_id, "C_ALTO")
        _campana(conn, run_id, "C_MEDIO")
        _anuncio(
            conn,
            run_id,
            campaign_id="C_ALTO",
            cost="20",
            ventas="0",
            clicks=10,
            api_cost="600",
            api_ventas="0",
        )
        prueba = _abierta(
            conn,
            tipo="iniciar_prueba",
            valores={"ad_status": "active", "campaign_id": "C_ALTO", "grupo": "alto"},
        )

        ejecutar_ciclo_meli_ads(conn, ahora=AHORA)
        ejecutar_ciclo_meli_ads(conn, ahora=AHORA)

        assert _estados(conn) == {prueba: ("aplicada_observada", "prueba_iniciada")}
