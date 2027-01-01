"""La regla de la cola (A6): que atiende el barrido y que justifica un ejecutor extra.

Difieren a proposito en una sola fila: la `released` que ya dejo su motivo en
`decision_sin_aplicar` se reevalua en el barrido, pero no abre un ejecutor."""

from __future__ import annotations

import datetime as dt

import pytest
from test_apply_cola import (
    _db_temporal,
    _decision_corte,
    _encola_fila,
    _semilla,
    _skip_db,
)

from app import apply_cola, cycle_persistencia


@_skip_db
@pytest.mark.parametrize(
    ("estado", "modo", "vence_en_horas", "con_registro", "barrido", "plan"),
    [
        ("pending_veto", "live", -1, False, True, True),
        ("pending_veto", "live", -1, True, True, True),
        ("released", "live", -1, False, True, True),
        ("released", "live", -1, True, True, False),
        ("pending_veto", "live", 1, False, False, False),
        ("pending_veto", "shadow", -1, False, False, False),
    ],
)
def test_a6_barrido_y_plan_del_dia(estado, modo, vence_en_horas, con_registro, barrido, plan):
    with _db_temporal("orbit_cola_regla") as conn:
        semilla = _semilla(conn)
        ahora = semilla["ahora"]
        decision = _decision_corte(
            conn, semilla["ciclo_dec"], semilla["config"], semilla["kw"], "pause"
        )
        fila = _encola_fila(
            conn,
            decision,
            semilla["kw"],
            "pause",
            modo=modo,
            vence=ahora + dt.timedelta(hours=vence_en_horas),
        )
        if estado == "released":
            conn.execute(apply_cola._SQL_LIBERA, (fila,))
        if con_registro:
            conn.execute(
                "INSERT INTO decision_sin_aplicar (decision_id, cycle_id, motivo)"
                " VALUES (%s, %s, 'sin_respuesta')",
                (decision, semilla["ciclo_ejec"]),
            )
        origen = conn.execute(
            "INSERT INTO optimizer_cycle (mode, platform, notes)"
            " VALUES ('live', 'amazon_us', '{\"apply\": {\"completo\": true}}') RETURNING id"
        ).fetchone()[0]
        conn.execute(
            "UPDATE optimizer_cycle SET status = 'done', finished_at = %s,"
            " decision_committed_at = %s WHERE id = %s",
            (ahora, ahora, origen),
        )

        atendidas = conn.execute(apply_cola._SQL_VENCIDAS, ("amazon_us", ahora)).fetchall()
        assert [f[0] for f in atendidas] == ([fila] if barrido else [])
        abre = cycle_persistencia._plan_de_hoy(conn, "amazon_us", ahora=ahora).origen is not None
        assert abre is plan
        assert apply_cola.hay_cortes_sin_atender(conn, "amazon_us", ahora) is plan
        assert apply_cola.hay_cortes_sin_atender(conn, "amazon_us", None) is plan
