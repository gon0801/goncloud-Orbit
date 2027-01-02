"""Donde poner el dinero (BIDS 02, P.1): contrato puro, sin plantillas.

Suma HOJAS activas por tipo de campana (`v_hoja_activa` trae el tipo:
primero AUTO de la campana, despues match type o product target). Nunca
filas de campana: sumar campanas y hojas duplicaria el gasto. Nunca MX
con US: una tabla por mercado.

Veneno por metrica (precedente `_SQL_CAMPANAS_30D`): si alguna fila del
grupo trae la metrica NULL, la suma del grupo es NULL (no se publica un
parcial como completo); el total es NULL si algun grupo lo es. Venta 0
da ACoS NULL ("sin ventas", nunca division). Tipo NULL o fuera de los
cinco entra al total, no a los renglones, y se cuenta aparte.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Literal, get_args

from app import presupuesto_io, temporada_io
from app.dashboard_resumen import CANALES as CANALES_RESUMEN
from app.dashboard_resumen_calc import arma_dias, cobertura
from app.dashboard_resumen_calc import maduracion as maduracion_canal
from app.db import settings_vigentes
from app.lecturas_historia import ultimos_dias_ingesta_campanas
from app.optimizer import temporada
from app.optimizer.bid import PLATAFORMAS_MONEDA
from app.optimizer.goals import gasto_para_concluir_desde_settings
from app.optimizer.settings_lectura import TECHOS_HUMANOS_POR_MONEDA
from app.presupuesto_ui import PropuestaGrupoPresupuesto
from app.ubicacion_io import SugerenciaUbicacion, ultimas_evaluaciones_por_campana

Plataforma = Literal["amazon_mx", "amazon_us"]
Moneda = Literal["MXN", "USD"]
TipoCampana = Literal["exact", "phrase", "broad", "automatica", "product_targeting"]
Ubicacion = Literal[
    "arriba_de_busqueda", "resto_de_busqueda", "paginas_de_producto", "fuera_de_amazon"
]
EstrategiaPuja = Literal["solo_hacia_abajo", "arriba_y_abajo", "fija", "otra"]

TIPOS: tuple[str, ...] = get_args(TipoCampana)
UBICACIONES: tuple[str, ...] = get_args(Ubicacion)
DIAS_UBICACION = 30
DIAS_TOPE = 7

_ESTRATEGIA = {
    "LEGACY_FOR_SALES": "solo_hacia_abajo",
    "AUTO_FOR_SALES": "arriba_y_abajo",
    "MANUAL": "fija",
}
_AJUSTE_A_UBICACION = (
    ("arriba_de_busqueda", 0),
    ("resto_de_busqueda", 1),
    ("paginas_de_producto", 2),
)

_SQL_GRUPOS = """
WITH h AS (
    SELECT hoja_id, tipo_campana FROM v_hoja_activa WHERE platform = %s)
SELECT h.tipo_campana AS tipo,
       CASE WHEN bool_and(v.cost IS NOT NULL) THEN sum(v.cost) END AS gasto,
       CASE WHEN bool_and(v.orders IS NOT NULL) THEN sum(v.orders)::bigint END AS pedidos,
       CASE WHEN bool_and(v.ad_revenue IS NOT NULL) THEN sum(v.ad_revenue) END AS venta,
       count(DISTINCT h.hoja_id) AS hojas
  FROM h
  JOIN LATERAL (
        SELECT DISTINCT ON (o.metric_date) o.cost, o.orders, o.ad_revenue
          FROM ads_metric_observation o
         WHERE o.ad_entity_id = h.hoja_id
           AND o.metric_date BETWEEN %s AND %s
         ORDER BY o.metric_date, o.observed_at DESC) v ON true
 GROUP BY h.tipo_campana
"""
# El LATERAL equivale a v_metric_latest por hoja (DISTINCT ON fecha con la
# observacion mas reciente) pero recorre la tabla por indice, una vez por
# hoja, en vez de una vez entera por hoja: medido 2026-10-11 sobre la copia
# (173,850 filas), MX pasa de 19.87 s a 0.04 s con numeros identicos
# (ronda 3, B3; evidencia en docs/evidencia/bids-02/ejecucion/P.1/).

# Serie diaria de las mismas hojas activas y con el mismo veneno por metrica
# que `_SQL_GRUPOS`: alimenta `cobertura` y `maduracion` del Resumen (C.3a).
_SQL_DIAS = """
WITH h AS (
    SELECT hoja_id FROM v_hoja_activa WHERE platform = %s)
