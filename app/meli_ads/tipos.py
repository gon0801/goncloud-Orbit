"""Datos del motor de MeLi Ads (100 % puro, sin logica de negocio).

Todo monto es `Decimal` (regla 4, jamas `float`) y todo dato faltante es `None`
(regla 3). Estas clases definen ademas el JSON que guarda `meli_ads_evaluacion`:
el orden de los campos es el orden de las claves.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Literal

from app.meli_ads import acos

POLITICA = "meli_ads_v1"
CIERRE_DESCARTE = "descartada"
CIERRE_APLICADA = "aplicada_observada"
CIERRE_OBSOLETA = "obsoleta"
# Estados de la foto vigente que significan "ya no corre": el diseno cierra la
# fuga de un anuncio retirado como `aplicada_observada` con
# None/idle/paused/deleted (el None es el `ad_status` ausente de la foto).
ESTADOS_RETIRADOS = ("paused", "hold", "idle", "deleted")
# Histeresis 40/36 del mapa de dos campanas (diseno, seccion 6).
HISTERESIS_SUBE = Decimal("40")
HISTERESIS_BAJA = Decimal("36")

Grupo = Literal["alto", "medio"]
Accion = Literal[
    "activar_aqui", "mover_y_activar", "mover", "se_queda", "esperar", "prueba", "fuera"
]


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
class Mapa:
    alto: str
    medio: str
    roas_alto: Decimal
    roas_medio: Decimal
    corte_sube: Decimal = HISTERESIS_SUBE
    corte_baja: Decimal = HISTERESIS_BAJA

    def campana_de(self, grupo: Grupo) -> str:
        return self.alto if grupo == "alto" else self.medio


@dataclass(frozen=True)
class Destino:
    item_id: str
    grupo: Grupo | None
    campaign_id: str | None
    motivo: str
    accion: Accion


@dataclass(frozen=True)
class PruebaHistorial:
    tipo: str
    entidad_id: str
    estado: str
    dia: dt.date | None = None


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
    mapa: Mapa | None = None
    mapa_disponible: bool = True
    historial_pruebas: tuple[PruebaHistorial, ...] = ()
    # MELI CAMPANAS 02 (detalle 7): `False` si la lectura del historial o de
    # los dias de prueba fallo; las reglas de prueba y la fuga se abstienen.
    historial_disponible: bool = True
    # Lo que mostro la evaluacion anterior del MISMO modo, por id de propuesta;
    # `None` = la refresco sin dato.
    ultimo_mostrado: Mapping[int, acos.AccionAcos | None] = field(default_factory=dict)


@dataclass(frozen=True)
class PropuestaNueva:
    tipo: str
    nivel: str
    entidad_id: str
    titulo: str
    accion_humana: str
    resumen: str
    dinero_en_juego: Decimal | None
    snapshot_antes: Mapping[str, Any]
    valores_sugeridos: Mapping[str, Any]
    contexto: Mapping[str, Any]


@dataclass(frozen=True)
class RefrescoAbierta:
    """Lo que la tarjeta de una abierta muestra hoy (la apertura no se toca)."""

    propuesta_id: int
    titulo: str
    accion_humana: str
    resumen: str
    dinero_en_juego: Decimal | None
    contexto: Mapping[str, Any]
    acos_objetivo_pct: Decimal | None
    # "pausar" o "configurar" en el ajuste de campana; `None` = sin dato.
    accion: str | None = None


@dataclass(frozen=True)
class Observacion:
    """Cierre observado de una propuesta abierta (`None` = se conserva)."""

    estado: str
    motivo: str
    detalle: Mapping[str, Any] = field(default_factory=dict)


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
class Requisitos:
    margen: Decimal | None
    ordenes: int | None
    indeterminado: str | None
    rechazo: str | None


@dataclass(frozen=True)
class EvaluacionTerminar:
    propone: bool | None
    motivo: str
    clics: int | None = None
    cost: Decimal | None = None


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
    refrescos: tuple[RefrescoAbierta, ...] = ()
