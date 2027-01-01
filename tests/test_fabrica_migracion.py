"""Migracion 0018 (FABRICA 01, spec §8): tablas del grupo, biblioteca por
tipo_producto, ledger de creacion y v_margen_producto (tarea 3).

(a) ESTATICO (pglast): el DDL parsea y trae los invariantes del spec.
(b) POSTGRES REAL: CHECKs, UNIQUEs, trigger de kinds y GRANTs muerden;
    la vista mide contra un ledger sembrado (tarea 3). Skip fail-closed
    sin Postgres (misma condicion que test_schema)."""

from __future__ import annotations

import datetime as dt
import os
import socket
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path

import pglast
import psycopg
import pytest
from psycopg import sql as pgsql
from psycopg.conninfo import make_conninfo
from test_schema import _postgres_obligatorio_ausente, _test_dsn

ROOT = Path(__file__).resolve().parents[1]
MIGRACIONES = ROOT / "migrations"


def _dsn_propia(conn):
    """DSN con credencial para conexiones propias en tests: conn.info.dsn
    NO trae la password (psycopg la excluye); se reinyecta desde
    conn.info.password. Sin esto, contra una base con contrasena
    (produccion, p01) la conexion propia falla."""
    dsn = conn.info.dsn
    if conn.info.password:
        dsn = make_conninfo(dsn, password=conn.info.password)
    return dsn


# Orden minimo para que 0018 aplique: enum product_ad (0004), first_seen_at
# (0017) y la vista de plataforma (0015/0016) cuya maquinaria copia 0018.
ORDEN = (
    "0001_initial.sql",
    "0002_apply.sql",
    "0003_goal_bounds_explicit.sql",
    "0004_ad_entity_kind_product_ad.sql",
    "0013_entidad_inerte.sql",
    "0014_keyword_archivo_manual.sql",
    "0015_target_margen_plataforma.sql",
    "0016_target_margen_correcciones.sql",
    "0017_first_seen_at.sql",
    "0018_fabrica_campanas.sql",
    "0019_fabrica_grupo_publicacion_v2.sql",
    # A2: _arma_plan resuelve la familia de los productos (tablas vacias
    # = camino viejo, sin etiqueta).
    "0047_familias.sql",
    # ARREGLOS 04 W-N: la previa lee el P90 de v_campana_config_vigente.
    "0061_bids02_campana_config.sql",
    # VENTAS 01 A2.2: Fabrica lee margen_vigente_pct de v_margen_producto.
    "0086_arreglos02_cargos.sql",
    "0092_temporada01_margen_vigente.sql",
    "0117_ventas_a1_ledger.sql",
)
SQL18 = (MIGRACIONES / "0018_fabrica_campanas.sql").read_text(encoding="utf-8")
SQL19 = (MIGRACIONES / "0019_fabrica_grupo_publicacion_v2.sql").read_text(encoding="utf-8")

_skip_db = pytest.mark.skipif(_postgres_obligatorio_ausente(), reason="sin Postgres")


@contextmanager
def db_fabrica(prefijo: str = "orbit_fabrica", hasta: str | None = None):
    """DB temporal con las migraciones de ORDEN; yields conn autocommit."""
    dsn = _test_dsn()
    db = f"{prefijo}_{socket.gethostname().lower()}_{os.getpid()}"
    admin = psycopg.connect(dsn, autocommit=True)
    conn = None
    try:
        admin.execute(pgsql.SQL("CREATE DATABASE {}").format(pgsql.Identifier(db)))
        conn = psycopg.connect(dsn, dbname=db, autocommit=True)
        conn.execute("SET TIME ZONE 'UTC'")
        for nombre in ORDEN:
            conn.execute((MIGRACIONES / nombre).read_text(encoding="utf-8"))
            if nombre == hasta:
                break
        yield conn
    finally:
        if conn is not None:
            conn.close()
        admin.execute(
            pgsql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(pgsql.Identifier(db))
        )
        admin.close()


def _entidad(conn, platform, kind, external, parent=None, listing_id=None) -> int:
    return conn.execute(
        "INSERT INTO ad_entity (platform, kind, external_id, parent_id, listing_id)"
        " VALUES (%s, %s, %s, %s, %s) RETURNING id",
        (platform, kind, external, parent, listing_id),
    ).fetchone()[0]


def _producto(conn, sku="SKU-1", asin="B0FABRICA01", platform="amazon_mx", seller_sku="SS-1"):
    pid = conn.execute(
        "INSERT INTO product (odoo_sku, name) VALUES (%s, %s) RETURNING id", (sku, sku)
    ).fetchone()[0]
    lid = conn.execute(
        "INSERT INTO listing (product_id, platform, external_id, seller_sku)"
        " VALUES (%s, %s, %s, %s) RETURNING id",
        (pid, platform, asin, seller_sku),
    ).fetchone()[0]
    return pid, lid


def _lote(conn, lote="fabrica-amazon_mx-collar_perro-20260905-120000"):
    conn.execute(
        "INSERT INTO fabrica_lote (lote, platform, tipo_producto, nombre_base, go_literal,"
        " huella, plan, modo_goal, estado) VALUES (%s, 'amazon_mx', 'collar_perro', 'Collar',"
        " 'go', 'h', '{}'::jsonb, 'shadow', 'planeado')",
        (lote,),
    )
    return lote


def _grupo(conn, lote) -> int:
    return conn.execute(
        "INSERT INTO campana_grupo (platform, tipo_producto, nombre_base, lote,"
        " target_acos_pct, target_derivado_pct, fraccion, target_procedencia, go_literal)"
        " VALUES ('amazon_mx', 'collar_perro', 'Collar', %s, 19.10, 19.1040, 0.5,"
        " 'margen_minimo_grupo', 'go') RETURNING id",
        (lote,),
    ).fetchone()[0]


