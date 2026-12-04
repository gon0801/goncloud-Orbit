"""Politica de propuestas de MeLi Ads 01: 100 % pura (MELI ADS 01, M3).

Sin IO, sin reloj y sin base: la lectura de la base vive en `app.meli_ads.
ciclo` y aqui solo entran valores ya leidos. Todo monto es `Decimal` (regla 4,
jamas `float`), todo dato faltante es `None` (regla 3) y cada decision deja su
motivo cuando se abstiene.

Reglas (diseno aprobado, seccion 3.3; decisiones del dueno del 2026-11-28/29):

- `subir_presupuesto` (campana): `active`, `budget > 0`, >= 25 dias con
  observacion en los ultimos 30, topo >= 90 % del presupuesto del dia en
  >= 70 % de los dias observados (con el `budget` historico de cada dia cuando
  existe) y en >= 5 de los ultimos 7 dias, `ACoS 30d` <= `acos_target` (si
  existe) y `ACoS 30d < margen_ponderado_ventas_30d` con cobertura >= 80 %.
  Sugiere `+20 %` redondeado a entero MXN.
- `pausar_fuga_30d` (anuncio): `active` en campana `active`, >= 150 clics,
  >= $300 MXN de gasto 30d, `$0` ventas 30d CONFIRMADO contra el agregado 30d
  del API y cobertura >= 25 dias. Muestra 60d como contexto.
- `ajustar_acos_margen` (anuncio o campana): anuncio con `cost_30d >= $500`,
  `ACoS 30d > margen` y exceso >= $300, absteniendose si el local difiere mas
  de $1 MXN del API 30d (atribucion tardia > 7 dias); campana con
  `cost_30d >= $2,000` y `ACoS 30d > margen_ponderado` o `$0` ventas.
- `incluir_publicacion`: `ad_status` en (`paused`, `idle`, `None`), catalogo
  `active`, stock >= 10, margen >= 25 %, >= 1 orden en 90d, fuera del
  anti-ping-pong de 90 dias y tope de 5 abiertas.
- `ganadoras_sin_stock`: bloque informativo de anuncios detenidos en MeLi con
  ventas 30d >= $1,000; JAMAS abre propuesta de Ads.
- Cierres: `aplicada_observada` cuando el efecto se observa (presupuesto +10 %,
  anuncio retirado o ausente, `acos_target` reducido >= 1 pp, anuncio
  activado) y `obsoleta` (`condicion_ya_no_se_cumple`) cuando la condicion dejo
  de cumplirse con las dependencias frescas. Nunca caduca por un dato ausente.
- Cooldown: 30 dias tras `descartada`; 14 dias tras `aplicada_observada`.
- Medicion 14d: 14 dias cerrados antes contra 14 despues, >= 10 por lado.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from decimal import ROUND_HALF_UP, Decimal, localcontext
from typing import Any

from app.meli_ads import campanas, campanas_cierre, pruebas
from app.meli_ads.campanas import MOTIVOS_INDETERMINADOS, PropuestaNueva
from app.optimizer.productos import Dinero

POLITICA = "meli_ads_v1"

# Pasos y umbrales (una sola fuente por numero).
PASO_PRESUPUESTO = Decimal("0.20")
TOPADO_PCT = Decimal("0.90")
TOPADO_DIAS_RATIO = Decimal("0.70")
TOPADO_DIAS_ULTIMA_SEMANA = 5
DIAS_VENTANA = 30
DIAS_VENTANA_CONTEXTO = 60
DIAS_OBSERVADOS_PRESUPUESTO = 25
DIAS_OBSERVADOS_FUGA = 25
COBERTURA_MARGEN_MIN = Decimal("0.80")
CLICS_MIN_FUGA = 150
GASTO_MIN_FUGA = Decimal("300")
GASTO_MIN_ACOS_ANUNCIO = Decimal("500")
EXCESO_MIN_ACOS = Decimal("300")
GASTO_MIN_ACOS_CAMPANA = Decimal("2000")
TOLERANCIA_API = Decimal("1")
DIAS_COOLDOWN_DESCARTE = 30
DIAS_COOLDOWN_APLICADA = 14
VENTAS_GANADORA = Decimal("1000")
DIAS_MEDICION = 14
DIAS_MEDICION_MIN = 10
PASO_ACOS_TARGET = Decimal("0.85")
PRECISION = 28

TIPOS = (
    "subir_presupuesto",
    "pausar_fuga_30d",
    "ajustar_acos_margen",
    "incluir_publicacion",
)
NIVELES = ("campaign", "item")
MODOS = ("shadow", "live")
ESTADOS = ("abierta", "aplicada_observada", "descartada", "obsoleta")
CIERRE_DESCARTE = "descartada"
CIERRE_APLICADA = "aplicada_observada"
CIERRE_OBSOLETA = "obsoleta"

# Estados de la foto vigente que significan "ya no corre": el diseno cierra la
# fuga de un anuncio retirado como `aplicada_observada` con
# None/idle/paused/deleted (el None es el `ad_status` ausente de la foto).
ESTADOS_RETIRADOS = ("paused", "hold", "idle", "deleted")

# Motivos de abstencion que significan "no se pudo reevaluar" (dato faltante o
# desfase con el API). Una propuesta abierta NO caduca por estos: se espera a
# que la fuente vuelva a permitir la reevaluacion (regla 3). MELI CAMPANAS 02
# (detalle 9): el conjunto vive SOLO en `campanas.py`; se importa de ahi.


def _q(valor: Decimal, lugares: str = "0.0001") -> Decimal:
    return valor.quantize(Decimal(lugares), rounding=ROUND_HALF_UP)


def _dinero(valor: Decimal) -> Dinero:
    return Dinero(valor=_q(valor), moneda="MXN")


@dataclass(frozen=True)
class MetricaDia:
    """Una fecha cerrada de una campana o publicacion. `None` = no observado.

    `budget_dia` es el presupuesto VIGENTE en esa fecha segun
    `meli_ads_campana_estado_obs` (P2-2a de Fable); si no hay foto de ese dia
    queda `None` y la regla cae al presupuesto vigente.
    """

    fecha: dt.date
    cost: Decimal | None = None
    total_amount: Decimal | None = None
    clicks: int | None = None
    budget_dia: Decimal | None = None
    prints: int | None = None
    direct_amount: Decimal | None = None

    @property
    def observado(self) -> bool:
        return self.cost is not None


@dataclass(frozen=True)
class Campana:
    campaign_id: str
    nombre: str | None
    status: str | None
    budget: Decimal | None
    acos_target: Decimal | None
    dias: tuple[MetricaDia, ...] = ()
    dias_60: tuple[MetricaDia, ...] = ()


@dataclass(frozen=True)
class Anuncio:
    item_id: str
    campaign_id: str | None
    titulo: str | None
    permalink: str | None
    ad_status: str | None
    catalogo_estado: str | None = None
    stock: int | None = None
    dias: tuple[MetricaDia, ...] = ()
    dias_60: tuple[MetricaDia, ...] = ()
    # Filas diarias desde el inicio de la prueba, SIN el corte de 30/60 dias:
    # una venta indirecta de hace mas de 30 dias sigue contando (seccion 6).
    dias_prueba: tuple[MetricaDia, ...] = ()
    cost_30d_api: Decimal | None = None
    total_amount_30d_api: Decimal | None = None


@dataclass(frozen=True)
class PropuestaAbierta:
    id: int
    tipo: str
    nivel: str
    entidad_id: str
    modo: str
    abierta_el: dt.datetime
    snapshot_antes: Mapping[str, Any] = field(default_factory=dict)
    valores_sugeridos: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class CierreReciente:
    """Una propuesta ya cerrada del MISMO modo (cooldown y anti-ping-pong).

    `descartada_hasta` es el vencimiento que fijo el descarte del dueno (puede
    ser mayor o menor que 30 dias): mientras el dia local del ciclo no lo pase,
    la propuesta sigue en cooldown. `None` (datos previos al campo) cae al
    cooldown por omision de 30 dias.
    """

    tipo: str
    nivel: str
    entidad_id: str
    estado: str
    cerrada_el: dt.date
    descartada_hasta: dt.date | None = None


@dataclass(frozen=True)
class Entrada:
    """Todo lo que la politica decide, ya leido. Congelada para el replay."""

    fecha_corte: dt.date
    modo: str
    campanas: tuple[Campana, ...] = ()
    anuncios: tuple[Anuncio, ...] = ()
    margenes: Mapping[str, Decimal | None] = field(default_factory=dict)
    contribuciones_mxn: Mapping[str, Decimal | None] = field(default_factory=dict)
    ordenes_90d: Mapping[str, int] = field(default_factory=dict)
    margen_disponible: bool = False
    catalogo_disponible: bool = False
    ledger_disponible: bool = False
    abiertas: tuple[PropuestaAbierta, ...] = ()
    cierres_recientes: tuple[CierreReciente, ...] = ()
    # MELI CAMPANAS 01: mapa vigente (`None` = clave ausente), su legibilidad y
    # el historial COMPLETO de pruebas (sin el corte de 90 dias de los cierres).
    mapa: campanas.Mapa | None = None
    mapa_disponible: bool = True
    historial_pruebas: tuple[campanas.PruebaHistorial, ...] = ()
    # MELI CAMPANAS 02 (detalle 7): `False` si la lectura del historial o de
    # los dias de prueba fallo; las reglas de prueba y la fuga se abstienen.
    historial_disponible: bool = True


@dataclass(frozen=True)
class Cierre:
    propuesta_id: int
    estado: str
    cierre_motivo: str
    detalle: Mapping[str, Any]
    tipo: str = ""
    nivel: str = ""
    entidad_id: str = ""


@dataclass(frozen=True)
class Bloqueo:
    """Ganadora detenida en MeLi: informativa, sin propuesta de Ads."""

    item_id: str
    titulo: str | None
    permalink: str | None
    causa: str
    ventas_30d: Decimal
    stock: int | None
    catalogo_estado: str | None


@dataclass(frozen=True)
class Evaluacion:
    propuestas: tuple[PropuestaNueva, ...]
    cierres: tuple[Cierre, ...]
    bloqueos: tuple[Bloqueo, ...]
    motivos: Mapping[str, str]
    fecha_corte: dt.date
    modo: str
    politica: str = POLITICA


# ---------------------------------------------------------------------------
# Lecturas puras de una ventana
# ---------------------------------------------------------------------------


def _observados(dias: Sequence[MetricaDia]) -> list[MetricaDia]:
    return [dia for dia in dias if dia.observado]


def _suma(dias: Iterable[MetricaDia], campo: str) -> Decimal | None:
    valores = [getattr(dia, campo) for dia in dias if getattr(dia, campo) is not None]
    if not valores:
        return None
    return sum(valores, Decimal(0))


def _acos(cost: Decimal | None, ventas: Decimal | None) -> Decimal | None:
    if cost is None or ventas is None or ventas <= 0:
        return None
    with localcontext() as ctx:
        ctx.prec = PRECISION
        return _q(cost / ventas * Decimal(100))


def ventas_30d(anuncio: Anuncio) -> Decimal:
    """Ventas atribuidas (directas + indirectas) de los 30 dias cerrados."""
    return _suma(anuncio.dias, "total_amount") or Decimal(0)


def margen_ponderado_ventas(
    campana_id: str,
    anuncios: Sequence[Anuncio],
    margenes: Mapping[str, Decimal | None],
    ventas_campana: Decimal | None = None,
) -> tuple[Decimal | None, Decimal]:
    """`Σ(margen_i × ventas_i) / Σ(ventas_i)` con cobertura de ventas.

    Se pondera por VENTAS 30d, no por numero de publicaciones: una campana
    perdedora con una publicacion que concentra la venta no puede diluirse.

    La COBERTURA se mide contra las ventas de la CAMPANA cuando se conocen
    (`ventas_campana`): las ventas de un anuncio retirado siguen en las
    metricas de la campana aunque ya no esten en la foto actual, y medir la
    cobertura solo entre los anuncios presentes la inflaria hasta el 100 %.
    """
    total = Decimal(0)
    conocido = Decimal(0)
    ponderado = Decimal(0)
    for anuncio in anuncios:
        if anuncio.campaign_id != campana_id:
            continue
        ventas = ventas_30d(anuncio)
        if ventas <= 0:
            continue
        total += ventas
        margen = margenes.get(anuncio.item_id)
        if margen is None:
            continue
        conocido += ventas
        ponderado += margen * ventas
    if ventas_campana is not None and ventas_campana > total:
        total = ventas_campana
    if total <= 0 or conocido <= 0:
        return None, Decimal(0)
    with localcontext() as ctx:
        ctx.prec = PRECISION
        return _q(ponderado / conocido), min(Decimal(1), _q(conocido / total))


def _hoy_local(entrada: Entrada) -> dt.date:
    """Dia local de MeLi del ciclo: `fecha_corte` es siempre el dia anterior."""
    return entrada.fecha_corte + dt.timedelta(days=1)


def _campana_activa(entrada: Entrada, campaign_id: str | None) -> bool:
    if campaign_id is None:
        return False
    for campana in entrada.campanas:
        if campana.campaign_id == campaign_id:
            return campana.status == "active"
    return False


# ---------------------------------------------------------------------------
# Reglas
# ---------------------------------------------------------------------------


def _subir_presupuesto(
    entrada: Entrada, campana: Campana
) -> tuple[PropuestaNueva | None, str | None]:
    # Igual que en la inclusion: un rechazo COMPROBADO (ACoS sobre el objetivo
    # o sobre el margen) gana sobre un motivo indeterminado (semana incompleta,
    # margen no disponible). El indeterminado se guarda y solo se devuelve si
    # no hay nada definitivo.
    indeterminado: str | None = None
    if not entrada.margen_disponible:
        indeterminado = "margen_no_disponible"
    if campana.status != "active":
        return None, "campana_no_activa"
    if campana.budget is None or campana.budget <= 0:
        return None, "sin_presupuesto"
    observados = _observados(campana.dias)
    if len(observados) < DIAS_OBSERVADOS_PRESUPUESTO:
        return None, "cobertura_insuficiente"
    cost_sum = _suma(observados, "cost")
    ventas = _suma(observados, "total_amount")
    if cost_sum is None or ventas is None:
        return None, "dato_faltante"
    topados = 0
    for dia in observados:
        presupuesto_dia = dia.budget_dia if dia.budget_dia is not None else campana.budget
        if presupuesto_dia <= 0:
            continue
        if dia.cost >= TOPADO_PCT * presupuesto_dia:
            topados += 1
    if Decimal(topados) / Decimal(len(observados)) < TOPADO_DIAS_RATIO:
        return None, "no_topa_presupuesto"
    # ACoS y margen primero: son rechazos definitivos cuando se pueden medir.
    acos = _acos(cost_sum, ventas)
    if acos is None:
        return None, "sin_ventas"
    if campana.acos_target is not None and acos > campana.acos_target:
        return None, "acos_sobre_target"
    if entrada.margen_disponible:
        margen, cobertura = margen_ponderado_ventas(
            campana.campaign_id, entrada.anuncios, entrada.margenes, ventas_campana=ventas
        )
        if margen is None:
            indeterminado = indeterminado or "margen_campana_no_disponible"
        elif cobertura < COBERTURA_MARGEN_MIN:
            indeterminado = indeterminado or "cobertura_margen_baja"
        elif acos >= margen:
            return None, "acos_sobre_margen"
    else:
        margen = None
    # Los cinco de siete son DIAS CALENDARIO: un hueco reciente no deja que un
    # tope viejo justifique el aumento.
    inicio_semana = entrada.fecha_corte - dt.timedelta(days=6)
    ultimos_7 = [dia for dia in observados if inicio_semana <= dia.fecha <= entrada.fecha_corte]
    topados_semana = 0
    for dia in ultimos_7:
        presupuesto_dia = dia.budget_dia if dia.budget_dia is not None else campana.budget
        if presupuesto_dia <= 0:
            continue
        if dia.cost >= TOPADO_PCT * presupuesto_dia:
            topados_semana += 1
    if topados_semana < TOPADO_DIAS_ULTIMA_SEMANA:
        # Un dia sin observacion no prueba un tope, pero tampoco lo descarta:
        # si el maximo posible aun alcanza el umbral, la semana esta
        # INCOMPLETA (no se abre nada, pero tampoco se caduca).
        sin_observar = max(0, 7 - len(ultimos_7))
        if topados_semana + sin_observar >= TOPADO_DIAS_ULTIMA_SEMANA:
            return None, indeterminado or "semana_incompleta"
        return None, "no_topa_ultima_semana"
    if indeterminado is not None or margen is None:
        return None, indeterminado or "margen_campana_no_disponible"
    nuevo = (campana.budget * (Decimal(1) + PASO_PRESUPUESTO)).quantize(
        Decimal("1"), rounding=ROUND_HALF_UP
    )
    return (
        PropuestaNueva(
            tipo="subir_presupuesto",
            nivel="campaign",
            entidad_id=campana.campaign_id,
            titulo=f"Subir presupuesto de {campana.nombre or campana.campaign_id}",
            accion_humana="Sube el presupuesto diario en Mercado Libre Ads",
            resumen=(
                f"La campana topa su presupuesto y su ACoS ({acos} %) queda bajo el"
                f" margen ponderado por ventas ({margen} %)."
            ),
            dinero_en_juego=nuevo,
            snapshot_antes={
                "budget": str(campana.budget),
                "acos_target": None if campana.acos_target is None else str(campana.acos_target),
                "status": campana.status,
            },
            valores_sugeridos={"budget": str(nuevo), "paso_pct": str(PASO_PRESUPUESTO * 100)},
            contexto={
                "acos_30d": str(acos),
                "margen_ponderado": str(margen),
                "cobertura_ventas": str(cobertura),
                "dias_observados": len(observados),
                "dias_topados": topados,
                "cost_30d": str(cost_sum),
                "ventas_30d": str(ventas),
            },
        ),
        None,
    )


def _pausar_fuga(
    entrada: Entrada, anuncio: Anuncio, en_prueba: frozenset[str] | None = frozenset()
) -> tuple[PropuestaNueva | None, str | None]:
    if en_prueba is None:
        # Detalle 7: sin historial legible la fuga se abstiene y sus abiertas
        # no se cierran.
        return None, "historial_no_disponible"
    if anuncio.item_id in en_prueba:
        # La fuga no aplica a una publicacion en prueba: su salida es
        # `terminar_prueba` (seccion 6 del diseno).
        return None, "en_prueba"
    if anuncio.ad_status != "active":
        return None, "anuncio_no_activo"
    if not _campana_activa(entrada, anuncio.campaign_id):
        return None, "campana_no_activa"
    observados = _observados(anuncio.dias)
    if len(observados) < DIAS_OBSERVADOS_FUGA:
        return None, "cobertura_insuficiente"
    cost = _suma(observados, "cost")
    ventas = _suma(observados, "total_amount")
    clics = _suma(observados, "clicks")
    if cost is None or ventas is None or clics is None:
        return None, "dato_faltante"
    if clics < CLICS_MIN_FUGA:
        return None, "pocos_clics"
    if cost < GASTO_MIN_FUGA:
        return None, "gasto_bajo"
    if ventas > 0:
        return None, "vendio"
    # Confirmacion contra la fuente externa: el $0 local puede ser atribucion
    # tardia (> 7 dias). Sin el agregado del API, no se propone.
    if anuncio.total_amount_30d_api is None:
        return None, "sin_confirmacion_api"
    if anuncio.total_amount_30d_api > 0:
        return None, "venta_api"
    cost_60 = _suma(anuncio.dias_60, "cost")
    ventas_60 = _suma(anuncio.dias_60, "total_amount")
    return (
        PropuestaNueva(
            tipo="pausar_fuga_30d",
            nivel="item",
            entidad_id=anuncio.item_id,
            titulo=f"Pausar anuncio sin ventas: {anuncio.titulo or anuncio.item_id}",
            accion_humana="Pausa este anuncio en Mercado Libre Ads",
            resumen=(
                f"Gasto de ${cost} MXN y {int(clics)} clics en 30 dias con $0 ventas"
                " confirmado contra el API."
            ),
            dinero_en_juego=cost,
            snapshot_antes={
                "ad_status": anuncio.ad_status,
                "campaign_id": anuncio.campaign_id,
                "total_amount_30d_api": str(anuncio.total_amount_30d_api),
            },
            valores_sugeridos={"ad_status": "paused"},
            contexto={
                "cost_30d": str(cost),
                "ventas_30d": str(ventas),
                "clics_30d": int(clics),
                "cost_60d": None if cost_60 is None else str(cost_60),
                "ventas_60d": None if ventas_60 is None else str(ventas_60),
                "dias_observados": len(observados),
            },
        ),
        None,
    )


def _ajustar_acos_anuncio(
    entrada: Entrada, anuncio: Anuncio
) -> tuple[PropuestaNueva | None, str | None]:
    if not entrada.margen_disponible:
        return None, "margen_no_disponible"
    if anuncio.ad_status != "active":
        return None, "anuncio_no_activo"
    observados = _observados(anuncio.dias)
    cost = _suma(observados, "cost")
    ventas = _suma(observados, "total_amount")
    if cost is None or ventas is None:
        return None, "dato_faltante"
    if cost < GASTO_MIN_ACOS_ANUNCIO:
        return None, "gasto_bajo"
    if ventas <= 0:
        return None, "sin_ventas"
    margen = entrada.margenes.get(anuncio.item_id)
    if margen is None:
        return None, "margen_publicacion_no_disponible"
    acos = _acos(cost, ventas)
    if acos is None or acos <= margen:
        return None, "acos_bajo_margen"
    # Contraste con el API: un desfase > $1 MXN es atribucion tardia (> 7d) y
    # la decision se abstiene (jamas se caduca por esto).
    if anuncio.cost_30d_api is None or anuncio.total_amount_30d_api is None:
        return None, "sin_contraste_api"
    if abs(cost - anuncio.cost_30d_api) > TOLERANCIA_API:
        return None, "desfase_api_gasto"
    if abs(ventas - anuncio.total_amount_30d_api) > TOLERANCIA_API:
        return None, "desfase_api_ventas"
    exceso = cost - ventas * margen / Decimal(100)
    if exceso < EXCESO_MIN_ACOS:
        return None, "exceso_bajo"
    return (
        PropuestaNueva(
            tipo="ajustar_acos_margen",
            nivel="item",
            entidad_id=anuncio.item_id,
            titulo=f"Revisar ACoS sobre margen: {anuncio.titulo or anuncio.item_id}",
            accion_humana="Baja la puja o pausa este anuncio en Mercado Libre Ads",
            resumen=(
                f"ACoS de {acos} % contra un margen de {margen} %: el exceso de gasto"
                f" es de ${_q(exceso)} MXN en 30 dias."
            ),
            dinero_en_juego=_q(exceso),
            snapshot_antes={
                "campaign_id": anuncio.campaign_id,
                "acos_30d": str(acos),
                "margen_pct": str(margen),
            },
            valores_sugeridos={"acos_objetivo_pct": str(_q(margen * PASO_ACOS_TARGET, "0.01"))},
            contexto={
                "cost_30d": str(cost),
                "ventas_30d": str(ventas),
                "exceso_mxn": str(_q(exceso)),
                "cost_30d_api": str(anuncio.cost_30d_api),
                "total_amount_30d_api": str(anuncio.total_amount_30d_api),
            },
        ),
        None,
    )


def _ajustar_acos_campana(
    entrada: Entrada, campana: Campana
) -> tuple[PropuestaNueva | None, str | None]:
    if campana.status != "active":
        return None, "campana_no_activa"
    observados = _observados(campana.dias)
    cost = _suma(observados, "cost")
    ventas = _suma(observados, "total_amount")
    if cost is None or ventas is None:
        return None, "dato_faltante"
    if cost < GASTO_MIN_ACOS_CAMPANA:
        return None, "gasto_bajo"
    if ventas <= 0:
        # Campana con gasto alto y CERO ventas: se propone revisarla sin
        # exigir margen (no hay venta que ponderar) y JAMAS se caduca sola.
        return (
            PropuestaNueva(
                tipo="ajustar_acos_margen",
                nivel="campaign",
                entidad_id=campana.campaign_id,
                titulo=f"Revisar ACoS sobre margen: {campana.nombre or campana.campaign_id}",
                accion_humana="Revisa si conviene pausar esta campana en Mercado Libre Ads",
                resumen=(
                    f"La campana gasto ${cost} MXN en 30 dias sin una sola venta"
                    " atribuida: revisa si conviene pausarla."
                ),
                dinero_en_juego=_q(cost),
                snapshot_antes={
                    "acos_target": None
                    if campana.acos_target is None
                    else str(campana.acos_target),
                    "acos_30d": None,
                    "margen_ponderado": None,
                },
                valores_sugeridos={"acos_target": None, "pausar": True},
                contexto={
                    "cost_30d": str(cost),
                    "ventas_30d": str(ventas),
                    "cobertura_ventas": "0",
                    "dias_observados": len(observados),
                },
            ),
            None,
        )
    margen, cobertura = margen_ponderado_ventas(
        campana.campaign_id, entrada.anuncios, entrada.margenes, ventas_campana=ventas
    )
    if margen is None:
        return None, "margen_campana_no_disponible"
    if not entrada.margen_disponible:
        return None, "margen_no_disponible"
    acos = _acos(cost, ventas)
    if cobertura < COBERTURA_MARGEN_MIN:
        return None, "cobertura_margen_baja"
    if acos is not None and acos <= margen:
        return None, "acos_bajo_margen"
    objetivo = _q(margen * PASO_ACOS_TARGET, "0.01")
    return (
        PropuestaNueva(
            tipo="ajustar_acos_margen",
            nivel="campaign",
            entidad_id=campana.campaign_id,
            titulo=f"Revisar ACoS sobre margen: {campana.nombre or campana.campaign_id}",
            accion_humana="Ajusta el ACoS objetivo de esta campana en Mercado Libre Ads",
            resumen=(
                f"La campana gasta ${cost} MXN con ACoS de {acos} % sobre un margen"
                f" ponderado de {margen} %."
            ),
            dinero_en_juego=_q(cost),
            snapshot_antes={
                "acos_target": None if campana.acos_target is None else str(campana.acos_target),
                "acos_30d": None if acos is None else str(acos),
                "margen_ponderado": str(margen),
            },
            valores_sugeridos={"acos_target": str(objetivo)},
            contexto={
                "cost_30d": str(cost),
                "ventas_30d": str(ventas),
                "cobertura_ventas": str(cobertura),
                "dias_observados": len(observados),
            },
        ),
        None,
    )


CAUSAS_HOLD = {
    "sin_stock": "sin_stock",
    "paused": "publicacion_pausada",
    "closed": "publicacion_cerrada",
    "under_review": "moderacion",
}


def _causa_detenida(anuncio: Anuncio) -> str:
    if anuncio.stock is not None and anuncio.stock <= 0:
        return "sin_stock"
    causa = CAUSAS_HOLD.get(anuncio.catalogo_estado or "")
    return causa or "hold_revisar_stock"


def _ganadoras_detenidas(entrada: Entrada) -> tuple[Bloqueo, ...]:
    bloqueos: list[Bloqueo] = []
    for anuncio in entrada.anuncios:
        if anuncio.ad_status != "hold":
            continue
        ventas = ventas_30d(anuncio)
        if ventas < VENTAS_GANADORA:
            continue
        bloqueos.append(
            Bloqueo(
                item_id=anuncio.item_id,
                titulo=anuncio.titulo,
                permalink=anuncio.permalink,
                causa=_causa_detenida(anuncio),
                ventas_30d=_q(ventas),
                stock=anuncio.stock,
                catalogo_estado=anuncio.catalogo_estado,
            )
        )
    return tuple(bloqueos)


# ---------------------------------------------------------------------------
# Cierres y medicion
# ---------------------------------------------------------------------------


def _resultado_condicion(propuesta: PropuestaNueva | None, motivo: str | None) -> bool | None:
    """Traduce `(propuesta, motivo)` de una regla a la reevaluacion de cierre.

    `True` = la condicion sigue; `False` = dejo de cumplirse; `None` = no se
    pudo reevaluar (dato faltante o desfase con el API) y la propuesta abierta
    se conserva (regla 3).
    """
    if propuesta is not None:
        return True
    return None if motivo in MOTIVOS_INDETERMINADOS else False


def _condicion_sigue(entrada: Entrada, propuesta: PropuestaAbierta) -> bool | None:
    """True/False si la condicion se puede reevaluar; None si falta dependencia.

    Un dato faltante NUNCA es una condicion incumplida: la propuesta se queda
    abierta hasta que la fuente vuelva a permitir reevaluarla.
    """
    if propuesta.tipo == "subir_presupuesto":
        campana = next((c for c in entrada.campanas if c.campaign_id == propuesta.entidad_id), None)
        if campana is None:
            return False
        if campana.status is None:
            return None
        return _resultado_condicion(*_subir_presupuesto(entrada, campana))
    if propuesta.tipo == "pausar_fuga_30d":
        anuncio = next((a for a in entrada.anuncios if a.item_id == propuesta.entidad_id), None)
        if anuncio is None:
            return False
        if anuncio.ad_status is None:
            return None
        protegidas = pruebas.protegidas_por_prueba(entrada)
        # MELI CAMPANAS 02 (detalle 6): la misma regla que impide ABRIR la
        # fuga sobre una publicacion en prueba impide CERRAR su abierta. La
        # fuga no aplica, pero la condicion no "dejo de cumplirse": se conserva.
        if protegidas is None or anuncio.item_id in protegidas:
            return None
        return _resultado_condicion(*_pausar_fuga(entrada, anuncio, protegidas))
    if propuesta.tipo == "ajustar_acos_margen":
        if propuesta.nivel == "item":
            anuncio = next((a for a in entrada.anuncios if a.item_id == propuesta.entidad_id), None)
            if anuncio is None:
                return False
            if anuncio.ad_status is None:
                return None
            return _resultado_condicion(*_ajustar_acos_anuncio(entrada, anuncio))
        campana = next((c for c in entrada.campanas if c.campaign_id == propuesta.entidad_id), None)
        if campana is None:
            return False
        if campana.status is None:
            return None
        return _resultado_condicion(*_ajustar_acos_campana(entrada, campana))
    if propuesta.tipo == "incluir_publicacion":
        anuncio = next((a for a in entrada.anuncios if a.item_id == propuesta.entidad_id), None)
        if anuncio is None or anuncio.catalogo_estado is None:
            return None
        # El tope de cinco no se cuenta contra si misma: una abierta solo
        # caduca por elegibilidad, no por ocupar el cupo.
        return _resultado_condicion(*campanas.incluir_publicacion(entrada, anuncio, 0))
    return None


def _aplicada(entrada: Entrada, propuesta: PropuestaAbierta) -> tuple[bool, str, dict]:
    """Observa el EFECTO de la propuesta en la foto vigente de MeLi."""
    if propuesta.tipo == "subir_presupuesto":
        campana = next((c for c in entrada.campanas if c.campaign_id == propuesta.entidad_id), None)
        antes = propuesta.snapshot_antes.get("budget")
        if campana is None or campana.budget is None or antes is None:
            return False, "", {}
        if campana.budget >= Decimal(str(antes)) * Decimal("1.10"):
            return True, "presupuesto_subido", {"budget": str(campana.budget), "antes": str(antes)}
        return False, "", {}
    if propuesta.tipo == "pausar_fuga_30d":
        anuncio = next((a for a in entrada.anuncios if a.item_id == propuesta.entidad_id), None)
        if anuncio is None:
            return True, "anuncio_ausente", {}
        if anuncio.ad_status in ESTADOS_RETIRADOS or anuncio.ad_status is None:
            return True, "anuncio_retirado", {"ad_status": anuncio.ad_status}
        return False, "", {}
    if propuesta.tipo == "ajustar_acos_margen":
        if propuesta.nivel == "item":
            anuncio = next((a for a in entrada.anuncios if a.item_id == propuesta.entidad_id), None)
            if anuncio is None:
                return True, "anuncio_ausente", {}
            if anuncio.ad_status in ESTADOS_RETIRADOS or anuncio.ad_status is None:
                return True, "anuncio_retirado", {"ad_status": anuncio.ad_status}
            return False, "", {}
        campana = next((c for c in entrada.campanas if c.campaign_id == propuesta.entidad_id), None)
        antes = propuesta.snapshot_antes.get("acos_target")
        if campana is None or campana.acos_target is None or antes is None:
            return False, "", {}
        if campana.acos_target <= Decimal(str(antes)) - Decimal(1):
            return True, "acos_target_reducido", {"acos_target": str(campana.acos_target)}
        return False, "", {}
    if propuesta.tipo == "incluir_publicacion":
        anuncio = next((a for a in entrada.anuncios if a.item_id == propuesta.entidad_id), None)
        if anuncio is not None and anuncio.ad_status == "active":
            return True, "anuncio_activado", {}
        return False, "", {}
    return False, "", {}


def detectar_cierres(entrada: Entrada) -> tuple[Cierre, ...]:
    """Cierra lo aplicado y lo que dejo de cumplirse; jamas por dato ausente."""
    cierres: list[Cierre] = []
    for propuesta in entrada.abiertas:
        # MELI CAMPANAS 01: inclusion (con mapa), movimiento y pruebas tienen
        # sus propias observaciones de cierre; sin mapa legible no se tocan.
        es_campana = propuesta.tipo in campanas.TIPOS_CAMPANA
        if es_campana or (
            propuesta.tipo == "incluir_publicacion"
            and (entrada.mapa is not None or not entrada.mapa_disponible)
        ):
            observacion = campanas_cierre.observa_cierre(entrada, propuesta)
            if observacion is not None:
                cierres.append(
                    Cierre(
                        propuesta_id=propuesta.id,
                        estado=observacion.estado,
                        cierre_motivo=observacion.motivo,
                        detalle=observacion.detalle,
                        tipo=propuesta.tipo,
                        nivel=propuesta.nivel,
                        entidad_id=propuesta.entidad_id,
                    )
                )
            continue
        aplicada, motivo_aplicada, detalle = _aplicada(entrada, propuesta)
        if aplicada:
            cierres.append(
                Cierre(
                    propuesta_id=propuesta.id,
                    estado=CIERRE_APLICADA,
                    cierre_motivo=motivo_aplicada,
                    detalle=detalle,
                    tipo=propuesta.tipo,
                    nivel=propuesta.nivel,
                    entidad_id=propuesta.entidad_id,
                )
            )
            continue
        sigue = _condicion_sigue(entrada, propuesta)
        if sigue is False:
            cierres.append(
                Cierre(
                    propuesta_id=propuesta.id,
                    estado=CIERRE_OBSOLETA,
                    cierre_motivo="condicion_ya_no_se_cumple",
                    detalle={},
                    tipo=propuesta.tipo,
                    nivel=propuesta.nivel,
                    entidad_id=propuesta.entidad_id,
                )
            )
    return tuple(cierres)


def medir_resultado_14d(
    dias: Iterable[MetricaDia],
    cerrada_el: dt.date,
    *,
    fecha_corte: dt.date | None = None,
    dias_por_lado: int = DIAS_MEDICION,
    minimo: int = DIAS_MEDICION_MIN,
) -> dict[str, Any] | None:
    """14 dias cerrados antes vs despues del cierre; `None` si falta madurez.

    El dia del cierre queda FUERA de la ventana posterior (todavia trae el
    efecto de antes del cambio). Con `fecha_corte` no se guarda nada hasta que
    la ventana posterior haya cerrado completa: la medicion se escribe una
    sola vez y no se corrige despues, asi que guardarla a medias congelaria
    para siempre un resultado incompleto.
    """
    if fecha_corte is not None and fecha_corte < cerrada_el + dt.timedelta(days=dias_por_lado):
        return None
    ordenados = sorted(dias, key=lambda d: d.fecha)
    antes = [d for d in ordenados if d.fecha < cerrada_el][-dias_por_lado:]
    despues = [d for d in ordenados if d.fecha > cerrada_el][:dias_por_lado]
    if len(_observados(antes)) < minimo or len(_observados(despues)) < minimo:
        return None

    def _lado(ventana: Sequence[MetricaDia]) -> dict[str, Any]:
        cost = _suma(ventana, "cost")
        ventas = _suma(ventana, "total_amount")
        clics = _suma(ventana, "clicks")
        return {
            "dias": len(ventana),
            "cost": None if cost is None else str(_q(cost)),
            "ventas": None if ventas is None else str(_q(ventas)),
            "clics": None if clics is None else int(clics),
            "acos": None if _acos(cost, ventas) is None else str(_acos(cost, ventas)),
        }

    return {"cerrada_el": cerrada_el.isoformat(), "antes": _lado(antes), "despues": _lado(despues)}


# ---------------------------------------------------------------------------
# Evaluacion completa
# ---------------------------------------------------------------------------


def evaluar_meli_ads(entrada: Entrada) -> Evaluacion:
    """Corre las cuatro reglas sobre la foto y devuelve propuestas y cierres."""
    if entrada.modo not in MODOS:
        raise ValueError(f"modo invalido: {entrada.modo!r}")
    # Los cierres de ESTA corrida valen para las aperturas del mismo ciclo: un
    # anuncio que acaba de pausarse (aplicada_observada) no puede recibir una
    # propuesta de reactivacion que esquive el bloqueo de 90 dias.
    cierres_previos = detectar_cierres(entrada)
    cierres_del_ciclo = tuple(
        CierreReciente(
            tipo=cierre.tipo,
            nivel=cierre.nivel,
            entidad_id=cierre.entidad_id,
            estado=cierre.estado,
            cerrada_el=entrada.fecha_corte,
        )
        for cierre in cierres_previos
    )
    efectiva = replace(entrada, cierres_recientes=entrada.cierres_recientes + cierres_del_ciclo)
    cierres = detectar_cierres(efectiva) if cierres_del_ciclo else cierres_previos
    obsoletas = {cierre.propuesta_id for cierre in cierres if cierre.estado == CIERRE_OBSOLETA}
    vigentes = [propuesta for propuesta in efectiva.abiertas if propuesta.id not in obsoletas]
    propuestas: list[PropuestaNueva] = []
    motivos: dict[str, str] = {}
    abiertas = {(p.tipo, p.nivel, p.entidad_id) for p in vigentes}
    incluir_abiertas = sum(1 for p in vigentes if p.tipo == "incluir_publicacion")
    pruebas_abiertas = sum(1 for p in vigentes if p.tipo == "iniciar_prueba")
    en_prueba = pruebas.protegidas_por_prueba(efectiva)
    for campana in efectiva.campanas:
        clave = ("subir_presupuesto", "campaign", campana.campaign_id)
        if clave in abiertas or campanas.en_cooldown(efectiva, *clave):
            continue
        propuesta, motivo = _subir_presupuesto(efectiva, campana)
        if propuesta is not None:
            propuestas.append(propuesta)
        else:
            motivos[f"subir_presupuesto:{campana.campaign_id}"] = motivo or "sin_propuesta"

    for anuncio in efectiva.anuncios:
        clave = ("pausar_fuga_30d", "item", anuncio.item_id)
        if clave not in abiertas and not campanas.en_cooldown(efectiva, *clave):
            propuesta, motivo = _pausar_fuga(efectiva, anuncio, en_prueba)
            if propuesta is not None:
                propuestas.append(propuesta)
            else:
                motivos[f"pausar_fuga_30d:{anuncio.item_id}"] = motivo or "sin_propuesta"

        # Ajuste de ACoS: primero el anuncio; si no aplica, la campana (su
        # propuesta es por campana y se evalua en su propio lazo abajo).
        clave = ("ajustar_acos_margen", "item", anuncio.item_id)
        if clave not in abiertas and not campanas.en_cooldown(efectiva, *clave):
            propuesta, motivo = _ajustar_acos_anuncio(efectiva, anuncio)
            if propuesta is not None:
                propuestas.append(propuesta)
            else:
                motivos[f"ajustar_acos_margen:{anuncio.item_id}"] = motivo or "sin_propuesta"

    de_campanas, motivos_campanas = campanas.reglas(
        efectiva, abiertas, incluir_abiertas, pruebas_abiertas
    )
    propuestas.extend(de_campanas)
    motivos.update(motivos_campanas)

    for campana in efectiva.campanas:
        clave = ("ajustar_acos_margen", "campaign", campana.campaign_id)
        if clave in abiertas or campanas.en_cooldown(efectiva, *clave):
            continue
        propuesta, motivo = _ajustar_acos_campana(efectiva, campana)
        if propuesta is not None:
            propuestas.append(propuesta)
        else:
            motivos[f"ajustar_acos_margen_campana:{campana.campaign_id}"] = (
                motivo or "sin_propuesta"
            )

    return Evaluacion(
        propuestas=tuple(propuestas),
        cierres=cierres,
        bloqueos=_ganadoras_detenidas(efectiva),
        motivos=motivos,
        fecha_corte=entrada.fecha_corte,
        modo=entrada.modo,
    )


# ---------------------------------------------------------------------------
# Freeze para replay y persistencia
# ---------------------------------------------------------------------------


def _plano(valor: Any) -> Any:
    """Decimal -> string, fechas ISO, dataclass -> dict (freeze inequivoco)."""
    if isinstance(valor, Decimal):
        return str(valor)
    if isinstance(valor, (dt.datetime, dt.date)):
        return valor.isoformat()
    if hasattr(valor, "__dataclass_fields__"):
        return {campo: _plano(getattr(valor, campo)) for campo in valor.__dataclass_fields__}
    if isinstance(valor, Mapping):
        return {str(clave): _plano(contenido) for clave, contenido in valor.items()}
    if isinstance(valor, (list, tuple)):
        return [_plano(contenido) for contenido in valor]
    return valor


def entrada_como_json(entrada: Entrada) -> dict[str, Any]:
    return _plano(entrada)


def evaluacion_como_json(evaluacion: Evaluacion) -> dict[str, Any]:
    return _plano(evaluacion)
