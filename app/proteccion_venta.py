"""Lectura y escritura de la proteccion por venta reciente (ORBIT 07 M1).

`lee_cache` hace DOS consultas de lectura por plataforma y barrido: la historia
de pedidos de cada hoja sobre el rango que cubre su ventana de cortes y los
episodios persistidos. La subpolitica pura (`app.optimizer.proteccion`) decide;
este modulo solo lleva los datos. La escritura es append-only y ocurre en TX3
del ciclo o en la transaccion de la cola: una fila por episodio (ancla +
vencimiento fijos).

El rango leido es D-(DIAS_VENTANA + DIAS_MADUREZ_CORTES)..D-1: alcanza para la
ventana reciente de cualquier hoja decidible, que empieza el dia siguiente al
fin de SU ventana de cortes. Un pedido conocido no se borra porque falte
cobertura o porque un dia venga envenenado; solo `pedidos` pasa a desconocido.

La cobertura del rango reciente es de PLATAFORMA, igual que la lectura de
inmaduros existente: un dia con ingesta de cualquier hoja keyword/product_target
cuenta. Entidad sin filas en una plataforma cubierta = cero MEDIDO; metrica
venenosa = None (desconocido, jamas cero).
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import psycopg

from app.lecturas_caso import _completo
from app.optimizer import hygiene, proteccion, windows
from app.optimizer.bid import PLATAFORMAS_MONEDA
from app.optimizer.caso import (
    VERSION_PROTECCION_VENTA_V2,
    VERSIONES_PROTECCION_VENTA,
    EpisodioProteccion,
    InsumosProteccion,
    LecturaReciente,
    ResultadoProteccion,
    VersionProteccion,
)
from app.optimizer.windows import DIAS_MADUREZ_CORTES, DIAS_VENTANA

DIAS_RECIENTES = 9  # D-9..D-1: la ventana minima de la regla de pujas

_SQL_RECIENTES = """
SELECT v.ad_entity_id,
       array_agg(v.metric_date ORDER BY v.metric_date) FILTER (WHERE v.orders > 0),
       array_agg(v.orders ORDER BY v.metric_date) FILTER (WHERE v.orders > 0),
       array_agg(v.metric_date) FILTER (WHERE v.orders IS NULL OR v.orders < 0),
       max(v.observed_at),
       array_agg(DISTINCT v.metric_date)
  FROM v_metric_latest v
  JOIN ad_entity k ON k.id = v.ad_entity_id
 WHERE k.platform = %s::platform
   AND k.kind IN ('keyword', 'product_target')
   AND v.metric_currency = %s
   AND v.metric_date BETWEEN %s AND %s
 GROUP BY v.ad_entity_id
"""

_SQL_EPISODIOS = """
SELECT ad_entity_id, ancla, vence_el
  FROM proteccion_venta_reciente
 WHERE platform = %s::platform AND version = %s
 ORDER BY ad_entity_id, ancla DESC
"""

_SQL_INSERT = """
INSERT INTO proteccion_venta_reciente
    (platform, ad_entity_id, version, ancla, vence_el, abierta_el, observado_el)
VALUES (%s::platform, %s, %s, %s, %s, %s, %s)
ON CONFLICT (platform, ad_entity_id, version, ancla) DO NOTHING
"""


_SQL_PEDIDOS_RECIENTES_TERMINOS = (
    """
SELECT search_term,
       CASE WHEN bool_and(orders IS NOT NULL) THEN sum(orders)::bigint END,
       min(metric_date) FILTER (WHERE orders > 0),
       max(observed_at)
  FROM (
"""
    + windows._SQL_COLAPSO_TERMINOS.format(
        where="WHERE ad_entity_id = %s AND metric_date BETWEEN %s AND %s AND search_term = ANY(%s)"
    )
    + """
  ) colapsado
 GROUP BY search_term
