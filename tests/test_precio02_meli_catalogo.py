"""Catalogo diario de Mercado Libre (REPRICING 02 M.1).

Por publicacion activa: una fila en `listing` con el producto ancla (el
del primer miembro mapeado por SKU ascendente), sus filas de
`listing_miembro` cruzando el atributo `SELLER_SKU` contra
`product.odoo_sku` o un alias verificado, y una fila de `meli_publicacion_observation`. Sin red
real (cliente falso con la forma de la sonda M.0).
"""

from __future__ import annotations

import itertools
import os
import socket
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import httpx
import psycopg
import pytest
from test_schema import _postgres_obligatorio_ausente

from app.meli import catalogo
from app.meli.client import ClienteMeli, MeliCredentials, ReputacionError

RAIZ = Path(__file__).resolve().parents[1]

ORDEN_M1 = (
    "0001_initial.sql",
    "0028_estimacion_venta.sql",
    # PROMOCIONES 01 P1: la 0108 altera las dos observaciones.
    "0035_spapi_listings_inventario.sql",
    "0039_precio.sql",
    "0047_familias.sql",
    "0053_precio02_canal_meli.sql",
    "0054_precio02_base.sql",
    "0075_meli_sku_alias.sql",
    # PROMOCIONES 01 P1: la ingesta de catalogo escribe las columnas 0108.
    "0108_promociones01_lista.sql",
)

_skip_sin_pg = pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)

AHORA = datetime(2026, 10, 14, 11, 30, tzinfo=UTC)

_CONTADOR = itertools.count()


def _dsn_base() -> str:
    return os.environ.get("ORBIT_TEST_DSN", "postgresql://orbit:orbit@localhost:5432/postgres")


def _dsn_de_db(dsn_base: str, db: str) -> str:
    partes = urlsplit(dsn_base)
    return urlunsplit((partes.scheme, partes.netloc, "/" + db, partes.query, partes.fragment))


@contextmanager
def _db():
    from psycopg import sql as pgsql

    dsn = _dsn_base()
    db = f"precio02m1_{socket.gethostname().lower()}_{os.getpid()}_{next(_CONTADOR)}"
    admin = psycopg.connect(dsn, autocommit=True)
    conn = None
    try:
        admin.execute(pgsql.SQL("CREATE DATABASE {}").format(pgsql.Identifier(db)))
        conn = psycopg.connect(_dsn_de_db(dsn, db), autocommit=True)
        conn.execute("SET TIME ZONE 'UTC'")
        for nombre in ORDEN_M1:
            conn.execute((RAIZ / "migrations" / nombre).read_text(encoding="utf-8"))
        yield conn
    finally:
        if conn is not None:
            conn.close()
        admin.execute(
            pgsql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(pgsql.Identifier(db))
        )
        admin.close()


def _producto(conn, sku: str) -> int:
    return conn.execute(
        "INSERT INTO product (odoo_sku, name) VALUES (%s, %s) RETURNING id",
        (sku, f"Producto {sku}"),
    ).fetchone()[0]


def _variacion(
    var_id: int, sku: str | None, *, precio: float = 1989.0, stock: int | None = 5
) -> dict:
    return {
        "id": var_id,
        "price": precio,
        "available_quantity": stock,
        "attributes": ([{"id": "SELLER_SKU", "value_name": sku}] if sku is not None else []),
    }


def _item(
    item_id: str,
    *,
    estado: str = "active",
    precio: float | None = 1989.0,
    moneda: str | None = "MXN",
    stock_raiz: int | None = None,
    variaciones: list | None = None,
    sku_raiz: str | None = None,
    categoria: str = "MLM1440",
    tipo: str = "gold_pro",
    original_price: object = None,
) -> dict:
    return {
        "id": item_id,
        "status": estado,
        "site_id": "MLM",
        "category_id": categoria,
        "listing_type_id": tipo,
        "price": precio,
        "original_price": original_price,
        "currency_id": moneda,
        "available_quantity": stock_raiz,
        "shipping": {"mode": "me2"},
        "attributes": (
            [{"id": "SELLER_SKU", "value_name": sku_raiz}] if sku_raiz is not None else []
        ),
        "variations": variaciones if variaciones is not None else [],
    }


class _ClienteFalso:
    """`ClienteMeli` de mentiras: `get` + `items_seller`, sin red."""

    def __init__(
        self,
        items: dict[str, dict],
        *,
        visitas: int | None = 7,
        falla_items: frozenset = frozenset(),
        truncado: bool = False,
        seller_id: int = 7,
    ) -> None:
        self._items = items
        self._visitas = visitas
        self._falla = falla_items
        self._truncado = truncado
        self._seller = seller_id
        self.llamadas: list[tuple[str, dict | None]] = []

    def get(self, path: str, params: dict | None = None):
        self.llamadas.append((path, params))
        if path == "/users/me":
            return {"id": self._seller, "site_id": "MLM"}, AHORA
        if path.startswith("/users/") and path.endswith("/items/search"):
            ids = sorted(self._items)
            return {"results": ids, "paging": {"total": len(ids)}}, AHORA
        if path.endswith("/visits/time_window"):
            if self._visitas is None:
                raise ValueError("visitas caidas")
            return {"total_visits": self._visitas, "results": []}, AHORA
        if path.startswith("/items/"):
            item_id = path.removeprefix("/items/")
            if item_id in self._falla:
                raise ReputacionError(f"boom {item_id}")
            return dict(self._items[item_id]), AHORA
        raise AssertionError(f"ruta inesperada: {path}")

    def items_seller(self, seller_id: int, max_paginas: int = 50):
        assert seller_id == self._seller
        datos, _ = self.get(f"/users/{seller_id}/items/search", {"search_type": "scan"})
        return [str(i) for i in datos["results"]], self._truncado

    def close(self) -> None:
        pass


def _corre(conn, cliente, *, ahora: datetime = AHORA):
    return catalogo.sincronizar(conn, cliente, hoy=ahora.date(), ahora=ahora)


