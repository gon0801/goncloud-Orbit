"""Reconciliacion del ledger de bids sin sello y ambiguos (ORBIT 04 / TEMPORADA 01 B).

Extraido de `app/apply.py` (Ola D3a). No importa `app.ads.write` en runtime:
consume el cliente lazy de `Aplicador`.
"""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal
from typing import TYPE_CHECKING, NamedTuple

import psycopg

from app.ads.client import AdsApiError
from app.apply_cuota import (
    _SQL_INTENTOS_BID_SIN_SELLO,
    MOTIVO_ENTIDAD_NO_DECISORA,
    MOTIVO_PERDIDA,
    RESULTADO_ANCESTRO_NO_ENABLED,
    gate_ancestros,
    registra_sin_aplicar,
)
from app.apply_estados import (
    RESULTADO_NO_APLICADO,
    EstadoCambio,
    transicion_desde_error,
)
from app.apply_store import (
    _KINDS_DECISORAS,
    _actualiza_cache,
    _bid_de_fila,
    _fila_de_readback,
    _identidad,
    _ledger,
    _sella_ledger,
)
from app.db import tx_durable
from app.optimizer.recuperacion import TOLERANCIA_CADENA

if TYPE_CHECKING:
    from app.apply import Aplicador

# TEMPORADA 01 B (revision): intentos SELLADOS con lectura ambigua y sin
# desenlace. Amazon puede haber APLICADO el cambio: se reconcilian con GET
# fresco JAMAS reenviando el PUT.
_SQL_INTENTOS_BID_AMBIGUOS_SIN_DESENLACE = """
SELECT a.id, a.decision_id, d.ad_entity_id, d.old_value, d.new_value,
       d.value_currency, TRUE AS sellado
  FROM apply_attempt a
  JOIN decision d         ON d.id = a.decision_id AND d.kind = 'bid'
  JOIN ad_entity k        ON k.id = d.ad_entity_id
 WHERE a.tipo = 'normal' AND a.finished_at IS NOT NULL
   AND a.resultado = 'fallo:readback_ambiguo'
   AND k.platform = %s::platform
   AND NOT EXISTS (SELECT 1 FROM decision_application da WHERE da.decision_id = d.id)
   AND NOT EXISTS (SELECT 1 FROM decision_sin_aplicar sa WHERE sa.decision_id = d.id)
 ORDER BY a.started_at, a.id
"""

_SQL_EFECTO_TEMPORADA_ABIERTO = """
SELECT EXISTS (
    SELECT 1 FROM temporada_efecto te
     WHERE te.decision_id = %s AND te.cerrado_el IS NULL
)
"""


def _con_efecto_temporada_abierto(conn: psycopg.Connection, decision_id: int) -> bool:
    return bool(conn.execute(_SQL_EFECTO_TEMPORADA_ABIERTO, (decision_id,)).fetchone()[0])


class IntentoBid(NamedTuple):
    """Un PUT de puja sin desenlace; `sellado`: su fila ya no admite otro sello."""

    id_attempt: int
    decision_id: int
    ad_entity_id: int
    old_value: Decimal | None
    new_value: Decimal | None
    moneda: str | None
    sellado: bool


def _sella(
    conn: psycopg.Connection,
    aplicador: Aplicador,
    intento: IntentoBid,
    resultado: str,
    *,
    ack: dict | None = None,
    probe: dict | None = None,
) -> None:
    """Sella el intento abierto; si ya estaba sellado, sella una fila `probe`
    nueva. Dentro de la transaccion y solo con el claim en poder de este owner."""
    aplicador.exige_dueno()
    id_fila = intento.id_attempt
    if intento.sellado:
        id_fila = _ledger(conn, intento.decision_id, "probe", probe, quota_cobrada=False)
    _sella_ledger(conn, id_fila, ack=ack, resultado=resultado)


def _cierra_sin_leer(
    conn: psycopg.Connection,
    aplicador: Aplicador,
    intento: IntentoBid,
    resultado: str,
    motivo: str | None = None,
) -> None:
    """Sin lectura no se resuelve nada: un intento ya sellado no se toca."""
    if intento.sellado:
        return
    with tx_durable(conn):
        _sella(conn, aplicador, intento, resultado)
        if motivo is not None:
            detalle = {"sello": resultado}
            registra_sin_aplicar(
                conn, intento.decision_id, aplicador.cycle_id_ejecutor, motivo, detalle=detalle
            )


# Ejecutores distintos con una lectura completa sin puja visible antes de darla por perdida.
CICLOS_SIN_PUJA = 3

_SQL_CICLOS_SIN_PUJA = """
SELECT count(DISTINCT request_payload->>'ciclo') FROM apply_attempt
 WHERE decision_id = %s AND tipo = 'probe' AND resultado = 'ok:sin_puja_visible'
"""


