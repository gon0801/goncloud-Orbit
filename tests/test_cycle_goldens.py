"""Goldens del ciclo completo para las fases de simplificacion (E1/E2/E3).

Captura, sobre una base PostgreSQL desechable con la cadena canonica, el
corpus exigido por `plans/ads-motor-fixes-01.md`:

- shadow completo
- live fake
- temporada con cerca
- harvest duplicado
- v1/v2
- resume_of

Compara decisiones ordenadas, inputs, sellos `data_observed_at`, notas, episodios,
estados del envelope, cola/ledger, llamadas fake y `reproduce`. Solo se
normalizan IDs autogenerados y el nombre efimero de la base; nunca montos,
motivos, sellos ni orden.

La foto base vive en `tests/goldens/cycle_e1.json`. Para regenerarla (solo al
crear una fase nueva con cambio deliberado) se corre con
`ORBIT_GOLDEN_ACTUALIZA=1`.
"""

from __future__ import annotations

import datetime as dt
import json
import os
from decimal import Decimal
from pathlib import Path

import psycopg
import pytest
from test_cycle import (
    _config_version,
    _entidad,
    _estado,
    _metrica,
    _run,
    _siembra_dos_grupos_harvest,
    _siembra_maestra,
)
from test_cycle import _corre as _corre_shadow
from test_cycle_apply import (
    _config_live_caps,
    _fabrica_real_mock,
    _handler,
    secrets_falsos,  # noqa: F401 - fixture de credenciales falsas para el live fake
)
from test_cycle_apply import (
    _siembra_maestra as _siembra_maestra_apply,
)
from test_orbit07_m1 import (
    _reconfigura_proteccion,
    _siembra_venta_en_el_hueco,
)
from test_schema import _postgres_obligatorio_ausente
from test_temporada01_b import _corre as _corre_temporada
from test_temporada01_b import (
    _goal_mx,
    _handler_mx,
    _medianoche,
    _settings,
)

from app import cycle as ciclo
from app.optimizer.replay import reproduce
from tests.helpers.pg import db_desde_template

_skip_db = pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)

RAIZ = Path(__file__).resolve().parent
GOLDEN = RAIZ / "goldens" / "cycle_e1.json"

_ENTITY_KEYS = {
    "ad_entity_id",
    "entidad_id",
    "hoja_id",
    "ad_group_id",
    "campaign_id",
    "campana_id",
    "product_id",
}
_CYCLE_KEYS = {
    "cycle_id",
    "ciclo_id",
    "cycle_id_ejecutor",
    "abierto_en_ciclo",
    "cerrado_en_ciclo",
    "resume_of",
}
_DECISION_KEYS = {"decision_id", "pausa_decision_id", "decision_origen_id"}
_CONFIG_KEYS = {"config_id", "config_version_id", "antes_config_id"}
_EPISODIO_KEYS = {"episodio_id", "temporada_episodio_id"}
_QUEUE_KEYS = {"queue_id", "apply_queue_id"}
_EVAL_KEYS = {"evaluacion_producto", "evaluacion_producto_id", "evaluacion_id"}


def _iso(valor):
    return valor.isoformat() if isinstance(valor, (dt.datetime, dt.date)) else valor


def _num(valor):
    return str(valor) if isinstance(valor, Decimal) else valor


def _mapas(conn) -> dict[str, dict[int, str]]:
    def mapa(sql: str, prefijo: str) -> dict[int, str]:
        return {fila[0]: f"{prefijo}_{i}" for i, fila in enumerate(conn.execute(sql), 1)}

    return {
        "entidad": {
            fila[0]: f"{fila[1]}:{fila[2]}"
            for fila in conn.execute(
                "SELECT id, kind::text, external_id FROM ad_entity ORDER BY id"
            )
        },
        "cycle": mapa("SELECT id FROM optimizer_cycle ORDER BY id", "cycle"),
        "config": mapa("SELECT id FROM config_version ORDER BY id", "config"),
        "decision": mapa("SELECT id FROM decision ORDER BY id", "decision"),
        "queue": mapa("SELECT id FROM apply_queue ORDER BY id", "queue"),
        "attempt": mapa("SELECT id FROM apply_attempt ORDER BY id", "attempt"),
        "episodio": mapa("SELECT id FROM temporada_episodio ORDER BY id", "episodio"),
        "efecto": mapa("SELECT id FROM temporada_efecto ORDER BY id", "efecto"),
        "proteccion": mapa("SELECT id FROM proteccion_venta_reciente ORDER BY id", "prot"),
        "ubicacion": mapa("SELECT id FROM ubicacion_evaluacion ORDER BY id", "ubicacion"),
    }


