"""Ciclo de evaluacion de propuestas de MeLi Ads 01 (MELI ADS 01, M4).

UNICO camino que lee la foto de MeLi Ads y escribe propuestas (regla 1). Corre
con `ORBIT_DSN_DECIDE`, en UNA transaccion y bajo el candado
`pg_advisory_xact_lock(hashtext('meli-ads-modo'))` que comparte con
`app.meli_ads.modo`: un cambio de modo nunca se cruza con un ciclo en vuelo.

Contrato (diseno aprobado, matriz de fallos filas 2 a 6):

- `off` (o sin clave): termina sin escribir nada.
- Sin una corrida `meli_ads_detalle` `ok = true` que haya terminado despues de
  que cerrara `D-1` en `America/Mexico_City`: se abstiene fail-closed y NO toca
  las propuestas abiertas.
- Margen por publicacion: ULTIMA fila por `(listing_id, miembro)` en
  `estimacion_escenario` (`platform = 'meli' AND canal = 'meli'`); la
  publicacion solo tiene margen si TODAS esas ultimas filas estan
  `disponible` y en `S4` (jamas cae a una `disponible` vieja) y se toma el
  `MIN(contribucion_pct)`. Guarda global de frescura de 48 h.
- Catalogo (`meli_publicacion_observation`, 48 h) y ventas 90d
  (`ledger_event` MeLi, 72 h) con sus guardas: sin ellos se abstienen las
  reglas que los necesitan y las abiertas NO caducan.
- `budget` historico por dia desde `meli_ads_campana_estado_obs` (el dia local
  del `observed_at`), la unica fuente del "topo el 90 por ciento".
- Persiste cierres, aperturas y mediciones 14d en la misma transaccion, mas
  una fila append-only en `meli_ads_evaluacion` con la entrada congelada.
- Cero escrituras en `ads_metric_observation`/`apply_queue` y cero avisos: el
  alcance es solo lectura / propuestas.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

import psycopg
from psycopg.types.json import Json

from app.dia_cerrado import dia_local, fin_del_dia
from app.meli_ads import campanas, politica, pruebas
from app.meli_ads.modo import SQL_CANDADO_MODO, modo_vigente

FUENTE_INGESTA = "meli_ads_detalle"
DIAS_VENTANA = 30
DIAS_CONTEXTO = 60
DIAS_CIERRES_RECIENTES = 90
HORAS_MARGEN = 48
HORAS_CATALOGO = 48
HORAS_LEDGER = 72
ZONA = "America/Mexico_City"

_SQL_INGESTA = """
SELECT 1 FROM ingest_run
 WHERE source = %s AND ok = true AND finished_at >= %s
 LIMIT 1
"""

_SQL_METRICAS_CAMPANA = """
SELECT campaign_id, metric_date, cost, total_amount, clicks, prints
  FROM v_meli_ads_campana_latest
 WHERE metric_date BETWEEN %s AND %s
"""
_SQL_METRICAS_ANUNCIO = """
SELECT item_id, metric_date, cost, total_amount, clicks, prints
  FROM v_meli_ads_anuncio_latest
 WHERE metric_date BETWEEN %s AND %s
"""
_SQL_ESTADO_CAMPANAS = """
SELECT campaign_id, nombre, status, budget, acos_target
  FROM v_meli_ads_campana_estado_actual
"""
_SQL_ESTADO_ANUNCIOS = """
SELECT item_id, campaign_id, titulo, permalink, ad_status,
       total_amount_30d_api, cost_30d_api
  FROM v_meli_ads_anuncio_estado_actual
"""
_SQL_BUDGET_HISTORICO = """
SELECT campaign_id, (observed_at AT TIME ZONE 'America/Mexico_City')::date AS dia, budget
  FROM meli_ads_campana_estado_obs
 WHERE (observed_at AT TIME ZONE 'America/Mexico_City')::date BETWEEN %s AND %s
 ORDER BY campaign_id, dia, observed_at