"""
)

_SQL_DIAS_TERMINOS_PLATAFORMA = """
SELECT count(DISTINCT s.metric_date)
  FROM search_term_observation s
  JOIN ad_entity e ON e.id = s.ad_entity_id
 WHERE e.platform = %s::platform
   AND s.metric_date BETWEEN %s AND %s
"""

_SQL_ULTIMO_CLIC = (
    """
SELECT search_term, max(metric_date)
  FROM (
"""
    + windows._SQL_COLAPSO_TERMINOS.format(
        where="WHERE ad_entity_id = %s AND metric_date BETWEEN %s AND %s AND search_term = ANY(%s)"
    )
    + """
  ) colapsado
 WHERE clicks > 0
 GROUP BY search_term
"""
)


@dataclass(frozen=True)
class TransicionProteccion:
    """Fila append-only que el escritor debe insertar al abrir un episodio."""

    platform: str
    ad_entity_id: int
    version: VersionProteccion
    ancla: dt.date
    vence_el: dt.date
    abierta_el: dt.datetime
    observado_el: dt.datetime


@dataclass(frozen=True)
class _HistoriaReciente:
    """Pedidos y dias venenosos de una hoja en el rango leido."""

    con_pedido: tuple[tuple[dt.date, int], ...]
    venenosos: tuple[dt.date, ...]
    observado_al: dt.datetime | None


@dataclass(frozen=True)
class CacheProteccion:
    """Lectura por lote del barrido o del ciclo. Sin consultas por hoja."""

    version: VersionProteccion
    plataforma: str
    evaluado_el: dt.date
    _lee_desde: dt.date
    _dias_plataforma: frozenset[dt.date]
    _historia: dict[int, _HistoriaReciente]
    _episodios: dict[int, EpisodioProteccion]

    def tiene_proteccion(self, hoja_id: int) -> bool:
        """True si la hoja tiene un episodio persistido o un pedido conocido en
        la ventana de pujas D-9..D-1. Es la puerta para no congelar sus pujas
        por una fila `released`.

        Un episodio vencido no se trata como veto: mientras la fila released
        siga esperando, el ciclo evalua la hoja y solo suprime la pausa por
        cero ventas (el ancla y el vencimiento originales no se tocan). La
        espera indeterminada (ancla aun fuera de la ventana madura) tampoco
        bloquea las pujas. El apagado de la regla es el setting de politica,
        no la simple ausencia de la fila released.
        """
        if hoja_id in self._episodios:
            return True
        hasta = self.evaluado_el - dt.timedelta(days=1)
        desde = self.evaluado_el - dt.timedelta(days=DIAS_RECIENTES)
        return self._lectura(hoja_id, desde, hasta).ancla is not None

    def permite_reevaluacion_released(self, hoja_id: int) -> bool:
        """Puerta de reevaluacion de una pausa `released`.

        V2 siempre reevalua con la ventana completa: una fuente desconocida no
        tiene episodio ni ancla y no puede congelar la hoja. V1 conserva
        exactamente la puerta historica de episodio o pedido conocido.
        """
        if self.version == VERSION_PROTECCION_VENTA_V2:
            return True
        return self.tiene_proteccion(hoja_id)

    def insumos(
        self,
        hoja_id: int,
        *,
        ventana_desde: dt.date | None,
        ventana_hasta: dt.date | None,
    ) -> InsumosProteccion:
        """La lectura reciente de la hoja empieza el dia siguiente al fin de SU
        ventana de cortes (nunca antes que D-9) y termina en D-1. Los insumos
        nuevos nacen con `frena_subidas=True`: la hoja no sube el bid mientras
        su pausa espera por una venta reciente (C-H4)."""
        desde = self.evaluado_el - dt.timedelta(days=DIAS_RECIENTES)
        if ventana_hasta is not None:
            desde = min(desde, ventana_hasta + dt.timedelta(days=1))
        hasta = self.evaluado_el - dt.timedelta(days=1)
        return InsumosProteccion(
            version=self.version,
            evaluado_el=self.evaluado_el,
            reciente=self._lectura(hoja_id, desde, hasta),
            ventana_desde=ventana_desde,
            ventana_hasta=ventana_hasta,
            episodio=self._episodios.get(hoja_id),
            frena_subidas=True,
        )

    def _lectura(self, hoja_id: int, desde: dt.date, hasta: dt.date) -> LecturaReciente:
        historia = self._historia.get(hoja_id)
        con_pedido = historia.con_pedido if historia is not None else ()
        venenosos = historia.venenosos if historia is not None else ()
        observado_al = historia.observado_al if historia is not None else None
        if desde < self._lee_desde:
            ancla = next((fecha for fecha, _ in con_pedido if fecha <= hasta), None)
            return LecturaReciente(
                pedidos=None, ancla=ancla, cubierta=False, observado_al=observado_al
            )
        cubierta = _completo(desde, hasta, self._dias_plataforma)
        ancla = next((fecha for fecha, _ in con_pedido if desde <= fecha <= hasta), None)
        veneno = any(desde <= fecha <= hasta for fecha in venenosos)
        if not cubierta or veneno:
            return LecturaReciente(
                pedidos=None, ancla=ancla, cubierta=cubierta, observado_al=observado_al
            )
        pedidos = sum(cantidad for fecha, cantidad in con_pedido if desde <= fecha <= hasta)
        return LecturaReciente(
            pedidos=pedidos, ancla=ancla, cubierta=True, observado_al=observado_al
        )

    def transicion(
        self, hoja_id: int, resultado: ResultadoProteccion, abierta_el: dt.datetime
    ) -> TransicionProteccion | None:
        if not resultado.abre_episodio or resultado.ancla is None or resultado.vence_el is None:
            return None
        historia = self._historia.get(hoja_id)
        observado = historia.observado_al if historia is not None else None
        observado_el = abierta_el if observado is None else min(abierta_el, observado)
        return TransicionProteccion(
            platform=self.plataforma,
            ad_entity_id=hoja_id,
            version=self.version,
            ancla=resultado.ancla,
            vence_el=resultado.vence_el,
            abierta_el=abierta_el,
            observado_el=observado_el,
        )


def lee_cache(
    conn: psycopg.Connection, platform: str, ahora: dt.datetime, *, version: VersionProteccion
) -> CacheProteccion:
    """DOS SELECT por plataforma. `ahora` es el reloj del intento (tz-aware)."""
    if ahora.tzinfo is None:
        raise ValueError("ahora debe ser tz-aware: un naive evaluaria segun la TZ local")
    if version not in VERSIONES_PROTECCION_VENTA:
        raise ValueError(f"version de proteccion desconocida: {version!r}")
    evaluado_el = ahora.astimezone(dt.UTC).date()
    lee_desde = evaluado_el - dt.timedelta(days=DIAS_VENTANA + DIAS_MADUREZ_CORTES)
    hasta = evaluado_el - dt.timedelta(days=1)
    moneda = PLATAFORMAS_MONEDA[platform]
    filas = conn.execute(
        _SQL_RECIENTES,
        (platform, moneda, lee_desde, hasta),
    ).fetchall()
    historia: dict[int, _HistoriaReciente] = {}
    dias: set[dt.date] = set()
    for hoja, fechas, pedidos, venenosos, observado, fechas_plataforma in filas:
        historia[hoja] = _HistoriaReciente(
            con_pedido=tuple(zip(fechas or (), pedidos or (), strict=True)),
            venenosos=tuple(venenosos or ()),
            observado_al=observado,
        )
        dias.update(fechas_plataforma or ())
    episodios: dict[int, EpisodioProteccion] = {}
    for hoja, ancla, vence_el in conn.execute(_SQL_EPISODIOS, (platform, version)).fetchall():
        episodios.setdefault(hoja, EpisodioProteccion(ancla=ancla, vence_el=vence_el))
    return CacheProteccion(
        version=version,
        plataforma=platform,
        evaluado_el=evaluado_el,
        _lee_desde=lee_desde,
        _dias_plataforma=frozenset(dias),
        _historia=historia,
        _episodios=episodios,
    )


def inserta_transiciones(
    conn: psycopg.Connection, transiciones: list[TransicionProteccion]
) -> None:
    """Append-only e idempotente por (platform, entidad, version, ancla)."""
    if not transiciones:
        return
    for t in transiciones:
        if t.version not in VERSIONES_PROTECCION_VENTA:
            raise ValueError(f"version de proteccion desconocida: {t.version!r}")
    conn.cursor().executemany(
        _SQL_INSERT,
        [
            (
                t.platform,
                t.ad_entity_id,
                t.version,
                t.ancla,
                t.vence_el,
                t.abierta_el,
                t.observado_el,
            )
            for t in transiciones
        ],
    )


def vetos_de_bloqueo(
    conn: psycopg.Connection,
    platform: str,
    grupo_id: int,
    negativos: Sequence[str],
    *,
    terminos: windows.TerminosCortes,
    confirmados: Mapping[tuple[int, str], dt.date],
    version: VersionProteccion | None,
    ahora: dt.datetime,
) -> dict[str, str]:
    """Terminos que NO se bloquean, cada uno con su motivo.

    Un bloqueo confirmado sigue puesto salvo que el termino tenga clics
    posteriores dentro de la ventana madura. Con `version` se juzga ademas lo
    vendido entre el fin de la ventana madura y D-1; la cobertura de esos dias
    es de PLATAFORMA (un grupo sin filas en un dia descargado es cero)."""
    vetos: dict[str, str] = {}
    puestos = {
        t: max(terminos.window_start, confirmados[grupo_id, t] + dt.timedelta(days=2))
        for t in negativos
        if (grupo_id, t) in confirmados
    }
    if puestos:
        # Actividad posterior al dia siguiente de la confirmacion (UTC contra la
        # hora del mercado): ese bloqueo ya no actua.
        ultimo = dict(
            conn.execute(
                _SQL_ULTIMO_CLIC,
                (grupo_id, terminos.window_start, terminos.window_end, list(puestos)),
            ).fetchall()
        )
        vetos = {
            t: hygiene.MOTIVO_YA_BLOQUEADO
            for t, desde in puestos.items()
            if t not in ultimo or ultimo[t] < desde
        }
    resto = [t for t in negativos if t not in vetos]
    if version is None or not resto:
        return vetos
    evaluado_el = ahora.astimezone(dt.UTC).date()
    desde = terminos.window_end + dt.timedelta(days=1)
    hasta = evaluado_el - dt.timedelta(days=1)
    dias = conn.execute(_SQL_DIAS_TERMINOS_PLATAFORMA, (platform, desde, hasta)).fetchone()[0]
    cubierta = dias == (hasta - desde).days + 1
    filas = {
        fila[0]: fila[1:]
        for fila in conn.execute(
            _SQL_PEDIDOS_RECIENTES_TERMINOS, (grupo_id, desde, hasta, resto)
        ).fetchall()
    }
    for termino in resto:
        pedidos, ancla, observado_al = filas.get(termino, (0, None, None))
        resultado = proteccion.evalua(
            InsumosProteccion(
                version=version,
                evaluado_el=evaluado_el,
                reciente=LecturaReciente(
                    pedidos=pedidos if cubierta else None,
                    ancla=ancla,
                    cubierta=cubierta,
                    observado_al=observado_al,
                ),
                ventana_desde=terminos.window_start,
                ventana_hasta=terminos.window_end,
                episodio=None,
            )
        )
        if resultado.accion != "aplicar":
            vetos[termino] = (
                hygiene.MOTIVO_TERMINO_VENDIO
                if ancla is not None
                else hygiene.MOTIVO_TERMINO_SIN_MEDIR
            )
    return vetos
