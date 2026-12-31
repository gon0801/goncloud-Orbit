"""Persistencia cohesiva del ciclo (E1 de ads-motor-fixes-01).

Concentra el SQL y los helpers durables del ciclo: envelope (plan del dia,
abrir/cerrar/señalar/fallido/marca aplicado, rastro), decisiones, targets,
reactivaciones, evaluaciones TX3 y sello de TX3. El orquestador
(`app/cycle.py`) conserva el claim, el latido y la decision de cuando abrir o
cerrar cada transaccion.

Movido desde `app/cycle.py` y `app/cycle_sombra.py` sin reescribir su
semantica (goldens identicos en `tests/test_cycle_goldens.py`).
"""

from __future__ import annotations

import datetime as dt
import json
import logging
from collections import Counter
from dataclasses import dataclass
from typing import TYPE_CHECKING

import psycopg
from psycopg.errors import LockNotAvailable
from psycopg.types.json import Json

from app import lock, productos_io, temporada_io
from app.cycle_serializacion import _Pendiente
from app.optimizer import temporada
from app.optimizer.caso import _a_json as _caso_json

if TYPE_CHECKING:
    from app.cycle_grupos import _Contadores
    from app.cycle_sombra import _ProductosCiclo

# Mismo canal de log que el orquestador: la operacion y las pruebas leen el
# aviso del cierre ignorado en `app.cycle`.
_logger = logging.getLogger("app.cycle")


# Origen de hoy: el ultimo ciclo dueno de sus decisiones (`resume_of` NULL) con
# la TX3 comprometida hoy. El dia lo mide el reloj de la base porque el sello
# lleva ese reloj. `pendientes` pregunta a la vista de auditoria si alguna de
# sus decisiones sigue sin desenlace y sin fila en la cola: es lo que un
# ejecutor puede completar. Un ciclo muerto antes de TX3 no tiene sello y no
# cuenta: hoy se puede decidir de nuevo. `vencidos`: un corte live ya salio de
# su veto, o un ejecutor lo solto y no llego a revisarlo. Una fila que espera a
# proposito deja fila en decision_sin_aplicar y no cuenta.
_SQL_ORIGEN_HOY = """
SELECT c.id, c.mode, c.status,
       EXISTS (SELECT 1 FROM v_decision_huerfana h
                WHERE h.cycle_id = c.id AND h.origen = 'huerfana') AS pendientes,
       CASE WHEN c.notes IS NOT NULL AND left(ltrim(c.notes), 1) = '{'
            THEN coalesce(c.notes::jsonb #> '{apply,completo}', 'false'::jsonb)
            ELSE 'false'::jsonb END = 'true'::jsonb AS completo,
       EXISTS (SELECT 1 FROM apply_queue q
                WHERE q.platform = c.platform AND q.modo = 'live'
                  AND ((q.estado = 'pending_veto'
                        AND q.vence_el <= coalesce(%s::timestamptz, now()))
                    OR (q.estado = 'released'
                        AND NOT EXISTS (SELECT 1 FROM decision_sin_aplicar sa
                                         WHERE sa.decision_id = q.decision_id)))) AS vencidos
  FROM optimizer_cycle c
 WHERE c.motor = 'ads_optimizer' AND c.platform = %s::platform
   AND c.resume_of IS NULL
   AND (c.decision_committed_at AT TIME ZONE 'UTC')::date
       = (coalesce(%s::timestamptz, now()) AT TIME ZONE 'UTC')::date
 ORDER BY c.id DESC
 LIMIT 1
"""


class CicloOcupado(Exception):
    """El claim del lock se perdio: hay un ciclo vigente de OTRO owner."""


@dataclass(frozen=True)
class _PlanHoy:
    """Lo que le toca a un horario para una plataforma. Nunca los dos a la vez:
    `origen` es el ciclo de hoy con decisiones live sin completar o con fases
    sin terminar (el horario abre un ejecutor ligado a el); `motivo` es la
    razon por la que hoy no se abre nada."""

    origen: int | None = None
    motivo: str | None = None