@_skip_sin_pg
def test_alias_legado_conserva_producto_set_costo_y_sku_al_reingerir():
    with _db() as conn:
        pid = _producto(conn, "COLLAR-PEZ-SET")
        conn.execute(
            "INSERT INTO sku_cost"
            " (product_id,cost_amount,cost_currency,includes_tax,valid_from)"
            " VALUES (%s,125.5000,'MXN',false,'2026-10-01')",
            (pid,),
        )
        conn.execute(
            "INSERT INTO meli_sku_alias (seller_sku,product_id,evidencia)"
            " VALUES ('PEZ-LEGADO',%s,'Fotos y BOM del SET verificadas')",
            (pid,),
        )
        lid = conn.execute(
            "INSERT INTO listing (product_id,platform,external_id,seller_sku)"
            " VALUES (%s,'meli','MLM1','PEZ-LEGADO') RETURNING id",
            (pid,),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO listing_miembro"
            " (listing_id,platform,variante_ext,seller_sku,product_id,activo,visto_at)"
            " VALUES (%s,'meli','101','PEZ-LEGADO',%s,true,%s)",
            (lid, pid, AHORA - timedelta(days=1)),
        )
        items = {
            "MLM1": _item(
                "MLM1",
                variaciones=[_variacion(101, "PEZ-LEGADO"), _variacion(102, "SIN-MAPA")],
            )
        }
        for ahora in (AHORA, AHORA + timedelta(hours=1)):
            resultado = _corre(conn, _ClienteFalso(items), ahora=ahora)
            assert resultado.ok
            assert conn.execute(
                "SELECT m.variante_ext,m.seller_sku,m.product_id,c.cost_amount,c.cost_currency"
                " FROM listing_miembro m LEFT JOIN sku_cost c ON c.product_id=m.product_id"
                " ORDER BY m.variante_ext"
            ).fetchall() == [
                ("101", "PEZ-LEGADO", pid, Decimal("125.5000"), "MXN"),
                ("102", "SIN-MAPA", None, None, None),
            ]
        assert conn.execute("SELECT count(*) FROM listing").fetchone()[0] == 1
        assert conn.execute("SELECT seller_sku FROM listing").fetchone()[0] == "PEZ-LEGADO"


@_skip_sin_pg
def test_alias_exige_identidad_evidencia_y_producto_validos():
    with _db() as conn:
        pid = _producto(conn, "COLLAR-PEZ-SET")
        for sku, producto, evidencia, error in (
            ("", pid, "Fotos", psycopg.errors.CheckViolation),
            (" PEZ ", pid, "Fotos", psycopg.errors.CheckViolation),
            ("PEZ", pid, " ", psycopg.errors.CheckViolation),
            ("PEZ", pid + 1000, "Fotos", psycopg.errors.ForeignKeyViolation),
        ):
            with pytest.raises(error), conn.transaction():
                conn.execute(
                    "INSERT INTO meli_sku_alias (seller_sku,product_id,evidencia)"
                    " VALUES (%s,%s,%s)",
                    (sku, producto, evidencia),
                )
        conn.execute(
            "INSERT INTO meli_sku_alias (seller_sku,product_id,evidencia)"
            " VALUES ('PEZ',%s,'Fotos')",
            (pid,),
        )
        assert conn.execute("SELECT created_at IS NOT NULL FROM meli_sku_alias").fetchone()[0]
        with pytest.raises(psycopg.errors.UniqueViolation), conn.transaction():
            conn.execute(
                "INSERT INTO meli_sku_alias (seller_sku,product_id,evidencia)"
                " VALUES ('PEZ',%s,'Otra evidencia')",
                (pid,),
            )


@_skip_sin_pg
def test_alias_solo_admin_escribe_y_reversa_no_toca_producto():
    with _db() as conn:
        pid = _producto(conn, "COLLAR-PEZ-SET")
        with conn.transaction():
            conn.execute("SET LOCAL ROLE app_admin")
            conn.execute(
                "INSERT INTO meli_sku_alias (seller_sku,product_id,evidencia)"
                " VALUES ('PEZ',%s,'Fotos')",
                (pid,),
            )
            conn.execute("UPDATE meli_sku_alias SET evidencia='Fotos y BOM' WHERE seller_sku='PEZ'")
        for rol in ("app_read", "app_ingest", "app_decide"):
            assert conn.execute(
                "SELECT has_table_privilege(%s,'meli_sku_alias','SELECT'),"
                " has_table_privilege(%s,'meli_sku_alias','INSERT'),"
                " has_table_privilege(%s,'meli_sku_alias','UPDATE'),"
                " has_table_privilege(%s,'meli_sku_alias','DELETE')",
                (rol, rol, rol, rol),
            ).fetchone() == (True, False, False, False)
        with conn.transaction():
            conn.execute("SET LOCAL ROLE app_admin")
            conn.execute("DELETE FROM meli_sku_alias WHERE seller_sku='PEZ'")
        conn.execute((RAIZ / "migrations/0075_reversa_meli_sku_alias.sql").read_text())
        assert conn.execute("SELECT to_regclass('meli_sku_alias')").fetchone()[0] is None
        assert conn.execute("SELECT odoo_sku FROM product WHERE id=%s", (pid,)).fetchone() == (
            "COLLAR-PEZ-SET",
        )
        conn.execute((RAIZ / "migrations/0075_meli_sku_alias.sql").read_text())


@_skip_sin_pg
def test_alias_contradictorio_aborta_sin_escribir_catalogo():
    with _db() as conn:
        _producto(conn, "PEZ-LEGADO")
        pid_set = _producto(conn, "COLLAR-PEZ-SET")
        conn.execute(
            "INSERT INTO meli_sku_alias (seller_sku,product_id,evidencia)"
            " VALUES ('PEZ-LEGADO',%s,'Correspondencia contradictoria')",
            (pid_set,),
        )
        cliente = _ClienteFalso({"MLM1": _item("MLM1", sku_raiz="PEZ-LEGADO")})
        with pytest.raises(ReputacionError, match="alias.*conflicto"):
            _corre(conn, cliente)
        assert conn.execute("SELECT ok FROM ingest_run").fetchall() == [(False,)]
        for tabla in ("listing", "listing_miembro", "meli_publicacion_observation"):
            assert conn.execute(f"SELECT count(*) FROM {tabla}").fetchone()[0] == 0


