"""API del motor de precios (REPRICING 01 A.6, REPRICING 02 0.a).

`/api/dashboard/precios` y el bloque precios de `/salud` viven aqui desde
REPRICING 02 0.a; `app/api_dashboard.py` reexporta los nombres que usan sus
pruebas. El resto del dashboard no cambia.
"""

from __future__ import annotations

import datetime as dt
import logging

import psycopg.errors
from fastapi import APIRouter, HTTPException

from app.api import ConexionLectura
from app.api_common import _dec_str
from app.estimacion_reader import (
    MOTIVOS_SIN_NOTICIA,
    MargenVigente,
    leer_margenes_vigentes,
)
from app.etiquetas import etiqueta
from app.formato import dinero
from app.optimizer.bid import PLATAFORMAS_MONEDA
from app.precio import cobertura as cobertura_precio
from app.precio import fuentes as fuentes_precio
from app.precio.compuerta import modo_efectivo
from app.precio_avisos_texto import validar_precio_aviso_dias
from app.redaction import scrub

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/dashboard", tags=["dashboard"])

_SQL_DECISIONES_PRECIO_HOY = """
SELECT resultado, count(*)
  FROM precio_decision
 WHERE platform = %s::platform
   AND decision_date = %s
 GROUP BY resultado
 ORDER BY resultado
"""

_SQL_HUERFANAS_PRECIO = """
SELECT count(*)
  FROM precio_cambio
 WHERE platform = %s::platform
   AND estado = 'pendiente'
   AND NOT es_reversa
"""

_SQL_DETALLE_DECISIONES_HOY = """
SELECT d.id, d.listing_id, l.seller_sku, d.resultado, d.mode, d.motivo,
       d.m_actual, d.goal, d.p_actual, d.p_actual_currency,
       d.p_objetivo, d.p_objetivo_currency, d.p_aplicado, d.canal
  FROM precio_decision d
  JOIN listing l ON l.id = d.listing_id AND l.platform = d.platform
 WHERE d.platform = %s::platform
   AND d.decision_date = %s
 ORDER BY l.seller_sku
"""

_SQL_CAMBIOS_DE_DECISIONES = """
SELECT decision_id, precio_antes, precio_antes_currency, precio_despues,
       precio_despues_currency, aplicado, estado,
       COALESCE((enviado_at AT TIME ZONE 'UTC')::date,
                (created_at AT TIME ZONE 'UTC')::date) AS fecha
  FROM precio_cambio
 WHERE decision_id = ANY(%s) AND NOT es_reversa
 ORDER BY id DESC
"""

_SQL_GOAL_VIGENTE = """
SELECT g.listing_id, l.seller_sku, g.margen_goal_pct, g.mode
  FROM precio_goal g
  JOIN listing l ON l.id = g.listing_id AND l.platform = g.platform
 WHERE g.platform = %s::platform
   AND g.valid_from <= %s AND (g.valid_to IS NULL OR g.valid_to > %s)
 ORDER BY l.seller_sku
"""

# ARREGLOS 05 (punto 1): el ultimo cambio de la publicacion es el ultimo
# REAL (`aplicado`), reversa incluida (una reversa movio el precio de
# verdad); lo simulado (`aplicado = false`: el virtual de shadow) se lista
# aparte y la pantalla dice que no se aplico.
_SQL_ULTIMOS_CAMBIOS = """
SELECT listing_id, precio_antes, precio_antes_currency, precio_despues,
       precio_despues_currency, estado, aplicado, es_reversa,
       COALESCE((enviado_at AT TIME ZONE 'UTC')::date,
                (created_at AT TIME ZONE 'UTC')::date) AS fecha
  FROM precio_cambio
 WHERE platform = %s::platform AND listing_id = ANY(%s)
 ORDER BY id DESC
"""

_SQL_RACHA_RECIENTE = """
SELECT d.listing_id, l.seller_sku, d.decision_date, d.resultado, d.motivo,
       d.p_actual, d.p_actual_currency
  FROM precio_decision d
  JOIN listing l ON l.id = d.listing_id AND l.platform = d.platform
 WHERE d.platform = %s::platform
   AND d.decision_date BETWEEN %s AND %s
 ORDER BY l.seller_sku, d.decision_date DESC
"""

# Estados del cambio que prueban PATCH aceptado (B2): `pendiente` aun no
# sale y `error` no movio el precio, aunque el cambio sea real.
_ESTADOS_PRECIO_MOVIERON = ("enviado", "confirmado", "no_confirmado")

# Tope de historia que recorre el bloque (e) (B4): la racha real se cuenta
# dia por dia hacia atras desde hoy y se corta aqui (el umbral de dias
# cabe siempre: su cota es 1-14).
_TOPE_RACHA_DIVERGENTE = 30

_ERROR_SIN_0039 = "el motor de precios todavía no está instalado en esta base"