def _plan_de_hoy(
    conn: psycopg.Connection, platform: str, *, ahora: dt.datetime | None = None
) -> _PlanHoy:
    """El plan del dia para `platform` (ARREGLOS 05 A.2).

    Manda el claim, no la edad de 3 h: un `running` huerfano no bloquea nada
    porque su lock vence y el siguiente horario lo reclama. Un ciclo cerrado
    hoy sin decisiones pendientes significa que ya se decidio. Un ciclo cuyo
    apply no termino deja decisiones sin desenlace o fases incompletas, y eso
    (no su estado) es lo que abre un ejecutor en el horario siguiente. Tambien
    lo abre un corte cuyo veto vencio despues de ese ciclo.

    `ahora` es el reloj de la corrida y da el dia (UTC). Sin el, el de la base:
    es el que usa el cron y el de las consultas sueltas."""
    fila = conn.execute(_SQL_ORIGEN_HOY, (ahora, platform, ahora)).fetchone()
    if fila is None:
        return _PlanHoy()
    id_origen, mode, status, pendientes, completo, vencidos = fila
    if mode == "live" and (pendientes or not completo or vencidos):
        return _PlanHoy(origen=id_origen)
    return _PlanHoy(
        motivo=f"cycle {platform}: ya hay un ciclo {status} hoy; espera al siguiente horario"
    )


# El ejecutor que termina sin fallo marca el origen: sus fases ya corrieron.
# `apply` puede no existir en las notas del origen (murio antes de la fase),
# asi que el objeto se arma completo en vez de jsonb_set sobre un camino corto.
_SQL_MARCA_APLICADO = """
UPDATE optimizer_cycle
   SET notes = jsonb_set(
           coalesce(notes::jsonb, '{}'::jsonb), '{apply}',
           coalesce(notes::jsonb #> '{apply}', '{}'::jsonb) || '{"completo": true}'::jsonb
       )::text
 WHERE id = %s
"""


def _marca_aplicado(conn: psycopg.Connection, origen: int) -> None:
    conn.execute(_SQL_MARCA_APLICADO, (origen,))


def _dumps(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, default=str)


_SQL_RASTRO = """
UPDATE optimizer_cycle
   SET status = 'failed', finished_at = now(),
       notes = coalesce(notes || E'\n', '')
            || 'rastro: ciclo muerto (lock expirado, reclamado por ' || %s || ')'
 WHERE motor = 'ads_optimizer' AND platform = %s::platform
   AND status = 'running' AND id <> %s
RETURNING id
"""

_SQL_ABRIR_ENVELOPE = """
INSERT INTO optimizer_cycle (motor, mode, platform, resume_of)
VALUES ('ads_optimizer', %s, %s::platform, %s)
RETURNING id
"""

# Cierre de la TX3: la MISMA sentencia cierra el envelope y sella que sus
# decisiones quedaron comprometidas (ARREGLOS 05 A.2), aunque sean cero. El
# sello lleva el RELOJ DE LA DECISION de esa corrida, acotado al ahora de la
# base: es el mismo reloj que fecha las decisiones y el que rige su vigencia.
# Con la hora de la base, un ciclo corrido con `--decided-at` de ayer pero
# terminado hoy pasaria por la decision de hoy y suprimiria el origen de hoy.
# Si el envelope ya no es `running`, otro owner lo reclamo y dejo el rastro:
# ninguna fila vuelve y la transaccion entera se deshace, decisiones incluidas.
_SQL_CERRAR_TX3 = """
UPDATE optimizer_cycle
   SET status = %s, finished_at = now(), decisions_count = %s, notes = %s,
       decision_committed_at = least(%s::timestamptz, now())
 WHERE id = %s AND status = 'running'
RETURNING id
"""

# Cierre sin sello: la escalera off, o el cierre final de un ejecutor (que no
# decide, asi que no compromete decisiones).
_SQL_CERRAR_ENVELOPE = """
UPDATE optimizer_cycle
   SET status = %s, finished_at = now(), decisions_count = %s, notes = %s
 WHERE id = %s AND status = 'running'
"""

_SQL_SELLAR_FALLIDO = """
UPDATE optimizer_cycle
   SET status = 'failed', finished_at = now(), notes = %s
 WHERE id = %s AND status = 'running'
"""

_SQL_CONFIG_RECIENTE = "SELECT id, settings FROM config_version ORDER BY id DESC LIMIT 1"

_SQL_INSERT_DECISION = """
INSERT INTO decision (cycle_id, ad_entity_id, kind, decided_at, config_version_id,
                      data_observed_at, window_start, window_end, search_term,
                      old_value, new_value, value_currency, inputs,
                      evaluacion_producto_id)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
"""


