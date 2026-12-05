"""PROMOCIONES 01 P3: migracion 0109, su reversa y la vista `v_promo_vigente`.

(1) Aplica la 0109 sobre la cadena minima (catalogo MeLi de la 0054 + ingest_run)
    y comprueba tabla, vista, triggers y grants.
(2) Regla 4 y coherencia: un monto en la moneda equivocada y un precio
    promocional fuera de `activa`/`pendiente` se rechazan.
(3) Append-only: UPDATE, DELETE y TRUNCATE se niegan.
(4) La vista toma SOLO la ultima corrida `ok`, ignora las fallidas, no muestra
    ofertas con `fin` pasado y una corrida ok con cero filas limpia la foto.
(5) La reversa vuelve atras sin datos y se niega con un mensaje claro si hay
    filas.
"""

from __future__ import annotations

import itertools
import os
import socket
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import psycopg
import pytest
from psycopg.types.json import Jsonb
from test_schema import _postgres_obligatorio_ausente

RAIZ = Path(__file__).resolve().parents[1]

# Cadena minima con `ingest_run`, `platform`, `prohibir_mutacion()` y el
# catalogo de MeLi del que sale el universo activo (0054).
ORDEN = (
    "0001_initial.sql",
    "0028_estimacion_venta.sql",
    "0033_ingest_run_llamadas.sql",
    "0035_spapi_listings_inventario.sql",
    "0036_ingest_run_platform.sql",
    "0039_precio.sql",
    "0047_familias.sql",
    "0053_precio02_canal_meli.sql",
    "0054_precio02_base.sql",
)

AHORA = datetime(2026, 12, 4, 12, 58, 0, tzinfo=UTC)

_skip_sin_pg = pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)

_CONTADOR = itertools.count()


def _dsn_base() -> str:
    return os.environ.get("ORBIT_TEST_DSN", "postgresql://orbit:orbit@localhost:5432/postgres")


def _dsn_de_db(dsn_base: str, db: str) -> str:
    partes = urlsplit(dsn_base)
    return urlunsplit((partes.scheme, partes.netloc, "/" + db, partes.query, partes.fragment))


def _sql(nombre: str) -> str:
    return (RAIZ / "migrations" / nombre).read_text(encoding="utf-8")


@contextmanager
def _db(*, aplicada: bool = True):
    from psycopg import sql as pgsql

    dsn = _dsn_base()
    db = f"promos01p3_{socket.gethostname().lower()}_{os.getpid()}_{next(_CONTADOR)}"
    admin = psycopg.connect(dsn, autocommit=True)
    conn = None
    try:
        admin.execute(pgsql.SQL("CREATE DATABASE {}").format(pgsql.Identifier(db)))
        conn = psycopg.connect(_dsn_de_db(dsn, db), autocommit=True)
        conn.execute("SET TIME ZONE 'UTC'")
        for nombre in ORDEN:
            conn.execute(_sql(nombre))
        if aplicada:
            conn.execute(_sql("0109_promociones01.sql"))
        yield conn
    finally:
        if conn is not None:
            conn.close()
        admin.execute(
            pgsql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(pgsql.Identifier(db))
        )
        admin.close()


def _corrida(
    conn,
    *,
    ok: bool = True,
    source: str = "promos_meli",
    platform: str | None = "meli",
    finished_at: datetime | None = None,
    started_at: datetime | None = None,
) -> int:
    fila = conn.execute(
        "INSERT INTO ingest_run (source, platform, started_at, finished_at, ok)"
        " VALUES (%s, %s, %s, %s, %s) RETURNING id",
        (
            source,
            platform,
            started_at or AHORA - timedelta(minutes=4),
            (finished_at or AHORA) if ok else None,
            ok,
        ),
    ).fetchone()
    return int(fila[0])


def _fila(conn, run_id: int, **cambios) -> None:
    valores = {
        "ingest_run_id": run_id,
        "platform": "meli",
        "fuente": "por_promocion",
        "promo_ref": "P-MLM1",
        "clave_oferta": "",
        "tipo": "DEAL",
        "es_invitacion": True,
        "nombre": "Descuentos Navideños",
        "inicio": None,
        "fin": None,
        "limite_aceptar": None,
        "externo": "MLM1",
        "listing_id": None,
        "estado": "candidata",
        "moneda": "MXN",
        "precio_lista": "1189.0000",
        "precio_promo": None,
        "precio_min": "1129.5400",
        "precio_max": "951.2000",
        "precio_sugerido": "980.0000",
        "descuento_pct": None,
        "descuento_monto": None,
        "cargo_promocion": None,
        "paga": "vendedor",
        "plataforma_pct": None,
        "vendedor_pct": None,
        "stock_min": 1,
        "stock_max": 5,
        "ref_plataforma": None,
        "crudo": Jsonb({}),
        "observed_at": AHORA,
    }
    valores.update(cambios)
    columnas = ", ".join(valores)
    marcadores = ", ".join(["%s"] * len(valores))
    conn.execute(
        f"INSERT INTO promo_observacion ({columnas}) VALUES ({marcadores})",
        tuple(valores.values()),
    )