@_skip_sin_pg
def test_publicacion_con_tres_variantes_mapeadas_da_una_fila_y_tres_miembros():
    with _db() as conn:
        pid_c = _producto(conn, "SKU-M1-C")
        pid_a = _producto(conn, "SKU-M1-A")
        pid_b = _producto(conn, "SKU-M1-B")
        cliente = _ClienteFalso(
            {
                "MLM1": _item(
                    "MLM1",
                    variaciones=[
                        _variacion(101, "SKU-M1-C", stock=2),
                        _variacion(102, "SKU-M1-A", stock=3),
                        _variacion(103, "SKU-M1-B", stock=4),
                    ],
                )
            }
        )
        resultado = _corre(conn, cliente)
        filas = conn.execute(
            "SELECT id, product_id, platform, external_id, seller_sku FROM listing"
        ).fetchall()
        assert len(filas) == 1
        lid, ancla, plat, externo, sku = filas[0]
        assert (ancla, plat, externo, sku) == (pid_a, "meli", "MLM1", "SKU-M1-A")
        miembros = conn.execute(
            "SELECT variante_ext, seller_sku, product_id, activo"
            " FROM listing_miembro WHERE listing_id = %s ORDER BY variante_ext",
            (lid,),
        ).fetchall()
        assert miembros == [
            ("101", "SKU-M1-C", pid_c, True),
            ("102", "SKU-M1-A", pid_a, True),
            ("103", "SKU-M1-B", pid_b, True),
        ]
        obs = conn.execute(
            "SELECT estado, precio, moneda, stock, tipo_publicacion, categoria_id,"
            " visitas, variantes FROM meli_publicacion_observation WHERE item_id = 'MLM1'"
        ).fetchone()
        assert obs is not None
        assert obs[:7] == ("active", Decimal(1989), "MXN", 9, "gold_pro", "MLM1440", 7)
        assert {"variante_ext": "101", "seller_sku": "SKU-M1-C", "stock": 2} in obs[7]
        assert resultado.con_todos == 1


@_skip_sin_pg
def test_pide_cada_item_con_include_attributes_all():
    with _db() as conn:
        _producto(conn, "SKU-M1-A")
        cliente = _ClienteFalso({"MLM1": _item("MLM1", sku_raiz="SKU-M1-A", stock_raiz=1)})
        _corre(conn, cliente)
        pedidos = [p for ruta, p in cliente.llamadas if ruta == "/items/MLM1"]
        assert pedidos != []
        assert all((p or {}).get("include_attributes") == "all" for p in pedidos)


@_skip_sin_pg
def test_variante_sin_producto_queda_con_product_id_nulo():
    with _db() as conn:
        pid = _producto(conn, "SKU-M1-A")
        cliente = _ClienteFalso(
            {
                "MLM1": _item(
                    "MLM1",
                    variaciones=[
                        _variacion(101, "SKU-M1-A", stock=3),
                        _variacion(102, "SKU-NADIE", stock=1),
                    ],
                )
            }
        )
        resultado = _corre(conn, cliente)
        lid = conn.execute("SELECT id FROM listing").fetchone()[0]
        miembros = conn.execute(
            "SELECT seller_sku, product_id FROM listing_miembro"
            " WHERE listing_id = %s ORDER BY variante_ext",
            (lid,),
        ).fetchall()
        assert miembros == [("SKU-M1-A", pid), ("SKU-NADIE", None)]
        assert resultado.con_alguno == 1


@_skip_sin_pg
def test_sku_no_mapeado_primero_no_rompe_el_ancla():
    with _db() as conn:
        pid = _producto(conn, "SKU-M1-A")
        cliente = _ClienteFalso(
            {
                "MLM1": _item(
                    "MLM1",
                    variaciones=[
                        _variacion(101, "SKU-000-NADIE", stock=1),
                        _variacion(102, "SKU-M1-A", stock=3),
                    ],
                )
            }
        )
        resultado = _corre(conn, cliente)
        lid, ancla = conn.execute("SELECT id, product_id FROM listing").fetchone()
        assert ancla == pid
        assert conn.execute(
            "SELECT seller_sku, product_id FROM listing_miembro"
            " WHERE listing_id = %s ORDER BY variante_ext",
            (lid,),
        ).fetchall() == [("SKU-000-NADIE", None), ("SKU-M1-A", pid)]
        assert resultado.con_alguno == 1


@_skip_sin_pg
def test_publicacion_sin_miembros_mapeados_no_entra_a_listing():
    with _db() as conn:
        cliente = _ClienteFalso(
            {
                "MLM1": _item(
                    "MLM1",
                    variaciones=[_variacion(101, "SKU-NADIE", stock=1), _variacion(102, None)],
                )
            }
        )
        resultado = _corre(conn, cliente)
        assert conn.execute("SELECT count(*) FROM listing").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM listing_miembro").fetchone()[0] == 0
        variantes = conn.execute(
            "SELECT variantes FROM meli_publicacion_observation WHERE item_id = 'MLM1'"
        ).fetchone()[0]
        assert {"variante_ext": "101", "seller_sku": "SKU-NADIE", "stock": 1} in variantes
        assert {"variante_ext": "102", "seller_sku": None, "stock": 5} in variantes
        assert resultado.sin_ninguno == 1


@_skip_sin_pg
def test_publicacion_cerrada_no_crea_listing_pero_deja_observacion():
    with _db() as conn:
        _producto(conn, "SKU-M1-A")
        cliente = _ClienteFalso(
            {"MLM1": _item("MLM1", estado="closed", sku_raiz="SKU-M1-A", stock_raiz=0)}
        )
        _corre(conn, cliente)
        assert conn.execute("SELECT count(*) FROM listing").fetchone()[0] == 0
        assert (
            conn.execute(
                "SELECT estado FROM meli_publicacion_observation WHERE item_id = 'MLM1'"
            ).fetchone()[0]
            == "closed"
        )