def _normaliza_id(valor, mapa: dict[int, str]):
    if isinstance(valor, bool):
        return valor
    if isinstance(valor, int):
        return mapa.get(valor, valor)
    if isinstance(valor, str) and valor.isdigit():
        return mapa.get(int(valor), valor)
    return valor


def _normaliza_json(obj, mapas: dict[str, dict[int, str]]):
    if isinstance(obj, dict):
        salida = {}
        for clave, valor in obj.items():
            if clave in _ENTITY_KEYS:
                salida[clave] = _normaliza_id(valor, mapas["entidad"])
            elif clave in _CYCLE_KEYS:
                salida[clave] = _normaliza_id(valor, mapas["cycle"])
            elif clave in _DECISION_KEYS:
                salida[clave] = _normaliza_id(valor, mapas["decision"])
            elif clave in _CONFIG_KEYS:
                salida[clave] = _normaliza_id(valor, mapas["config"])
            elif clave in _EPISODIO_KEYS:
                salida[clave] = _normaliza_id(valor, mapas["episodio"])
            elif clave in _QUEUE_KEYS:
                salida[clave] = _normaliza_id(valor, mapas["queue"])
            elif clave in _EVAL_KEYS:
                salida[clave] = _normaliza_id(valor, mapas["ubicacion"])
            elif clave == "ciclos_muertos":
                salida[clave] = [_normaliza_id(v, mapas["cycle"]) for v in valor or []]
            else:
                salida[clave] = _normaliza_json(valor, mapas)
        return salida
    if isinstance(obj, list):
        return [_normaliza_json(v, mapas) for v in obj]
    return obj


def _normaliza_texto(texto: str, dbname: str) -> str:
    if dbname:
        texto = texto.replace(dbname, "<DB>")
    return texto


def _notas(texto: str | None, mapas, dbname: str) -> str | None:
    if texto is None:
        return None
    datos = _normaliza_json(json.loads(texto), mapas)
    return _normaliza_texto(json.dumps(datos, ensure_ascii=False), dbname)


def _reproduce_de(kind, new_value, moneda, inputs):
    try:
        result = reproduce(inputs)
    except Exception as exc:  # noqa: BLE001 - el golden captura el fallo igual
        return {"error": f"{type(exc).__name__}: {exc}", "coincide": False}
    normal = (
        result[0],
        _num(result[1]) if result[1] is not None else None,
        result[2],
    )
    esperado = (kind, _num(new_value) if new_value is not None else None, moneda)
    return {"resultado": list(normal), "coincide": normal == esperado}