# ---------------------------------------------------------------------------
# (a) Estatico
# ---------------------------------------------------------------------------


def test_0018_parsea_y_trae_el_ddl_del_spec():
    """Estatico sobre el AST de pglast, NO sobre el texto (CodeRabbit PR #172:
    los comentarios tambien dicen 'app_decide' y 'category_exact', asi que
    `in SQL18` no probaba ningun invariante). GRANTs y triggers se ejercitan
    de verdad contra Postgres en (b); aqui se fija su FORMA en el DDL."""
    from pglast import ast, enums

    stmts = [s.stmt for s in pglast.parse_sql(SQL18)]
    tablas = {
        "fabrica_lote",
        "fabrica_lote_paso",
        "campana_grupo",
        "campana_grupo_rol",
        "campana_grupo_producto",
        "keyword_biblioteca",
        "negative_biblioteca",
        "harvest_excepcion",
    }
    creadas = {s.relation.relname for s in stmts if isinstance(s, ast.CreateStmt)}
    assert tablas <= creadas, tablas - creadas
    comentadas = set()
    for s in stmts:
        if isinstance(s, ast.CommentStmt) and s.objtype == enums.ObjectType.OBJECT_TABLE:
            o = s.object
            comentadas.add(getattr(o, "relname", None) or ".".join(x.sval for x in o))
    assert tablas <= comentadas, f"sin COMMENT: {tablas - comentadas}"
    enumerados = {
        ".".join(n.sval for n in s.typeName): [v.sval for v in s.vals]
        for s in stmts
        if isinstance(s, ast.CreateEnumStmt)
    }
    assert enumerados["campana_rol"] == [
        "auto_discovery",
        "category_phrase",
        "product_targeting",
        "category_broad",
        "category_exact",
    ]
    constraints = {
        c.conname
        for s in stmts
        if isinstance(s, ast.CreateStmt)
        for c in (s.tableElts or [])
        if isinstance(c, ast.Constraint) and c.conname
    }
    assert "paso_evidencia_applied" in constraints, "applied exige external_id+ack+readback"
    triggers = {s.trigname: s.relation.relname for s in stmts if isinstance(s, ast.CreateTrigStmt)}
    assert triggers == {
        "campana_grupo_rol_kinds": "campana_grupo_rol",
        "campana_grupo_producto_listing": "campana_grupo_producto",
        "harvest_excepcion_kind": "harvest_excepcion",
    }
    grants = [s for s in stmts if isinstance(s, ast.GrantStmt) and s.is_grant]

    def objetos(g):
        return {o.relname for o in g.objects}

    def privilegios(g):
        return {p.priv_name for p in (g.privileges or [])}

    def roles(g):
        return {r.rolename for r in g.grantees}

    lectores = {"app_read", "app_ingest", "app_decide", "app_admin"}
    con_select = set().union(
        *[objetos(g) for g in grants if privilegios(g) == {"select"} and roles(g) == lectores]
    )
    assert tablas | {"v_margen_producto"} <= con_select, (
        tablas | {"v_margen_producto"}
    ) - con_select
    escritura = [g for g in grants if privilegios(g) & {"insert", "update", "delete", "truncate"}]
    assert escritura and all(roles(g) == {"app_admin"} for g in escritura), "solo app_admin escribe"
    assert all(privilegios(g) == {"insert", "update"} for g in escritura), "sin DELETE/TRUNCATE"
    assert set().union(*[objetos(g) for g in escritura]) == tablas
    usos = [g for g in grants if privilegios(g) == {"usage"}]
    assert usos and all(roles(g) == {"app_admin"} for g in usos), (
        "USAGE de secuencias solo app_admin"
    )


# ---------------------------------------------------------------------------
# (b) Postgres real
# ---------------------------------------------------------------------------


@_skip_db
def test_0018_aplica_sobre_el_esquema_vivo():
    with db_fabrica() as conn:
        n = conn.execute(
            "SELECT count(*) FROM information_schema.tables WHERE table_name IN"
            " ('fabrica_lote','fabrica_lote_paso','campana_grupo','campana_grupo_rol',"
            " 'campana_grupo_producto','keyword_biblioteca','negative_biblioteca',"
            " 'harvest_excepcion')"
        ).fetchone()[0]
        assert n == 8


@_skip_db
def test_paso_applied_exige_evidencia_completa():
    """Espejo de archivo_evidencia_applied: applied sin external/ack/readback
    revienta; con los tres, pasa."""
    with db_fabrica() as conn:
        lote = _lote(conn)
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(
                "INSERT INTO fabrica_lote_paso (lote, orden, rol, recurso, request_payload,"
                " estado) VALUES (%s, 1, 'category_exact', 'campaign', '{}'::jsonb, 'applied')",
                (lote,),
            )
        conn.execute(
            "INSERT INTO fabrica_lote_paso (lote, orden, rol, recurso, request_payload,"
            " external_id, ack, readback_estado, estado) VALUES (%s, 1, 'category_exact',"
            " 'campaign', '{}'::jsonb, '111', '{}'::jsonb, 'ENABLED', 'applied')",
            (lote,),
        )