def _columnas(conn, tabla: str) -> set[str]:
    return {
        fila[0]
        for fila in conn.execute(
            "SELECT column_name FROM information_schema.columns"
            " WHERE table_schema = 'public' AND table_name = %s",
            (tabla,),
        ).fetchall()
    }


@_skip_sin_pg
def test_0109_crea_la_tabla_con_las_columnas_del_diseno():
    with _db() as conn:
        columnas = _columnas(conn, "promo_observacion")
    assert {
        "ingest_run_id",
        "platform",
        "fuente",
        "promo_ref",
        "clave_oferta",
        "tipo",
        "es_invitacion",
        "nombre",
        "inicio",
        "fin",
        "limite_aceptar",
        "externo",
        "listing_id",
        "estado",
        "moneda",
        "precio_lista",
        "precio_promo",
        "precio_min",
        "precio_max",
        "precio_sugerido",
        "descuento_pct",
        "descuento_monto",
        "cargo_promocion",
        "paga",
        "plataforma_pct",
        "vendedor_pct",
        "stock_min",
        "stock_max",
        "ref_plataforma",
        "crudo",
        "observed_at",
    } <= columnas


@_skip_sin_pg
def test_0109_crea_la_vista_y_los_triggers_append_only():
    with _db() as conn:
        assert conn.execute("SELECT to_regclass('public.v_promo_vigente')").fetchone()[0]
        triggers = {
            fila[0]
            for fila in conn.execute(
                "SELECT tgname FROM pg_trigger WHERE tgrelid = 'public.promo_observacion'::regclass"
                " AND NOT tgisinternal"
            )
        }
        # El de TRUNCATE va en sentencia aparte (Regla 5).
        assert {
            "promo_observacion_append_only",
            "promo_observacion_append_only_truncate",
        } <= triggers


@_skip_sin_pg
def test_0109_conserva_los_grants_minimos():
    with _db() as conn:
        assert conn.execute(
            "SELECT has_table_privilege('app_ingest', 'promo_observacion', 'INSERT')"
        ).fetchone()[0]
        assert conn.execute(
            "SELECT has_table_privilege('app_read', 'promo_observacion', 'SELECT')"
        ).fetchone()[0]
        assert conn.execute(
            "SELECT has_table_privilege('app_decide', 'promo_observacion', 'SELECT')"
        ).fetchone()[0]
        assert conn.execute(
            "SELECT has_table_privilege('app_read', 'v_promo_vigente', 'SELECT')"
        ).fetchone()[0]
        for rol, privilegio in (
            ("app_read", "INSERT"),
            ("app_decide", "INSERT"),
            ("app_ingest", "UPDATE"),
            ("app_ingest", "DELETE"),
        ):
            assert (
                conn.execute(
                    "SELECT has_table_privilege(%s, 'promo_observacion', %s)",
                    (rol, privilegio),
                ).fetchone()[0]
                is False
            )


@_skip_sin_pg
def test_monto_en_la_moneda_equivocada_se_rechaza():
    with _db() as conn:
        run = _corrida(conn, platform="amazon_us", source="promos_amazon_us")
        with pytest.raises(psycopg.errors.CheckViolation, match="moneda_de_la_plataforma"):
            _fila(
                conn,
                run,
                platform="amazon_us",
                fuente="amazon_listings",
                moneda="MXN",
            )


@_skip_sin_pg
def test_precio_promocional_solo_en_activa_o_pendiente():
    with _db() as conn:
        run = _corrida(conn)
        with pytest.raises(psycopg.errors.CheckViolation, match="promo_solo_viva"):
            _fila(conn, run, estado="candidata", precio_promo="980.0000")
        _fila(conn, run, estado="activa", precio_promo="980.0000")


@_skip_sin_pg
def test_append_only_rechaza_update_delete_y_truncate():
    with _db() as conn:
        run = _corrida(conn)
        _fila(conn, run)
        for sentencia in (
            "UPDATE promo_observacion SET estado = 'activa'",
            "DELETE FROM promo_observacion",
            "TRUNCATE promo_observacion",
        ):
            with pytest.raises(psycopg.errors.RestrictViolation):
                conn.execute(sentencia)


