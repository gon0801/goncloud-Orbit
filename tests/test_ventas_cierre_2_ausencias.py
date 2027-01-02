"""VENTAS cierre, punto 2: el tope de ausencias no lo gasta un provisional
reemplazado por su definitiva en la misma copia.

Por la entrada real de la ingesta (`sync_ledger`) contra PostgreSQL y una
SQLite armada aqui: la pareja cerrada (cargo `fee_estimate` y etiqueta de
envio `LabmanLabelPurchase`) no consume el tope cuando su definitiva viene en
la copia; sin ella, o con ventas y cargos reales ausentes, se rechaza igual
que hoy. La copia vacia y la plataforma sin filas siguen rechazandose antes.
"""

from __future__ import annotations

import pytest
from test_schema import _postgres_obligatorio_ausente
from test_ventas_a1_ingesta import _fee, _lote, _n, _sale, _snap, _ultimo_run

from app.ledger import LedgerError, sync_ledger
from tests.helpers.pg import db_desde_template

pytestmark = pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable ORBIT_TEST_DSN/localhost:5432",
)

# 3000 vivos -> 1 % = 30, el tope es 50 (el numero no cambia).
_TOTAL = 3000
_REEMPLAZOS = 60  # mas que el tope: sin la regla nueva, se rechaza

_PAREJAS = pytest.mark.parametrize(
    ("categoria", "provisional", "definitiva"),
    [
        (
            "referral_fee",
            lambda i: f"amazon|fee_estimate|referral_fee|702-{i}",
            lambda i: f"amazon|finance|fee|702-{i}|SKU|Commission",
        ),
        (
            "shipping_fee",
            lambda i: f"amazon|finance|fee|702-{i}|SKU|LabmanLabelPurchase",
            lambda i: f"amazon|shipping_label|702-{i}|2026-12-01",
        ),
    ],
)


def _cargo(i: int, categoria: str, clave) -> dict:
    return _fee(order_id=f"702-{i}", fee_category=categoria, dedupe_key=clave(i), amount=-10.0)


def _presencias(conn) -> list[tuple]:
    return conn.execute(
        "SELECT e.source_event_id, p.estado FROM ledger_presencia_evento p"
        " JOIN ledger_event e ON e.id = p.ledger_event_id ORDER BY e.id"
    ).fetchall()


@_PAREJAS
def test_reemplazos_con_su_definitiva_no_gastan_el_tope(
    tmp_path, categoria, provisional, definitiva
):
    """Rojo antes: los 60 provisionales ausentes (60 > 50) detenian el libro;
    con su definitiva en la copia no gastan el tope y se marcan ausentes."""
    with db_desde_template("orbit_cierre2_reempl", autocommit=True) as (conn, _dsn):
        base = _lote(_TOTAL)
        inicial = _snap(
            tmp_path / "inicial.db",
            base + [_cargo(i, categoria, provisional) for i in range(_REEMPLAZOS)],
        )
        r1 = sync_ledger(conn, inicial)
        assert r1.ok and r1.rows_written == _TOTAL + _REEMPLAZOS

        copia = _snap(
            tmp_path / "copia.db",
            base + [_cargo(i, categoria, definitiva) for i in range(_REEMPLAZOS)],
        )
        r2 = sync_ledger(conn, copia)

        assert r2.ok and r2.rows_written == _REEMPLAZOS
        assert r2.ausentes_nuevas == _REEMPLAZOS
        assert r2.reaparecidas == 0
        presencia = _presencias(conn)
        assert len(presencia) == _REEMPLAZOS
        assert {estado for _, estado in presencia} == {"ausente"}
        assert {clave for clave, _ in presencia} == {provisional(i) for i in range(_REEMPLAZOS)}
        # la misma copia otra vez no escribe nada
        r3 = sync_ledger(conn, copia)
        assert r3.rows_written == 0 and r3.ausentes_nuevas == 0
        assert len(_presencias(conn)) == _REEMPLAZOS


@_PAREJAS
def test_los_mismos_reemplazos_sin_su_definitiva_se_rechazan(
    tmp_path, categoria, provisional, definitiva
):
    """Sin la definitiva en la copia el provisional si gasta el tope: la
    corrida se rechaza entera, como hoy."""
    with db_desde_template("orbit_cierre2_sin_def", autocommit=True) as (conn, _dsn):
        base = _lote(_TOTAL)
        r1 = sync_ledger(
            conn,
            _snap(
                tmp_path / "inicial.db",
                base + [_cargo(i, categoria, provisional) for i in range(_REEMPLAZOS)],
            ),
        )
        assert r1.ok

        with pytest.raises(LedgerError, match="ausencias nuevas"):
            sync_ledger(conn, _snap(tmp_path / "copia.db", base))

        ok, motivo, _, _ = _ultimo_run(conn)
        assert ok is False and "ausencias nuevas" in (motivo or "")
        assert _n(conn, "ledger_presencia_evento") == 0
        assert _n(conn, "ledger_event") == _TOTAL + _REEMPLAZOS