def _snapshot(conn: psycopg.Connection) -> dict:
    conn.execute("SET TIME ZONE 'UTC'")
    dbname = conn.info.dbname or ""
    mapas = _mapas(conn)
    entidades = mapas["entidad"]
    ciclos = mapas["cycle"]

    decisiones = []
    for fila in conn.execute(
        "SELECT d.cycle_id, d.ad_entity_id, d.kind::text, d.decided_at,"
        " d.config_version_id, d.data_observed_at, d.window_start, d.window_end,"
        " d.search_term, d.old_value, d.new_value, d.value_currency::text,"
        " d.inputs, d.evaluacion_producto_id"
        " FROM decision d ORDER BY d.id"
    ):
        (
            cycle_id,
            entidad_id,
            kind,
            decided_at,
            config_id,
            observed_at,
            window_start,
            window_end,
            search_term,
            old_value,
            new_value,
            moneda,
            inputs,
            evaluacion_id,
        ) = fila
        decisiones.append(
            {
                "cycle": ciclos.get(cycle_id, cycle_id),
                "entidad": entidades.get(entidad_id, entidad_id),
                "kind": kind,
                "decided_at": _iso(decided_at),
                "config": mapas["config"].get(config_id, config_id),
                "data_observed_at": _iso(observed_at),
                "window_start": _iso(window_start),
                "window_end": _iso(window_end),
                "search_term": search_term,
                "old_value": _num(old_value),
                "new_value": _num(new_value),
                "value_currency": moneda,
                "inputs": _normaliza_json(inputs, mapas),
                "evaluacion_producto": (
                    mapas["ubicacion"].get(evaluacion_id, evaluacion_id)
                    if evaluacion_id is not None
                    else None
                ),
                "reproduce": _reproduce_de(kind, new_value, moneda, inputs),
            }
        )

    envelopes = []
    for fila in conn.execute(
        "SELECT id, motor, mode, platform::text, status, decisions_count, applied_count,"
        " notes, decision_committed_at, resume_of, finished_at"
        " FROM optimizer_cycle ORDER BY id"
    ):
        (
            cid,
            motor,
            mode,
            platform,
            status,
            decisions_count,
            applied_count,
            notes,
            committed_at,
            resume_of,
            finished_at,
        ) = fila
        envelopes.append(
            {
                "cycle": ciclos[cid],
                "motor": motor,
                "mode": mode,
                "platform": platform,
                "status": status,
                "decisions_count": decisions_count,
                "applied_count": applied_count,
                "notes": _notas(notes, mapas, dbname),
                "decision_committed_at": _iso(committed_at),
                "resume_of": (ciclos.get(resume_of, resume_of) if resume_of is not None else None),
                "tiene_finished_at": finished_at is not None,
            }
        )

    cola = []
    for fila in conn.execute(
        "SELECT id, platform::text, ad_entity_id, search_term, kind::text, decision_id,"
        " modo, estado, vence_el, discard_motivo, request_payload,"
        " (encolado_at IS NOT NULL), (released_at IS NOT NULL),"
        " (applying_at IS NOT NULL), (applied_at IS NOT NULL),"
        " (failed_at IS NOT NULL), (discarded_at IS NOT NULL), (vetoed_at IS NOT NULL)"
        " FROM apply_queue ORDER BY id"
    ):
        (
            qid,
            platform,
            entidad_id,
            search_term,
            kind,
            decision_id,
            modo,
            estado,
            vence_el,
            discard_motivo,
            request_payload,
            encolado,
            released,
            applying,
            applied,
            failed,
            discarded,
            vetoed,
        ) = fila
        cola.append(
            {
                "queue": mapas["queue"].get(qid, qid),
                "platform": platform,
                "entidad": entidades.get(entidad_id, entidad_id),
                "search_term": search_term,
                "kind": kind,
                "decision": mapas["decision"].get(decision_id, decision_id),
                "modo": modo,
                "estado": estado,
                "vence_el": _iso(vence_el),
                "discard_motivo": discard_motivo,
                "request_payload": _normaliza_json(request_payload, mapas),
                "presentes": {
                    "encolado_at": encolado,
                    "released_at": released,
                    "applying_at": applying,
                    "applied_at": applied,
                    "failed_at": failed,
                    "discarded_at": discarded,
                    "vetoed_at": vetoed,
                },
            }
        )

    aplicaciones = []
    for fila in conn.execute(
        "SELECT decision_id, verify_ok, platform_ack, error, applied_cycle_id,"
        " (attempted_at IS NOT NULL), (confirmed_at IS NOT NULL)"
        " FROM decision_application ORDER BY decision_id"
    ):
        decision_id, verify_ok, ack, error, applied_cycle, attempted, confirmed = fila
        aplicaciones.append(
            {
                "decision": mapas["decision"].get(decision_id, decision_id),
                "verify_ok": verify_ok,
                "platform_ack": _normaliza_json(ack, mapas),
                "error": error,
                "applied_cycle": (
                    ciclos.get(applied_cycle, applied_cycle) if applied_cycle is not None else None
                ),
                "attempted_at": attempted,
                "confirmed_at": confirmed,
            }
        )

    sin_aplicar = []
    for fila in conn.execute(
        "SELECT decision_id, cycle_id, motivo, detalle, (registrado_at IS NOT NULL)"
        " FROM decision_sin_aplicar ORDER BY decision_id, cycle_id"
    ):
        decision_id, cycle_id, motivo, detalle, registrado = fila
        sin_aplicar.append(
            {
                "decision": mapas["decision"].get(decision_id, decision_id),
                "cycle": ciclos.get(cycle_id, cycle_id),
                "motivo": motivo,
                "detalle": _normaliza_json(detalle, mapas),
                "registrado_at": registrado,
            }
        )

    intentos = []
    for fila in conn.execute(
        "SELECT id, decision_id, seq, tipo, request_payload, quota_cobrada, ack,"
        " resultado, bid_previo, ausencia_previa, (finished_at IS NOT NULL)"
        " FROM apply_attempt ORDER BY id"
    ):
        (
            aid,
            decision_id,
            seq,
            tipo,
            request_payload,
            quota_cobrada,
            ack,
            resultado,
            bid_previo,
            ausencia_previa,
            finished,
        ) = fila
        intentos.append(
            {
                "attempt": mapas["attempt"].get(aid, aid),
                "decision": (
                    mapas["decision"].get(decision_id, decision_id)
                    if decision_id is not None
                    else None
                ),
                "seq": seq,
                "tipo": tipo,
                "request_payload": _normaliza_json(request_payload, mapas),
                "quota_cobrada": quota_cobrada,
                "ack": _normaliza_json(ack, mapas),
                "resultado": resultado,
                "bid_previo": _num(bid_previo),
                "ausencia_previa": _normaliza_json(ausencia_previa, mapas),
                "finished_at": finished,
            }
        )

    # La base exige que la cuota sea de su dia UTC: ese dia se guarda como
    # marca para que el golden no caduque. Otra fecha queda literal y falla.
    hoy_base = conn.execute("SELECT (now() AT TIME ZONE 'UTC')::date").fetchone()[0]
    cuotas = [
        {
            "motor": fila[0],
            "quota_date": "<hoy_utc>" if fila[1] == hoy_base else _iso(fila[1]),
            "used": fila[2],
            "cap": fila[3],
        }
        for fila in conn.execute(
            "SELECT motor, quota_date, used, cap FROM apply_quota_state ORDER BY motor"
        )
    ]

    targets = [
        {
            "cycle": ciclos.get(fila[0], fila[0]),
            "entidad": entidades.get(fila[1], fila[1]),
            "decided_at": _iso(fila[2]),
            "target_acos_pct": _num(fila[3]),
            "procedencia": fila[4],
        }
        for fila in conn.execute(
            "SELECT cycle_id, ad_entity_id, decided_at, target_acos_pct, procedencia"
            " FROM target_acos_ciclo ORDER BY cycle_id, ad_entity_id"
        )
    ]

    episodios = [
        {
            "episodio": mapas["episodio"].get(fila[0], fila[0]),
            "platform": fila[1],
            "abierto_el": _iso(fila[2]),
            "abierto_en_ciclo": ciclos.get(fila[3], fila[3]),
            "config": mapas["config"].get(fila[4], fila[4]),
            "cerrado_el": _iso(fila[5]),
            "cerrado_en_ciclo": (ciclos.get(fila[6], fila[6]) if fila[6] is not None else None),
        }
        for fila in conn.execute(
            "SELECT id, platform::text, abierto_el, abierto_en_ciclo, config_version_id,"
            " cerrado_el, cerrado_en_ciclo FROM temporada_episodio ORDER BY id"
        )
    ]

    efectos = [
        {
            "efecto": mapas["efecto"].get(fila[0], fila[0]),
            "episodio": mapas["episodio"].get(fila[1], fila[1]),
            "entidad": entidades.get(fila[2], fila[2]),
            "decision": mapas["decision"].get(fila[3], fila[3]),
            "tipo": fila[4],
            "tiene_abierto_el": fila[5] is not None,
            "tiene_cerrado_el": fila[6] is not None,
            "desenlace": fila[7],
        }
        for fila in conn.execute(
            "SELECT id, episodio_id, ad_entity_id, decision_id, tipo, abierto_el,"
            " cerrado_el, desenlace FROM temporada_efecto ORDER BY id"
        )
    ]

    fines = [
        {
            "episodio": mapas["episodio"].get(fila[0], fila[0]),
            "entidad": entidades.get(fila[1], fila[1]),
            "motivo": fila[2],
            "cycle": ciclos.get(fila[3], fila[3]),
            "tiene_cerrado_el": fila[4] is not None,
        }
        for fila in conn.execute(
            "SELECT episodio_id, ad_entity_id, motivo, cycle_id, cerrado_el"
            " FROM temporada_fin_reduccion ORDER BY episodio_id, ad_entity_id"
        )
    ]

    exclusiones = [
        {
            "episodio": mapas["episodio"].get(fila[0], fila[0]),
            "entidad": entidades.get(fila[1], fila[1]),
            "motivo": fila[2],
            "bid_visto": _num(fila[3]),
            "bid_visto_moneda": fila[4],
            "decision": (mapas["decision"].get(fila[5], fila[5]) if fila[5] is not None else None),
            "tiene_detectada_el": fila[6] is not None,
        }
        for fila in conn.execute(
            "SELECT episodio_id, ad_entity_id, motivo, bid_visto, bid_visto_moneda,"
            " decision_id, detectada_el FROM temporada_exclusion"
            " ORDER BY episodio_id, ad_entity_id"
        )
    ]

    protecciones = [
        {
            "platform": fila[0],
            "entidad": entidades.get(fila[1], fila[1]),
            "version": fila[2],
            "ancla": _iso(fila[3]),
            "vence_el": _iso(fila[4]),
            "abierta_el": _iso(fila[5]),
            "observado_el": _iso(fila[6]),
        }
        for fila in conn.execute(
            "SELECT platform::text, ad_entity_id, version, ancla, vence_el,"
            " abierta_el, observado_el FROM proteccion_venta_reciente ORDER BY id"
        )
    ]

    ubicaciones = [
        {
            "cycle": ciclos.get(fila[0], fila[0]),
            "campana": entidades.get(fila[1], fila[1]),
            "platform": fila[2],
            "modo": fila[3],
            "politica": fila[4],
            "config": mapas["config"].get(fila[5], fila[5]),
            "antes_config": (
                mapas["config"].get(fila[6], fila[6]) if fila[6] is not None else None
            ),
            "decided_at": _iso(fila[7]),
            "ventana_desde": _iso(fila[8]),
            "ventana_hasta": _iso(fila[9]),
            "moneda": fila[10],
            "entrada": _normaliza_json(fila[11], mapas),
            "veredicto": fila[12],
            "motivo": fila[13],
            "ubicacion": fila[14],
            "de_pct": fila[15],
            "a_pct": fila[16],
        }
        for fila in conn.execute(
            "SELECT cycle_id, campana_id, platform::text, modo, politica,"
            " config_version_id, antes_config_id, decided_at, ventana_desde,"
            " ventana_hasta, moneda::text, entrada, veredicto, motivo, ubicacion,"
            " de_pct, a_pct FROM ubicacion_evaluacion ORDER BY id"
        )
    ]

    lock = [
        {"job_key": fila[0], "owner": fila[1]}
        for fila in conn.execute("SELECT job_key, owner FROM ads_optimizer_lock ORDER BY job_key")
    ]

    return {
        "decisiones": decisiones,
        "envelopes": envelopes,
        "cola": cola,
        "aplicaciones": aplicaciones,
        "sin_aplicar": sin_aplicar,
        "intentos": intentos,
        "cuotas": cuotas,
        "targets": targets,
        "episodios": episodios,
        "efectos": efectos,
        "fines_reduccion": fines,
        "exclusiones": exclusiones,
        "protecciones": protecciones,
        "ubicaciones": ubicaciones,
        "lock": lock,
    }


