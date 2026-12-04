"""Pruebas de publicaciones sin ventas de MeLi Ads (100 % puro).

MELI CAMPANAS 01 y MELI CAMPANAS 02. Unico dueno de la prueba de una
publicacion sin ventas (diseno, seccion 6): gasto de referencia, presupuesto
sin gastar, cupo, inicios, cierre por clics y proteccion de la fuga. Sin IO,
sin reloj ni base: la lectura vive en `app.meli_ads.ciclo`. Montos en `Decimal`
(regla 4) y faltante en `None` (regla 3).

`Entrada.mapa = None` (clave ausente) no tiene `terminar_prueba`, asi que la
fuga vuelve a ser la salida (`protegidas_por_prueba` devuelve un conjunto
vacio). Con el mapa ilegible la prueba sigue protegiendo: `items_en_prueba` no
usa el mapa. Si el historial no se pudo leer, `protegidas_por_prueba` devuelve
`None` y las reglas de prueba se abstienen.
"""

from __future__ import annotations

import datetime as dt
import statistics
from collections.abc import Sequence
from decimal import Decimal
from typing import TYPE_CHECKING

from app.meli_ads import campanas

if TYPE_CHECKING:
    from app.meli_ads.politica import Anuncio, Entrada

# Numeros con procedencia (seccion 6; una sola fuente por numero). 260 clics:
# lo que necesita una publicacion que convierte como la mediana de las que ya
# venden (1 venta cada 86 clics) para vender al menos una vez con 95 % de
# probabilidad (`docs/evidencia/meli-campanas-01/prueba.out.txt`).
CLICS_PRUEBA = 260
DIAS_PRUEBA = 10  # regla 6: 10 dias cerrados, el dia en curso descartado
DIAS_REFERENCIA_GASTO = 60
DIAS_GASTO_SIN_USAR = 7
# MELI CAMPANAS 02 (detalle 4): una prueba que empezo hace menos de 7 dias
# todavia no aparece completa en el promedio de gasto, asi que su lugar se
# descuenta aparte del presupuesto libre.
DIAS_PRUEBAS_RECIENTES = 7
MAX_PRUEBAS_ABIERTAS = 3


def gasto_referencia(entrada: Entrada) -> Decimal | None:
    costes = [
        dia.cost
        for anuncio in entrada.anuncios
        for dia in anuncio.dias_60
        if dia.prints is not None and dia.prints > 0 and dia.cost is not None
    ]
    if not costes:
        return None
    mediana = statistics.median(costes)
    return None if mediana <= 0 else mediana


def presupuesto_sin_gastar(entrada: Entrada) -> Decimal | None:
    """Presupuesto libre por campana activa, promediado sobre sus dias observados.

    MELI CAMPANAS 02 (detalle 4): cada campana aporta
    `budget - gasto de los dias observados / numero de dias observados`, dentro
    de los 7 dias cerrados. Una campana sin un solo dia observado aporta 0 (se
    asume que gasta todo su presupuesto): antes se dividia entre 7 aunque
    faltara un dia. Sin campanas activas, o con un `budget` nulo, vale `None`.
    """
    activas = [campana for campana in entrada.campanas if campana.status == "active"]
    if not activas or any(campana.budget is None for campana in activas):
        return None
    desde = entrada.fecha_corte - dt.timedelta(days=DIAS_GASTO_SIN_USAR - 1)
    libre = Decimal(0)
    for campana in activas:
        gastos = [
            dia.cost
            for dia in campana.dias
            if desde <= dia.fecha <= entrada.fecha_corte and dia.cost is not None
        ]
        if not gastos:
            continue
        presupuesto = campana.budget
        if presupuesto is None:  # el any() de arriba ya lo descarto; narrow
            continue
        gasto_promedio = sum(gastos, Decimal(0)) / Decimal(len(gastos))
        libre += presupuesto - gasto_promedio
    return libre