@_skip_db
def test_grupo_rol_exige_campana_y_ad_group_reales():
    """Trigger campana_grupo_rol_kinds (patron goal_scope_campana_real): la
    campana debe ser kind='campaign' y el ad group kind='ad_group' hijo de
    ESA campana; cualquier otra combinacion revienta."""
    with db_fabrica() as conn:
        lote = _lote(conn)
        grupo = _grupo(conn, lote)
        camp = _entidad(conn, "amazon_mx", "campaign", "c1")
        ag = _entidad(conn, "amazon_mx", "ad_group", "ag1", parent=camp)
        otra = _entidad(conn, "amazon_mx", "campaign", "c2")
        ag_otra = _entidad(conn, "amazon_mx", "ad_group", "ag2", parent=otra)
        with pytest.raises(psycopg.errors.CheckViolation):  # ad_group como campana
            conn.execute(
                "INSERT INTO campana_grupo_rol VALUES (%s, 'category_exact', %s, %s)",
                (grupo, ag, ag),
            )
        with pytest.raises(psycopg.errors.CheckViolation):  # ad group de OTRA campana
            conn.execute(
                "INSERT INTO campana_grupo_rol VALUES (%s, 'category_exact', %s, %s)",
                (grupo, camp, ag_otra),
            )
        conn.execute(
            "INSERT INTO campana_grupo_rol VALUES (%s, 'category_exact', %s, %s)",
            (grupo, camp, ag),
        )
        # UNIQUE(ad_entity_id): una campana pertenece a lo sumo a un grupo
        grupo2 = _grupo(conn, _lote(conn, "fabrica-amazon_mx-collar_perro-20260905-130000"))
        with pytest.raises(psycopg.errors.UniqueViolation):
            conn.execute(
                "INSERT INTO campana_grupo_rol VALUES (%s, 'category_exact', %s, %s)",
                (grupo2, camp, ag),
            )


@_skip_db
def test_grupo_producto_snapshot_y_biblioteca_unica():
    with db_fabrica() as conn:
        lote = _lote(conn)
        grupo = _grupo(conn, lote)
        pid, lid = _producto(conn)
        conn.execute(
            "INSERT INTO campana_grupo_producto VALUES (%s, %s, %s, 'SS-1', 38.2000)",
            (grupo, pid, lid),
        )
        with pytest.raises(psycopg.errors.UniqueViolation):
            conn.execute(
                "INSERT INTO campana_grupo_producto VALUES (%s, %s, %s, 'SS-1', 38.2000)",
                (grupo, pid, lid),
            )
        conn.execute(
            "INSERT INTO keyword_biblioteca (tipo_producto, platform, texto, origen, orders,"
            " cost, revenue, moneda) VALUES ('collar_perro', 'amazon_mx', 'collar perro',"
            " 'campana:1', 3, 10.5, 90, 'MXN')"
        )
        with pytest.raises(psycopg.errors.UniqueViolation):
            conn.execute(
                "INSERT INTO keyword_biblioteca (tipo_producto, platform, texto, origen)"
                " VALUES ('collar_perro', 'amazon_mx', 'collar perro', 'campana:2')"
            )
        with pytest.raises(psycopg.errors.CheckViolation):  # dinero sin moneda (regla 4)
            conn.execute(
                "INSERT INTO keyword_biblioteca (tipo_producto, platform, texto, origen, cost)"
                " VALUES ('collar_perro', 'amazon_mx', 'otra', 'campana:1', 1)"
            )


@_skip_db
def test_grupo_producto_exige_listing_del_producto_y_plataforma():
    """Trigger campana_grupo_producto_listing (patron campana_grupo_rol_kinds):
    la FK sola admite un listing de OTRO producto o de OTRA plataforma; el
    trigger exige listing.product_id = NEW.product_id y listing.platform =
    plataforma del grupo."""
    with db_fabrica() as conn:
        grupo = _grupo(conn, _lote(conn))
        pid, lid = _producto(conn)
        _otro_pid, otro_lid = _producto(conn, sku="B", asin="B0BBBBBBBB", seller_sku="SB")
        lid_us = conn.execute(
            "INSERT INTO listing (product_id, platform, external_id, seller_sku)"
            " VALUES (%s, 'amazon_us', 'B0US000001', 'SS-US') RETURNING id",
            (pid,),
        ).fetchone()[0]
        with pytest.raises(psycopg.errors.CheckViolation):  # listing de OTRO producto
            conn.execute(
                "INSERT INTO campana_grupo_producto VALUES (%s, %s, %s, 'SB', 1)",
                (grupo, pid, otro_lid),
            )
        with pytest.raises(psycopg.errors.CheckViolation):  # listing de OTRA plataforma
            conn.execute(
                "INSERT INTO campana_grupo_producto VALUES (%s, %s, %s, 'SS-US', 1)",
                (grupo, pid, lid_us),
            )
        with pytest.raises(psycopg.errors.CheckViolation):  # SKU que no es el del listing
            # D-5 (CodeRabbit PR #172): el snapshot guarda seller_sku aparte del
            # listing; sin este guard el POST /sp/productAds sale con un SKU
            # inexistente y el error aparece hasta el HTTP.
            conn.execute(
                "INSERT INTO campana_grupo_producto VALUES (%s, %s, %s, 'OTRO-SKU', 1)",
                (grupo, pid, lid),
            )
        conn.execute(  # listing correcto y SU seller_sku: pasa
            "INSERT INTO campana_grupo_producto VALUES (%s, %s, %s, 'SS-1', 38.2)",
            (grupo, pid, lid),
        )


@_skip_db
def test_harvest_excepcion_exige_kind_campaign():
    """Trigger harvest_excepcion_kind (patron goal_scope_campana_real): la
    excepcion se congela sobre una CAMPANA; un ad_group (u otra kind) revienta."""
    with db_fabrica() as conn:
        camp = _entidad(conn, "amazon_mx", "campaign", "c-exc")
        ag = _entidad(conn, "amazon_mx", "ad_group", "ag-exc", parent=camp)
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(
                "INSERT INTO harvest_excepcion (ad_entity_id, destino_campaign_external,"
                " destino_ad_group_external, go_literal) VALUES (%s, 'c1', 'ag1', 'go')",
                (ag,),
            )
        conn.execute(
            "INSERT INTO harvest_excepcion (ad_entity_id, destino_campaign_external,"
            " destino_ad_group_external, go_literal) VALUES (%s, 'c1', 'ag1', 'go')",
            (camp,),
        )