class _SinEsquemaPrecio(Exception):
    """La 0039 no esta aplicada: el probe no vio tablas `precio_*`."""


def _hay_esquema_precio(conn: ConexionLectura) -> bool:
    """Probe de cero filas: True si `precio_decision` existe (la conexion de
    lectura corre en autocommit: el fallo no envenena lo que sigue)."""
    try:
        conn.execute("SELECT 1 FROM precio_decision LIMIT 0")
    except psycopg.errors.UndefinedTable:
        return False
    return True


def _decisiones_precio_hoy(conn: ConexionLectura, plataforma: str, hoy: dt.date) -> dict[str, int]:
    """{resultado: conteo} de precio_decision del dia (grano exacto del
    UNIQUE (listing, platform, decision_date): una fila por publicacion)."""
    return {
        fila[0]: fila[1]
        for fila in conn.execute(_SQL_DECISIONES_PRECIO_HOY, (plataforma, hoy)).fetchall()
    }


def _huerfanas_precio(conn: ConexionLectura, plataforma: str) -> int:
    """Cambios pendientes no-reversa (las huerfanas que la corrida cierra a
    `error`: espejo del WHERE de cerrar_huerfanas en corrida.py)."""
    return int(conn.execute(_SQL_HUERFANAS_PRECIO, (plataforma,)).fetchone()[0])


_SQL_MEDICION_CORRIDA = (
    "SELECT canal::text, medidas, nuevas FROM precio_compuerta_medicion"
    " WHERE corrida_id = %s ORDER BY canal"
)


def _seguridad_precio(conn: ConexionLectura, plataforma: str, hoy: dt.date) -> dict:
    """`EstadoSeguridad` serializado para /precios (JSON + HTML): modos,
    ultima corrida, retenciones abiertas del dia y corrida liberable.

    CLARIDAD 01 E.5: la ultima corrida trae su medicion de la compuerta
    (`medidas` y `nuevas` por canal: miden el dia completo) y las decisiones
    de su dia, porque una corrida que repite el dia guarda 0 decisiones."""
    estado = fuentes_precio.leer_seguridad(conn, plataforma, hoy=hoy)
    ultima = estado.ultima_corrida
    efectivos = (
        {
            universo: _modo_mostrado(modo, estado.modo_global)
            for universo, modo in estado.modo_universo.items()
        }
        if estado.modo_universo is not None
        else None
    )
    return {
        "modo_global": estado.modo_global,
        "modo_universo": (dict(estado.modo_universo) if estado.modo_universo is not None else None),
        # ARREGLOS 05 (punto 2): lo que la pantalla puede afirmar. Con el
        # global en shadow, ningun universo se anuncia «En vivo».
        "modo_universo_efectivo": efectivos,
        "ultima_corrida": (
            None
            if ultima is None
            else {
                "corrida_id": ultima.corrida_id,
                "fecha": ultima.fecha.isoformat(),
                "estado": ultima.estado,
                "decisiones": ultima.decisiones,
                "movidas": ultima.movidas,
                "retenidas": ultima.retenidas,
                "errores": ultima.errores,
                "decisiones_dia": sum(
                    _decisiones_precio_hoy(conn, plataforma, ultima.fecha).values()
                ),
                "medicion": [
                    {"canal": canal, "medidas": medidas, "nuevas": nuevas}
                    for canal, medidas, nuevas in conn.execute(
                        _SQL_MEDICION_CORRIDA, (ultima.corrida_id,)
                    ).fetchall()
                ],
            }
        ),
        "retenciones_abiertas": {
            canal: {
                "causa": retenida.causa,
                "medidas": retenida.medidas,
                "nuevas": retenida.nuevas,
                "insumo": retenida.insumo,
                "detalle": retenida.detalle,
            }
            for canal, retenida in estado.retenciones_abiertas.items()
        },
        "liberable_corrida_id": estado.liberable_corrida_id,
        "cohorte": None,
    }


def _recuadro_precio(
    conn: ConexionLectura, plataforma: str, hoy: dt.date
) -> tuple[cobertura_precio.Recuadro, frozenset[str]]:
    """Recuadro S10 (la ecuacion cuadra: cobertura.cuadra_exact) y los SKU
    del catalogo en vivo con que se armo. La clave de dias la lee fuentes.py
    de la config (este modulo no conoce claves)."""
    from app import precio_mercados as mercados

    settings = fuentes_precio.config_vigente_settings(conn)
    max_dias = fuentes_precio.max_dias_desde_settings(settings)
    with mercados.abrir(plataforma) as vitrina:
        filas = fuentes_precio.leer_publicaciones(conn, vitrina, hoy=hoy)
    rec = cobertura_precio.armar_recuadro(
        filas,
        platform=plataforma,
        max_dias=max_dias,
        universos=fuentes_precio.universos_encendidos(conn),
    )
    return rec, frozenset(fila.seller_sku for fila in filas)