"""
# Ultima fila S4 por publicacion en `estimacion_escenario` (mismo contrato que
# `app/estimacion_siembra.py` y `app/estimacion_reader.py`: S4 ya consolida el
# miembro mas conservador en una fila por `listing_id`, mientras el cron legado
# S3 sigue escribiendo filas con `miembro_product_id IS NULL` que no deben
# contaminar S4). Si la ultima fila S4 es `desactualizada`/`incompleta`,
# `margen_publicacion` devuelve `None` sin caer a una `disponible` S4 vieja.
_SQL_MARGENES = """
WITH ultima AS (
    SELECT DISTINCT ON (e.listing_id)
           e.listing_id,
           e.estado,
           e.formula_version,
           e.contribucion_pct,
           e.contribucion,
           e.observed_at
      FROM estimacion_escenario e
     WHERE e.platform = 'meli'
       AND e.canal = 'meli'
       AND e.formula_version = 'S4'
     ORDER BY e.listing_id, e.observed_at DESC, e.id DESC
)
SELECT l.external_id, u.estado, u.formula_version, u.contribucion_pct,
       u.contribucion, u.observed_at
  FROM ultima u
  JOIN listing l ON l.id = u.listing_id
 WHERE l.platform = 'meli'
"""
_SQL_CATALOGO = """
SELECT DISTINCT ON (item_id) item_id, estado, stock, variantes, observed_at
  FROM meli_publicacion_observation
 ORDER BY item_id, observed_at DESC, id DESC
"""
_SQL_LEDGER = """
SELECT l.external_id, count(*), max(le.observed_at)
  FROM ledger_event le
  JOIN ledger_event_atribucion a
    ON a.ledger_event_id = le.id AND a.platform = 'meli'
  JOIN listing l ON l.id = a.listing_id AND l.platform = 'meli'
 WHERE le.platform = 'meli' AND le.kind = 'sale'
   AND le.event_date BETWEEN %s AND %s
 GROUP BY l.external_id
"""
_SQL_LEDGER_FRESCURA = """
SELECT max(observed_at) FROM ledger_event WHERE platform = 'meli' AND kind = 'sale'
"""
_SQL_ABIERTAS = """
SELECT id, tipo, nivel, entidad_id, modo, abierta_el, snapshot_antes, valores_sugeridos
  FROM meli_ads_propuesta
 WHERE estado = 'abierta' AND modo = %s
"""
_SQL_CIERRES_RECIENTES = """
SELECT tipo, nivel, entidad_id, estado,
       (cerrada_el AT TIME ZONE 'America/Mexico_City')::date,
       descartada_hasta
  FROM meli_ads_propuesta
 WHERE estado <> 'abierta' AND modo = %s AND cerrada_el IS NOT NULL
   AND (cerrada_el >= %s OR descartada_hasta >= %s)
"""
_SQL_EVALUACION = """
INSERT INTO meli_ads_evaluacion (fecha_corte, decided_at, modo, politica, entrada, resultado)
VALUES (%s, %s, %s, %s, %s, %s)
RETURNING id
"""
_SQL_CIERRA = """
UPDATE meli_ads_propuesta
   SET estado = %s, cerrada_el = %s, cierre_motivo = %s
 WHERE id = %s AND estado = 'abierta'
"""
_SQL_ABRE = """
INSERT INTO meli_ads_propuesta
    (tipo, nivel, entidad_id, modo, estado, titulo, accion_humana, resumen,
     dinero_en_juego, moneda, snapshot_antes, valores_sugeridos, contexto,
     evaluacion_id, abierta_el)
VALUES (%s, %s, %s, %s, 'abierta', %s, %s, %s, %s, 'MXN', %s, %s, %s, %s, %s)
"""
_SQL_POR_MEDIR = """
SELECT id, nivel, entidad_id, (cerrada_el AT TIME ZONE 'America/Mexico_City')::date
  FROM meli_ads_propuesta
 WHERE estado = 'aplicada_observada' AND medicion_14d IS NULL AND modo = %s
"""
_SQL_MIDE = """
UPDATE meli_ads_propuesta SET medicion_14d = %s, medida_el = %s WHERE id = %s
"""
_SQL_DIAS_CAMPANA = """
SELECT metric_date, cost, total_amount, clicks FROM v_meli_ads_campana_latest
 WHERE campaign_id = %s AND metric_date BETWEEN %s AND %s
 ORDER BY metric_date
"""
_SQL_DIAS_ANUNCIO = """
SELECT metric_date, cost, total_amount, clicks FROM v_meli_ads_anuncio_latest
 WHERE item_id = %s AND metric_date BETWEEN %s AND %s
 ORDER BY metric_date