def _cuerpo(request) -> str:
    texto = request.content.decode("utf-8", errors="replace")
    try:
        return json.dumps(json.loads(texto), ensure_ascii=False)
    except ValueError:
        return texto


def _llamadas(vistos) -> list[dict]:
    return [
        {
            "metodo": request.method,
            "host": request.url.host,
            "path": request.url.path,
            "body": _cuerpo(request),
        }
        for request in vistos
    ]


class _Muerte(BaseException):
    """El proceso muere: nada del ciclo alcanza a manejarlo ni a sellar la fase."""


def _escenario_shadow() -> dict:
    with db_desde_template("orbit_golden_shadow", autocommit=True) as (conn, _dsn):
        conn.execute("SET TIME ZONE 'UTC'")
        _siembra_maestra(conn)
        _corre_shadow(conn)
        return _snapshot(conn)


def _escenario_live_fake() -> dict:
    with db_desde_template("orbit_golden_live", autocommit=True) as (conn, _dsn):
        conn.execute("SET TIME ZONE 'UTC'")
        _siembra_maestra_apply(conn, escalera="live")
        _config_live_caps(conn)
        handler, vistos = _handler({"9201": "1.00"})
        ciclo.corre_ciclo(
            conn,
            platform="amazon_us",
            owner="test-golden:live",
            decided_at=dt.datetime(2026, 8, 22, 12, 0, tzinfo=dt.UTC),
            heartbeat_cada=1,
            aplicador_factory=_fabrica_real_mock(handler),
        )
        snap = _snapshot(conn)
        snap["llamadas_fake"] = _llamadas(vistos)
        return snap


