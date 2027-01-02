"""Lecturas de la tarjeta «Temporadas de venta» (TEMPORADA 01 A/B).

Extraido de `app/api_dashboard.py` (Ola F1) para romper la inversion de
dependencia desde `app/config_write.py` y `app/api_temporada.py`: ahora ambos
importan este modulo hoja en vez del router HTTP.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping
from decimal import Decimal

from app.db import _SQL_CONFIG_VIGENTE as _SQL_CONFIG_VIGENTE
from app.db import config_vigente
from app.etiquetas import etiqueta
from app.formato import fecha_corta
from app.meta_plataforma import MetaPlataforma, meta_plataforma
from app.optimizer import goals as g
from app.optimizer import temporada
from app.optimizer.bid import PLATAFORMAS_MONEDA
from app.temporada_io import sql_pausas_de_baja

_SQL_GOALS_SETTINGS = """
SELECT g.id, g.scope, g.ad_entity_id, g.platform, g.target_acos_pct, g.bid_floor,
       g.bid_ceiling, g.bid_currency, g.harvest_campaign_id, g.harvest_ad_group_id,
       g.harvest_default_bid, g.enabled, g.mode, e.platform, e.name
  FROM ads_optimizer_goal g
  LEFT JOIN ad_entity e ON e.id = g.ad_entity_id
 ORDER BY g.id
"""

_SQL_EQUILIBRIO_TEMPORADA = """
SELECT platform, ventana_desde, ventana_hasta, venta_total, venta_cubierta,
       cargos_con_orden, cargos_sin_orden, cogs, cobertura, dias_con_venta,
       fees_sin_tipo, margen_neto_pct, ledger_fresco_at, moneda,
       cogs_vigente, cobertura_vigente, margen_vigente_pct
  FROM v_target_margen_plataforma
 WHERE platform = %s::platform
"""

COLUMNAS_EQUILIBRIO_TEMPORADA = (
    "platform",
    "ventana_desde",
    "ventana_hasta",
    "venta_total",
    "venta_cubierta",
    "cargos_con_orden",
    "cargos_sin_orden",
    "cogs",
    "cobertura",
    "dias_con_venta",
    "fees_sin_tipo",
    "margen_neto_pct",
    "ledger_fresco_at",
    "moneda",
    "cogs_vigente",
    "cobertura_vigente",
    "margen_vigente_pct",
)

RAZON_SIN_EQUILIBRIO = {
    "cobertura_baja": "faltan costos de algunos productos",
    "ledger_rancio": "los datos de ventas tienen más de 3 días",
    "ventana_corta": "hay pocas ventas en los últimos 90 días",
    "sin_margen": "sin margen medido en la ventana",
}

_SQL_ESTADO_BAJA_DECISIONES = """
SELECT ultima.ad_entity_id,
       ultima.confirmada
  FROM (
    SELECT DISTINCT ON (d.ad_entity_id)
           d.ad_entity_id,
           d.id AS decision_id,
           (d.inputs->>'temporada_episodio_id')::bigint AS episodio_id,
           EXISTS (SELECT 1 FROM decision_application da
                    WHERE da.decision_id = d.id
                      AND da.verify_ok IS TRUE) AS confirmada
      FROM decision d
      JOIN ad_entity e ON e.id = d.ad_entity_id
      JOIN optimizer_cycle c ON c.id = d.cycle_id
     WHERE e.platform = %s::platform
       AND c.mode = 'live'
       AND d.kind = 'bid'
       AND d.inputs->>'motivo' IN ('entra_temporada_baja', 'ajusta_temporada_baja')
       AND (d.decided_at AT TIME ZONE 'UTC')::date >= %s
     ORDER BY d.ad_entity_id, d.decided_at DESC, d.id DESC
  ) ultima
 WHERE NOT EXISTS (SELECT 1 FROM decision_sin_aplicar dsa
                    WHERE dsa.decision_id = ultima.decision_id)
   AND (
       ultima.confirmada
       OR NOT EXISTS (SELECT 1 FROM temporada_exclusion tx
                       WHERE tx.episodio_id = ultima.episodio_id
                         AND tx.ad_entity_id = ultima.ad_entity_id)
   )
