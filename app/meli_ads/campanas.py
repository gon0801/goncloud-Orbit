"""Campanas de MeLi Ads 01: que publicacion entra a que campana (100 % puro).

MELI CAMPANAS 01, bloques A y B. Unico dueno de "que publicacion entra a que
campana" (regla 1): la inclusion se muda aqui desde `politica.py`, con la
histeresis, el movimiento entre campanas y la prueba para publicaciones sin
ventas. Sin IO, sin reloj ni base: la lectura vive en `app.meli_ads.ciclo`.
Montos en `Decimal` (regla 4) y faltante en `None` (regla 3).

`Entrada.mapa = None` = clave `meli_campanas` ausente: inclusion como MELI ADS
01 (sin destino), sin movimientos ni pruebas, motivo `mapa_no_configurado`.
Mapa configurado e ilegible = `Entrada.mapa_disponible = False`: motivo
`mapa_no_disponible`, sin abrir ni cerrar nada que dependa del destino. Los
cierres observados viven en `app.meli_ads.campanas_cierre`, tambien puros.

Reglas (diseno, secciones 6 y 7): histeresis 40/36; una publicacion que no
corre se mueve en cuanto es elegible y una que corre como maximo cada 30 dias.
La prueba de publicaciones sin ventas (260 clics, 10 dias de maduracion, `$0`
confirmado contra el agregado 30d del API, una sola prueba por publicacion) vive
en `app.meli_ads.pruebas`; aqui solo se elige a quien aplica.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any, Literal

from app.config_rastro import antes

if TYPE_CHECKING:
    from app.meli_ads.politica import Anuncio, Campana, Entrada

CLAVE_MAPA = "meli_campanas"
GRUPOS = ("alto", "medio")
Grupo = Literal["alto", "medio"]
Accion = Literal[
    "activar_aqui", "mover_y_activar", "mover", "se_queda", "esperar", "prueba", "fuera"
]

# Numeros con procedencia (seccion 6; una sola fuente por numero). La logica de
# la prueba (gasto, cupo, inicios, cierre) vive en `app.meli_ads.pruebas`.
DIAS_ENTRE_MOVIMIENTOS = 30
TOPE_ANUNCIOS_CAMPANA = 30
HISTERESIS_SUBE = Decimal("40")
HISTERESIS_BAJA = Decimal("36")
ROAS_MIN = Decimal("1")
ROAS_MAX = Decimal("35")
STOCK_MIN_INCLUIR = 10
MARGEN_MIN_INCLUIR = Decimal("25")
TOPE_INCLUIR_ABIERTAS = 5
ANTI_PINGPONG_DIAS = 90
DIAS_COOLDOWN_DESCARTE = 30
DIAS_COOLDOWN_APLICADA = 14
CIERRE_DESCARTE = "descartada"
CIERRE_APLICADA = "aplicada_observada"
TIPOS_CAMPANA = ("mover_campana", "iniciar_prueba", "terminar_prueba")

# Motivos de abstencion que significan "no se pudo reevaluar" (dato faltante o
# desfase con el API). UNICO dueno (detalle 9 de MELI CAMPANAS 02): `politica`
# y `campanas_cierre` lo importan de aqui. Una propuesta abierta NO caduca por
# estos motivos (regla 3).
MOTIVOS_INDETERMINADOS = frozenset(
    {
        "margen_no_disponible",
        "margen_campana_no_disponible",
        "margen_publicacion_no_disponible",
        "catalogo_no_disponible",
        "ledger_no_disponible",
        "historial_no_disponible",
        "mapa_no_disponible",
        "gasto_referencia_no_disponible",
        "sin_confirmacion_api",
        "sin_contraste_api",
        "desfase_api_gasto",
        "desfase_api_ventas",
        "dato_faltante",
        "cobertura_insuficiente",
        "cobertura_margen_baja",
        "semana_incompleta",
    }
)


def _texto(valor: Decimal) -> str:
    return format(valor, "f")


def _q(valor: Decimal) -> Decimal:
    return valor.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)


def _decimal(valor: Any, campo: str) -> Decimal:
    if valor is None or isinstance(valor, bool):
        raise ValueError(f"{campo} debe ser un numero, llego {valor!r}")
    if isinstance(valor, Decimal):
        salida = valor
    elif isinstance(valor, int):
        salida = Decimal(valor)
    elif isinstance(valor, str):
        try:
            salida = Decimal(valor.strip())
        except (InvalidOperation, ArithmeticError):
            raise ValueError(f"{campo} no es un numero valido: {valor!r}") from None
    else:
        raise ValueError(f"{campo} debe ser texto o entero (nada de float): {valor!r}")
    if not salida.is_finite():
        raise ValueError(f"{campo} no es finito: {valor!r}")
    return salida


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


def construye_mapa(crudo: Mapping | None) -> Mapa:
    if not isinstance(crudo, Mapping):
        raise ValueError("meli_campanas debe ser un objeto con los grupos alto y medio")
    ids: dict[str, str] = {}
    roas: dict[str, Decimal] = {}
    for grupo in GRUPOS:
        bloque = crudo.get(grupo)
        if not isinstance(bloque, Mapping):
            raise ValueError(f"meli_campanas.{grupo} falta o no es un objeto")
        campaign_id = bloque.get("campaign_id")
        if not isinstance(campaign_id, str) or not campaign_id.strip():
            raise ValueError(f"meli_campanas.{grupo}.campaign_id esta vacio o ausente")
        valor = _decimal(bloque.get("roas"), f"meli_campanas.{grupo}.roas")
        if valor < ROAS_MIN or valor > ROAS_MAX:
            raise ValueError(
                f"meli_campanas.{grupo}.roas debe estar entre 1 y 35, llego {_texto(valor)}"
            )
        ids[grupo] = campaign_id.strip()
        roas[grupo] = valor
    if ids["alto"] == ids["medio"]:
        raise ValueError("meli_campanas: el mismo campaign_id no puede estar en los dos grupos")
    sube = _decimal(crudo.get("corte_sube", HISTERESIS_SUBE), "meli_campanas.corte_sube")
    baja = _decimal(crudo.get("corte_baja", HISTERESIS_BAJA), "meli_campanas.corte_baja")
    if baja >= sube:
        raise ValueError("meli_campanas: corte_baja debe ser menor que corte_sube")
    return Mapa(ids["alto"], ids["medio"], roas["alto"], roas["medio"], sube, baja)


def mapa_desde_settings(settings: Mapping | None) -> Mapa | None:
    if not isinstance(settings, Mapping):
        return None
    crudo = settings.get(CLAVE_MAPA)
    return None if crudo is None else construye_mapa(crudo)


def mapa_como_guardado(mapa: Mapa) -> dict[str, Any]:
    return {
        "alto": {"campaign_id": mapa.alto, "roas": _texto(mapa.roas_alto)},
        "medio": {"campaign_id": mapa.medio, "roas": _texto(mapa.roas_medio)},
        "corte_sube": _texto(mapa.corte_sube),
        "corte_baja": _texto(mapa.corte_baja),
    }


def aplica_mapa_en_config(nuevo: dict, cambios: list[str], crudo: Mapping | None) -> None:
    """MELI CAMPANAS 01: mapa de las dos campanas por margen (global) dentro de
    `config_version.settings`. `construye_mapa` valida (ValueError): grupos
    alto/medio, `campaign_id` no vacio ni repetido, ROAS entre 1 y 35 y
    `corte_baja < corte_sube`. Valores como string (regla 4)."""
    if crudo is None:
        return
    blob = mapa_como_guardado(construye_mapa(crudo))
    if nuevo.get(CLAVE_MAPA) != blob:
        previo = antes(nuevo.get(CLAVE_MAPA))
        cambios.append(
            f"campanas MeLi {previo} -> {blob['alto']['campaign_id']} (alto)"
            f" / {blob['medio']['campaign_id']} (medio)"
        )
        nuevo[CLAVE_MAPA] = blob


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


def _campana_de(entrada: Entrada, campaign_id: str | None) -> Campana | None:
    if campaign_id is None:
        return None
    return next((c for c in entrada.campanas if c.campaign_id == campaign_id), None)


def _nombre(entrada: Entrada, campaign_id: str | None) -> str:
    campana = _campana_de(entrada, campaign_id)
    return (campana.nombre if campana is not None and campana.nombre else campaign_id) or "?"


def _campana_actual(entrada: Entrada, anuncio: Anuncio, destino: Destino | None) -> str | None:
    """Nombre real de la campana donde corre el anuncio, si hay que moverlo.

    MELI CAMPANAS 02 (detalle 10): solo se guarda cuando las cuatro condiciones
    se cumplen: no es `idle`, su `campaign_id` existe y es distinto del destino,
    la campana esta en la foto y tiene nombre no vacio. Asi nunca se muestra el
    numero de una campana fantasma (`301621274`).
    """
    if destino is None or destino.campaign_id is None or anuncio.campaign_id is None:
        return None
    if anuncio.ad_status == "idle":
        return None
    if anuncio.campaign_id == destino.campaign_id:
        return None
    campana = _campana_de(entrada, anuncio.campaign_id)
    if campana is None:
        return None
    nombre = (campana.nombre or "").strip()
    return nombre or None


def _activa(entrada: Entrada, campaign_id: str | None) -> bool:
    campana = _campana_de(entrada, campaign_id)
    return campana is not None and campana.status == "active"


def anuncio_de(entrada: Entrada, item_id: str) -> Anuncio | None:
    return next((a for a in entrada.anuncios if a.item_id == item_id), None)


def en_cooldown(entrada: Entrada, tipo: str, nivel: str, entidad_id: str) -> bool:
    hoy = entrada.fecha_corte + dt.timedelta(days=1)
    for cierre in entrada.cierres_recientes:
        if (cierre.tipo, cierre.nivel, cierre.entidad_id) != (tipo, nivel, entidad_id):
            continue
        if cierre.estado == CIERRE_DESCARTE:
            if cierre.descartada_hasta is not None:
                if hoy <= cierre.descartada_hasta:
                    return True
            elif (hoy - cierre.cerrada_el).days < DIAS_COOLDOWN_DESCARTE:
                return True
        if (
            cierre.estado == CIERRE_APLICADA
            and (hoy - cierre.cerrada_el).days < DIAS_COOLDOWN_APLICADA
        ):
            return True
    return False


def requisitos(entrada: Entrada, anuncio: Anuncio) -> Requisitos:
    """Estado, catalogo, stock, margen y ordenes, con la precedencia de MELI ADS 01.
    Un requisito COMPROBADO como falso gana sobre un dato faltante, pero un
    rechazo solo es definitivo si viene de una fuente FRESCA: las fotos rancias
    de catalogo y margen no pueden cerrar una propuesta (matriz, filas 2 y 3).
    """
    indeterminado: str | None = None
    if not entrada.margen_disponible:
        indeterminado = "margen_no_disponible"
    elif not entrada.catalogo_disponible:
        indeterminado = "catalogo_no_disponible"
    elif not entrada.ledger_disponible:
        indeterminado = "ledger_no_disponible"
    if anuncio.ad_status not in ("paused", "idle", None):
        return Requisitos(None, None, indeterminado, "anuncio_no_detenido")
    margen: Decimal | None = None
    ordenes: int | None = None
    if entrada.catalogo_disponible:
        if anuncio.catalogo_estado is not None and anuncio.catalogo_estado != "active":
            return Requisitos(None, None, indeterminado, "catalogo_no_activo")
        if anuncio.catalogo_estado is None:
            indeterminado = indeterminado or "dato_faltante"
        if anuncio.stock is not None and anuncio.stock < STOCK_MIN_INCLUIR:
            return Requisitos(None, None, indeterminado, "stock_bajo")
        if anuncio.stock is None:
            indeterminado = indeterminado or "dato_faltante"
    if entrada.margen_disponible:
        margen = entrada.margenes.get(anuncio.item_id)
        if margen is not None and margen < MARGEN_MIN_INCLUIR:
            return Requisitos(None, None, indeterminado, "margen_bajo")
        if margen is None:
            indeterminado = indeterminado or "margen_publicacion_no_disponible"
    if entrada.ledger_disponible:
        ordenes = entrada.ordenes_90d.get(anuncio.item_id, 0)
    return Requisitos(margen, ordenes, indeterminado, None)


def _vencida(entrada: Entrada, item_id: str) -> bool:
    """Anti-ping-pong de 90 dias: pausada por fuga, margen o fin de prueba.

    MELI CAMPANAS 02 (detalle 2): `terminar_prueba` tambien cuenta como pausa,
    pero solo en `aplicada_observada`: un descarte no fue una pausa.
    """
    for cierre in entrada.cierres_recientes:
        if cierre.entidad_id != item_id:
            continue
        es_pausa = cierre.tipo in ("pausar_fuga_30d", "ajustar_acos_margen") or (
            cierre.tipo == "terminar_prueba" and cierre.estado == CIERRE_APLICADA
        )
        if not es_pausa:
            continue
        if (entrada.fecha_corte - cierre.cerrada_el).days < ANTI_PINGPONG_DIAS:
            return True
    return False


def _grupo_actual(mapa: Mapa, anuncio: Anuncio) -> Grupo | None:
    if anuncio.campaign_id == mapa.alto:
        return "alto"
    if anuncio.campaign_id == mapa.medio:
        return "medio"
    return None


def _grupo_objetivo(mapa: Mapa, anuncio: Anuncio, margen: Decimal) -> Grupo:
    """Histeresis: entre los dos cortes se queda; sin grupo entra por su margen."""
    actual = _grupo_actual(mapa, anuncio)
    if actual == "alto":
        return "medio" if margen < mapa.corte_baja else "alto"
    if actual == "medio":
        return "alto" if margen >= mapa.corte_sube else "medio"
    return "alto" if margen >= mapa.corte_sube else "medio"


def _espera_destino(entrada: Entrada, item_id: str, grupo: Grupo, target: str) -> Destino:
    """Espera cuando la campana destino no prueba que este activa.

    Si la campana destino EXISTE en la foto con `status` nulo, el motivo es
    `dato_faltante` (indeterminado): no se mueve ni se cierra nada (regla 3,
    misma ley que el detalle 12 para la campana actual). Si falta de la foto o
    esta pausada, queda `campana_destino_no_activa`, como manda la matriz.
    """
    campana = _campana_de(entrada, target)
    if campana is not None and campana.status is None:
        return Destino(item_id, grupo, target, "dato_faltante", "esperar")
    return Destino(item_id, grupo, target, "campana_destino_no_activa", "esperar")


def destino_de(entrada: Entrada, mapa: Mapa, anuncio: Anuncio) -> Destino:
    """Clasifica una publicacion: grupo, campana destino, motivo y accion."""
    item_id = anuncio.item_id
    if anuncio.ad_status == "active":
        campana_actual = _campana_de(entrada, anuncio.campaign_id)
        if campana_actual is None:
            return Destino(item_id, None, None, "campana_desconocida", "esperar")
        if campana_actual.status is None:
            # MELI CAMPANAS 02 (detalle 12): una campana sin estado no prueba
            # que el anuncio este detenido. La matriz pide esperar (dato
            # faltante = indeterminado: no se mueve ni se cierra nada).
            return Destino(item_id, None, None, "dato_faltante", "esperar")
        margen = entrada.margenes.get(item_id) if entrada.margen_disponible else None
        if margen is None:
            motivo = (
                "margen_no_disponible"
                if not entrada.margen_disponible
                else "margen_publicacion_no_disponible"
            )
            actual = _grupo_actual(mapa, anuncio)
            accion: Accion = "se_queda" if actual is not None else "esperar"
            return Destino(item_id, actual, anuncio.campaign_id, motivo, accion)
        grupo = _grupo_objetivo(mapa, anuncio, margen)
        target = mapa.campana_de(grupo)
        if anuncio.campaign_id == target:
            return Destino(item_id, grupo, target, "ya_en_campana", "se_queda")
        if not _activa(entrada, target):
            return _espera_destino(entrada, item_id, grupo, target)
        return Destino(item_id, grupo, target, "grupo_distinto", "mover")
    req = requisitos(entrada, anuncio)
    if req.rechazo is not None:
        accion = (
            "fuera"
            if req.rechazo in ("catalogo_no_activo", "stock_bajo", "margen_bajo")
            else "esperar"
        )
        return Destino(item_id, None, None, req.rechazo, accion)
    if req.indeterminado is not None:
        return Destino(item_id, None, None, req.indeterminado, "esperar")
    if req.margen is None or req.ordenes is None:
        return Destino(item_id, None, None, "dato_faltante", "esperar")
    grupo = _grupo_objetivo(mapa, anuncio, req.margen)
    target = mapa.campana_de(grupo)
    if not _activa(entrada, target):
        return _espera_destino(entrada, item_id, grupo, target)
    if req.ordenes >= 1:
        accion = "activar_aqui" if anuncio.campaign_id == target else "mover_y_activar"
        return Destino(item_id, grupo, target, "lista_para_activar", accion)
    return Destino(item_id, grupo, target, "sin_ventas_90d", "prueba")


def asignar(entrada: Entrada, mapa: Mapa) -> tuple[Destino, ...]:
    """Clasificacion pura de TODA la foto (seccion 7 del diseno)."""
    return tuple(destino_de(entrada, mapa, anuncio) for anuncio in entrada.anuncios)


def impacto_inclusion(entrada: Entrada, anuncio: Anuncio) -> Decimal:
    ordenes = entrada.ordenes_90d.get(anuncio.item_id) or 0
    contribucion = entrada.contribuciones_mxn.get(anuncio.item_id)
    if contribucion is not None:
        return contribucion * Decimal(ordenes)
    margen = entrada.margenes.get(anuncio.item_id) or Decimal(0)
    return margen * Decimal(ordenes)


def _propuesta(
    tipo: str,
    anuncio: Anuncio,
    *,
    titulo: str,
    accion_humana: str,
    resumen: str,
    dinero: Decimal | None,
    snapshot: Mapping[str, Any],
    valores: Mapping[str, Any],
    contexto: Mapping[str, Any],
) -> PropuestaNueva:
    return PropuestaNueva(
        tipo=tipo,
        nivel="item",
        entidad_id=anuncio.item_id,
        titulo=titulo,
        accion_humana=accion_humana,
        resumen=resumen,
        dinero_en_juego=dinero,
        snapshot_antes=snapshot,
        valores_sugeridos=valores,
        contexto=contexto,
    )


def incluir_publicacion(
    entrada: Entrada,
    anuncio: Anuncio,
    abiertas_incluir: int,
    *,
    destino: Destino | None = None,
) -> tuple[PropuestaNueva | None, str | None]:
    req = requisitos(entrada, anuncio)
    if req.rechazo is not None:
        return None, req.rechazo
    if req.ordenes is not None and req.ordenes < 1:
        return None, "sin_ventas_90d"
    if abiertas_incluir >= TOPE_INCLUIR_ABIERTAS:
        return None, "tope_abiertas"
    if _vencida(entrada, anuncio.item_id):
        return None, "anti_ping_pong"
    if req.indeterminado is not None:
        return None, req.indeterminado
    if req.margen is None or req.ordenes is None:
        return None, "dato_faltante"
    if destino is not None and not _activa(entrada, destino.campaign_id):
        return None, "campana_destino_no_activa"
    campana = None if destino is None else _nombre(entrada, destino.campaign_id)
    campana_actual = _campana_actual(entrada, anuncio, destino)
    accion_humana = "Activa esta publicación en Mercado Libre Ads"
    if campana_actual is not None:
        accion_humana = f"Muévela a la campaña {campana} y actívala en Mercado Libre Ads"
    contexto: dict[str, Any] = {
        "margen_pct": str(req.margen),
        "ordenes_90d": req.ordenes,
        "stock": anuncio.stock,
        "permalink": anuncio.permalink,
    }
    if campana_actual is not None:
        contexto["campana_actual"] = campana_actual
    valores: dict[str, Any] = {"ad_status": "active"}
    if destino is not None:
        contexto.update(
            {"campana_id": destino.campaign_id, "campana": campana, "grupo": destino.grupo}
        )
        valores["campaign_id"] = destino.campaign_id
        valores["grupo"] = destino.grupo
    resumen = (
        f"Publicación activa con stock {anuncio.stock} y margen {req.margen} %:"
        f" {req.ordenes} órdenes en 90 días y sin publicidad."
    )
    if campana is not None:
        resumen += f" Va a la campaña {campana}."
    return (
        _propuesta(
            "incluir_publicacion",
            anuncio,
            titulo=f"Activar publicación: {anuncio.titulo or anuncio.item_id}",
            accion_humana=accion_humana,
            resumen=resumen,
            dinero=None,
            snapshot={
                "ad_status": anuncio.ad_status,
                "catalogo_estado": anuncio.catalogo_estado,
                "stock": anuncio.stock,
            },
            valores=valores,
            contexto=contexto,
        ),
        None,
    )


def aplica_cupo_inclusion(
    candidatas: Sequence[tuple[Decimal, str, PropuestaNueva]], cupos: int
) -> tuple[list[PropuestaNueva], dict[str, str]]:
    """Ordena por impacto (pesos) y aplica el cupo de cinco abiertas."""
    ordenadas = sorted(candidatas, key=lambda fila: (-fila[0], fila[1]))
    limite = max(0, cupos)
    elegidas = [propuesta for _impacto, _item, propuesta in ordenadas[:limite]]
    fuera = {item_id: "tope_abiertas" for _impacto, item_id, _propuesta in ordenadas[limite:]}
    return elegidas, fuera


def movido_reciente(entrada: Entrada, item_id: str) -> bool:
    for cierre in entrada.cierres_recientes:
        if (cierre.tipo, cierre.nivel, cierre.entidad_id) != ("mover_campana", "item", item_id):
            continue
        if (
            cierre.estado == CIERRE_APLICADA
            and (entrada.fecha_corte - cierre.cerrada_el).days < DIAS_ENTRE_MOVIMIENTOS
        ):
            return True
    return False


def propuesta_mover(
    entrada: Entrada, anuncio: Anuncio, destino: Destino, margen: Decimal
) -> PropuestaNueva:
    campana = _nombre(entrada, destino.campaign_id)
    actual = _nombre(entrada, anuncio.campaign_id)
    return _propuesta(
        "mover_campana",
        anuncio,
        titulo=f"Cambiar de campaña: {anuncio.titulo or anuncio.item_id}",
        accion_humana=f"Mueve esta publicación a la campaña {campana} en Mercado Libre Ads",
        resumen=f"Corre en {actual} y su margen de {margen} % la pone en {campana}.",
        dinero=None,
        snapshot={
            "ad_status": anuncio.ad_status,
            "campaign_id": anuncio.campaign_id,
            "margen_pct": str(margen),
        },
        valores={"campaign_id": destino.campaign_id, "grupo": destino.grupo},
        contexto={
            "campana_actual": actual,
            "campana_destino": campana,
            "campana_id": destino.campaign_id,
            "grupo": destino.grupo,
            "margen_pct": str(margen),
        },
    )


def activos_en_campana(entrada: Entrada, campaign_id: str) -> int:
    return sum(
        1
        for anuncio in entrada.anuncios
        if anuncio.ad_status == "active" and anuncio.campaign_id == campaign_id
    )


def _sin_mapa(
    entrada: Entrada, abiertas: set[tuple[str, str, str]], incluir_abiertas: int
) -> tuple[list[PropuestaNueva], dict[str, str]]:
    motivos: dict[str, str] = {}
    candidatas: list[tuple[Decimal, str, PropuestaNueva]] = []
    for anuncio in entrada.anuncios:
        item_id = anuncio.item_id
        clave = ("incluir_publicacion", "item", item_id)
        if clave not in abiertas and not en_cooldown(entrada, *clave):
            propuesta, motivo = incluir_publicacion(entrada, anuncio, 0)
            if propuesta is not None:
                candidatas.append((impacto_inclusion(entrada, anuncio), item_id, propuesta))
            else:
                motivos[f"incluir_publicacion:{item_id}"] = motivo or "sin_propuesta"
        for tipo in TIPOS_CAMPANA:
            motivos[f"{tipo}:{item_id}"] = "mapa_no_configurado"
    elegidas, fuera = aplica_cupo_inclusion(
        candidatas, max(0, TOPE_INCLUIR_ABIERTAS - incluir_abiertas)
    )
    for _impacto, item_id, _propuesta in candidatas:
        motivos.pop(f"incluir_publicacion:{item_id}", None)
    for item_id, motivo in fuera.items():
        motivos[f"incluir_publicacion:{item_id}"] = motivo
    return elegidas, motivos


def _mapa_ilegible(entrada: Entrada) -> dict[str, str]:
    motivos: dict[str, str] = {}
    for anuncio in entrada.anuncios:
        for tipo in TIPOS_CAMPANA + ("incluir_publicacion",):
            motivos[f"{tipo}:{anuncio.item_id}"] = "mapa_no_disponible"
    return motivos


def _reglas_anuncio(
    entrada: Entrada,
    anuncio: Anuncio,
    destino: Destino,
    abiertas: set[tuple[str, str, str]],
    fechas_prueba: Mapping[str, dt.date],
    margen: Decimal | None,
    propuestas: list[PropuestaNueva],
    candidatas_incluir: list[tuple[Decimal, str, PropuestaNueva]],
    candidatas_prueba: list[tuple[Decimal, str, PropuestaNueva, str]],
    motivos: dict[str, str],
) -> None:
    """Inclusion, movimiento y prueba de UNA publicacion (motivos incluidos)."""
    from app.meli_ads import pruebas

    item_id = anuncio.item_id
    clave = ("incluir_publicacion", "item", item_id)
    if destino.accion in ("activar_aqui", "mover_y_activar"):
        if clave in abiertas:
            motivos[f"incluir_publicacion:{item_id}"] = "abierta"
        elif en_cooldown(entrada, *clave):
            motivos[f"incluir_publicacion:{item_id}"] = "cooldown"
        else:
            propuesta, motivo = incluir_publicacion(entrada, anuncio, 0, destino=destino)
            if propuesta is not None:
                candidatas_incluir.append((impacto_inclusion(entrada, anuncio), item_id, propuesta))
            else:
                motivos[f"incluir_publicacion:{item_id}"] = motivo or "sin_propuesta"
    else:
        motivo = "anuncio_no_detenido" if anuncio.ad_status == "active" else destino.motivo
        motivos[f"incluir_publicacion:{item_id}"] = motivo
    clave_mover = ("mover_campana", "item", item_id)
    if destino.accion != "mover":
        motivos[f"mover_campana:{item_id}"] = destino.motivo
    elif clave_mover in abiertas:
        motivos[f"mover_campana:{item_id}"] = "abierta"
    elif movido_reciente(entrada, item_id):
        motivos[f"mover_campana:{item_id}"] = "movido_recientemente"
    elif en_cooldown(entrada, *clave_mover):
        motivos[f"mover_campana:{item_id}"] = "cooldown"
    elif margen is None:
        motivos[f"mover_campana:{item_id}"] = "margen_no_disponible"
    else:
        propuestas.append(propuesta_mover(entrada, anuncio, destino, margen))
    clave_prueba = ("iniciar_prueba", "item", item_id)
    if not entrada.historial_disponible:
        # Detalle 7: sin historial legible la regla se abstiene y ninguna
        # abierta de prueba se cierra.
        motivos[f"iniciar_prueba:{item_id}"] = "historial_no_disponible"
    elif destino.accion != "prueba":
        motivo = "prueba_ya_hecha" if item_id in fechas_prueba else destino.motivo
        motivos[f"iniciar_prueba:{item_id}"] = motivo
    elif clave_prueba in abiertas:
        motivos[f"iniciar_prueba:{item_id}"] = "abierta"
    elif item_id in fechas_prueba:
        motivos[f"iniciar_prueba:{item_id}"] = "prueba_ya_hecha"
    elif _vencida(entrada, item_id):  # las "demas condiciones" incluyen los 90 dias
        motivos[f"iniciar_prueba:{item_id}"] = "anti_ping_pong"
    elif en_cooldown(entrada, *clave_prueba):
        motivos[f"iniciar_prueba:{item_id}"] = "cooldown"
    elif margen is None:
        motivos[f"iniciar_prueba:{item_id}"] = "margen_no_disponible"
    else:
        gasto = pruebas.gasto_referencia(entrada)
        if gasto is None:
            motivos[f"iniciar_prueba:{item_id}"] = "gasto_referencia_no_disponible"
        else:
            candidatas_prueba.append(
                (
                    pruebas.contribucion_prueba(entrada, anuncio),
                    item_id,
                    pruebas.propuesta_prueba(entrada, anuncio, destino, margen, gasto),
                    destino.campaign_id or "",
                )
            )


def _con_mapa(
    entrada: Entrada,
    mapa: Mapa,
    abiertas: set[tuple[str, str, str]],
    incluir_abiertas: int,
    pruebas_abiertas: int,
    en_prueba: frozenset[str],
    fechas_prueba: Mapping[str, dt.date],
) -> tuple[list[PropuestaNueva], dict[str, str]]:
    """Reglas con el mapa vigente: inclusion, movimiento y pruebas."""
    from app.meli_ads import pruebas

    propuestas: list[PropuestaNueva] = []
    motivos: dict[str, str] = {}
    candidatas_incluir: list[tuple[Decimal, str, PropuestaNueva]] = []
    candidatas_prueba: list[tuple[Decimal, str, PropuestaNueva, str]] = []
    # MELI CAMPANAS 02 (detalle 5, diseno 6.5): si el grupo alto pasa de 30
    # anuncios activos se anota la senal de estructura, sin abrir propuesta ni
    # aviso. `/cortes` y `evaluacion_como_json` la aceptan como una clave mas.
    if activos_en_campana(entrada, mapa.alto) > TOPE_ANUNCIOS_CAMPANA:
        motivos[f"senal_estructura:{mapa.alto}"] = "grupo_alto_mas_de_30"
    destinos = {destino.item_id: destino for destino in asignar(entrada, mapa)}
    for anuncio in entrada.anuncios:
        _reglas_anuncio(
            entrada,
            anuncio,
            destinos[anuncio.item_id],
            abiertas,
            fechas_prueba,
            entrada.margenes.get(anuncio.item_id),
            propuestas,
            candidatas_incluir,
            candidatas_prueba,
            motivos,
        )
    elegidas, fuera = aplica_cupo_inclusion(
        candidatas_incluir, max(0, TOPE_INCLUIR_ABIERTAS - incluir_abiertas)
    )
    propuestas.extend(elegidas)
    for _impacto, item_id, _propuesta in candidatas_incluir:
        motivos.pop(f"incluir_publicacion:{item_id}", None)
    for item_id, motivo in fuera.items():
        motivos[f"incluir_publicacion:{item_id}"] = motivo
    pruebas_elegidas, motivos_prueba = pruebas.selecciona_pruebas(
        entrada, candidatas_prueba, pruebas_abiertas
    )
    propuestas.extend(pruebas_elegidas)
    motivos.update(motivos_prueba)
    for item_id in sorted(en_prueba):
        clave = ("terminar_prueba", "item", item_id)
        anuncio = anuncio_de(entrada, item_id)
        if clave in abiertas:
            motivos[f"terminar_prueba:{item_id}"] = "abierta"
        elif en_cooldown(entrada, *clave):
            motivos[f"terminar_prueba:{item_id}"] = "cooldown"
        elif anuncio is None or anuncio.ad_status != "active":
            motivos[f"terminar_prueba:{item_id}"] = "anuncio_no_activo"
        else:
            evaluacion = pruebas.evalua_terminar(entrada, anuncio)
            if evaluacion.propone:
                propuestas.append(pruebas.propuesta_terminar(entrada, anuncio, evaluacion))
            else:
                motivos[f"terminar_prueba:{item_id}"] = evaluacion.motivo
    return propuestas, motivos


def reglas(
    entrada: Entrada,
    abiertas: set[tuple[str, str, str]],
    incluir_abiertas: int,
    pruebas_abiertas: int,
) -> tuple[list[PropuestaNueva], dict[str, str]]:
    """Propuestas de campana y motivos, segun el mapa vigente."""
    from app.meli_ads import pruebas

    if not entrada.mapa_disponible:
        return [], _mapa_ilegible(entrada)
    if entrada.mapa is None:
        return _sin_mapa(entrada, abiertas, incluir_abiertas)
    return _con_mapa(
        entrada,
        entrada.mapa,
        abiertas,
        incluir_abiertas,
        pruebas_abiertas,
        pruebas.items_en_prueba(entrada),
        pruebas.inicios_prueba(entrada.historial_pruebas),
    )
