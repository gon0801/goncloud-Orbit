"""La meta de ACoS de una plataforma tal como la uso el motor (un solo lector).

Resumen, Dinero, Ajustes y Temporadas leen de aqui: el `target_aplicado` del
ultimo ciclo que guardo un bloque `target` (`api_common.target_margen_del_ciclo`),
con la misma cascada del motor (meta de la plataforma > margen de la plataforma
> meta manual de Ajustes), la fecha del ajuste y si la configuracion vigente ya
es posterior. MeLi no tiene ciclos y queda sin meta.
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
 ORDER BY id
"""


@dataclass(frozen=True)
class MetaPlataforma:
    """Lo que las pantallas dicen de la meta de una plataforma."""

    valor: Decimal | None
    peldano: str | None
    fecha_ajuste: dt.datetime | None
    config_despues: bool
    sin_medir: bool


def _goal_plataforma(conn, plataforma: str) -> g.Goal | None:
    """Goal de plataforma de `plataforma` (el ultimo si hubiera mas de uno)."""
    goal = None
    for fila in conn.execute(_SQL_GOAL_PLATAFORMA, (plataforma,)).fetchall():
        goal = g.Goal(
            scope=fila[0],
            ad_entity_id=fila[1],
            platform=fila[2],
            target_acos_pct=fila[3],
            bid_floor=fila[4],
            bid_ceiling=fila[5],
            bid_currency=fila[6],
            harvest_campaign_id=fila[7],
            harvest_ad_group_id=fila[8],
            harvest_default_bid=fila[9],
            enabled=fila[10],
            mode=fila[11],
        )
    return goal


def meta_plataforma(
    conn,
    plataforma: str,
    *,
    goal: g.Goal | None = None,
    settings: Mapping | None = None,
) -> MetaPlataforma:
    """La meta vigente de `plataforma`, de que peldano sale y de cuando es.

    La cascada es la del motor (`goals.meta_acos`): la meta de la plataforma,
    el margen que aplico el ultimo ciclo y la meta manual de Ajustes. `goal` y
    `settings` pueden venir ya resueltos del llamador; si no, se leen aqui.
    Cuando la meta sale del margen (`peldano == 'margen_plataforma'`) trae la
    fecha del ciclo, si la config es posterior y si el motor no pudo medir el
    margen (`sin_medir`)."""
    if settings is None:
        vigente = config_vigente(conn)
        settings = vigente[1] if vigente is not None else {}
    if goal is None:
        goal = _goal_plataforma(conn, plataforma)
    ajuste = target_margen_del_ciclo(conn, plataforma)
    valor, peldano = g.meta_acos(
        goal,
        g.target_desde_settings(settings, plataforma),
        margen=ajuste.valor,
    )
    del_ajuste = peldano == "margen_plataforma"
    return MetaPlataforma(
        valor=valor,
        peldano=peldano,
        fecha_ajuste=ajuste.fecha if del_ajuste else None,
        config_despues=ajuste.config_despues if del_ajuste else False,
        sin_medir=bool(del_ajuste and not ajuste.medido),
    )
