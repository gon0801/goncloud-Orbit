"""`ajustar_acos_margen` de un anuncio.

`cost_30d >= $500`, `ACoS 30d > margen` y exceso >= $300, absteniendose si el
local difiere mas de $1 MXN del API 30d (atribucion tardia > 7 dias).
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from app.meli_ads.metricas import acos_pct, anuncio_de, cuantiza, observados, suma
from app.meli_ads.reglas.base import (
    Pedido,
    Previo,
    Regla,
    Tarjeta,
    cierra_si_no_se_cumple,
    pct,
    pesos,
    retirado,
    texto,
)
from app.meli_ads.tipos import (
    Anuncio,
    Entrada,
    Observacion,
    PropuestaAbierta,
    PropuestaNueva,
)

GASTO_MIN_ACOS_ANUNCIO = Decimal("500")
EXCESO_MIN_ACOS = Decimal("300")
TOLERANCIA_API = Decimal("1")

_ACCION = "Baja la puja o pausa este anuncio en Mercado Libre Ads"


@dataclass(frozen=True)
class Medida:
    entidad_id: str
    anuncio: Anuncio | None
    cost: Decimal | None
    ventas: Decimal | None
    acos: Decimal | None
    margen: Decimal | None
    # Crudo (sin cuantizar); `None` si falta algun dato.
    exceso: Decimal | None


def mide(entrada: Entrada, entidad_id: str, pedido: Pedido | None, previo: Previo) -> Medida:
    anuncio = anuncio_de(entrada, entidad_id)
    dias = [] if anuncio is None else observados(anuncio.dias)
    cost = suma(dias, "cost")
    ventas = suma(dias, "total_amount")
    margen = entrada.margenes.get(entidad_id) if entrada.margen_disponible else None
    exceso = None
    if cost is not None and ventas is not None and margen is not None:
        exceso = cost - ventas * margen / Decimal(100)
    return Medida(entidad_id, anuncio, cost, ventas, acos_pct(cost, ventas), margen, exceso)


def evalua(entrada: Entrada, m: Medida) -> str | None:
    if not entrada.margen_disponible:
        return "margen_no_disponible"
    anuncio = m.anuncio
    if anuncio is None or anuncio.ad_status != "active":
        return "anuncio_no_activo"
    if m.cost is None or m.ventas is None:
        return "dato_faltante"
    if m.cost < GASTO_MIN_ACOS_ANUNCIO:
        return "gasto_bajo"
    if m.ventas <= 0:
        return "sin_ventas"
    if m.margen is None:
        return "margen_publicacion_no_disponible"
    if m.acos is None or m.acos <= m.margen:
        return "acos_bajo_margen"
    # Contraste con el API: un desfase > $1 MXN es atribucion tardia (> 7d) y
    # la decision se abstiene (jamas se caduca por esto).
    if anuncio.cost_30d_api is None or anuncio.total_amount_30d_api is None:
        return "sin_contraste_api"
    if abs(m.cost - anuncio.cost_30d_api) > TOLERANCIA_API:
        return "desfase_api_gasto"
    if abs(m.ventas - anuncio.total_amount_30d_api) > TOLERANCIA_API:
        return "desfase_api_ventas"
    if m.exceso < EXCESO_MIN_ACOS:
        return "exceso_bajo"
    return None


def _titulo(anuncio: Anuncio | None, entidad_id: str) -> str:
    nombre = (anuncio.titulo if anuncio is not None else None) or entidad_id
    return f"Revisar ACoS sobre margen: {nombre}"


def abre(entrada: Entrada, m: Medida) -> PropuestaNueva:
    anuncio = m.anuncio
    exceso = cuantiza(m.exceso)
    return PropuestaNueva(
        tipo="ajustar_acos_margen",
        nivel="item",
        entidad_id=m.entidad_id,
        titulo=_titulo(anuncio, m.entidad_id),
        accion_humana=_ACCION,
        resumen=(
            f"ACoS de {m.acos} % contra un margen de {m.margen} %: el exceso de gasto"
            f" es de ${exceso} MXN en 30 días."
        ),
        dinero_en_juego=exceso,
        snapshot_antes={
            "campaign_id": anuncio.campaign_id,
            "acos_30d": str(m.acos),
            "margen_pct": str(m.margen),
        },
        valores_sugeridos={},
        contexto={
            "cost_30d": str(m.cost),
            "ventas_30d": str(m.ventas),
            "exceso_mxn": str(exceso),
            "cost_30d_api": str(anuncio.cost_30d_api),
            "total_amount_30d_api": str(anuncio.total_amount_30d_api),
        },
    )


def refresca(entrada: Entrada, m: Medida) -> Tarjeta:
    exceso = None if m.exceso is None else cuantiza(m.exceso)
    anuncio = m.anuncio
    acos_texto = "sin ventas" if m.ventas == 0 else pct(m.acos)
    return Tarjeta(
        titulo=_titulo(anuncio, m.entidad_id),
        accion_humana=_ACCION,
        resumen=(
            f"Gasto en 30 días: {pesos(m.cost)}. ACoS: {acos_texto}. Margen: {pct(m.margen)}."
            f" Exceso de gasto: {pesos(exceso)}."
        ),
        dinero=exceso,
        contexto={
            "cost_30d": texto(m.cost),
            "ventas_30d": texto(m.ventas),
            "acos_30d": texto(m.acos),
            "margen_pct": texto(m.margen),
            "exceso_mxn": texto(exceso),
            "cost_30d_api": None if anuncio is None else texto(anuncio.cost_30d_api),
            "total_amount_30d_api": (
                None if anuncio is None else texto(anuncio.total_amount_30d_api)
            ),
        },
    )


def cierra(entrada: Entrada, abierta: PropuestaAbierta, previo: Previo) -> Observacion | None:
    medida = mide(entrada, abierta.entidad_id, None, previo)
    observacion = retirado(medida.anuncio)
    if observacion is not None:
        return observacion
    return cierra_si_no_se_cumple(entrada, medida, evalua)


REGLA = Regla(mide, evalua, abre, refresca, cierra)