def _config_reciente(conn: psycopg.Connection) -> tuple[int | None, dict]:
    fila = conn.execute(_SQL_CONFIG_RECIENTE).fetchone()
    if fila is None:
        return (None, {})
    return (fila[0], fila[1])


def _abre_envelope(
    conn: psycopg.Connection, modo: str, platform: str, *, resume_of: int | None = None
) -> int:
    """Abre el envelope de esta corrida: origen nuevo, o ejecutor de `resume_of`."""
    return conn.execute(_SQL_ABRIR_ENVELOPE, (modo, platform, resume_of)).fetchone()[0]


# Dentro de la TX3, antes de sellar: la fila del claim BLOQUEADA. El cierre se
# serializa con la toma del claim del sucesor (ARREGLOS 05 A, revision): quien
# claima actualiza esa misma fila y espera a que la TX3 comprometa, asi que su
# plan ya ve el sello; y una TX3 cuyo claim cambio de dueno no se compromete.
_SQL_CLAIM_EN_TX3 = "SELECT owner FROM ads_optimizer_lock WHERE job_key = %s FOR UPDATE"


def _compromete_tx3(
    conn: psycopg.Connection,
    cycle_id: int,
    status: str,
    decisions_count: int,
    notas: str,
    *,
    decided_at: dt.datetime,
    job_key: str,
    owner: str,
) -> None:
    """Cierra el envelope en la TX3 que inserto sus decisiones y lo sella con
    el reloj de la decision de la corrida.

    Corre DENTRO de esa transaccion. Antes de sellar comprueba y bloquea la
    fila del claim: si ya no nombra a este owner (un sucesor lo tomo al vencer
    el TTL, o el claim se solto) levanta `CicloOcupado`. Lo mismo si el
    envelope ya no es `running` (el sucesor lo marco con el rastro). En ambos
    casos la transaccion se deshace y ese proceso no deja decisiones
    comprometidas: nunca dos origenes el mismo dia."""
    lock.acota_espera_de_cerrojos(conn)
    try:
        dueno = conn.execute(_SQL_CLAIM_EN_TX3, (job_key,)).fetchone()
    except LockNotAvailable as exc:
        raise CicloOcupado(
            f"claim {job_key} retenido por otra transaccion:"
            f" su TX3 del ciclo {cycle_id} no se compromete"
        ) from exc
    if dueno is None or dueno[0] != owner:
        raise CicloOcupado(
            f"el claim {job_key} ya no es de este owner ({owner}):"
            f" su TX3 del ciclo {cycle_id} no se compromete"
        )
    fila = conn.execute(
        _SQL_CERRAR_TX3, (status, decisions_count, notas, decided_at, cycle_id)
    ).fetchone()
    if fila is None:
        raise CicloOcupado(
            f"el ciclo {cycle_id} ya no esta running (otro owner lo reclamo):"
            " su TX3 no se compromete"
        )


def _cierra_rastro(
    conn: psycopg.Connection, owner: str, platform: str, ciclo_nuevo: int
) -> list[int]:
    filas = conn.execute(_SQL_RASTRO, (owner, platform, ciclo_nuevo)).fetchall()
    return [fila[0] for fila in filas]


def _inserta_decisiones(
    conn: psycopg.Connection,
    cycle_id: int,
    config_version_id: int,
    decided_at: dt.datetime,
    pendientes: list[_Pendiente],
    ids_evaluacion: dict[int, int] | None = None,
) -> list[int]:
    """Inserta las decisiones y devuelve sus ids en el mismo orden de `pendientes`."""
    if not pendientes:
        return []
    ids_evaluacion = ids_evaluacion or {}
    filas = [
        (
            cycle_id,
            p.ad_entity_id,
            p.kind,
            decided_at,
            config_version_id,
            p.data_observed_at,
            p.window_start,
            p.window_end,
            p.search_term,
            p.old_value,
            p.new_value,
            p.value_currency,
            Json(p.inputs, dumps=_dumps),
            ids_evaluacion[p.evaluacion_producto] if p.evaluacion_producto is not None else None,
        )
        for p in pendientes
    ]
    conn.cursor().executemany(_SQL_INSERT_DECISION, filas)
    return [
        fila[0]
        for fila in conn.execute(
            "SELECT id FROM decision WHERE cycle_id = %s ORDER BY id", (cycle_id,)
        ).fetchall()
    ]