@_skip_sin_pg
def test_publicacion_sin_variantes_usa_el_sku_de_la_raiz():
    with _db() as conn:
        pid = _producto(conn, "SKU-M1-A")
        cliente = _ClienteFalso(
            {"MLM1": _item("MLM1", precio=979.11, sku_raiz="SKU-M1-A", stock_raiz=4)}
        )
        _corre(conn, cliente)
        lid = conn.execute("SELECT id FROM listing").fetchone()[0]
        assert conn.execute(
            "SELECT variante_ext, seller_sku, product_id FROM listing_miembro"
            " WHERE listing_id = %s",
            (lid,),
        ).fetchall() == [("", "SKU-M1-A", pid)]
        assert conn.execute(
            "SELECT precio, stock FROM meli_publicacion_observation WHERE item_id = 'MLM1'"
        ).fetchone() == (Decimal("979.11"), 4)


@_skip_sin_pg
def test_observacion_guarda_original_price_con_la_moneda_del_item():
    # PROMOCIONES 01 P1: `original_price` es el precio de lista de MeLi y va
    # con la moneda del item (regla 4).
    with _db() as conn:
        _producto(conn, "SKU-M1-A")
        cliente = _ClienteFalso(
            {
                "MLM1": _item(
                    "MLM1",
                    precio=1789.0,
                    original_price=1989.0,
                    sku_raiz="SKU-M1-A",
                    stock_raiz=4,
                )
            }
        )
        _corre(conn, cliente)
        assert conn.execute(
            "SELECT precio_original, precio_original_estado, moneda"
            " FROM meli_publicacion_observation WHERE item_id = 'MLM1'"
        ).fetchone() == (Decimal("1989.0"), "con_original", "MXN")


@_skip_sin_pg
def test_observacion_sin_original_price_queda_ninguno():
    with _db() as conn:
        _producto(conn, "SKU-M1-A")
        _corre(conn, _ClienteFalso({"MLM1": _item("MLM1", sku_raiz="SKU-M1-A", stock_raiz=4)}))
        assert conn.execute(
            "SELECT precio_original, precio_original_estado"
            " FROM meli_publicacion_observation WHERE item_id = 'MLM1'"
        ).fetchone() == (None, "ninguno")


@_skip_sin_pg
def test_original_price_ilegible_no_tumba_la_publicacion():
    with _db() as conn:
        _producto(conn, "SKU-M1-A")
        cliente = _ClienteFalso(
            {"MLM1": _item("MLM1", original_price="no-numero", sku_raiz="SKU-M1-A", stock_raiz=4)}
        )
        resultado = _corre(conn, cliente)
        assert resultado.observadas == 1
        assert conn.execute(
            "SELECT precio_original, precio_original_estado"
            " FROM meli_publicacion_observation WHERE item_id = 'MLM1'"
        ).fetchone() == (None, "ilegible")


@_skip_sin_pg
def test_segunda_corrida_actualiza_sin_duplicar():
    with _db() as conn:
        _producto(conn, "SKU-M1-A")
        items = {"MLM1": _item("MLM1", sku_raiz="SKU-M1-A", stock_raiz=4)}
        primero = _corre(conn, _ClienteFalso(items))
        segundo = _corre(conn, _ClienteFalso(items), ahora=AHORA + timedelta(hours=1))
        assert (primero.listings_nuevos, primero.listings_actualizados) == (1, 0)
        assert (segundo.listings_nuevos, segundo.listings_actualizados) == (0, 0)
        assert conn.execute("SELECT count(*) FROM listing").fetchone()[0] == 1
        assert conn.execute("SELECT count(*) FROM listing_miembro").fetchone()[0] == 1
        assert (
            conn.execute(
                "SELECT count(*) FROM meli_publicacion_observation WHERE item_id = 'MLM1'"
            ).fetchone()[0]
            == 2
        )


@_skip_sin_pg
def test_variacion_desaparecida_queda_inactiva():
    with _db() as conn:
        _producto(conn, "SKU-M1-A")
        _producto(conn, "SKU-M1-B")
        _corre(
            conn,
            _ClienteFalso(
                {
                    "MLM1": _item(
                        "MLM1",
                        variaciones=[
                            _variacion(101, "SKU-M1-A"),
                            _variacion(102, "SKU-M1-B"),
                        ],
                    )
                }
            ),
        )
        _corre(
            conn,
            _ClienteFalso({"MLM1": _item("MLM1", variaciones=[_variacion(101, "SKU-M1-A")])}),
            ahora=AHORA + timedelta(hours=1),
        )
        lid = conn.execute("SELECT id FROM listing").fetchone()[0]
        assert conn.execute(
            "SELECT variante_ext, activo FROM listing_miembro"
            " WHERE listing_id = %s ORDER BY variante_ext",
            (lid,),
        ).fetchall() == [("101", True), ("102", False)]


@_skip_sin_pg
def test_visitas_caidas_dejan_null_y_cuentan_sin_tumbar_la_publicacion():
    with _db() as conn:
        _producto(conn, "SKU-M1-A")
        cliente = _ClienteFalso(
            {"MLM1": _item("MLM1", sku_raiz="SKU-M1-A", stock_raiz=4)}, visitas=None
        )
        resultado = _corre(conn, cliente)
        assert conn.execute("SELECT count(*) FROM listing").fetchone()[0] == 1
        assert (
            conn.execute(
                "SELECT visitas FROM meli_publicacion_observation WHERE item_id = 'MLM1'"
            ).fetchone()[0]
            is None
        )
        assert resultado.skips["meli: visitas sin dato"] == 1


def test_main_sin_dsn_sale_2(monkeypatch):
    monkeypatch.delenv("ORBIT_DSN_INGEST", raising=False)
    assert catalogo.main([]) == 2