@_skip_sin_pg
def test_vista_toma_solo_la_ultima_corrida_ok():
    with _db() as conn:
        vieja = _corrida(conn, finished_at=AHORA - timedelta(days=1))
        _fila(conn, vieja, externo="MLM1", promo_ref="P-VIEJA")
        fallida = _corrida(conn, ok=False)
        _fila(conn, fallida, externo="MLM2", promo_ref="P-FALLIDA")
        nueva = _corrida(conn, finished_at=AHORA)
        _fila(conn, nueva, externo="MLM3", promo_ref="P-NUEVA")
        filas = conn.execute(
            "SELECT promo_ref, externo, corrida_terminada_en FROM v_promo_vigente"
        ).fetchall()
    assert [f[0] for f in filas] == ["P-NUEVA"]
    assert filas[0][1] == "MLM3"


@_skip_sin_pg
def test_vista_ignora_ofertas_con_fin_pasado():
    with _db() as conn:
        ahora_real = conn.execute("SELECT now()").fetchone()[0]
        run = _corrida(conn)
        _fila(
            conn,
            run,
            externo="MLM1",
            promo_ref="P-VENCIDA",
            fin=ahora_real - timedelta(hours=1),
        )
        _fila(
            conn,
            run,
            externo="MLM2",
            promo_ref="P-VIVA",
            fin=ahora_real + timedelta(days=1),
        )
        _fila(conn, run, externo="MLM3", promo_ref="P-SIN-FIN", fin=None)
        refs = {
            fila[0] for fila in conn.execute("SELECT promo_ref FROM v_promo_vigente").fetchall()
        }
    assert refs == {"P-VIVA", "P-SIN-FIN"}


@_skip_sin_pg
def test_corrida_ok_con_cero_filas_limpia_la_vista():
    with _db() as conn:
        vieja = _corrida(conn, finished_at=AHORA - timedelta(hours=1))
        _fila(conn, vieja)
        _corrida(conn, finished_at=AHORA)  # ok, sin filas observadas
        total = conn.execute("SELECT count(*) FROM v_promo_vigente").fetchone()[0]
    assert total == 0


@_skip_sin_pg
def test_la_vista_no_mezcla_plataformas():
    with _db() as conn:
        meli = _corrida(conn, finished_at=AHORA - timedelta(hours=2))
        _fila(conn, meli, platform="meli", externo="MLM1")
        amazon = _corrida(
            conn,
            source="promos_amazon_mx",
            platform="amazon_mx",
            finished_at=AHORA - timedelta(hours=1),
        )
        _fila(
            conn,
            amazon,
            platform="amazon_mx",
            fuente="amazon_listings",
            externo="SKU-1",
            promo_ref="PRICE-DISCOUNT",
        )
        por_plataforma = dict(
            conn.execute(
                "SELECT platform, count(*) FROM v_promo_vigente GROUP BY platform"
            ).fetchall()
        )
    assert por_plataforma == {"meli": 1, "amazon_mx": 1}


@_skip_sin_pg
def test_vista_ignora_corridas_que_no_son_de_promociones():
    # La ultima corrida ok se calcula UNA vez sobre las fuentes `promos_*`: una
    # corrida de catalogo con filas en la tabla no se cuela en la foto.
    with _db() as conn:
        run = _corrida(conn, source="meli_catalogo", platform="meli")
        _fila(conn, run)
        total = conn.execute("SELECT count(*) FROM v_promo_vigente").fetchone()[0]
    assert total == 0


@_skip_sin_pg
def test_vista_empareja_la_plataforma_con_la_fuente_de_su_corrida():
    # El join por (ingest_run_id, platform) evita que una fila con plataforma
    # distinta a la de su corrida aparezca como vigente.
    with _db() as conn:
        run = _corrida(conn, source="promos_meli", platform="meli")
        _fila(conn, run, platform="amazon_mx", fuente="amazon_listings", externo="SKU-1")
        total = conn.execute("SELECT count(*) FROM v_promo_vigente").fetchone()[0]
    assert total == 0


@_skip_sin_pg
def test_reversa_sin_datos_vuelve_atras():
    with _db() as conn:
        conn.execute(_sql("0109_reversa_promociones01.sql"))
        assert conn.execute("SELECT to_regclass('public.promo_observacion')").fetchone()[0] is None
        assert conn.execute("SELECT to_regclass('public.v_promo_vigente')").fetchone()[0] is None


@_skip_sin_pg
def test_reversa_con_datos_se_niega_con_mensaje_claro():
    with _db() as conn:
        run = _corrida(conn)
        _fila(conn, run)
        with pytest.raises(psycopg.errors.RestrictViolation) as excinfo:
            conn.execute(_sql("0109_reversa_promociones01.sql"))
        mensaje = str(excinfo.value)
        assert "reversa 0109" in mensaje
        assert "promo_observacion" in mensaje
        assert "revierte solo el codigo" in mensaje
        # La tabla sigue ahi: la reversa no dejo la base a medias.
        assert conn.execute("SELECT to_regclass('public.promo_observacion')").fetchone()[0]