def cupo_pruebas(
    entrada: Entrada, prueba_abiertas: int, gasto_ref: Decimal | None
) -> tuple[int | None, str | None]:
    if gasto_ref is None or gasto_ref <= 0:
        return None, "gasto_referencia_no_disponible"
    libre = presupuesto_sin_gastar(entrada)
    if libre is None:
        return None, "dato_faltante"
    por_presupuesto = 0 if libre <= 0 else int(libre // gasto_ref)
    # Una prueba abierta ya reclama su lugar del presupuesto (aun no gasta) y
    # una que empezo hace menos de 7 dias todavia no se refleja completa en el
    # promedio de gasto: las dos se descuentan (detalle 4).
    recientes = _pruebas_recientes(entrada)
    cupos = max(0, min(MAX_PRUEBAS_ABIERTAS, por_presupuesto) - prueba_abiertas - recientes)
    return cupos, None if cupos > 0 else "sin_presupuesto_libre"


def _pruebas_recientes(entrada: Entrada) -> int:
    iniciadas = inicios_prueba(entrada.historial_pruebas)
    en_prueba = items_en_prueba(entrada)
    return sum(
        1
        for item_id, inicio in iniciadas.items()
        if item_id in en_prueba and (entrada.fecha_corte - inicio).days < DIAS_PRUEBAS_RECIENTES
    )


def contribucion_prueba(entrada: Entrada, anuncio: Anuncio) -> Decimal:
    contribucion = entrada.contribuciones_mxn.get(anuncio.item_id)
    if contribucion is not None:
        return contribucion
    return entrada.margenes.get(anuncio.item_id) or Decimal(0)


def propuesta_prueba(
    entrada: Entrada,
    anuncio: Anuncio,
    destino: campanas.Destino,
    margen: Decimal,
    gasto_ref: Decimal,
) -> campanas.PropuestaNueva:
    campana = campanas._nombre(entrada, destino.campaign_id)
    return campanas._propuesta(
        "iniciar_prueba",
        anuncio,
        titulo=f"Probar publicacion sin ventas: {anuncio.titulo or anuncio.item_id}",
        accion_humana=f"Activa esta publicacion en la campana {campana} en Mercado Libre Ads",
        resumen=(
            f"No vendio en 90 dias, tiene stock {anuncio.stock} y margen {margen} %:"
            " hay presupuesto sin usar."
        ),
        dinero=campanas._q(gasto_ref),
        snapshot={
            "ad_status": anuncio.ad_status,
            "campaign_id": anuncio.campaign_id,
            "catalogo_estado": anuncio.catalogo_estado,
            "stock": anuncio.stock,
        },
        valores={
            "ad_status": "active",
            "campaign_id": destino.campaign_id,
            "grupo": destino.grupo,
        },
        contexto={
            "margen_pct": str(margen),
            "stock": anuncio.stock,
            "contribucion_mxn": campanas._texto(contribucion_prueba(entrada, anuncio)),
            "gasto_referencia_dia": campanas._texto(gasto_ref),
            "campana_id": destino.campaign_id,
            "campana": campana,
            "grupo": destino.grupo,
            "permalink": anuncio.permalink,
        },
    )


def inicios_prueba(historial: Sequence[campanas.PruebaHistorial]) -> dict[str, dt.date]:
    """UNICO calculo del inicio observado de una prueba (detalle 9).

    Es el `iniciar_prueba` en `aplicada_observada` mas antiguo de cada
    publicacion. `ciclo.py` y las reglas de prueba lo comparten: una sola
    fuente por dato.
    """
    inicios: dict[str, dt.date] = {}
    for fila in historial:
        if (
            fila.tipo != "iniciar_prueba"
            or fila.estado != campanas.CIERRE_APLICADA
            or fila.dia is None
        ):
            continue
        previo = inicios.get(fila.entidad_id)
        if previo is None or fila.dia < previo:
            inicios[fila.entidad_id] = fila.dia
    return inicios


def _vendio(entrada: Entrada, anuncio: Anuncio, *, desde: bool = False) -> bool:
    if (entrada.ordenes_90d.get(anuncio.item_id) or 0) > 0:
        return True
    dias = anuncio.dias_prueba if desde else anuncio.dias
    for dia in dias:
        if dia.total_amount is not None and dia.total_amount > 0:
            return True
    return anuncio.total_amount_30d_api is not None and anuncio.total_amount_30d_api > 0


def items_en_prueba(entrada: Entrada) -> frozenset[str]:
    iniciadas = inicios_prueba(entrada.historial_pruebas)
    terminadas = {
        fila.entidad_id
        for fila in entrada.historial_pruebas
        if fila.tipo == "terminar_prueba" and fila.estado == campanas.CIERRE_APLICADA
    }
    en_prueba: set[str] = set()
    for item_id in iniciadas:
        anuncio = campanas.anuncio_de(entrada, item_id)
        if item_id in terminadas:
            continue
        if anuncio is not None and _vendio(entrada, anuncio, desde=True):
            continue
        en_prueba.add(item_id)
    return frozenset(en_prueba)


def protegidas_por_prueba(entrada: Entrada) -> frozenset[str] | None:
    """Publicaciones protegidas de la fuga por estar en prueba (detalle 6).

    Una sola regla para abrir y para cerrar:
    - `None` si el historial no se pudo leer (detalle 7): las reglas de prueba
      y la fuga se abstienen.
    - `frozenset()` solo si el mapa no esta configurado (`mapa is None` y
      `mapa_disponible`): sin mapa no existe `terminar_prueba`, asi que la fuga
      vuelve a ser la salida.
    - En los demas casos, `items_en_prueba`, tambien con el mapa ilegible: la
      prueba en curso sigue protegida aunque el mapa falle.
    """
    if not entrada.historial_disponible:
        return None
    if entrada.mapa is None and entrada.mapa_disponible:
        return frozenset()
    return items_en_prueba(entrada)


def evalua_terminar(entrada: Entrada, anuncio: Anuncio) -> campanas.EvaluacionTerminar:
    if not entrada.ledger_disponible:
        return campanas.EvaluacionTerminar(None, "ledger_no_disponible")
    inicio = inicios_prueba(entrada.historial_pruebas).get(anuncio.item_id)
    if inicio is None:
        return campanas.EvaluacionTerminar(None, "historial_no_disponible")
    filas = anuncio.dias_prueba
    if any(fila.clicks is None or fila.cost is None for fila in filas):
        return campanas.EvaluacionTerminar(None, "historial_no_disponible")
    clics = sum((fila.clicks or 0 for fila in filas), 0)
    cost = sum((fila.cost for fila in filas if fila.cost is not None), Decimal(0))
    if _vendio(entrada, anuncio, desde=True):
        return campanas.EvaluacionTerminar(False, "vendio", clics, campanas._q(cost))
    if clics < CLICS_PRUEBA:
        return campanas.EvaluacionTerminar(False, "pocos_clics", clics, campanas._q(cost))
    if (entrada.fecha_corte - inicio).days + 1 < DIAS_PRUEBA:
        return campanas.EvaluacionTerminar(False, "prueba_joven", clics, campanas._q(cost))
    if anuncio.total_amount_30d_api is None:
        return campanas.EvaluacionTerminar(None, "sin_confirmacion_api", clics, campanas._q(cost))
    if anuncio.total_amount_30d_api > 0:
        return campanas.EvaluacionTerminar(False, "vendio", clics, campanas._q(cost))
    return campanas.EvaluacionTerminar(True, "clics_sin_venta", clics, campanas._q(cost))


def propuesta_terminar(
    entrada: Entrada, anuncio: Anuncio, evaluacion: campanas.EvaluacionTerminar
) -> campanas.PropuestaNueva:
    inicio = inicios_prueba(entrada.historial_pruebas).get(anuncio.item_id)
    return campanas._propuesta(
        "terminar_prueba",
        anuncio,
        titulo=f"Terminar prueba sin ventas: {anuncio.titulo or anuncio.item_id}",
        accion_humana="Pausa este anuncio en Mercado Libre Ads",
        resumen=f"Recibio {evaluacion.clics} clics desde el inicio de la prueba y no vendio.",
        dinero=evaluacion.cost,
        snapshot={"ad_status": anuncio.ad_status, "campaign_id": anuncio.campaign_id},
        valores={"ad_status": "paused"},
        contexto={
            "clics_prueba": evaluacion.clics,
            "cost_prueba": None if evaluacion.cost is None else str(evaluacion.cost),
            "iniciada_el": None if inicio is None else inicio.isoformat(),
            "campana": campanas._nombre(entrada, anuncio.campaign_id),
            "campana_id": anuncio.campaign_id,
        },
    )


def selecciona_pruebas(
    entrada: Entrada,
    candidatas: Sequence[tuple[Decimal, str, campanas.PropuestaNueva, str]],
    pruebas_abiertas: int,
) -> tuple[list[campanas.PropuestaNueva], dict[str, str]]:
    """Elige las pruebas nuevas segun el cupo de presupuesto y el tope por campana."""
    motivos: dict[str, str] = {}
    gasto_ref = gasto_referencia(entrada)
    cupos, motivo_cupo = cupo_pruebas(entrada, pruebas_abiertas, gasto_ref)
    elegidas: list[campanas.PropuestaNueva] = []
    if not candidatas:
        return elegidas, motivos
    if cupos is None:
        for _contrib, item_id, _propuesta, _campana in candidatas:
            motivos[f"iniciar_prueba:{item_id}"] = motivo_cupo or "dato_faltante"
        return elegidas, motivos
    usados: dict[str, int] = {}
    for _contrib, item_id, propuesta, campaign_id in sorted(
        candidatas, key=lambda fila: (-fila[0], fila[1])
    ):
        clave = f"iniciar_prueba:{item_id}"
        if cupos <= 0:
            motivos[clave] = "sin_presupuesto_libre"
            continue
        activos = campanas.activos_en_campana(entrada, campaign_id) + usados.get(campaign_id, 0)
        if activos >= campanas.TOPE_ANUNCIOS_CAMPANA:
            motivos[clave] = "tope_campana"
            continue
        motivos.pop(clave, None)
        elegidas.append(propuesta)
        usados[campaign_id] = usados.get(campaign_id, 0) + 1
        cupos -= 1
    return elegidas, motivos