@_skip_sin_pg
def test_main_con_cliente_inyectado_corre_la_ingesta(monkeypatch):
    with _db() as conn:
        _producto(conn, "SKU-M1-A")
        db = conn.execute("SELECT current_database()").fetchone()[0]
        partes = urlsplit(_dsn_base())
        monkeypatch.setenv(
            "ORBIT_DSN_INGEST",
            urlunsplit((partes.scheme, partes.netloc, "/" + db, "", "")),
        )
        cliente = _ClienteFalso({"MLM1": _item("MLM1", sku_raiz="SKU-M1-A", stock_raiz=1)})
        assert catalogo.main([], cliente=cliente) == 0
        assert conn.execute("SELECT count(*) FROM listing").fetchone()[0] == 1


def _siembra_listing(conn, externo: str, sku: str, *, activo: bool = True) -> int:
    pid = _producto(conn, sku)
    lid = conn.execute(
        "INSERT INTO listing (product_id, platform, external_id, seller_sku)"
        " VALUES (%s, 'meli', %s, %s) RETURNING id",
        (pid, externo, sku),
    ).fetchone()[0]
    conn.execute(
        "INSERT INTO listing_miembro"
        " (listing_id, platform, variante_ext, seller_sku, product_id, activo, visto_at)"
        " VALUES (%s, 'meli', '', %s, %s, %s, %s)",
        (lid, sku, pid, activo, AHORA - timedelta(days=1)),
    )
    return lid


@_skip_sin_pg
def test_item_que_falla_no_tira_a_los_demas_y_el_run_queda_sellado():
    with _db() as conn:
        _producto(conn, "SKU-M1-A")
        items = {f"MLM{i}": _item(f"MLM{i}", sku_raiz="SKU-M1-A", stock_raiz=1) for i in (1, 2, 3)}
        resultado = _corre(conn, _ClienteFalso(items, falla_items=frozenset({"MLM2"})))
        assert resultado.observadas == 2
        assert resultado.skips["meli: item fallo (se reintenta manana)"] == 1
        # MELI FIXES 03 1.5: con una publicacion sin leer la corrida es parcial.
        assert resultado.ok is False
        assert conn.execute("SELECT count(*) FROM listing").fetchone()[0] == 2
        run = conn.execute(
            "SELECT ok, rows_written, rows_skipped, skip_reason FROM ingest_run"
            " WHERE source = 'meli_catalogo'"
        ).fetchone()
        assert run[0] is False and run[1] == 2 and run[2] == 1
        assert "item fallo" in (run[3] or "")


@_skip_sin_pg
def test_cinco_fallos_seguidos_abortan_honesto_sin_escribir():
    with _db() as conn:
        items = {f"MLM{i}": _item(f"MLM{i}") for i in range(6)}
        with pytest.raises(ReputacionError, match="fallos seguidos"):
            _corre(conn, _ClienteFalso(items, falla_items=frozenset(items)))
        assert conn.execute("SELECT count(*) FROM meli_publicacion_observation").fetchone()[0] == 0
        assert conn.execute("SELECT ok FROM ingest_run").fetchall() == [(False,)]


@_skip_sin_pg
def test_main_con_todo_fallado_sella_mal_y_sale_1(monkeypatch):
    with _db() as conn:
        db = conn.execute("SELECT current_database()").fetchone()[0]
        partes = urlsplit(_dsn_base())
        monkeypatch.setenv(
            "ORBIT_DSN_INGEST",
            urlunsplit((partes.scheme, partes.netloc, "/" + db, "", "")),
        )
        cliente = _ClienteFalso({"MLM1": _item("MLM1")}, falla_items=frozenset({"MLM1"}))
        assert catalogo.main([], cliente=cliente) == 1
        assert (
            conn.execute("SELECT ok FROM ingest_run WHERE source = 'meli_catalogo'").fetchone()[0]
            is False
        )


@_skip_sin_pg
def test_scan_truncado_cuenta_y_no_reconcilia():
    with _db() as conn:
        lid = _siembra_listing(conn, "MLM-VIEJO", "SKU-M1-A")
        _producto(conn, "SKU-M1-B")
        resultado = _corre(
            conn,
            _ClienteFalso(
                {"MLM1": _item("MLM1", sku_raiz="SKU-M1-B", stock_raiz=1)}, truncado=True
            ),
        )
        assert resultado.skips["meli: scan truncado"] == 1
        assert resultado.reconciliados == 0
        assert (
            conn.execute(
                "SELECT activo FROM listing_miembro WHERE listing_id = %s", (lid,)
            ).fetchone()[0]
            is True
        )


@_skip_sin_pg
def test_ausente_del_scan_da_de_baja_sin_borrar_la_fila():
    with _db() as conn:
        lid = _siembra_listing(conn, "MLM-VIEJO", "SKU-M1-A")
        _producto(conn, "SKU-M1-B")
        resultado = _corre(
            conn, _ClienteFalso({"MLM1": _item("MLM1", sku_raiz="SKU-M1-B", stock_raiz=1)})
        )
        assert resultado.reconciliados == 1
        assert conn.execute("SELECT count(*) FROM listing WHERE id = %s", (lid,)).fetchone()[0] == 1
        assert (
            conn.execute(
                "SELECT activo FROM listing_miembro WHERE listing_id = %s", (lid,)
            ).fetchone()[0]
            is False
        )


@_skip_sin_pg
def test_cierre_da_de_baja_miembros_y_deja_observacion():
    with _db() as conn:
        _producto(conn, "SKU-M1-A")
        _corre(conn, _ClienteFalso({"MLM1": _item("MLM1", sku_raiz="SKU-M1-A", stock_raiz=4)}))
        resultado = _corre(
            conn,
            _ClienteFalso({"MLM1": _item("MLM1", estado="closed", stock_raiz=0)}),
            ahora=AHORA + timedelta(hours=1),
        )
        lid = conn.execute("SELECT id FROM listing").fetchone()[0]
        assert conn.execute(
            "SELECT activo FROM listing_miembro WHERE listing_id = %s", (lid,)
        ).fetchall() == [(False,)]
        assert (
            conn.execute(
                "SELECT estado FROM meli_publicacion_observation"
                " WHERE item_id = 'MLM1' ORDER BY observed_at DESC LIMIT 1"
            ).fetchone()[0]
            == "closed"
        )
        assert resultado.reconciliados == 0


