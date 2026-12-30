"""MELI ADS 01 (bloque M4): ciclo de evaluacion contra Postgres de prueba.

Cubre la fila 2 y la fila 6 de la matriz de fallos llamando la funcion de
entrada real `app.meli_ads.ciclo.ejecutar_ciclo_meli_ads`:

- `off` no escribe nada; sin ingesta fresca se abstiene fail-closed.
- La segunda corrida del dia no duplica propuestas (indice unico parcial).
- Margen por publicacion: la ULTIMA fila por miembro manda; 48 h de frescura.
- Campana con `$2,000` y `$0` ventas abre y NO caduca abierta.
- `incluir_publicacion` abierta no caduca sin catalogo fresco.
- Anti-ping-pong de 90 dias y cooldown 30/14.
- Cierres: anuncio retirado/ausente, presupuesto subido, acos_target reducido.
- Medicion 14d guardada una sola vez.
- El candado `meli-ads-modo` es exclusivo entre procesos.
"""

from __future__ import annotations

import datetime as dt
import hashlib
from decimal import Decimal

import psycopg
import pytest
from helpers.pg import db_desde_template
from psycopg.types.json import Json
from test_fabrica_f2 import _skip_db
from test_schema import _test_dsn

from app.estimacion_repository import (
    persistir_escenario,
    sembrar_escenario_negativo_transicion,
)
from app.meli_ads.ciclo import _lee_ledger, ejecutar_ciclo_meli_ads

AHORA = dt.datetime(2026, 11, 29, 20, 0, tzinfo=dt.UTC)
AYER = dt.date(2026, 11, 28)
INICIO = AYER - dt.timedelta(days=29)
MODOS = {"meli_ads_propuestas_modo": "shadow"}


