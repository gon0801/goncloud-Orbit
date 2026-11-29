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

from app.meli_ads.ciclo import _lee_ledger, ejecutar_ciclo_meli_ads, margen_publicacion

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


def test_margen_publicacion_solo_acepta_la_ultima_fila_disponible_s4():
    """La P1 de la ronda 2 de Fable: nunca se cae a una `disponible` vieja."""
    assert margen_publicacion(
        [("disponible", "S4", Decimal("40")), ("disponible", "S4", Decimal("35"))]
    ) == Decimal("35")
    # Un solo miembro con ultima fila desactualizada/incompleta deja SIN margen
    # a la publicacion entera (aunque otro miembro este disponible).
    assert (
        margen_publicacion([("disponible", "S4", Decimal("40")), ("desactualizada", "S4", None)])
        is None
    )
    assert (
        margen_publicacion([("disponible", "S4", Decimal("40")), ("incompleta", "S4", None)])
        is None
    )
    # Una formula distinta de S4 tampoco sirve.
    assert margen_publicacion([("disponible", "S3", Decimal("40"))]) is None
    assert margen_publicacion([]) is None


@_skip_db
def test_ciclo_margen_usa_solo_la_ultima_fila_y_exige_frescura():
    with db_desde_template("orbit_meli_c_margen", base=_test_dsn(), autocommit=True) as (conn, _):
        _config(conn)
        run_id = _ingesta(conn)
        # Campana que topa presupuesto y gana: solo el margen decide.
        _campana(conn, run_id, cost="240", ventas="1200", budget="240")
        _anuncio(conn, run_id, cost="240", ventas="1200", api_cost="240", api_ventas="1200")
        _margen_incompleta(conn, "MLM1", estado="incompleta")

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