@_skip_sin_pg
def test_error_de_escritura_no_tira_lo_demas():
    with _db() as conn:
        _producto(conn, "SKU-M1-A")
        conn.execute(
            "INSERT INTO meli_publicacion_observation"
            " (item_id, metric_date, observed_at, estado, variantes)"
            " VALUES ('MLM2', %s, %s, 'active', '[]')",
            (AHORA.date(), AHORA),
        )
        items = {
            "MLM1": _item("MLM1", sku_raiz="SKU-M1-A", stock_raiz=1),
            "MLM2": _item("MLM2", sku_raiz="SKU-M1-A", stock_raiz=1),
        }
        resultado = _corre(conn, _ClienteFalso(items))
        assert resultado.observadas == 1
        assert resultado.skips["meli: item fallo (se reintenta manana)"] == 1
        assert conn.execute("SELECT count(*) FROM listing").fetchone()[0] == 1


@_skip_sin_pg
def test_vendedor_sin_id_entero_aborta():
    with _db() as conn:
        with pytest.raises(ReputacionError, match="sin id entero"):
            _corre(conn, _ClienteFalso({"MLM1": _item("MLM1")}, seller_id="x"))
        assert conn.execute("SELECT count(*) FROM meli_publicacion_observation").fetchone()[0] == 0


# ---------------------------------------------------------------------------
# ARREGLOS 03 D-M (TN06/TN14): cobertura certificada del scan y contadores
# solo por escrituras confirmadas.
# ---------------------------------------------------------------------------


def _cliente_meli_real(paginas: list[dict], items: dict[str, dict], *, visitas: int = 3):
    """ClienteMeli real con HTTP simulado: paginas del scan y detalle."""
    turno = iter(paginas)

    def responder(req: httpx.Request) -> httpx.Response:
        assert req.method == "GET" and req.url.host == "api.mercadolibre.com"
        ruta = req.url.path
        if ruta == "/users/me":
            data = {"id": 7}
        elif ruta == "/users/7/items/search":
            data = next(turno)
        elif ruta.endswith("/visits/time_window"):
            data = {"total_visits": visitas}
        elif ruta.startswith("/items/"):
            data = items[ruta.removeprefix("/items/")]
        else:
            raise AssertionError(ruta)
        return httpx.Response(200, json=data)

    return ClienteMeli(
        MeliCredentials("TOKEN_FICTICIO_TEST"),
        transport=httpx.MockTransport(responder),
        plazo_s=600,
    )


@_skip_sin_pg
def test_arreglos03_dm_scan_parcial_no_da_bajas_ni_exito_ficticio():
    """D-M.3: el mismo consumidor integra ambos contratos. Un scan cuya
    cobertura es desconocida (total sin alcanzar y sin scroll) no da bajas
    por ausencia, y el exito cuenta solo escrituras confirmadas."""
    with _db() as conn:
        lid_viejo = _siembra_listing(conn, "MLM-VIEJO", "SKU-M1-A")
        _producto(conn, "SKU-M1-B")
        cliente = _cliente_meli_real(
            [{"results": ["MLM1"], "paging": {"total": 2}}],
            {"MLM1": _item("MLM1", sku_raiz="SKU-M1-B", stock_raiz=1)},
        )
        try:
            resultado = _corre(conn, cliente)
        finally:
            cliente.close()
        assert resultado.skips["meli: scan truncado"] == 1
        assert resultado.reconciliados == 0
        assert (
            conn.execute(
                "SELECT activo FROM listing_miembro WHERE listing_id = %s", (lid_viejo,)
            ).fetchone()[0]
            is True
        )
        reales = conn.execute(
            "SELECT count(*) FROM meli_publicacion_observation WHERE ingest_run_id = %s",
            (resultado.run_id,),
        ).fetchone()[0]
        sello = conn.execute(
            "SELECT ok, rows_written, rows_skipped FROM ingest_run WHERE id = %s",
            (resultado.run_id,),
        ).fetchone()
        assert resultado.observadas == reales == sello[1] == 1
        assert resultado.ok is False and sello[0] is False


@_skip_sin_pg
def test_arreglos03_dm_scan_completo_certificado_da_baja_real():
    """D-M.1 vecino (control): con el total unico alcanzado en dos paginas
    validas (solapamiento con avance) el scan esta certificado y la baja
    por ausencia SI corre."""
    with _db() as conn:
        lid_viejo = _siembra_listing(conn, "MLM-VIEJO", "SKU-M1-A")
        _producto(conn, "SKU-M1-B")
        cliente = _cliente_meli_real(
            [
                {"results": ["MLM1"], "paging": {"total": 2}, "scroll_id": "x"},
                {"results": ["MLM1", "MLM2"], "paging": {"total": 2}},
            ],
            {
                "MLM1": _item("MLM1", sku_raiz="SKU-M1-B", stock_raiz=1),
                "MLM2": _item("MLM2", sku_raiz="SKU-M1-B", stock_raiz=1),
            },
        )
        try:
            resultado = _corre(conn, cliente)
        finally:
            cliente.close()
        assert "meli: scan truncado" not in resultado.skips
        assert resultado.reconciliados == 1
        assert (
            conn.execute(
                "SELECT activo FROM listing_miembro WHERE listing_id = %s", (lid_viejo,)
            ).fetchone()[0]
            is False
        )
        assert resultado.observadas == 2