"""
_SQL_DIAS_PRUEBA = """
SELECT item_id, metric_date, clicks, cost, total_amount, direct_amount
  FROM v_meli_ads_anuncio_latest
 WHERE item_id = ANY(%s) AND metric_date BETWEEN %s AND %s
 ORDER BY item_id, metric_date
"""
_SQL_HISTORIAL_PRUEBAS = """
SELECT tipo, entidad_id, estado,
       (cerrada_el AT TIME ZONE 'America/Mexico_City')::date
  FROM meli_ads_propuesta
 WHERE tipo IN ('iniciar_prueba', 'terminar_prueba')
   AND estado <> 'abierta' AND cerrada_el IS NOT NULL
   AND modo = %s
 ORDER BY entidad_id, cerrada_el, id
"""
_SQL_SETTINGS = "SELECT settings FROM config_version ORDER BY id DESC LIMIT 1"


def margen_publicacion(
    filas: list[tuple[str, str, Decimal | None]],
) -> Decimal | None:
    """`MIN(contribucion_pct)` solo si TODAS las ultimas filas son disponible/S4.

    `filas` trae `(estado, formula_version, contribucion_pct)` de la ULTIMA
    fila de cada miembro. Una sola ultima fila `desactualizada` o `incompleta`
    deja la publicacion SIN margen: nunca se cae a una `disponible` vieja.
    """
    if not filas:
        return None
    for estado, formula, pct in filas:
        if estado != "disponible" or formula != "S4" or pct is None:
            return None
    return min(pct for _estado, _formula, pct in filas if pct is not None)


def _ingesta_cubre(conn: psycopg.Connection, fecha_corte: dt.date) -> bool:
    """Existe una corrida `ok` que termino despues de que cerrara `fecha_corte`."""
    limite = fin_del_dia("meli", fecha_corte)
    return conn.execute(_SQL_INGESTA, (FUENTE_INGESTA, limite)).fetchone() is not None


def _metricas(
    conn: psycopg.Connection, sql: str, desde: dt.date, hasta: dt.date
) -> dict[str, dict[dt.date, tuple[Decimal | None, Decimal | None, int | None, int | None]]]:
    salida: dict[str, dict[dt.date, tuple]] = {}
    for entidad, fecha, cost, total, clicks, prints in conn.execute(sql, (desde, hasta)):
        salida.setdefault(entidad, {})[fecha] = (cost, total, clicks, prints)
    return salida


def _serie(
    metricas: dict[dt.date, tuple],
    budgets: dict[dt.date, Decimal],
    desde: dt.date,
    hasta: dt.date,
    *,
    con_budget: bool,
) -> tuple[politica.MetricaDia, ...]:
    dias: list[politica.MetricaDia] = []
    fecha = desde
    while fecha <= hasta:
        cost, total, clicks, prints = metricas.get(fecha, (None, None, None, None))
        dias.append(
            politica.MetricaDia(
                fecha=fecha,
                cost=cost,
                total_amount=total,
                clicks=clicks,
                budget_dia=budgets.get(fecha) if con_budget else None,
                prints=prints,
            )
        )
        fecha += dt.timedelta(days=1)
    return tuple(dias)


def _lee_margenes(
    conn: psycopg.Connection, ahora: dt.datetime
) -> tuple[dict[str, Decimal | None], dict[str, Decimal | None], bool]:
    """Margen por publicacion (pct y contribucion MXN) y frescura (48 h)."""
    por_item: dict[str, list[tuple[str, str, Decimal | None]]] = {}
    contribuciones: dict[str, list[Decimal | None]] = {}
    ultimo: dt.datetime | None = None
    for item_id, estado, formula, pct, contribucion, observed_at in conn.execute(_SQL_MARGENES):
        por_item.setdefault(item_id, []).append((estado, formula, pct))
        contribuciones.setdefault(item_id, []).append(contribucion)
        if ultimo is None or observed_at > ultimo:
            ultimo = observed_at
    margenes = {item_id: margen_publicacion(filas) for item_id, filas in por_item.items()}
    # Contribucion monetaria por unidad: MIN sobre los miembros (piso
    # conservador, igual que el porcentaje); el orden del cupo de inclusion usa
    # pesos, no porcentajes.
    mxn = {
        item_id: (
            min((valor for valor in valores if valor is not None), default=None)
            if margenes.get(item_id) is not None
            else None
        )
        for item_id, valores in contribuciones.items()
    }
    disponible = ultimo is not None and ultimo >= ahora - dt.timedelta(hours=HORAS_MARGEN)
    return margenes, mxn, disponible


def stock_vendible(stock: int | None, variantes: list[dict] | None) -> int | None:
    """Juegos que se pueden vender con seguridad: el maximo de las variantes.

    `stock` las suma, pero comparten caja o charola y vender una baja a las demas.
    """
    if stock is None or not variantes:
        return stock
    return max(variante["stock"] for variante in variantes)


def _lee_catalogo(
    conn: psycopg.Connection, ahora: dt.datetime
) -> tuple[dict[str, tuple[str | None, int | None]], bool]:
    catalogo: dict[str, tuple[str | None, int | None]] = {}
    ultimo: dt.datetime | None = None
    for item_id, estado, stock, variantes, observed_at in conn.execute(_SQL_CATALOGO):
        catalogo[item_id] = (estado, stock_vendible(stock, variantes))
        if ultimo is None or observed_at > ultimo:
            ultimo = observed_at
    disponible = ultimo is not None and ultimo >= ahora - dt.timedelta(hours=HORAS_CATALOGO)
    return catalogo, disponible


def _lee_ledger(
    conn: psycopg.Connection, ahora: dt.datetime, fecha_corte: dt.date
) -> tuple[dict[str, int], bool]:
    desde = fecha_corte - dt.timedelta(days=89)
    ordenes = {
        item_id: int(total)
        for item_id, total, _ultimo in conn.execute(_SQL_LEDGER, (desde, fecha_corte))
    }
    ultimo = conn.execute(_SQL_LEDGER_FRESCURA).fetchone()[0]
    disponible = ultimo is not None and ultimo >= ahora - dt.timedelta(hours=HORAS_LEDGER)
    return ordenes, disponible


def _lee_mapa(conn: psycopg.Connection) -> tuple[campanas.Mapa | None, bool]:
    """Mapa vigente de `config_version`; `None` si no existe, ilegible = no disponible."""
    fila = conn.execute(_SQL_SETTINGS).fetchone()
    settings = fila[0] if fila is not None else None
    try:
        return campanas.mapa_desde_settings(settings), True
    except ValueError:
        return None, False


def _lee_historial_pruebas(
    conn: psycopg.Connection, modo: str
) -> tuple[campanas.PruebaHistorial, ...]:
    """Todos los cierres de prueba del modo vigente, SIN el corte de 90 dias.

    MELI CAMPANAS 02 (detalle 1): una prueba solo cuenta en el modo donde
    ocurrio; al volver de `shadow` a `live` no arrastra el historial de shadow.
    """
    return tuple(
        campanas.PruebaHistorial(tipo=fila[0], entidad_id=fila[1], estado=fila[2], dia=fila[3])
        for fila in conn.execute(_SQL_HISTORIAL_PRUEBAS, (modo,))
    )


def _lee_dias_prueba(
    conn: psycopg.Connection, inicios: dict[str, dt.date], fecha_corte: dt.date
) -> dict[str, tuple[politica.MetricaDia, ...]]:
    """Filas diarias desde el inicio de cada prueba, sin el corte de 30/60 dias."""
    salida: dict[str, list[politica.MetricaDia]] = {}
    if not inicios:
        return {}
    desde = min(inicios.values())
    for item_id, fecha, clics, cost, total, directo in conn.execute(
        _SQL_DIAS_PRUEBA, (list(inicios), desde, fecha_corte)
    ):
        inicio = inicios.get(item_id)
        if inicio is None or fecha < inicio or fecha > fecha_corte:
            continue
        salida.setdefault(item_id, []).append(
            politica.MetricaDia(
                fecha=fecha,
                clicks=clics,
                cost=cost,
                total_amount=total,
                direct_amount=directo,
            )
        )
    return {item_id: tuple(dias) for item_id, dias in salida.items()}


def _lee_entrada(
    conn: psycopg.Connection, ahora: dt.datetime, fecha_corte: dt.date, modo: str
) -> politica.Entrada:
    desde = fecha_corte - dt.timedelta(days=DIAS_VENTANA - 1)
    desde_contexto = fecha_corte - dt.timedelta(days=DIAS_CONTEXTO - 1)

    metricas_campana = _metricas(conn, _SQL_METRICAS_CAMPANA, desde_contexto, fecha_corte)
    metricas_anuncio = _metricas(conn, _SQL_METRICAS_ANUNCIO, desde_contexto, fecha_corte)
    mapa, mapa_disponible = _lee_mapa(conn)
    # MELI CAMPANAS 02 (detalle 7): el historial y los dias de prueba van en un
    # savepoint. Si la lectura falla, el ROLLBACK ocurre al salir del `with`
    # (ANTES del `except`) y la misma `conn` sigue usable para el resto del
    # ciclo, que corre con `historial_no_disponible`.
    historial_disponible = True
    try:
        with conn.transaction():
            historial_pruebas = _lee_historial_pruebas(conn, modo)
            inicios_prueba = pruebas.inicios_prueba(historial_pruebas)
            dias_prueba = _lee_dias_prueba(conn, inicios_prueba, fecha_corte)
    except psycopg.Error:
        historial_pruebas = ()
        dias_prueba = {}
        historial_disponible = False

    budgets: dict[str, dict[dt.date, Decimal]] = {}
    for campaign_id, dia, budget in conn.execute(_SQL_BUDGET_HISTORICO, (desde, fecha_corte)):
        if budget is not None:
            budgets.setdefault(campaign_id, {})[dia] = budget

    lista_campanas: list[politica.Campana] = []
    for campaign_id, nombre, status, budget, acos_target in conn.execute(_SQL_ESTADO_CAMPANAS):
        dias = metricas_campana.get(campaign_id, {})
        lista_campanas.append(
            politica.Campana(
                campaign_id=campaign_id,
                nombre=nombre,
                status=status,
                budget=budget,
                acos_target=acos_target,
                dias=_serie(
                    dias, budgets.get(campaign_id, {}), desde, fecha_corte, con_budget=True
                ),
                dias_60=_serie(dias, {}, desde_contexto, fecha_corte, con_budget=False),
            )
        )

    margenes, contribuciones, margen_disponible = _lee_margenes(conn, ahora)
    catalogo, catalogo_disponible = _lee_catalogo(conn, ahora)
    ordenes, ledger_disponible = _lee_ledger(conn, ahora, fecha_corte)

    anuncios: list[politica.Anuncio] = []
    for (
        item_id,
        campaign_id,
        titulo,
        permalink,
        ad_status,
        total_30d_api,
        cost_30d_api,
    ) in conn.execute(_SQL_ESTADO_ANUNCIOS):
        dias = metricas_anuncio.get(item_id, {})
        estado_catalogo, stock = catalogo.get(item_id, (None, None))
        anuncios.append(
            politica.Anuncio(
                item_id=item_id,
                campaign_id=campaign_id,
                titulo=titulo,
                permalink=permalink,
                ad_status=ad_status,
                catalogo_estado=estado_catalogo,
                stock=stock,
                dias=_serie(dias, {}, desde, fecha_corte, con_budget=False),
                dias_60=_serie(dias, {}, desde_contexto, fecha_corte, con_budget=False),
                dias_prueba=dias_prueba.get(item_id, ()),
                cost_30d_api=cost_30d_api,
                total_amount_30d_api=total_30d_api,
            )
        )

    abiertas = tuple(
        politica.PropuestaAbierta(
            id=fila[0],
            tipo=fila[1],
            nivel=fila[2],
            entidad_id=fila[3],
            modo=fila[4],
            abierta_el=fila[5],
            snapshot_antes=fila[6] or {},
            valores_sugeridos=fila[7] or {},
        )
        for fila in conn.execute(_SQL_ABIERTAS, (modo,))
    )
    cierres = tuple(
        politica.CierreReciente(
            tipo=fila[0],
            nivel=fila[1],
            entidad_id=fila[2],
            estado=fila[3],
            cerrada_el=fila[4],
            descartada_hasta=fila[5],
        )
        for fila in conn.execute(
            _SQL_CIERRES_RECIENTES,
            (
                modo,
                dt.datetime.combine(fecha_corte, dt.time.min, tzinfo=dt.UTC)
                - dt.timedelta(days=DIAS_CIERRES_RECIENTES),
                fecha_corte,
            ),
        )
    )
    return politica.Entrada(
        fecha_corte=fecha_corte,
        modo=modo,
        campanas=tuple(lista_campanas),
        anuncios=tuple(anuncios),
        margenes=margenes,
        contribuciones_mxn=contribuciones,
        ordenes_90d=ordenes,
        margen_disponible=margen_disponible,
        catalogo_disponible=catalogo_disponible,
        ledger_disponible=ledger_disponible,
        abiertas=abiertas,
        cierres_recientes=cierres,
        mapa=mapa,
        mapa_disponible=mapa_disponible,
        historial_pruebas=historial_pruebas,
        historial_disponible=historial_disponible,
    )


def _persiste(
    conn: psycopg.Connection,
    ahora: dt.datetime,
    modo: str,
    entrada: politica.Entrada,
    evaluacion: politica.Evaluacion,
) -> int:
    """Cierres, aperturas y la fila append-only de la evaluacion, en esta TX."""
    evaluacion_id = conn.execute(
        _SQL_EVALUACION,
        (
            entrada.fecha_corte,
            ahora,
            modo,
            politica.POLITICA,
            Json(politica.entrada_como_json(entrada)),
            Json(politica.evaluacion_como_json(evaluacion)),
        ),
    ).fetchone()[0]
    for cierre in evaluacion.cierres:
        conn.execute(_SQL_CIERRA, (cierre.estado, ahora, cierre.cierre_motivo, cierre.propuesta_id))
    for propuesta in evaluacion.propuestas:
        conn.execute(
            _SQL_ABRE,
            (
                propuesta.tipo,
                propuesta.nivel,
                propuesta.entidad_id,
                modo,
                propuesta.titulo,
                propuesta.accion_humana,
                propuesta.resumen,
                propuesta.dinero_en_juego,
                Json(dict(propuesta.snapshot_antes)),
                Json(dict(propuesta.valores_sugeridos)),
                Json(dict(propuesta.contexto)),
                evaluacion_id,
                ahora,
            ),
        )
    return evaluacion_id


def _mide(conn: psycopg.Connection, ahora: dt.datetime, fecha_corte: dt.date, modo: str) -> int:
    """Medicion 14d de lo ya aplicado, guardada UNA vez por propuesta."""
    mediciones = 0
    for propuesta_id, nivel, entidad_id, cerrada_el in conn.execute(_SQL_POR_MEDIR, (modo,)):
        desde = cerrada_el - dt.timedelta(days=politica.DIAS_MEDICION)
        hasta = cerrada_el + dt.timedelta(days=politica.DIAS_MEDICION)
        sql = _SQL_DIAS_CAMPANA if nivel == "campaign" else _SQL_DIAS_ANUNCIO
        dias = tuple(
            politica.MetricaDia(fecha=fecha, cost=cost, total_amount=total, clicks=clicks)
            for fecha, cost, total, clicks in conn.execute(sql, (entidad_id, desde, hasta))
        )
        medicion = politica.medir_resultado_14d(dias, cerrada_el, fecha_corte=fecha_corte)
        if medicion is None:
            continue
        conn.execute(_SQL_MIDE, (Json(medicion), ahora, propuesta_id))
        mediciones += 1
    return mediciones


def ejecutar_ciclo_meli_ads(conn: psycopg.Connection, *, ahora: dt.datetime) -> dict:
    """Corre UN ciclo de evaluacion (una TX) y devuelve el resumen de la corrida."""
    if ahora.tzinfo is None or ahora.utcoffset() is None:
        raise ValueError("ahora debe ser tz-aware (UTC)")
    fecha_corte = dia_local("meli", ahora) - dt.timedelta(days=1)
    resumen = {
        "modo": "off",
        "fecha_corte": fecha_corte,
        "evaluacion_id": None,
        "propuestas": 0,
        "cierres": 0,
        "mediciones": 0,
        "abstiene": None,
    }
    with conn.transaction():
        conn.execute(SQL_CANDADO_MODO)
        modo = modo_vigente(conn)
        resumen["modo"] = modo
        if modo == "off":
            return resumen
        if not _ingesta_cubre(conn, fecha_corte):
            resumen["abstiene"] = "ingesta_desactualizada"
            return resumen
        entrada = _lee_entrada(conn, ahora, fecha_corte, modo)
        evaluacion = politica.evaluar_meli_ads(entrada)
        resumen["evaluacion_id"] = _persiste(conn, ahora, modo, entrada, evaluacion)
        resumen["propuestas"] = len(evaluacion.propuestas)
        resumen["cierres"] = len(evaluacion.cierres)
        resumen["mediciones"] = _mide(conn, ahora, fecha_corte, modo)
    return resumen