def _cobertura_dict(rec: cobertura_precio.Recuadro) -> dict:
    """Recuadro serializado; el dinero sale como string (regla 4)."""
    return {
        "activas": rec.activas,
        "evaluadas": rec.evaluadas,
        "no_evaluadas": [{"motivo": motivo, "count": n} for motivo, n in rec.no_evaluadas],
        "sin_goal": [
            {
                "sku": detalle.sku,
                "precio": _dec_str(detalle.precio),
                "moneda": detalle.moneda,
                "canal": detalle.canal,
            }
            for detalle in rec.sin_goal
        ],
        "fuera_de_alcance": [{"fase": fase, "count": n} for fase, n in rec.fuera_de_alcance],
        "avisos": list(rec.avisos),
    }


def _dinero_2(valor) -> str | None:
    """Dinero para la frase de pantalla: miles y 2 decimales (el JSON lleva _dec_str)."""
    if valor is None:
        return None
    return dinero(valor)


def _detalle_decisiones_hoy(conn: ConexionLectura, plataforma: str, hoy: dt.date) -> list[dict]:
    """Decisiones de hoy con su SKU (una fila por listing: el UNIQUE diario)."""
    cols = (
        "id",
        "listing_id",
        "sku",
        "resultado",
        "mode",
        "motivo",
        "m_actual",
        "goal",
        "p_actual",
        "p_actual_currency",
        "p_objetivo",
        "p_objetivo_currency",
        "p_aplicado",
        "canal",
    )
    return [
        dict(zip(cols, fila, strict=True))
        for fila in conn.execute(_SQL_DETALLE_DECISIONES_HOY, (plataforma, hoy)).fetchall()
    ]


def _cambios_por_decision(conn: ConexionLectura, ids: list) -> dict:
    """Ultimo cambio real no-reversa por decision (el primero de id DESC gana)."""
    cambios: dict = {}
    if not ids:
        return cambios
    for fila in conn.execute(_SQL_CAMBIOS_DE_DECISIONES, (ids,)).fetchall():
        (dec_id, antes, antes_mon, despues, despues_mon, aplicado, estado, fecha) = fila
        if dec_id not in cambios:
            cambios[dec_id] = {
                "antes": antes,
                "antes_moneda": antes_mon,
                "despues": despues,
                "despues_moneda": despues_mon,
                "real": bool(aplicado),
                "estado": estado,
                "fecha": fecha.isoformat() if fecha is not None else None,
            }
    return cambios


def _conteo_por_motivo(detalle: list[dict], resultado: str) -> dict[str, int]:
    """{motivo: conteo} de las decisiones de hoy con ese resultado."""
    conteo: dict[str, int] = {}
    for fila in detalle:
        if fila["resultado"] == resultado and fila["motivo"] is not None:
            conteo[fila["motivo"]] = conteo.get(fila["motivo"], 0) + 1
    return conteo


def _frase_accion(
    *, sku: str, resultado: str, mode: str, motivo, antes, despues, moneda, cambio_estado
) -> str:
    """Una frase por decision del dia (S7 bloque c): en `live` en indicativo
    («subió de 116.00 a 127.60 MXN») y en `shadow` en condicional («habría
    subido de 116.00 a 127.60 MXN»); `mantener`, `frenado` y
    `goal_inalcanzable` llevan su motivo en palabras. Un `subir`/`bajar` en
    `live` sin cambio real (`cambio_estado` None: `cambiar_precio` salto sin
    escribir fila o la rama de parche no sello) dice «decidió subir ...; sin
    cambio aplicado», nunca «subió»; con el cambio `pendiente` se dice
    («...; pendiente de confirmación») y en `error` como ya estaba
    (`saltado` no existe en el ledger: el CHECK de `precio_cambio` solo
    admite pendiente/enviado/error/confirmado/no_confirmado)."""
    motivo_es = etiqueta(motivo or "desconocido", "motivo_precio")
    if resultado == "subir":
        if mode == "live" and cambio_estado is None:
            return f"{sku} decidió subir de {antes} a {despues} {moneda}; sin cambio aplicado"
        verbo = "habría subido" if mode == "shadow" else "subió"
        frase = f"{sku} {verbo} de {antes} a {despues} {moneda}"
    elif resultado == "bajar":
        if mode == "live" and cambio_estado is None:
            return f"{sku} decidió bajar de {antes} a {despues} {moneda}; sin cambio aplicado"
        verbo = "habría bajado" if mode == "shadow" else "bajó"
        frase = f"{sku} {verbo} de {antes} a {despues} {moneda}"
    elif resultado == "mantener":
        frase = f"{sku} se mantuvo en {antes} {moneda} ({motivo_es})"
    elif resultado == "frenado":
        frase = f"{sku} se frenó: {motivo_es}"
    else:  # goal_inalcanzable (las no_evaluado van al bloque (d), no aqui)
        frase = f"{sku} con objetivo inalcanzable: {motivo_es}"
    if cambio_estado == "error":
        frase += "; el cambio quedó en error"
    elif cambio_estado == "pendiente":
        frase += "; pendiente de confirmación"
    return frase