@_skip_sin_pg
def test_arreglos03_dm_fallo_tras_observar_no_cuenta_la_escritura_revertida():
    """D-M.2 (TN14): un fallo SQL DESPUES de observar revierte la fila del
    item con su savepoint; el contador, las filas y el sello cuentan solo
    el item valido que le sigue."""
    with _db() as conn:
        _producto(conn, "SKU-M1-A")
        conn.execute(
            "ALTER TABLE listing ADD CONSTRAINT dm_rechaza_mlm1 CHECK (external_id <> 'MLM1')"
        )
        items = {
            "MLM1": _item("MLM1", sku_raiz="SKU-M1-A", stock_raiz=1),
            "MLM2": _item("MLM2", sku_raiz="SKU-M1-A", stock_raiz=1),
        }
        resultado = _corre(conn, _ClienteFalso(items))
        reales = conn.execute(
            "SELECT count(*) FROM meli_publicacion_observation WHERE ingest_run_id = %s",
            (resultado.run_id,),
        ).fetchone()[0]
        sello = conn.execute(
            "SELECT ok, rows_written, rows_skipped FROM ingest_run WHERE id = %s",
            (resultado.run_id,),
        ).fetchone()
        assert resultado.observadas == reales == sello[1] == 1
        assert resultado.skips["meli: item fallo (se reintenta manana)"] == 1
        assert sello[2] == 1
        assert resultado.ok is False and sello[0] is False
        assert (
            conn.execute(
                "SELECT count(*) FROM meli_publicacion_observation WHERE item_id = 'MLM1'"
            ).fetchone()[0]
            == 0
        )
        assert conn.execute("SELECT count(*) FROM listing").fetchone()[0] == 1


@_skip_sin_pg
def test_arreglos03_dm_rollback_exterior_no_publica_exito():
    """D-M.2 (control): si la TX exterior revienta al sellar, filas y sello
    se revierten juntos y la corrida no publica ningun exito."""
    with _db() as conn:
        _producto(conn, "SKU-M1-A")
        conn.execute(
            "ALTER TABLE ingest_run ADD CONSTRAINT dm_sello_bloqueado CHECK (finished_at IS NULL)"
        )
        with pytest.raises(psycopg.Error):
            _corre(conn, _ClienteFalso({"MLM1": _item("MLM1", sku_raiz="SKU-M1-A", stock_raiz=1)}))
        assert conn.execute("SELECT count(*) FROM meli_publicacion_observation").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM listing").fetchone()[0] == 0
        sello = conn.execute(
            "SELECT ok, finished_at, rows_written FROM ingest_run WHERE source = 'meli_catalogo'"
        ).fetchone()
        assert sello == (None, None, None)


@_skip_sin_pg
def test_arreglos03_dm_total_heredado_no_autoriza_bajas():
    """R1 de la revision del PR, junto al consumidor de bajas: el scan que
    alcanza un total heredado (pagina actual sin paging) no certifica ahi;
    avanza y, con el total cambiante, queda parcial: las observaciones se
    escriben pero la baja por ausencia NO corre."""
    with _db() as conn:
        lid_ausente = _siembra_listing(conn, "MLM3", "SKU-M1-A")
        _producto(conn, "SKU-M1-B")
        cliente = _cliente_meli_real(
            [
                {"results": ["MLM1"], "paging": {"total": 2}, "scroll_id": "a"},
                {"results": ["MLM2"], "scroll_id": "b"},
                {"results": ["MLM3"], "paging": {"total": 3}},
            ],
            {
                "MLM1": _item("MLM1", sku_raiz="SKU-M1-B", stock_raiz=1),
                "MLM2": _item("MLM2", sku_raiz="SKU-M1-B", stock_raiz=1),
                "MLM3": _item("MLM3", sku_raiz="SKU-M1-B", stock_raiz=1),
            },
        )
        try:
            resultado = _corre(conn, cliente)
        finally:
            cliente.close()
        assert resultado.skips["meli: scan truncado"] == 1
        assert resultado.reconciliados == 0
        assert (
            conn.execute(
                "SELECT activo FROM listing_miembro WHERE listing_id = %s", (lid_ausente,)
            ).fetchone()[0]
            is True
        )
        assert resultado.observadas == 3
        assert resultado.ok is False


@_skip_sin_pg
def test_arreglos03_dm_scan_fallido_no_es_catalogo_vacio(monkeypatch):
    """R2 de la revision del PR: una primera pagina malformada devuelve
    cero IDs con cobertura desconocida: la corrida NO es un exito de
    catalogo vacio; solo el vacio certificado (total 0) sella ok."""
    with _db() as conn:
        db = conn.execute("SELECT current_database()").fetchone()[0]
        partes = urlsplit(_dsn_base())
        monkeypatch.setenv(
            "ORBIT_DSN_INGEST",
            urlunsplit((partes.scheme, partes.netloc, "/" + db, "", "")),
        )
        malformado = _cliente_meli_real([{"results": "MLM1", "paging": {"total": 1}}], {})
        assert catalogo.main([], cliente=malformado) == 1
        malformado.close()
        sello_malo = conn.execute(
            "SELECT ok, rows_written, rows_skipped FROM ingest_run WHERE source = 'meli_catalogo'"
        ).fetchone()
        assert sello_malo == (False, 0, 1)
        vacio = _cliente_meli_real([{"results": [], "paging": {"total": 0}}], {})
        assert catalogo.main([], cliente=vacio) == 0
        vacio.close()
        sello_vacio = conn.execute(
            "SELECT ok, rows_written, rows_skipped FROM ingest_run"
            " WHERE source = 'meli_catalogo' ORDER BY id"
        ).fetchall()[-1]
        assert sello_vacio == (True, 0, 0)


SENUELO = "SENUELO https://usuario:SECRETO-SENUELO@api.mercadolibre.com/items?token=SECRETO"


def _detalle(req: httpx.Request, caso) -> httpx.Response:
    """Un caso de `/items/{id}`: estado HTTP, cuerpo crudo, excepcion o publicacion."""
    if isinstance(caso, int):
        return httpx.Response(caso, text=SENUELO)
    if isinstance(caso, bytes):
        return httpx.Response(200, content=caso)
    if isinstance(caso, type):
        raise caso(SENUELO, request=req)
    return httpx.Response(200, json=caso)