def _huella(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _config(conn: psycopg.Connection, modo: str = "shadow") -> None:
    conn.execute(
        "INSERT INTO config_version (label, settings) VALUES ('prueba', %s)",
        (Json({"meli_ads_propuestas_modo": modo}),),
    )


def _ingesta(conn: psycopg.Connection, *, finished: dt.datetime = AHORA, ok: bool = True) -> int:
    run_id = conn.execute(
        "INSERT INTO ingest_run (source) VALUES ('meli_ads_detalle') RETURNING id"
    ).fetchone()[0]
    conn.execute(
        "UPDATE ingest_run SET ok = %s, finished_at = %s WHERE id = %s", (ok, finished, run_id)
    )
    return run_id


def _rango(dias: int = 30) -> list[dt.date]:
    return [INICIO + dt.timedelta(days=indice) for indice in range(dias)]


def _campana(
    conn: psycopg.Connection,
    run_id: int,
    campaign_id: str = "C1",
    *,
    dias: int = 30,
    cost: str = "10",
    ventas: str = "100",
    clicks: int = 10,
    status: str = "active",
    budget: str | None = "240",
    acos_target: str | None = "20",
    fin: dt.date = AYER,
) -> None:
    inicio = fin - dt.timedelta(days=dias - 1)
    for indice in range(dias):
        fecha = inicio + dt.timedelta(days=indice)
        conn.execute(
            "INSERT INTO meli_ads_campana_obs (campaign_id, metric_date, observed_at, nombre,"
            " cost, direct_amount, indirect_amount, total_amount, clicks, prints,"
            " units_quantity, organic_units_quantity, sov, moneda, ingest_run_id, huella_fila)"
            " VALUES (%s, %s, %s, 'Campana', %s, %s, 0, %s, %s, 100, 1, 0, 0.1, 'MXN', %s, %s)",
            (
                campaign_id,
                fecha,
                AHORA,
                Decimal(cost),
                Decimal(ventas),
                Decimal(ventas),
                clicks,
                run_id,
                _huella(f"c:{campaign_id}:{fecha}:{cost}:{ventas}:{run_id}"),
            ),
        )
    conn.execute(
        "INSERT INTO meli_ads_campana_estado_obs (campaign_id, observed_at, nombre, status,"
        " strategy, budget, acos_target, moneda, ingest_run_id)"
        " VALUES (%s, %s, 'Campana', %s, 'budget', %s, %s, 'MXN', %s)",
        (
            campaign_id,
            AHORA,
            status,
            None if budget is None else Decimal(budget),
            None if acos_target is None else Decimal(acos_target),
            run_id,
        ),
    )


def _anuncio(
    conn: psycopg.Connection,
    run_id: int,
    item_id: str = "MLM1",
    *,
    campaign_id: str = "C1",
    dias: int = 30,
    cost: str = "10",
    ventas: str = "100",
    clicks: int = 10,
    ad_status: str = "active",
    api_cost: str | None = None,
    api_ventas: str | None = None,
    fin: dt.date = AYER,
    foto: bool = True,
) -> None:
    inicio = fin - dt.timedelta(days=dias - 1)
    for indice in range(dias):
        fecha = inicio + dt.timedelta(days=indice)
        conn.execute(
            "INSERT INTO meli_ads_anuncio_obs (item_id, metric_date, observed_at, campaign_id,"
            " titulo, permalink, cost, direct_amount, indirect_amount, total_amount, clicks,"
            " prints, direct_units, indirect_units, units_quantity, moneda, ingest_run_id,"
            " huella_fila)"
            " VALUES (%s, %s, %s, %s, 'Publicacion', NULL, %s, %s, 0, %s, %s, 100, 1, 0, 1,"
            " 'MXN', %s, %s)",
            (
                item_id,
                fecha,
                AHORA,
                campaign_id,
                Decimal(cost),
                Decimal(ventas),
                Decimal(ventas),
                clicks,
                run_id,
                _huella(f"a:{item_id}:{fecha}:{cost}:{ventas}:{run_id}"),
            ),
        )
    if not foto:
        return
    conn.execute(
        "INSERT INTO meli_ads_anuncio_estado_obs (item_id, observed_at, campaign_id, titulo,"
        " permalink, ad_status, status_raw, recommended, total_amount_30d_api,"
        " cost_30d_api, moneda, ingest_run_id)"
        " VALUES (%s, %s, %s, 'Publicacion', NULL, %s, %s, true, %s, %s, 'MXN', %s)",
        (
            item_id,
            AHORA,
            campaign_id,
            ad_status,
            ad_status,
            None if api_ventas is None else Decimal(api_ventas),
            None if api_cost is None else Decimal(api_cost),
            run_id,
        ),
    )


def _margen_incompleta(
    conn: psycopg.Connection,
    item_id: str,
    *,
    observed_at: dt.datetime = AHORA,
    estado: str = "incompleta",
) -> None:
    """Fila no disponible de `estimacion_escenario` (sin FKs de costo)."""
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
    conn.execute(
        "INSERT INTO estimacion_escenario (listing_id, platform, seller_sku, asin, canal,"
        " valoracion_date, observed_at, formula_version, estado, canonical_input,"
        " context_fingerprint, source_event_id)"
        " VALUES (%s, 'meli', %s, %s, 'meli', %s, %s, 'S4', %s, '{}', %s, %s)",
        (
            listing_id,
            f"SKU-{item_id}",
            item_id,
            AYER,
            observed_at,
            estado,
            f"fp-{item_id}-{observed_at.isoformat()}",
            f"ev-{item_id}-{observed_at.isoformat()}-{estado}",
        ),
    )


def _catalogo(
    conn: psycopg.Connection,
    item_id: str,
    *,
    estado: str = "active",
    stock: int = 20,
    observed_at: dt.datetime = AHORA,
) -> None:
    conn.execute(
        "INSERT INTO meli_publicacion_observation (item_id, metric_date, observed_at, estado,"
        " stock) VALUES (%s, %s, %s, %s, %s)",
        (item_id, AYER, observed_at, estado, stock),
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
    tipo: str = "pausar_fuga_30d",
    nivel: str = "item",
    entidad_id: str = "MLM1",
    modo: str = "shadow",
    estado: str = "abierta",
    cerrada_el: dt.datetime | None = None,
    cierre_motivo: str | None = None,
    descartada_por: str | None = None,
    descartada_hasta: dt.date | None = None,
    snapshot: dict | None = None,
) -> int:
    return conn.execute(
        "INSERT INTO meli_ads_propuesta (tipo, nivel, entidad_id, modo, estado, titulo,"
        " accion_humana, resumen, dinero_en_juego, moneda, snapshot_antes, valores_sugeridos,"
        " contexto, evaluacion_id, abierta_el, cerrada_el, cierre_motivo, descartada_por,"
        " descartada_hasta)"
        " VALUES (%s, %s, %s, %s, %s, 't', 'a', 'r', 300, 'MXN', %s, '{}', '{}', %s, %s, %s,"
        " %s, %s, %s) RETURNING id",
        (
            tipo,
            nivel,
            entidad_id,
            modo,
            estado,
            Json(snapshot or {}),
            evaluacion_id,
            AHORA - dt.timedelta(days=20),
            cerrada_el,
            cierre_motivo,
            descartada_por,
            descartada_hasta,
        ),
    ).fetchone()[0]


def _escenario_fuga(conn: psycopg.Connection) -> None:
    """Campana activa + anuncio que gasta $300 con 150 clics y $0 ventas."""
    run_id = _ingesta(conn)
    _campana(conn, run_id, cost="10", ventas="0", clicks=15)
    _anuncio(conn, run_id, cost="10", ventas="0", clicks=5, api_cost="300", api_ventas="0")


@_skip_db
def test_ciclo_off_y_sin_ingesta_no_escriben_nada():
    with db_desde_template("orbit_meli_c_off", base=_test_dsn(), autocommit=True) as (conn, _):
        _config(conn, "off")
        _escenario_fuga(conn)
        resultado = ejecutar_ciclo_meli_ads(conn, ahora=AHORA)
        assert resultado["modo"] == "off"
        assert resultado["evaluacion_id"] is None
        assert conn.execute("SELECT count(*) FROM meli_ads_evaluacion").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM meli_ads_propuesta").fetchone()[0] == 0

    with db_desde_template("orbit_meli_c_stale", base=_test_dsn(), autocommit=True) as (conn, _):
        _config(conn, "shadow")
        viejo = _ingesta(conn, finished=dt.datetime(2026, 11, 20, tzinfo=dt.UTC))
        _campana(conn, viejo, cost="10", ventas="0")
        _anuncio(conn, viejo, cost="10", ventas="0", clicks=5, api_cost="300", api_ventas="0")
        resultado = ejecutar_ciclo_meli_ads(conn, ahora=AHORA)
        assert resultado["abstiene"] == "ingesta_desactualizada"
        assert conn.execute("SELECT count(*) FROM meli_ads_evaluacion").fetchone()[0] == 0


@_skip_db
def test_ciclo_abre_propuestas_y_no_duplica_en_la_segunda_corrida():
    with db_desde_template("orbit_meli_c_dup", base=_test_dsn(), autocommit=True) as (conn, _):
        _config(conn)
        _escenario_fuga(conn)
        primera = ejecutar_ciclo_meli_ads(conn, ahora=AHORA)
        assert primera["propuestas"] == 1
        assert primera["evaluacion_id"] is not None
        fila = conn.execute(
            "SELECT tipo, entidad_id, estado, modo FROM meli_ads_propuesta"
        ).fetchone()
        assert fila == ("pausar_fuga_30d", "MLM1", "abierta", "shadow")

        segunda = ejecutar_ciclo_meli_ads(conn, ahora=AHORA)
        assert segunda["propuestas"] == 0
        assert conn.execute("SELECT count(*) FROM meli_ads_propuesta").fetchone()[0] == 1
        # Cada corrida deja su evaluacion replayable.
        assert conn.execute("SELECT count(*) FROM meli_ads_evaluacion").fetchone()[0] == 2
        entrada = conn.execute(
            "SELECT entrada FROM meli_ads_evaluacion ORDER BY id LIMIT 1"
        ).fetchone()[0]
        assert entrada["fecha_corte"] == AYER.isoformat()


@_skip_db
def test_ciclo_margen_usa_solo_la_ultima_fila_y_exige_frescura():
    with db_desde_template("orbit_meli_c_margen", base=_test_dsn(), autocommit=True) as (conn, _):
        _config(conn)
        run_id = _ingesta(conn)
        # Campana que topa presupuesto y gana: solo el margen decide.
        _campana(conn, run_id, cost="240", ventas="1200", budget="240")
        _anuncio(conn, run_id, cost="240", ventas="1200", api_cost="240", api_ventas="1200")
        _margen_incompleta(conn, "MLM1", estado="incompleta")
        _siembra_margen_disponible_meli(conn, "MLM_OTRA", sufijo="otra")

        resultado = ejecutar_ciclo_meli_ads(conn, ahora=AHORA)
        assert resultado["propuestas"] == 0
        motivos = conn.execute(
            "SELECT resultado FROM meli_ads_evaluacion ORDER BY id DESC LIMIT 1"
        ).fetchone()[0]["motivos"]
        assert motivos["subir_presupuesto:C1"] == "margen_campana_no_disponible"

    # Estimacion de mas de 48 h: la regla de margen se apaga completa y una
    # propuesta abierta NO caduca por falta de dependencia.
    with db_desde_template("orbit_meli_c_viejo", base=_test_dsn(), autocommit=True) as (conn, _):
        _config(conn)
        run_id = _ingesta(conn)
        _campana(conn, run_id, cost="10", ventas="100")
        _margen_incompleta(conn, "MLM1", observed_at=AHORA - dt.timedelta(days=3))
        evaluacion_id = _evaluacion(conn)
        _propuesta(
            conn,
            evaluacion_id,
            tipo="incluir_publicacion",
            snapshot={},
        )
        resultado = ejecutar_ciclo_meli_ads(conn, ahora=AHORA)
        assert resultado["cierres"] == 0
        assert (
            conn.execute(
                "SELECT estado FROM meli_ads_propuesta WHERE tipo = 'incluir_publicacion'"
            ).fetchone()[0]
            == "abierta"
        )


@_skip_db
def test_ciclo_campana_2000_cero_ventas_abre_y_no_caduca():
    with db_desde_template("orbit_meli_c_2000", base=_test_dsn(), autocommit=True) as (conn, _):
        _config(conn)
        run_id = _ingesta(conn)
        _campana(conn, run_id, cost="100", ventas="0", clicks=100)
        _anuncio(conn, run_id, cost="100", ventas="0", clicks=100, api_cost="3000", api_ventas="0")

        primera = ejecutar_ciclo_meli_ads(conn, ahora=AHORA)
        assert primera["propuestas"] >= 1
        abiertas = conn.execute(
            "SELECT tipo, nivel FROM meli_ads_propuesta WHERE estado = 'abierta' ORDER BY tipo"
        ).fetchall()
        assert ("ajustar_acos_margen", "campaign") in abiertas

        segunda = ejecutar_ciclo_meli_ads(conn, ahora=AHORA)
        assert segunda["cierres"] == 0
        assert (
            conn.execute(
                "SELECT estado FROM meli_ads_propuesta WHERE nivel = 'campaign'"
                " AND tipo = 'ajustar_acos_margen'"
            ).fetchone()[0]
            == "abierta"
        )


@_skip_db
def test_ciclo_incluir_no_caduca_sin_catalogo_y_respeta_anti_ping_pong():
    with db_desde_template("orbit_meli_c_cat", base=_test_dsn(), autocommit=True) as (conn, _):
        _config(conn)
        run_id = _ingesta(conn)
        _campana(conn, run_id, cost="10", ventas="100")
        _anuncio(conn, run_id, cost="10", ventas="100", ad_status="paused", api_cost="300")
        evaluacion_id = _evaluacion(conn)
        _propuesta(conn, evaluacion_id, tipo="incluir_publicacion")

        resultado = ejecutar_ciclo_meli_ads(conn, ahora=AHORA)
        assert resultado["cierres"] == 0
        assert (
            conn.execute(
                "SELECT estado FROM meli_ads_propuesta WHERE tipo = 'incluir_publicacion'"
            ).fetchone()[0]
            == "abierta"
        )

    # Anti-ping-pong: una publicacion cerrada por fuga hace 10 dias no puede
    # recibir una propuesta de inclusion (ni volver a abrirse sola).
    with db_desde_template("orbit_meli_c_ping", base=_test_dsn(), autocommit=True) as (conn, _):
        _config(conn)
        run_id = _ingesta(conn)
        _campana(conn, run_id, cost="10", ventas="100")
        _anuncio(conn, run_id, cost="10", ventas="100", ad_status="paused", api_cost="300")
        evaluacion_id = _evaluacion(conn)
        _propuesta(
            conn,
            evaluacion_id,
            tipo="pausar_fuga_30d",
            estado="aplicada_observada",
            cerrada_el=AHORA - dt.timedelta(days=10),
            cierre_motivo="anuncio_retirado",
        )
        ejecutar_ciclo_meli_ads(conn, ahora=AHORA)
        assert (
            conn.execute(
                "SELECT count(*) FROM meli_ads_propuesta WHERE tipo = 'incluir_publicacion'"
            ).fetchone()[0]
            == 0
        )


@_skip_db
def test_ciclo_cierra_anuncio_retirado_y_presupuesto_subido():
    with db_desde_template("orbit_meli_c_cierra", base=_test_dsn(), autocommit=True) as (conn, _):
        _config(conn)
        run_id = _ingesta(conn)
        _campana(conn, run_id, cost="10", ventas="100", budget="288")
        # MLM1 ya no lo devuelve MeLi (retirado): la foto vigente no lo trae.
        _anuncio(conn, run_id, cost="10", ventas="100", foto=False)
        evaluacion_id = _evaluacion(conn)
        fuga = _propuesta(conn, evaluacion_id, tipo="pausar_fuga_30d", entidad_id="MLM1")
        subir = _propuesta(
            conn,
            evaluacion_id,
            tipo="subir_presupuesto",
            nivel="campaign",
            entidad_id="C1",
            snapshot={"budget": "240"},
        )

        resultado = ejecutar_ciclo_meli_ads(conn, ahora=AHORA)
        assert resultado["cierres"] == 2
        estados = dict(conn.execute("SELECT id, estado FROM meli_ads_propuesta").fetchall())
        assert estados[fuga] == "aplicada_observada"
        assert estados[subir] == "aplicada_observada"


@_skip_db
def test_ciclo_mide_14d_una_sola_vez():
    with db_desde_template("orbit_meli_c_mide", base=_test_dsn(), autocommit=True) as (conn, _):
        _config(conn)
        run_id = _ingesta(conn)
        _campana(conn, run_id, cost="10", ventas="100")
        # 28 dias de metricas del anuncio: 14 antes y 14 despues del cierre.
        _anuncio(conn, run_id, cost="10", ventas="100", dias=30)
        evaluacion_id = _evaluacion(conn)
        # Cierre hace 15 dias: la ventana posterior de 14 dias ya cerro.
        cerrada_el = AHORA - dt.timedelta(days=15)
        propuesta_id = _propuesta(
            conn,
            evaluacion_id,
            tipo="pausar_fuga_30d",
            estado="aplicada_observada",
            cerrada_el=cerrada_el,
            cierre_motivo="anuncio_retirado",
        )

        resultado = ejecutar_ciclo_meli_ads(conn, ahora=AHORA)
        assert resultado["mediciones"] >= 1
        medicion = conn.execute(
            "SELECT medicion_14d FROM meli_ads_propuesta WHERE id = %s", (propuesta_id,)
        ).fetchone()[0]
        assert medicion is not None and "antes" in medicion

        # La segunda corrida no la vuelve a medir (el trigger lo impediria).
        segunda = ejecutar_ciclo_meli_ads(conn, ahora=AHORA)
        assert segunda["mediciones"] == 0


def _ledger_venta(
    conn: psycopg.Connection, product_id: int, listing_id: int | None, *, importe: str = "500"
) -> None:
    run_id = conn.execute(
        "INSERT INTO ingest_run (source) VALUES ('prueba_ledger') RETURNING id"
    ).fetchone()[0]
    evento = conn.execute(
        "INSERT INTO ledger_event (platform, kind, event_date, product_id, quantity, amount,"
        " amount_currency, ingest_run_id)"
        " VALUES ('meli', 'sale', %s, %s, 1, %s, 'MXN', %s) RETURNING id",
        (AYER, product_id, Decimal(importe), run_id),
    ).fetchone()[0]
    if listing_id is not None:
        conn.execute(
            "INSERT INTO ledger_event_atribucion (ledger_event_id, platform, listing_id,"
            " resuelto_por, ingest_run_id) VALUES (%s, 'meli', %s, 'externo_unico', %s)",
            (evento, listing_id, run_id),
        )


def _producto_con_dos_publicaciones(conn: psycopg.Connection) -> tuple[int, int, int]:
    product_id = conn.execute(
        "INSERT INTO product (odoo_sku, name) VALUES ('SKU-DOS', 'Producto') RETURNING id"
    ).fetchone()[0]
    ids = []
    for item_id in ("MLMA", "MLMB"):
        ids.append(
            conn.execute(
                "INSERT INTO listing (product_id, platform, external_id) VALUES (%s, 'meli', %s)"
                " RETURNING id",
                (product_id, item_id),
            ).fetchone()[0]
        )
    return product_id, ids[0], ids[1]


@_skip_db
def test_ledger_cuenta_ordenes_por_publicacion_atribuida():
    """Una venta atribuida a A no acredita ordenes a B (mismo producto)."""
    with db_desde_template("orbit_meli_ledger", base=_test_dsn(), autocommit=True) as (conn, _):
        product_id, listing_a, _listing_b = _producto_con_dos_publicaciones(conn)
        _ledger_venta(conn, product_id, listing_a, importe="500")
        # Una venta sin atribucion es ambigua: no se acredita a nadie.
        _ledger_venta(conn, product_id, None, importe="400")

        ordenes, disponible = _lee_ledger(conn, AHORA, AYER)
        assert disponible is True
        assert ordenes == {"MLMA": 1}


@_skip_db
def test_ciclo_no_mide_antes_de_cerrar_la_ventana_de_14d():
    with db_desde_template("orbit_meli_c_ventana", base=_test_dsn(), autocommit=True) as (conn, _):
        _config(conn)
        run_id = _ingesta(conn)
        _campana(conn, run_id, cost="10", ventas="100")
        _anuncio(conn, run_id, dias=30)
        evaluacion_id = _evaluacion(conn)
        # Cierre hace 12 dias: la ventana posterior (14 dias) aun no cerro.
        temprana = _propuesta(
            conn,
            evaluacion_id,
            tipo="pausar_fuga_30d",
            entidad_id="MLM1",
            estado="aplicada_observada",
            cerrada_el=AHORA - dt.timedelta(days=12),
            cierre_motivo="anuncio_retirado",
        )
        resultado = ejecutar_ciclo_meli_ads(conn, ahora=AHORA)
        assert resultado["mediciones"] == 0
        assert (
            conn.execute(
                "SELECT medicion_14d FROM meli_ads_propuesta WHERE id = %s", (temprana,)
            ).fetchone()[0]
            is None
        )


@_skip_db
def test_candado_meli_ads_modo_es_exclusivo_entre_conexiones():
    with db_desde_template("orbit_meli_c_lock", base=_test_dsn(), autocommit=True) as (conn, dsn):
        _config(conn)
        _ingesta(conn)
        _campana(conn, _ingesta(conn), cost="10", ventas="100")

        otra = psycopg.connect(dsn, autocommit=True)
        try:
            otra.execute("SELECT pg_advisory_lock(hashtext('meli-ads-modo'))")
            conn.execute("SET lock_timeout = '200ms'")
            with pytest.raises(psycopg.errors.LockNotAvailable):
                ejecutar_ciclo_meli_ads(conn, ahora=AHORA)
            conn.execute("RESET lock_timeout")
        finally:
            otra.execute("SELECT pg_advisory_unlock(hashtext('meli-ads-modo'))")
            otra.close()

        assert ejecutar_ciclo_meli_ads(conn, ahora=AHORA)["modo"] == "shadow"


def _siembra_margen_disponible_meli(
    conn: psycopg.Connection,
    item_id: str,
    *,
    formula_version: str = "S4",
    contribucion_pct: str = "45.0000",
    contribucion: str = "500.0000",
    observed_at: dt.datetime = AHORA,
    miembro_sku: str | None = None,
    sufijo: str = "disp",
) -> tuple[int, int]:
    """Inserta una fila real `disponible` en `estimacion_escenario` para MeLi."""
    sku = miembro_sku or f"SKU-{item_id}"
    product_id = conn.execute(
        "INSERT INTO product (odoo_sku, name) VALUES (%s, %s)"
        " ON CONFLICT (odoo_sku) DO UPDATE SET name = EXCLUDED.name RETURNING id",
        (sku, sku),
    ).fetchone()[0]
    listing_id = conn.execute(
        "INSERT INTO listing (product_id, platform, external_id, seller_sku)"
        " VALUES (%s, 'meli', %s, %s) ON CONFLICT (platform, external_id)"
        " DO UPDATE SET seller_sku = EXCLUDED.seller_sku RETURNING id",
        (product_id, item_id, f"SKU-{item_id}"),
    ).fetchone()[0]
    conn.execute(
        "INSERT INTO listing_miembro (listing_id, platform, variante_ext, seller_sku,"
        " product_id, activo, visto_at) VALUES (%s, 'meli', %s, %s, %s, true, %s)"
        " ON CONFLICT (listing_id, variante_ext) DO NOTHING",
        (listing_id, sufijo, sku, product_id, observed_at),
    )
    run_costos = conn.execute(
        "INSERT INTO ingest_run (source, started_at, finished_at, rows_written, ok)"
        " VALUES ('accounting_sku_costs', %s, %s, 1, true) RETURNING id",
        (observed_at, observed_at),
    ).fetchone()[0]
    sku_cost_id = conn.execute(
        "INSERT INTO sku_cost (product_id, cost_amount, cost_currency, includes_tax,"
        " valid_from, ingest_run_id) VALUES (%s, 200.0000, 'MXN', false, DATE '2026-01-01', %s)"
        " RETURNING id",
        (product_id, run_costos),
    ).fetchone()[0]
    muestra_id = conn.execute(
        "INSERT INTO precio_envio_muestra (product_id, platform, canal, ventana_desde,"
        " ventana_hasta, envios, percentil, valor, valor_currency, mediana, mediana_currency,"
        " p90, p90_currency, maximo, maximo_currency, origen, familia_id, donantes, regla_version)"
        " VALUES (%s, 'meli', 'meli', DATE '2026-10-01', DATE '2026-11-28', 10, 'mediana',"
        " 90.0000, 'MXN', 90.0000, 'MXN', 90.0000, 'MXN', 90.0000, 'MXN', 'propio',"
        " NULL, NULL, 'f2.1') RETURNING id",
        (product_id,),
    ).fetchone()[0]
    pol_id = conn.execute(
        "SELECT id FROM estimacion_politica_version"
        " WHERE universo = 'meli/meli' AND formula_version = %s"
        "   AND valid_from <= %s AND (valid_to IS NULL OR valid_to > %s)"
        " ORDER BY id DESC LIMIT 1",
        (formula_version, AYER, AYER),
    ).fetchone()
    if pol_id is None:
        pol_version_id = conn.execute(
            "INSERT INTO estimacion_politica_version"
            " (label, universo, formula_version, valid_from, settings, created_at)"
            " VALUES (%s, 'meli/meli', %s, DATE '2026-01-01', '{}'::jsonb, %s) RETURNING id",
            (
                f"meli-test-{formula_version.lower()}",
                formula_version,
                observed_at - dt.timedelta(days=30),
            ),
        ).fetchone()[0]
    else:
        pol_version_id = pol_id[0]
    fp = f"fp-{item_id}-{sufijo}"
    oferta_id = conn.execute(
        "INSERT INTO estimacion_oferta_observation (listing_id, platform, seller_sku, asin, canal,"
        " price_amount, price_currency, fetched_at, observed_at, source_event_id,"
        " canonical_input, context_fingerprint)"
        " VALUES (%s, 'meli', %s, %s, 'meli', 1200.0000, 'MXN', %s, %s, %s, '{}'::jsonb, %s)"
        " RETURNING id",
        (
            listing_id,
            f"SKU-{item_id}",
            item_id,
            observed_at,
            observed_at,
            f"of-{item_id}-{sufijo}",
            fp,
        ),
    ).fetchone()[0]
    fee_id = conn.execute(
        "INSERT INTO estimacion_fee_observation (oferta_observation_id, listing_id, platform,"
        " seller_sku, asin, canal, quoted_price_amount, quoted_price_currency, total_fees,"
        " fee_details, fees_estimated_at, fetched_at, observed_at, estado, source_event_id,"
        " canonical_input, context_fingerprint)"
        " VALUES (%s, %s, 'meli', %s, %s, 'meli', 1200.0000, 'MXN', 180.0000, '[]'::jsonb,"
        " %s, %s, %s, 'success', %s, '{}'::jsonb, %s) RETURNING id",
        (
            oferta_id,
            listing_id,
            f"SKU-{item_id}",
            item_id,
            observed_at,
            observed_at,
            observed_at,
            f"fe-{item_id}-{sufijo}",
            fp,
        ),
    ).fetchone()[0]
    conn.execute(
        "INSERT INTO estimacion_escenario (listing_id, platform, seller_sku, asin, canal,"
        " valoracion_date, observed_at, politica_version_id, formula_version,"
        " oferta_observation_id, fee_observation_id, sku_cost_id, costo_validation_run_id,"
        " costo_validated_at, estado, motivos, componentes, exclusiones, canonical_input,"
        " context_fingerprint, source_event_id, moneda, contribucion, contribucion_pct,"
        " logistica_origen, envio_muestra_id, miembro_product_id, fee_variable, fee_fijo,"
        " fee_cotizable)"
        " VALUES (%s, 'meli', %s, %s, 'meli', %s, %s, %s, %s, %s, %s, %s, %s, %s,"
        " 'disponible', '[]'::jsonb, '[]'::jsonb, '[]'::jsonb, '{}'::jsonb, %s, %s,"
        " 'MXN', %s, %s, 'propio', %s, %s, 180.0000, 0.0000, true)",
        (
            listing_id,
            f"SKU-{item_id}",
            item_id,
            observed_at.date(),
            observed_at,
            pol_version_id,
            formula_version,
            oferta_id,
            fee_id,
            sku_cost_id,
            run_costos,
            observed_at,
            fp,
            f"esc-{item_id}-{sufijo}",
            Decimal(contribucion),
            Decimal(contribucion_pct),
            muestra_id,
            product_id,
        ),
    )
    return listing_id, product_id


@_skip_db
def test_ciclo_margen_s4_ignora_legado_s3_y_rechaza_ultima_s4_incompleta():
    """Regresion produccion 2026-11-29: filas legadas S3 (miembro NULL o viejo)
    y S4 viejas no deben anular la ultima fila S4 disponible de la publicacion,
    pero una ultima fila S4 incompleta/desactualizada si debe devolver None."""
    with db_desde_template("orbit_meli_c_s4_legado", base=_test_dsn(), autocommit=True) as (
        conn,
        _,
    ):
        _config(conn)
        run_id = _ingesta(conn)
        # Campana topada rentable (ACoS 20% < meta 22.22% y < margen 45%):
        _campana(conn, run_id, campaign_id="C1", cost="240", ventas="1200", budget="240")
        _anuncio(
            conn,
            run_id,
            item_id="MLM_OK",
            campaign_id="C1",
            cost="240",
            ventas="1200",
            api_cost="240",
            api_ventas="1200",
        )
        # 1) Fila S4 disponible vigente:
        listing_ok, _ = _siembra_margen_disponible_meli(
            conn,
            "MLM_OK",
            formula_version="S4",
            contribucion_pct="45.0000",
            contribucion="500.0000",
            observed_at=AHORA,
            sufijo="s4-ok",
        )
        # 2) Fila legada S3 mas reciente con miembro_product_id NULL (refresh_estimacion.sh):
        conn.execute(
            "INSERT INTO estimacion_escenario (listing_id, platform, seller_sku, asin, canal,"
            " valoracion_date, observed_at, formula_version, estado, canonical_input,"
            " context_fingerprint, source_event_id)"
            " VALUES (%s, 'meli', 'SKU-MLM_OK', 'MLM_OK', 'meli', %s, %s, 'S3',"
            " 'desactualizada', '{}', 'fp-s3-legado', 'ev-s3-legado')",
            (listing_ok, AYER, AHORA + dt.timedelta(hours=1)),
        )
        # 3) Fila S3 vieja en un miembro retirado distinto:
        _siembra_margen_disponible_meli(
            conn,
            "MLM_OK",
            formula_version="S3",
            contribucion_pct="30.0000",
            contribucion="300.0000",
            observed_at=AHORA - dt.timedelta(days=14),
            miembro_sku="SKU-MLM_OK-VIEJO",
            sufijo="s3-viejo",
        )
        # El catalogo da de baja la variante retirada (`_SQL_BAJA_MIEMBROS`).
        conn.execute(
            "UPDATE listing_miembro SET activo = false"
            " WHERE listing_id = %s AND variante_ext = 's3-viejo'",
            (listing_ok,),
        )
        # 4) Fila S4 vieja desactualizada con miembro NULL (como las del 22-nov):
        _margen_incompleta(
            conn,
            "MLM_OK",
            observed_at=AHORA - dt.timedelta(days=7),
            estado="desactualizada",
        )

        # Segunda campana cuya ULTIMA fila S4 si es incompleta -> debe quedar sin margen:
        _campana(conn, run_id, campaign_id="C2", cost="240", ventas="1200", budget="240")
        _anuncio(
            conn,
            run_id,
            item_id="MLM_MAL",
            campaign_id="C2",
            cost="240",
            ventas="1200",
            api_cost="240",
            api_ventas="1200",
        )
        _siembra_margen_disponible_meli(
            conn,
            "MLM_MAL",
            formula_version="S4",
            contribucion_pct="45.0000",
            contribucion="500.0000",
            observed_at=AHORA - dt.timedelta(hours=6),
            sufijo="s4-antes",
        )
        _margen_incompleta(conn, "MLM_MAL", observed_at=AHORA, estado="incompleta")

        resultado = ejecutar_ciclo_meli_ads(conn, ahora=AHORA)
        abiertas = conn.execute(
            "SELECT tipo, entidad_id FROM meli_ads_propuesta WHERE estado = 'abierta'"
        ).fetchall()
        assert ("subir_presupuesto", "C1") in abiertas
        assert ("subir_presupuesto", "C2") not in abiertas
        motivos = conn.execute(
            "SELECT resultado FROM meli_ads_evaluacion ORDER BY id DESC LIMIT 1"
        ).fetchone()[0]["motivos"]
        assert motivos["subir_presupuesto:C2"] == "margen_campana_no_disponible"
        assert resultado["propuestas"] == 1


def _escenario_topado(
    conn: psycopg.Connection, run_id: int, campaign_id: str, item_id: str
) -> None:
    """Campana topada rentable (ACoS 20%): con margen 45% propone subir presupuesto."""
    _campana(conn, run_id, campaign_id=campaign_id, cost="240", ventas="1200", budget="240")
    _anuncio(
        conn,
        run_id,
        item_id=item_id,
        campaign_id=campaign_id,
        cost="240",
        ventas="1200",
        api_cost="240",
        api_ventas="1200",
    )


def _fila_negativa(
    conn: psycopg.Connection,
    item_id: str,
    *,
    estado: str,
    motivo: str,
    observed_at: dt.datetime,
    formula: str = "S3",
) -> None:
    """Fila posterior sin cuenta, como la escribe la transicion negativa."""
    listing_id = conn.execute(
        "SELECT id FROM listing WHERE platform = 'meli' AND external_id = %s", (item_id,)
    ).fetchone()[0]
    conn.execute(
        "INSERT INTO estimacion_escenario (listing_id, platform, seller_sku, asin, canal,"
        " valoracion_date, observed_at, formula_version, estado, motivos, canonical_input,"
        " context_fingerprint, source_event_id)"
        " VALUES (%s, 'meli', %s, %s, 'meli', %s, %s, %s, %s, %s, '{}', %s, %s)",
        (
            listing_id,
            f"SKU-{item_id}",
            item_id,
            observed_at.date(),
            observed_at,
            formula,
            estado,
            Json([motivo]),
            f"fp-neg-{item_id}-{observed_at.isoformat()}",
            f"ev-neg-{item_id}-{observed_at.isoformat()}",
        ),
    )


def _ultima_evaluacion(conn: psycopg.Connection) -> tuple[dict, dict]:
    return conn.execute(
        "SELECT entrada, resultado FROM meli_ads_evaluacion ORDER BY id DESC LIMIT 1"
    ).fetchone()


def _subidas(conn: psycopg.Connection) -> set[str]:
    return {
        fila[0]
        for fila in conn.execute(
            "SELECT entidad_id FROM meli_ads_propuesta"
            " WHERE tipo = 'subir_presupuesto' AND estado = 'abierta'"
        )
    }


@_skip_db
def test_ciclo_oferta_desactualizada_posterior_no_borra_el_margen_fresco():
    with db_desde_template("orbit_meli_c_vig_edad", base=_test_dsn(), autocommit=True) as (conn, _):
        _config(conn)
        run_id = _ingesta(conn)
        _escenario_topado(conn, run_id, "C1", "MLM1")
        _siembra_margen_disponible_meli(conn, "MLM1", observed_at=AHORA - dt.timedelta(hours=8))
        _fila_negativa(
            conn,
            "MLM1",
            estado="desactualizada",
            motivo="oferta_desactualizada",
            observed_at=AHORA - dt.timedelta(hours=1),
            formula="S4",
        )

        ejecutar_ciclo_meli_ads(conn, ahora=AHORA)

        assert _subidas(conn) == {"C1"}


@_skip_db
def test_ciclo_margen_de_48h_se_mide_por_publicacion():
    with db_desde_template("orbit_meli_c_vig_item", base=_test_dsn(), autocommit=True) as (conn, _):
        _config(conn)
        run_id = _ingesta(conn)
        _escenario_topado(conn, run_id, "C1", "MLM_VIEJO")
        _escenario_topado(conn, run_id, "C2", "MLM_NUEVO")
        _siembra_margen_disponible_meli(
            conn, "MLM_VIEJO", observed_at=AHORA - dt.timedelta(hours=49), sufijo="viejo"
        )
        _siembra_margen_disponible_meli(
            conn, "MLM_NUEVO", observed_at=AHORA - dt.timedelta(hours=1), sufijo="nuevo"
        )

        ejecutar_ciclo_meli_ads(conn, ahora=AHORA)

        entrada, _resultado = _ultima_evaluacion(conn)
        assert entrada["margen_disponible"] is True
        assert entrada["margenes"]["MLM_VIEJO"] is None
        assert entrada["contribuciones_mxn"]["MLM_VIEJO"] is None
        assert Decimal(entrada["margenes"]["MLM_NUEVO"]) == Decimal("45")
        assert _subidas(conn) == {"C2"}


@_skip_db
def test_ciclo_sin_fila_efectiva_fresca_apaga_el_margen():
    with db_desde_template("orbit_meli_c_vig_apaga", base=_test_dsn(), autocommit=True) as (
        conn,
        _,
    ):
        _config(conn)
        run_id = _ingesta(conn)
        _escenario_topado(conn, run_id, "C1", "MLM1")
        _siembra_margen_disponible_meli(conn, "MLM1", observed_at=AHORA - dt.timedelta(hours=50))
        _fila_negativa(
            conn,
            "MLM1",
            estado="desactualizada",
            motivo="oferta_desactualizada",
            observed_at=AHORA - dt.timedelta(hours=1),
            formula="S4",
        )

        ejecutar_ciclo_meli_ads(conn, ahora=AHORA)

        entrada, _resultado = _ultima_evaluacion(conn)
        assert entrada["margen_disponible"] is False


@_skip_db
def test_ciclo_negativo_real_s3_invalida_el_margen_s4_anterior():
    with db_desde_template("orbit_meli_c_vig_neg", base=_test_dsn(), autocommit=True) as (conn, _):
        _config(conn)
        run_id = _ingesta(conn)
        _escenario_topado(conn, run_id, "C1", "MLM1")
        _siembra_margen_disponible_meli(conn, "MLM1", observed_at=AHORA - dt.timedelta(hours=8))
        _fila_negativa(
            conn,
            "MLM1",
            estado="incompleta",
            motivo="oferta_ausente",
            observed_at=AHORA - dt.timedelta(hours=3),
        )
        _fila_negativa(
            conn,
            "MLM1",
            estado="desactualizada",
            motivo="oferta_desactualizada",
            observed_at=AHORA - dt.timedelta(hours=1),
        )

        ejecutar_ciclo_meli_ads(conn, ahora=AHORA)

        entrada, _resultado = _ultima_evaluacion(conn)
        assert entrada["margenes"]["MLM1"] is None
        assert _subidas(conn) == set()


@_skip_db
def test_ciclo_variantes_sin_mapear_quita_el_margen_viejo():
    with db_desde_template("orbit_meli_c_vig_var", base=_test_dsn(), autocommit=True) as (conn, _):
        _config(conn)
        run_id = _ingesta(conn)
        _escenario_topado(conn, run_id, "C1", "MLM1")
        listing_id, _product_id = _siembra_margen_disponible_meli(
            conn, "MLM1", observed_at=AHORA - dt.timedelta(hours=8)
        )
        escenario = sembrar_escenario_negativo_transicion(
            conn,
            listing_id=listing_id,
            motivo="variantes_sin_mapear",
            snapshot_huella="huella-variantes",
            valoracion_date=AHORA.date(),
            observed_at=AHORA - dt.timedelta(hours=1),
        )
        persistir_escenario(conn, escenario)

        ejecutar_ciclo_meli_ads(conn, ahora=AHORA)

        entrada, _resultado = _ultima_evaluacion(conn)
        assert entrada["margenes"]["MLM1"] is None
        assert _subidas(conn) == set()