def _acciones_precio(detalle: list[dict], cambios: dict, plataforma: str) -> list[dict]:
    """Una frase por decision de hoy (las `no_evaluado` van al bloque (d))."""
    moneda_def = PLATAFORMAS_MONEDA[plataforma]
    acciones = []
    for fila in detalle:
        if fila["resultado"] == "no_evaluado":
            continue
        cambio = cambios.get(fila["id"])
        if cambio is not None:
            antes = _dinero_2(cambio["antes"] if cambio["antes"] is not None else fila["p_actual"])
            despues = _dinero_2(
                cambio["despues"] if cambio["despues"] is not None else fila["p_aplicado"]
            )
            moneda = cambio["despues_moneda"] or fila["p_actual_currency"] or moneda_def
            estado = cambio["estado"]
        else:
            antes = _dinero_2(fila["p_actual"])
            despues = _dinero_2(fila["p_aplicado"])
            moneda = fila["p_actual_currency"] or moneda_def
            estado = None
        acciones.append(
            {
                "sku": fila["sku"],
                "resultado": fila["resultado"],
                "mode": fila["mode"],
                "frase": _frase_accion(
                    sku=fila["sku"],
                    resultado=fila["resultado"],
                    mode=fila["mode"],
                    motivo=fila["motivo"],
                    antes=antes,
                    despues=despues,
                    moneda=moneda,
                    cambio_estado=estado,
                ),
            }
        )
    return acciones


def _filas_no_evaluados(rec: cobertura_precio.Recuadro) -> list[dict]:
    """Bloque (d): una fila por publicacion no evaluada de la Cobertura, con
    su motivo en palabras (CLARIDAD 01 E.4: las mismas filas que cuenta el
    recuadro, asi el largo y los motivos cuadran)."""
    return [
        {
            "sku": detalle.sku,
            "motivo": detalle.motivo,
            "motivo_es": etiqueta(detalle.motivo or "desconocido", "motivo_precio"),
        }
        for detalle in rec.no_evaluadas_detalle
    ]


def _no_a_la_venta_fuera(detalle: list[dict], skus_activas: frozenset[str]) -> int:
    """Decisiones `no_a_la_venta` de hoy cuyo SKU no esta en el catalogo en
    vivo. Si la publicacion volvio a estar a la venta, la Cobertura ya la
    cuenta (no evaluada, sin goal o fuera de alcance si su universo esta
    apagado): nunca se cuenta dos veces (CLARIDAD 01 E.4). El cruce es por
    SKU, como el catalogo."""
    return sum(
        1
        for fila in detalle
        if fila["resultado"] == "no_evaluado"
        and fila["motivo"] == "no_a_la_venta"
        and fila["sku"] not in skus_activas
    )


def _con_goal_precio(
    conn: ConexionLectura,
    plataforma: str,
    hoy: dt.date,
    por_listing: dict,
    *,
    modo_global: str | None = None,
) -> list[dict]:
    """Bloque (b): una fila por producto con goal vigente (SKU, margen de
    hoy, goal, precio actual, precio objetivo, canal, modo y ultimo cambio
    con su estado en palabras; sin decision hoy se dice en palabras).

    ARREGLOS 05 (punto 1): `ultimo_cambio` es el ultimo cambio CONFIRMADO
    por la observacion del dia siguiente (`aplicado` y estado exactamente
    `confirmado`; una reversa confirmada cuenta y se lee «regreso a ...»).
    Un PATCH aceptado (`enviado`) o sin lectura de cierre
    (`no_confirmado`) no prueba el movimiento, y `pendiente`/`error` menos:
    todos van aparte en `ultimo_intento`, igual que lo simulado de la
    practica en `ultimo_simulado`, para que nada afirme un cambio o un
    regreso que no ocurrio (el conjunto de `movidos` no cambia). El modo
    que se muestra es el efectivo (con el apagador global en shadow ninguna
    fila dice «En vivo», punto 2)."""
    filas = [
        dict(zip(("listing_id", "sku", "goal", "goal_mode"), fila, strict=True))
        for fila in conn.execute(_SQL_GOAL_VIGENTE, (plataforma, hoy, hoy)).fetchall()
    ]
    ultimos: dict = {}
    simulados: dict = {}
    intentos: dict = {}
    if filas:
        for fila in conn.execute(
            _SQL_ULTIMOS_CAMBIOS, (plataforma, [f["listing_id"] for f in filas])
        ).fetchall():
            (lid, antes, antes_mon, despues, despues_mon, estado, aplicado, es_reversa, fecha) = (
                fila
            )
            entrada = {
                "fecha": fecha.isoformat() if fecha is not None else None,
                "antes": _dec_str(antes),
                "despues": _dec_str(despues),
                "moneda": despues_mon or antes_mon,
                "estado": estado,
                "estado_es": etiqueta(estado, "estado_cambio_precio"),
                "es_reversa": bool(es_reversa),
            }
            if not aplicado:
                simulados.setdefault(lid, entrada)
            elif estado == "confirmado":
                ultimos.setdefault(lid, entrada)
            else:
                intentos.setdefault(lid, entrada)
    con_goal = []
    for fila in filas:
        det = por_listing.get(fila["listing_id"])
        con_goal.append(
            {
                "sku": fila["sku"],
                "m_actual": _dec_str(det["m_actual"]) if det is not None else None,
                "goal": _dec_str(fila["goal"]),
                "p_actual": _dec_str(det["p_actual"]) if det is not None else None,
                "p_objetivo": _dec_str(det["p_objetivo"]) if det is not None else None,
                "moneda": (det["p_actual_currency"] if det is not None else None)
                or PLATAFORMAS_MONEDA[plataforma],
                "canal": det["canal"] if det is not None else None,
                "modo": _modo_mostrado(
                    det["mode"] if det is not None else fila["goal_mode"], modo_global
                ),
                "decision_hoy": det["resultado"] if det is not None else None,
                "ultimo_cambio": ultimos.get(fila["listing_id"]),
                "ultimo_intento": intentos.get(fila["listing_id"]),
                "ultimo_simulado": simulados.get(fila["listing_id"]),
            }
        )
    return con_goal


