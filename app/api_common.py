"""Helpers compartidos de la capa API (ORBIT 16 - DASHBOARD 01).

Extraccion sellada por el plan (decision 6 del header de plans/dashboard-01.md):
los helpers de app/api.py se EXTRAEN y comparten con app/api_dashboard.py,
jamas dos copias. Bloque 1 (1.3): serializacion de dinero a STRING (regla 4).
Bloque 2 (1.5): `_parse_notes` (formato mixto), el SQL de ultimo ciclo por
plataforma y `_fila_ciclo`, reutilizados por /salud — con los tests de 3.2
intactos (api.py los re-importa y el test de superficie los sigue viendo).

NOTA (desviacion declarada): la conexion de lectura `_conexion_lectura` SIGUE
en app/api.py. El test de superficie 3.2 (test_conexion_de_lectura_corre_en_autocommit)
la introspecciona como `api._conexion_lectura` y parchea `api.connect`: moverla
romperia ese candado. app/api_dashboard.py reutiliza el tipo `ConexionLectura`
importandolo de app.api (una sola implementacion, cero copias).
"""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation


def _dec_str(valor) -> str | None:
    """Decimal -> string TAL CUAL sale de la DB (regla 4: dinero como str,
    jamas float; la escala del string es artefacto deterministico del
    NUMERIC de origen, mismo criterio que _dec_str de app/cycle)."""
    return str(valor) if valor is not None else None


def _dos_dec(valor) -> str | None:
    """Target para PANTALLA a 2 decimales. HALF_EVEN explicito (no el
    default del contexto): mismo modo que fabrica_plan:335."""
    if valor is None:
        return None
    return str(Decimal(str(valor)).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN))


def _parse_notes(notes) -> dict | None:
    """Notes del envelope: FORMATO MIXTO (residual declarado del plan).

    JSON en ciclos normales -> se devuelve el dict estructurado (ahi viven
    los skips que el orquestador persiste); texto plano `rastro: ...` en
    ciclos muertos reclamados -> se devuelve bajo la clave `texto`. Ninguna
    forma puede reventar el endpoint (tambien tolera JSON no-dict, p.ej. una
    lista: cae bajo `texto`).
    """
    if notes is None:
        return None
    try:
        data = json.loads(notes)
    except (ValueError, TypeError):
        return {"texto": notes}
    return data if isinstance(data, dict) else {"texto": notes}


# Ultimo ciclo POR PLATAFORMA (regla 2: la MISMA fuente del snapshot de /status
# y del /salud del dashboard). Leida por INDICE (row_factory por defecto): la
# columna de la izquierda en el ORDER BY sin alias.
_SQL_ULTIMO_CICLO_POR_PLATAFORMA = """
SELECT DISTINCT ON (platform) id, mode, platform, started_at, finished_at,
       decisions_count, applied_count, status, notes
  FROM optimizer_cycle
 WHERE platform IS NOT NULL
   AND motor = 'ads_optimizer'
 ORDER BY platform, id DESC
"""


def _fila_ciclo(fila) -> dict:
    """Tupla de _SQL_ULTIMO_CICLO_POR_PLATAFORMA -> dict de la respuesta
    (notes parseado con _parse_notes: formato mixto tolerado)."""
    return {
        "id": fila[0],
        "mode": fila[1],
        "platform": fila[2],
        "started_at": fila[3],
        "finished_at": fila[4],
        "decisions_count": fila[5],
        "applied_count": fila[6],
        "status": fila[7],
        "notes": _parse_notes(fila[8]),
    }