def _corre_main(monkeypatch, conn, items: dict) -> tuple[int, bool, int, str | None]:
    """`catalogo.main` con `ClienteMeli` real; devuelve codigo y sello de la corrida."""

    def responder(req: httpx.Request) -> httpx.Response:
        ruta = req.url.path
        if ruta == "/users/me":
            return httpx.Response(200, json={"id": 7})
        if ruta == "/users/7/items/search":
            return httpx.Response(
                200, json={"results": list(items), "paging": {"total": len(items)}}
            )
        if ruta.endswith("/visits/time_window"):
            return httpx.Response(200, json={"total_visits": 3})
        return _detalle(req, items[ruta.removeprefix("/items/")])

    partes = urlsplit(_dsn_base())
    db = conn.execute("SELECT current_database()").fetchone()[0]
    monkeypatch.setenv(
        "ORBIT_DSN_INGEST", urlunsplit((partes.scheme, partes.netloc, "/" + db, "", ""))
    )
    cliente = ClienteMeli(
        MeliCredentials("TOKEN_FICTICIO_TEST"),
        transport=httpx.MockTransport(responder),
        backoff_base=0,
        plazo_s=600,
    )
    try:
        codigo = catalogo.main([], cliente=cliente)
    finally:
        cliente.close()
    ok, saltadas, motivo = conn.execute(
        "SELECT ok, rows_skipped, skip_reason FROM ingest_run"
        " WHERE source = 'meli_catalogo' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    return codigo, ok, saltadas, motivo


def _falla_la_base(conn, item_id: str) -> None:
    conn.execute(
        "CREATE FUNCTION falla_item() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN"
        f" IF NEW.item_id = '{item_id}' THEN RAISE unique_violation USING MESSAGE = '{SENUELO}';"
        " END IF; RETURN NEW; END $$"
    )
    conn.execute(
        "CREATE TRIGGER falla_item BEFORE INSERT ON meli_publicacion_observation"
        " FOR EACH ROW EXECUTE FUNCTION falla_item()"
    )


def _sin_secretos(motivo: str) -> None:
    for prohibido in ("SENUELO", "SECRETO", "TOKEN_FICTICIO", "http://", "https://", "Bearer"):
        assert prohibido not in motivo, motivo


def _entradas(motivo: str) -> list[str]:
    return motivo.split("; sin leer: ")[1].split(" | ")


@_skip_sin_pg
def test_sin_leer_guarda_el_estado_de_cada_publicacion_y_no_hereda_el_anterior(monkeypatch):
    with _db() as conn:
        codigo, ok, saltadas, motivo = _corre_main(
            monkeypatch,
            conn,
            {"MLM1": 403, "MLM2": httpx.ReadTimeout, "MLM3": httpx.ConnectError},
        )
    assert (codigo, ok, saltadas) == (1, False, 3)
    assert motivo.startswith("parcial: 3 sin leer; 3x meli: item fallo (se reintenta manana); ")
    assert _entradas(motivo) == [
        "MLM1 red HTTP 403",
        "MLM2 red tiempo agotado",
        "MLM3 red error de red",
    ]
    _sin_secretos(motivo)


@_skip_sin_pg
def test_sin_leer_distingue_estado_respuesta_mal_formada_y_base(monkeypatch):
    with _db() as conn:
        _falla_la_base(conn, "MLM3")
        _, ok, _, motivo = _corre_main(
            monkeypatch,
            conn,
            {
                "MLM1": 500,
                "MLM2": b"<html>SENUELO</html>",
                "MLM3": _item("MLM3", sku_raiz="SKU-X", stock_raiz=1),
                "MLM4": _item("MLM4", sku_raiz="SKU-X", stock_raiz=1),
            },
        )
        observadas = conn.execute("SELECT item_id FROM meli_publicacion_observation").fetchall()
    assert ok is False
    assert observadas == [("MLM4",)]
    assert _entradas(motivo) == [
        "MLM1 red HTTP 500",
        "MLM2 red HTTP 200 respuesta mal formada",
        "MLM3 base UniqueViolation",
    ]
    _sin_secretos(motivo)


@_skip_sin_pg
def test_sin_leer_no_cuenta_el_404(monkeypatch):
    with _db() as conn:
        codigo, ok, saltadas, motivo = _corre_main(
            monkeypatch,
            conn,
            {"MLM1": 404, "MLM2": _item("MLM2", sku_raiz="SKU-X", stock_raiz=1)},
        )
    assert (codigo, ok, saltadas) == (0, True, 1)
    assert motivo == "1x meli: publicacion no encontrada"


@_skip_sin_pg
def test_sin_leer_sobrevive_al_aborto_por_fallos_seguidos(monkeypatch):
    with _db() as conn:
        codigo, ok, _, motivo = _corre_main(
            monkeypatch, conn, {f"MLM{n}": 403 for n in range(1, 8)}
        )
        observadas = conn.execute("SELECT count(*) FROM meli_publicacion_observation").fetchone()
    assert (codigo, ok, observadas) == (1, False, (0,))
    assert "5 fallos seguidos" in motivo
    assert _entradas(motivo) == [f"MLM{n} red HTTP 403" for n in range(1, 6)]
    _sin_secretos(motivo)


@_skip_sin_pg
def test_sin_leer_tiene_tope_de_veinte_entradas_e_ids_cortos(monkeypatch):
    largo = "MLM" + "9" * 40
    items: dict = {largo: 403}
    for n in range(1, 32):
        sano = n % 4 == 0
        items[f"MLM{n}"] = _item(f"MLM{n}", sku_raiz="SKU-X", stock_raiz=1) if sano else 403
    with _db() as conn:
        _, _, _, motivo = _corre_main(monkeypatch, conn, items)
    entradas = _entradas(motivo)
    assert motivo.startswith("parcial: 25 sin leer; ")
    assert entradas[0] == f"{largo[:32]} red HTTP 403"
    assert len(entradas) == 21 and entradas[-1] == "y 5 mas"