@_skip_db
def test_grants_0018():
    """app_admin escribe las tablas nuevas; app_decide y app_read solo leen
    (el ruteo de F2 corre como motor y lee campana_grupo_rol)."""
    with db_fabrica() as conn:
        filas = conn.execute(
            "SELECT grantee, table_name, privilege_type FROM information_schema.role_table_grants"
            " WHERE table_name IN ('campana_grupo_rol', 'fabrica_lote_paso', 'keyword_biblioteca')"
        ).fetchall()
        privs = {(g, t, p) for g, t, p in filas}
        assert ("app_admin", "campana_grupo_rol", "INSERT") in privs
        assert ("app_admin", "fabrica_lote_paso", "UPDATE") in privs
        assert ("app_decide", "campana_grupo_rol", "SELECT") in privs
        assert ("app_read", "keyword_biblioteca", "SELECT") in privs
        assert ("app_decide", "campana_grupo_rol", "INSERT") not in privs
        assert ("app_read", "fabrica_lote_paso", "INSERT") not in privs


def _ledger_producto(
    conn,
    pid,
    *,
    hoy,
    platform="amazon_mx",
    ventas=70,
    precio=100,
    costo=50,
    costo_desde=None,
    fee_desfase=0,
):
    """`ventas` dias consecutivos con UNA venta de `precio` y costo `costo`
    (misma moneda), todas con order_id propio; 7 cargos de plataforma sin
    orden (-100) y 1 cargo ads (-9999, EXCLUIDO). Cobertura 1, margen por
    producto = 100 x (ventas*precio + cargos_sin_orden - ventas*costo) / (ventas*precio).

    `fee_desfase` corre los dias de los 7 cargos sin orden: el indice real
    ledger_dedupe_sin_orden (0001) revienta si dos llamadas siembran el MISMO
    cargo (plataforma, fee_type, fecha, monto, moneda, sin order_id) — los
    cargos de plataforma no llevan producto y colisionan entre productos."""
    conn.execute(
        "INSERT INTO ingest_run (source, finished_at, ok) VALUES"
        " ('accounting_ledger_events', now(), true)"
    )
    run = conn.execute("INSERT INTO ingest_run (source) VALUES ('t') RETURNING id").fetchone()[0]
    conn.execute(
        "INSERT INTO sku_cost (product_id, cost_amount, cost_currency, includes_tax, valid_from)"
        " VALUES (%s, %s, 'MXN', true, %s)",
        (pid, costo, costo_desde or hoy - dt.timedelta(days=200)),
    )
    for i in range(ventas):
        conn.execute(
            "INSERT INTO ledger_event (platform, kind, event_date, order_id, product_id, quantity,"
            " amount, amount_currency, ingest_run_id)"
            " VALUES (%s, 'sale', %s, %s, %s, 1, %s, 'MXN', %s)",
            (platform, hoy - dt.timedelta(days=100 - i), f"o-{pid}-{i}", pid, precio, run),
        )
    for i in range(7):
        conn.execute(
            "INSERT INTO ledger_event (platform, kind, event_date, amount, amount_currency,"
            " fee_type, ingest_run_id) VALUES (%s, 'fee', %s, -100, 'MXN', 'closing', %s)",
            (platform, hoy - dt.timedelta(days=90 - i - fee_desfase), run),
        )
    conn.execute(
        "INSERT INTO ledger_event (platform, kind, event_date, amount, amount_currency,"
        " fee_type, ingest_run_id) VALUES (%s, 'fee', %s, -9999, 'MXN', 'ads', %s)",
        (platform, hoy - dt.timedelta(days=50 - fee_desfase), run),
    )
    return run


@_skip_db
def test_v_margen_producto_un_producto_reproduce_la_plataforma():
    """Con UN solo producto, el margen por producto es EXACTAMENTE el de
    v_target_margen_plataforma (misma maquinaria, regla 2): 70 ventas x100,
    costo 50, 7 cargos sin orden -100 prorrateados por cobertura 1 ->
    100 x (7000 - 700 - 3500) / 7000 = 40.0."""
    hoy = dt.date.today()
    with db_fabrica() as conn:
        pid, _ = _producto(conn)
        _ledger_producto(conn, pid, hoy=hoy)
        prod = conn.execute(
            "SELECT margen_neto_pct, cobertura, dias_con_venta, moneda, cargos_sin_orden"
            " FROM v_margen_producto WHERE platform = 'amazon_mx' AND product_id = %s",
            (pid,),
        ).fetchone()
        plat = conn.execute(
            "SELECT margen_neto_pct FROM v_target_margen_plataforma WHERE platform = 'amazon_mx'"
        ).fetchone()
        assert prod is not None and plat is not None
        assert prod[0] == Decimal("40") == plat[0]
        assert prod[1] == 1 and prod[2] == 70 and prod[3] == "MXN"
        assert prod[4] == Decimal("-700")


