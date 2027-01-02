"""La meta de ACoS de una plataforma tal como la uso el motor (un solo lector).

Resumen, Dinero, Ajustes y Temporadas leen de aqui: el bloque `target` del
ultimo ciclo propio que lo guardo (`api_common.target_margen_del_ciclo`), con
la misma cascada del motor (meta de la plataforma > `target_aplicado` > la
meta manual de Ajustes DEL CICLO), la fecha del ajuste y si lo que manda hoy
se guardo despues. Sin ningun ciclo, manda la meta de Ajustes de hoy, sin
fecha. MeLi no tiene ciclos y queda sin meta.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal

from app.api_common import target_margen_del_ciclo
from app.db import config_vigente
from app.optimizer import goals as g

_SQL_GOAL_PLATAFORMA = """
SELECT scope, ad_entity_id, platform, target_acos_pct, bid_floor, bid_ceiling,
       bid_currency, harvest_campaign_id, harvest_ad_group_id,
       harvest_default_bid, enabled, mode
  FROM ads_optimizer_goal
 WHERE scope = 'platform' AND platform = %s::platform
 ORDER BY id DESC
 LIMIT 1
"""

# «Todavia no lo he leido» no es «no hay meta propia»: quien ya la leyo pasa
# `goal=None` y no se vuelve a consultar.
_SIN_LEER = object()


@dataclass(frozen=True)
class MetaPlataforma:
    """Lo que las pantallas dicen de la meta de una plataforma."""

    valor: Decimal | None
    peldano: str | None
    fecha_ajuste: dt.datetime | None
    config_despues: bool
    sin_medir: bool


def _goal_plataforma(conn, plataforma: str) -> g.Goal | None:
    """Goal propio de `plataforma`, o None si no existe."""
    fila = conn.execute(_SQL_GOAL_PLATAFORMA, (plataforma,)).fetchone()
    return None if fila is None else g.goal_desde_fila(fila)


def meta_plataforma(
    conn,
    plataforma: str,
    *,
    goal: g.Goal | None | object = _SIN_LEER,
    settings: Mapping | None = None,
) -> MetaPlataforma:
    """La meta vigente de `plataforma`, de que peldano sale y de cuando es.

    La cascada es la del motor (`goals.meta_acos`): la meta propia de la
    plataforma, la que aplico el ultimo ciclo y la meta manual de Ajustes.
    `goal` y `settings` pueden venir ya resueltos del llamador (`goal=None`
    significa que no hay meta propia); si no, se leen aqui.

    Con un ciclo que guardo bloque `target`, la fecha es la de ese ajuste para
    CUALQUIER peldano y la meta manual es la del bloque, no la de hoy: la
    configuracion nueva entra en el siguiente ajuste. Sin ciclo no hay fecha ni
    aviso. `sin_medir` solo cuando el margen convergia hacia Ajustes sin poder
    medirse."""
    if settings is None:
        vigente = config_vigente(conn)
        settings = vigente[1] if vigente is not None else {}
    if goal is _SIN_LEER:
        goal = _goal_plataforma(conn, plataforma)
    ajuste = target_margen_del_ciclo(conn, plataforma)
    if ajuste is None:
        valor, peldano = g.meta_acos(goal, g.target_desde_settings(settings, plataforma))
        return MetaPlataforma(valor, peldano, None, False, False)
    valor, peldano = g.meta_acos(goal, ajuste.setting, margen=ajuste.valor)
    return MetaPlataforma(
        valor=valor,
        peldano=peldano,
        fecha_ajuste=ajuste.fecha,
        config_despues=ajuste.config_despues,
        sin_medir=bool(peldano == "margen_plataforma" and not ajuste.medido),
    )
