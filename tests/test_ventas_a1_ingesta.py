"""Pruebas de VENTAS 01 A1.3: la ingesta del ledger (app/ledger.py) por su
entrada real, `sync_ledger` (y `main` para los argumentos), contra el
PostgreSQL de prueba y una SQLite armada aqui.

Cubre P1 a P5 del plan aprobado y las guardas del diseno 1 y 6: ausencias y
reapariciones, copia vacia, danada, sin tabla, con una plataforma en cero y
recortada 2 %, corte a la mitad, misma copia dos veces, una sola llave
(sin dedupe_key se rechaza), ledger_copia por grupo y created_at, el desglose
que llena la historia y las reversas identificadas.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from test_schema import _postgres_obligatorio_ausente

import app.ledger as ledger
from app.ledger import SOURCE, LedgerError, main, sync_ledger
from tests.helpers.pg import db_desde_template

_skip_db = pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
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


def _bloque(monto: str, moneda: str = "MXN") -> dict:
    return {"CurrencyCode": moneda, "Amount": monto}


_PAYLOAD_VENTA = json.dumps(
    {"ItemPrice": _bloque("100.00"), "ItemTax": _bloque("16.00"), "QuantityShipped": 1}
)


def _sale(**kw) -> dict:
    base = {
        "platform": "amazon",
        "order_id": "702-1",
        "event_type": "sale_gross",
        "quantity": 1,
        "amount": 116.0,
        "raw_payload": _PAYLOAD_VENTA,
    }
    base.update(kw)
    return base


def _fee(**kw) -> dict:
    base = {
        "platform": "amazon",
        "order_id": "702-1",
        "event_type": "fee",
        "fee_category": "referral_fee",
        "quantity": None,
        "amount": -20.0,
        "raw_payload": "{}",
    }
    base.update(kw)
    return base


def _snap(ruta: Path, filas: list[dict]) -> Path:
    con = sqlite3.connect(ruta)
    con.executescript(_DDL)
    for i, fila in enumerate(filas):
        con.execute(
            "INSERT INTO ledger_events (created_at, platform, order_id, event_type,"
            " fee_category, sku, quantity, amount, currency, event_date, cogs_at_sale,"
            " raw_payload, dedupe_key) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                fila.get("created_at", "2026-12-01 10:00:00"),
                fila.get("platform", "amazon"),
                fila.get("order_id"),
                fila.get("event_type", "sale_gross"),
                fila.get("fee_category"),
                fila.get("sku"),
                fila.get("quantity"),
                fila.get("amount", 116.0),
                fila.get("currency", "MXN"),
                fila.get("event_date", "2026-12-01 10:00:00"),
                fila.get("cogs_at_sale"),
                fila.get("raw_payload", "{}"),
                fila.get("dedupe_key", f"k|{i}"),
            ),
        )
    con.commit()
    con.close()
    return ruta


def _n(conn, tabla: str) -> int:
    return conn.execute(f"SELECT count(*) FROM {tabla}").fetchone()[0]


def _vigentes(conn) -> set[str]:
    return {
        fila[0] for fila in conn.execute("SELECT source_event_id FROM v_ledger_vigente").fetchall()
    }


def _ultimo_run(conn) -> tuple:
    return conn.execute(
        "SELECT ok, skip_reason, rows_written, rows_skipped FROM ingest_run"
        " WHERE source = %s ORDER BY id DESC LIMIT 1",
        (SOURCE,),
    ).fetchone()


# ---------------------------------------------------------------------------
# P1. Ausencias y reapariciones
# ---------------------------------------------------------------------------


@_skip_db
def test_p1_provisional_y_venta_cancelada_salen_y_la_llave_que_vuelve_entra(tmp_path):
    with db_desde_template("orbit_a1_ing_p1", autocommit=True) as (conn, _dsn):
        d1 = _snap(
            tmp_path / "d1.db",
            [
                _sale(dedupe_key="v|1"),
                _fee(
                    dedupe_key="f|prov",
                    fee_category="referral_fee",
                    amount=-30.0,
                ),
            ],
        )
        r1 = sync_ledger(conn, d1)
        assert r1.ok and r1.rows_written == 2
        assert _vigentes(conn) == {"v|1", "f|prov"}
        assert _n(conn, "ledger_presencia_evento") == 0

        # Dia 2: la provisional pasa a definitiva y la venta se cancela.
        d2 = _snap(tmp_path / "d2.db", [_fee(dedupe_key="f|def", amount=-30.0)])
        r2 = sync_ledger(conn, d2)
        assert r2.ausentes_nuevas == 2
        assert r2.reaparecidas == 0
        assert _vigentes(conn) == {"f|def"}
        # Los eventos siguen en el libro: solo salen de la vista vigente.
        assert _n(conn, "ledger_event") == 3
        assert _n(conn, "ledger_presencia_evento") == 2

        # Dia 3: la llave vuelve a aparecer en la fuente y vuelve a contar.
        d3 = _snap(
            tmp_path / "d3.db",
            [
                _sale(dedupe_key="v|1"),
                _fee(dedupe_key="f|prov", fee_category="referral_fee", amount=-30.0),
                _fee(dedupe_key="f|def", amount=-30.0),
            ],
        )
        r3 = sync_ledger(conn, d3)
        assert r3.ausentes_nuevas == 0
        assert r3.reaparecidas == 2
        assert _vigentes(conn) == {"v|1", "f|prov", "f|def"}
        assert _n(conn, "ledger_presencia_evento") == 4

        # La misma copia otra vez no escribe presencia ni eventos.
        r4 = sync_ledger(conn, d3)
        assert r4.rows_written == 0
        assert r4.ausentes_nuevas == 0 and r4.reaparecidas == 0
        assert _n(conn, "ledger_presencia_evento") == 4
        assert _n(conn, "ledger_event") == 3


# ---------------------------------------------------------------------------
# P2. Guardas de la copia
# ---------------------------------------------------------------------------


@_skip_db
def test_p2_copia_vacia_falla_con_motivo_sin_escribir(tmp_path):
    with db_desde_template("orbit_a1_ing_vacia", autocommit=True) as (conn, _dsn):
        vacia = _snap(tmp_path / "vacia.db", [])
        with pytest.raises(LedgerError, match="copia vacia"):
            sync_ledger(conn, vacia)
        ok, motivo, _, _ = _ultimo_run(conn)
        assert ok is False and "copia vacia" in (motivo or "")
        assert _n(conn, "ledger_event") == 0
        assert _n(conn, "ledger_copia") == 0


@_skip_db
def test_p2_snapshot_danado_falla_con_motivo_sin_escribir(tmp_path):
    with db_desde_template("orbit_a1_ing_danada", autocommit=True) as (conn, _dsn):
        rota = tmp_path / "rota.db"
        rota.write_bytes(b"esto no es una base sqlite")
        with pytest.raises(LedgerError, match="snapshot ilegible"):
            sync_ledger(conn, rota)
        ok, motivo, _, _ = _ultimo_run(conn)
        assert ok is False and "snapshot ilegible" in (motivo or "")
        assert _n(conn, "ledger_copia") == 0


@_skip_db
def test_p2_sin_tabla_ledger_events_falla_con_motivo_sin_escribir(tmp_path):
    with db_desde_template("orbit_a1_ing_sintabla", autocommit=True) as (conn, _dsn):
        sin_tabla = tmp_path / "sin.db"
        con = sqlite3.connect(sin_tabla)
        con.execute("CREATE TABLE otra (x INTEGER)")
        con.commit()
        con.close()
        with pytest.raises(LedgerError, match="snapshot ilegible"):
            sync_ledger(conn, sin_tabla)
        ok, motivo, _, _ = _ultimo_run(conn)
        assert ok is False and "ledger_events" in (motivo or "")
        assert _n(conn, "ledger_copia") == 0


@_skip_db
def test_p2_plataforma_con_vivos_en_cero_falla_y_no_renueva_frescura(tmp_path):
    with db_desde_template("orbit_a1_ing_cero", autocommit=True) as (conn, _dsn):
        ambas = _snap(
            tmp_path / "ambas.db",
            [
                _sale(dedupe_key="v|1"),
                _sale(platform="meli", dedupe_key="m|1", raw_payload="{}"),
            ],
        )
        r1 = sync_ledger(conn, ambas)
        assert r1.rows_written == 2
        copia_antes = _n(conn, "ledger_copia")
        eventos_antes = _n(conn, "ledger_event")

        solo_amazon = _snap(tmp_path / "amz.db", [_sale(dedupe_key="v|1")])
        with pytest.raises(LedgerError, match="sin filas"):
            sync_ledger(conn, solo_amazon)
        ok, motivo, _, _ = _ultimo_run(conn)
        assert ok is False and "meli" in (motivo or "")
        assert _n(conn, "ledger_copia") == copia_antes
        assert _n(conn, "ledger_event") == eventos_antes
        assert _n(conn, "ledger_presencia_evento") == 0


def _lote(n: int) -> list[dict]:
    return [
        _fee(
            order_id="",
            dedupe_key=f"f|{i}",
            amount=-1.0,
            created_at="2026-12-01 10:00:00",
        )
        for i in range(n)
    ]


@_skip_db
def test_p2_recortada_2pct_falla_y_ausencias_hasta_sube_el_limite(tmp_path):
    with db_desde_template("orbit_a1_ing_recorte", autocommit=True) as (conn, _dsn):
        r1 = sync_ledger(conn, _snap(tmp_path / "llena.db", _lote(3000)))
        assert r1.rows_written == 3000

        recortada = _snap(tmp_path / "recorte.db", _lote(2940))  # 2 % menos
        with pytest.raises(LedgerError, match="ausencias nuevas"):
            sync_ledger(conn, recortada)
        ok, motivo, _, _ = _ultimo_run(conn)
        assert ok is False and "ausencias nuevas" in (motivo or "")
        assert _n(conn, "ledger_presencia_evento") == 0
        assert _n(conn, "ledger_event") == 3000

        r2 = sync_ledger(conn, recortada, ausencias_hasta=100)
        assert r2.ok
        assert r2.ausentes_nuevas == 60
        assert r2.limite_ausencias == 100
        assert "ausencias_hasta=100" in (r2.skip_reason or "")
        assert _n(conn, "ledger_presencia_evento") == 60
        assert len(_vigentes(conn)) == 2940


# ---------------------------------------------------------------------------
# P3. Corte a la mitad
# ---------------------------------------------------------------------------


@_skip_db
def test_p3_corte_a_la_mitad_no_deja_nada_y_el_reintento_completa(tmp_path, monkeypatch):
    with db_desde_template("orbit_a1_ing_corte", autocommit=True) as (conn, _dsn):
        snap = _snap(
            tmp_path / "corte.db",
            [
                _sale(dedupe_key="v|1"),
                _fee(dedupe_key="f|1"),
                _sale(order_id="702-2", dedupe_key="v|2"),
            ],
        )
        original = ledger._atribuir_ventas
        llamadas = {"n": 0}

        def revienta(*args, **kwargs):
            llamadas["n"] += 1
            if llamadas["n"] == 1:
                raise RuntimeError("corte a la mitad")
            return original(*args, **kwargs)

        monkeypatch.setattr(ledger, "_atribuir_ventas", revienta)
        with pytest.raises(RuntimeError, match="corte a la mitad"):
            sync_ledger(conn, snap)

        for tabla in (
            "ledger_event",
            "ledger_presencia_evento",
            "ledger_venta_desglose",
            "ledger_copia",
            "ledger_event_atribucion",
        ):
            assert _n(conn, tabla) == 0, f"{tabla} quedo a medias"
        ok, motivo, _, _ = _ultimo_run(conn)
        assert ok is False and "corte a la mitad" in (motivo or "")

        r = sync_ledger(conn, snap)
        assert r.ok and r.rows_written == 3
        assert _n(conn, "ledger_event") == 3
        assert _n(conn, "ledger_venta_desglose") == 2
        assert _n(conn, "ledger_copia") == 2
        assert len(_vigentes(conn)) == 3


# ---------------------------------------------------------------------------
# P4. La misma copia dos veces
# ---------------------------------------------------------------------------


@_skip_db
def test_p4_misma_copia_dos_veces_cero_filas_nuevas_en_el_libro(tmp_path):
    with db_desde_template("orbit_a1_ing_repite", autocommit=True) as (conn, _dsn):
        snap = _snap(
            tmp_path / "misma.db",
            [
                _sale(dedupe_key="v|1"),
                _fee(dedupe_key="f|1"),
                _fee(dedupe_key="r|1", event_type="refund", fee_category="refund", amount=-40.0),
                _fee(
                    dedupe_key="f|rev",
                    amount=12.0,
                    raw_payload=json.dumps({"source": "refund"}),
                ),
            ],
        )
        r1 = sync_ledger(conn, snap)
        assert r1.ok and r1.rows_written == 4
        conteos = {
            tabla: _n(conn, tabla)
            for tabla in (
                "ledger_event",
                "ledger_presencia_evento",
                "ledger_venta_desglose",
                "ledger_event_atribucion",
            )
        }
        assert conteos["ledger_venta_desglose"] == 1

        r2 = sync_ledger(conn, snap)
        assert r2.ok and r2.rows_written == 0
        assert r2.desgloses == 0 and r2.reversas == 0
        for tabla, antes in conteos.items():
            assert _n(conn, tabla) == antes, f"{tabla} cambio al repetir la copia"
        # ledger_copia es por corrida: la segunda corrida ok deja las suyas.
        assert _n(conn, "ledger_copia") == 4


# ---------------------------------------------------------------------------
# P5. Reversas
# ---------------------------------------------------------------------------


@_skip_db
def test_p5_reversas_identificadas_entran_y_las_demas_se_cuentan(tmp_path):
    with db_desde_template("orbit_a1_ing_p5", autocommit=True) as (conn, _dsn):
        filas = [
            _sale(dedupe_key="v|1"),
            _fee(
                dedupe_key="r|1",
                event_type="refund",
                fee_category="refund",
                amount=-40.0,
            ),
            _fee(dedupe_key="f|ref", amount=30.0, raw_payload=json.dumps({"source": "refund"})),
            _fee(
                dedupe_key="f|rev",
                amount=25.0,
                raw_payload=json.dumps({"source": "fee_reversal"}),
            ),
            _fee(
                dedupe_key="f|aud",
                amount=20.0,
                raw_payload=json.dumps({"source": "audit_backfill_jun10"}),
            ),
            # fuente desconocida
            _fee(dedupe_key="f|otra", amount=15.0, raw_payload=json.dumps({"source": "otra"})),
            # sin pedido
            _fee(
                dedupe_key="f|sinorden",
                order_id="",
                amount=10.0,
                raw_payload=json.dumps({"source": "refund"}),
            ),
            # sin reembolso en la copia
            _fee(
                dedupe_key="f|sinref",
                order_id="702-9",
                amount=12.0,
                raw_payload=json.dumps({"source": "refund"}),
            ),
        ]
        r = sync_ledger(conn, _snap(tmp_path / "p5.db", filas))
        assert r.ok
        assert r.rows_written == 5  # venta, reembolso y las tres reversas
        assert r.reversas == 3
        assert "3x positivo no identificado" in (r.skip_reason or "")
        reversas = {
            fila[0]: fila[1]
            for fila in conn.execute(
                "SELECT source_event_id, es_reversa FROM ledger_event"
            ).fetchall()
        }
        assert reversas == {
            "v|1": False,
            "r|1": False,
            "f|ref": True,
            "f|rev": True,
            "f|aud": True,
        }


# ---------------------------------------------------------------------------
# Un abono nunca cuenta sin su reembolso
# ---------------------------------------------------------------------------


def _refund(**kw) -> dict:
    base = {"event_type": "refund", "fee_category": "refund", "amount": -40.0}
    base.update(kw)
    return _fee(**base)


def _abono(**kw) -> dict:
    base = {"amount": 12.0, "raw_payload": json.dumps({"source": "refund"})}
    base.update(kw)
    return _fee(**base)


@_skip_db
def test_abono_y_su_refund_salen_juntos_y_vuelven_con_el(tmp_path):
    with db_desde_template("orbit_a1_ref_pareja", autocommit=True) as (conn, _dsn):
        refund = _refund(dedupe_key="r|1")
        abono = _abono(dedupe_key="f|a")
        pareja = _snap(tmp_path / "p1.db", [refund, abono])
        sin_refund = _snap(tmp_path / "p2.db", [abono])

        r1 = sync_ledger(conn, pareja)
        assert r1.ok and r1.rows_written == 2 and r1.reversas == 1
        assert _vigentes(conn) == {"r|1", "f|a"}

        r2 = sync_ledger(conn, sin_refund)
        assert r2.ok and r2.rows_written == 0 and r2.ausentes_nuevas == 2
        assert "1x positivo no identificado" in (r2.skip_reason or "")
        assert _vigentes(conn) == set()

        r3 = sync_ledger(conn, sin_refund)
        assert r3.ausentes_nuevas == 0 and r3.reaparecidas == 0
        assert _vigentes(conn) == set()

        r4 = sync_ledger(conn, pareja)
        assert r4.reaparecidas == 2
        assert _vigentes(conn) == {"r|1", "f|a"}


@_skip_db
def test_refund_no_valido_no_deja_entrar_su_abono(tmp_path):
    with db_desde_template("orbit_a1_ref_malo", autocommit=True) as (conn, _dsn):
        sin_llave = _snap(
            tmp_path / "a.db",
            [_refund(dedupe_key=None), _abono(dedupe_key="f|a")],
        )
        r1 = sync_ledger(conn, sin_llave)
        assert r1.ok and r1.rows_written == 0
        assert _vigentes(conn) == set()
        assert "1x sin dedupe_key" in (r1.skip_reason or "")
        assert "1x positivo no identificado" in (r1.skip_reason or "")

        moneda_mala = _snap(
            tmp_path / "b.db",
            [_refund(dedupe_key="r|2", currency="GBP"), _abono(dedupe_key="f|b")],
        )
        r2 = sync_ledger(conn, moneda_mala)
        assert r2.ok and r2.rows_written == 0
        assert _vigentes(conn) == set()
        assert "1x positivo no identificado" in (r2.skip_reason or "")


@_skip_db
def test_refund_ya_aceptado_que_llega_ilegible_conserva_su_abono(tmp_path):
    with db_desde_template("orbit_a1_ref_ilegible", autocommit=True) as (conn, _dsn):
        abono = _abono(dedupe_key="f|a")
        r1 = sync_ledger(conn, _snap(tmp_path / "ok.db", [_refund(dedupe_key="r|1"), abono]))
        assert r1.rows_written == 2

        ilegible = _snap(
            tmp_path / "mal.db",
            [_refund(dedupe_key="r|1", currency="GBP"), abono],
        )
        r2 = sync_ledger(conn, ilegible)
        assert r2.ok and r2.rows_written == 0
        assert r2.ausentes_nuevas == 0 and r2.reaparecidas == 0
        assert _vigentes(conn) == {"r|1", "f|a"}
        assert _n(conn, "ledger_presencia_evento") == 0


# ---------------------------------------------------------------------------
# Una sola llave
# ---------------------------------------------------------------------------


@_skip_db
def test_sin_dedupe_key_se_rechaza_y_se_cuenta(tmp_path):
    with db_desde_template("orbit_a1_ing_sinkey", autocommit=True) as (conn, _dsn):
        snap = _snap(
            tmp_path / "sinkey.db",
            [
                _sale(dedupe_key="v|1"),
                _sale(order_id="702-2", dedupe_key=None),
                _sale(order_id="702-3", dedupe_key="   "),
            ],
        )
        r = sync_ledger(conn, snap)
        assert r.ok and r.rows_written == 1
        assert "2x sin dedupe_key" in (r.skip_reason or "")
        assert _n(conn, "ledger_event") == 1


@_skip_db
def test_ausencias_usan_todas_las_llaves_de_la_copia_y_su_kind(tmp_path):
    with db_desde_template("orbit_a1_ing_llaves", autocommit=True) as (conn, _dsn):
        r1 = sync_ledger(
            conn,
            _snap(tmp_path / "a.db", [_fee(dedupe_key="k|1", amount=-20.0)]),
        )
        assert r1.rows_written == 1

        # Misma llave, ahora rechazada por el planificador: no es ausente.
        r2 = sync_ledger(
            conn,
            _snap(
                tmp_path / "b.db",
                [_fee(dedupe_key="k|1", amount=20.0, raw_payload=json.dumps({"source": "otra"}))],
            ),
        )
        assert r2.ausentes_nuevas == 0
        assert _vigentes(conn) == {"k|1"}
        assert "1x positivo no identificado" in (r2.skip_reason or "")

        # Misma llave con otro kind (venta): es otra llave; el cargo sale.
        r3 = sync_ledger(
            conn,
            _snap(tmp_path / "c.db", [_sale(dedupe_key="k|1")]),
        )
        assert r3.ausentes_nuevas == 1
        assert r3.rows_written == 1
        kinds = {
            (fila[0], fila[1])
            for fila in conn.execute(
                "SELECT kind::text, source_event_id FROM v_ledger_vigente"
            ).fetchall()
        }
        assert kinds == {("sale", "k|1")}


# ---------------------------------------------------------------------------
# El rol real de la ingesta: app_ingest (ORBIT_DSN_INGEST), no superusuario
# ---------------------------------------------------------------------------


@_skip_db
def test_sync_ledger_completo_con_set_role_app_ingest(tmp_path):
    """sync_ledger entero como app_ingest sobre la cadena completa: primera
    corrida con venta, comision, reversa y desglose; despues ausencia y
    reaparicion de la comision."""
    with db_desde_template("orbit_a1_ing_rol", autocommit=True) as (conn, _dsn):
        pid = conn.execute(
            "INSERT INTO product (odoo_sku, name) VALUES ('SKU-A1', 'Producto A1') RETURNING id"
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO listing (product_id, platform, external_id, seller_sku)"
            " VALUES (%s, 'amazon_mx', 'B0TESTASIN1', 'SKU-A1')",
            (pid,),
        )
        venta = json.dumps(
            {
                "ASIN": "B0TESTASIN1",
                "ItemPrice": _bloque("100.00"),
                "ItemTax": _bloque("16.00"),
                "QuantityShipped": 1,
            }
        )
        dia1 = [
            _sale(dedupe_key="v|1", raw_payload=venta),
            _fee(dedupe_key="f|1", amount=-20.0),
            _fee(dedupe_key="r|1", event_type="refund", fee_category="refund", amount=-40.0),
            _fee(dedupe_key="f|rev", amount=12.0, raw_payload=json.dumps({"source": "refund"})),
        ]
        sin_comision = [fila for fila in dia1 if fila.get("dedupe_key") != "f|1"]

        conn.execute("SET ROLE app_ingest")
        try:
            assert conn.execute("SELECT current_user").fetchone() == ("app_ingest",)
            r1 = sync_ledger(conn, _snap(tmp_path / "d1.db", dia1))
            r2 = sync_ledger(conn, _snap(tmp_path / "d2.db", sin_comision))
            r3 = sync_ledger(conn, _snap(tmp_path / "d3.db", dia1))
        finally:
            conn.execute("RESET ROLE")

        assert r1.ok and r1.rows_written == 4
        assert (r1.reversas, r1.desgloses, r1.ausentes_nuevas, r1.reaparecidas) == (1, 1, 0, 0)
        assert r2.ok and r2.rows_written == 0
        assert (r2.ausentes_nuevas, r2.reaparecidas) == (1, 0)
        assert r3.ok and r3.rows_written == 0
        assert (r3.ausentes_nuevas, r3.reaparecidas) == (0, 1)

        assert _n(conn, "ledger_event") == 4
        assert _n(conn, "ledger_venta_desglose") == 1
        assert _n(conn, "ledger_event_atribucion") == 1
        assert _n(conn, "ledger_presencia_evento") == 2
        assert _vigentes(conn) == {"v|1", "f|1", "r|1", "f|rev"}
        reversas = conn.execute(
            "SELECT source_event_id FROM ledger_event WHERE es_reversa"
        ).fetchall()
        assert [fila[0] for fila in reversas] == ["f|rev"]
        assert _n(conn, "ledger_copia") == 6


# ---------------------------------------------------------------------------
# ledger_copia y desglose
# ---------------------------------------------------------------------------


@_skip_db
def test_ledger_copia_por_grupo_sin_publicidad_y_con_el_mayor_created_at(tmp_path):
    with db_desde_template("orbit_a1_ing_copia", autocommit=True) as (conn, _dsn):
        snap = _snap(
            tmp_path / "copia.db",
            [
                _sale(dedupe_key="v|1", created_at="2026-12-31T02:30:02+00:00"),
                _fee(
                    platform="amazon_us",
                    dedupe_key="f|us",
                    amount=-5.0,
                    created_at="2026-12-30 10:00:00",
                ),
                _fee(
                    dedupe_key="f|ads",
                    fee_category="ads",
                    amount=-20.0,
                    created_at="2026-12-29 09:00:00",
                ),
                _sale(
                    platform="meli",
                    dedupe_key="m|1",
                    raw_payload="{}",
                    created_at="2026-12-28 08:00:00",
                ),
                _fee(
                    platform="meli",
                    dedupe_key="m|ads",
                    fee_category="ads",
                    amount=-10.0,
                    created_at="2027-01-01 07:00:00",
                ),
            ],
        )
        r = sync_ledger(conn, snap)
        assert r.ok and r.rows_written == 5
        copias = {
            grupo: (filas, maximo)
            for grupo, filas, maximo in conn.execute(
                "SELECT grupo, filas_leidas, max_created_at FROM ledger_copia"
            ).fetchall()
        }
        assert copias == {
            "amazon": (2, datetime(2026, 12, 31, 2, 30, 2, tzinfo=UTC)),
            "meli": (2, datetime(2027, 1, 1, 7, 0, 0, tzinfo=UTC)),
        }


@_skip_db
def test_desglose_llena_la_historia_de_una_venta_ya_ingerida(tmp_path):
    with db_desde_template("orbit_a1_ing_hist", autocommit=True) as (conn, _dsn):
        run = conn.execute(
            "INSERT INTO ingest_run (source) VALUES ('manual') RETURNING id"
        ).fetchone()[0]
        eid = conn.execute(
            "INSERT INTO ledger_event (platform, kind, event_date, order_id, amount,"
            " amount_currency, source_event_id, ingest_run_id)"
            " VALUES ('amazon_mx', 'sale', DATE '2026-12-01', '702-1', 116, 'MXN',"
            " 'v|hist', %s) RETURNING id",
            (run,),
        ).fetchone()[0]
        assert _n(conn, "ledger_venta_desglose") == 0

        r = sync_ledger(conn, _snap(tmp_path / "h.db", [_sale(dedupe_key="v|hist")]))
        assert r.ok and r.rows_written == 0
        assert r.desgloses == 1
        fila = conn.execute(
            "SELECT ledger_event_id, articulo, envio_cobrado, moneda::text,"
            " articulo_original, envio_cobrado_original, moneda_original::text"
            " FROM ledger_venta_desglose"
        ).fetchone()
        assert fila == (
            eid,
            Decimal("100.0000"),
            Decimal("0.0000"),
            "MXN",
            Decimal("100.0000"),
            Decimal("0.0000"),
            "MXN",
        )


# ---------------------------------------------------------------------------
# Fuente congelada: motivo en skip_reason sin tocar ok ni rows_skipped
# ---------------------------------------------------------------------------


@_skip_db
def test_fuente_congelada_deja_el_motivo_en_skip_reason(tmp_path):
    ahora = datetime.now(UTC)
    viejo = ahora - timedelta(days=10)
    with db_desde_template("orbit_a1_ing_congelada", autocommit=True) as (conn, _dsn):
        snap = _snap(
            tmp_path / "c.db",
            [
                _sale(dedupe_key="v|1", created_at=viejo.strftime("%Y-%m-%d %H:%M:%S")),
                _sale(
                    platform="meli",
                    dedupe_key="m|1",
                    raw_payload="{}",
                    created_at=ahora.strftime("%Y-%m-%dT%H:%M:%S+00:00"),
                ),
            ],
        )
        r = sync_ledger(conn, snap)
        assert r.ok is True and r.rows_skipped == 0
        assert f"fuente congelada amazon: ultimo dato {viejo.date()}" in (r.skip_reason or "")
        assert "fuente congelada meli" not in (r.skip_reason or "")


@_skip_db
def test_grupo_sin_created_at_legible_dice_sin_fecha(tmp_path):
    ahora = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S+00:00")
    with db_desde_template("orbit_a1_ing_sinfecha", autocommit=True) as (conn, _dsn):
        snap = _snap(
            tmp_path / "s.db",
            [
                _sale(dedupe_key="v|1", created_at=ahora),
                _sale(platform="meli", dedupe_key="m|1", raw_payload="{}", created_at=None),
            ],
        )
        r = sync_ledger(conn, snap)
        assert r.ok is True
        assert "fuente congelada amazon" not in (r.skip_reason or "")
        assert "fuente congelada meli: sin fecha" in (r.skip_reason or "")


# ---------------------------------------------------------------------------
# main: argumento y resumen
# ---------------------------------------------------------------------------


def test_main_ausencias_hasta_debe_ser_entero_positivo(tmp_path, capsys):
    ruta = tmp_path / "x.db"
    assert main(["--sqlite", str(ruta), "--ausencias-hasta", "0"]) == 2
    assert main(["--sqlite", str(ruta), "--ausencias-hasta", "-3"]) == 2
    assert "ausencias-hasta" in capsys.readouterr().err


@_skip_db
def test_main_snapshot_inexistente_deja_ingest_run_ok_false(tmp_path, monkeypatch, capsys):
    with db_desde_template("orbit_a1_ing_nofile", autocommit=True) as (conn, dsn):
        monkeypatch.setenv("ORBIT_DSN_INGEST", dsn)
        falta = tmp_path / "no-existe.db"
        assert main(["--sqlite", str(falta)]) == 1
        err = capsys.readouterr().err
        assert "snapshot inexistente" in err
        ok, motivo, _, _ = _ultimo_run(conn)
        assert ok is False and "snapshot inexistente" in (motivo or "")
        assert _n(conn, "ledger_copia") == 0


@_skip_db
def test_main_pasa_ausencias_hasta_y_resume_ausencias_reversas_y_desgloses(
    tmp_path, monkeypatch, capsys
):
    with db_desde_template("orbit_a1_ing_main", autocommit=True) as (conn, dsn):
        snap = _snap(tmp_path / "m.db", [_sale(dedupe_key="v|1")])
        monkeypatch.setenv("ORBIT_DSN_INGEST", dsn)
        assert main(["--sqlite", str(snap), "--ausencias-hasta", "700"]) == 0
        out = capsys.readouterr().out
        assert "ausentes_nuevas=0" in out
        assert "reaparecidas=0" in out
        assert "reversas=0" in out
        assert "desgloses=1" in out
        assert "ausencias_hasta=700" in out
        ok, motivo, _, _ = _ultimo_run(conn)
        assert ok is True
        assert "ausencias_hasta=700" in (motivo or "")
        copia = conn.execute("SELECT count(*) FROM ledger_copia WHERE grupo = 'amazon'").fetchone()[
            0
        ]
        assert copia == 1