@_skip_db
def test_v_margen_producto_prorratea_cargos_con_orden_por_monto():
    """Orden multi-producto (spec §8): un cargo -30 con order_id de una orden
    donde A vendio 100 y B vendio 200 se reparte 1/3 a A y 2/3 a B. Solo una
    venta por producto -> dias < 30 -> margen NULL (guard), pero las columnas
    de cargos si se publican (la vista MIDE)."""
    hoy = dt.date.today()
    with db_fabrica() as conn:
        pa, _ = _producto(conn, sku="A", asin="B0AAAAAAAA", seller_sku="SA")
        pb, _ = _producto(conn, sku="B", asin="B0BBBBBBBB", seller_sku="SB")
        run = conn.execute("INSERT INTO ingest_run (source) VALUES ('t') RETURNING id").fetchone()[
            0
        ]
        conn.execute(
            "INSERT INTO ingest_run (source, finished_at, ok) VALUES"
            " ('accounting_ledger_events', now(), true)"
        )
        fecha = hoy - dt.timedelta(days=40)
        for pid in (pa, pb):
            conn.execute(
                "INSERT INTO sku_cost (product_id, cost_amount, cost_currency, includes_tax,"
                " valid_from) VALUES (%s, 10, 'MXN', true, %s)",
                (pid, hoy - dt.timedelta(days=200)),
            )
        for pid, monto in ((pa, 100), (pb, 200)):
            conn.execute(
                "INSERT INTO ledger_event (platform, kind, event_date, order_id, product_id,"
                " quantity, amount, amount_currency, ingest_run_id)"
                " VALUES ('amazon_mx', 'sale', %s, 'o-multi', %s, 1, %s, 'MXN', %s)",
                (fecha, pid, monto, run),
            )
        conn.execute(
            "INSERT INTO ledger_event (platform, kind, event_date, order_id, amount,"
            " amount_currency, fee_type, ingest_run_id)"
            " VALUES ('amazon_mx', 'fee', %s, 'o-multi', -30, 'MXN', 'closing', %s)",
            (fecha, run),
        )
        filas = dict(
            conn.execute(
                "SELECT product_id, cargos_con_orden FROM v_margen_producto"
                " WHERE platform = 'amazon_mx'"
            ).fetchall()
        )
        assert filas[pa] == Decimal("-10") and filas[pb] == Decimal("-20")
        margenes = dict(
            conn.execute("SELECT product_id, margen_neto_pct FROM v_margen_producto").fetchall()
        )
        assert margenes[pa] is None and margenes[pb] is None  # dias_con_venta = 1 < 30


@_skip_db
def test_v_margen_producto_guard_30_dias_y_arranque_fijo_de_ventana():
    """Decision escrita del dueno (tarea 1, 2026-09-05): guard
    `dias_con_venta < 30` y ventana `[2026-02-20, D-15)` con arranque FIJO.
    A: 29 ventas recientes + una del 2026-02-20 -> 30 dias -> margen medible
    (discrimina el 30 Y el arranque fijo: con [D-105, D-15) esa venta no
    contaria). B: 29 recientes + una del 2026-02-19 -> 29 -> NULL (discrimina
    el borde). Costo vigente desde 2026-01-01 para que ambas esten cubiertas."""
    hoy = dt.date.today()
    with db_fabrica() as conn:
        pa, _ = _producto(conn, sku="A", asin="B0AAAAAAAA", seller_sku="SA")
        pb, _ = _producto(conn, sku="B", asin="B0BBBBBBBB", seller_sku="SB")
        run = _ledger_producto(conn, pa, hoy=hoy, ventas=29, costo_desde=dt.date(2026, 1, 1))
        _ledger_producto(
            conn, pb, hoy=hoy, ventas=29, costo_desde=dt.date(2026, 1, 1), fee_desfase=7
        )
        for pid, fecha in ((pa, dt.date(2026, 2, 20)), (pb, dt.date(2026, 2, 19))):
            conn.execute(
                "INSERT INTO ledger_event (platform, kind, event_date, order_id, product_id,"
                " quantity,"
                " amount, amount_currency, ingest_run_id)"
                " VALUES ('amazon_mx', 'sale', %s, %s, %s, 1, 100, 'MXN', %s)",
                (fecha, f"o-borde-{pid}", pid, run),
            )
        filas = {
            r[0]: (r[1], r[2])
            for r in conn.execute(
                "SELECT product_id, dias_con_venta, margen_neto_pct FROM v_margen_producto"
                " WHERE product_id = ANY(%s)",
                ([pa, pb],),
            ).fetchall()
        }
        assert filas[pa][0] == 30 and filas[pa][1] is not None  # 2026-02-20 cuenta; 30 pasa
        assert filas[pb][0] == 29 and filas[pb][1] is None  # 2026-02-19 no cuenta; 29 < 30


@_skip_db
def test_v_margen_producto_sin_costo_no_cubre_y_sin_venta_no_existe():
    """Regla 3: venta sin sku_cost -> venta_cubierta 0 -> margen NULL; un
    producto sin ventas en ventana NO tiene fila (jamas cero)."""
    hoy = dt.date.today()
    with db_fabrica() as conn:
        pid, _ = _producto(conn)
        run = conn.execute("INSERT INTO ingest_run (source) VALUES ('t') RETURNING id").fetchone()[
            0
        ]
        conn.execute(
            "INSERT INTO ledger_event (platform, kind, event_date, order_id, product_id,"
            " quantity, amount, amount_currency, ingest_run_id)"
            " VALUES ('amazon_mx', 'sale', %s, 'o1', %s, 1, 100, 'MXN', %s)",
            (hoy - dt.timedelta(days=40), pid, run),
        )
        fila = conn.execute(
            "SELECT margen_neto_pct, venta_cubierta FROM v_margen_producto WHERE product_id = %s",
            (pid,),
        ).fetchone()
        # NULL EXIGIDO en ambas (regla 3): venta_cubierta es SUM(...) FILTER de
        # lineas cubiertas -> NULL si ninguna; un COALESCE a 0 seria un cero inventado.
        assert fila == (None, None)
        otro, _ = _producto(conn, sku="X", asin="B0XXXXXXXX", seller_sku="SX")
        assert (
            conn.execute(
                "SELECT count(*) FROM v_margen_producto WHERE product_id = %s", (otro,)
            ).fetchone()[0]
            == 0
        )


