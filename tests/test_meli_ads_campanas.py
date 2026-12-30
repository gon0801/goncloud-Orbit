"""MELI CAMPANAS 01 (bloques A y B): mapa, reglas puras y matriz de fallos.

Cubre la columna (5) de la matriz de la seccion 8 del diseno llamando las
entradas reales: `ejecutar_ciclo_meli_ads`, `cambia_modo_meli_ads`,
`ingestar_meli_ads` y `proxima_config`. Las pruebas puras usan `Entrada` con
`Decimal` y `None`; las de base usan una DB temporal desde el template.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from dataclasses import replace
from decimal import Decimal

import psycopg
import pytest
from helpers.pg import db_desde_template, dsn_base, pg_disponible
from psycopg.types.json import Json

from app.config_write import SettingsInvalido, proxima_config
from app.meli_ads import campanas, pruebas
from app.meli_ads.politica import (
    Anuncio,
    Campana,
    CierreReciente,
    Entrada,
    MetricaDia,
    PropuestaAbierta,
    evaluar_meli_ads,
)
from app.meli_ads.reglas import REGLAS

AHORA = dt.datetime(2026, 11, 29, 20, 0, tzinfo=dt.UTC)
AYER = dt.date(2026, 11, 28)
FIN = AYER
MAPA_CRUDO = {
    "alto": {"campaign_id": "C_ALTO", "roas": "4.5"},
    "medio": {"campaign_id": "C_MEDIO", "roas": "6"},
    "corte_sube": "40",
    "corte_baja": "36",
}

_skip_db = pytest.mark.skipif(
    not pg_disponible(), reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432"
)


def _test_dsn() -> str:
    return dsn_base()


# ---------------------------------------------------------------------------
# Pruebas puras
# ---------------------------------------------------------------------------


def _dias(
    n: int = 30,
    *,
    cost: str = "10",
    ventas: str = "0",
    clicks: int = 0,
    prints: int = 100,
    fin: dt.date = FIN,
) -> tuple[MetricaDia, ...]:
    return tuple(
        MetricaDia(
            fecha=fin - dt.timedelta(days=n - 1 - indice),
            cost=Decimal(cost),
            total_amount=Decimal(ventas),
            clicks=clicks,
            prints=prints,
        )
        for indice in range(n)
    )


def _campana_pura(
    campaign_id: str,
    *,
    status: str = "active",
    budget: str = "240",
    dias: tuple[MetricaDia, ...] | None = None,
) -> Campana:
    return Campana(
        campaign_id=campaign_id,
        nombre=campaign_id,
        status=status,
        budget=Decimal(budget),
        acos_target=Decimal("20"),
        dias=_dias() if dias is None else dias,
    )


def _anuncio_puro(
    item_id: str = "MLM1",
    *,
    campaign_id: str | None = "C_MEDIO",
    ad_status: str = "active",
    catalogo_estado: str = "active",
    stock: int = 20,
    dias: tuple[MetricaDia, ...] | None = None,
    dias_60: tuple[MetricaDia, ...] | None = None,
    dias_prueba: tuple[MetricaDia, ...] = (),
    api: str | None = "0",
) -> Anuncio:
    return Anuncio(
        item_id=item_id,
        campaign_id=campaign_id,
        titulo=f"Publicacion {item_id}",
        permalink=None,
        ad_status=ad_status,
        catalogo_estado=catalogo_estado,
        stock=stock,
        dias=_dias(cost="0") if dias is None else dias,
        dias_60=_dias(cost="0") if dias_60 is None else dias_60,
        dias_prueba=dias_prueba,
        total_amount_30d_api=None if api is None else Decimal(api),
    )


def _entrada_pura(**cambios) -> Entrada:
    base = {
        "fecha_corte": FIN,
        "modo": "shadow",
        "campanas": (
            _campana_pura("C_ALTO", dias=_dias(cost="0")),
            _campana_pura("C_MEDIO", dias=_dias(cost="0")),
        ),
        "anuncios": (),
        "margenes": {},
        "margen_disponible": True,
        "catalogo_disponible": True,
        "ledger_disponible": True,
        "mapa": campanas.construye_mapa(MAPA_CRUDO),
    }
    base.update(cambios)
    return Entrada(**base)


def _propuestas(entrada: Entrada) -> dict[str, object]:
    return {f"{p.tipo}:{p.entidad_id}": p for p in evaluar_meli_ads(entrada).propuestas}


@pytest.mark.parametrize(
    ("crudo", "mensaje"),
    [
        ({"alto": {"campaign_id": "A", "roas": "4.5"}}, "medio"),
        (
            {
                "alto": {"campaign_id": "", "roas": "4.5"},
                "medio": {"campaign_id": "B", "roas": "6"},
            },
            "campaign_id",
        ),
        (
            {
                "alto": {"campaign_id": "A", "roas": "4.5"},
                "medio": {"campaign_id": "A", "roas": "6"},
            },
            "mismo campaign_id",
        ),
        (
            {
                "alto": {"campaign_id": "A", "roas": "36"},
                "medio": {"campaign_id": "B", "roas": "6"},
            },
            "entre 1 y 35",
        ),
        (
            {
                "alto": {"campaign_id": "A", "roas": "4.5"},
                "medio": {"campaign_id": "B", "roas": "6"},
                "corte_sube": "36",
                "corte_baja": "36",
            },
            "corte_baja",
        ),
    ],
)
def test_proxima_config_rechaza_cada_regla_del_mapa(crudo, mensaje):
    with pytest.raises(SettingsInvalido, match=mensaje):
        proxima_config({"meli_ads_propuestas_modo": "shadow"}, "meli", meli_campanas=crudo)


def test_proxima_config_guarda_el_mapa_canonico():
    nuevo, cambios = proxima_config(
        {"meli_ads_propuestas_modo": "shadow"}, "meli", meli_campanas=MAPA_CRUDO
    )
    assert nuevo["meli_campanas"] == {
        "alto": {"campaign_id": "C_ALTO", "roas": "4.5"},
        "medio": {"campaign_id": "C_MEDIO", "roas": "6"},
        "corte_sube": "40",
        "corte_baja": "36",
    }
    assert any("campanas MeLi" in cambio for cambio in cambios)


def test_histeresis_39_41_39_35_mueve_una_vez_a_cada_lado():
    pasos = [("C_MEDIO", "39", False), ("C_MEDIO", "41", True), ("C_ALTO", "39", False)]
    for campaign_id, margen, mueve in pasos:
        entrada = _entrada_pura(
            anuncios=(_anuncio_puro("MLM1", campaign_id=campaign_id),),
            margenes={"MLM1": Decimal(margen)},
        )
        propuestas = _propuestas(entrada)
        assert ("mover_campana:MLM1" in propuestas) is mueve, (campaign_id, margen, propuestas)
    # 35 desde C_ALTO baja a medio.
    entrada = _entrada_pura(
        anuncios=(_anuncio_puro("MLM1", campaign_id="C_ALTO"),),
        margenes={"MLM1": Decimal("35")},
    )
    propuesta = _propuestas(entrada)["mover_campana:MLM1"]
    assert propuesta.valores_sugeridos["campaign_id"] == "C_MEDIO"


def test_movimiento_maximo_cada_30_dias():
    entrada = _entrada_pura(
        anuncios=(_anuncio_puro("MLM1", campaign_id="C_MEDIO"),),
        margenes={"MLM1": Decimal("45")},
        cierres_recientes=(
            CierreReciente(
                tipo="mover_campana",
                nivel="item",
                entidad_id="MLM1",
                estado="aplicada_observada",
                cerrada_el=FIN - dt.timedelta(days=10),
            ),
        ),
    )
    evaluacion = evaluar_meli_ads(entrada)
    assert "mover_campana:MLM1" not in _propuestas(entrada)
    assert evaluacion.motivos["mover_campana:MLM1"] == "movido_recientemente"


def test_inclusion_legacy_sin_mapa_sigue_igual_y_marca_mapa_no_configurado():
    anuncio = _anuncio_puro(
        "MLM9",
        campaign_id=None,
        ad_status="paused",
        stock=20,
        dias=_dias(cost="0"),
    )
    entrada = _entrada_pura(
        mapa=None,
        anuncios=(anuncio,),
        margenes={"MLM9": Decimal("30")},
        ordenes_90d={"MLM9": 3},
    )
    evaluacion = evaluar_meli_ads(entrada)
    propuestas = _propuestas(entrada)
    assert "incluir_publicacion:MLM9" in propuestas
    assert propuestas["incluir_publicacion:MLM9"].valores_sugeridos == {"ad_status": "active"}
    assert evaluacion.motivos["mover_campana:MLM9"] == "mapa_no_configurado"
    assert evaluacion.motivos["iniciar_prueba:MLM9"] == "mapa_no_configurado"


def test_mapa_ilegible_no_abre_ni_cierra_nada_del_destino():
    abierta = PropuestaAbierta(
        id=1,
        tipo="incluir_publicacion",
        nivel="item",
        entidad_id="MLM9",
        modo="shadow",
        abierta_el=AHORA,
        valores_sugeridos={"campaign_id": "C_ALTO"},
    )
    anuncio = _anuncio_puro(
        "MLM9", campaign_id=None, ad_status="paused", stock=20, dias=_dias(cost="0")
    )
    entrada = _entrada_pura(
        mapa=None,
        mapa_disponible=False,
        anuncios=(anuncio,),
        margenes={"MLM9": Decimal("30")},
        ordenes_90d={"MLM9": 3},
        abiertas=(abierta,),
    )
    evaluacion = evaluar_meli_ads(entrada)
    assert evaluacion.propuestas == ()
    assert evaluacion.cierres == ()
    assert evaluacion.motivos["incluir_publicacion:MLM9"] == "mapa_no_disponible"


def _prueba(clics: int, *, inicio: dt.date = FIN - dt.timedelta(days=15)) -> Entrada:
    dias = tuple(
        MetricaDia(
            fecha=inicio + dt.timedelta(days=indice),
            clicks=clics // 10,
            cost=Decimal("29.5"),
            total_amount=Decimal("0"),
        )
        for indice in range(10)
    )
    return _entrada_pura(
        anuncios=(_anuncio_puro("MLM1", dias=_dias(cost="0"), dias_prueba=dias),),
        margenes={"MLM1": Decimal("45")},
        historial_pruebas=(
            campanas.PruebaHistorial(
                tipo="iniciar_prueba", entidad_id="MLM1", estado="aplicada_observada", dia=inicio
            ),
        ),
    )


def test_prueba_termina_con_260_clics_y_no_con_259():
    assert pruebas.evalua_terminar(_prueba(259), _prueba(259).anuncios[0]).propone is False
    evaluacion = pruebas.evalua_terminar(_prueba(260), _prueba(260).anuncios[0])
    assert evaluacion.propone is True
    assert evaluacion.clics == 260


def test_prueba_120_clics_pausa_por_stock_y_140_mas_si_termina():
    inicio = FIN - dt.timedelta(days=30)
    dias = tuple(
        MetricaDia(
            fecha=inicio + dt.timedelta(days=indice),
            clicks=12,
            cost=Decimal("29.5"),
            total_amount=Decimal("0"),
        )
        for indice in range(10)
    ) + tuple(
        MetricaDia(
            fecha=FIN - dt.timedelta(days=13 - indice),
            clicks=10,
            cost=Decimal("29.5"),
            total_amount=Decimal("0"),
        )
        for indice in range(14)
    )
    entrada = _entrada_pura(
        anuncios=(_anuncio_puro("MLM1", dias=_dias(cost="0"), dias_prueba=dias),),
        margenes={"MLM1": Decimal("45")},
        historial_pruebas=(
            campanas.PruebaHistorial(
                tipo="iniciar_prueba", entidad_id="MLM1", estado="aplicada_observada", dia=inicio
            ),
        ),
    )
    evaluacion = pruebas.evalua_terminar(entrada, entrada.anuncios[0])
    assert (evaluacion.propone, evaluacion.clics) == (True, 260)


def test_inclusion_aplicada_solo_si_corre_en_la_campana_pedida():
    from app.meli_ads.politica import detectar_cierres

    abierta = PropuestaAbierta(
        id=1,
        tipo="incluir_publicacion",
        nivel="item",
        entidad_id="MLM1",
        modo="shadow",
        abierta_el=AHORA,
        valores_sugeridos={"ad_status": "active", "campaign_id": "C_ALTO"},
    )
    en_destino = _entrada_pura(
        anuncios=(_anuncio_puro("MLM1", campaign_id="C_ALTO"),),
        margenes={"MLM1": Decimal("45")},
        abiertas=(abierta,),
    )
    assert [(c.estado, c.cierre_motivo) for c in detectar_cierres(en_destino)] == [
        ("aplicada_observada", "anuncio_activado")
    ]
    en_otra = _entrada_pura(
        anuncios=(_anuncio_puro("MLM1", campaign_id="C_MEDIO"),),
        margenes={"MLM1": Decimal("45")},
        abiertas=(abierta,),
    )
    assert [(c.estado, c.cierre_motivo) for c in detectar_cierres(en_otra)] == [
        ("obsoleta", "activada_en_otra_campana")
    ]
    # Una abierta anterior al mapa (sin destino) caduca y se reabre con el suyo.
    sin_destino = PropuestaAbierta(
        id=2,
        tipo="incluir_publicacion",
        nivel="item",
        entidad_id="MLM1",
        modo="shadow",
        abierta_el=AHORA,
        valores_sugeridos={"ad_status": "active"},
    )
    previa = _entrada_pura(
        anuncios=(
            _anuncio_puro(
                "MLM1", campaign_id=None, ad_status="paused", stock=20, dias=_dias(cost="0")
            ),
        ),
        margenes={"MLM1": Decimal("45")},
        ordenes_90d={"MLM1": 3},
        abiertas=(sin_destino,),
    )
    evaluacion = evaluar_meli_ads(previa)
    assert [(c.estado, c.cierre_motivo) for c in evaluacion.cierres] == [
        ("obsoleta", "destino_cambio")
    ]
    assert "incluir_publicacion:MLM1" in _propuestas(previa)


def test_prueba_no_termina_con_venta_indirecta_del_api():
    entrada = _prueba(260)
    anuncio = Anuncio(
        **{
            **entrada.anuncios[0].__dict__,
            "total_amount_30d_api": Decimal("100"),
        }
    )
    evaluacion = pruebas.evalua_terminar(entrada, anuncio)
    assert evaluacion.propone is False
    assert evaluacion.motivo == "vendio"


def test_una_sola_prueba_por_publicacion():
    inicio = FIN - dt.timedelta(days=40)
    entrada = _entrada_pura(
        anuncios=(_anuncio_puro("MLM9", campaign_id=None, ad_status="paused", stock=20),),
        margenes={"MLM9": Decimal("45")},
        historial_pruebas=(
            campanas.PruebaHistorial(
                tipo="iniciar_prueba", entidad_id="MLM9", estado="aplicada_observada", dia=inicio
            ),
            campanas.PruebaHistorial(
                tipo="terminar_prueba",
                entidad_id="MLM9",
                estado="aplicada_observada",
                dia=FIN - dt.timedelta(days=5),
            ),
        ),
    )
    evaluacion = evaluar_meli_ads(entrada)
    assert "iniciar_prueba:MLM9" not in _propuestas(entrada)
    assert evaluacion.motivos["iniciar_prueba:MLM9"] == "prueba_ya_hecha"


def test_fuga_no_aplica_a_una_publicacion_en_prueba():
    entrada = _prueba(150)
    anuncio = Anuncio(
        **{
            **entrada.anuncios[0].__dict__,
            "dias": _dias(cost="10", ventas="0", clicks=5),
            "cost_30d_api": Decimal("300"),
        }
    )
    entrada = Entrada(**{**entrada.__dict__, "anuncios": (anuncio,)})
    evaluacion = evaluar_meli_ads(entrada)
    assert "pausar_fuga_30d:MLM1" not in _propuestas(entrada)
    assert evaluacion.motivos["pausar_fuga_30d:MLM1"] == "en_prueba"


def test_prueba_sin_gasto_de_referencia_no_se_abre():
    entrada = _entrada_pura(
        anuncios=(
            _anuncio_puro(
                "MLM9",
                campaign_id=None,
                ad_status="paused",
                dias=_dias(cost="0", prints=0),
                dias_60=_dias(cost="0", prints=0),
            ),
        ),
        margenes={"MLM9": Decimal("45")},
        ordenes_90d={"MLM9": 0},
    )
    evaluacion = evaluar_meli_ads(entrada)
    assert "iniciar_prueba:MLM9" not in _propuestas(entrada)
    assert evaluacion.motivos["iniciar_prueba:MLM9"] == "gasto_referencia_no_disponible"


def test_prueba_sin_presupuesto_libre_no_se_abre():
    entrada = _entrada_pura(
        campanas=(
            _campana_pura("C_ALTO", budget="5", dias=_dias(cost="10")),
            _campana_pura("C_MEDIO", budget="5", dias=_dias(cost="10")),
        ),
        anuncios=(
            _anuncio_puro(
                "MLM9",
                campaign_id=None,
                ad_status="paused",
                dias=_dias(cost="0"),
                dias_60=_dias(cost="40"),
            ),
        ),
        margenes={"MLM9": Decimal("45")},
        ordenes_90d={"MLM9": 0},
    )
    evaluacion = evaluar_meli_ads(entrada)
    assert "iniciar_prueba:MLM9" not in _propuestas(entrada)
    assert evaluacion.motivos["iniciar_prueba:MLM9"] == "sin_presupuesto_libre"


def test_el_cupo_de_pruebas_descuenta_las_abiertas_del_presupuesto():
    """Libre para UNA prueba y una abierta: no sale otra (regla del diseno).

    Una propuesta abierta todavia no gasta, asi que el promedio de 7 dias no
    la ve; el cupo tiene que descontarla del presupuesto, no solo del tope 3.
    """
    entrada = _entrada_pura(
        campanas=(
            _campana_pura("C_ALTO", budget="30", dias=_dias(cost="10")),
            _campana_pura("C_MEDIO", budget="30", dias=_dias(cost="10")),
        ),
        anuncios=(
            _anuncio_puro(
                "REF", campaign_id="C_ALTO", dias=_dias(cost="40"), dias_60=_dias(cost="40")
            ),
        ),
    )
    referencia = pruebas.gasto_referencia(entrada)
    assert pruebas.presupuesto_sin_gastar(entrada) == Decimal("40.0000")
    assert pruebas.cupo_pruebas(entrada, 0, referencia) == (1, None)
    assert pruebas.cupo_pruebas(entrada, 1, referencia) == (0, "sin_presupuesto_libre")
    assert pruebas.cupo_pruebas(entrada, 3, referencia) == (0, "sin_presupuesto_libre")


# ---------------------------------------------------------------------------
# Base de datos
# ---------------------------------------------------------------------------


def _huella(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _config(conn: psycopg.Connection, modo: str = "shadow", mapa: dict | None = None) -> None:
    settings: dict = {"meli_ads_propuestas_modo": modo}
    if mapa is not None:
        settings["meli_campanas"] = mapa
    conn.execute(
        "INSERT INTO config_version (label, settings) VALUES ('prueba', %s)",
        (Json(settings),),
    )


def _ingesta(conn: psycopg.Connection, *, finished: dt.datetime = AHORA, ok: bool = True) -> int:
    run_id = conn.execute(
        "INSERT INTO ingest_run (source) VALUES ('meli_ads_detalle') RETURNING id"
    ).fetchone()[0]
    conn.execute(
        "UPDATE ingest_run SET ok = %s, finished_at = %s WHERE id = %s", (ok, finished, run_id)
    )
    return run_id


def _campana(
    conn: psycopg.Connection,
    run_id: int,
    campaign_id: str = "C_ALTO",
    *,
    dias: int = 30,
    cost: str = "10",
    total: str = "0",
    status: str = "active",
    budget: str = "240",
    fin: dt.date = AYER,
) -> None:
    inicio = fin - dt.timedelta(days=dias - 1)
    for indice in range(dias):
        fecha = inicio + dt.timedelta(days=indice)
        conn.execute(
            "INSERT INTO meli_ads_campana_obs (campaign_id, metric_date, observed_at, nombre,"
            " cost, direct_amount, indirect_amount, total_amount, clicks, prints,"
            " units_quantity, organic_units_quantity, sov, moneda, ingest_run_id, huella_fila)"
            " VALUES (%s, %s, %s, %s, %s, 0, 0, %s, 1, 100, 0, 0, 0, 'MXN', %s, %s)",
            (
                campaign_id,
                fecha,
                AHORA,
                campaign_id,
                Decimal(cost),
                Decimal(total),
                run_id,
                _huella(f"c:{campaign_id}:{fecha}:{cost}:{total}:{run_id}"),
            ),
        )
    conn.execute(
        "INSERT INTO meli_ads_campana_estado_obs (campaign_id, observed_at, nombre, status,"
        " strategy, budget, acos_target, moneda, ingest_run_id)"
        " VALUES (%s, %s, %s, %s, 'budget', %s, 20, 'MXN', %s)",
        (campaign_id, AHORA, campaign_id, status, Decimal(budget), run_id),
    )


def _anuncio(
    conn: psycopg.Connection,
    run_id: int,
    item_id: str = "MLM1",
    *,
    campaign_id: str | None = "C_MEDIO",
    dias: int = 30,
    cost: str = "0",
    ventas: str = "0",
    clicks: int = 0,
    prints: int = 100,
    ad_status: str = "active",
    api_ventas: str | None = "0",
    stock: int | None = None,
    catalogo: str = "active",
    fin: dt.date = AYER,
    foto: bool = True,
) -> None:
    inicio = fin - dt.timedelta(days=max(0, dias) - 1) if dias else fin
    for indice in range(dias):
        fecha = inicio + dt.timedelta(days=indice)
        conn.execute(
            "INSERT INTO meli_ads_anuncio_obs (item_id, metric_date, observed_at, campaign_id,"
            " titulo, permalink, cost, direct_amount, indirect_amount, total_amount, clicks,"
            " prints, direct_units, indirect_units, units_quantity, moneda, ingest_run_id,"
            " huella_fila)"
            " VALUES (%s, %s, %s, %s, %s, NULL, %s, %s, 0, %s, %s, %s, 0, 0, 0, 'MXN', %s, %s)",
            (
                item_id,
                fecha,
                AHORA,
                campaign_id,
                item_id,
                Decimal(cost),
                Decimal(ventas),
                Decimal(ventas),
                clicks,
                prints,
                run_id,
                _huella(f"a:{item_id}:{fecha}:{cost}:{ventas}:{clicks}:{run_id}"),
            ),
        )
    if not foto:
        return
    conn.execute(
        "INSERT INTO meli_ads_anuncio_estado_obs (item_id, observed_at, campaign_id, titulo,"
        " permalink, ad_status, status_raw, recommended, total_amount_30d_api,"
        " cost_30d_api, moneda, ingest_run_id)"
        " VALUES (%s, %s, %s, %s, NULL, %s, %s, true, %s, 0, 'MXN', %s)",
        (
            item_id,
            AHORA,
            campaign_id,
            item_id,
            ad_status,
            ad_status,
            None if api_ventas is None else Decimal(api_ventas),
            run_id,
        ),
    )
    if catalogo is not None:
        conn.execute(
            "INSERT INTO meli_publicacion_observation (item_id, metric_date, observed_at, estado,"
            " stock) VALUES (%s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
            (item_id, AYER, AHORA, catalogo, stock),
        )


def _dia(
    conn: psycopg.Connection,
    run_id: int,
    item_id: str,
    fecha: dt.date,
    *,
    clicks: int | None = 0,
    cost: str = "0",
    total: str = "0",
    direct: str = "0",
) -> None:
    conn.execute(
        "INSERT INTO meli_ads_anuncio_obs (item_id, metric_date, observed_at, campaign_id,"
        " titulo, permalink, cost, direct_amount, indirect_amount, total_amount, clicks,"
        " prints, direct_units, indirect_units, units_quantity, moneda, ingest_run_id,"
        " huella_fila)"
        " VALUES (%s, %s, %s, NULL, %s, NULL, %s, %s, 0, %s, %s, 100, 0, 0, 0, 'MXN', %s, %s)",
        (
            item_id,
            fecha,
            AHORA,
            item_id,
            Decimal(cost),
            Decimal(direct),
            Decimal(total),
            clicks,
            run_id,
            _huella(f"d:{item_id}:{fecha}:{clicks}:{cost}:{run_id}"),
        ),
    )


def _producto_listing(conn: psycopg.Connection, item_id: str) -> tuple[int, int]:
    product_id = conn.execute(
        "INSERT INTO product (odoo_sku, name) VALUES (%s, 'Producto')"
        " ON CONFLICT (odoo_sku) DO UPDATE SET name = EXCLUDED.name RETURNING id",
        (f"SKU-{item_id}",),
    ).fetchone()[0]
    listing_id = conn.execute(
        "INSERT INTO listing (product_id, platform, external_id, seller_sku)"
        " VALUES (%s, 'meli', %s, %s) ON CONFLICT (platform, external_id)"
        " DO UPDATE SET seller_sku = EXCLUDED.seller_sku RETURNING id",
        (product_id, item_id, f"SKU-{item_id}"),
    ).fetchone()[0]
    return product_id, listing_id


def _margen(
    conn: psycopg.Connection,
    item_id: str,
    pct: str = "45",
    *,
    observed_at: dt.datetime = AHORA,
    estado: str = "disponible",
) -> None:
    """Fila S4 disponible completa (reusa la siembra de MELI ADS 01)."""
    from test_meli_ads_ciclo import _siembra_margen_disponible_meli

    _siembra_margen_disponible_meli(
        conn,
        item_id,
        formula_version="S4",
        contribucion_pct=pct,
        contribucion="500.0000",
        observed_at=observed_at,
        sufijo=f"{item_id}-{observed_at.isoformat()}-{estado}",
    )


def _ledger_fresco(conn: psycopg.Connection, observed_at: dt.datetime = AHORA) -> None:
    run_id = conn.execute(
        "INSERT INTO ingest_run (source) VALUES ('prueba_ledger') RETURNING id"
    ).fetchone()[0]
    conn.execute(
        "INSERT INTO ledger_event (platform, kind, event_date, quantity, amount,"
        " amount_currency, observed_at, ingest_run_id)"
        " VALUES ('meli', 'sale', %s, 1, 100, 'MXN', %s, %s)",
        (AYER, observed_at, run_id),
    )


def _venta_atribuida(
    conn: psycopg.Connection, item_id: str, ordenes: int = 1, *, amount: str = "500"
) -> None:
    product_id, listing_id = _producto_listing(conn, item_id)
    run_id = conn.execute(
        "INSERT INTO ingest_run (source) VALUES ('prueba_ledger') RETURNING id"
    ).fetchone()[0]
    for _ in range(ordenes):
        evento = conn.execute(
            "INSERT INTO ledger_event (platform, kind, event_date, product_id, quantity, amount,"
            " amount_currency, observed_at, ingest_run_id)"
            " VALUES ('meli', 'sale', %s, %s, 1, %s, 'MXN', %s, %s) RETURNING id",
            (AYER, product_id, Decimal(amount), AHORA, run_id),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO ledger_event_atribucion (ledger_event_id, platform, listing_id,"
            " resuelto_por, ingest_run_id) VALUES (%s, 'meli', %s, 'externo_unico', %s)",
            (evento, listing_id, run_id),
        )


def _evaluacion(conn: psycopg.Connection, modo: str = "shadow") -> int:
    return conn.execute(
        "INSERT INTO meli_ads_evaluacion (fecha_corte, decided_at, modo, politica, entrada,"
        " resultado) VALUES (%s, %s, %s, 'meli_ads_v1', '{}', '{}') RETURNING id",
        (AYER, AHORA, modo),
    ).fetchone()[0]


def _propuesta(
    conn: psycopg.Connection,
    evaluacion_id: int,
    *,
    tipo: str,
    entidad_id: str = "MLM1",
    modo: str = "shadow",
    estado: str = "abierta",
    cerrada_el: dt.datetime | None = None,
    cierre_motivo: str | None = None,
    abierta_el: dt.datetime | None = None,
    descartada_por: str | None = None,
    descartada_hasta: dt.date | None = None,
    valores: dict | None = None,
) -> int:
    if estado != "abierta" and cierre_motivo is None:
        cierre_motivo = "condicion_ya_no_se_cumple"
    if abierta_el is None:
        abierta_el = (
            cerrada_el - dt.timedelta(hours=1)
            if cerrada_el is not None
            else AHORA - dt.timedelta(days=20)
        )
    return conn.execute(
        "INSERT INTO meli_ads_propuesta (tipo, nivel, entidad_id, modo, estado, titulo,"
        " accion_humana, resumen, dinero_en_juego, moneda, snapshot_antes, valores_sugeridos,"
        " contexto, evaluacion_id, abierta_el, cerrada_el, cierre_motivo, descartada_por,"
        " descartada_hasta)"
        " VALUES (%s, 'item', %s, %s, %s, 't', 'a', 'r', NULL, 'MXN', '{}', %s, '{}', %s, %s,"
        " %s, %s, %s, %s) RETURNING id",
        (
            tipo,
            entidad_id,
            modo,
            estado,
            Json(valores or {}),
            evaluacion_id,
            abierta_el,
            cerrada_el,
            cierre_motivo,
            descartada_por,
            descartada_hasta,
        ),
    ).fetchone()[0]


def _abiertas(conn: psycopg.Connection) -> list[tuple[str, str, dict]]:
    return [
        (fila[0], fila[1], fila[2] or {})
        for fila in conn.execute(
            "SELECT tipo, entidad_id, valores_sugeridos FROM meli_ads_propuesta"
            " WHERE estado = 'abierta' ORDER BY tipo, entidad_id"
        )
    ]


def _cierres(conn: psycopg.Connection) -> dict[int, tuple[str, str | None]]:
    return {
        fila[0]: (fila[1], fila[2])
        for fila in conn.execute("SELECT id, estado, cierre_motivo FROM meli_ads_propuesta")
    }


def _escenario_mapa(conn: psycopg.Connection, *, mapa: dict | None = MAPA_CRUDO) -> int:
    _config(conn, "shadow", mapa)
    run_id = _ingesta(conn)
    _campana(conn, run_id, "C_ALTO")
    _campana(conn, run_id, "C_MEDIO")
    return run_id


@_skip_db
def test_cli_meli_campanas_mapa_guarda_con_admin(monkeypatch):
    from app import cli

    with db_desde_template("orbit_mc_cli", base=_test_dsn(), autocommit=True) as (conn, dsn):
        _config(conn)
        monkeypatch.setenv("ORBIT_DSN_ADMIN", dsn)
        assert cli.main(["meli-campanas-mapa", "--alto", "C_ALTO:4.5", "--medio", "C_MEDIO:6"]) == 0
        settings = conn.execute(
            "SELECT settings FROM config_version ORDER BY id DESC LIMIT 1"
        ).fetchone()[0]
        assert settings["meli_campanas"]["alto"]["campaign_id"] == "C_ALTO"
        antes = conn.execute("SELECT count(*) FROM config_version").fetchone()[0]
        assert cli.main(["meli-campanas-mapa", "--alto", "C_ALTO:0", "--medio", "C_MEDIO:6"]) == 2
        assert conn.execute("SELECT count(*) FROM config_version").fetchone()[0] == antes


@_skip_db
def test_ciclo_mapa_pausado_no_mueve_y_campana_ausente_espera():
    with db_desde_template("orbit_mc_pausada", base=_test_dsn(), autocommit=True) as (conn, _):
        mapa = {
            "alto": {"campaign_id": "C_PAUSADA", "roas": "4.5"},
            "medio": {"campaign_id": "C_MEDIO", "roas": "6"},
        }
        _config(conn, "shadow", mapa)
        run_id = _ingesta(conn)
        _campana(conn, run_id, "C_PAUSADA", status="paused")
        _campana(conn, run_id, "C_MEDIO")
        _campana(conn, run_id, "C_OTRA")
        _anuncio(conn, run_id, "MLM1", campaign_id="C_OTRA")
        _anuncio(conn, run_id, "MLM2", campaign_id="C_FANTASMA")
        _margen(conn, "MLM1")
        _margen(conn, "MLM2")
        ejecutar = _importa_ciclo()
        resultado = ejecutar(conn, ahora=AHORA)
        assert resultado["propuestas"] == 0
        motivos = conn.execute(
            "SELECT resultado FROM meli_ads_evaluacion ORDER BY id DESC LIMIT 1"
        ).fetchone()[0]["motivos"]
        assert motivos["mover_campana:MLM1"] == "campana_destino_no_activa"
        assert motivos["mover_campana:MLM2"] == "campana_desconocida"


def _variantes(conn: psycopg.Connection, item_id: str, stocks: list[int | None]) -> None:
    """Foto de catalogo mas nueva, con la suma en `stock` como la escribe el catalogo."""
    conn.execute(
        "INSERT INTO meli_publicacion_observation (item_id, metric_date, observed_at, estado,"
        " stock, variantes) VALUES (%s, %s, %s, 'active', %s, %s::jsonb)",
        (
            item_id,
            AYER,
            AHORA + dt.timedelta(seconds=1),
            None if None in stocks else sum(s for s in stocks if s is not None),
            json.dumps(
                [
                    {"variante_ext": str(i), "seller_sku": f"{item_id}-{i}", "stock": stock}
                    for i, stock in enumerate(stocks)
                ]
            ),
        ),
    )


@_skip_db
def test_ciclo_no_suma_variantes_que_comparten_la_misma_caja():
    """MLM2737034243 (2026-12-28): 7 variantes con 6 juegos no son 42 juegos."""
    with db_desde_template("orbit_mc_variantes", base=_test_dsn(), autocommit=True) as (conn, _):
        run_id = _escenario_mapa(conn)
        casos = {"MLM_POCOS": [6] * 7, "MLM_SOBRA": [16, 3], "MLM_NULO": [16, None]}
        for indice, (item_id, stocks) in enumerate(casos.items()):
            _anuncio(
                conn, run_id, item_id, campaign_id=None, ad_status="paused", dias=30, catalogo=None
            )
            _variantes(conn, item_id, stocks)
            _margen(conn, item_id)
            _venta_atribuida(conn, item_id, amount=str(500 + indice))

        _importa_ciclo()(conn, ahora=AHORA)

        assert [item for tipo, item, _ in _abiertas(conn) if tipo == "incluir_publicacion"] == [
            "MLM_SOBRA"
        ]
        motivos, stock = conn.execute(
            "SELECT e.resultado->'motivos', p.contexto->'stock' FROM meli_ads_evaluacion e"
            " JOIN meli_ads_propuesta p ON p.evaluacion_id = e.id"
            " WHERE p.entidad_id = 'MLM_SOBRA' ORDER BY e.id DESC LIMIT 1"
        ).fetchone()
        assert stock == 16
        assert motivos["incluir_publicacion:MLM_POCOS"] == "stock_bajo"
        assert motivos["incluir_publicacion:MLM_NULO"] == "dato_faltante"


@_skip_db
def test_ciclo_idle_se_propone_con_su_campana_y_abre_prueba_sin_ventas():
    with db_desde_template("orbit_mc_idle", base=_test_dsn(), autocommit=True) as (conn, _):
        run_id = _escenario_mapa(conn)
        _anuncio(
            conn,
            run_id,
            "MLM_A",
            campaign_id=None,
            ad_status="paused",
            dias=30,
            cost="40",
            stock=20,
        )
        _anuncio(conn, run_id, "MLM_P", campaign_id=None, ad_status="idle", dias=0, stock=20)
        _anuncio(
            conn, run_id, "MLM_N", campaign_id="C_ALTO", dias=30, cost="0", clicks=0, api_ventas="0"
        )
        _margen(conn, "MLM_A")
        _margen(conn, "MLM_P")
        _margen(conn, "MLM_N")
        _venta_atribuida(conn, "MLM_A")
        evaluacion = _evaluacion(conn)
        for indice in range(5):
            _propuesta(
                conn,
                evaluacion,
                tipo="incluir_publicacion",
                entidad_id=f"OTRO{indice}",
                valores={"ad_status": "active", "campaign_id": "C_ALTO"},
            )
        resultado = _importa_ciclo()(conn, ahora=AHORA)
        abiertas = _abiertas(conn)
        assert (
            "incluir_publicacion",
            "MLM_A",
            {"ad_status": "active", "campaign_id": "C_ALTO", "grupo": "alto"},
        ) in [(tipo, item, valores) for tipo, item, valores in abiertas]
        assert (
            "iniciar_prueba",
            "MLM_P",
            {"ad_status": "active", "campaign_id": "C_ALTO", "grupo": "alto"},
        ) in [(tipo, item, valores) for tipo, item, valores in abiertas]
        assert "MLM_N" not in {item for _tipo, item, _valores in abiertas}
        assert resultado["propuestas"] >= 2


@_skip_db
def test_ciclo_prueba_respeta_presupuesto_y_gasto_de_referencia():
    with db_desde_template("orbit_mc_sinplata", base=_test_dsn(), autocommit=True) as (conn, _):
        _config(conn, "shadow", MAPA_CRUDO)
        run_id = _ingesta(conn)
        _campana(conn, run_id, "C_ALTO", budget="5", cost="10")
        _campana(conn, run_id, "C_MEDIO", budget="5", cost="10")
        _anuncio(
            conn, run_id, "MLM_P", campaign_id=None, ad_status="idle", dias=1, cost="40", stock=20
        )
        _margen(conn, "MLM_P")
        _ledger_fresco(conn)
        _importa_ciclo()(conn, ahora=AHORA)
        motivos = conn.execute(
            "SELECT resultado FROM meli_ads_evaluacion ORDER BY id DESC LIMIT 1"
        ).fetchone()[0]["motivos"]
        assert motivos["iniciar_prueba:MLM_P"] == "sin_presupuesto_libre"
        assert "iniciar_prueba:MLM_P" not in {
            f"{tipo}:{item}" for tipo, item, _valores in _abiertas(conn)
        }

    with db_desde_template("orbit_mc_sinref", base=_test_dsn(), autocommit=True) as (conn, _):
        run_id = _escenario_mapa(conn)
        _anuncio(
            conn, run_id, "MLM_P", campaign_id=None, ad_status="idle", dias=30, prints=0, stock=20
        )
        _margen(conn, "MLM_P")
        _ledger_fresco(conn)
        _importa_ciclo()(conn, ahora=AHORA)
        motivos = conn.execute(
            "SELECT resultado FROM meli_ads_evaluacion ORDER BY id DESC LIMIT 1"
        ).fetchone()[0]["motivos"]
        assert motivos["iniciar_prueba:MLM_P"] == "gasto_referencia_no_disponible"


@_skip_db
def test_ciclo_no_abre_otra_prueba_si_el_presupuesto_ya_paga_una_abierta():
    with db_desde_template("orbit_mc_cupo", base=_test_dsn(), autocommit=True) as (conn, _):
        _config(conn, "shadow", MAPA_CRUDO)
        run_id = _ingesta(conn)
        _campana(conn, run_id, "C_ALTO", budget="30", cost="10")
        _campana(conn, run_id, "C_MEDIO", budget="30", cost="10")
        _anuncio(
            conn, run_id, "MLM_P", campaign_id=None, ad_status="idle", dias=1, cost="40", stock=20
        )
        _anuncio(conn, run_id, "OTRO", campaign_id=None, ad_status="paused", dias=0, stock=20)
        _margen(conn, "MLM_P")
        _margen(conn, "OTRO")
        _ledger_fresco(conn)
        evaluacion = _evaluacion(conn)
        _propuesta(
            conn,
            evaluacion,
            tipo="iniciar_prueba",
            entidad_id="OTRO",
            valores={"ad_status": "active", "campaign_id": "C_ALTO"},
        )
        _importa_ciclo()(conn, ahora=AHORA)
        motivos = conn.execute(
            "SELECT resultado FROM meli_ads_evaluacion ORDER BY id DESC LIMIT 1"
        ).fetchone()[0]["motivos"]
        assert motivos["iniciar_prueba:MLM_P"] == "sin_presupuesto_libre"
        assert "iniciar_prueba:MLM_P" not in {
            f"{tipo}:{item}" for tipo, item, _valores in _abiertas(conn)
        }


@_skip_db
def test_ciclo_iniciar_prueba_respeta_el_anti_ping_pong_de_la_fuga():
    with db_desde_template("orbit_mc_ping_prueba", base=_test_dsn(), autocommit=True) as (conn, _):
        run_id = _escenario_mapa(conn)
        _anuncio(
            conn, run_id, "MLM1", campaign_id=None, ad_status="paused", dias=1, cost="40", stock=20
        )
        _margen(conn, "MLM1")
        _ledger_fresco(conn)
        evaluacion = _evaluacion(conn)
        _propuesta(
            conn,
            evaluacion,
            tipo="pausar_fuga_30d",
            entidad_id="MLM1",
            estado="aplicada_observada",
            cerrada_el=AHORA - dt.timedelta(days=5),
            cierre_motivo="anuncio_retirado",
        )
        _importa_ciclo()(conn, ahora=AHORA)
        motivos = conn.execute(
            "SELECT resultado FROM meli_ads_evaluacion ORDER BY id DESC LIMIT 1"
        ).fetchone()[0]["motivos"]
        assert motivos["iniciar_prueba:MLM1"] == "anti_ping_pong"
        assert "iniciar_prueba:MLM1" not in {
            f"{tipo}:{item}" for tipo, item, _valores in _abiertas(conn)
        }


@_skip_db
def test_ciclo_termina_prueba_con_260_clics_y_la_pausa_cierra_aplicada():
    with db_desde_template("orbit_mc_termina", base=_test_dsn(), autocommit=True) as (conn, _):
        run_id = _escenario_mapa(conn)
        inicio = AYER - dt.timedelta(days=14)
        _anuncio(conn, run_id, "MLM1", dias=0, ad_status="active")
        _margen(conn, "MLM1")
        _ledger_fresco(conn)
        evaluacion = _evaluacion(conn)
        _propuesta(
            conn,
            evaluacion,
            tipo="iniciar_prueba",
            estado="aplicada_observada",
            cerrada_el=dt.datetime.combine(inicio, dt.time(18), tzinfo=dt.UTC),
            cierre_motivo="prueba_iniciada",
        )
        for indice in range(10):
            _dia(conn, run_id, "MLM1", inicio + dt.timedelta(days=indice), clicks=26, cost="29.5")
        _importa_ciclo()(conn, ahora=AHORA)
        assert ("terminar_prueba", "MLM1") in {(tipo, item) for tipo, item, _ in _abiertas(conn)}

        # La persona pausa: una foto NUEVA (append-only) y el ciclo cierra aplicada.
        run_pausa = _ingesta(conn)
        _campana(conn, run_pausa, "C_ALTO", dias=0)
        _campana(conn, run_pausa, "C_MEDIO", dias=0)
        _anuncio(conn, run_pausa, "MLM1", dias=0, ad_status="paused", stock=20)
        _importa_ciclo()(conn, ahora=AHORA)
        fila = conn.execute(
            "SELECT estado, cierre_motivo FROM meli_ads_propuesta WHERE tipo = 'terminar_prueba'"
        ).fetchone()
        assert fila == ("aplicada_observada", "anuncio_pausado")


@_skip_db
def test_ciclo_terminar_prueba_descartada_no_se_reabre_y_la_fuga_sigue():
    with db_desde_template("orbit_mc_descarte", base=_test_dsn(), autocommit=True) as (conn, _):
        run_id = _escenario_mapa(conn)
        inicio = AYER - dt.timedelta(days=14)
        _anuncio(conn, run_id, "MLM1", campaign_id="C_ALTO", dias=0, ad_status="active")
        _anuncio(conn, run_id, "MLM2", campaign_id="C_ALTO", dias=30, cost="10", clicks=5)
        _margen(conn, "MLM1")
        _margen(conn, "MLM2")
        _ledger_fresco(conn)
        evaluacion = _evaluacion(conn)
        _propuesta(
            conn,
            evaluacion,
            tipo="iniciar_prueba",
            entidad_id="MLM1",
            estado="aplicada_observada",
            cerrada_el=dt.datetime.combine(inicio, dt.time(18), tzinfo=dt.UTC),
            cierre_motivo="prueba_iniciada",
        )
        _propuesta(
            conn,
            evaluacion,
            tipo="terminar_prueba",
            entidad_id="MLM1",
            estado="descartada",
            cerrada_el=AHORA - dt.timedelta(days=1),
            cierre_motivo="descartada",
            descartada_por="dueno",
            descartada_hasta=FIN + dt.timedelta(days=30),
        )
        for indice in range(10):
            _dia(conn, run_id, "MLM1", inicio + dt.timedelta(days=indice), clicks=26)
        _importa_ciclo()(conn, ahora=AHORA)
        motivos = conn.execute(
            "SELECT resultado FROM meli_ads_evaluacion ORDER BY id DESC LIMIT 1"
        ).fetchone()[0]["motivos"]
        abiertas = {(tipo, item) for tipo, item, _valores in _abiertas(conn)}
        assert motivos["terminar_prueba:MLM1"] == "cooldown"
        assert ("terminar_prueba", "MLM1") not in abiertas
        assert ("pausar_fuga_30d", "MLM2") in abiertas


@_skip_db
def test_ciclo_prueba_no_termina_con_venta_indirecta_ni_con_api():
    with db_desde_template("orbit_mc_venta", base=_test_dsn(), autocommit=True) as (conn, _):
        run_id = _escenario_mapa(conn)
        inicio = AYER - dt.timedelta(days=59)
        _anuncio(conn, run_id, "MLM1", dias=0, ad_status="active", api_ventas="0")
        _margen(conn, "MLM1")
        _ledger_fresco(conn)
        evaluacion = _evaluacion(conn)
        _propuesta(
            conn,
            evaluacion,
            tipo="iniciar_prueba",
            estado="aplicada_observada",
            cerrada_el=dt.datetime.combine(inicio, dt.time(18), tzinfo=dt.UTC),
            cierre_motivo="prueba_iniciada",
        )
        # Venta indirecta hace 45 dias (dentro de la prueba) y 260 clics despues.
        _dia(conn, run_id, "MLM1", FIN - dt.timedelta(days=45), total="1900")
        for indice in range(10):
            _dia(conn, run_id, "MLM1", FIN - dt.timedelta(days=indice), clicks=26)
        _importa_ciclo()(conn, ahora=AHORA)
        assert "terminar_prueba" not in {tipo for tipo, _item, _valores in _abiertas(conn)}

    with db_desde_template("orbit_mc_venta_api", base=_test_dsn(), autocommit=True) as (conn, _):
        run_id = _escenario_mapa(conn)
        inicio = AYER - dt.timedelta(days=14)
        _anuncio(conn, run_id, "MLM1", dias=0, ad_status="active", api_ventas="500")
        _margen(conn, "MLM1")
        _ledger_fresco(conn)
        evaluacion = _evaluacion(conn)
        _propuesta(
            conn,
            evaluacion,
            tipo="iniciar_prueba",
            estado="aplicada_observada",
            cerrada_el=dt.datetime.combine(inicio, dt.time(18), tzinfo=dt.UTC),
            cierre_motivo="prueba_iniciada",
        )
        for indice in range(10):
            _dia(conn, run_id, "MLM1", inicio + dt.timedelta(days=indice), clicks=26)
        _importa_ciclo()(conn, ahora=AHORA)
        assert "terminar_prueba" not in {tipo for tipo, _item, _valores in _abiertas(conn)}


@_skip_db
def test_ciclo_la_fuga_no_aplica_en_prueba_pero_si_a_un_anuncio_normal():
    with db_desde_template("orbit_mc_fuga", base=_test_dsn(), autocommit=True) as (conn, _):
        run_id = _escenario_mapa(conn)
        inicio = AYER - dt.timedelta(days=14)
        _anuncio(conn, run_id, "MLM1", dias=30, cost="10", clicks=5, api_ventas="0")
        _anuncio(conn, run_id, "MLM2", dias=30, cost="10", clicks=5, api_ventas="0")
        _margen(conn, "MLM1")
        _margen(conn, "MLM2")
        _ledger_fresco(conn)
        evaluacion = _evaluacion(conn)
        _propuesta(
            conn,
            evaluacion,
            tipo="iniciar_prueba",
            estado="aplicada_observada",
            cerrada_el=dt.datetime.combine(inicio, dt.time(18), tzinfo=dt.UTC),
            cierre_motivo="prueba_iniciada",
        )
        _importa_ciclo()(conn, ahora=AHORA)
        abiertas = {(tipo, item) for tipo, item, _ in _abiertas(conn)}
        motivos = conn.execute(
            "SELECT resultado FROM meli_ads_evaluacion ORDER BY id DESC LIMIT 1"
        ).fetchone()[0]["motivos"]
        assert ("pausar_fuga_30d", "MLM1") not in abiertas
        assert motivos["pausar_fuga_30d:MLM1"] == "en_prueba"
        assert ("pausar_fuga_30d", "MLM2") in abiertas


@_skip_db
def test_ciclo_inclusion_activada_en_otra_campana_cierra_y_abre_mover():
    with db_desde_template("orbit_mc_otra", base=_test_dsn(), autocommit=True) as (conn, _):
        run_id = _escenario_mapa(conn)
        _anuncio(conn, run_id, "MLM1", campaign_id="C_MEDIO", dias=0, ad_status="active")
        _margen(conn, "MLM1")
        _ledger_fresco(conn)
        evaluacion = _evaluacion(conn)
        propuesta_id = _propuesta(
            conn,
            evaluacion,
            tipo="incluir_publicacion",
            valores={"ad_status": "active", "campaign_id": "C_ALTO"},
        )
        _importa_ciclo()(conn, ahora=AHORA)
        cierres = _cierres(conn)
        assert cierres[propuesta_id] == ("obsoleta", "activada_en_otra_campana")
        assert ("mover_campana", "MLM1") in {(tipo, item) for tipo, item, _ in _abiertas(conn)}


@_skip_db
def test_ciclo_iniciar_prueba_activada_en_otra_campana_aplica_y_mueve():
    with db_desde_template("orbit_mc_prueba_otra", base=_test_dsn(), autocommit=True) as (conn, _):
        run_id = _escenario_mapa(conn)
        _anuncio(conn, run_id, "MLM1", campaign_id="C_MEDIO", dias=0, ad_status="active")
        _margen(conn, "MLM1")
        _ledger_fresco(conn)
        evaluacion = _evaluacion(conn)
        propuesta_id = _propuesta(
            conn,
            evaluacion,
            tipo="iniciar_prueba",
            valores={"ad_status": "active", "campaign_id": "C_ALTO"},
        )
        _importa_ciclo()(conn, ahora=AHORA)
        assert _cierres(conn)[propuesta_id] == ("aplicada_observada", "prueba_iniciada")
        assert ("mover_campana", "MLM1") in {(tipo, item) for tipo, item, _ in _abiertas(conn)}


@_skip_db
def test_ciclo_margen_viejo_no_cierra_y_hold_que_vuelve_se_mueve():
    with db_desde_template("orbit_mc_margen", base=_test_dsn(), autocommit=True) as (conn, _):
        run_id = _escenario_mapa(conn)
        _anuncio(conn, run_id, "MLM1", campaign_id="C_MEDIO", dias=0, ad_status="active")
        _margen(conn, "MLM1", observed_at=AHORA - dt.timedelta(days=3))
        _ledger_fresco(conn)
        evaluacion = _evaluacion(conn)
        mover = _propuesta(
            conn,
            evaluacion,
            tipo="mover_campana",
            valores={"campaign_id": "C_ALTO", "grupo": "alto"},
        )
        _importa_ciclo()(conn, ahora=AHORA)
        assert _cierres(conn)[mover][0] == "abierta"
        assert [tipo for tipo, _item, _valores in _abiertas(conn)].count("mover_campana") == 1

    with db_desde_template("orbit_mc_hold", base=_test_dsn(), autocommit=True) as (conn, _):
        run_id = _escenario_mapa(conn)
        _anuncio(conn, run_id, "MLM1", campaign_id="C_MEDIO", dias=0, ad_status="active", stock=20)
        _margen(conn, "MLM1")
        _ledger_fresco(conn)
        _importa_ciclo()(conn, ahora=AHORA)
        abiertas = {
            (tipo, item, valores.get("campaign_id")) for tipo, item, valores in _abiertas(conn)
        }
        assert ("mover_campana", "MLM1", "C_ALTO") in abiertas


@_skip_db
def test_ciclo_ledger_viejo_y_clics_ilegibles_no_abren_ni_cierran():
    with db_desde_template("orbit_mc_ledger_viejo", base=_test_dsn(), autocommit=True) as (conn, _):
        run_id = _escenario_mapa(conn)
        inicio = AYER - dt.timedelta(days=14)
        _anuncio(conn, run_id, "MLM1", campaign_id="C_MEDIO", dias=0, ad_status="paused", stock=20)
        _margen(conn, "MLM1")
        _ledger_fresco(conn, observed_at=AHORA - dt.timedelta(days=5))
        evaluacion = _evaluacion(conn)
        incluir = _propuesta(
            conn,
            evaluacion,
            tipo="incluir_publicacion",
            entidad_id="MLM1",
            valores={"campaign_id": "C_ALTO"},
        )
        _propuesta(
            conn,
            evaluacion,
            tipo="iniciar_prueba",
            estado="aplicada_observada",
            cerrada_el=dt.datetime.combine(inicio, dt.time(18), tzinfo=dt.UTC),
            cierre_motivo="prueba_iniciada",
        )
        _importa_ciclo()(conn, ahora=AHORA)
        cierres = _cierres(conn)
        assert cierres[incluir][0] == "abierta"

    with db_desde_template("orbit_mc_clics_ilegibles", base=_test_dsn(), autocommit=True) as (
        conn,
        _,
    ):
        run_id = _escenario_mapa(conn)
        inicio = AYER - dt.timedelta(days=14)
        _anuncio(conn, run_id, "MLM1", campaign_id="C_MEDIO", dias=0, ad_status="active")
        _margen(conn, "MLM1")
        _ledger_fresco(conn)
        evaluacion = _evaluacion(conn)
        _propuesta(
            conn,
            evaluacion,
            tipo="iniciar_prueba",
            estado="aplicada_observada",
            cerrada_el=dt.datetime.combine(inicio, dt.time(18), tzinfo=dt.UTC),
            cierre_motivo="prueba_iniciada",
        )
        terminar = _propuesta(conn, evaluacion, tipo="terminar_prueba")
        _dia(conn, run_id, "MLM1", inicio + dt.timedelta(days=1), clicks=None)
        _importa_ciclo()(conn, ahora=AHORA)
        assert _cierres(conn)[terminar][0] == "abierta"


@_skip_db
def test_cambia_modo_shadow_a_live_cierra_un_mover_abierto():
    from app.meli_ads.modo import cambia_modo_meli_ads

    with db_desde_template("orbit_mc_modo", base=_test_dsn(), autocommit=True) as (conn, _):
        _config(conn, "shadow")
        evaluacion = _evaluacion(conn)
        mover = _propuesta(
            conn, evaluacion, tipo="mover_campana", valores={"campaign_id": "C_ALTO"}
        )
        cambia_modo_meli_ads(conn, modo="live", actor="prueba", ahora=AHORA)
        assert _cierres(conn)[mover] == ("obsoleta", "cambio_modo")


@_skip_db
def test_ingesta_429_401_y_respuesta_vacia_son_el_mismo_camino_real():
    from test_meli_ads_ingesta import ApiFalsa, ClienteConFallos, _error, _metricas

    from app.meli_ads.ingesta import FuenteMeliAdsError, ingestar_meli_ads

    with db_desde_template("orbit_mc_ing429", base=_test_dsn(), autocommit=True) as (conn, _):
        api = ApiFalsa().campana("C1").anuncio("MLM1")
        api.dia("C1", AYER, _metricas(cost="10", total="100"))
        api.dia("MLM1", AYER, _metricas(cost="10", total="100"))
        cliente = ClienteConFallos(api, [_error("429", estado=429, retry_after=0)])
        resultado = ingestar_meli_ads(
            conn, cliente, ahora=AHORA, dias=1, dormir=cliente.dormido.append
        )
        assert resultado["ok"] is True
        assert cliente.dormido

    with db_desde_template("orbit_mc_ing401", base=_test_dsn(), autocommit=True) as (conn, _):
        api = ApiFalsa().campana("C1").anuncio("MLM1")
        api.dia("C1", AYER, _metricas(cost="10", total="100"))
        api.dia("MLM1", AYER, _metricas(cost="10", total="100"))
        cliente = ClienteConFallos(api, [_error("401", estado=401)])
        with pytest.raises(Exception, match="401|pase"):
            ingestar_meli_ads(conn, cliente, ahora=AHORA, dias=1, dormir=cliente.dormido.append)
        assert conn.execute("SELECT count(*) FROM meli_ads_anuncio_obs").fetchone()[0] == 0

    with (
        db_desde_template("orbit_mc_ingvacia", base=_test_dsn(), autocommit=True) as (conn, _),
        pytest.raises(FuenteMeliAdsError, match="vacia"),
    ):
        ingestar_meli_ads(conn, ApiFalsa(), ahora=AHORA, dias=1, dormir=lambda _s: None)


def _anuncio_con_fuga(item_id: str = "MLM1", **extra) -> Anuncio:
    base = _anuncio_puro(item_id, campaign_id="C_ALTO", dias=_dias(cost="0"))
    datos = {
        **base.__dict__,
        "dias": _dias(cost="10", ventas="0", clicks=5),
        "dias_60": _dias(cost="10", ventas="0", clicks=5),
        "cost_30d_api": Decimal("300"),
        "total_amount_30d_api": Decimal("0"),
    }
    datos.update(extra)
    return Anuncio(**datos)


def _historial_inicio(item_id: str = "MLM1", *, dias: int = 15) -> campanas.PruebaHistorial:
    return campanas.PruebaHistorial(
        tipo="iniciar_prueba",
        entidad_id=item_id,
        estado="aplicada_observada",
        dia=FIN - dt.timedelta(days=dias),
    )


# --- Detalle 2: terminar_prueba cuenta para la espera de 90 dias --------------


def test_terminar_prueba_aplicada_cuenta_para_la_espera_de_90_dias():
    anuncio = _anuncio_puro(
        "MLM1", campaign_id=None, ad_status="paused", stock=20, dias=_dias(cost="0")
    )

    def entrada(estado: str) -> Entrada:
        return _entrada_pura(
            anuncios=(anuncio,),
            margenes={"MLM1": Decimal("45")},
            ordenes_90d={"MLM1": 1},
            cierres_recientes=(
                CierreReciente(
                    tipo="terminar_prueba",
                    nivel="item",
                    entidad_id="MLM1",
                    estado=estado,
                    cerrada_el=FIN - dt.timedelta(days=20),
                ),
            ),
        )

    aplicada = evaluar_meli_ads(entrada("aplicada_observada"))
    assert "incluir_publicacion:MLM1" not in {
        f"{p.tipo}:{p.entidad_id}" for p in aplicada.propuestas
    }
    assert aplicada.motivos["incluir_publicacion:MLM1"] == "anti_ping_pong"

    descartada = evaluar_meli_ads(entrada("descartada"))
    assert "incluir_publicacion:MLM1" in {f"{p.tipo}:{p.entidad_id}" for p in descartada.propuestas}


# --- Detalle 3: una inclusion vieja con el anuncio ya activo queda aplicada ---


def test_inclusion_vieja_sin_campana_con_anuncio_activo_cierra_aplicada():
    from app.meli_ads.politica import detectar_cierres

    abierta = PropuestaAbierta(
        id=1,
        tipo="incluir_publicacion",
        nivel="item",
        entidad_id="MLM1",
        modo="shadow",
        abierta_el=AHORA,
        valores_sugeridos={"ad_status": "active"},
    )
    entrada = _entrada_pura(
        anuncios=(_anuncio_puro("MLM1", campaign_id="C_ALTO"),),
        margenes={"MLM1": Decimal("45")},
        abiertas=(abierta,),
    )
    assert [(c.estado, c.cierre_motivo) for c in detectar_cierres(entrada)] == [
        ("aplicada_observada", "anuncio_activado")
    ]


# --- Detalle 4: el cupo de pruebas mide bien el presupuesto libre --------------


def test_presupuesto_sin_gastar_promedia_entre_los_dias_observados():
    dias = tuple(
        MetricaDia(fecha=FIN - dt.timedelta(days=5 - indice), cost=Decimal("10"))
        for indice in range(6)
    )
    entrada = _entrada_pura(
        campanas=(_campana_pura("C_ALTO", budget="30", dias=dias),),
    )
    # 30 - (60 / 6) = 20; dividir entre 7 daria 21.4286.
    assert pruebas.presupuesto_sin_gastar(entrada) == Decimal("20")


def test_campana_sin_dias_aporta_cero_al_presupuesto_libre():
    dias = tuple(
        MetricaDia(fecha=FIN - dt.timedelta(days=6 - indice), cost=Decimal("10"))
        for indice in range(7)
    )
    entrada = _entrada_pura(
        campanas=(
            _campana_pura("C_ALTO", budget="30", dias=dias),
            _campana_pura("C_MEDIO", budget="50", dias=()),
        ),
    )
    assert pruebas.presupuesto_sin_gastar(entrada) == Decimal("20")


def test_prueba_que_empezo_hace_menos_de_7_dias_descuenta_cupo():
    dias_camp = tuple(
        MetricaDia(fecha=FIN - dt.timedelta(days=6 - indice), cost=Decimal("0"))
        for indice in range(7)
    )
    referencia = _anuncio_puro(
        "REF",
        campaign_id="C_ALTO",
        dias=_dias(cost="10", prints=100),
        dias_60=_dias(cost="10", prints=100),
    )

    def entrada(inicio: dt.date) -> Entrada:
        return _entrada_pura(
            campanas=(
                _campana_pura("C_ALTO", budget="30", dias=dias_camp),
                _campana_pura("C_MEDIO", budget="30", dias=dias_camp),
            ),
            anuncios=(referencia,),
            historial_pruebas=(
                campanas.PruebaHistorial(
                    tipo="iniciar_prueba",
                    entidad_id="MLM_P",
                    estado="aplicada_observada",
                    dia=inicio,
                ),
            ),
        )

    gasto = pruebas.gasto_referencia(entrada(FIN))
    assert pruebas.cupo_pruebas(entrada(FIN - dt.timedelta(days=3)), 0, gasto) == (2, None)
    assert pruebas.cupo_pruebas(entrada(FIN - dt.timedelta(days=8)), 0, gasto) == (3, None)


# --- Detalle 5: la senal de estructura del diseno (seccion 6.5) ---------------


def test_senal_de_estructura_solo_con_mas_de_30_anuncios_activos_en_alto():
    from app.meli_ads.politica import evaluacion_como_json

    def entrada(n: int) -> Entrada:
        anuncios = tuple(
            _anuncio_puro(f"MLM{indice}", campaign_id="C_ALTO", dias=_dias(cost="0"))
            for indice in range(n)
        )
        return _entrada_pura(
            anuncios=anuncios,
            margenes={f"MLM{indice}": Decimal("45") for indice in range(n)},
        )

    con_31 = evaluar_meli_ads(entrada(31))
    assert con_31.motivos["senal_estructura:C_ALTO"] == "grupo_alto_mas_de_30"
    assert evaluacion_como_json(con_31)["motivos"]["senal_estructura:C_ALTO"] == (
        "grupo_alto_mas_de_30"
    )

    con_30 = evaluar_meli_ads(entrada(30))
    assert "senal_estructura:C_ALTO" not in con_30.motivos


# --- Detalle 6: una sola regla para "publicacion protegida por estar en prueba"


def _entrada_mapa_ilegible_con_prueba() -> Entrada:
    return _entrada_pura(
        mapa=None,
        mapa_disponible=False,
        anuncios=(_anuncio_con_fuga(),),
        margenes={"MLM1": Decimal("45")},
        historial_pruebas=(_historial_inicio(),),
    )


def test_mapa_ilegible_la_fuga_no_cae_sobre_una_publicacion_en_prueba():
    entrada = _entrada_mapa_ilegible_con_prueba()
    evaluacion = evaluar_meli_ads(entrada)
    assert "pausar_fuga_30d:MLM1" not in {f"{p.tipo}:{p.entidad_id}" for p in evaluacion.propuestas}
    assert evaluacion.motivos["pausar_fuga_30d:MLM1"] == "en_prueba"


def test_mapa_ilegible_no_hace_rebotar_la_fuga_abierta_de_una_prueba():
    base = _entrada_mapa_ilegible_con_prueba()
    abierta = PropuestaAbierta(
        id=7,
        tipo="pausar_fuga_30d",
        nivel="item",
        entidad_id="MLM1",
        modo="shadow",
        abierta_el=AHORA,
    )
    entrada = Entrada(**{**base.__dict__, "abiertas": (abierta,)})
    for _ciclo in range(2):
        evaluacion = evaluar_meli_ads(entrada)
        assert "pausar_fuga_30d:MLM1" not in {
            f"{p.tipo}:{p.entidad_id}" for p in evaluacion.propuestas
        }
        assert [c for c in evaluacion.cierres if c.tipo == "pausar_fuga_30d"] == []


def test_mapa_no_configurado_la_fuga_aplica_normal():
    entrada = _entrada_pura(
        mapa=None,
        anuncios=(_anuncio_con_fuga(campaign_id="C_MEDIO"),),
        margenes={"MLM1": Decimal("45")},
    )
    evaluacion = evaluar_meli_ads(entrada)
    assert "pausar_fuga_30d:MLM1" in {f"{p.tipo}:{p.entidad_id}" for p in evaluacion.propuestas}


# --- Detalle 1: el historial de pruebas filtra por modo -----------------------


@_skip_db
def test_ciclo_solo_cuenta_pruebas_del_modo_vigente():
    with db_desde_template("orbit_mc_modo_prueba", base=_test_dsn(), autocommit=True) as (conn, _):
        _config(conn, "live", MAPA_CRUDO)
        run_id = _ingesta(conn)
        _campana(conn, run_id, "C_ALTO")
        _campana(conn, run_id, "C_MEDIO")
        _anuncio(
            conn, run_id, "MLM1", campaign_id=None, ad_status="paused", dias=1, cost="40", stock=20
        )
        _margen(conn, "MLM1")
        _ledger_fresco(conn)
        evaluacion = _evaluacion(conn, modo="shadow")
        _propuesta(
            conn,
            evaluacion,
            tipo="iniciar_prueba",
            entidad_id="MLM1",
            modo="shadow",
            estado="aplicada_observada",
            cerrada_el=AHORA - dt.timedelta(days=20),
            cierre_motivo="prueba_iniciada",
            valores={"ad_status": "active", "campaign_id": "C_ALTO", "grupo": "alto"},
        )
        _importa_ciclo()(conn, ahora=AHORA)
        abiertas = {(tipo, item): valores for tipo, item, valores in _abiertas(conn)}
        assert ("iniciar_prueba", "MLM1") in abiertas
        assert abiertas[("iniciar_prueba", "MLM1")]["grupo"] == "alto"


# --- Detalle 7: si falla la lectura del historial, el resto del ciclo sigue ---


@_skip_db
def test_ciclo_sigue_si_la_lectura_del_historial_falla(monkeypatch):
    from app.meli_ads import ciclo

    with db_desde_template("orbit_mc_historial_roto", base=_test_dsn(), autocommit=True) as (
        conn,
        _,
    ):
        _config(conn, "shadow", MAPA_CRUDO)
        run_id = _ingesta(conn)
        # Campana que topa su presupuesto con ACoS bajo su margen.
        _campana(conn, run_id, "C_ALTO", budget="240", cost="240", total="2000")
        _campana(conn, run_id, "C_MEDIO")
        _anuncio(conn, run_id, "MLM_S", campaign_id="C_ALTO", dias=30, cost="0", ventas="2000")
        _anuncio(conn, run_id, "MLM_N", campaign_id="C_ALTO", dias=30, cost="0", clicks=0)
        _margen(conn, "MLM_S")
        _margen(conn, "MLM_N")
        _ledger_fresco(conn)
        evaluacion = _evaluacion(conn)
        prueba_abierta = _propuesta(
            conn,
            evaluacion,
            tipo="iniciar_prueba",
            entidad_id="MLM_N",
            valores={"ad_status": "active", "campaign_id": "C_ALTO", "grupo": "alto"},
        )
        # Error SQL REAL en Postgres: la tabla no existe. El `%s` hace que
        # psycopg lo mande al servidor (`nota P2` del plan).
        monkeypatch.setattr(
            ciclo,
            "_SQL_HISTORIAL_PRUEBAS",
            "SELECT 1 FROM tabla_que_no_existe WHERE modo = %s",
        )
        resultado = _importa_ciclo()(conn, ahora=AHORA)
        assert resultado["abstiene"] is None
        assert resultado["evaluacion_id"] is not None
        assert ("subir_presupuesto", "C_ALTO") in {
            (tipo, item) for tipo, item, _valores in _abiertas(conn)
        }
        assert _cierres(conn)[prueba_abierta][0] == "abierta"


# --- Detalle 8: cada propuesta guarda su grupo y se cierra si su destino cambia


def test_mover_abierto_cierra_por_destino_cuando_el_margen_cruza_el_corte():
    from app.meli_ads.politica import detectar_cierres

    abierta = PropuestaAbierta(
        id=1,
        tipo="mover_campana",
        nivel="item",
        entidad_id="MLM1",
        modo="shadow",
        abierta_el=AHORA,
        valores_sugeridos={"campaign_id": "C_ALTO", "grupo": "alto"},
    )
    campanas_estado = (
        _campana_pura("C_ALTO", dias=_dias(cost="0")),
        _campana_pura("C_MEDIO", dias=_dias(cost="0")),
        _campana_pura("C_OTRA", dias=_dias(cost="0")),
    )
    en_medio = _entrada_pura(
        campanas=campanas_estado,
        anuncios=(_anuncio_puro("MLM1", campaign_id="C_MEDIO"),),
        margenes={"MLM1": Decimal("35")},
        abiertas=(abierta,),
    )
    assert [(c.estado, c.cierre_motivo) for c in detectar_cierres(en_medio)] == [
        ("obsoleta", "condicion_ya_no_se_cumple")
    ]
    en_tercera = _entrada_pura(
        campanas=campanas_estado,
        anuncios=(_anuncio_puro("MLM1", campaign_id="C_OTRA"),),
        margenes={"MLM1": Decimal("35")},
        abiertas=(abierta,),
    )
    assert [(c.estado, c.cierre_motivo) for c in detectar_cierres(en_tercera)] == [
        ("obsoleta", "destino_cambio")
    ]


def test_inclusion_abierta_hacia_alto_se_cierra_y_reabre_hacia_medio():
    abierta = PropuestaAbierta(
        id=1,
        tipo="incluir_publicacion",
        nivel="item",
        entidad_id="MLM1",
        modo="shadow",
        abierta_el=AHORA,
        valores_sugeridos={"ad_status": "active", "campaign_id": "C_ALTO", "grupo": "alto"},
    )
    entrada = _entrada_pura(
        anuncios=(
            _anuncio_puro(
                "MLM1", campaign_id=None, ad_status="paused", stock=20, dias=_dias(cost="0")
            ),
        ),
        margenes={"MLM1": Decimal("30")},
        ordenes_90d={"MLM1": 1},
        abiertas=(abierta,),
    )
    evaluacion = evaluar_meli_ads(entrada)
    assert [(c.estado, c.cierre_motivo) for c in evaluacion.cierres] == [
        ("obsoleta", "destino_cambio")
    ]
    propuestas = {f"{p.tipo}:{p.entidad_id}": p for p in evaluacion.propuestas}
    reabierta = propuestas["incluir_publicacion:MLM1"]
    assert reabierta.valores_sugeridos["campaign_id"] == "C_MEDIO"
    assert reabierta.valores_sugeridos["grupo"] == "medio"


def test_abierta_sin_grupo_con_destino_vigente_se_conserva():
    abierta = PropuestaAbierta(
        id=1,
        tipo="incluir_publicacion",
        nivel="item",
        entidad_id="MLM1",
        modo="shadow",
        abierta_el=AHORA,
        valores_sugeridos={"ad_status": "active", "campaign_id": "C_ALTO"},
    )
    entrada = _entrada_pura(
        anuncios=(
            _anuncio_puro(
                "MLM1", campaign_id=None, ad_status="paused", stock=20, dias=_dias(cost="0")
            ),
        ),
        margenes={"MLM1": Decimal("45")},
        ordenes_90d={"MLM1": 1},
        abiertas=(abierta,),
    )
    assert evaluar_meli_ads(entrada).cierres == ()


# --- Detalle 10: el texto de "mover y activar" --------------------------------


def test_inclusion_guarda_campana_actual_solo_con_campana_real():
    entrada = _entrada_pura(
        anuncios=(
            _anuncio_puro(
                "MLM1", campaign_id="C_MEDIO", ad_status="paused", stock=20, dias=_dias(cost="0")
            ),
        ),
        margenes={"MLM1": Decimal("45")},
        ordenes_90d={"MLM1": 1},
    )
    propuesta = _propuestas(entrada)["incluir_publicacion:MLM1"]
    assert propuesta.contexto["campana_actual"] == "C_MEDIO"
    assert "Muévela a la campaña C_ALTO" in propuesta.accion_humana

    # El anuncio idle real trae `campaign_id = '301621274'`, que no es campana.
    fantasma = _entrada_pura(
        anuncios=(
            _anuncio_puro(
                "MLM2",
                campaign_id="301621274",
                ad_status="idle",
                stock=20,
                dias=_dias(cost="0"),
            ),
        ),
        margenes={"MLM2": Decimal("45")},
        ordenes_90d={"MLM2": 1},
    )
    sin_campana = _propuestas(fantasma)["incluir_publicacion:MLM2"]
    # La apertura pinta la tarjeta del refresco, que trae la clave en null.
    assert sin_campana.contexto["campana_actual"] is None
    assert "301621274" not in sin_campana.accion_humana
    assert not any(caracter.isdigit() for caracter in sin_campana.accion_humana)


# --- Detalle 11: paso exacto del despliegue, de punta a punta ------------------


@_skip_db
def test_paso_exacto_del_despliegue_y_segundo_ciclo_sin_cambios():
    with db_desde_template("orbit_mc_despliegue", base=_test_dsn(), autocommit=True) as (conn, _):
        _config(conn, "shadow", MAPA_CRUDO)
        run_id = _ingesta(conn)
        _campana(conn, run_id, "C_ALTO")
        _campana(conn, run_id, "C_MEDIO", status="paused")
        _anuncio(conn, run_id, "MLM_ACT", campaign_id="C_ALTO", dias=0, ad_status="active")
        for indice, (item, margen) in enumerate(
            (
                ("MLM_A1", "45"),
                ("MLM_A2", "45"),
                ("MLM_A3", "45"),
                ("MLM_M1", "30"),
            )
        ):
            _anuncio(conn, run_id, item, campaign_id=None, ad_status="paused", dias=0, stock=20)
            _margen(conn, item, margen)
            _venta_atribuida(conn, item, amount=str(500 + indice))
        _margen(conn, "MLM_ACT")
        _ledger_fresco(conn)
        evaluacion = _evaluacion(conn)
        ids = {
            item: _propuesta(
                conn,
                evaluacion,
                tipo="incluir_publicacion",
                entidad_id=item,
                valores={"ad_status": "active"},
            )
            for item in ("MLM_ACT", "MLM_A1", "MLM_A2", "MLM_A3", "MLM_M1")
        }

        primero = _importa_ciclo()(conn, ahora=AHORA)
        assert primero["cierres"] == 5
        assert primero["propuestas"] == 3
        cierres = _cierres(conn)
        assert cierres[ids["MLM_ACT"]] == ("aplicada_observada", "anuncio_activado")
        for item in ("MLM_A1", "MLM_A2", "MLM_A3", "MLM_M1"):
            assert cierres[ids[item]] == ("obsoleta", "destino_cambio")

        abiertas = {(tipo, item): valores for tipo, item, valores in _abiertas(conn)}
        for item in ("MLM_A1", "MLM_A2", "MLM_A3"):
            clave = ("incluir_publicacion", item)
            assert clave in abiertas
            assert abiertas[clave]["campaign_id"] == "C_ALTO"
            assert abiertas[clave]["grupo"] == "alto"
        assert ("incluir_publicacion", "MLM_M1") not in abiertas

        segundo = _importa_ciclo()(conn, ahora=AHORA)
        assert segundo["propuestas"] == 0
        assert segundo["cierres"] == 0


# --- Detalle 12: una campana con estado desconocido hace esperar ---------------


def test_campana_sin_estado_hace_esperar_y_conserva_mover():
    from app.meli_ads.politica import detectar_cierres

    entrada = _entrada_pura(
        campanas=(
            _campana_pura("C_ALTO", dias=_dias(cost="0")),
            _campana_pura("C_MEDIO", status=None, dias=_dias(cost="0")),
        ),
        anuncios=(_anuncio_puro("MLM1", campaign_id="C_MEDIO"),),
        margenes={"MLM1": Decimal("45")},
    )
    evaluacion = evaluar_meli_ads(entrada)
    assert "mover_campana:MLM1" not in {f"{p.tipo}:{p.entidad_id}" for p in evaluacion.propuestas}
    assert evaluacion.motivos["mover_campana:MLM1"] == "dato_faltante"

    abierta = PropuestaAbierta(
        id=1,
        tipo="mover_campana",
        nivel="item",
        entidad_id="MLM1",
        modo="shadow",
        abierta_el=AHORA,
        valores_sugeridos={"campaign_id": "C_ALTO", "grupo": "alto"},
    )
    con_abierta = Entrada(**{**entrada.__dict__, "abiertas": (abierta,)})
    assert detectar_cierres(con_abierta) == ()


def test_campana_destino_sin_estado_conserva_mover_iniciar_e_incluir():
    """P2 de revision: campana DESTINO con `status` nulo = dato faltante (regla 3)."""
    from app.meli_ads.politica import detectar_cierres

    campanas_estado = (
        _campana_pura("C_ALTO", status=None, dias=_dias(cost="0")),
        _campana_pura("C_MEDIO", dias=_dias(cost="0")),
    )

    def abierta(id_propuesta: int, tipo: str, entidad_id: str) -> PropuestaAbierta:
        return PropuestaAbierta(
            id=id_propuesta,
            tipo=tipo,
            nivel="item",
            entidad_id=entidad_id,
            modo="shadow",
            abierta_el=AHORA,
            valores_sugeridos={
                "ad_status": "active",
                "campaign_id": "C_ALTO",
                "grupo": "alto",
            },
        )

    activo = _entrada_pura(
        campanas=campanas_estado,
        anuncios=(_anuncio_puro("MLM1", campaign_id="C_MEDIO"),),
        margenes={"MLM1": Decimal("45")},
        abiertas=(abierta(1, "mover_campana", "MLM1"),),
    )
    assert detectar_cierres(activo) == ()
    assert "mover_campana:MLM1" not in _propuestas(activo)

    sin_ventas = _entrada_pura(
        campanas=campanas_estado,
        anuncios=(
            _anuncio_puro(
                "MLM2", campaign_id=None, ad_status="paused", stock=20, dias=_dias(cost="0")
            ),
        ),
        margenes={"MLM2": Decimal("45")},
        ordenes_90d={"MLM2": 0},
        abiertas=(abierta(2, "iniciar_prueba", "MLM2"),),
    )
    assert detectar_cierres(sin_ventas) == ()
    assert "iniciar_prueba:MLM2" not in _propuestas(sin_ventas)

    con_venta = _entrada_pura(
        campanas=campanas_estado,
        anuncios=(
            _anuncio_puro(
                "MLM3", campaign_id=None, ad_status="paused", stock=20, dias=_dias(cost="0")
            ),
        ),
        margenes={"MLM3": Decimal("45")},
        ordenes_90d={"MLM3": 1},
        abiertas=(abierta(3, "incluir_publicacion", "MLM3"),),
    )
    assert detectar_cierres(con_venta) == ()


def _importa_ciclo():
    from app.meli_ads.ciclo import ejecutar_ciclo_meli_ads

    return ejecutar_ciclo_meli_ads


# --- MELI FIXES 03 2.1: abrir y refrescar pintan la misma tarjeta --------------


def _entradas_que_abren_cada_regla() -> list[Entrada]:
    con_venta = _dias(cost="240", ventas="1200", clicks=10)
    fuga = _anuncio_puro(dias=_dias(cost="10", clicks=5), api="0")
    acos_anuncio = replace(
        _anuncio_puro(dias=_dias(cost="20", ventas="100", clicks=10), api="3000"),
        cost_30d_api=Decimal("600"),
    )
    idle = _anuncio_puro("MLM2", campaign_id=None, ad_status="idle", stock=20)
    gasta = _anuncio_puro(dias_60=_dias(cost="10"))
    return [
        _entrada_pura(
            campanas=(replace(_campana_pura("C_ALTO", dias=con_venta), acos_target=None),),
            anuncios=(_anuncio_puro(campaign_id="C_ALTO", dias=con_venta),),
            margenes={"MLM1": Decimal("30")},
        ),
        _entrada_pura(anuncios=(fuga,), margenes={"MLM1": Decimal("30")}),
        _entrada_pura(anuncios=(acos_anuncio,), margenes={"MLM1": Decimal("5")}),
        _entrada_pura(
            campanas=(_campana_pura("C_MEDIO", dias=_dias(cost="100", ventas="500")),),
            anuncios=(_anuncio_puro(dias=_dias(cost="0", ventas="500")),),
            margenes={"MLM1": Decimal("10")},
        ),
        _entrada_pura(
            anuncios=(_anuncio_puro(campaign_id=None, ad_status="paused"),),
            margenes={"MLM1": Decimal("45")},
            ordenes_90d={"MLM1": 3},
        ),
        _entrada_pura(
            mapa=None,
            anuncios=(_anuncio_puro(campaign_id=None, ad_status="paused"),),
            margenes={"MLM1": Decimal("45")},
            ordenes_90d={"MLM1": 3},
        ),
        _entrada_pura(anuncios=(_anuncio_puro(),), margenes={"MLM1": Decimal("45")}),
        _entrada_pura(anuncios=(gasta, idle), margenes={"MLM2": Decimal("45")}),
        _prueba(260),
    ]


def test_la_apertura_y_el_refresco_pintan_la_misma_tarjeta_en_las_ocho_reglas():
    vistas = set()
    for entrada in _entradas_que_abren_cada_regla():
        for propuesta in evaluar_meli_ads(entrada).propuestas:
            abierta = PropuestaAbierta(
                id=1,
                tipo=propuesta.tipo,
                nivel=propuesta.nivel,
                entidad_id=propuesta.entidad_id,
                modo=entrada.modo,
                abierta_el=AHORA,
                snapshot_antes=propuesta.snapshot_antes,
                valores_sugeridos=propuesta.valores_sugeridos,
            )
            (refresco,) = evaluar_meli_ads(replace(entrada, abiertas=(abierta,))).refrescos
            for campo in ("titulo", "accion_humana", "resumen", "contexto"):
                assert getattr(propuesta, campo) == getattr(refresco, campo), (
                    propuesta.tipo,
                    propuesta.nivel,
                    campo,
                )
            vistas.add((propuesta.tipo, propuesta.nivel))
    assert vistas == set(REGLAS), set(REGLAS) - vistas


@_skip_db
def test_ciclo_la_fila_abierta_es_igual_al_refresco_del_ciclo_siguiente():
    with db_desde_template("orbit_mc_tarjeta", base=_test_dsn(), autocommit=True) as (conn, _):
        run_id = _escenario_mapa(conn)
        _anuncio(
            conn,
            run_id,
            "MLM_A",
            campaign_id=None,
            ad_status="paused",
            dias=30,
            cost="40",
            stock=20,
        )
        _anuncio(conn, run_id, "MLM_P", campaign_id=None, ad_status="idle", dias=0, stock=20)
        _margen(conn, "MLM_A")
        _margen(conn, "MLM_P")
        _venta_atribuida(conn, "MLM_A")
        _importa_ciclo()(conn, ahora=AHORA)
        filas = conn.execute(
            "SELECT id, titulo, accion_humana, resumen, contexto FROM meli_ads_propuesta"
        ).fetchall()
        assert {fila[0] for fila in filas}
        _importa_ciclo()(conn, ahora=AHORA)
        refrescos = conn.execute(
            "SELECT resultado -> 'refrescos' FROM meli_ads_evaluacion ORDER BY id DESC LIMIT 1"
        ).fetchone()[0]
        for propuesta_id, titulo, accion, resumen, contexto in filas:
            refresco = refrescos[str(propuesta_id)]
            assert (titulo, accion, resumen, contexto) == (
                refresco["titulo"],
                refresco["accion_humana"],
                refresco["resumen"],
                refresco["contexto"],
            )