def bloque_target_margen(ultimo_ciclo: dict | None, hoy=None) -> dict:
    """Bloque target del ULTIMO ciclo para /salud (ORBIT 06 2.3, spec §9):
    target vigente + procedencia + margen medido + fraccion + cobertura por
    monto + ventana + edad del ledger + ratio ads/venta (A7) + motivo con
    etiqueta. Fuente UNICA: notes.target del ciclo (lo que el ciclo
    resolvio, no una re-resolucion viva). Sin ciclo, sin notes o sin la
    clave -> todo null (regla 3: lo ausente no se menciona ni revienta el
    endpoint). `hoy` por parametro para tests puros (default: hoy UTC)."""
    import datetime as dt

    vacio = {
        "target_vigente": None,
        "procedencia": None,
        "margen_neto_pct": None,
        "fraccion": None,
        "cobertura": None,
        "ventana_desde": None,
        "ventana_hasta": None,
        "ledger_edad_dias": None,
        "ratio_ads_venta": None,
        "motivo_abstencion": None,
        "motivo_etiqueta": None,
    }
    if not isinstance(ultimo_ciclo, dict):
        return vacio
    notes = ultimo_ciclo.get("notes")
    if not isinstance(notes, dict):
        return vacio
    bloque = notes.get("target")
    if not isinstance(bloque, dict):
        return vacio
    from app.etiquetas import etiqueta

    motivo = bloque.get("motivo_abstencion")
    fresco = bloque.get("ledger_fresco_at")
    edad = None
    if isinstance(fresco, str) and fresco:
        try:
            dia = dt.datetime.fromisoformat(fresco).date()
            ref = hoy if hoy is not None else dt.datetime.now(dt.UTC).date()
            edad = (ref - dia).days
        except ValueError:
            edad = None
    # Vigente = el resultado DEL PELDANO a nivel plataforma: el aplicado
    # si gano, null si se abstuvo (la cascada por entidad puede haber usado
    # el setting o un goal: eso vive en inputs, no aqui; regla 3).
    # ratio_ads_venta (A7, D-2.3.15): ad_revenue de la ventana sobre la
    # venta total (denominadores distintos a la vista: se vigila, no se
    # corrige); None si falta un lado o la venta es 0.
    ratio = _ratio_ads_venta(bloque.get("ad_revenue_ventana"), bloque.get("venta_total"))
    return {
        "target_vigente": bloque.get("target_aplicado"),
        "procedencia": bloque.get("procedencia"),
        "margen_neto_pct": bloque.get("margen_neto_pct"),
        "fraccion": bloque.get("fraccion"),
        "cobertura": bloque.get("cobertura"),
        "ventana_desde": bloque.get("ventana_desde"),
        "ventana_hasta": bloque.get("ventana_hasta"),
        "ledger_edad_dias": edad,
        "ratio_ads_venta": ratio,
        "motivo_abstencion": motivo,
        "motivo_etiqueta": etiqueta(motivo, "motivo_abstencion") if motivo else None,
    }


def _ratio_ads_venta(ad_revenue, venta_total):
    """ad_revenue_ventana / venta_total en Decimal (strings del freeze);
    ausentes, ilegibles o venta 0 -> None (regla 3)."""
    if ad_revenue is None or venta_total is None:
        return None
    try:
        numerador = Decimal(str(ad_revenue))
        denominador = Decimal(str(venta_total))
        if denominador == 0:
            return None
        return numerador / denominador
    except (InvalidOperation, ValueError, ArithmeticError):
        return None


CAMPOS_DE_PAGINA: frozenset[str] = frozenset(
    {"base_config_version_id", "hoja_id", "queue_id", "decision_id", "campana_id"}
)

NOMBRE_CAMPO: dict[str, str] = {
    "subfamilia_por_listing": "Subfamilia",
    "listing_ids": "productos marcados",
    "retiro_ids": "anuncios",
    "tope_monto": "Tope",
    "confirmacion": "Confirmación",
    "actor": "Tu nombre",
    "huella": "vista previa (pídela de nuevo)",
    "tipo_producto": "Tipo de producto",
    "nombre_base": "Nombre base",
    "budget": "Presupuesto",
    "bid": "Puja",
    "acos_pct": "ACoS objetivo",
    "target_manual_pct": "Meta manual de ACoS",
    "target_acos_pct": "Meta de ACoS",
    "caps.bid": "Tope diario de cambios de puja",
    "caps.pause": "Tope diario de pausas",
    "caps.negative": "Tope diario de negativos",
    "caps.harvest": "Tope diario de búsquedas que pasan a exacta",
    "confianza_recorte": "Confianza para bajar pujas",
    "confianza_subida": "Confianza para subir pujas",
    "fraccion": "Fracción del margen",
    "bid_floor": "Puja mínima",
    "bid_ceiling": "Puja máxima",
    "harvest_default_bid": "Puja inicial de las búsquedas que pasan a exacta",
    "nombre": "Nombre",
    "presupuesto": "Presupuesto diario",
}

