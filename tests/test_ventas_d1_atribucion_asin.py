"""VENTAS 01 D.1: la publicacion vendida sale del ASIN.

Por la entrada real de la ingesta (`sync_ledger`) contra PostgreSQL con el
esquema canonico: la venta de Amazon se atribuye a la publicacion de su ASIN
(misma busqueda que fija `product_id`), la que ya estaba mal escrita se
corrige y deja su auditoria en `ledger_reatribucion`, y la segunda corrida no
escribe. La migracion 0120 acota el UPDATE de `ledger_event_atribucion` y sus
permisos; su reversa conserva las correcciones y la auditoria.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from psycopg import errors
from test_schema import _postgres_obligatorio_ausente

import app.ledger as ledger
from app.ledger import sync_ledger
from tests.helpers.pg import db_desde_template

RAIZ = Path(__file__).resolve().parents[1]
_IDA = RAIZ / "migrations" / "0120_ventas_d1_atribucion_asin.sql"
_REVERSA = RAIZ / "migrations" / "0120_reversa_ventas_d1_atribucion_asin.sql"

_skip_db = pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable ORBIT_TEST_DSN/localhost:5432",
)

_DDL = """
CREATE TABLE ledger_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT,
    platform TEXT,
    account TEXT,
    order_id TEXT,
    external_ref TEXT,
    event_type TEXT,
    fee_category TEXT,
    expense_category TEXT,
    sku TEXT,
    quantity INTEGER,
    amount REAL,
    currency TEXT,
    event_date TEXT,
    source_import_id INTEGER,
    cogs_at_sale REAL,
    raw_payload TEXT,
    dedupe_key TEXT
);
"""


def _snap(ruta: Path, filas: list[dict]) -> Path:
    con = sqlite3.connect(ruta)
    con.executescript(_DDL)
    for fila in filas:
        carga: dict = {"QuantityShipped": fila.get("cantidad", 1)}
        if fila.get("asin") is not None:
            carga["ASIN"] = fila["asin"]
        con.execute(
            "INSERT INTO ledger_events ("
            " platform, order_id, event_type, fee_category, sku, quantity,"
            " amount, currency, event_date, cogs_at_sale, raw_payload, dedupe_key"
            ") VALUES (?, ?, 'sale_gross', NULL, 'SKU-D1', ?, 116.0, 'MXN',"
            " '2026-12-01 10:00:00', NULL, ?, ?)",
            (
                fila.get("origen", "amazon"),
                fila["orden"],
                fila.get("cantidad", 1),
                json.dumps(carga),
                fila["dedupe"],
            ),
        )
    con.commit()
    con.close()
    return ruta


def _producto(conn, sku: str) -> int:
    return conn.execute(
        "INSERT INTO product (odoo_sku, name) VALUES (%s, 'Producto D.1') RETURNING id", (sku,)
    ).fetchone()[0]


def _listing(conn, pid: int, *, ext: str, plataforma: str = "amazon_mx", sku: str = "SKU-D1"):
    return conn.execute(
        "INSERT INTO listing (product_id, platform, external_id, seller_sku)"
        " VALUES (%s, %s, %s, %s) RETURNING id",
        (pid, plataforma, ext, sku),
    ).fetchone()[0]


def _run(conn) -> int:
    return conn.execute(
        "INSERT INTO ingest_run (source) VALUES ('accounting_ledger_events') RETURNING id"
    ).fetchone()[0]


def _venta_ingerida(
    conn, *, orden: str, producto: int, dedupe: str, run: int, plataforma: str = "amazon_mx"
) -> int:
    """Venta que ya esta en el libro, como la dejo una ingesta anterior."""
    return conn.execute(
        "INSERT INTO ledger_event (platform, kind, event_date, order_id, product_id,"
        " quantity, amount, amount_currency, source_event_id, ingest_run_id)"
        " VALUES (%s, 'sale', '2026-12-01', %s, %s, 1, 116.00, 'MXN', %s, %s) RETURNING id",
        (plataforma, orden, producto, dedupe, run),
    ).fetchone()[0]


def _atribucion_previa(
    conn, *, eid: int, plataforma: str, listing_id: int, resuelto: str, run: int
) -> None:
    """Fila de atribucion que dejo la regla vieja (canal del pedido, SKU...)."""
    conn.execute(
        "INSERT INTO ledger_event_atribucion"
        " (ledger_event_id, platform, listing_id, variante_ext, resuelto_por, ingest_run_id)"
        " VALUES (%s, %s, %s, NULL, %s, %s)",
        (eid, plataforma, listing_id, resuelto, run),
    )


def _atribuciones(conn) -> list[tuple]:
    return conn.execute(
        "SELECT listing_id, variante_ext, resuelto_por FROM ledger_event_atribucion ORDER BY 1"
    ).fetchall()


def _auditoria(conn) -> list[tuple]:
    return conn.execute(
        "SELECT ledger_event_id, product_antes, product_despues, listing_antes,"
        " listing_despues FROM ledger_reatribucion ORDER BY id"
    ).fetchall()


def _ultimo_run(conn) -> tuple:
    return conn.execute(
        "SELECT ok, skip_reason FROM ingest_run"
        " WHERE source = 'accounting_ledger_events' ORDER BY id DESC LIMIT 1"
    ).fetchone()


def _mal_asignada(conn, *, prefijo: str) -> tuple[int, int, int, int]:
    """Producto con dos publicaciones y una venta ya escrita en la equivocada.

    Devuelve (eid, publicacion_correcta, publicacion_vieja, run).
    """
    pid = _producto(conn, f"SKU-{prefijo}")
    buena = _listing(conn, pid, ext=f"B0{prefijo}A0001", sku=f"SKU-{prefijo}-1")
    mala = _listing(conn, pid, ext=f"B0{prefijo}A0002", sku=f"SKU-{prefijo}-2")
    run = _run(conn)
    eid = _venta_ingerida(
        conn, orden=f"702-{prefijo}", producto=pid, dedupe=f"d1|{prefijo}", run=run
    )
    _atribucion_previa(
        conn, eid=eid, plataforma="amazon_mx", listing_id=mala, resuelto="canal_orden", run=run
    )
    return eid, buena, mala, run


@_skip_db
def test_producto_con_dos_publicaciones_se_asigna_por_asin(tmp_path):
    """La publicacion sale del ASIN de la venta, sin canal del pedido ni
    inventario: dos publicaciones del mismo producto no confunden nada."""
    with db_desde_template("orbit_d1_asin", autocommit=True) as (conn, _dsn):
        pid = _producto(conn, "SKU-D1-DOBLE")
        uno = _listing(conn, pid, ext="B0D1ASIN001", sku="SKU-D1-UNO")
        dos = _listing(conn, pid, ext="B0D1ASIN002", sku="SKU-D1-DOS")
        snap = _snap(
            tmp_path / "led.db",
            [
                {"orden": "702-d1-1", "asin": "B0D1ASIN001", "dedupe": "d1|1"},
                {"orden": "702-d1-2", "asin": "B0D1ASIN002", "dedupe": "d1|2"},
            ],
        )

        r = sync_ledger(conn, snap)

        assert r.ok and r.rows_written == 2
        assert "venta_sin_atribuir" not in (r.skip_reason or "")
        assert sorted(_atribuciones(conn)) == [(uno, None, "asin"), (dos, None, "asin")]


@_skip_db
def test_amazon_us_tambien_sale_del_asin_y_se_corrige(tmp_path):
    """El otro mercado de Amazon es igual: publicacion por ASIN y correccion
    con auditoria cuando la fila escrita apunta a otra."""
    with db_desde_template("orbit_d1_us", autocommit=True) as (conn, _dsn):
        pid = _producto(conn, "SKU-D1-US")
        buena = _listing(conn, pid, ext="B0D1USA0001", plataforma="amazon_us")
        mala = _listing(conn, pid, ext="B0D1USA0002", plataforma="amazon_us")
        run = _run(conn)
        eid = _venta_ingerida(
            conn,
            orden="702-D1US",
            producto=pid,
            dedupe="d1|US",
            run=run,
            plataforma="amazon_us",
        )
        _atribucion_previa(
            conn, eid=eid, plataforma="amazon_us", listing_id=mala, resuelto="canal_orden", run=run
        )
        snap = _snap(
            tmp_path / "led.db",
            [
                {
                    "orden": "702-D1US",
                    "asin": "B0D1USA0001",
                    "dedupe": "d1|US",
                    "origen": "amazon_us",
                }
            ],
        )

        r = sync_ledger(conn, snap)

        assert r.ok
        assert _atribuciones(conn) == [(buena, None, "asin")]
        assert _auditoria(conn) == [(eid, None, None, mala, buena)]


@_skip_db
def test_venta_ya_ingerida_sin_fila_se_llena_en_la_siguiente_corrida(tmp_path):
    """La venta que se quedo sin fila (su ASIN no estaba en listing) se
    atribuye sola cuando llega la publicacion: la ingesta recorre la fuente
    completa."""
    with db_desde_template("orbit_d1_llena", autocommit=True) as (conn, _dsn):
        pid = _producto(conn, "SKU-D1-LLENA")
        snap = _snap(
            tmp_path / "led.db",
            [{"orden": "702-D1LL", "asin": "B0D1LLENA001", "dedupe": "d1|LLENA"}],
        )
        r1 = sync_ledger(conn, snap)
        assert _atribuciones(conn) == []
        assert "venta_sin_atribuir" in (r1.skip_reason or "")

        lid = _listing(conn, pid, ext="B0D1LLENA001", sku="SKU-D1-LLENA-1")
        r2 = sync_ledger(conn, snap)

        assert r2.ok and r2.rows_written == 0
        assert _atribuciones(conn) == [(lid, None, "asin")]
        assert "venta_sin_atribuir" not in (r2.skip_reason or "")


@_skip_db
def test_venta_mal_asignada_se_corrige_con_auditoria(tmp_path):
    """La fila ya escrita con otra publicacion se mueve a la de su ASIN y el
    trigger deja la publicacion anterior en ledger_reatribucion."""
    with db_desde_template("orbit_d1_corr", autocommit=True) as (conn, _dsn):
        eid, buena, mala, run = _mal_asignada(conn, prefijo="D1CORR")
        snap = _snap(
            tmp_path / "led.db",
            [{"orden": "702-D1CORR", "asin": "B0D1CORRA0001", "dedupe": "d1|D1CORR"}],
        )

        r = sync_ledger(conn, snap)

        assert r.ok
        assert _atribuciones(conn) == [(buena, None, "asin")]
        assert _auditoria(conn) == [(eid, None, None, mala, buena)]
        assert (
            conn.execute(
                "SELECT ingest_run_id FROM ledger_reatribucion WHERE ledger_event_id = %s", (eid,)
            ).fetchone()[0]
            == r.run_id
        )
        assert run != r.run_id


@_skip_db
def test_segunda_corrida_no_escribe_nada(tmp_path):
    """Corregida la publicacion, la siguiente corrida ni toca la fila ni deja
    otra auditoria; y la fila que ya tiene la publicacion correcta no se
    reescribe aunque su resuelto_por sea viejo."""
    with db_desde_template("orbit_d1_dos", autocommit=True) as (conn, _dsn):
        eid, buena, mala, _run_vieja = _mal_asignada(conn, prefijo="D1DOS")
        pid = _producto(conn, "SKU-D1VIEJA")
        lid = _listing(conn, pid, ext="B0D1VIEJA001", sku="SKU-D1VIEJA-1")
        run = _run(conn)
        eid_vieja = _venta_ingerida(
            conn, orden="702-D1VIEJA", producto=pid, dedupe="d1|D1VIEJA", run=run
        )
        _atribucion_previa(
            conn, eid=eid_vieja, plataforma="amazon_mx", listing_id=lid, resuelto="sku", run=run
        )
        snap = _snap(
            tmp_path / "led.db",
            [
                {"orden": "702-D1DOS", "asin": "B0D1DOSA0001", "dedupe": "d1|D1DOS"},
                {"orden": "702-D1VIEJA", "asin": "B0D1VIEJA001", "dedupe": "d1|D1VIEJA"},
            ],
        )

        sync_ledger(conn, snap)
        assert _auditoria(conn) == [(eid, None, None, mala, buena)]
        r2 = sync_ledger(conn, snap)

        assert r2.ok and r2.rows_written == 0
        assert _auditoria(conn) == [(eid, None, None, mala, buena)]
        assert sorted(_atribuciones(conn)) == [(buena, None, "asin"), (lid, None, "sku")]


@_skip_db
def test_sin_asin_o_asin_sin_publicacion_quedan_sin_fila_y_se_cuentan(tmp_path):
    """Solo Amazon: sin ASIN, o con un ASIN que no esta en listing, no se
    escribe fila y se cuenta en venta_sin_atribuir, como hoy."""
    with db_desde_template("orbit_d1_huecos", autocommit=True) as (conn, _dsn):
        pid = _producto(conn, "SKU-D1-HUECO")
        lid = _listing(conn, pid, ext="B0D1HUECO001", sku="SKU-D1-HUECO-1")
        snap = _snap(
            tmp_path / "led.db",
            [
                {"orden": "702-d1-sinasin", "asin": None, "dedupe": "d1|sin"},
                {"orden": "702-d1-falta", "asin": "B0D1FALTA99", "dedupe": "d1|falta"},
                {"orden": "702-d1-bien", "asin": "B0D1HUECO001", "dedupe": "d1|bien"},
            ],
        )

        r = sync_ledger(conn, snap)

        assert _atribuciones(conn) == [(lid, None, "asin")]
        assert (r.ventas_sin_asin, r.sin_listing_para_asin) == (1, 1)
        assert "2x venta_sin_atribuir" in (r.skip_reason or "")


@_skip_db
def test_corte_a_la_mitad_no_deja_la_correccion_ni_su_auditoria(tmp_path, monkeypatch):
    """La correccion vive en la transaccion de la ingesta: si se corta despues
    de corregir, no queda ni la fila movida ni la auditoria; el reintento
    completa."""
    with db_desde_template("orbit_d1_corte", autocommit=True) as (conn, _dsn):
        eid, buena, mala, _run = _mal_asignada(conn, prefijo="D1CORTE")
        snap = _snap(
            tmp_path / "led.db",
            [{"orden": "702-D1CORTE", "asin": "B0D1CORTEA0001", "dedupe": "d1|D1CORTE"}],
        )
        original = ledger._reatribuir_ventas
        llamadas = {"n": 0}

        def revienta(*args, **kwargs):
            llamadas["n"] += 1
            if llamadas["n"] == 1:
                raise RuntimeError("corte a la mitad")
            return original(*args, **kwargs)

        monkeypatch.setattr(ledger, "_reatribuir_ventas", revienta)
        with pytest.raises(RuntimeError, match="corte a la mitad"):
            sync_ledger(conn, snap)

        assert _atribuciones(conn) == [(mala, None, "canal_orden")]
        assert _auditoria(conn) == []
        ok, motivo = _ultimo_run(conn)
        assert ok is False and "corte a la mitad" in (motivo or "")

        r = sync_ledger(conn, snap)
        assert r.ok
        assert _atribuciones(conn) == [(buena, None, "asin")]
        assert _auditoria(conn) == [(eid, None, None, mala, buena)]


@_skip_db
def test_disparador_solo_admite_listing_y_resuelto_por_asin():
    """El candado de ledger_event_atribucion: rechaza borrar, cambiar otra
    columna, mover a una venta que no es de Amazon y un UPDATE que no venga
    del ASIN (resuelto_por <> 'asin' o sin mover la publicacion). Lo admitido
    deja siempre su fila de auditoria con el valor anterior."""
    with db_desde_template("orbit_d1_trg", autocommit=True) as (conn, _dsn):
        pid = _producto(conn, "SKU-D1-TRG")
        uno = _listing(conn, pid, ext="B0D1TRG0001", sku="SKU-D1-TRG-1")
        dos = _listing(conn, pid, ext="B0D1TRG0002", sku="SKU-D1-TRG-2")
        meli = _listing(conn, pid, ext="MLM-D1-TRG", plataforma="meli", sku="SKU-D1-TRG-M")
        run = _run(conn)
        eid = _venta_ingerida(conn, orden="702-D1TRG", producto=pid, dedupe="d1|TRG", run=run)
        _atribucion_previa(
            conn, eid=eid, plataforma="amazon_mx", listing_id=uno, resuelto="sku", run=run
        )
        eid_meli = _venta_ingerida(
            conn, orden="702-D1TRG-M", producto=pid, dedupe="d1|TRG-M", run=run, plataforma="meli"
        )
        _atribucion_previa(
            conn,
            eid=eid_meli,
            plataforma="meli",
            listing_id=meli,
            resuelto="externo_unico",
            run=run,
        )

        with pytest.raises(errors.RestrictViolation):
            conn.execute(
                "UPDATE ledger_event_atribucion SET variante_ext = 'X' WHERE ledger_event_id = %s",
                (eid,),
            )
        with pytest.raises(errors.RestrictViolation):
            conn.execute(
                "UPDATE ledger_event_atribucion SET platform = 'amazon_us'"
                " WHERE ledger_event_id = %s",
                (eid,),
            )
        with pytest.raises(errors.RestrictViolation):
            conn.execute("DELETE FROM ledger_event_atribucion WHERE ledger_event_id = %s", (eid,))
        with pytest.raises(errors.RestrictViolation):
            conn.execute(
                "UPDATE ledger_event_atribucion SET listing_id = %s, resuelto_por = 'sku'"
                " WHERE ledger_event_id = %s",
                (dos, eid),
            )
        with pytest.raises(errors.RestrictViolation):
            conn.execute(
                "UPDATE ledger_event_atribucion SET resuelto_por = 'asin'"
                " WHERE ledger_event_id = %s",
                (eid,),
            )
        with pytest.raises(errors.RestrictViolation):
            conn.execute(
                "UPDATE ledger_event_atribucion SET listing_id = %s WHERE ledger_event_id = %s",
                (dos, eid),
            )
        with pytest.raises(errors.RestrictViolation):
            conn.execute(
                "UPDATE ledger_event_atribucion SET listing_id = %s, resuelto_por = 'asin'"
                " WHERE ledger_event_id = %s",
                (dos, eid_meli),
            )
        assert _auditoria(conn) == []

        conn.execute(
            "UPDATE ledger_event_atribucion SET listing_id = %s, resuelto_por = 'asin'"
            " WHERE ledger_event_id = %s",
            (dos, eid),
        )
        assert _auditoria(conn) == [(eid, None, None, uno, dos)]


@_skip_db
def test_permisos_de_ingesta_solo_en_las_dos_columnas_y_con_auditoria():
    """Con SET ROLE app_ingest (no superusuario): puede mover la publicacion
    con resuelto_por 'asin' y el trigger audita; no puede cambiar otra
    columna, borrar ni insertar la auditoria a mano."""
    with db_desde_template("orbit_d1_perm", autocommit=True) as (conn, _dsn):
        pid = _producto(conn, "SKU-D1-PERM")
        uno = _listing(conn, pid, ext="B0D1PERM0001", sku="SKU-D1-PERM-1")
        dos = _listing(conn, pid, ext="B0D1PERM0002", sku="SKU-D1-PERM-2")
        run = _run(conn)
        eid = _venta_ingerida(conn, orden="702-D1PERM", producto=pid, dedupe="d1|PERM", run=run)
        _atribucion_previa(
            conn, eid=eid, plataforma="amazon_mx", listing_id=uno, resuelto="sku", run=run
        )

        conn.execute("SET ROLE app_ingest")
        try:
            conn.execute("SELECT set_config('orbit.ingest_run_id', %s, false)", (str(run),))
            with pytest.raises(errors.InsufficientPrivilege):
                conn.execute(
                    "UPDATE ledger_event_atribucion SET variante_ext = 'X'"
                    " WHERE ledger_event_id = %s",
                    (eid,),
                )
            with pytest.raises(errors.InsufficientPrivilege):
                conn.execute(
                    "UPDATE ledger_event_atribucion SET platform = 'amazon_us'"
                    " WHERE ledger_event_id = %s",
                    (eid,),
                )
            with pytest.raises(errors.InsufficientPrivilege):
                conn.execute(
                    "DELETE FROM ledger_event_atribucion WHERE ledger_event_id = %s", (eid,)
                )
            with pytest.raises(errors.InsufficientPrivilege):
                conn.execute(
                    "INSERT INTO ledger_reatribucion"
                    " (ledger_event_id, listing_antes, listing_despues)"
                    " VALUES (%s, %s, %s)",
                    (eid, uno, dos),
                )
            conn.execute(
                "UPDATE ledger_event_atribucion SET listing_id = %s, resuelto_por = 'asin'"
                " WHERE ledger_event_id = %s",
                (dos, eid),
            )
        finally:
            conn.execute("RESET ROLE")

        assert _atribuciones(conn) == [(dos, None, "asin")]
        assert _auditoria(conn) == [(eid, None, None, uno, dos)]
        assert (
            conn.execute(
                "SELECT ingest_run_id FROM ledger_reatribucion WHERE ledger_event_id = %s", (eid,)
            ).fetchone()[0]
            == run
        )


@_skip_db
def test_app_ingest_con_tabla_temporal_no_asocia_la_funcion_ni_fabrica_auditoria():
    """La funcion del trigger es solo de su dueno: app_ingest no puede colgarla
    de una tabla temporal ni, por tanto, escribir filas en ledger_reatribucion
    sin mover la atribucion. La correccion por ASIN sigue por el trigger
    instalado."""
    with db_desde_template("orbit_d1_tmp", autocommit=True) as (conn, _dsn):
        eid, buena, mala, run = _mal_asignada(conn, prefijo="D1TMP")

        conn.execute("SET ROLE app_ingest")
        try:
            conn.execute("SELECT set_config('orbit.ingest_run_id', %s, false)", (str(run),))
            conn.execute(
                "CREATE TEMP TABLE copia_atribucion ("
                " ledger_event_id BIGINT, platform TEXT, listing_id BIGINT,"
                " resuelto_por TEXT, variante_ext TEXT, ingest_run_id BIGINT)"
            )
            conn.execute(
                "INSERT INTO copia_atribucion"
                " (ledger_event_id, platform, listing_id, resuelto_por)"
                " VALUES (%s, 'amazon_mx', %s, 'sku')",
                (eid, mala),
            )
            with pytest.raises(errors.InsufficientPrivilege):
                conn.execute(
                    "CREATE TRIGGER copia_se_reatribuye BEFORE UPDATE ON copia_atribucion"
                    " FOR EACH ROW EXECUTE FUNCTION public.ledger_atribucion_se_reatribuye()"
                )
            conn.execute(
                "UPDATE copia_atribucion SET listing_id = %s, resuelto_por = 'asin'"
                " WHERE ledger_event_id = %s",
                (buena, eid),
            )
            conn.execute(
                "UPDATE ledger_event_atribucion SET listing_id = %s, resuelto_por = 'asin'"
                " WHERE ledger_event_id = %s",
                (buena, eid),
            )
        finally:
            conn.execute("RESET ROLE")

        assert _atribuciones(conn) == [(buena, None, "asin")]
        assert _auditoria(conn) == [(eid, None, None, mala, buena)]


@_skip_db
def test_la_funcion_del_disparador_solo_dispara_en_ledger_event_atribucion():
    """Con EXECUTE de sobra (aqui el dueno de la base), en otra tabla TG_RELID la
    frena y no deja fila de auditoria."""
    with db_desde_template("orbit_d1_relid", autocommit=True) as (conn, _dsn):
        eid, buena, mala, run = _mal_asignada(conn, prefijo="D1REL")
        conn.execute("SELECT set_config('orbit.ingest_run_id', %s, false)", (str(run),))
        conn.execute(
            "CREATE TABLE copia_atribucion ("
            " ledger_event_id BIGINT, platform TEXT, listing_id BIGINT,"
            " resuelto_por TEXT, variante_ext TEXT, ingest_run_id BIGINT)"
        )
        conn.execute(
            "INSERT INTO copia_atribucion"
            " (ledger_event_id, platform, listing_id, resuelto_por)"
            " VALUES (%s, 'amazon_mx', %s, 'sku')",
            (eid, mala),
        )
        conn.execute(
            "CREATE TRIGGER copia_se_reatribuye BEFORE UPDATE ON copia_atribucion"
            " FOR EACH ROW EXECUTE FUNCTION public.ledger_atribucion_se_reatribuye()"
        )
        with pytest.raises(errors.RestrictViolation):
            conn.execute(
                "UPDATE copia_atribucion SET listing_id = %s, resuelto_por = 'asin'"
                " WHERE ledger_event_id = %s",
                (buena, eid),
            )
        assert _auditoria(conn) == []


@_skip_db
def test_reversa_conserva_correcciones_y_auditoria_y_se_vuelve_a_aplicar(tmp_path):
    """La reversa devuelve el candado append-only completo sin perder la
    correccion ni su auditoria; la sonda pasa de t a f y la ida se vuelve a
    aplicar."""
    ida = _IDA.read_text(encoding="utf-8")
    reversa = _REVERSA.read_text(encoding="utf-8")
    sonda = ida.splitlines()[0].removeprefix("-- sonda-aplicada: ")

    with db_desde_template("orbit_d1_rev", autocommit=True) as (conn, _dsn):
        eid, buena, mala, _run = _mal_asignada(conn, prefijo="D1REV")
        snap = _snap(
            tmp_path / "led.db",
            [{"orden": "702-D1REV", "asin": "B0D1REVA0001", "dedupe": "d1|D1REV"}],
        )
        sync_ledger(conn, snap)
        assert conn.execute(sonda).fetchone()[0] is True

        conn.execute(reversa)

        assert conn.execute(sonda).fetchone()[0] is False
        assert _atribuciones(conn) == [(buena, None, "asin")]
        assert _auditoria(conn) == [(eid, None, None, mala, buena)]
        with pytest.raises(errors.RestrictViolation):
            conn.execute(
                "UPDATE ledger_event_atribucion SET listing_id = %s, resuelto_por = 'asin'"
                " WHERE ledger_event_id = %s",
                (mala, eid),
            )
        with pytest.raises(errors.RestrictViolation):
            conn.execute("DELETE FROM ledger_event_atribucion WHERE ledger_event_id = %s", (eid,))

        conn.execute(ida)
        assert conn.execute(sonda).fetchone()[0] is True
        assert _auditoria(conn) == [(eid, None, None, mala, buena)]
        conn.execute(
            "UPDATE ledger_event_atribucion SET listing_id = %s, resuelto_por = 'asin'"
            " WHERE ledger_event_id = %s",
            (mala, eid),
        )
        assert _auditoria(conn) == [
            (eid, None, None, mala, buena),
            (eid, None, None, buena, mala),
        ]
