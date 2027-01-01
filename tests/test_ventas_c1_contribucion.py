"""VENTAS 01 C.1 (0119): costo vigente hoy, cobertura por monto al 95 % y una
vista base para contribucion y su cobertura.

Base canonica desechable con PostgreSQL real. Los importes esperados se
escriben a mano; no se recalculan con la formula de la vista.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import os
import socket
from decimal import Decimal
from pathlib import Path

import psycopg
import pytest
from psycopg import sql as pgsql
from test_schema import _postgres_obligatorio_ausente

from tests.helpers.pg import MIGRATIONS_DIR, db_desde_template, dsn_base, migraciones_canonicas

pytestmark = pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)

IDA = MIGRATIONS_DIR / "0119_ventas_c_contribucion.sql"
REVERSA = MIGRATIONS_DIR / "0119_reversa_ventas_c_contribucion.sql"
ROLES = ("app_read", "app_ingest", "app_decide", "app_admin")


def _ventana():
    d_corte = dt.date.today() - dt.timedelta(days=15)
    return d_corte - dt.timedelta(days=89), d_corte


def _run(conn) -> int:
    return conn.execute(
        "INSERT INTO ingest_run (source, ok) VALUES ('ventas_c1', true) RETURNING id"
    ).fetchone()[0]


def _entidad(conn, platform, kind, ext, parent=None, listing_id=None):
    match = texto = None
    if kind == "keyword":
        match, texto = "EXACT", ext
    eid = conn.execute(
        "INSERT INTO ad_entity (platform, kind, external_id, parent_id,"
        " match_type, keyword_text, listing_id)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (platform, kind, ext, parent, match, texto, listing_id),
    ).fetchone()[0]
    conn.execute(
        "INSERT INTO ad_entity_state (ad_entity_id, status, synced_at)"
        " VALUES (%s, 'ENABLED', now())",
        (eid,),
    )
    return eid


def _producto(conn, run, sku, platform, asin, precio, moneda_precio, costo=None, desde=None):
    pid = conn.execute(
        "INSERT INTO product (odoo_sku, name) VALUES (%s, %s) RETURNING id", (sku, sku)
    ).fetchone()[0]
    lid = conn.execute(
        "INSERT INTO listing (product_id, platform, external_id, listing_price,"
        " price_currency) VALUES (%s, %s, %s, %s, %s) RETURNING id",
        (pid, platform, asin, precio, moneda_precio),
    ).fetchone()[0]
    if costo is not None:
        conn.execute(
            "INSERT INTO sku_cost (product_id, cost_amount, cost_currency, includes_tax,"
            " valid_from, ingest_run_id) VALUES (%s, %s, 'MXN', false, %s, %s)",
            (pid, costo, desde, run),
        )
    return pid, lid


def _venta(conn, run, platform, pid, dia, amount, item_price, source):
    return conn.execute(
        "INSERT INTO ledger_event (platform, kind, event_date, product_id, quantity,"
        " amount, amount_currency, item_price, source_event_id, ingest_run_id)"
        " VALUES (%s, 'sale', %s, %s, 1, %s, 'MXN', %s, %s, %s) RETURNING id",
        (platform, dia, pid, amount, item_price, source, run),
    ).fetchone()[0]


def _metrica(conn, run, entidad, dia, cost, ad_revenue, revenue_same_sku, moneda="MXN"):
    conn.execute(
        "INSERT INTO ads_metric_observation (ad_entity_id, metric_date, observed_at,"
        " metric_currency, cost, ad_revenue, revenue_same_sku, ingest_run_id)"
        " VALUES (%s, %s, now(), %s, %s, %s, %s, %s)",
        (entidad, dia, moneda, cost, ad_revenue, revenue_same_sku, run),
    )


def _grupo(conn, platform, prefijo, listing_id):
    cam = _entidad(conn, platform, "campaign", f"C-{prefijo}")
    ag = _entidad(conn, platform, "ad_group", f"AG-{prefijo}", cam)
    kw = _entidad(conn, platform, "keyword", f"KW-{prefijo}", ag)
    _entidad(conn, platform, "product_ad", f"PA-{prefijo}", ag, listing_id=listing_id)
    return cam, ag, kw


def test_c1_costo_empieza_a_media_ventana_publica_cifra_a_mano():
    """Coste vigente hoy: dos dias con metrica y costo cuyo valid_from cae a
    media ventana. Antes la campana salia vacia; ahora el ratio es 40/100.
    cogs_sin = (60+60)*0.4 = 48; cogs_con = (100+100)*0.4 = 80;
    contrib_sin = 120-20-48 = 52; contrib_con = 200-20-80 = 100."""
    with db_desde_template("orbit_c1_c1", autocommit=True) as (conn, _dsn):
        conn.execute("SET TIME ZONE 'UTC'")
        d_from, _d_to = _ventana()
        dia1 = d_from + dt.timedelta(days=10)
        dia2 = d_from + dt.timedelta(days=20)
        run = _run(conn)
        pid, lid = _producto(
            conn,
            run,
            "SKU-C1",
            "amazon_mx",
            "ASIN-C1",
            250,
            "MXN",
            40,
            d_from + dt.timedelta(days=15),
        )
        _cam, _ag, kw = _grupo(conn, "amazon_mx", "C1", lid)
        for dia in (dia1, dia2):
            _metrica(conn, run, kw, dia, 10, 100, 60)
        _venta(conn, run, "amazon_mx", pid, dia1, 116, 100, "S-C1")

        fila = conn.execute(
            "SELECT cogs_sin_halo, cogs_con_halo, contrib_sin_halo, contrib_con_halo,"
            " rango_invertido, fx_source, precio_min_multilisting"
            " FROM v_contribucion_entidad WHERE ad_entity_id = %s",
            (kw,),
        ).fetchone()
        assert fila is not None, "la campana debe publicar con el costo vigente hoy"
        assert fila[0] == Decimal("48.0000")
        assert fila[1] == Decimal("80.0000")
        assert fila[2] == Decimal("52.0000")
        assert fila[3] == Decimal("100.0000")
        assert fila[4] is False
        assert fila[5] is None
        assert fila[6] is False
        assert (
            conn.execute(
                "SELECT 1 FROM v_contribucion_cobertura WHERE ad_entity_id = %s", (kw,)
            ).fetchone()
            is None
        )


def _dos_productos_mx(conn, run, prefijo, monto_a, monto_b, costo_a, desde):
    """Grupo MX con producto A cubierto y producto B sin costo. Los importes
    del libro son la venta de cada producto."""
    d_from, d_to = _ventana()
    dia = d_to - dt.timedelta(days=5)
    pid_a, lid_a = _producto(
        conn, run, f"SKU-{prefijo}-A", "amazon_mx", f"ASIN-{prefijo}-A", 250, "MXN", costo_a, desde
    )
    pid_b, lid_b = _producto(
        conn, run, f"SKU-{prefijo}-B", "amazon_mx", f"ASIN-{prefijo}-B", 250, "MXN", None, None
    )
    cam = _entidad(conn, "amazon_mx", "campaign", f"C-{prefijo}")
    ag = _entidad(conn, "amazon_mx", "ad_group", f"AG-{prefijo}", cam)
    kw = _entidad(conn, "amazon_mx", "keyword", f"KW-{prefijo}", ag)
    _entidad(conn, "amazon_mx", "product_ad", f"PA-{prefijo}-A", ag, listing_id=lid_a)
    _entidad(conn, "amazon_mx", "product_ad", f"PA-{prefijo}-B", ag, listing_id=lid_b)
    _venta(conn, run, "amazon_mx", pid_a, dia, monto_a, 100, f"S-{prefijo}-A")
    _venta(conn, run, "amazon_mx", pid_b, dia, monto_b, 200, f"S-{prefijo}-B")
    _metrica(conn, run, kw, dia, 10, 100, 60)
    return kw, dia


def test_c2_cobertura_94_9_por_ciento_sin_cifra():
    """Venta cubierta 949/1000 = 94.9 % < 95 %: sin cifra y con motivo."""
    with db_desde_template("orbit_c1_949", autocommit=True) as (conn, _dsn):
        conn.execute("SET TIME ZONE 'UTC'")
        d_from, _d_to = _ventana()
        run = _run(conn)
        kw, _dia = _dos_productos_mx(conn, run, "C949", 949, 51, 40, d_from - dt.timedelta(days=1))
        assert (
            conn.execute(
                "SELECT 1 FROM v_contribucion_entidad WHERE ad_entity_id = %s", (kw,)
            ).fetchone()
            is None
        )
        motivo = conn.execute(
            "SELECT motivo FROM v_contribucion_cobertura WHERE ad_entity_id = %s", (kw,)
        ).fetchone()
        assert motivo is not None and motivo[0] == "catalogo_parcial"


def test_c2_cobertura_95_por_ciento_con_cifra_razon_sobre_peso_cubierto():
    """Venta cubierta 950/1000 = 95 %: publica. La razon costo/precio se
    calcula sobre la venta cubierta (no sobre el total): ratio = 40/100 = 0.4.
    cogs_sin = 60*0.4 = 24; cogs_con = 100*0.4 = 40;
    contrib_sin = 60-10-24 = 26; contrib_con = 100-10-40 = 50."""
    with db_desde_template("orbit_c1_950", autocommit=True) as (conn, _dsn):
        conn.execute("SET TIME ZONE 'UTC'")
        d_from, _d_to = _ventana()
        run = _run(conn)
        kw, _dia = _dos_productos_mx(conn, run, "C950", 950, 50, 40, d_from - dt.timedelta(days=1))
        fila = conn.execute(
            "SELECT cogs_sin_halo, cogs_con_halo, contrib_sin_halo, contrib_con_halo"
            " FROM v_contribucion_entidad WHERE ad_entity_id = %s",
            (kw,),
        ).fetchone()
        assert fila is not None, "0.95 exacto debe publicar la cifra"
        assert fila[0] == Decimal("24.0000")
        assert fila[1] == Decimal("40.0000")
        assert fila[2] == Decimal("26.0000")
        assert fila[3] == Decimal("50.0000")


def _seis_cubiertos_y_uno_sin_costo(conn, run, prefijo, venta_sin_costo):
    """Seis productos con costo de 95 MXN de venta y uno sin costo."""
    d_from, d_to = _ventana()
    dia = d_to - dt.timedelta(days=5)
    cam = _entidad(conn, "amazon_mx", "campaign", f"C-{prefijo}")
    ag = _entidad(conn, "amazon_mx", "ad_group", f"AG-{prefijo}", cam)
    kw = _entidad(conn, "amazon_mx", "keyword", f"KW-{prefijo}", ag)
    for i in range(6):
        pid, lid = _producto(
            conn,
            run,
            f"SKU-{prefijo}-{i}",
            "amazon_mx",
            f"ASIN-{prefijo}-{i}",
            250,
            "MXN",
            40,
            d_from - dt.timedelta(days=1),
        )
        _entidad(conn, "amazon_mx", "product_ad", f"PA-{prefijo}-{i}", ag, listing_id=lid)
        _venta(conn, run, "amazon_mx", pid, dia, 95, 100, f"S-{prefijo}-{i}")
    pid_sin, lid_sin = _producto(
        conn, run, f"SKU-{prefijo}-SIN", "amazon_mx", f"ASIN-{prefijo}-SIN", 250, "MXN"
    )
    _entidad(conn, "amazon_mx", "product_ad", f"PA-{prefijo}-SIN", ag, listing_id=lid_sin)
    _venta(conn, run, "amazon_mx", pid_sin, dia, venta_sin_costo, 100, f"S-{prefijo}-SIN")
    _metrica(conn, run, kw, dia, 10, 100, 60)
    return kw


def test_c2_cobertura_95_por_ciento_sin_redondeo_de_pesos():
    """Seis productos cubiertos de 95 y uno sin costo de 30: 570/600 = 95 %."""
    with db_desde_template("orbit_c1_95seis", autocommit=True) as (conn, _dsn):
        conn.execute("SET TIME ZONE 'UTC'")
        run = _run(conn)
        kw = _seis_cubiertos_y_uno_sin_costo(conn, run, "95SEIS", 30)
        fila = conn.execute(
            "SELECT cogs_sin_halo, cogs_con_halo, contrib_sin_halo, contrib_con_halo"
            " FROM v_contribucion_entidad WHERE ad_entity_id = %s",
            (kw,),
        ).fetchone()
        assert fila is not None, "570/600 = 95 % exacto debe publicar la cifra"
        assert fila[0] == Decimal("24.0000")
        assert fila[1] == Decimal("40.0000")
        assert fila[2] == Decimal("26.0000")
        assert fila[3] == Decimal("50.0000")


def test_c2_cobertura_justo_debajo_de_95_no_publica():
    """Seis productos cubiertos de 95 y uno sin costo de 30.01:
    570/600.01 = 94.998 % < 95 %: sin cifra y motivo catalogo_parcial."""
    with db_desde_template("orbit_c1_95justo", autocommit=True) as (conn, _dsn):
        conn.execute("SET TIME ZONE 'UTC'")
        run = _run(conn)
        kw = _seis_cubiertos_y_uno_sin_costo(conn, run, "95JUSTO", 30.01)
        assert (
            conn.execute(
                "SELECT 1 FROM v_contribucion_entidad WHERE ad_entity_id = %s", (kw,)
            ).fetchone()
            is None
        )
        motivo = conn.execute(
            "SELECT motivo FROM v_contribucion_cobertura WHERE ad_entity_id = %s", (kw,)
        ).fetchone()
        assert motivo is not None and motivo[0] == "catalogo_parcial"


def test_c2_producto_sin_ventas_no_bloquea():
    """Un producto vivo sin ventas en la ventana pesa cero: no bloquea aunque
    no tenga costo. El producto A sostiene el peso completo."""
    with db_desde_template("orbit_c1_sinventa", autocommit=True) as (conn, _dsn):
        conn.execute("SET TIME ZONE 'UTC'")
        d_from, d_to = _ventana()
        dia = d_to - dt.timedelta(days=5)
        run = _run(conn)
        pid_a, lid_a = _producto(
            conn,
            run,
            "SKU-SV-A",
            "amazon_mx",
            "ASIN-SV-A",
            250,
            "MXN",
            40,
            d_from - dt.timedelta(days=1),
        )
        pid_b, lid_b = _producto(conn, run, "SKU-SV-B", "amazon_mx", "ASIN-SV-B", 250, "MXN")
        cam = _entidad(conn, "amazon_mx", "campaign", "C-SV")
        ag = _entidad(conn, "amazon_mx", "ad_group", "AG-SV", cam)
        kw = _entidad(conn, "amazon_mx", "keyword", "KW-SV", ag)
        _entidad(conn, "amazon_mx", "product_ad", "PA-SV-A", ag, listing_id=lid_a)
        _entidad(conn, "amazon_mx", "product_ad", "PA-SV-B", ag, listing_id=lid_b)
        _venta(conn, run, "amazon_mx", pid_a, dia, 100, 100, "S-SV-A")
        _metrica(conn, run, kw, dia, 10, 100, 60)
        # B no tiene ventas y no entra en la base: la venta total es solo la de A.
        base = conn.execute(
            "SELECT peso_total, cobertura_ok FROM v_contribucion_base"
            " WHERE ad_group_id = %s AND metric_date = %s",
            (ag, dia),
        ).fetchone()
        assert base is not None
        assert base[0] == Decimal("100")
        assert base[1] is True
        fila = conn.execute(
            "SELECT cogs_sin_halo, cogs_con_halo, contrib_sin_halo, contrib_con_halo"
            " FROM v_contribucion_entidad WHERE ad_entity_id = %s",
            (kw,),
        ).fetchone()
        assert fila is not None, "el producto sin ventas no debe bloquear"
        assert fila[0] == Decimal("24.0000")
        assert fila[1] == Decimal("40.0000")
        assert fila[2] == Decimal("26.0000")
        assert fila[3] == Decimal("50.0000")


def test_c2_grupo_sin_peso_da_sin_mezcla_ledger():
    """Un grupo sin ventas en el libro no tiene peso: la base no trae filas y
    el LEFT JOIN de cobertura sigue dando sin_mezcla_ledger."""
    with db_desde_template("orbit_c1_sinpeso", autocommit=True) as (conn, _dsn):
        conn.execute("SET TIME ZONE 'UTC'")
        d_from, d_to = _ventana()
        dia = d_to - dt.timedelta(days=5)
        run = _run(conn)
        _pid, lid = _producto(
            conn,
            run,
            "SKU-SP",
            "amazon_mx",
            "ASIN-SP",
            250,
            "MXN",
            40,
            d_from - dt.timedelta(days=1),
        )
        _cam, _ag, kw = _grupo(conn, "amazon_mx", "SP", lid)
        _metrica(conn, run, kw, dia, 10, 100, 60)

        assert (
            conn.execute(
                "SELECT 1 FROM v_contribucion_base WHERE ad_group_id = %s",
                (_ag,),
            ).fetchone()
            is None
        )
        assert (
            conn.execute(
                "SELECT 1 FROM v_contribucion_entidad WHERE ad_entity_id = %s", (kw,)
            ).fetchone()
            is None
        )
        motivo = conn.execute(
            "SELECT motivo FROM v_contribucion_cobertura WHERE ad_entity_id = %s", (kw,)
        ).fetchone()
        assert motivo is not None and motivo[0] == "sin_mezcla_ledger"


def test_c2_venta_vigente_cero_da_sin_mezcla_ledger():
    """Si la unica venta quedo ausente del libro, la venta vigente es cero:
    el grupo no tiene peso y sigue saliendo sin_mezcla_ledger."""
    with db_desde_template("orbit_c1_ventacero", autocommit=True) as (conn, _dsn):
        conn.execute("SET TIME ZONE 'UTC'")
        d_from, d_to = _ventana()
        dia = d_to - dt.timedelta(days=5)
        run = _run(conn)
        pid, lid = _producto(
            conn,
            run,
            "SKU-VCERO",
            "amazon_mx",
            "ASIN-VCERO",
            250,
            "MXN",
            40,
            d_from - dt.timedelta(days=1),
        )
        _cam, _ag, kw = _grupo(conn, "amazon_mx", "VCERO", lid)
        evento = _venta(conn, run, "amazon_mx", pid, dia, 100, 100, "S-VCERO")
        conn.execute(
            "INSERT INTO ledger_presencia_evento (ledger_event_id, estado, ingest_run_id)"
            " VALUES (%s, 'ausente', %s)",
            (evento, run),
        )
        _metrica(conn, run, kw, dia, 10, 100, 60)
        assert (
            conn.execute(
                "SELECT 1 FROM v_contribucion_entidad WHERE ad_entity_id = %s", (kw,)
            ).fetchone()
            is None
        )
        motivo = conn.execute(
            "SELECT motivo FROM v_contribucion_cobertura WHERE ad_entity_id = %s", (kw,)
        ).fetchone()
        assert motivo is not None and motivo[0] == "sin_mezcla_ledger"


def test_c2_gasto_cubierto_contra_sql_aparte():
    """De dos campanas de MX, A (gasto 80) publica y B (gasto 20, producto sin
    costo) no. El gasto con cifra es 80/100 = 80 %; se comprueba con una
    consulta aparte sobre las tablas crudas."""
    with db_desde_template("orbit_c1_gasto", autocommit=True) as (conn, _dsn):
        conn.execute("SET TIME ZONE 'UTC'")
        d_from, d_to = _ventana()
        dia = d_to - dt.timedelta(days=5)
        run = _run(conn)

        pid_a, lid_a = _producto(
            conn,
            run,
            "SKU-GA",
            "amazon_mx",
            "ASIN-GA",
            250,
            "MXN",
            40,
            d_from - dt.timedelta(days=1),
        )
        pid_b, lid_b = _producto(conn, run, "SKU-GB", "amazon_mx", "ASIN-GB", 250, "MXN")
        _cam_a, _ag_a, kw_a = _grupo(conn, "amazon_mx", "GA", lid_a)
        _cam_b, _ag_b, kw_b = _grupo(conn, "amazon_mx", "GB", lid_b)
        _venta(conn, run, "amazon_mx", pid_a, dia, 100, 100, "S-GA")
        _venta(conn, run, "amazon_mx", pid_b, dia, 100, 100, "S-GB")
        _metrica(conn, run, kw_a, dia, 80, 100, 60)
        _metrica(conn, run, kw_b, dia, 20, 100, 60)

        publicadas = [r[0] for r in conn.execute("SELECT ad_entity_id FROM v_contribucion_entidad")]
        assert kw_a in publicadas
        assert kw_b not in publicadas

        # SQL aparte: gasto de las entidades con cifra sobre el gasto total de
        # las hojas de la ventana, sumado desde las tablas crudas.
        total, con_cifra = conn.execute(
            """
            WITH ventana AS (
                SELECT (now() AT TIME ZONE 'UTC')::date - 15 - 89 AS d_from,
                       (now() AT TIME ZONE 'UTC')::date - 15 AS d_to
            ), hojas AS (
                SELECT m.ad_entity_id, sum(m.cost::numeric) AS gasto
                  FROM v_metric_mature m
                  JOIN ad_entity e ON e.id = m.ad_entity_id
                  CROSS JOIN ventana v
                 WHERE e.platform = 'amazon_mx'::platform
                   AND e.kind IN ('keyword', 'product_target')
                   AND m.metric_date BETWEEN v.d_from AND v.d_to
                 GROUP BY m.ad_entity_id
            )
            SELECT sum(gasto),
                   sum(gasto) FILTER (
                       WHERE ad_entity_id IN (SELECT ad_entity_id FROM v_contribucion_entidad)
                   )
              FROM hojas
            """
        ).fetchone()
        assert total == Decimal("100.0000") or total == Decimal("100")
        assert con_cifra == Decimal("80.0000") or con_cifra == Decimal("80")
        assert Decimal(con_cifra) / Decimal(total) == Decimal("0.8")


# ---------------------------------------------------------------------------
# 0119: sonda, permisos y reversa byte a byte
# ---------------------------------------------------------------------------


def _sql(ruta: Path) -> str:
    assert ruta.exists(), f"falta la migracion {ruta.name}"
    return ruta.read_text(encoding="utf-8")


def _sonda() -> str:
    for linea in _sql(IDA).splitlines()[:10]:
        if linea.startswith("-- sonda-aplicada:"):
            return linea.split("-- sonda-aplicada:", 1)[1].strip().rstrip(";")
    raise AssertionError("0119 sin cabecera '-- sonda-aplicada:'")


def _sonda_da(conn) -> bool:
    return conn.execute(_sonda()).fetchone() == (True,)


def _foto(conn, vistas) -> dict:
    from psycopg.rows import dict_row

    foto = {}
    for vista in vistas:
        oid = conn.execute("SELECT to_regclass(%s)::oid", (f"public.{vista}",)).fetchone()[0]
        if oid is None:
            foto[vista] = None
            continue
        with conn.cursor(row_factory=dict_row) as cur:
            col = cur.execute(
                "SELECT attname, format_type(atttypid, atttypmod) AS tipo FROM pg_attribute"
                " WHERE attrelid = %s AND attnum > 0 AND NOT attisdropped ORDER BY attnum",
                (oid,),
            ).fetchall()
        definicion = conn.execute("SELECT pg_get_viewdef(%s::oid, true)", (oid,)).fetchone()[0]
        comentario = conn.execute("SELECT obj_description(%s::oid, 'pg_class')", (oid,)).fetchone()[
            0
        ]
        permisos = []
        for rol in ROLES:
            for priv in ("SELECT", "INSERT", "UPDATE", "DELETE"):
                ok = conn.execute(
                    "SELECT coalesce(has_table_privilege(%s, %s::oid, %s), false)",
                    (rol, oid, priv),
                ).fetchone()[0]
                permisos.append((rol, priv, ok))
        foto[vista] = (
            definicion,
            comentario,
            tuple((r["attname"], r["tipo"]) for r in col),
            tuple(permisos),
        )
    return foto


@contextlib.contextmanager
def _db_sin_0119(prefijo: str):
    nombre = f"{prefijo}_{socket.gethostname().lower().replace('-', '_')}_{os.getpid()}"
    base = dsn_base()
    admin = psycopg.connect(base, autocommit=True)
    conn = None
    try:
        admin.execute(
            pgsql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(pgsql.Identifier(nombre))
        )
        admin.execute(pgsql.SQL("CREATE DATABASE {}").format(pgsql.Identifier(nombre)))
        conn = psycopg.connect(base.rsplit("/", 1)[0] + f"/{nombre}", autocommit=True)
        conn.execute("SET TIME ZONE 'UTC'")
        for ruta in migraciones_canonicas():
            if ruta.name.startswith("0119_"):
                continue
            conn.execute(ruta.read_text(encoding="utf-8"))
        yield conn
    finally:
        with contextlib.suppress(Exception):
            conn.close()
        admin.execute(
            pgsql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(pgsql.Identifier(nombre))
        )
        admin.close()


def test_0119_ida_reversa_ida_deja_las_vistas_byte_a_byte():
    vistas = ("v_contribucion_entidad", "v_contribucion_cobertura", "v_contribucion_base")
    with _db_sin_0119("orbit_c1_ciclo") as conn:
        assert not _sonda_da(conn)
        antes = _foto(conn, vistas)
        assert antes["v_contribucion_base"] is None
        assert antes["v_contribucion_entidad"] is not None
        assert "v_ledger_vigente" in antes["v_contribucion_entidad"][0]

        conn.execute(_sql(IDA))
        assert _sonda_da(conn)
        despues = _foto(conn, vistas)
        assert despues["v_contribucion_base"] is not None
        assert "v_contribucion_base" in despues["v_contribucion_entidad"][0]
        assert "v_contribucion_base" in despues["v_contribucion_cobertura"][0]
        # Mismos nombres, orden y tipos de columna que ya publicaba cada vista.
        for vista in ("v_contribucion_entidad", "v_contribucion_cobertura"):
            assert despues[vista][2] == antes[vista][2], f"cambiaron las columnas de {vista}"
            assert despues[vista][3] == antes[vista][3], f"cambiaron los permisos de {vista}"
        for rol in ROLES:
            assert (
                conn.execute(
                    "SELECT has_table_privilege(%s, 'public.v_contribucion_base', 'SELECT')",
                    (rol,),
                ).fetchone()[0]
                is True
            )

        # La guarda de ida hace la 0119 no re-ejecutable.
        with pytest.raises(psycopg.errors.RaiseException, match="0119"):
            conn.execute(_sql(IDA))

        conn.execute(_sql(REVERSA))
        assert not _sonda_da(conn)
        revertido = _foto(conn, vistas)
        assert revertido["v_contribucion_base"] is None
        for vista in ("v_contribucion_entidad", "v_contribucion_cobertura"):
            assert revertido[vista] == antes[vista], (
                f"{vista} no quedo byte a byte igual tras la reversa"
            )

        conn.execute(_sql(IDA))
        assert _sonda_da(conn)
        assert _foto(conn, vistas) == despues, "ida, reversa e ida dejan las vistas iguales"