@_skip_db
def test_v_margen_producto_mezcla_de_moneda_en_denominadores_es_null():
    """r3 codex 2 (regla 4): los DENOMINADORES del prorrateo tambien hacen
    guard. (i) una unica venta USD de OTRO producto en la plataforma NULLea
    el margen del producto puro MXN (venta_plataforma quedo en 2 monedas);
    (ii) una orden con lineas cubiertas en dos monedas NULLea por
    n_monedas_orden (la misma linea USD tambien enciende el guard de
    plataforma: ambos guards son fail-closed sobre el mismo hecho).
    DECLARADO (CodeRabbit PR #172): el guard de la orden NO se puede aislar
    por construccion — las lineas de una orden viven en la MISMA plataforma,
    asi que toda orden mixta deja venta_plataforma en dos monedas y el guard
    vp.n_monedas > 1 tambien dispara. Se conserva como defensa en
    profundidad (si venta_plataforma filtrara por moneda algun dia, este
    guard seguiria mordiendo); este test NO pretende discriminarlo."""
    hoy = dt.date.today()
    with db_fabrica() as conn:  # (i) denominador de la plataforma
        pa, _ = _producto(conn)
        _ledger_producto(conn, pa, hoy=hoy)  # puro MXN: margen 40 sin la mezcla
        pb, _ = _producto(conn, sku="USD", asin="B0USDUSDUS", seller_sku="SUSD")
        run = conn.execute("INSERT INTO ingest_run (source) VALUES ('t') RETURNING id").fetchone()[
            0
        ]
        conn.execute(
            "INSERT INTO ledger_event (platform, kind, event_date, order_id, product_id,"
            " quantity, amount, amount_currency, ingest_run_id)"
            " VALUES ('amazon_mx', 'sale', %s, 'o-usd', %s, 1, 25, 'USD', %s)",
            (hoy - dt.timedelta(days=50), pb, run),
        )
        fila = conn.execute(
            "SELECT margen_neto_pct FROM v_margen_producto WHERE product_id = %s", (pa,)
        ).fetchone()
        assert fila[0] is None  # venta_plataforma en 2 monedas
    with db_fabrica() as conn:  # (ii) denominador de la orden
        pa, _ = _producto(conn)
        _ledger_producto(conn, pa, hoy=hoy)
        pb, _ = _producto(conn, sku="USD", asin="B0USDUSDUS", seller_sku="SUSD")
        run = conn.execute("INSERT INTO ingest_run (source) VALUES ('t') RETURNING id").fetchone()[
            0
        ]
        conn.execute(
            "INSERT INTO sku_cost (product_id, cost_amount, cost_currency, includes_tax,"
            " valid_from) VALUES (%s, 10, 'USD', true, %s)",
            (pb, hoy - dt.timedelta(days=200)),
        )
        for pid, monto, moneda in ((pb, 25, "USD"), (pa, 100, "MXN")):
            conn.execute(
                "INSERT INTO ledger_event (platform, kind, event_date, order_id, product_id,"
                " quantity, amount, amount_currency, ingest_run_id)"
                " VALUES ('amazon_mx', 'sale', %s, 'o-mixta', %s, 1, %s, %s, %s)",
                (hoy - dt.timedelta(days=50), pid, monto, moneda, run),
            )
        fila = conn.execute(
            "SELECT margen_neto_pct FROM v_margen_producto WHERE product_id = %s", (pa,)
        ).fetchone()
        assert fila[0] is None  # orden cubierta en 2 monedas (n_monedas_orden)


@_skip_db
def test_v_margen_producto_mezcla_de_moneda_en_cargos_del_producto_es_null():
    """D-3 (review PR #172, regla 4): las ordenes de un producto con fees en
    DOS monedas no pueden sumarse en el numerador cargos_con_orden. El guard
    viejo (MAX(moneda)) dejaba pasar 'USD' == moneda_unica con fees MXN+USD
    porque MAX es lexicografico; el conteo DISTINCT de monedas de los cargos
    del producto es el que NULLea."""
    hoy = dt.date.today()
    with db_fabrica() as conn:
        pid, _ = _producto(conn, sku="USFEE", asin="B0USFEEUSF", seller_sku="SUSFEE")
        conn.execute(
            "INSERT INTO ingest_run (source, finished_at, ok) VALUES"
            " ('accounting_ledger_events', now(), true)"
        )
        run = conn.execute("INSERT INTO ingest_run (source) VALUES ('t') RETURNING id").fetchone()[
            0
        ]
        conn.execute(
            "INSERT INTO sku_cost (product_id, cost_amount, cost_currency, includes_tax,"
            " valid_from) VALUES (%s, 10, 'USD', true, %s)",
            (pid, hoy - dt.timedelta(days=200)),
        )
        # 35 dias con venta (pasa el guard de dias), todo en USD: sin la mezcla
        # de fees el margen seria medible.
        for i in range(35):
            conn.execute(
                "INSERT INTO ledger_event (platform, kind, event_date, order_id, product_id,"
                " quantity, amount, amount_currency, ingest_run_id)"
                " VALUES ('amazon_us', 'sale', %s, %s, %s, 1, 100, 'USD', %s)",
                (hoy - dt.timedelta(days=100 - i), f"o-usd-{i}", pid, run),
            )
        # fees de las ordenes del producto en DOS monedas (MXN en la segunda)
        conn.execute(
            "INSERT INTO ledger_event (platform, kind, event_date, order_id, amount,"
            " amount_currency, fee_type, ingest_run_id)"
            " VALUES ('amazon_us', 'fee', %s, 'o-usd-0', -10, 'USD', 'closing', %s)",
            (hoy - dt.timedelta(days=100), run),
        )
        conn.execute(
            "INSERT INTO ledger_event (platform, kind, event_date, order_id, amount,"
            " amount_currency, fee_type, ingest_run_id)"
            " VALUES ('amazon_us', 'fee', %s, 'o-usd-1', -10, 'MXN', 'closing', %s)",
            (hoy - dt.timedelta(days=99), run),
        )
        fila = conn.execute(
            "SELECT margen_neto_pct FROM v_margen_producto WHERE product_id = %s", (pid,)
        ).fetchone()
        assert fila[0] is None