_SQL_TEMPORADA_CICLO = """
SELECT count(*) FILTER (
           WHERE d.inputs->>'motivo' = 'entra_temporada_baja'
             AND EXISTS (SELECT 1 FROM decision_application da
                          WHERE da.decision_id = d.id AND da.verify_ok IS TRUE)
       ) AS entradas,
       count(*) FILTER (
           WHERE d.inputs->>'motivo' = 'sale_temporada_baja'
             AND EXISTS (SELECT 1 FROM decision_application da
                          WHERE da.decision_id = d.id AND da.verify_ok IS TRUE)
       ) AS regresos,
       count(*) FILTER (
           WHERE NOT EXISTS (SELECT 1 FROM decision_application da
                              WHERE da.decision_id = d.id)
             AND NOT EXISTS (SELECT 1 FROM decision_sin_aplicar sa
                              WHERE sa.decision_id = d.id)
       ) AS pendientes
  FROM decision d
 WHERE d.cycle_id = %s AND d.kind = 'bid'
   AND d.inputs->>'motivo' IN ('entra_temporada_baja', 'ajusta_temporada_baja',
                               'sale_temporada_baja')
"""


_SQL_EXCLUSIONES_APLICADAS = """
SELECT DISTINCT x.ad_entity_id
  FROM temporada_exclusion x
  JOIN decision d ON d.id = x.decision_id
 WHERE d.cycle_id = %s
   AND d.inputs->>'motivo' = 'entra_temporada_baja'
   AND x.motivo = 'mano_del_dueno'
"""


def pendiente_reactivacion(
    r: temporada_io.Reactivacion, estacion: temporada.Estacion, *, decidido_el: dt.datetime
) -> _Pendiente:
    """Decision kind 'resume' (sin dinero): reactiva la pausa que Orbit hizo en
    una baja ya cerrada. `inputs` lleva la pausa, su fila de cola y el episodio
    que la origino, con la estacion congelada para el replay."""
    return _Pendiente(
        ad_entity_id=r.ad_entity_id,
        kind="resume",
        data_observed_at=decidido_el,
        window_start=decidido_el.date(),
        window_end=decidido_el.date(),
        search_term=None,
        old_value=None,
        new_value=None,
        value_currency=None,
        inputs={
            "motor": "temporada",
            "version": "temporada_v1",
            "pausa_decision_id": r.pausa_decision_id,
            "queue_id": r.queue_id,
            "temporada_episodio_id": r.episodio_id,
            "estacion": _caso_json(estacion),
        },
    )


def _conteo_temporada(
    conn: psycopg.Connection,
    cycle_id: int,
    *,
    reactivaciones: int,
    retenidos: int,
    excluidas: dict[int, str],
) -> temporada.ConteoTemporada:
    """Lo que conto el ciclo para el aviso del dia: confirmaciones del ciclo,
    pendientes, exclusiones reales y reactivaciones confirmadas.

    Las exclusiones se juntan de dos fuentes y cada hoja cuenta UNA vez: las
    que vio el recorrido (mano registrada, bid heredado, sin centavo) y las que
    descubrio la lectura fresca del aplicador (mano del dueno en Amazon), que
    se registran despues del recorrido."""
    entradas, regresos, pendientes = conn.execute(_SQL_TEMPORADA_CICLO, (cycle_id,)).fetchone()
    aplicadas = {f[0] for f in conn.execute(_SQL_EXCLUSIONES_APLICADAS, (cycle_id,)).fetchall()}
    hojas = dict(excluidas)
    for hoja in aplicadas:
        hojas.setdefault(hoja, "dueno_decidio")
    conteo = Counter(hojas.values())
    return temporada.ConteoTemporada(
        entradas_confirmadas=int(entradas or 0),
        regresos_confirmados=int(regresos or 0),
        pendientes=int(pendientes or 0),
        retenidos_por_presupuesto=retenidos,
        excluidas={motivo: cantidad for motivo, cantidad in conteo.items() if cantidad},
        reactivaciones=reactivaciones,
    )


def _cierra_envelope(
    conn: psycopg.Connection, cycle_id: int, status: str, decisions_count: int, notes: str
) -> bool:
    """Cierra el envelope SOLO si sigue 'running' (guard 2.4)."""
    filas = conn.execute(_SQL_CERRAR_ENVELOPE, (status, decisions_count, notes, cycle_id)).rowcount
    if filas == 0:
        _logger.warning(
            "cierre del envelope %s ignorado: ya no esta 'running' (rastro de un "
            "sucesor o cierre previo) — no se pisa",
            cycle_id,
        )
        return False
    return True