def _anota_sin_puja(conn: psycopg.Connection, aplicador: Aplicador, intento: IntentoBid) -> None:
    """Una lectura completa que no muestra la puja: Amazon puede ir atrasado.
    La decision se cierra como perdida hasta la de un tercer ejecutor."""
    with tx_durable(conn):
        aplicador.exige_dueno()
        id_probe = _ledger(
            conn,
            intento.decision_id,
            "probe",
            {"ciclo": aplicador.cycle_id_ejecutor},
            quota_cobrada=False,
        )
        _sella_ledger(conn, id_probe, ack=None, resultado="ok:sin_puja_visible")
        lecturas = conn.execute(_SQL_CICLOS_SIN_PUJA, (intento.decision_id,)).fetchone()[0]
        if lecturas < CICLOS_SIN_PUJA:
            return
        sello = "fallo:readback_ambiguo"
        if not intento.sellado:
            sello = "fallo:readback_sin_bid"
            _sella(conn, aplicador, intento, sello)
        registra_sin_aplicar(
            conn,
            intento.decision_id,
            aplicador.cycle_id_ejecutor,
            MOTIVO_PERDIDA,
            detalle={"sello": sello},
        )


def reconcilia_bids(
    conn: psycopg.Connection,
    aplicador: Aplicador,
    platform: str,
    *,
    bid_quantizado: Callable[[Decimal], Decimal],
) -> tuple[int, int]:
    """Reconciliacion del ledger de BIDS (ADV-04) de UNA plataforma, con GET
    fresco: JAMAS reenvia el PUT.

    PRIMERO los intentos sellados-ambiguos sin desenlace (TEMPORADA 01 B);
    despues los sin sello. Devuelve (confirmadas, fallidas)."""
    confirmadas = fallidas = 0
    cliente = None
    for consulta in (_SQL_INTENTOS_BID_AMBIGUOS_SIN_DESENLACE, _SQL_INTENTOS_BID_SIN_SELLO):
        for fila in conn.execute(consulta, (platform,)).fetchall():
            intento = IntentoBid(*fila)
            if gate_ancestros(conn, intento.ad_entity_id) is not None:
                # Con un efecto de temporada abierto el intento se queda sin sello.
                if not _con_efecto_temporada_abierto(conn, intento.decision_id):
                    _cierra_sin_leer(
                        conn,
                        aplicador,
                        intento,
                        RESULTADO_ANCESTRO_NO_ENABLED,
                        MOTIVO_ENTIDAD_NO_DECISORA,
                    )
                fallidas += 1
                continue
            if cliente is None:
                cliente = aplicador._cliente()
            identidad = _identidad(conn, intento.ad_entity_id)
            if (
                identidad is None
                or identidad[0] not in _KINDS_DECISORAS
                or intento.new_value is None
            ):
                _cierra_sin_leer(
                    conn,
                    aplicador,
                    intento,
                    "fallo:reconciliado_sin_identidad",
                    MOTIVO_ENTIDAD_NO_DECISORA,
                )
                fallidas += 1
                continue
            kind, external_id = identidad
            _, path, contenedor, param = _KINDS_DECISORAS[kind]
            try:
                hoja = _fila_de_readback(
                    cliente, path, contenedor, param, external_id, exige_completa=True
                )
            except AdsApiError as exc:
                if transicion_desde_error(EstadoCambio.INCIERTO, exc).propaga_aborto:
                    raise
                _cierra_sin_leer(conn, aplicador, intento, "fallo:readback_ambiguo")
                fallidas += 1
                continue
            leido = _bid_de_fila(hoja)
            if leido is None:
                _anota_sin_puja(conn, aplicador, intento)
                fallidas += 1
                continue
            if leido == bid_quantizado(intento.new_value):
                resultado = "ok:reconciliado"
                confirmadas += 1
            else:
                anterior = intento.old_value
                sigue_igual = anterior is not None and abs(leido - anterior) <= TOLERANCIA_CADENA
                resultado = RESULTADO_NO_APLICADO if sigue_igual else "fallo:divergencia_readback"
                fallidas += 1
            ack = {"fuente": "readback", "bid": str(leido)}
            with tx_durable(conn):
                _sella(conn, aplicador, intento, resultado, ack=ack, probe={"leido": str(leido)})
                if resultado == RESULTADO_NO_APLICADO:
                    sello = "fallo:readback_ambiguo" if intento.sellado else resultado
                    registra_sin_aplicar(
                        conn,
                        intento.decision_id,
                        aplicador.cycle_id_ejecutor,
                        MOTIVO_PERDIDA,
                        detalle={"sello": sello, "leido": str(leido)},
                    )
                else:
                    verificada = resultado == "ok:reconciliado"
                    aplicador.confirma_cercada(intento.decision_id, ack, verificada, leido=leido)
                _actualiza_cache(conn, intento.ad_entity_id, leido, intento.moneda)
    return (confirmadas, fallidas)