@_skip_db
def test_v_margen_producto_fees_de_una_orden_en_dos_monedas_es_null():
    """D-4 (review del lead, PR #172, regla 4): fees de UNA MISMA orden en dos
    monedas. La D-3 (COUNT DISTINCT de `co.moneda`) cuenta monedas ENTRE
    ordenes, pero `co.moneda` es MAX por orden: USD+MXN dentro de la orden
    colapsa a 'USD' y pasaba el guard sumando monedas en cargos_con_orden.
    El guard debe cubrir los dos casos (GREATEST del conteo por orden y del
    conteo entre ordenes)."""
    hoy = dt.date.today()
    with db_fabrica() as conn:
        pid, _ = _producto(conn, sku="USFEE2", asin="B0USFEE002", seller_sku="SUSFEE2")
        conn.execute(
            "INSERT INTO ingest_run (source, finished_at, ok) VALUES"
            " ('accounting_ledger_events', now(), true)"
        )
        run = conn.execute("INSERT INTO ingest_run (source) VALUES ('t') RETURNING id").fetchone()[
            0
        ]
        conn.execute(
            "INSERT INTO sku_cost (product_id, cost_amount, cost_currency, includes_tax,"
            " valid_from) VALUES (%s, 10, 'USD', true, %s)",
            (pid, hoy - dt.timedelta(days=200)),
        )
        for i in range(35):
            conn.execute(
                "INSERT INTO ledger_event (platform, kind, event_date, order_id, product_id,"
                " quantity, amount, amount_currency, ingest_run_id)"
                " VALUES ('amazon_us', 'sale', %s, %s, %s, 1, 100, 'USD', %s)",
                (hoy - dt.timedelta(days=100 - i), f"o-usd-{i}", pid, run),
            )
        # DOS fees de la MISMA orden o-usd-0: una USD y otra MXN
        for moneda in ("USD", "MXN"):
            conn.execute(
                "INSERT INTO ledger_event (platform, kind, event_date, order_id, amount,"
                " amount_currency, fee_type, ingest_run_id)"
                " VALUES ('amazon_us', 'fee', %s, 'o-usd-0', -10, %s, 'closing', %s)",
                (hoy - dt.timedelta(days=100), moneda, run),
            )
        fila = conn.execute(
            "SELECT margen_neto_pct, cargos_con_orden FROM v_margen_producto WHERE product_id = %s",
            (pid,),
        ).fetchone()
        assert fila[0] is None, f"margen calculado sumando USD+MXN: {fila}"


@_skip_db
def test_v_margen_producto_ventana_no_depende_de_la_timezone_de_sesion():
    """D-6 (CodeRabbit PR #172): `hasta` se calcula con la fecha UTC FIJADA en
    la expresion, no con CURRENT_DATE (que sigue la TimeZone de la sesion y
    haria que el mismo producto entre o salga del guard de 30 dias segun
    quien consulte). En runtime se elige una zona cuya fecha local difiere
    HOY de la UTC (UTC-12 por la manana UTC, UTC+14 por la tarde) y se exige
    ventana_hasta = fecha UTC - 15, no la local - 15."""
    ahora = dt.datetime.now(dt.UTC)
    zona = "Etc/GMT+12" if ahora.hour < 12 else "Etc/GMT-14"  # POSIX: GMT+12 = UTC-12
    with db_fabrica() as conn:
        pid, _ = _producto(conn)
        _ledger_producto(conn, pid, hoy=ahora.date())
        conn.execute(f"SET TIME ZONE '{zona}'")
        local = conn.execute("SELECT CURRENT_DATE").fetchone()[0]
        assert local != ahora.date(), f"la zona {zona} debia mover la fecha local"
        hasta = conn.execute(
            "SELECT ventana_hasta FROM v_margen_producto WHERE product_id = %s", (pid,)
        ).fetchone()[0]
        assert hasta == ahora.date() - dt.timedelta(days=15), f"hasta={hasta} sigue la TZ local"


def test_0019_es_expansiva_y_sella_listings_v2():
    """A.1: una publicacion, no el producto, identifica la pertenencia v2.
    La migracion conserva datos: la reversa deshabilita altas, no borra lotes."""
    from pglast import ast

    stmts = [s.stmt for s in pglast.parse_sql(SQL19)]
    eliminaciones_tabla = [
        s for s in stmts if isinstance(s, ast.DropStmt) and s.removeType.name == "OBJECT_TABLE"
    ]
    assert not eliminaciones_tabla
    assert "target_origen" in SQL19
    assert "manual_lanzamiento" in SQL19
    assert "PRIMARY KEY (grupo_id, listing_id)" in SQL19
    assert "UNIQUE (grupo_id, seller_sku)" in SQL19