def _modo_mostrado(modo: str | None, modo_global: str | None) -> str | None:
    """El modo que la pantalla puede afirmar (ARREGLOS 05, punto 2): el
    menor entre el global, el del universo (aqui siempre encendido: la
    cobertura ya separa lo apagado) y el de la fila. Con el global en
    shadow ninguna fila dice «En vivo», aunque la meta pida live."""
    if modo is None:
        return None
    try:
        return modo_efectivo(modo_global or "live", "live", modo)
    except ValueError:
        return modo


def _fecha_larga_es(dia: dt.date) -> str:
    """La fecha en palabras (1 de enero de 2027): el dia de las decisiones
    se lee en hora de Mexico, donde la corrida pasa cerca de las 7:10."""
    return f"{dia.day} de {_MESES[dia.month - 1]} de {dia.year}"


# G.3: una fila por listing de la plataforma, con lo que el dueno mira
# antes de sembrar (margen de hoy, goal, precio objetivo, origen del
# envio). Granos fijados: el margen y el origen salen de
# `leer_margenes_vigentes` (lo mismo que copia "margen de hoy" en G.2);
# el objetivo, de la decision de hoy (sin decision no hay objetivo:
# None, nunca un invento). El TACoS es de la plataforma y del mes
# (`v_tacos` del mes del corte maduro, hoy - 15): va una vez por
# plataforma (`_tacos_precio`, CLARIDAD 01 E.5), no en cada fila.
_SQL_UNIDADES_G3 = """
SELECT l.id, l.seller_sku,
       v.margen_goal_pct, v.mode::text,
       d.p_objetivo
  FROM listing l
  LEFT JOIN v_precio_goal_vigente v
    ON v.listing_id = l.id AND v.platform = l.platform
  LEFT JOIN precio_decision d
    ON d.listing_id = l.id AND d.platform = l.platform AND d.decision_date = %s
 WHERE l.platform = %s::platform
 ORDER BY l.seller_sku
"""

_SQL_TACOS_MES_G3 = """
SELECT mes, tacos_pct FROM v_tacos
 WHERE platform = %s::platform
   AND mes = date_trunc('month', (%s::date - 15))::date
"""

_MESES = (
    "enero",
    "febrero",
    "marzo",
    "abril",
    "mayo",
    "junio",
    "julio",
    "agosto",
    "septiembre",
    "octubre",
    "noviembre",
    "diciembre",
)


def _tacos_precio(conn: ConexionLectura, plataforma: str, hoy: dt.date) -> dict | None:
    """TACoS de la plataforma en el mes del corte, para la cabecera de la
    tabla de goals. `None` sin dato (regla 3)."""
    fila = conn.execute(_SQL_TACOS_MES_G3, (plataforma, hoy)).fetchone()
    if fila is None or fila[1] is None:
        return None
    mes = fila[0]
    return {
        "plataforma": etiqueta(plataforma, "plataforma"),
        "mes": mes.isoformat(),
        "mes_es": f"{_MESES[mes.month - 1]} {mes.year}",
        "pct": _dec_str(fila[1]),
    }


def _motivo_sin_margen(margen: MargenVigente) -> str | None:
    """El motivo que invalido el margen, en pantalla (los de refresco no cuentan)."""
    if margen.cambio is not None:
        return etiqueta(f"cambio_{margen.cambio}", "motivo_estimacion")
    reales = [m for m in margen.motivos if m not in MOTIVOS_SIN_NOTICIA]
    codigos = reales or list(margen.motivos)
    return etiqueta(codigos[0], "motivo_estimacion") if codigos else None