SELECT v.metric_date,
       CASE WHEN bool_and(v.cost IS NOT NULL) THEN sum(v.cost) END,
       CASE WHEN bool_and(v.ad_revenue IS NOT NULL) THEN sum(v.ad_revenue) END,
       CASE WHEN bool_and(v.clicks IS NOT NULL) THEN sum(v.clicks)::bigint END,
       CASE WHEN bool_and(v.orders IS NOT NULL) THEN sum(v.orders)::bigint END,
       max(v.observed_at)
  FROM h
  JOIN LATERAL (
        SELECT DISTINCT ON (o.metric_date) o.metric_date, o.cost, o.ad_revenue, o.clicks,
               o.orders, o.observed_at
          FROM ads_metric_observation o
         WHERE o.ad_entity_id = h.hoja_id
           AND o.metric_date BETWEEN %s AND %s
         ORDER BY o.metric_date, o.observed_at DESC) v ON true
 GROUP BY v.metric_date
 ORDER BY v.metric_date
"""

_SQL_UBICACIONES = """
SELECT u.placement, sum(u.cost), sum(u.clicks)::bigint, sum(u.orders)::bigint, sum(u.ad_revenue)
  FROM (SELECT DISTINCT ON (o.ad_entity_id, o.placement, o.metric_date)
               o.placement, o.cost, o.clicks, o.orders, o.ad_revenue
          FROM ads_placement_observation o
          JOIN ad_entity_state s ON s.ad_entity_id = o.ad_entity_id AND s.status = 'ENABLED'
         WHERE o.platform = %s AND o.metric_date BETWEEN %s AND %s
         ORDER BY o.ad_entity_id, o.placement, o.metric_date, o.observed_at DESC) u
 GROUP BY u.placement
"""

_SQL_CAMPANAS = """
SELECT c.id, c.name, v.id, v.presupuesto_diario, v.estrategia_puja,
       v.ajuste_top_pct, v.ajuste_resto_pct, v.ajuste_producto_pct
  FROM ad_entity c
  JOIN ad_entity_state s ON s.ad_entity_id = c.id AND s.status = 'ENABLED'
  LEFT JOIN v_campana_config_vigente v ON v.ad_entity_id = c.id
 WHERE c.platform = %s AND c.kind = 'campaign'
 ORDER BY c.id
"""

_SQL_GASTO_DIARIO = """
SELECT v.ad_entity_id, v.metric_date, v.cost
  FROM v_metric_latest v
  JOIN ad_entity c ON c.id = v.ad_entity_id
  JOIN ad_entity_state s ON s.ad_entity_id = c.id AND s.status = 'ENABLED'
 WHERE c.platform = %s AND c.kind = 'campaign'
   AND v.metric_date BETWEEN %s AND %s
"""

_SQL_FUERA_CAMPANA = """
SELECT u.ad_entity_id, sum(u.cost)
  FROM (SELECT DISTINCT ON (o.ad_entity_id, o.metric_date) o.ad_entity_id, o.cost
          FROM ads_placement_observation o
          JOIN ad_entity_state s ON s.ad_entity_id = o.ad_entity_id AND s.status = 'ENABLED'
         WHERE o.platform = %s AND o.placement = 'fuera_de_amazon'
           AND o.metric_date BETWEEN %s AND %s
         ORDER BY o.ad_entity_id, o.metric_date, o.observed_at DESC) u
 GROUP BY u.ad_entity_id
"""

_SQL_CONFIGS_HIST = """
SELECT o.ad_entity_id, (o.observed_at AT TIME ZONE 'UTC')::date, o.presupuesto_diario
  FROM ads_campana_config_observation o
  JOIN ad_entity c ON c.id = o.ad_entity_id
  JOIN ad_entity_state s ON s.ad_entity_id = c.id AND s.status = 'ENABLED'
 WHERE c.platform = %s AND c.kind = 'campaign'
   AND (o.observed_at AT TIME ZONE 'UTC')::date <= %s
 ORDER BY o.ad_entity_id, 2, o.observed_at
"""
_SQL_REGRESABLES = """
SELECT a.id, a.campana_id, a.clase, (a.confirmado_el AT TIME ZONE 'UTC')::date,
       a.antes_config_id,
       EXISTS (SELECT 1 FROM campana_ajuste r
                WHERE r.regresa_a = a.id AND r.confirmado_el IS NULL)
  FROM campana_ajuste a
  JOIN ads_campana_config_observation o ON o.id = a.antes_config_id
 WHERE a.platform = %s
   AND a.confirmado_el IS NOT NULL
   AND a.clase <> 'fuera_de_amazon'
   AND NOT EXISTS (SELECT 1 FROM campana_ajuste r
                    WHERE r.regresa_a = a.id AND r.confirmado_el IS NOT NULL)
   AND ((a.clase = 'presupuesto' AND o.presupuesto_diario IS NOT NULL)
        OR (a.clase = 'ajuste_ubicacion' AND o.estrategia_puja IS NOT NULL
            AND (o.ajuste_top_pct IS NOT NULL OR o.ajuste_resto_pct IS NOT NULL
                 OR o.ajuste_producto_pct IS NOT NULL)))
 ORDER BY a.id