"""

_SQL_ESTADO_BAJA_KEYWORDS = """
WITH tocadas AS (
    SELECT DISTINCT d.ad_entity_id
      FROM decision d
      JOIN optimizer_cycle c ON c.id = d.cycle_id
     WHERE c.mode = 'live'
       AND d.kind = 'bid'
       AND d.inputs->>'motivo' IN ('entra_temporada_baja', 'ajusta_temporada_baja')
       AND (d.decided_at AT TIME ZONE 'UTC')::date >= %s
)
SELECT count(*) AS total,
       count(*) FILTER (WHERE h.current_bid IS NULL AND t.ad_entity_id IS NULL) AS grupo,
       count(*) FILTER (WHERE t.ad_entity_id IS NULL) AS sin_tocar
  FROM v_hoja_activa h
  LEFT JOIN tocadas t ON t.ad_entity_id = h.hoja_id
 WHERE h.platform = %s::platform
"""

_SQL_PAUSADAS_DE_BAJA = sql_pausas_de_baja(
    select_cols=(
        "DISTINCT ON (q.ad_entity_id) q.ad_entity_id, COALESCE(e.keyword_text, e.name) AS texto"
    ),
    joins_extra=(
        "  JOIN optimizer_cycle c        ON c.id = d.cycle_id\n"
        "  JOIN ad_entity e              ON e.id = q.ad_entity_id"
    ),
    where_extra="   AND c.mode = 'live'\n   AND (d.decided_at AT TIME ZONE 'UTC')::date >= %s",
    order_by=" ORDER BY q.ad_entity_id",
)


def _config_vigente_con_id(conn) -> tuple[int | None, dict]:
    """(id, settings) de la config_version VIGENTE; sin config -> (None, {})."""
    vigente = config_vigente(conn)
    return vigente if vigente is not None else (None, {})


def _goal_desde_fila(fila) -> g.Goal:
    """Reconstruye un Goal desde una fila de `ads_optimizer_goal`."""
    (
        scope,
        ad_entity_id,
        platform,
        target_acos_pct,
        bid_floor,
        bid_ceiling,
        bid_currency,
        harvest_campaign_id,
        harvest_ad_group_id,
        harvest_default_bid,
        enabled,
        mode,
    ) = fila
    return g.Goal(
        scope=scope,
        ad_entity_id=ad_entity_id,
        platform=platform,
        target_acos_pct=target_acos_pct,
        bid_floor=bid_floor,
        bid_ceiling=bid_ceiling,
        bid_currency=bid_currency,
        harvest_campaign_id=harvest_campaign_id,
        harvest_ad_group_id=harvest_ad_group_id,
        harvest_default_bid=harvest_default_bid,
        enabled=enabled,
        mode=mode,
    )


def _numero_corto(valor: Decimal) -> str:
    """Porcentaje que escribe una persona: hasta dos decimales y sin ceros de relleno."""
    return format(valor.quantize(Decimal("0.01")).normalize(), "f")


def _pct_calculado(valor: Decimal) -> str:
    """Porcentaje que calcula Orbit (equilibrio, meta que sale del margen): dos decimales."""
    return str(valor.quantize(Decimal("0.01")))


def _equilibrio_de_fila(fila: Mapping, hoy: dt.date) -> dict:
    medicion = g.medicion_desde_fila(fila)
    motivo = g.motivo_dato_invalido(medicion, hoy)
    if motivo is None:
        return {"equilibrio": medicion.margen_neto_pct, "razon": None}
    if motivo == "sin_margen" and (fila.get("fees_sin_tipo") or 0) > 0:
        razon = "hay cargos de Amazon sin clasificar"
    else:
        razon = RAZON_SIN_EQUILIBRIO.get(motivo, RAZON_SIN_EQUILIBRIO["sin_margen"])
    return {"equilibrio": None, "razon": razon}


def _frase_meta_hoy(
    texto_meta: str,
    *,
    calculado: bool,
    sin_medir: bool,
    fecha_ajuste: dt.datetime | None,
    config_despues: bool,
) -> str:
    """«Hoy tu meta es ...»: dice de que ajuste sale y si la config es posterior.

    Solo la meta que calcula Orbit (el margen) dice «sale de tu margen»; si el
    motor no pudo medir y va acercando la meta a la de Ajustes, lo dice asi."""
    if not calculado:
        return f"Hoy tu meta es {texto_meta} %."
    if sin_medir:
        origen = "el motor no pudo medir el margen y va acercando la meta a la de Ajustes"
    else:
        origen = "sale de tu margen"
    fecha_txt = fecha_corta(fecha_ajuste) if fecha_ajuste is not None else None
    if fecha_txt is not None:
        origen += f"; ajuste del {fecha_txt}"
    frase = f"Hoy tu meta es {texto_meta} % ({origen})."
    if config_despues and fecha_txt is not None:
        frase += (
            f" La configuración vigente se guardó después del ajuste del {fecha_txt}:"
            " entra en el siguiente ajuste."
        )
    return frase


def equilibrio_temporada(
    conn,
    plataforma: str,
    *,
    meta_hoy: Decimal | None,
    peldano: str | None,
    meta_alta: Decimal | None,
    hoy: dt.date,
    fecha_ajuste: dt.datetime | None = None,
    sin_medir: bool = False,
    config_despues: bool = False,
) -> dict:
    """Equilibrio con el costo vigente y avisos para la tarjeta de temporada."""
    calculado = peldano in ("margen_plataforma", "margen_familia", "margen_producto")
    texto_meta_hoy = (
        None
        if meta_hoy is None
        else (_pct_calculado(meta_hoy) if calculado else _numero_corto(meta_hoy))
    )
    frase_meta_hoy = (
        None
        if texto_meta_hoy is None
        else _frase_meta_hoy(
            texto_meta_hoy,
            calculado=calculado,
            sin_medir=sin_medir,
            fecha_ajuste=fecha_ajuste,
            config_despues=config_despues,
        )
    )
    fila = conn.execute(_SQL_EQUILIBRIO_TEMPORADA, (plataforma,)).fetchone()
    resuelto = (
        _equilibrio_de_fila(dict(zip(COLUMNAS_EQUILIBRIO_TEMPORADA, fila, strict=True)), hoy)
        if fila is not None
        else {"equilibrio": None, "razon": RAZON_SIN_EQUILIBRIO["sin_margen"]}
    )
    equilibrio = resuelto["equilibrio"]
    razon = resuelto["razon"]
    linea = (
        None
        if equilibrio is None
        else (
            "Punto de equilibrio con el costo de hoy:"
            f" {_pct_calculado(equilibrio)} %. Arriba de ese ACoS pierdes dinero en cada venta."
        )
    )
    nombre = etiqueta(plataforma, "plataforma")
    avisos: list[str] = []
    if equilibrio is not None:
        eq = _pct_calculado(equilibrio)
        if meta_alta is not None and meta_alta >= equilibrio:
            meta_txt = _numero_corto(meta_alta)
            avisos.append(
                f"Con una meta de {meta_txt} % en temporada alta, Orbit acepta ventas que"
                f" pierden dinero en {nombre}: las que salen con un ACoS entre tu punto de"
                f" equilibrio, {eq} %, y {meta_txt} %."
            )
        if meta_hoy is not None and meta_hoy >= equilibrio:
            meta_txt = texto_meta_hoy
            avisos.append(
                f"Con tu meta de hoy de {meta_txt} %, Orbit ya acepta ventas que pierden"
                f" dinero en {nombre}: las que salen con un ACoS entre tu punto de"
                f" equilibrio, {eq} %, y {meta_txt} %."
            )
    return {
        "equilibrio": None if equilibrio is None else _pct_calculado(equilibrio),
        "linea": linea,
        "razon": razon,
        "aviso": " ".join(avisos) or None,
        "frase_meta_hoy": frase_meta_hoy,
        "meta_alta_frase": (
            None if meta_alta is None else f"En temporada alta: {_numero_corto(meta_alta)} %."
        ),
    }


def _goals_plataforma(conn) -> dict[str, tuple[int, g.Goal]]:
    """Lee goals de plataforma UNA sola vez (evita N+1 en `metas_vigentes_temporada`)."""
    salida: dict[str, tuple[int, g.Goal]] = {}
    for fila in conn.execute(_SQL_GOALS_SETTINGS).fetchall():
        if fila[1] == "platform":
            goal = _goal_desde_fila(fila[1:13])
            if goal.platform is not None and goal.platform not in salida:
                salida[goal.platform] = (fila[0], goal)
    return salida


def metas_vigentes_temporada_detalle(conn) -> dict[str, MetaPlataforma]:
    """Meta de cada plataforma con su peldano, fecha del ajuste y avisos.

    Una sola lectura de goals y config; cada plataforma sale del lector unico
    `meta_plataforma` (Regla 2)."""
    settings = _config_vigente_con_id(conn)[1]
    por_plat = _goals_plataforma(conn)
    salida: dict[str, MetaPlataforma] = {}
    for plataforma in PLATAFORMAS_MONEDA:
        par = por_plat.get(plataforma)
        goal = par[1] if par is not None else None
        salida[plataforma] = meta_plataforma(conn, plataforma, goal=goal, settings=settings)
    return salida


def metas_vigentes_temporada(conn) -> tuple[dict[str, Decimal], dict[str, str | None]]:
    """Meta que gobierna hoy cada plataforma y su peldano (1 sola lectura de goals)."""
    detalle = metas_vigentes_temporada_detalle(conn)
    metas = {p: m.valor for p, m in detalle.items() if m.valor is not None}
    peldanos = {p: m.peldano for p, m in detalle.items()}
    return metas, peldanos


def pausadas_de_baja(
    conn, plataforma: str, inicio: dt.date, mantener: frozenset[int] | set[int]
) -> list[dict]:
    """Keywords que Orbit pauso en esta baja y va a reactivar al terminar."""
    filas = conn.execute(_SQL_PAUSADAS_DE_BAJA, (plataforma, inicio, sorted(mantener))).fetchall()
    return [{"ad_entity_id": fila[0], "nombre": fila[1] or f"keyword #{fila[0]}"} for fila in filas]


def estado_de_baja(conn, plataforma: str, config: temporada.ConfigTemporada, hoy: dt.date) -> dict:
    """Conteos y lista de pausadas de la baja vigente."""
    estacion = temporada.resuelve(config, hoy)
    if estacion.fase != "baja":
        return {}
    inicio = estacion.inicio_bloque
    confirmados = pendientes = 0
    for fila in conn.execute(_SQL_ESTADO_BAJA_DECISIONES, (plataforma, inicio)).fetchall():
        if fila[1]:
            confirmados += 1
        else:
            pendientes += 1
    _total, grupo, sin_tocar = conn.execute(
        _SQL_ESTADO_BAJA_KEYWORDS, (inicio, plataforma)
    ).fetchone()
    frase_sin_tocar = f"Sin tocar: {sin_tocar}."
    if grupo:
        usan, ajustar = ("usa", "ajustarla") if grupo == 1 else ("usan", "ajustarlas")
        frase_sin_tocar += (
            f" De ellas, {grupo} {usan} la puja de su grupo; Orbit también puede {ajustar}."
        )
    return {
        "fase": "baja",
        "desde": inicio.isoformat(),
        "confirmados": confirmados,
        "pendientes": pendientes,
        "sin_tocar": sin_tocar,
        "frase_sin_tocar": frase_sin_tocar,
        "pausadas": pausadas_de_baja(conn, plataforma, inicio, config.mantener_pausadas),
    }


def resumen_temporada_para_guardado(
    conn, settings_antes: Mapping, settings_nuevo: Mapping, hoy: dt.date
) -> temporada.ResumenTemporada | None:
    """«Así queda tu año» para la respuesta del guardado."""
    config_antes = temporada.desde_settings(settings_antes)
    config_nueva = temporada.desde_settings(settings_nuevo)
    if config_nueva is None:
        return None
    meta_alta = {
        p: temporada.meta_alta_desde_settings(settings_nuevo, p)
        for p in temporada.PLATAFORMAS_TEMPORADA
    }
    return temporada.resumen(
        config_nueva,
        hoy,
        antes=config_antes,
        metas_hoy=metas_vigentes_temporada(conn)[0],
        meta_alta=meta_alta,
    )


def temporada_formulario(settings: Mapping) -> dict:
    """Prellenado de la tarjeta: config GUARDADA o defaults de formulario."""
    guardada = temporada.desde_settings(settings)
    salida = {
        "guardada": guardada is not None,
        "meses": list(temporada.MESES_POR_DEFECTO),
        "fin_anticipado": None,
        "mantener_pausadas": [],
        **temporada.FORMULARIO_POR_DEFECTO,
    }
    if guardada is not None:
        blob = temporada.como_guardada(guardada)
        salida["meses"] = list(blob["meses"])
        salida["fin_anticipado"] = blob["fin_anticipado"]
        salida["mantener_pausadas"] = list(blob["mantener_pausadas"])
        for clave in (
            "reduccion_baja_pct",
            "dias_preparacion",
            "mult_cortes_baja",
            "aumento_presupuesto_alta_pct",
        ):
            salida[clave] = blob[clave]
    return salida