def test_definitiva_descartada_no_reemplaza_y_el_tope_rechaza(tmp_path):
    """Un cargo definitivo que la corrida descarta (signo positivo sin
    reversa) no queda en el libro: no reemplaza al provisional ausente, asi
    que las 60 ausencias gastan el tope y la corrida se rechaza sin marcas de
    ausencia ni cargos nuevos."""
    with db_desde_template("orbit_cierre2_descartada", autocommit=True) as (conn, _dsn):
        base = _lote(_TOTAL)
        r1 = sync_ledger(
            conn,
            _snap(
                tmp_path / "inicial.db",
                base
                + [
                    _cargo(i, "referral_fee", lambda i: f"amazon|fee_estimate|referral_fee|702-{i}")
                    for i in range(_REEMPLAZOS)
                ],
            ),
        )
        assert r1.ok and r1.rows_written == _TOTAL + _REEMPLAZOS

        descartadas = [
            _fee(
                order_id=f"702-{i}",
                fee_category="referral_fee",
                dedupe_key=f"amazon|finance|fee|702-{i}|SKU|Commission",
                amount=10.0,
            )
            for i in range(_REEMPLAZOS)
        ]
        with pytest.raises(LedgerError, match="ausencias nuevas"):
            sync_ledger(conn, _snap(tmp_path / "copia.db", base + descartadas))

        ok, motivo, _, _ = _ultimo_run(conn)
        assert ok is False and "ausencias nuevas" in (motivo or "")
        assert _n(conn, "ledger_presencia_evento") == 0
        assert _n(conn, "ledger_event") == _TOTAL + _REEMPLAZOS


def test_ventas_ausentes_se_rechazan(tmp_path):
    """Una venta ausente no es provisional: 60 > 50 detienen el libro."""
    with db_desde_template("orbit_cierre2_ventas", autocommit=True) as (conn, _dsn):
        base = _lote(_TOTAL)
        ventas = [
            _sale(order_id=f"702-S{i}", dedupe_key=f"amazon|sale|702-S{i}")
            for i in range(_REEMPLAZOS)
        ]
        r1 = sync_ledger(conn, _snap(tmp_path / "inicial.db", base + ventas))
        assert r1.ok and r1.rows_written == _TOTAL + _REEMPLAZOS

        with pytest.raises(LedgerError, match="ausencias nuevas"):
            sync_ledger(conn, _snap(tmp_path / "copia.db", base))

        ok, motivo, _, _ = _ultimo_run(conn)
        assert ok is False and "ausencias nuevas" in (motivo or "")
        assert _n(conn, "ledger_presencia_evento") == 0


def test_cargos_reales_ausentes_se_rechazan(tmp_path):
    """Un cargo definitivo ausente tampoco es provisional: se rechaza."""
    with db_desde_template("orbit_cierre2_cargos", autocommit=True) as (conn, _dsn):
        base = _lote(_TOTAL)
        cargos = [
            _fee(
                order_id=f"702-R{i}",
                fee_category="referral_fee",
                dedupe_key=f"amazon|finance|fee|702-R{i}|SKU|Commission",
                amount=-10.0,
            )
            for i in range(_REEMPLAZOS)
        ]
        r1 = sync_ledger(conn, _snap(tmp_path / "inicial.db", base + cargos))
        assert r1.ok and r1.rows_written == _TOTAL + _REEMPLAZOS

        with pytest.raises(LedgerError, match="ausencias nuevas"):
            sync_ledger(conn, _snap(tmp_path / "copia.db", base))

        ok, motivo, _, _ = _ultimo_run(conn)
        assert ok is False and "ausencias nuevas" in (motivo or "")
        assert _n(conn, "ledger_presencia_evento") == 0


def test_copia_vacia_y_plataforma_en_cero_se_siguen_rechazando(tmp_path):
    """Las guardas de siempre se evaluan igual y antes que el tope."""
    with db_desde_template("orbit_cierre2_guardas", autocommit=True) as (conn, _dsn):
        with pytest.raises(LedgerError, match="copia vacia"):
            sync_ledger(conn, _snap(tmp_path / "vacia.db", []))

        con_meli = _lote(_TOTAL) + [_fee(platform="meli", dedupe_key="meli|fee|1")]
        r1 = sync_ledger(conn, _snap(tmp_path / "llena.db", con_meli))
        assert r1.ok and r1.rows_written == _TOTAL + 1

        with pytest.raises(LedgerError, match="sin filas"):
            sync_ledger(conn, _snap(tmp_path / "amz.db", _lote(_TOTAL)))

        ok, motivo, _, _ = _ultimo_run(conn)
        assert ok is False and "meli" in (motivo or "")
        assert _n(conn, "ledger_presencia_evento") == 0