def _unidades_precio(
    conn: ConexionLectura,
    plataforma: str,
    hoy: dt.date,
    *,
    modo_global: str | None = None,
) -> list[dict]:
    """Bloque G.3: una fila por unidad con margen de hoy (tanto por uno),
    goal vigente, precio objetivo de hoy y origen del envio. `None` donde
    no hay dato (regla 3). `margen_hoy` solo sale con el margen `vigente`.
    `modo` es el efectivo (con el global en shadow nadie dice «En vivo»)."""
    unidades = conn.execute(_SQL_UNIDADES_G3, (hoy, plataforma)).fetchall()
    ahora = conn.execute("SELECT now()").fetchone()[0]
    margenes = leer_margenes_vigentes(conn, [fila[0] for fila in unidades], as_of=ahora)
    filas = []
    for lid, sku, goal, goal_mode, p_obj in unidades:
        margen = margenes.get(lid)
        estado = margen.situacion if margen is not None else None
        pct = margen.contribucion_pct if estado == "vigente" else None
        filas.append(
            {
                "listing_id": lid,
                "sku": sku,
                "canal": margen.canal if margen is not None else None,
                "tiene_goal": goal is not None,
                "margen_hoy": _dec_str(pct / 100) if pct is not None else None,
                "margen_estado": estado,
                "margen_fecha": margen.observada_en.isoformat() if margen is not None else None,
                "margen_motivo": _motivo_sin_margen(margen) if estado == "invalidado" else None,
                "goal": _dec_str(goal),
                "goal_mode": goal_mode,
                "modo": _modo_mostrado(goal_mode, modo_global),
                "precio_objetivo": _dec_str(p_obj),
                "envio_origen": margen.logistica_origen if margen is not None else None,
            }
        )
    return filas


def _divergentes_precio(
    conn: ConexionLectura, plataforma: str, hoy: dt.date, umbral: int
) -> list[dict]:
    """Bloque (e): listings cuyos ultimos `umbral` dias seguidos hasta hoy
    son todos `no_evaluado(precio_divergente)` (una fila por SKU con la
    racha real en `dias` —hasta donde llegue la historia, con tope
    `_TOPE_RACHA_DIVERGENTE`— y el `p_actual` si esta;
    `moneda_divergente` va al (d))."""
    desde = hoy - dt.timedelta(days=_TOPE_RACHA_DIVERGENTE - 1)
    por_listing: dict = {}
    for fila in conn.execute(_SQL_RACHA_RECIENTE, (plataforma, desde, hoy)).fetchall():
        (lid, sku, fecha, resultado, motivo, p_actual, p_moneda) = fila
        entrada = por_listing.setdefault(lid, {"sku": sku, "dias": {}})
        entrada["dias"][fecha] = (resultado, motivo, p_actual, p_moneda)
    divergentes = []
    for entrada in por_listing.values():
        dias = entrada["dias"]
        racha = 0
        dia = hoy
        while racha < _TOPE_RACHA_DIVERGENTE:
            actual = dias.get(dia)
            if actual is None or actual[0] != "no_evaluado" or actual[1] != "precio_divergente":
                break
            racha += 1
            dia -= dt.timedelta(days=1)
        if racha < umbral:
            continue
        hoy_fila = dias[hoy]
        divergentes.append(
            {
                "sku": entrada["sku"],
                "dias": racha,
                "p_actual": _dec_str(hoy_fila[2]),
                "moneda": hoy_fila[3],
            }
        )
    divergentes.sort(key=lambda d: d["sku"])
    return divergentes


_SQL_ULTIMO_DIA_DECISIONES = (
    "SELECT max(decision_date) FROM precio_decision WHERE platform = %s::platform"
)


def _ultimo_dia_con_decisiones(conn: ConexionLectura, plataforma: str) -> dt.date | None:
    """El ultimo dia con decisiones de la plataforma (None si nunca hubo):
    lo que la pantalla muestra mientras la corrida de hoy no pasa
    (ARREGLOS 05, punto 2; el dia del motor no cambia)."""
    return conn.execute(_SQL_ULTIMO_DIA_DECISIONES, (plataforma,)).fetchone()[0]


_SQL_ULTIMA_CORRIDA_FECHA = "SELECT max(fecha) FROM precio_corrida WHERE platform = %s::platform"


def _ultima_corrida_fecha(conn: ConexionLectura, plataforma: str) -> dt.date | None:
    """La fecha de la ultima corrida de la plataforma (`None` sin historial
    o sin tabla). De aqui sale el aviso de corrida pendiente: una corrida
    que cierra con cero decisiones (el motor apagado, por ejemplo) cuenta
    como hecha, y una plataforma sin corridas no puede esconderse en el
    fallback del dia de datos."""
    try:
        return conn.execute(_SQL_ULTIMA_CORRIDA_FECHA, (plataforma,)).fetchone()[0]
    except psycopg.errors.UndefinedTable:
        return None