def _escenario_temporada_con_cerca() -> dict:
    """Temporada en enero de 2026 (fecha pasada para que el sello de TX3 sea
    determinista: `least(decided_at, now()) == decided_at`). Dos ciclos: la
    entrada abre episodio y la manana siguiente, ya con cerca, ajusta la
    reduccion editada."""
    with db_desde_template("orbit_golden_temp", autocommit=True) as (conn, _dsn):
        conn.execute("SET TIME ZONE 'UTC'")
        run_id = _run(conn)
        settings = _settings()
        _config_version(conn, settings)
        _goal_mx(conn)
        entrada = _medianoche(dt.date(2026, 1, 4))
        dia = dt.date(2026, 1, 5)
        decidido = _medianoche(dia)
        camp = _entidad(conn, "amazon_mx", "campaign", "d-camp")
        ag = _entidad(conn, "amazon_mx", "ad_group", "d-ag", parent=camp)
        _estado(conn, ag, synced_at=decidido - dt.timedelta(hours=4))
        _estado(conn, camp, synced_at=decidido - dt.timedelta(hours=4))
        kw = _entidad(
            conn,
            "amazon_mx",
            "keyword",
            "d-kw1",
            parent=ag,
            match_type="EXACT",
            keyword_text="kw 1",
        )
        _estado(
            conn,
            kw,
            synced_at=decidido - dt.timedelta(hours=4),
            current_bid=Decimal("8.00"),
            bid_currency="MXN",
        )
        fecha = dt.date(2025, 10, 1)
        while fecha <= dt.date(2026, 4, 30):
            _metrica(
                conn,
                run_id,
                kw,
                fecha,
                dt.datetime(fecha.year, fecha.month, fecha.day, 1, tzinfo=dt.UTC),
                moneda="MXN",
                cost="0.01",
                ad_revenue="0.01",
                clicks=1,
                orders=0,
                impressions=10,
            )
            fecha += dt.timedelta(days=1)
        remoto = {"d-kw1": "8.00"}
        base = _handler_mx(remoto)
        vistos = []

        def handler(request):
            if request.url.host != "api.amazon.com":
                vistos.append(request)
            return base(request)

        _corre_temporada(conn, entrada.date(), handler)
        # El apply real sella confirmed_at con now() de la base; se fija a un
        # instante determinista (la misma manana de la entrada) para que el
        # historial congelado en el segundo ciclo no dependa del reloj real.
        conn.execute(
            "UPDATE decision_application SET confirmed_at = %s",
            (entrada + dt.timedelta(minutes=5),),
        )
        settings_nuevos = dict(settings)
        settings_nuevos["ads_temporada"] = {
            **settings["ads_temporada"],
            "reduccion_baja_pct": "20",
        }
        _config_version(conn, settings_nuevos)
        _corre_temporada(conn, dia, handler)
        snap = _snapshot(conn)
        snap["llamadas_fake"] = _llamadas(vistos)
        return snap