"""
_SQL_ULTIMO_AJUSTE_PRECIO = """
SELECT a.campana_id, max((a.confirmado_el AT TIME ZONE 'UTC')::date)
  FROM campana_ajuste a
 WHERE a.platform = %s
   AND a.confirmado_el IS NOT NULL
   AND a.clase = 'ajuste_ubicacion'
 GROUP BY a.campana_id
"""


def _etiqueta(codigo: str, dominio) -> str:
    """El registro (app.etiquetas) importa este modulo para comprobar sus
    vocabularios: el import va aqui para no cerrar el ciclo."""
    from app.etiquetas import etiqueta

    return etiqueta(codigo, dominio)


def _aviso_ajuste_de(confirmado: dt.date | None, hasta: dt.date) -> str | None:
    if confirmado is None:
        return None
    from app.avisos_campana import avisos_ajuste_propio

    return avisos_ajuste_propio("ajuste_ubicacion", confirmado, hasta)


@dataclass(frozen=True)
class FilaTipo:
    """Un renglon: `tipo` es un valor de `TipoCampana`, `""` = total. `hojas`
    cuenta hojas con metricas en la ventana (las del JOIN, no todas las
    activas): son las que suman al total."""

    tipo: str
    gasto: Decimal | None
    pedidos: int | None
    venta: Decimal | None
    acos_pct: Decimal | None
    parte_del_gasto_pct: Decimal | None
    hojas: int

    @property
    def sin_ventas(self) -> bool:
        """Venta conocida igual a 0 (Decimal exacto, regla 4: la plantilla
        jamas compara dinero con float)."""
        return self.venta is not None and self.venta == 0

    def como_dict(self) -> dict:
        return {
            "tipo": self.tipo,
            "gasto": None if self.gasto is None else str(self.gasto),
            "pedidos": self.pedidos,
            "venta": None if self.venta is None else str(self.venta),
            "acos_pct": None if self.acos_pct is None else str(self.acos_pct),
            "parte_del_gasto_pct": (
                None if self.parte_del_gasto_pct is None else str(self.parte_del_gasto_pct)
            ),
            "hojas": self.hojas,
            "sin_ventas": self.sin_ventas,
        }


@dataclass(frozen=True)
class FilaUbicacion:
    """Una ubicacion del anuncio en 30 dias. `gasta_sin_vender` = gasto >=
    gasto para concluir y pedidos == 0 (con gasto None, no)."""

    ubicacion: Ubicacion
    gasto: Decimal | None
    clics: int | None
    pedidos: int | None
    venta: Decimal | None
    cpc: Decimal | None
    conversion_pct: Decimal | None
    acos_pct: Decimal | None
    parte_del_gasto_pct: Decimal | None
    gasta_sin_vender: bool

    def como_dict(self) -> dict:
        return {
            "ubicacion": self.ubicacion,
            "gasto": None if self.gasto is None else str(self.gasto),
            "clics": self.clics,
            "pedidos": self.pedidos,
            "venta": None if self.venta is None else str(self.venta),
            "cpc": None if self.cpc is None else str(self.cpc),
            "conversion_pct": None if self.conversion_pct is None else str(self.conversion_pct),
            "acos_pct": None if self.acos_pct is None else str(self.acos_pct),
            "parte_del_gasto_pct": (
                None if self.parte_del_gasto_pct is None else str(self.parte_del_gasto_pct)
            ),
            "gasta_sin_vender": self.gasta_sin_vender,
        }


@dataclass(frozen=True)
class AjusteRegresable:
    """Ajuste CONFIRMADO sin regreso y con regreso sellado (V.3): la
    pantalla le pinta su boton Regresar con `frase` (P.2b)."""

    ajuste_id: int
    clase: str
    texto: str
    confirmado_el: dt.date

    @property
    def frase(self) -> str:
        return f"Regresar {self.texto} del {self.confirmado_el.isoformat()}"


@dataclass(frozen=True)
class FilaCampana:
    """Configuracion vigente de una campana activa y como usa su
    presupuesto. `avisos` lo llena V.4; aqui siempre vacio."""

    campana_id: int
    nombre: str | None
    presupuesto_diario: Decimal | None
    gasto_medio_diario: Decimal | None
    uso_presupuesto_pct: Decimal | None
    estrategia: EstrategiaPuja | None
    ajustes_ubicacion: tuple[tuple[str, int], ...]
    gasto_fuera_de_amazon: Decimal | None
    dias_al_tope_7d: int | None
    avisos: tuple[str, ...] = ()
    ajustes_regresables: tuple[AjusteRegresable, ...] = ()
    aviso_ajuste: str | None = None
    propuesta_temporada: temporada.PropuestaPresupuesto | None = None
    sugerencia_ubicacion: SugerenciaUbicacion | None = None

    def como_dict(self) -> dict:
        return {
            "campana_id": self.campana_id,
            "nombre": self.nombre,
            "presupuesto_diario": None
            if self.presupuesto_diario is None
            else str(self.presupuesto_diario),
            "gasto_medio_diario": None
            if self.gasto_medio_diario is None
            else str(self.gasto_medio_diario),
            "uso_presupuesto_pct": None
            if self.uso_presupuesto_pct is None
            else str(self.uso_presupuesto_pct),
            "estrategia": self.estrategia,
            "ajustes_ubicacion": [list(par) for par in self.ajustes_ubicacion],
            "gasto_fuera_de_amazon": None
            if self.gasto_fuera_de_amazon is None
            else str(self.gasto_fuera_de_amazon),
            "dias_al_tope_7d": self.dias_al_tope_7d,
            "avisos": list(self.avisos),
            "ajustes_regresables": [
                {"ajuste_id": r.ajuste_id, "frase": r.frase} for r in self.ajustes_regresables
            ],
            "aviso_ajuste": self.aviso_ajuste,
            "propuesta_temporada": None
            if self.propuesta_temporada is None
            else self.propuesta_temporada.como_dict(),
            "sugerencia_ubicacion": None
            if self.sugerencia_ubicacion is None
            else _sugerencia_dict(self.sugerencia_ubicacion),
        }


def _sugerencia_dict(sugerencia: SugerenciaUbicacion) -> dict:
    """Linea de la sugerencia congelada del motor, junto al boton de ajuste."""
    from app.optimizer.ubicacion import MOTIVOS_UBICACION_ES

    modo = "Práctica" if sugerencia.modo == "shadow" else "Automático"
    verbo = "subir" if sugerencia.a_pct > sugerencia.de_pct else "bajar"
    ubicacion = _etiqueta(sugerencia.ubicacion, "ubicacion").lower()
    motivo = MOTIVOS_UBICACION_ES.get(sugerencia.motivo, sugerencia.motivo)
    return {
        "evaluacion_id": sugerencia.evaluacion_id,
        "modo": sugerencia.modo,
        "ubicacion": sugerencia.ubicacion,
        "de_pct": sugerencia.de_pct,
        "a_pct": sugerencia.a_pct,
        "frase": (
            f"{modo}: {verbo} {ubicacion} de +{sugerencia.de_pct} % a"
            f" +{sugerencia.a_pct} % ({motivo})."
        ),
    }


@dataclass(frozen=True)
class FilaLotePresupuesto:
    """Resumen visible de un lote AUTO-05 en Donde poner el dinero."""

    lote_id: int
    grupo_id: int
    tipo: str
    modo_origen: str
    total_antes: str
    total_despues: str
    estado: str
    reversa_autorizada: bool = False
    tipo_texto: str = ""
    estado_texto: str = ""

    def como_dict(self) -> dict:
        return {
            "lote_id": self.lote_id,
            "grupo_id": self.grupo_id,
            "tipo": self.tipo,
            "modo_origen": self.modo_origen,
            "total_antes": self.total_antes,
            "total_despues": self.total_despues,
            "estado": self.estado,
            "reversa_autorizada": self.reversa_autorizada,
            "tipo_texto": self.tipo_texto,
            "estado_texto": self.estado_texto,
        }


@dataclass(frozen=True)
class PantallaDinero:
    """Una tabla por mercado, solo lo que hoy esta encendido."""

    plataforma: Plataforma
    moneda: Moneda
    desde: dt.date
    hasta: dt.date
    filas: tuple[FilaTipo, ...]
    total: FilaTipo
    hojas_sin_clasificar: int
    target_acos_pct: Decimal | None
    target_ajuste_fecha: dt.datetime | None = None
    target_config_despues: bool = False
    target_sin_medir: bool = False
    target_desconocida: bool = False
    target_pendiente: Decimal | None = None
    target_aviso: str | None = None
    por_ubicacion: tuple[FilaUbicacion, ...] = ()
    por_campana: tuple[FilaCampana, ...] = ()
    lotes_presupuesto: tuple[FilaLotePresupuesto, ...] = ()
    propuestas_presupuesto: tuple[PropuestaGrupoPresupuesto, ...] = ()
    coverage: dict = field(default_factory=dict)
    maduracion: dict = field(default_factory=dict)

    def como_dict(self) -> dict:
        from app.campana_ajustes import CLASES_SELLADAS, ORDEN_CLASES

        return {
            "plataforma": self.plataforma,
            "moneda": self.moneda,
            "desde": self.desde.isoformat(),
            "hasta": self.hasta.isoformat(),
            "clases_ajuste": [c for c in ORDEN_CLASES if c in CLASES_SELLADAS],
            "filas": [fila.como_dict() for fila in self.filas],
            "total": self.total.como_dict(),
            "hojas_sin_clasificar": self.hojas_sin_clasificar,
            "target_acos_pct": None if self.target_acos_pct is None else str(self.target_acos_pct),
            "target_ajuste_fecha": (
                self.target_ajuste_fecha.isoformat()
                if self.target_ajuste_fecha is not None
                else None
            ),
            "target_config_despues": self.target_config_despues,
            "target_sin_medir": self.target_sin_medir,
            "target_desconocida": self.target_desconocida,
            "target_pendiente": (
                None if self.target_pendiente is None else str(self.target_pendiente)
            ),
            "target_aviso": self.target_aviso,
            "por_ubicacion": [fila.como_dict() for fila in self.por_ubicacion],
            "por_campana": [fila.como_dict() for fila in self.por_campana],
            "lotes_presupuesto": [lote.como_dict() for lote in self.lotes_presupuesto],
            "propuestas_presupuesto": [g.como_dict() for g in self.propuestas_presupuesto],
            "coverage": dict(self.coverage),
            "maduracion": dict(self.maduracion),
        }


def _pct(numerador: Decimal | int | None, denominador: Decimal | int | None) -> Decimal | None:
    """Porcentaje 0-100 sin redondear: lo redondea solo el formato comun
    (`formato.pct`, dos decimales). Denominador None o 0 da None, nunca division."""
    if numerador is None or denominador is None or denominador == 0:
        return None
    num = Decimal(numerador) if isinstance(numerador, int) else numerador
    den = Decimal(denominador) if isinstance(denominador, int) else denominador
    return num / den * 100


def _dinero2(valor: Decimal | None) -> Decimal | None:
    """Dinero a 2 decimales (HALF_EVEN, precedente `_dos_dec`)."""
    if valor is None:
        return None
    return valor.quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)


def _settings_de(conn, settings: Mapping | None) -> Mapping:
    crudo = settings if settings is not None else settings_vigentes(conn)
    return crudo if isinstance(crudo, Mapping) else {}


def umbral_concluir(conn, plataforma: Plataforma, *, settings: Mapping | None = None) -> Decimal:
    """Gasto para concluir del mercado (settings vigentes, default del
    dueno sin config). Un SELECT de una fila; unica fuente del umbral
    (la usan el lector de ubicaciones, el reparto de avisos y el
    comando via `notifica`)."""
    return gasto_para_concluir_desde_settings(_settings_de(conn, settings), plataforma)


def campana_topada_vigente(conn, *, settings: Mapping | None = None):
    """Criterio de campana topada vigente (TEMPORADA 01 A, una sola
    definicion: temporada.campana_topada_desde_settings). La usan el conteo
    de dias al tope de esta pantalla y el reparto de avisos."""
    return temporada.campana_topada_desde_settings(_settings_de(conn, settings))


def lee_ubicaciones(
    conn,
    *,
    plataforma: Plataforma,
    desde: dt.date,
    hasta: dt.date,
    settings: Mapping | None = None,
) -> tuple[FilaUbicacion, ...]:
    """30 dias de placements por ubicacion, solo campanas ENABLED del
    mercado, con colapso DISTINCT ON (espejo de la consulta de control
    P.2a, mas la venta para el ACoS). Sin veneno: la control suma plano
    y el lector da lo mismo que ella. Siempre los 4 renglones."""
    grupos = {
        fila[0]: fila[1:]
        for fila in conn.execute(_SQL_UBICACIONES, (plataforma, desde, hasta)).fetchall()
    }
    umbral = umbral_concluir(conn, plataforma, settings=settings)
    total = sum(vals[0] for vals in grupos.values() if vals[0] is not None)

    def _fila(ubicacion: str) -> FilaUbicacion:
        vals = grupos.get(ubicacion)
        gasto, clics, pedidos, venta = vals if vals is not None else (None, None, None, None)
        cpc = _dinero2(gasto / clics) if gasto is not None and clics else None
        return FilaUbicacion(
            ubicacion=ubicacion,
            gasto=gasto,
            clics=clics,
            pedidos=pedidos,
            venta=venta,
            cpc=cpc,
            conversion_pct=_pct(pedidos, clics),
            acos_pct=_pct(gasto, venta),
            parte_del_gasto_pct=_pct(gasto, total if grupos else None),
            gasta_sin_vender=gasto is not None and pedidos == 0 and gasto >= umbral,
        )

    return tuple(_fila(ubicacion) for ubicacion in UBICACIONES)


def lee_campanas(
    conn,
    *,
    plataforma: Plataforma,
    desde: dt.date,
    hasta: dt.date,
    settings: Mapping | None = None,
    _out_vigentes: dict[int, tuple[str | None, int | None, Decimal | None]] | None = None,
) -> tuple[FilaCampana, ...]:
    """Campanas ENABLED del mercado con config vigente y gasto. El gasto
    medio es sobre dias con dato desde el primer dia con dato (dias sin
    dato no cuentan; sin ninguna metrica, None). Un dia cuenta al tope
    si su gasto conocido es el pct de ads_campana_topada (90 % por
    defecto) o mas del presupuesto vigente ese dia; dia sin gasto o sin
    presupuesto no cuenta (la regla de "anterior a la primera
    observacion" se cumple por construccion: sin gasto no hay tope)."""
    campanas = conn.execute(_SQL_CAMPANAS, (plataforma,)).fetchall()
    if _out_vigentes is not None:
        for cid_v, nom_v, cfg_v, pres_v, *_ in campanas:
            _out_vigentes[int(cid_v)] = (nom_v, None if cfg_v is None else int(cfg_v), pres_v)
    crudo = _settings_de(conn, settings)
    topada = temporada.campana_topada_desde_settings(crudo)
    ultimos_7 = list(ultimos_dias_ingesta_campanas(conn, plataforma, hasta, limite=DIAS_TOPE))
    gasto_desde = min(desde, ultimos_7[0]) if ultimos_7 else desde
    gasto: dict[tuple[int, dt.date], Decimal | None] = {}
    gasto_por_campana: dict[int, dict[dt.date, Decimal | None]] = {}
    for cid_g, dia_g, costo_g in conn.execute(
        _SQL_GASTO_DIARIO, (plataforma, gasto_desde, hasta)
    ).fetchall():
        gasto[(cid_g, dia_g)] = costo_g
        gasto_por_campana.setdefault(cid_g, {})[dia_g] = costo_g
    fuera = {
        fila[0]: fila[1]
        for fila in conn.execute(_SQL_FUERA_CAMPANA, (plataforma, desde, hasta)).fetchall()
    }
    hoy = hasta + dt.timedelta(days=1)
    configs: dict[int, list] = {}
    for cid, vigente_desde, presupuesto in conn.execute(
        _SQL_CONFIGS_HIST, (plataforma, hoy)
    ).fetchall():
        configs.setdefault(cid, []).append((vigente_desde, presupuesto))
    from app.ads.campana_config import configs_por_ids, configs_vigentes_por_campana
    from app.campana_ajustes import coincide_clase

    filas_regresables = conn.execute(_SQL_REGRESABLES, (plataforma,)).fetchall()
    vigentes = configs_vigentes_por_campana(conn, {fila[1] for fila in filas_regresables})
    antes_por_id = configs_por_ids(conn, {fila[4] for fila in filas_regresables if not fila[5]})
    regresables: dict[int, list] = {}
    for aid, cid, clase, confirmado, antes_id, regreso_pendiente in filas_regresables:
        # R07-H: si el vigente ya volvio al valor de antes, la ruta de
        # regreso contesta 409; la pantalla no ofrece el boton. Con un
        # regreso pendiente cuyo efecto ya se observo, la ruta lo sella
        # y contesta 200: ahi el boton si se ofrece.
        vigente = vigentes.get(cid)
        if vigente is not None and not regreso_pendiente:
            antes = antes_por_id.get(antes_id)
            if vigente == antes or coincide_clase(clase, vigente, antes):
                continue
        regresables.setdefault(cid, []).append(
            AjusteRegresable(
                ajuste_id=aid,
                clase=clase,
                texto=_etiqueta(clase, "clase_ajuste"),
                confirmado_el=confirmado,
            )
        )
    ultimo_precio = {
        cid: confirmado
        for cid, confirmado in conn.execute(_SQL_ULTIMO_AJUSTE_PRECIO, (plataforma,)).fetchall()
    }
    sugerencias = ultimas_evaluaciones_por_campana(conn, plataforma, settings=crudo)
    # TEMPORADA 01 G: propuesta de presupuesto por campana (solo lectura).
    config_t = temporada.desde_settings(crudo)
    episodio = None
    estacion = None
    if config_t is not None:
        episodios = temporada_io.episodios(conn, plataforma)
        abierto = next((e for e in episodios if e.cerrado_el is None), None)
        episodio = abierto if abierto is not None else (episodios[0] if episodios else None)
        estacion = temporada.resuelve(config_t, hoy)
    inicio_alto = None
    if estacion is not None and estacion.previa_alta:
        inicio_alto = estacion.inicio_bloque
    elif estacion is not None and estacion.fase == "alta" and config_t is not None:
        # La preparacion del MISMO bloque: si el aumento se aprobo alli, la
        # entrada a la alta no lo olvida y no propone una segunda subida.
        inicio_alto = estacion.inicio_bloque - dt.timedelta(days=config_t.dias_preparacion)
    techo = TECHOS_HUMANOS_POR_MONEDA[PLATAFORMAS_MONEDA[plataforma]].presupuesto_diario
    dias = (hasta - desde).days + 1

    filas = []
    for cid, nombre, cfg_id, presupuesto, estrategia_txt, top, resto, prod in campanas:
        gastos = [gasto.get((cid, desde + dt.timedelta(days=i))) for i in range(dias)]
        conocidos = [g for g in gastos if g is not None]
        medio = _dinero2(sum(conocidos) / len(conocidos)) if conocidos else None
        al_tope = (
            None
            if cfg_id is None
            else temporada.cuenta_dias_topados(
                ultimos_7, gasto_por_campana.get(cid, {}), configs.get(cid, ()), topada
            )
        )
        ajustes = tuple(
            (ubicacion, (top, resto, prod)[indice])
            for ubicacion, indice in _AJUSTE_A_UBICACION
            if (top, resto, prod)[indice] is not None
        )
        filas.append(
            FilaCampana(
                campana_id=cid,
                nombre=nombre,
                presupuesto_diario=presupuesto,
                gasto_medio_diario=medio,
                uso_presupuesto_pct=_pct(medio, presupuesto),
                estrategia=None
                if cfg_id is None or estrategia_txt is None
                else _ESTRATEGIA.get(estrategia_txt, "otra"),
                ajustes_ubicacion=ajustes,
                gasto_fuera_de_amazon=fuera.get(cid),
                dias_al_tope_7d=al_tope,
                ajustes_regresables=tuple(regresables.get(cid, ())),
                aviso_ajuste=_aviso_ajuste_de(ultimo_precio.get(cid), hasta),
                propuesta_temporada=temporada.propuesta_presupuesto(
                    estacion=estacion,
                    config=config_t,
                    episodio=episodio,
                    historial=tuple(configs.get(cid, ())),
                    hoy=hoy,
                    inicio_bloque_alto=inicio_alto,
                    dias_topados_7d=al_tope,
                    topada=topada,
                    techo_humano=techo,
                    moneda=PLATAFORMAS_MONEDA[plataforma],
                ),
                sugerencia_ubicacion=sugerencias.get(cid),
            )
        )
    return tuple(filas)


def lee_dinero(
    conn, *, plataforma: Plataforma, dias: int = 90, hasta: dt.date | None = None
) -> PantallaDinero:
    """Tabla por tipo de campana del mercado. SOLO SELECT. `hasta` omiso =
    ayer UTC; la ventana de tipos es de `dias` dias, de `hasta - (dias - 1)` a
    `hasta` (BETWEEN inclusivo) y las de ubicacion/campana cubren los ultimos
    30 dias con el mismo corte inclusivo hasta `hasta`. La meta sale del
    lector unico `meta_plataforma` (el ultimo ciclo con bloque `target` mas la
    cascada del motor), con la fecha del ajuste y si la config vigente es
    posterior."""
    from app.meta_plataforma import meta_plataforma

    fin = hasta if hasta is not None else dt.datetime.now(dt.UTC).date() - dt.timedelta(days=1)
    inicio = fin - dt.timedelta(days=dias - 1)
    grupos = {
        fila[0]: fila[1:]
        for fila in conn.execute(_SQL_GRUPOS, (plataforma, inicio, fin)).fetchall()
    }
    canal = CANALES_RESUMEN[plataforma]
    por_fecha = {
        fila[0]: (fila[1], fila[2], fila[3], fila[4], fila[5])
        for fila in conn.execute(_SQL_DIAS, (plataforma, inicio, fin)).fetchall()
    }
    cobertura_dinero = cobertura(arma_dias(por_fecha, inicio, fin), dias, canal)
    maduracion_dinero = maduracion_canal(canal, fin + dt.timedelta(days=1))
    conocidos = {tipo: grupos.get(tipo) for tipo in TIPOS}
    resto = [(tipo, vals) for tipo, vals in grupos.items() if tipo not in TIPOS]
    presentes = [vals for vals in conocidos.values() if vals is not None] + [
        vals for _, vals in resto
    ]

    def _suma(indice: int):
        """Suma de la metrica sobre todos los grupos, con veneno: un grupo
        con NULL anula el total; sin grupos, NULL (no 0)."""
        if not presentes or any(vals[indice] is None for vals in presentes):
            return None
        return sum(vals[indice] for vals in presentes)

    gasto_total = _suma(0)
    pedidos_total = _suma(1)
    venta_total = _suma(2)

    def _fila(tipo: str, vals: tuple | None) -> FilaTipo:
        gasto, pedidos, venta, hojas = vals if vals is not None else (None, None, None, 0)
        return FilaTipo(
            tipo=tipo,
            gasto=gasto,
            pedidos=pedidos,
            venta=venta,
            acos_pct=_pct(gasto, venta),
            parte_del_gasto_pct=_pct(gasto, gasto_total),
            hojas=hojas,
        )

    filas = tuple(_fila(tipo, conocidos[tipo]) for tipo in TIPOS)
    hojas_total = sum(vals[3] for vals in conocidos.values() if vals is not None) + sum(
        vals[3] for _, vals in resto
    )
    total = FilaTipo(
        tipo="",
        gasto=gasto_total,
        pedidos=pedidos_total,
        venta=venta_total,
        acos_pct=_pct(gasto_total, venta_total),
        parte_del_gasto_pct=Decimal("100.0") if gasto_total else None,
        hojas=hojas_total,
    )
    desde_30 = fin - dt.timedelta(days=DIAS_UBICACION - 1)
    settings = _settings_de(conn, None)
    por_ubicacion = lee_ubicaciones(
        conn, plataforma=plataforma, desde=desde_30, hasta=fin, settings=settings
    )
    campanas_vig: dict[int, tuple[str | None, int | None, Decimal | None]] = {}
    por_campana = lee_campanas(
        conn,
        plataforma=plataforma,
        desde=desde_30,
        hasta=fin,
        settings=settings,
        _out_vigentes=campanas_vig,
    )
    por_campana = _con_avisos(conn, plataforma, por_ubicacion, por_campana, settings=settings)
    propuestas_presupuesto = presupuesto_io.lee_propuestas_presupuesto(
        conn, plataforma=plataforma, settings=settings, campanas_vigentes=campanas_vig
    )
    meta = meta_plataforma(conn, plataforma, settings=settings)
    lotes_presupuesto = lee_lotes_presupuesto(conn, plataforma=plataforma)
    return PantallaDinero(
        plataforma=plataforma,
        moneda=PLATAFORMAS_MONEDA[plataforma],
        desde=inicio,
        hasta=fin,
        filas=filas,
        total=total,
        hojas_sin_clasificar=sum(vals[3] for _, vals in resto),
        target_acos_pct=meta.valor,
        target_ajuste_fecha=meta.fecha_ajuste,
        target_config_despues=meta.config_despues,
        target_sin_medir=meta.sin_medir,
        target_desconocida=meta.desconocida,
        target_pendiente=meta.pendiente,
        target_aviso=meta.aviso,
        por_ubicacion=por_ubicacion,
        por_campana=por_campana,
        lotes_presupuesto=lotes_presupuesto,
        propuestas_presupuesto=propuestas_presupuesto,
        coverage=cobertura_dinero,
        maduracion=maduracion_dinero,
    )


def lee_lotes_presupuesto(
    conn, *, plataforma: Plataforma, limite: int = 20
) -> tuple[FilaLotePresupuesto, ...]:
    """Lotes recientes de AUTO-05 para la pantalla; devuelve () si el esquema 0112 no existe."""
    lotes = presupuesto_io.estado_lotes(conn, plataforma=plataforma)[:limite]
    if not lotes:
        return ()
    ids = [lote.lote_id for lote in lotes]
    q_auth = (
        "SELECT lote_id FROM presupuesto_reversa_autorizacion WHERE lote_id = ANY(%s::bigint[])"
    )
    autorizados = {int(f[0]) for f in conn.execute(q_auth, (ids,)).fetchall()}
    return tuple(
        FilaLotePresupuesto(
            lote_id=lote.lote_id,
            grupo_id=lote.grupo_id,
            tipo=lote.tipo,
            modo_origen=lote.modo_origen,
            total_antes=f"{lote.total_antes.valor:.2f} {lote.total_antes.moneda}",
            total_despues=f"{lote.total_despues.valor:.2f} {lote.total_despues.moneda}",
            estado=lote.estado,
            reversa_autorizada=lote.lote_id in autorizados,
            tipo_texto=_etiqueta(lote.tipo, "tipo_lote_presupuesto"),
            estado_texto=_etiqueta(lote.estado, "estado_lote_presupuesto"),
        )
        for lote in lotes
    )


def _con_avisos(
    conn, plataforma: Plataforma, por_ubicacion, por_campana, *, settings: Mapping | None = None
):
    """Reparte las frases de campana de `avisos_del_dia` en cada
    `FilaCampana.avisos` (V.4; import diferido, este modulo no carga el
    de avisos al importar). El criterio de campana topada es el mismo
    lector que conto los dias al tope (TEMPORADA 01 A, hallazgo de
    revision: sin el argumento, la pantalla avisaba con 90 % en 5)."""
    from app.avisos_campana import avisos_del_dia

    crudo = _settings_de(conn, settings)
    avisos = avisos_del_dia(
        por_ubicacion,
        por_campana,
        plataforma=plataforma,
        gasto_para_concluir=umbral_concluir(conn, plataforma, settings=crudo),
        topada=campana_topada_vigente(conn, settings=crudo),
    )
    return tuple(
        replace(
            fila,
            avisos=tuple(aviso.frase for aviso in avisos if aviso.campana_id == fila.campana_id),
        )
        for fila in por_campana
    )