def _bloque_precios(
    conn: ConexionLectura,
    plataforma: str,
    hoy: dt.date,
    *,
    con_recuadro: bool,
    dia_datos: dt.date | None = None,
) -> dict:
    """Bloque de precios de UNA plataforma: hoy, cobertura S10 en vivo,
    decisiones del dia, conteos de /salud y (solo /precios) el recuadro con
    su alias historico mas las listas S7 (`con_goal`, `acciones`,
    `no_evaluados_filas`, `divergentes`).

    ARREGLOS 05 (punto 2): las decisiones se leen de `dia_datos` (el ultimo
    dia con decisiones; hoy por defecto), para que la pantalla no amanezca
    vacia entre las 00:00 y la corrida (~13:10 UTC). `corrida_hoy_ausente`
    sale de la FECHA de la ultima corrida (no del dia de datos): una
    corrida de hoy con cero decisiones (motor apagado) no avisa, y una
    plataforma sin corridas si. El recuadro (Cobertura) y la seguridad
    siguen en `hoy`: son el estado vivo del dia, no decisiones."""
    if not _hay_esquema_precio(conn):
        raise _SinEsquemaPrecio(plataforma)
    dia = dia_datos or hoy
    settings = fuentes_precio.config_vigente_settings(conn)
    umbral = validar_precio_aviso_dias(settings)
    modo_global = settings.get("precio_modo_global")
    ultima_corrida = _ultima_corrida_fecha(conn, plataforma)
    detalle = _detalle_decisiones_hoy(conn, plataforma, dia)
    cambios = _cambios_por_decision(conn, [fila["id"] for fila in detalle])
    movieron = {
        dec_id
        for dec_id, cambio in cambios.items()
        if cambio.get("real") is True and cambio.get("estado") in _ESTADOS_PRECIO_MOVIERON
    }
    rec, skus_activas = _recuadro_precio(conn, plataforma, hoy)
    bloque: dict = {
        "hoy": hoy.isoformat(),
        "dia_datos": dia.isoformat(),
        "corrida_hoy_ausente": ultima_corrida is None or ultima_corrida != hoy,
        "sin_corridas": ultima_corrida is None,
        "decisiones": _decisiones_precio_hoy(conn, plataforma, dia),
        "huerfanas": _huerfanas_precio(conn, plataforma),
        "cobertura": _cobertura_dict(rec),
        "evaluados": sum(
            1 for fila in detalle if fila["resultado"] in cobertura_precio.RESULTADOS_EVALUADOS
        ),
        "movidos": sum(1 for fila in detalle if fila["mode"] == "live" and fila["id"] in movieron),
        "sombra": sum(
            1
            for fila in detalle
            if fila["mode"] == "shadow" and fila["resultado"] in ("subir", "bajar")
        ),
        "no_evaluados": _conteo_por_motivo(detalle, "no_evaluado"),
        "frenados": _conteo_por_motivo(detalle, "frenado"),
        "goal_inalcanzable": sum(1 for fila in detalle if fila["resultado"] == "goal_inalcanzable"),
    }
    if con_recuadro:
        bloque["recuadro"] = bloque["cobertura"]
        bloque["dia_datos_texto"] = _fecha_larga_es(dia)
        bloque["seguridad"] = _seguridad_precio(conn, plataforma, hoy)
        bloque["con_goal"] = _con_goal_precio(
            conn,
            plataforma,
            dia,
            {fila["listing_id"]: fila for fila in detalle},
            modo_global=modo_global,
        )
        bloque["unidades"] = _unidades_precio(conn, plataforma, dia, modo_global=modo_global)
        bloque["tacos"] = _tacos_precio(conn, plataforma, hoy)
        bloque["acciones"] = _acciones_precio(detalle, cambios, plataforma)
        bloque["no_evaluados_filas"] = _filas_no_evaluados(rec)
        bloque["no_a_la_venta"] = _no_a_la_venta_fuera(detalle, skus_activas)
        bloque["divergentes"] = _divergentes_precio(conn, plataforma, dia, umbral)
        bloque["divergentes_umbral"] = umbral
    return bloque


_CLAVES_PRECIOS_SALUD = (
    "hoy",
    "cobertura",
    "evaluados",
    "movidos",
    "sombra",
    "no_evaluados",
    "frenados",
    "goal_inalcanzable",
    "huerfanas",
    "decisiones",
)


_SQL_CORRIDA_CERRADA_HOY = (
    "SELECT 1 FROM precio_corrida WHERE platform = %s AND fecha = %s AND estado = 'cerrada' LIMIT 1"
)