_RAZON_POR_TIPO: dict[str, str] = {
    "decimal_parsing": "escribe solo el número, sin % ni comas",
    "float_parsing": "escribe solo el número, sin % ni comas",
    "int_parsing": "escribe solo el número, sin % ni comas",
    "int_from_float": "escribe solo el número, sin % ni comas",
    "decimal_type": "escribe solo el número, sin % ni comas",
    "float_type": "escribe solo el número, sin % ni comas",
    "int_type": "escribe solo el número, sin % ni comas",
    "finite_number": "escribe solo el número, sin % ni comas",
    "greater_than": "está fuera del rango permitido",
    "greater_than_equal": "está fuera del rango permitido",
    "less_than": "está fuera del rango permitido",
    "less_than_equal": "está fuera del rango permitido",
    "decimal_max_digits": "está fuera del rango permitido",
    "decimal_max_places": "está fuera del rango permitido",
    "missing": "falta",
    "string_too_short": "no puede quedar vacío",
    "string_too_long": "es demasiado largo",
    "bool_parsing": "debe ser sí o no",
    "bool_type": "debe ser sí o no",
}


def _partes_loc(error: Mapping[str, object]) -> Sequence[object]:
    loc = error.get("loc", ())
    if isinstance(loc, Sequence) and not isinstance(loc, (str, bytes)):
        return loc
    return ()


def _ultima_parte(error: Mapping[str, object]) -> str | None:
    for parte in reversed(_partes_loc(error)):
        if isinstance(parte, str):
            return parte
    return None


def _campo(error: Mapping[str, object]) -> str:
    loc = _partes_loc(error)
    if len(loc) >= 2 and isinstance(loc[-2], str) and isinstance(loc[-1], str):
        compuesta = f"{loc[-2]}.{loc[-1]}"
        if compuesta in NOMBRE_CAMPO:
            return NOMBRE_CAMPO[compuesta]
    for parte in reversed(loc):
        if isinstance(parte, str) and parte in NOMBRE_CAMPO:
            return NOMBRE_CAMPO[parte]
    return "un dato del formulario"


def _razon(error: Mapping[str, object]) -> str:
    tipo = error.get("type")
    if isinstance(tipo, str):
        return _RAZON_POR_TIPO.get(tipo, "no es válido")
    return "no es válido"


def mensaje_validacion(errores: Sequence[Mapping[str, object]]) -> str:
    """Un 422 en espanol con el campo y la razon, sin repetir lo que se tecleo."""
    if any(_ultima_parte(e) in CAMPOS_DE_PAGINA for e in errores):
        return "La página quedó vieja: recárgala y vuelve a intentar."
    if any(e.get("type") == "extra_forbidden" for e in errores):
        return "La pantalla mandó un dato que no se esperaba: recárgala y vuelve a intentar."
    partes = dict.fromkeys(f"«{_campo(e)}» ({_razon(e)})" for e in errores)
    return "Revisa " + ", ".join(partes) + "."