def _escenario_harvest_duplicado() -> dict:
    with db_desde_template("orbit_golden_harv", autocommit=True) as (conn, _dsn):
        conn.execute("SET TIME ZONE 'UTC'")
        _siembra_dos_grupos_harvest(conn)
        _corre_shadow(conn)
        return _snapshot(conn)


def _escenario_v1_v2() -> dict:
    with db_desde_template("orbit_golden_prot", autocommit=True) as (conn, _dsn):
        conn.execute("SET TIME ZONE 'UTC'")
        _siembra_venta_en_el_hueco(conn)
        _corre_shadow(conn)
        _reconfigura_proteccion(conn, "proteccion_venta_v2")
        _corre_shadow(conn)
        return _snapshot(conn)


def _escenario_resume_of(monkeypatch) -> dict:
    from app.cycle_apply import _FaseApply

    with db_desde_template("orbit_golden_resume", autocommit=True) as (conn, _dsn):
        conn.execute("SET TIME ZONE 'UTC'")
        _siembra_dos_grupos_harvest(conn, escalera="live")
        handler, vistos = _handler({})
        fabrica = _fabrica_real_mock(handler)
        llamadas: list[int] = []

        def fase_apply(*_args, **_kwargs):
            llamadas.append(len(llamadas) + 1)
            if len(llamadas) == 1:
                raise _Muerte("caida simulada despues de TX3")
            return _FaseApply(notas={}, fallo=False)

        with monkeypatch.context() as mp:
            mp.setattr(ciclo, "_fase_apply", fase_apply)
            with pytest.raises(_Muerte):
                ciclo.corre_ciclo(
                    conn,
                    platform="amazon_us",
                    owner="test-host:1",
                    decided_at=dt.datetime(2026, 8, 22, 12, 0, tzinfo=dt.UTC),
                    heartbeat_cada=1,
                    aplicador_factory=fabrica,
                )
        ciclo.atender_plataforma(
            conn,
            "amazon_us",
            owner="test-host:1",
            ahora=dt.datetime(2026, 8, 22, 12, 0, tzinfo=dt.UTC),
            heartbeat_cada=1,
            aplicador_factory=fabrica,
        )
        snap = _snapshot(conn)
        snap["llamadas_fase_apply"] = llamadas
        snap["llamadas_fake"] = _llamadas(vistos)
        return snap