def _corrida_ausente(conn: ConexionLectura, plataforma: str, hoy: dt.date) -> bool:
    """S.6: True si hoy no cerro ninguna corrida de la plataforma (el aviso
    de /salud). Sin tabla de corridas tampoco hay corrida cerrada: True."""
    try:
        return conn.execute(_SQL_CORRIDA_CERRADA_HOY, (plataforma, hoy)).fetchone() is None
    except psycopg.errors.UndefinedTable:
        return True


def _precios_de(conn: ConexionLectura, plataforma: str) -> dict | None:
    """El bloque precios de UNA plataforma para /salud (sin las listas S7,
    que viven solo en /precios). Cada conteo sale de `precio_decision` del
    dia (reloj de la base, no local):

    - `cobertura`: el recuadro S10 con la misma serializacion que el
      `recuadro` de /precios (misma funcion `_recuadro_precio`).
    - `evaluados`: decisiones de hoy con resultado evaluado (`subir`,
      `bajar`, `mantener`, `frenado`, `goal_inalcanzable`).
    - `movidos`: decisiones de hoy en `live` con cambio real no-reversa en
      estado `enviado`/`confirmado`/`no_confirmado` (hubo PATCH aceptado; un
      cambio en `error` o `pendiente` no movio el precio).
    - `sombra`: decisiones de hoy en `shadow` que suben o bajan.
    - `no_evaluados`: decisiones `no_evaluado` de hoy (motivo -> conteo).
    - `frenados`: decisiones `frenado` de hoy (motivo -> conteo).
    - `goal_inalcanzable`: decisiones `goal_inalcanzable` de hoy (conteo).
    - `hoy`, `huerfanas` (pendientes no-reversa) y `decisiones` (por
      resultado) como en /precios.
    - `corrida_ausente` (S.6): True si hoy no cerro ninguna corrida de la
      plataforma (el aviso va DENTRO del bloque, no como clave nueva de
      alto nivel).

    Si la 0039 aun no se aplico, o la config no trae la clave, el bloque
    queda en None + warning y la pantalla NO muere entera (patron
    _spapi_de: degradacion visible, nunca 500)."""
    try:
        hoy = fuentes_precio.hoy_base(conn)
        bloque = _bloque_precios(conn, plataforma, hoy, con_recuadro=False)
        salida = {clave: bloque[clave] for clave in _CLAVES_PRECIOS_SALUD}
        salida["corrida_ausente"] = _corrida_ausente(conn, plataforma, hoy)
        return salida
    except _SinEsquemaPrecio as exc:
        logger.warning(
            "salud: precios %s ilegible (%s): %s",
            plataforma,
            _ERROR_SIN_0039,
            scrub(str(exc)),
        )
        return None
    except psycopg.errors.UndefinedTable as exc:
        logger.warning(
            "salud: precios %s ilegible (%s): %s",
            plataforma,
            _ERROR_SIN_0039,
            scrub(str(exc)),
        )
        return None
    except Exception as exc:
        logger.warning(
            "salud: precios %s ilegible: %s",
            plataforma,
            scrub(str(exc)),
        )
        return None


@router.get("/precios")
def precios(conn: ConexionLectura) -> dict:
    """Pantalla del motor de precios por plataforma (REPRICING 01 A.6):
    recuadro S10 en vivo + decisiones del dia por resultado + huerfanas
    pendientes + listas S7. Sin esquema de precios o sin la clave de
    config -> 503 con el motivo claro (fail-closed como sin DSN), nunca 500.

    ARREGLOS 05 (punto 2): cada plataforma se muestra sobre su ultimo dia
    con decisiones (`dia_datos`), con su fecha en hora de Mexico y el aviso
    de que la corrida de hoy aun no pasa; el dia que decide el motor sigue
    siendo el UTC (`hoy_base`)."""
    hoy = fuentes_precio.hoy_base(conn)
    plataformas: dict[str, dict] = {}
    for plataforma in PLATAFORMAS_MONEDA:
        try:
            dia_datos = _ultimo_dia_con_decisiones(conn, plataforma) or hoy
            plataformas[plataforma] = _bloque_precios(
                conn, plataforma, hoy, con_recuadro=True, dia_datos=dia_datos
            )
        except _SinEsquemaPrecio as exc:
            raise HTTPException(status_code=503, detail=_ERROR_SIN_0039) from exc
        except psycopg.errors.UndefinedTable as exc:
            raise HTTPException(status_code=503, detail=_ERROR_SIN_0039) from exc
        except ValueError as exc:
            logger.warning(
                "precios: %s ilegible (config): %s",
                plataforma,
                scrub(str(exc)),
            )
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except Exception as exc:
            logger.warning(
                "precios: %s ilegible: %s",
                plataforma,
                scrub(str(exc)),
            )
            raise HTTPException(
                status_code=503, detail=f"precios de {plataforma} ilegibles"
            ) from exc
    return {"hoy": hoy.isoformat(), "plataformas": plataformas}