@_skip_db
def test_0019_permite_dos_listings_y_rechaza_identidad_invalida():
    """El trigger conserva producto y marketplace; el nuevo PK admite
    publicaciones hermanas y el UNIQUE evita dos anuncios para el mismo SKU."""
    with db_fabrica() as conn:
        producto_a, listing_a = _producto(conn, sku="A1", asin="B0V2A00001", seller_sku="SS-A")
        lote = _lote(conn, lote="fabrica-amazon_mx-v2-20260905-120000")
        grupo = _grupo(conn, lote)
        conn.execute(
            "INSERT INTO campana_grupo_producto "
            "(grupo_id, product_id, listing_id, seller_sku, margen_neto_pct) "
            "VALUES (%s, %s, %s, 'SS-A', NULL)",
            (grupo, producto_a, listing_a),
        )
        listing_a_segundo = conn.execute(
            "INSERT INTO listing (product_id, platform, external_id, seller_sku) "
            "VALUES (%s, 'amazon_mx', 'B0V2A00002', 'SS-A2') RETURNING id",
            (producto_a,),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO campana_grupo_producto "
            "(grupo_id, product_id, listing_id, seller_sku, margen_neto_pct) "
            "VALUES (%s, %s, %s, 'SS-A2', 20)",
            (grupo, producto_a, listing_a_segundo),
        )
        cantidad = conn.execute(
            "SELECT count(*) FROM campana_grupo_producto WHERE grupo_id = %s AND product_id = %s",
            (grupo, producto_a),
        ).fetchone()[0]
        assert cantidad == 2
        producto_b, listing_b = _producto(conn, sku="B1", asin="B0V2B00001", seller_sku="SS-B")
        conn.execute(
            "INSERT INTO campana_grupo_producto "
            "(grupo_id, product_id, listing_id, seller_sku, margen_neto_pct) "
            "VALUES (%s, %s, %s, 'SS-B', 20)",
            (grupo, producto_b, listing_b),
        )
        producto_duplicado, listing_duplicado = _producto(
            conn, sku="C1", asin="B0V2C00001", seller_sku="SS-A"
        )
        with pytest.raises(psycopg.errors.UniqueViolation):
            conn.execute(
                "INSERT INTO campana_grupo_producto "
                "(grupo_id, product_id, listing_id, seller_sku, margen_neto_pct) "
                "VALUES (%s, %s, %s, 'SS-A', 20)",
                (grupo, producto_duplicado, listing_duplicado),
            )
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(
                "INSERT INTO campana_grupo_producto "
                "(grupo_id, product_id, listing_id, seller_sku, margen_neto_pct) "
                "VALUES (%s, %s, %s, 'SS-B', 20)",
                (grupo, producto_a, listing_b),
            )
        producto_us, listing_us = _producto(
            conn, sku="US1", asin="B0V2US0001", platform="amazon_us", seller_sku="SS-US"
        )
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(
                "INSERT INTO campana_grupo_producto "
                "(grupo_id, product_id, listing_id, seller_sku, margen_neto_pct) "
                "VALUES (%s, %s, %s, 'SS-US', 20)",
                (grupo, producto_us, listing_us),
            )


@_skip_db
def test_0019_regresion_v1_y_objetivo_manual_se_prueban_contra_los_dos_esquemas():
    """El segundo listing falla bajo 0018 y pasa despues de 0019. La misma
    corrida demuestra que 0019 conserva una fila v1 y sella ambos objetivos."""
    with db_fabrica(hasta="0018_fabrica_campanas.sql") as conn:
        producto, primer_listing = _producto(conn, sku="REG1", asin="B0REG00001", seller_sku="SS-1")
        lote_v1 = _lote(conn, lote="fabrica-amazon_mx-v1-20260905-120000")
        grupo_v1 = _grupo(conn, lote_v1)
        conn.execute(
            "INSERT INTO campana_grupo_producto "
            "(grupo_id, product_id, listing_id, seller_sku, margen_neto_pct) "
            "VALUES (%s, %s, %s, 'SS-1', 20)",
            (grupo_v1, producto, primer_listing),
        )
        segundo_listing = conn.execute(
            "INSERT INTO listing (product_id, platform, external_id, seller_sku) "
            "VALUES (%s, 'amazon_mx', 'B0REG00002', 'SS-2') RETURNING id",
            (producto,),
        ).fetchone()[0]
        with pytest.raises(psycopg.errors.UniqueViolation):
            conn.execute(
                "INSERT INTO campana_grupo_producto "
                "(grupo_id, product_id, listing_id, seller_sku, margen_neto_pct) "
                "VALUES (%s, %s, %s, 'SS-2', 20)",
                (grupo_v1, producto, segundo_listing),
            )
        conn.execute(SQL19)
        conn.execute(
            "INSERT INTO campana_grupo_producto "
            "(grupo_id, product_id, listing_id, seller_sku, margen_neto_pct) "
            "VALUES (%s, %s, %s, 'SS-2', NULL)",
            (grupo_v1, producto, segundo_listing),
        )
        assert conn.execute(
            "SELECT target_origen, target_derivado_pct, fraccion FROM campana_grupo WHERE id = %s",
            (grupo_v1,),
        ).fetchone() == ("margen_medido", Decimal("19.1040"), Decimal("0.5000"))

        lote_manual = _lote(conn, lote="fabrica-amazon_mx-manual-20260905-120000")
        conn.execute(
            "INSERT INTO campana_grupo (platform, tipo_producto, nombre_base, lote, "
            "target_acos_pct, target_derivado_pct, fraccion, target_procedencia, go_literal, "
            "target_origen) VALUES ('amazon_mx', 'collar_perro', 'Manual', %s, 25, NULL, NULL, "
            "'confirmado', 'go', 'manual_lanzamiento')",
            (lote_manual,),
        )
        lote_invalido = _lote(conn, lote="fabrica-amazon_mx-invalido-20260905-120000")
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(
                "INSERT INTO campana_grupo (platform, tipo_producto, nombre_base, lote, "
                "target_acos_pct, target_derivado_pct, fraccion, target_procedencia, go_literal, "
                "target_origen) VALUES ('amazon_mx', 'collar_perro', 'Manual invalido', %s, 25, "
                "NULL, 0.5, 'confirmado', 'go', 'manual_lanzamiento')",
                (lote_invalido,),
            )
        lote_medida = _lote(conn, lote="fabrica-amazon_mx-medido-20260905-120000")
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(
                "INSERT INTO campana_grupo (platform, tipo_producto, nombre_base, lote, "
                "target_acos_pct, target_derivado_pct, fraccion, target_procedencia, go_literal, "
                "target_origen) VALUES ('amazon_mx', 'collar_perro', 'Medido invalido', %s, 25, "
                "NULL, NULL, 'faltante', 'go', 'margen_medido')",
                (lote_medida,),
            )