def _diferencias(izq, der, ruta="", salida=None, limite=25) -> list[str]:
    if salida is None:
        salida = []
    if len(salida) >= limite:
        return salida
    if type(izq) is not type(der):
        salida.append(f"{ruta or '<raiz>'}: tipo {type(izq).__name__} != {type(der).__name__}")
        return salida
    if isinstance(izq, dict):
        for clave in list(izq.keys()) + [k for k in der if k not in izq]:
            nueva = f"{ruta}.{clave}" if ruta else str(clave)
            if clave not in izq:
                salida.append(f"{nueva}: falta en base")
            elif clave not in der:
                salida.append(f"{nueva}: falta en actual")
            else:
                _diferencias(izq[clave], der[clave], nueva, salida, limite)
            if len(salida) >= limite:
                break
    elif isinstance(izq, list):
        if len(izq) != len(der):
            salida.append(f"{ruta}: longitud {len(izq)} != {len(der)}")
        for i, (a, b) in enumerate(zip(izq, der, strict=False)):
            _diferencias(a, b, f"{ruta}[{i}]", salida, limite)
            if len(salida) >= limite:
                break
    elif izq != der:
        salida.append(f"{ruta}: {izq!r} != {der!r}")
    return salida


@_skip_db
def test_goldens_ciclo_e1(monkeypatch, secrets_falsos):  # noqa: F811 - fixture
    """Foto baseline de a9fbba94 y comparacion literal en cada fase."""
    snapshot = {
        "shadow_completo": _escenario_shadow(),
        "live_fake": _escenario_live_fake(),
        "temporada_con_cerca": _escenario_temporada_con_cerca(),
        "harvest_duplicado": _escenario_harvest_duplicado(),
        "v1_v2": _escenario_v1_v2(),
        "resume_of": _escenario_resume_of(monkeypatch),
    }
    if os.environ.get("ORBIT_GOLDEN_ACTUALIZA") == "1":
        GOLDEN.parent.mkdir(parents=True, exist_ok=True)
        GOLDEN.write_text(
            json.dumps(snapshot, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        print(f"golden base escrito en {GOLDEN}")
        return
    assert GOLDEN.is_file(), f"falta la foto base de goldens: {GOLDEN}"
    base = json.loads(GOLDEN.read_text(encoding="utf-8"))
    diferencias = _diferencias(base, snapshot)
    print(f"GOLDENS E1: {len(diferencias)} diferencias en {len(snapshot)} escenarios")
    assert not diferencias, "diferencia de goldens (base != actual):\n" + "\n".join(diferencias)