def _sella_fallido(conn: psycopg.Connection, cycle_id: int, notas: str) -> int:
    """Ejecuta el sello best-effort en 'failed' sin manejar la transaccion."""
    return conn.execute(_SQL_SELLAR_FALLIDO, (notas, cycle_id)).rowcount


_SQL_INSERT_TARGET_CICLO = """
INSERT INTO target_acos_ciclo (cycle_id, ad_entity_id, decided_at,
                               target_acos_pct, procedencia)
VALUES (%s, %s, %s, %s, %s)
ON CONFLICT (cycle_id, ad_entity_id) DO NOTHING
"""


def _inserta_targets(conn, cycle_id, decided_at, contadores: _Contadores) -> None:
    if not contadores.targets:
        return
    filas = [
        (cycle_id, entidad, decided_at, target, procedencia)
        for entidad, (target, procedencia) in sorted(contadores.targets.items())
    ]
    conn.cursor().executemany(_SQL_INSERT_TARGET_CICLO, filas)


def _notas_productos(
    conn: psycopg.Connection,
    cycle_id: int,
    config_id: int | None,
    productos_ciclo: _ProductosCiclo,
) -> tuple[dict, dict[int, int]]:
    """TX3: guarda las evaluaciones (SAVEPOINT propio, antes que las
    decisiones) y arma notes.productos con el resumen de cobertura."""
    notas: dict = {
        "modo_meta": productos_ciclo.modo_meta,
        "modo_pausa": productos_ciclo.modo_pausa,
        **(productos_ciclo.resumen or {}),
    }
    errores = list(productos_ciclo.errores)
    ids: dict[int, int] = {}
    if productos_ciclo.resumen is not None:
        guardado = productos_io.guarda_evaluaciones(
            conn,
            cycle_id,
            productos_ciclo.evaluaciones,
            config_version_id=config_id,
            sombra_hojas=productos_ciclo.sombra,
            cierra_reactivados=productos_ciclo.modo_pausa != "off",
        )
        if guardado.error is not None:
            errores.append(f"guardado: {guardado.error}")
        else:
            notas["evaluaciones_guardadas"] = len(guardado.ids)
            notas["retiros_reactivados_cerrados"] = list(guardado.retiros_cerrados)
            ids = {product_id: id_ for (_plat, product_id), id_ in guardado.ids.items()}
    if errores:
        notas["error"] = "; ".join(errores)
    return notas, ids


def tx3_ubicaciones(
    conn,
    cycle_id: int,
    config_version_id: int,
    platform: str,
    decided_at,
    contadores: _Contadores,
    ids_evaluacion: dict[int, int],
    cuerpo: dict,
) -> None:
    """AUTO-04 TX3: guarda la evaluacion por ubicacion despues de
    `_descarta_sin_evidencia`, sustituyendo por mantener las campanas cuya hoja
    perdio su meta."""
    if not contadores.ubicaciones:
        return
    from app.ubicacion_io import (
        campanas_de_hojas,
        guarda_evaluaciones,
        marca_producto_sin_evidencia,
        resumen_ubicaciones_ciclo,
    )

    perdidas: set[int] = set()
    if contadores.productos is not None:
        perdidas = set(getattr(contadores.productos, "hojas_sin_evidencia", ())) | {
            hoja
            for hoja, pid in contadores.productos.hojas_aptas.items()
            if pid not in ids_evaluacion
        }
    campanas = campanas_de_hojas(conn, platform, perdidas)
    evaluaciones = marca_producto_sin_evidencia(contadores.ubicaciones, campanas)
    guarda_evaluaciones(
        conn,
        cycle_id=cycle_id,
        config_version_id=config_version_id,
        platform=platform,
        decided_at=decided_at,
        evaluaciones=evaluaciones,
    )
    resumen = resumen_ubicaciones_ciclo(conn, cycle_id)
    contadores.resumen_ubicaciones = {
        "evaluadas": resumen["evaluadas"],
        "mover": resumen["mover"],
        "en_practica": resumen["en_practica"],
    }
    cuerpo["ubicaciones"] = contadores.resumen_ubicaciones
