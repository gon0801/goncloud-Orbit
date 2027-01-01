"""VENTAS 01 A1: un abono nunca cuenta sin su reembolso, por `sync_ledger` real.

Cada caso es una secuencia de copias de contabilidad y lo que queda en
`v_ledger_vigente` despues de cada una. Toda copia se ingiere dos veces: la
segunda corrida igual no escribe ni eventos ni presencia.
"""

from __future__ import annotations

import json

import pytest

from app.ledger import LedgerError, sync_ledger
from tests.helpers.pg import db_desde_template
from tests.test_ventas_a1_ingesta import _fee, _n, _sale, _skip_db, _snap, _vigentes


def _refund(llave: str | None, **kw) -> dict:
    base = {"event_type": "refund", "fee_category": "refund", "amount": -40.0}
    return _fee(dedupe_key=llave, **{**base, **kw})


def _abono(llave: str, **kw) -> dict:
    base = {"amount": 12.0, "raw_payload": json.dumps({"source": "refund"})}
    return _fee(dedupe_key=llave, **{**base, **kw})


_VENTA = _sale(dedupe_key="v|1")
_R1 = _refund("r|1")
_R2 = _refund("r|2", amount=-5.0)
_COMISION = _abono("f|a")
_POSITIVO = _abono("r|+", event_type="refund", fee_category="refund")
_AJENO = [_refund("r|9", order_id="702-9"), _abono("f|9", order_id="702-9")]
_ILEGIBLE = {"currency": "GBP"}

_CASOS = {
    "abono_fee": [
        ([_R1, _COMISION], {"r|1", "f|a"}),
        ([_COMISION], set()),
        ([_R1, _COMISION], {"r|1", "f|a"}),
    ],
    "abono_refund_positivo": [
        ([_R1, _POSITIVO], {"r|1", "r|+"}),
        ([_POSITIVO], set()),
        ([_R1, _POSITIVO], {"r|1", "r|+"}),
    ],
    "varios_abonos": [
        ([_R1, _COMISION, _POSITIVO, *_AJENO], {"r|1", "f|a", "r|+", "r|9", "f|9"}),
        ([_COMISION, _POSITIVO, *_AJENO], {"r|9", "f|9"}),
        ([_R1, _COMISION, _POSITIVO, *_AJENO], {"r|1", "f|a", "r|+", "r|9", "f|9"}),
    ],
    "dos_reembolsos_sale_uno": [
        ([_R1, _R2, _POSITIVO], {"r|1", "r|2", "r|+"}),
        ([_R2, _POSITIVO], {"r|2", "r|+"}),
        ([_POSITIVO], set()),
    ],
    "reembolso_cambia_de_llave": [
        ([_R1, _POSITIVO], {"r|1", "r|+"}),
        ([_R2, _POSITIVO], {"r|2", "r|+"}),
    ],
    "reembolso_nuevo_rescata_abono_ausente": [
        ([_R1, _POSITIVO], {"r|1", "r|+"}),
        ([_POSITIVO], set()),
        ([_R2, _POSITIVO], {"r|2", "r|+"}),
    ],
    "reembolso_sin_llave": [([_refund(None), _COMISION, _POSITIVO], set())],
    "reembolso_moneda_mala": [([_refund("r|1", **_ILEGIBLE), _COMISION, _POSITIVO], set())],
    "reembolso_aceptado_llega_ilegible": [
        ([_R1, _COMISION, _POSITIVO], {"r|1", "f|a", "r|+"}),
        ([_refund("r|1", **_ILEGIBLE), _COMISION, _POSITIVO], {"r|1", "f|a", "r|+"}),
    ],
    "fila_ordinaria_ilegible": [
        ([_fee(dedupe_key="f|1")], {"f|1"}),
        ([_fee(dedupe_key="f|1", **_ILEGIBLE)], {"f|1"}),
    ],
    "sale_solo_el_abono": [
        ([_R1, _COMISION, _POSITIVO], {"r|1", "f|a", "r|+"}),
        ([_R1], {"r|1"}),
    ],
    # El libro no se edita: la llave sigue valiendo +12 aunque la copia diga -12.
    "abono_cambia_de_signo_en_la_copia": [
        ([_R1, _POSITIVO], {"r|1", "r|+"}),
        ([_refund("r|+", amount=-12.0), _COMISION], set()),
    ],
}


@_skip_db
@pytest.mark.parametrize("caso", _CASOS)
def test_abono_cuenta_solo_con_su_reembolso(tmp_path, caso):
    with db_desde_template("orbit_a1_abonos", autocommit=True) as (conn, _dsn):
        for i, (filas, esperado) in enumerate(_CASOS[caso]):
            copia = _snap(tmp_path / f"{i}.db", [_VENTA, *filas])
            assert sync_ledger(conn, copia).ok
            assert _vigentes(conn) == {"v|1", *esperado}, f"copia {i}"
            antes = _n(conn, "ledger_event"), _n(conn, "ledger_presencia_evento")
            otra = sync_ledger(conn, copia)
            assert (otra.rows_written, otra.ausentes_nuevas, otra.reaparecidas) == (0, 0, 0)
            assert (_n(conn, "ledger_event"), _n(conn, "ledger_presencia_evento")) == antes


@_skip_db
def test_la_guarda_cuenta_los_abonos_que_salen_y_no_las_altas_de_la_corrida(tmp_path):
    """26 pedidos pierden su reembolso: 52 ausencias nuevas contra un limite de
    50. Diez mil altas en la misma copia no suben ese limite."""
    pedidos = [f"702-{i}" for i in range(26)]
    refunds = [_refund(f"r|{p}", order_id=p) for p in pedidos]
    abonos = [_abono(f"a|{p}", order_id=p) for p in pedidos]
    altas = [_fee(dedupe_key=f"n|{i}", order_id="") for i in range(10_000)]
    with db_desde_template("orbit_a1_abonos_guarda", autocommit=True) as (conn, _dsn):
        sync_ledger(conn, _snap(tmp_path / "a.db", [*refunds, *abonos]))
        with pytest.raises(LedgerError, match="52 > limite 50"):
            sync_ledger(conn, _snap(tmp_path / "b.db", [*abonos, *altas]))
        assert _n(conn, "ledger_event") == 52
        assert _n(conn, "ledger_presencia_evento") == 0
