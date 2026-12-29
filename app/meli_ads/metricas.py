"""Sumas de una ventana y lecturas de la foto de MeLi Ads (100 % puro)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from decimal import ROUND_HALF_UP, Decimal, localcontext

from app.meli_ads.tipos import Anuncio, Campana, Entrada, MetricaDia

PRECISION = 28


def cuantiza(valor: Decimal, lugares: str = "0.0001") -> Decimal:
    return valor.quantize(Decimal(lugares), rounding=ROUND_HALF_UP)


def observados(dias: Sequence[MetricaDia]) -> list[MetricaDia]:
    return [dia for dia in dias if dia.observado]


def suma(dias: Iterable[MetricaDia], campo: str) -> Decimal | None:
    valores = [getattr(dia, campo) for dia in dias if getattr(dia, campo) is not None]
    if not valores:
        return None
    return sum(valores, Decimal(0))


def acos_pct(cost: Decimal | None, ventas: Decimal | None) -> Decimal | None:
    if cost is None or ventas is None or ventas <= 0:
        return None
    with localcontext() as ctx:
        ctx.prec = PRECISION
        return cuantiza(cost / ventas * Decimal(100))


def ventas_30d(anuncio: Anuncio) -> Decimal:
    """Ventas atribuidas (directas + indirectas) de los 30 dias cerrados."""
    return suma(anuncio.dias, "total_amount") or Decimal(0)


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
        return cuantiza(ponderado / conocido), min(Decimal(1), cuantiza(conocido / total))


def anuncio_de(entrada: Entrada, item_id: str) -> Anuncio | None:
    return next((a for a in entrada.anuncios if a.item_id == item_id), None)


def campana_de(entrada: Entrada, campaign_id: str | None) -> Campana | None:
    if campaign_id is None:
        return None
    return next((c for c in entrada.campanas if c.campaign_id == campaign_id), None)


def campana_activa(entrada: Entrada, campaign_id: str | None) -> bool:
    campana = campana_de(entrada, campaign_id)
    return campana is not None and campana.status == "active"


def nombre_campana(entrada: Entrada, campaign_id: str | None) -> str | None:
    """Nombre vigente de la campana; `None` si no esta en la foto o no tiene."""
    campana = campana_de(entrada, campaign_id)
    if campana is None:
        return None
    return (campana.nombre or "").strip() or None


def etiqueta_campana(entrada: Entrada, campaign_id: str | None) -> str:
    """Como se nombra una campana al abrir: su nombre, su id o «?»."""
    campana = campana_de(entrada, campaign_id)
    return (campana.nombre if campana is not None and campana.nombre else campaign_id) or "?"
