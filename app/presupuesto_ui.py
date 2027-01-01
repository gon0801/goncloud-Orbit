"""Lectura UI/API, autorizacion de cambio de total y notas de ciclo (AUTO05-04).

Solo PostgreSQL (lectura `app_read` para pantalla/plan y escritura `app_admin`
unicamente en `presupuesto_autorizacion_total`): jamas crea lotes, decisiones,
intentos ni realiza llamadas HTTP externas.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

import psycopg
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from app.db import settings_vigentes
from app.optimizer.bid import PLATAFORMAS_MONEDA
from app.optimizer.centavos import CENTAVO
from app.optimizer.presupuesto import redondea_centavos
from app.presupuesto_io import (
    EvaluacionPresupuesto,
    esquema_presupuestos_disponible,
    modo_efectivo_presupuesto,
    modo_grupo_desde_settings,
    modo_plataforma_desde_settings,
    revision_config_campana,
)

LITERAL_AUTORIZAR_TOTAL = "AUTORIZAR TOTAL"

_CATEGORIA_MOTIVO: Mapping[str, str] = {
    "sin_datos": "sin_datos",
    "sin_evidencia": "sin_datos",
    "total_desconocido": "sin_datos",
    "grupo_vacio": "sin_datos",
    "ventana_no_comun": "sin_datos",
    "base_invalida": "sin_datos",
    "inmaduro": "inmaduro",
    "evidencia_inmadura": "inmaduro",
    "stale": "stale",
    "evidencia_stale": "stale",
    "fuente_stale": "stale",
    "sin_donante": "sin_donante",
    "sin_receptora": "sin_receptora",
    "lote_abierto": "lote_abierto",
    "lote_abierto_requiere_reconciliacion": "lote_abierto",
    "cambio_manual": "cambio_manual",
    "otro_dueno": "cambio_manual",
    "cambio_externo": "cambio_manual",
    "orden_posterior": "cambio_manual",
    "revision_desactualizada": "cambio_manual",
}

_MOTIVOS_NO_ABSTENCION = frozenset({"lote_creado", "cambio_total_creado"})

_TEXTO_CATEGORIA: Mapping[str, str] = {
    "sin_datos": "Sin datos suficientes para evaluar presupuesto",
    "inmaduro": "Evidencia inmadura (menos de 10 días de maduración)",
    "stale": "Fuente desactualizada (evidencia fuera de frescura)",
    "sin_donante": "Sin campaña donante con subutilización sostenida",
    "sin_receptora": "Ninguna campaña necesita más presupuesto hoy",
    "lote_abierto": "Existe un lote abierto pendiente de reconciliación",
    "cambio_manual": "Cambio manual o externo vigente sobre la campaña",
    "evidencia_ya_consumida": "La evidencia ya fue consumida por un lote previo",
    "limites_incompletos": "Faltan límites de piso o techo configurados",
    "limites_sin_capacidad": "Sin margen dentro de los límites de piso y techo",
    "sin_limites_politica": "Grupo sin límites de política aprobados",
    "total_actual_sobre_limite": "El total actual supera el tope del grupo",
    "autorizacion_vencida": "Autorización de total vencida",
    "off_sin_lote": "Política apagada en este grupo",
}

_TEXTO_ESTADO_LOTE: Mapping[str, str] = {
    "shadow": "Práctica (sin aplicar)",
    "sin_intentos": "Pendiente sin intentos",
    "invalidado": "Invalidado antes de intentar",
    "incierto": "Incierto (requiere lectura de reconciliación)",
    "rechazado": "Rechazado (exige evidencia nueva)",
    "reconciliado": "Reconciliado (pendiente de reanudar)",
    "compensacion_pendiente": "Compensación pendiente (efecto parcial)",
    "confirmado": "Confirmado",
    "revertido": "Revertido",
}

TEXTO_ALERTA_STALE = (
    "Fuente desactualizada: la evidencia superó la antigüedad máxima y la propuesta"
    " queda bloqueada sin opción de aplicar."
)


class AutorizacionTotalInvalida(ValueError):
    """Error de validacion de `POST /api/ads-optimizer/presupuesto-lote/autorizar-total` (422)."""


class CuerpoAutorizarTotal(BaseModel):
    """Body de autorizacion separada del total (AUTO05-04).

    `total_nuevo`, `destinos`, `revisiones` y `vence_el` llegan crudos para
    rechazar floats, booleanos, claves ambiguas o fechas sin zona con 422.
    """

    grupo_id: int = Field(ge=1)
    moneda: Literal["MXN", "USD"]
    total_nuevo: Any
    destinos: Any
    revisiones: Any
    vence_el: Any
    actor: str = Field(min_length=1, max_length=200)
    confirmacion: str = Field(min_length=1, max_length=100)


@dataclass(frozen=True)
class CampanaGrupoPresupuesto:
    campana_id: int
    nombre: str | None
    rol: str | None
    presupuesto_diario: Decimal | None
    moneda: str | None
    config_observation_id: int | None
    revision: str | None

    def como_dict(self) -> dict[str, Any]:
        return {
            "campana_id": self.campana_id,
            "nombre": self.nombre,
            "rol": self.rol,
            "presupuesto_diario": (
                None if self.presupuesto_diario is None else f"{self.presupuesto_diario:.2f}"
            ),
            "moneda": self.moneda,
            "config_observation_id": self.config_observation_id,
            "revision": self.revision,
        }


@dataclass(frozen=True)
class AbstencionVisible:
    campana_id: int | None
    campana_nombre: str | None
    categoria: str
    motivo: str
    texto: str
    evidencia_sha256: str | None
    window_start: str | None
    window_end: str | None
    data_observed_at: str | None

    def como_dict(self) -> dict[str, Any]:
        return {
            "campana_id": self.campana_id,
            "campana_nombre": self.campana_nombre,
            "categoria": self.categoria,
            "motivo": self.motivo,
            "texto": self.texto,
            "evidencia_sha256": self.evidencia_sha256,
            "window_start": self.window_start,
            "window_end": self.window_end,
            "data_observed_at": self.data_observed_at,
        }


@dataclass(frozen=True)
class PropuestaGrupoPresupuesto:
    grupo_id: int
    nombre_base: str
    tipo_producto: str
    plataforma: str
    moneda: str
    modo_plataforma: str
    modo_grupo: str
    modo_efectivo: str
    total_actual: Decimal | None
    campanas_activas: tuple[CampanaGrupoPresupuesto, ...]
    propuesta: dict[str, Any] | None
    abstenciones: tuple[AbstencionVisible, ...]
    fuente_stale: bool
    alerta_stale: str | None
    autorizacion_total_vigente: dict[str, Any] | None
    puede_autorizar_total: bool

    def como_dict(self) -> dict[str, Any]:
        return {
            "grupo_id": self.grupo_id,
            "nombre_base": self.nombre_base,
            "tipo_producto": self.tipo_producto,
            "plataforma": self.plataforma,
            "moneda": self.moneda,
            "modo_plataforma": self.modo_plataforma,
            "modo_grupo": self.modo_grupo,
            "modo_efectivo": self.modo_efectivo,
            "total_actual": None if self.total_actual is None else f"{self.total_actual:.2f}",
            "campanas_activas": [c.como_dict() for c in self.campanas_activas],
            "propuesta": self.propuesta,
            "abstenciones": [a.como_dict() for a in self.abstenciones],
            "fuente_stale": self.fuente_stale,
            "alerta_stale": self.alerta_stale,
            "autorizacion_total_vigente": self.autorizacion_total_vigente,
            "puede_autorizar_total": self.puede_autorizar_total,
        }


def categoria_abstencion(motivo: str) -> str:
    return _CATEGORIA_MOTIVO.get(motivo, motivo)


_FMT_TS = 'YYYY-MM-DD"T"HH24:MI:SS.US"+00:00"'

_SQL_PANTALLA_FAST = (
    "WITH grupos_camp AS ("
    " SELECT g.id AS grupo_id, g.nombre_base, g.tipo_producto, g.platform::text AS platform,"
    " r.ad_entity_id AS campana_id, r.rol::text AS rol"
    " FROM campana_grupo g LEFT JOIN campana_grupo_rol r ON r.grupo_id = g.id"
    " WHERE g.platform = %s::platform AND (%s::bigint IS NULL OR g.id = %s::bigint)"
    "), lotes_plat AS ("
    " SELECT id, cycle_id, grupo_id, platform, moneda, tipo, modo_origen, evidencia_sha256,"
    " total_antes, total_despues, autorizacion_total_id, reversa_de_lote_id,"
    " reversa_autorizacion_id, creado_el"
    " FROM presupuesto_lote"
    " WHERE platform = %s::platform AND (%s::bigint IS NULL OR grupo_id = %s::bigint)"
    "), lotes_sh AS ("
    " SELECT DISTINCT ON (l.grupo_id) l.id AS lote_id, l.cycle_id, l.grupo_id,"
    " l.platform::text AS platform, l.moneda::text AS moneda, l.tipo, l.modo_origen,"
    " l.evidencia_sha256, l.total_antes::text AS total_antes,"
    " l.total_despues::text AS total_despues, l.autorizacion_total_id,"
    " l.reversa_de_lote_id, l.reversa_autorizacion_id,"
    f" to_char(l.creado_el AT TIME ZONE 'UTC', '{_FMT_TS}') AS creado_el,"
    " 'shadow'::text AS estado, true AS es_terminal,"
    " false AS bloquea_grupo, false AS evidencia_consumida"
    " FROM lotes_plat l WHERE l.modo_origen = 'shadow' ORDER BY l.grupo_id, l.id DESC"
    "), lotes_dec AS ("
    " SELECT l.*, COALESCE((SELECT jsonb_agg(jsonb_build_object("
    " 'decision_id', d.id, 'campana_id', d.ad_entity_id, 'antes', d.old_value::text,"
    " 'despues', d.new_value::text, 'moneda', d.value_currency::text,"
    " 'window_start', to_char(d.window_start, 'YYYY-MM-DD'),"
    " 'window_end', to_char(d.window_end, 'YYYY-MM-DD'),"
    f" 'data_observed_at', to_char(d.data_observed_at AT TIME ZONE 'UTC', '{_FMT_TS}'),"
    " 'rol', d.inputs->>'rol') ORDER BY d.id ASC)"
    " FROM decision d WHERE d.presupuesto_lote_id = l.lote_id AND d.kind = 'budget'),"
    " '[]'::jsonb) AS decisiones FROM lotes_sh l"
    "), ult_ciclo AS ("
    " SELECT grupo_id, max(cycle_id) AS cycle_id FROM presupuesto_evaluacion"
    " WHERE platform = %s::platform AND (%s::bigint IS NULL OR grupo_id = %s::bigint)"
    " GROUP BY grupo_id"
    "), evals_ult AS ("
    " SELECT e.id, e.grupo_id, e.cycle_id, e.campana_id, e.moneda::text AS moneda,"
    " e.modo, e.motivo, e.evidencia_sha256,"
    f" to_char(e.data_observed_at AT TIME ZONE 'UTC', '{_FMT_TS}') AS data_observed_at,"
    " to_char(e.window_start, 'YYYY-MM-DD') AS window_start,"
    " to_char(e.window_end, 'YYYY-MM-DD') AS window_end, e.lote_id"
    " FROM ult_ciclo u JOIN presupuesto_evaluacion e"
    " ON e.grupo_id = u.grupo_id AND e.cycle_id = u.cycle_id"
    "), auths_vig AS ("
    " SELECT DISTINCT ON (a.grupo_id) a.id AS autorizacion_total_id, a.grupo_id,"
    " a.platform::text AS platform, a.moneda::text AS moneda,"
    " a.total_nuevo::text AS total_nuevo, a.destinos, a.revisiones, a.actor,"
    f" to_char(a.vence_el AT TIME ZONE 'UTC', '{_FMT_TS}') AS vence_el,"
    f" to_char(a.creado_el AT TIME ZONE 'UTC', '{_FMT_TS}') AS creado_el"
    " FROM presupuesto_autorizacion_total a"
    " WHERE a.platform = %s::platform AND (%s::bigint IS NULL OR a.grupo_id = %s::bigint)"
    " AND a.vence_el > now()"
    " AND NOT EXISTS (SELECT 1 FROM lotes_plat l"
    "  WHERE l.autorizacion_total_id = a.id AND l.modo_origen = 'live')"
    " ORDER BY a.grupo_id, a.id DESC"
    ") SELECT"
    " COALESCE((SELECT jsonb_agg(to_jsonb(gc) ORDER BY gc.grupo_id, gc.campana_id)"
    "  FROM grupos_camp gc), '[]'::jsonb),"
    " COALESCE((SELECT jsonb_agg(to_jsonb(ld) ORDER BY ld.grupo_id, ld.lote_id DESC)"
    "  FROM lotes_dec ld), '[]'::jsonb),"
    " COALESCE((SELECT jsonb_agg(to_jsonb(ev)"
    "  ORDER BY ev.grupo_id, (ev.campana_id IS NOT NULL), ev.campana_id, ev.id)"
    "  FROM evals_ult ev), '[]'::jsonb),"
    " COALESCE((SELECT jsonb_agg(to_jsonb(av) ORDER BY av.grupo_id)"
    "  FROM auths_vig av), '[]'::jsonb),"
    " EXISTS (SELECT 1 FROM lotes_plat l WHERE l.modo_origen = 'live')"
)

_SQL_LOTES_LIVE_ESTADO = (
    "WITH lotes_cand AS ("
    " SELECT DISTINCT ON (grupo_id, bloquea_grupo) * FROM v_presupuesto_lote_estado"
    " WHERE platform = %s::platform AND (%s::bigint IS NULL OR grupo_id = %s::bigint)"
    " ORDER BY grupo_id, bloquea_grupo DESC, lote_id DESC"
    ") SELECT COALESCE(jsonb_agg(jsonb_build_object("
    " 'lote_id', l.lote_id, 'cycle_id', l.cycle_id, 'grupo_id', l.grupo_id,"
    " 'platform', l.platform::text, 'moneda', l.moneda::text, 'tipo', l.tipo,"
    " 'modo_origen', l.modo_origen, 'evidencia_sha256', l.evidencia_sha256,"
    " 'total_antes', l.total_antes::text, 'total_despues', l.total_despues::text,"
    " 'autorizacion_total_id', l.autorizacion_total_id,"
    " 'reversa_de_lote_id', l.reversa_de_lote_id,"
    " 'reversa_autorizacion_id', l.reversa_autorizacion_id,"
    f" 'creado_el', to_char(l.creado_el AT TIME ZONE 'UTC', '{_FMT_TS}'),"
    " 'estado', l.estado, 'es_terminal', l.es_terminal,"
    " 'bloquea_grupo', l.bloquea_grupo, 'evidencia_consumida', l.evidencia_consumida,"
    " 'decisiones', COALESCE((SELECT jsonb_agg(jsonb_build_object("
    " 'decision_id', d.id, 'campana_id', d.ad_entity_id, 'antes', d.old_value::text,"
    " 'despues', d.new_value::text, 'moneda', d.value_currency::text,"
    " 'window_start', to_char(d.window_start, 'YYYY-MM-DD'),"
    " 'window_end', to_char(d.window_end, 'YYYY-MM-DD'),"
    f" 'data_observed_at', to_char(d.data_observed_at AT TIME ZONE 'UTC', '{_FMT_TS}'),"
    " 'rol', d.inputs->>'rol') ORDER BY d.id ASC)"
    " FROM decision d WHERE d.presupuesto_lote_id = l.lote_id AND d.kind = 'budget'),"
    " '[]'::jsonb)"
    ") ORDER BY l.grupo_id, l.bloquea_grupo DESC, l.lote_id DESC), '[]'::jsonb)"
    " FROM lotes_cand l"
)

_SQL_CAMPANAS_ACT_INFO = (
    "SELECT c.id, c.name, v.id, v.presupuesto_diario, v.presupuesto_moneda::text"
    " FROM ad_entity c"
    " JOIN ad_entity_state s ON s.ad_entity_id = c.id AND s.status = 'ENABLED'"
    " LEFT JOIN LATERAL ("
    "  SELECT o.id, o.presupuesto_diario, o.presupuesto_moneda"
    "  FROM ads_campana_config_observation o"
    "  WHERE o.ad_entity_id = c.id ORDER BY o.observed_at DESC, o.id DESC LIMIT 1"
    " ) v ON true"
    " WHERE c.id = ANY(%s::bigint[]) AND c.kind = 'campaign'"
)


def _fmt_dec(valor: str | Decimal) -> str:
    return f"{redondea_centavos(Decimal(str(valor))):.2f}"


def _construye_propuesta(
    lote: Mapping[str, Any], nombres: Mapping[int, str | None]
) -> dict[str, Any]:
    moneda = str(lote["moneda"])
    cambios: list[dict[str, Any]] = []
    donante: dict[str, Any] | None = None
    receptora: dict[str, Any] | None = None
    w_start: str | None = None
    w_end: str | None = None
    obs_at: str | None = None
    for d in lote.get("decisiones") or ():
        cid = int(d["campana_id"])
        antes = redondea_centavos(Decimal(str(d["antes"])))
        despues = redondea_centavos(Decimal(str(d["despues"])))
        delta = despues - antes
        rol = d.get("rol") or ("donante" if delta < 0 else "receptora")
        item = {
            "decision_id": int(d["decision_id"]),
            "campana_id": cid,
            "nombre": d.get("nombre") or nombres.get(cid),
            "rol": rol,
            "antes": f"{antes:.2f}",
            "despues": f"{despues:.2f}",
            "delta": f"{delta:.2f}",
            "moneda": str(d.get("moneda") or moneda),
        }
        cambios.append(item)
        if rol == "donante" and donante is None:
            donante = item
        elif rol == "receptora" and receptora is None:
            receptora = item
        if w_start is None and d.get("window_start"):
            w_start = str(d["window_start"])
        if w_end is None and d.get("window_end"):
            w_end = str(d["window_end"])
        if obs_at is None and d.get("data_observed_at"):
            obs_at = str(d["data_observed_at"])

    sha = str(lote["evidencia_sha256"])
    movido: str | None = None
    if lote["tipo"] == "redistribucion" and donante is not None:
        movido = f"{abs(Decimal(donante['delta'])):.2f}"
    estado = str(lote["estado"])
    return {
        "lote_id": int(lote["lote_id"]),
        "cycle_id": int(lote["cycle_id"]),
        "tipo": str(lote["tipo"]),
        "modo_origen": str(lote["modo_origen"]),
        "estado": estado,
        "estado_texto": _TEXTO_ESTADO_LOTE.get(estado, estado),
        "es_terminal": bool(lote["es_terminal"]),
        "bloquea_grupo": bool(lote["bloquea_grupo"]),
        "moneda": moneda,
        "total_antes": _fmt_dec(lote["total_antes"]),
        "total_despues": _fmt_dec(lote["total_despues"]),
        "monto_movido": movido,
        "donante": donante,
        "receptora": receptora,
        "cambios": cambios,
        "evidencia": {
            "sha256": sha,
            "sha256_corto": sha[:12],
            "window_start": w_start,
            "window_end": w_end,
            "data_observed_at": obs_at,
            "consumida": bool(lote["evidencia_consumida"]),
        },
        "creado_el": str(lote["creado_el"]),
        "autorizacion_total_id": lote.get("autorizacion_total_id"),
        "puede_aplicar": False,
    }


def _elige_lote_grupo(
    lotes_g: Sequence[Mapping[str, Any]],
    evals_g: Sequence[Mapping[str, Any]],
    *,
    fuente_stale: bool,
) -> Mapping[str, Any] | None:
    if not lotes_g:
        return None
    bloqueante = next((lt for lt in lotes_g if lt.get("bloquea_grupo")), None)
    if bloqueante is not None:
        return bloqueante
    if fuente_stale:
        return None
    lote_ult = lotes_g[0]
    if not evals_g:
        return lote_ult
    ciclo_eval = int(evals_g[0]["cycle_id"])
    lote_eval_id = next((e["lote_id"] for e in evals_g if e.get("lote_id") is not None), None)
    if lote_eval_id is not None:
        for lt in lotes_g:
            if int(lt["lote_id"]) == int(lote_eval_id):
                return lt
    if ciclo_eval > int(lote_ult["cycle_id"]):
        return None
    return lote_ult


def lee_propuestas_presupuesto(
    conn: Any,
    *,
    plataforma: str,
    settings: Mapping[str, Any] | None = None,
    grupo_id: int | None = None,
    campanas_vigentes: Mapping[int, tuple[str | None, int | None, Decimal | None]] | None = None,
) -> tuple[PropuestaGrupoPresupuesto, ...]:
    """Lee propuestas, estados, abstenciones y autorizaciones vigentes sin N+1.

    Cuando `campanas_vigentes` llega de `pantalla_dinero.lee_dinero`, reutiliza las
    campanas activas ya leidas; solo consulta `v_presupuesto_lote_estado` si hay `live`.
    """
    if plataforma not in PLATAFORMAS_MONEDA or not esquema_presupuestos_disponible(conn):
        return ()
    gf = None if grupo_id is None else int(grupo_id)
    fila = conn.execute(_SQL_PANTALLA_FAST, (plataforma, gf, gf) * 4).fetchone()
    if not fila:
        return ()
    grupos_raw, lotes_raw, evals_raw, auths_raw, hay_live = fila
    if not grupos_raw:
        return ()
    if hay_live:
        f_live = conn.execute(_SQL_LOTES_LIVE_ESTADO, (plataforma, gf, gf)).fetchone()
        lotes_raw = f_live[0] if f_live and f_live[0] else ()

    cfg = settings if isinstance(settings, Mapping) else (settings_vigentes(conn) or {})
    moneda_plat = PLATAFORMAS_MONEDA[plataforma]
    modo_plat = modo_plataforma_desde_settings(cfg, plataforma)

    cids_grupo = sorted({int(r["campana_id"]) for r in grupos_raw if r.get("campana_id")})
    if campanas_vigentes is not None:
        info_act = {
            cid: (nom, cfg_id, pres, moneda_plat if pres is not None else None)
            for cid, (nom, cfg_id, pres) in campanas_vigentes.items()
        }
    elif cids_grupo:
        rows_c = conn.execute(_SQL_CAMPANAS_ACT_INFO, (cids_grupo,)).fetchall()
        info_act = {
            int(c): (nom, None if ci is None else int(ci), pr, None if m is None else str(m))
            for c, nom, ci, pr, m in rows_c
        }
    else:
        info_act = {}

    nombres: dict[int, str | None] = {cid: v[0] for cid, v in info_act.items()}
    faltantes = {
        int(d["campana_id"])
        for lt in (lotes_raw or ())
        for d in (lt.get("decisiones") or ())
        if int(d["campana_id"]) not in nombres
    } | {
        int(ev["campana_id"])
        for ev in (evals_raw or ())
        if ev.get("campana_id") is not None and int(ev["campana_id"]) not in nombres
    }
    if faltantes:
        for c_id, c_nom in conn.execute(
            "SELECT id, name FROM ad_entity WHERE id = ANY(%s::bigint[])", (sorted(faltantes),)
        ).fetchall():
            nombres[int(c_id)] = c_nom

    grupos_meta: dict[int, tuple[str, str]] = {}
    camps_por_grupo: dict[int, list[CampanaGrupoPresupuesto]] = {}
    for row in grupos_raw:
        gid = int(row["grupo_id"])
        grupos_meta.setdefault(gid, (str(row["nombre_base"]), str(row["tipo_producto"])))
        camps_por_grupo.setdefault(gid, [])
        cid_raw = row.get("campana_id")
        if cid_raw is None or int(cid_raw) not in info_act:
            continue
        cid = int(cid_raw)
        nom, cfg_id, pres_r, mon_c = info_act[cid]
        pres = redondea_centavos(Decimal(str(pres_r))) if pres_r is not None else None
        if pres is not None and pres <= 0:
            pres = None
        rev = (
            revision_config_campana(cfg_id, pres, str(mon_c))
            if cfg_id is not None and pres is not None and mon_c == moneda_plat
            else None
        )
        camps_por_grupo[gid].append(
            CampanaGrupoPresupuesto(cid, nom, row.get("rol"), pres, mon_c, cfg_id, rev)
        )

    lotes_por_grupo: dict[int, list[Mapping[str, Any]]] = {}
    for lt in lotes_raw or ():
        lotes_por_grupo.setdefault(int(lt["grupo_id"]), []).append(lt)
    evals_por_grupo: dict[int, list[Mapping[str, Any]]] = {}
    for ev in evals_raw or ():
        evals_por_grupo.setdefault(int(ev["grupo_id"]), []).append(ev)
    auth_por_grupo = {
        int(av["grupo_id"]): {
            "autorizacion_total_id": int(av["autorizacion_total_id"]),
            "grupo_id": int(av["grupo_id"]),
            "plataforma": str(av["platform"]),
            "moneda": str(av["moneda"]),
            "total_nuevo": _fmt_dec(av["total_nuevo"]),
            "destinos": dict(av["destinos"]),
            "revisiones": dict(av["revisiones"]),
            "vence_el": str(av["vence_el"]),
            "actor": str(av["actor"]),
            "creado_el": str(av["creado_el"]),
        }
        for av in (auths_raw or ())
    }

    salida: list[PropuestaGrupoPresupuesto] = []
    for gid in sorted(grupos_meta):
        nombre_base, tipo_prod = grupos_meta[gid]
        activas = tuple(camps_por_grupo.get(gid, ()))
        base_completa = bool(activas) and all(
            c.presupuesto_diario is not None and c.moneda == moneda_plat and c.revision is not None
            for c in activas
        )
        total_actual = (
            sum((c.presupuesto_diario for c in activas), Decimal("0.00")) if base_completa else None
        )
        evals_g = evals_por_grupo.get(gid, ())
        abstenciones = tuple(
            AbstencionVisible(
                campana_id=(
                    c_ev := None if ev.get("campana_id") is None else int(ev["campana_id"])
                ),
                campana_nombre=None if c_ev is None else nombres.get(c_ev),
                categoria=(cat := categoria_abstencion(str(ev["motivo"]))),
                motivo=str(ev["motivo"]),
                texto=_TEXTO_CATEGORIA.get(cat, str(ev["motivo"])),
                evidencia_sha256=ev.get("evidencia_sha256"),
                window_start=ev.get("window_start"),
                window_end=ev.get("window_end"),
                data_observed_at=ev.get("data_observed_at"),
            )
            for ev in evals_g
            if str(ev["motivo"]) not in _MOTIVOS_NO_ABSTENCION
        )
        fuente_stale = any(ab.categoria == "stale" for ab in abstenciones)
        lote_sel = _elige_lote_grupo(
            lotes_por_grupo.get(gid, ()), evals_g, fuente_stale=fuente_stale
        )
        salida.append(
            PropuestaGrupoPresupuesto(
                grupo_id=gid,
                nombre_base=nombre_base,
                tipo_producto=tipo_prod,
                plataforma=plataforma,
                moneda=moneda_plat,
                modo_plataforma=modo_plat,
                modo_grupo=modo_grupo_desde_settings(cfg, gid),
                modo_efectivo=modo_efectivo_presupuesto(cfg, plataforma, gid),
                total_actual=total_actual,
                campanas_activas=activas,
                propuesta=None if lote_sel is None else _construye_propuesta(lote_sel, nombres),
                abstenciones=abstenciones,
                fuente_stale=fuente_stale,
                alerta_stale=TEXTO_ALERTA_STALE if fuente_stale else None,
                autorizacion_total_vigente=auth_por_grupo.get(gid),
                puede_autorizar_total=base_completa,
            )
        )
    return tuple(salida)


def plan_presupuesto_lote(
    conn: Any, *, plataforma: str | None = None, grupo_id: int | None = None
) -> dict[str, Any]:
    """Contrato de `GET /api/ads-optimizer/presupuesto-lote/plan` (solo lectura)."""
    if grupo_id is not None:
        if type(grupo_id) is not int or grupo_id <= 0:
            raise AutorizacionTotalInvalida("grupo_id debe ser entero positivo")
        fila = conn.execute(
            "SELECT platform::text FROM campana_grupo WHERE id = %s", (grupo_id,)
        ).fetchone()
        if fila is None or str(fila[0]) not in PLATAFORMAS_MONEDA:
            raise AutorizacionTotalInvalida(f"grupo {grupo_id} no existe")
        plat_grupo = str(fila[0])
        if plataforma is not None and plataforma != plat_grupo:
            raise AutorizacionTotalInvalida(
                f"grupo {grupo_id} pertenece a {plat_grupo}, no a {plataforma}"
            )
        mercado = plat_grupo
    else:
        mercado = plataforma or "amazon_mx"
        if mercado not in PLATAFORMAS_MONEDA:
            raise AutorizacionTotalInvalida(f"plataforma invalida: {mercado!r}")

    grupos = lee_propuestas_presupuesto(conn, plataforma=mercado, grupo_id=grupo_id)
    grupos_d = [g.como_dict() for g in grupos]
    res: dict[str, Any] = {
        "plataforma": mercado,
        "moneda": PLATAFORMAS_MONEDA[mercado],
        "grupos": grupos_d,
    }
    if grupo_id is not None and grupos_d:
        g0 = grupos_d[0]
        res["grupo"] = g0
        res["grupo_id"] = g0["grupo_id"]
        res["total_actual"] = g0["total_actual"]
        res["campanas_activas"] = g0["campanas_activas"]
        res["revisiones"] = {
            str(c["campana_id"]): c["revision"] for c in g0["campanas_activas"] if c.get("revision")
        }
        res["propuesta"] = g0["propuesta"]
        res["abstenciones"] = g0["abstenciones"]
        res["fuente_stale"] = g0["fuente_stale"]
        res["alerta_stale"] = g0["alerta_stale"]
    return res


def _parse_monto_centavos(valor: object, campo: str) -> Decimal:
    if isinstance(valor, (bool, float)) or valor is None:
        raise AutorizacionTotalInvalida(f"{campo}: usa texto decimal exacto en centavos, sin float")
    if isinstance(valor, Decimal):
        dec = valor
    elif isinstance(valor, int):
        dec = Decimal(valor)
    elif isinstance(valor, str) and valor.strip():
        try:
            dec = Decimal(valor.strip())
        except InvalidOperation as exc:
            raise AutorizacionTotalInvalida(f"{campo}: importe decimal inválido") from exc
    else:
        raise AutorizacionTotalInvalida(f"{campo}: importe decimal inválido")
    if not dec.is_finite() or dec <= Decimal("0.00"):
        raise AutorizacionTotalInvalida(f"{campo}: debe ser mayor que cero")
    cuant = dec.quantize(CENTAVO)
    if dec != cuant:
        raise AutorizacionTotalInvalida(f"{campo}: debe expresarse en centavos exactos")
    return cuant


def _parse_clave_campana(clave: object, campo: str) -> int:
    if isinstance(clave, int) and not isinstance(clave, bool) and clave > 0:
        return clave
    if isinstance(clave, str) and clave.isascii() and clave.isdigit():
        val = int(clave)
        if val > 0 and clave == str(val):
            return val
    raise AutorizacionTotalInvalida(f"{campo}: campana_id inválido ({clave!r})")


def _parse_vence_el(valor: object, ahora: dt.datetime) -> dt.datetime:
    if isinstance(valor, dt.datetime):
        marca = valor
    elif isinstance(valor, str) and valor.strip():
        try:
            marca = dt.datetime.fromisoformat(valor.strip())
        except ValueError as exc:
            raise AutorizacionTotalInvalida("vence_el debe ser ISO-8601 con zona horaria") from exc
    else:
        raise AutorizacionTotalInvalida("vence_el es obligatorio")
    if marca.tzinfo is None or marca.utcoffset() is None:
        raise AutorizacionTotalInvalida("vence_el debe incluir zona horaria explícita")
    marca_utc = marca.astimezone(dt.UTC)
    if marca_utc <= ahora.astimezone(dt.UTC):
        raise AutorizacionTotalInvalida("vence_el debe estar en el futuro")
    return marca_utc


def registra_autorizacion_total(
    conn: psycopg.Connection,
    *,
    grupo_id: int,
    moneda: str,
    total_nuevo: object,
    destinos: object,
    revisiones: object,
    vence_el: object,
    actor: str,
    confirmacion: str,
    ahora: dt.datetime | None = None,
) -> dict[str, Any]:
    """Valida todos los campos en servidor e inserta en `presupuesto_autorizacion_total`.

    Solo `app_admin` escribe aqui; jamas crea lote, decision, intento ni llama a Amazon.
    """
    if type(confirmacion) is not str or confirmacion != LITERAL_AUTORIZAR_TOTAL:
        raise AutorizacionTotalInvalida(f"confirmación inválida: escribe {LITERAL_AUTORIZAR_TOTAL}")
    if type(actor) is not str or not actor.strip() or len(actor.strip()) > 200:
        raise AutorizacionTotalInvalida("actor obligatorio y no vacio")
    actor_limpio = actor.strip()
    if type(grupo_id) is not int or grupo_id <= 0:
        raise AutorizacionTotalInvalida("grupo_id debe ser entero positivo")

    ahora_utc = (ahora or dt.datetime.now(dt.UTC)).astimezone(dt.UTC)
    vence_utc = _parse_vence_el(vence_el, ahora_utc)
    total_dec = _parse_monto_centavos(total_nuevo, "total_nuevo")

    fila_g = conn.execute(
        "SELECT platform::text FROM campana_grupo WHERE id = %s", (grupo_id,)
    ).fetchone()
    if fila_g is None or str(fila_g[0]) not in PLATAFORMAS_MONEDA:
        raise AutorizacionTotalInvalida(f"grupo {grupo_id} no existe")
    plat = str(fila_g[0])
    moneda_plat = PLATAFORMAS_MONEDA[plat]
    if moneda != moneda_plat:
        raise AutorizacionTotalInvalida(
            f"moneda {moneda!r} incompatible con {plat} (esperada {moneda_plat})"
        )

    if not isinstance(destinos, Mapping) or not destinos:
        raise AutorizacionTotalInvalida("destinos debe ser un objeto no vacío por campaña")
    if not isinstance(revisiones, Mapping) or not revisiones:
        raise AutorizacionTotalInvalida("revisiones debe ser un objeto no vacío por campaña")

    dest_int: dict[int, Decimal] = {}
    for k, v in destinos.items():
        cid = _parse_clave_campana(k, "destinos")
        if cid in dest_int:
            raise AutorizacionTotalInvalida(f"campaña duplicada en destinos: {cid}")
        dest_int[cid] = _parse_monto_centavos(v, f"destinos[{cid}]")

    rev_int: dict[int, str] = {}
    for k, v in revisiones.items():
        cid = _parse_clave_campana(k, "revisiones")
        if cid in rev_int or type(v) is not str or not v.strip():
            raise AutorizacionTotalInvalida(f"revisión inválida para campaña {cid}")
        rev_int[cid] = v

    filas_act = conn.execute(
        "SELECT c.id, v.id, v.presupuesto_diario, v.presupuesto_moneda::text"
        " FROM campana_grupo_rol r"
        " JOIN ad_entity c ON c.id = r.ad_entity_id AND c.kind = 'campaign'"
        " JOIN ad_entity_state s ON s.ad_entity_id = c.id AND s.status = 'ENABLED'"
        " LEFT JOIN LATERAL ("
        "   SELECT o.id, o.presupuesto_diario, o.presupuesto_moneda"
        "   FROM ads_campana_config_observation o"
        "   WHERE o.ad_entity_id = c.id"
        "   ORDER BY o.observed_at DESC, o.id DESC LIMIT 1"
        " ) v ON true"
        " WHERE r.grupo_id = %s ORDER BY c.id",
        (grupo_id,),
    ).fetchall()
    if not filas_act:
        raise AutorizacionTotalInvalida(f"grupo {grupo_id} sin campañas activas")

    activas_info: dict[int, tuple[Decimal, str]] = {}
    total_antes = Decimal("0.00")
    for cid_r, cfg_r, pres_r, mon_r in filas_act:
        cid = int(cid_r)
        if cfg_r is None or pres_r is None or Decimal(pres_r) <= 0 or mon_r != moneda_plat:
            raise AutorizacionTotalInvalida(
                f"campaña {cid} sin presupuesto vigente en {moneda_plat}"
            )
        antes = redondea_centavos(Decimal(pres_r))
        rev_act = revision_config_campana(int(cfg_r), antes, moneda_plat)
        activas_info[cid] = (antes, rev_act)
        total_antes += antes

    ids_activos = set(activas_info)
    if set(dest_int) != ids_activos:
        raise AutorizacionTotalInvalida(
            "destinos debe cubrir exactamente las campañas activas del grupo"
            " (sin reparto automatico)"
        )
    if set(rev_int) != ids_activos:
        raise AutorizacionTotalInvalida(
            "revisiones debe cubrir exactamente las campañas activas del grupo"
        )
    if sum(dest_int.values(), Decimal("0.00")) != total_dec:
        raise AutorizacionTotalInvalida("la suma de destinos no coincide con total_nuevo")
    for cid, (_antes, rev_act) in activas_info.items():
        if rev_int[cid] != rev_act:
            raise AutorizacionTotalInvalida(
                f"revisión desactualizada para campaña {cid}: recarga el plan antes de autorizar"
            )
    if not any(dest_int[cid] != activas_info[cid][0] for cid in ids_activos):
        raise AutorizacionTotalInvalida("sin cambios respecto a los presupuestos vigentes")

    dest_json = {str(cid): f"{dest_int[cid]:.2f}" for cid in sorted(dest_int)}
    rev_json = {str(cid): rev_int[cid] for cid in sorted(rev_int)}
    auth_id, creado_el = conn.execute(
        "INSERT INTO presupuesto_autorizacion_total"
        " (grupo_id, platform, moneda, total_nuevo, destinos, revisiones,"
        "  vence_el, actor, go_literal)"
        " VALUES (%s, %s::platform, %s::currency, %s, %s, %s, %s, %s, %s)"
        " RETURNING id, creado_el",
        (
            grupo_id,
            plat,
            moneda_plat,
            total_dec,
            Jsonb(dest_json),
            Jsonb(rev_json),
            vence_utc,
            actor_limpio,
            LITERAL_AUTORIZAR_TOTAL,
        ),
    ).fetchone()
    return {
        "autorizacion_total_id": int(auth_id),
        "grupo_id": grupo_id,
        "plataforma": plat,
        "moneda": moneda_plat,
        "total_antes": f"{total_antes:.2f}",
        "total_nuevo": f"{total_dec:.2f}",
        "destinos": dest_json,
        "revisiones": rev_json,
        "vence_el": vence_utc.isoformat(),
        "actor": actor_limpio,
        "creado_el": creado_el.astimezone(dt.UTC).isoformat(),
    }


_SQL_NOTAS_ESTADO = (
    "WITH st AS ("
    " SELECT lote_id, cycle_id, tipo, modo_origen, estado, es_terminal, reversa_de_lote_id"
    " FROM v_presupuesto_lote_estado WHERE platform = %s::platform"
    ") SELECT"
    " COALESCE((SELECT array_agg(lote_id ORDER BY lote_id) FROM st WHERE NOT es_terminal),"
    "  ARRAY[]::bigint[]),"
    " COALESCE((SELECT array_agg(lote_id ORDER BY lote_id) FROM st"
    "  WHERE estado = 'compensacion_pendiente'), ARRAY[]::bigint[]),"
    " COALESCE((SELECT array_agg(lote_id ORDER BY lote_id) FROM st"
    "  WHERE estado = 'incierto' AND cycle_id < %s), ARRAY[]::bigint[]),"
    " COALESCE((SELECT array_agg(r.lote_id ORDER BY r.lote_id) FROM st r"
    "  WHERE r.tipo = 'reversa' AND r.modo_origen = 'live'"
    "  AND (NOT r.es_terminal OR (r.estado IN ('rechazado', 'invalidado')"
    "   AND (r.cycle_id = %s OR r.lote_id = ANY(%s::bigint[]))))"
    "  AND NOT EXISTS (SELECT 1 FROM st o"
    "   WHERE o.lote_id = r.reversa_de_lote_id AND o.estado = 'revertido')), ARRAY[]::bigint[]),"
    " EXISTS (SELECT 1 FROM st l"
    "  JOIN decision d ON d.presupuesto_lote_id = l.lote_id AND d.kind = 'budget'"
    "  JOIN apply_attempt a ON a.decision_id = d.id"
    "  WHERE l.modo_origen = 'live'"
    "  AND (NOT l.es_terminal OR (l.estado = 'rechazado'"
    "   AND (l.cycle_id = %s OR l.lote_id = ANY(%s::bigint[]))))"
    "  AND (a.resultado IN ('fallo:401', 'fallo:403', 'fallo:auth')"
    "   OR a.resultado ~ 'fallo:.*(401|403)' OR a.ack->>'status_code' IN ('401', '403')))"
)


def resumen_notas_presupuesto(
    conn: psycopg.Connection,
    platform: str,
    *,
    cycle_id: int,
    evals: Sequence[EvaluacionPresupuesto],
    abstenciones: int,
    lotes_live: Sequence[int],
    lotes_shadow: Sequence[int],
    auth_error: bool = False,
    lotes_tocados: Sequence[int] = (),
) -> dict[str, Any]:
    """Construye `optimizer_cycle.notes['presupuesto']` con estado vivo y alertas."""
    lotes_ab: list[int] = []
    comps: list[int] = []
    inc_pers: list[int] = []
    rev_inc: list[int] = []
    auth_db = False
    if esquema_presupuestos_disponible(conn):
        cid_i, toc = int(cycle_id), [int(x) for x in lotes_tocados]
        row = conn.execute(_SQL_NOTAS_ESTADO, (platform, cid_i, cid_i, toc, cid_i, toc)).fetchone()
        if row is not None:
            lotes_ab, comps = [int(x) for x in row[0]], [int(x) for x in row[1]]
            inc_pers, rev_inc = [int(x) for x in row[2]], [int(x) for x in row[3]]
            auth_db = bool(row[4])

    fuente_stale = sorted(
        {int(e.grupo_id) for e in evals if categoria_abstencion(e.motivo) == "stale"}
    )
    return {
        "evaluaciones": len(evals),
        "abstenciones": int(abstenciones),
        "lotes_live": [int(x) for x in lotes_live],
        "lotes_shadow": [int(x) for x in lotes_shadow],
        "lotes_abiertos": lotes_ab,
        "compensaciones": comps,
        "auth_bloqueado": bool(auth_error or auth_db),
        "fuente_stale": fuente_stale,
        "incertidumbre_persistente": inc_pers,
        "reversa_incompleta": rev_inc,
    }