# Ultimo ciclo propio (sin resume_of; `done` o con la decision comprometida,
# la misma regla del ancla del motor) cuyo `notes` es un objeto JSON con un
# bloque `target` objeto. PostgreSQL entrega ya separados el numero que aplico,
# la meta manual de Ajustes de ESE ciclo, su procedencia y la fecha; si la
# config_version vigente es posterior; la meta propia de la plataforma de hoy
# con sus fechas; y el valor que la cascada dio con la meta propia EN ese
# ciclo (el target congelado por hoja en `target_acos_ciclo`). Un ciclo de solo
# presupuesto, de aprobacion manual, una reanudacion o unas notas nulas o
# rotas se saltan sin error.
_SQL_TARGET_MARGEN_ULTIMO = """
SELECT b.bloque ->> 'target_aplicado',
       b.bloque ->> 'setting',
       b.bloque ->> 'procedencia',
       c.started_at,
       COALESCE(
         (SELECT v.created_at > c.started_at
            FROM config_version v ORDER BY v.id DESC LIMIT 1),
         false
       ),
       go.target_acos_pct,
       COALESCE(go.updated_at > c.started_at, false),
       COALESCE(go.created_at > c.started_at, false),
       (SELECT CASE WHEN count(DISTINCT t.target_acos_pct) = 1
                    THEN min(t.target_acos_pct) END
          FROM target_acos_ciclo t
         WHERE t.cycle_id = c.id AND t.procedencia = 'goal_plataforma')
  FROM optimizer_cycle c
 CROSS JOIN LATERAL (
   SELECT CASE WHEN c.notes IS JSON OBJECT THEN c.notes::jsonb -> 'target' END AS bloque
 ) b
  LEFT JOIN LATERAL (
    SELECT g.target_acos_pct, g.created_at, g.updated_at
      FROM ads_optimizer_goal g
     WHERE g.scope = 'platform' AND g.platform = c.platform
     ORDER BY g.id DESC
     LIMIT 1
  ) go ON true
 WHERE c.platform = %s::platform
   AND c.motor = 'ads_optimizer'
   AND c.resume_of IS NULL
   AND (c.status = 'done' OR c.decision_committed_at IS NOT NULL)
   AND jsonb_typeof(b.bloque) = 'object'
 ORDER BY c.id DESC
 LIMIT 1
"""


@dataclass(frozen=True)
class TargetDelAjuste:
    """Lo que el motor aplico en su ultimo ajuste de plataforma, tal cual.

    Sale de una sola lectura: el bloque `target` del ultimo ciclo propio que lo
    guardo. `valor` es su `target_aplicado` (None si el motor no aplico una
    meta propia, por ejemplo con el margen apagado: entonces mando la meta
    manual); `setting` es la meta manual de Ajustes que habia ENTONCES, no la
    de hoy. `medido` distingue el margen medido (procedencia
    `margen_plataforma`) de la convergencia hacia Ajustes cuando el motor no
    pudo medir.

    `config_despues` dice si la config_version vigente se guardo despues de ese
    ajuste. `goal` es la meta propia de la plataforma de HOY; `goal_despues`
    dice si se guardo despues del ciclo y `goal_creada_despues` si nacio
    despues (no habia meta propia entonces). `goal_aplicada` es el valor que la
    cascada dio con la meta propia EN ese ciclo (`target_acos_ciclo`): None si
    el ciclo no lo congelo o si las hojas no coinciden.
    """

    valor: Decimal | None
    setting: Decimal | None
    fecha: dt.datetime
    medido: bool
    config_despues: bool
    goal: Decimal | None
    goal_despues: bool
    goal_creada_despues: bool
    goal_aplicada: Decimal | None


def _decimal_o_none(valor) -> Decimal | None:
    """Numero de la lectura (texto, NUMERIC o None); ilegible o no finito = None."""
    if valor is None:
        return None
    try:
        dec = Decimal(str(valor).strip())
    except (InvalidOperation, ValueError, ArithmeticError):
        return None
    return dec if dec.is_finite() else None


def target_margen_del_ciclo(conn, plataforma: str) -> TargetDelAjuste | None:
    """Ultimo ciclo propio que guardo un bloque `target`, SIN mirar la
    procedencia. None si no hay ninguno (plataforma nueva o sin ciclos).

    Un bloque con `target_aplicado` nulo trae `valor` en None sin buscar mas
    atras (el motor uso la meta manual de Ajustes de ese ciclo, que viaja en
    `setting`). Fuente unica de la meta en Resumen, Dinero, Ajustes y
    Temporadas (Regla 2)."""
    fila = conn.execute(_SQL_TARGET_MARGEN_ULTIMO, (plataforma,)).fetchone()
    if fila is None:
        return None
    (
        aplicado,
        setting,
        procedencia,
        started_at,
        config_despues,
        goal,
        goal_despues,
        goal_creada_despues,
        goal_aplicada,
    ) = fila
    return TargetDelAjuste(
        valor=_decimal_o_none(aplicado),
        setting=_decimal_o_none(setting),
        fecha=started_at,
        medido=procedencia == "margen_plataforma",
        config_despues=bool(config_despues),
        goal=_decimal_o_none(goal),
        goal_despues=bool(goal_despues),
        goal_creada_despues=bool(goal_creada_despues),
        goal_aplicada=_decimal_o_none(goal_aplicada),
    )
