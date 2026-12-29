"""Proyeccion de MeLi Ads 01 para `/cortes` y `/api/dashboard/chrome` (M5).

`leer_propuestas_meli` es el UNICO camino que lee las propuestas de Mercado
Libre para la pantalla, con `ORBIT_DSN_READ` y SIN escribir nada (regla 1:
solo lectura / propuestas).

Contrato (diseno aprobado, seccion 3.4 y matriz de fallos fila 7):

- Primero lee `meli_ads_propuestas_modo` de `config_version`. Si no es `live`
  devuelve `visible=False` **sin consultar ninguna tabla `meli_ads_*`**: con el
  codigo desplegado antes que la migracion `0106`, `/cortes` y `/chrome` no
  notan nada.
- Con `live`, todas las lecturas y el armado del diccionario corren dentro de
  `with conn.transaction():` (un savepoint en psycopg 3). Cualquier excepcion
  -SQL o de proyeccion- revierte solo ese savepoint, deja la conexion sana y
  devuelve `disponible=False`: `/cortes` y `/api/dashboard/chrome` siguen en
  `HTTP 200` con Amazon intacto.
- El `permalink` de Mercado Libre solo se acepta `https://` con host
  `mercadolibre.com.mx` o subdominio; cualquier otro valor queda `None` (la
  plantilla jamas pinta un `<a>` con un destino sin validar).
- Cero llamadas a `apply_queue` y cero avisos: una propuesta de MeLi Ads no se
  ejecuta ni se notifica, solo se muestra.
"""

from __future__ import annotations

import datetime as dt
import logging
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import urlsplit

import psycopg

from app.db import cursor_dict
from app.dia_cerrado import dia_local
from app.etiquetas import etiqueta
from app.meli_ads import acos
from app.meli_ads import campanas as campanas_meli
from app.meli_ads.modo import modo_vigente
from app.meli_ads.reglas import REGLAS
from app.redaction import install_scrub_filter, scrub

logger = logging.getLogger(__name__)
install_scrub_filter(logger)

MODO_VISIBLE = "live"
ZONA = "meli"
DIAS_ATRASO_AVISO = 2
LIMITE_HISTORIAL = 20
HOST_MELI = "mercadolibre.com.mx"

_SQL_FECHA_CORTE = """
SELECT fecha_corte
  FROM meli_ads_evaluacion
 WHERE modo = 'live'
 ORDER BY id DESC
 LIMIT 1
"""
_SQL_ABIERTAS = """
SELECT id, tipo, nivel, entidad_id, titulo, accion_humana, resumen,
       dinero_en_juego, moneda::text AS moneda, valores_sugeridos, snapshot_antes,
       contexto, abierta_el
  FROM meli_ads_propuesta
 WHERE estado = 'abierta' AND modo = 'live'
 ORDER BY abierta_el DESC, id DESC
"""
_SQL_HISTORIAL = """
SELECT id, tipo, nivel, entidad_id, titulo, resumen, estado, dinero_en_juego,
       moneda::text AS moneda, cerrada_el, cierre_motivo, medicion_14d
  FROM meli_ads_propuesta
 WHERE estado <> 'abierta' AND modo = 'live'
 ORDER BY cerrada_el DESC NULLS LAST, id DESC
 LIMIT %s
"""
_SQL_ULTIMO_RESULTADO = """
SELECT resultado
  FROM meli_ads_evaluacion
 WHERE modo = 'live'
 ORDER BY id DESC
 LIMIT 1
"""
_SQL_SETTINGS = "SELECT settings FROM config_version ORDER BY id DESC LIMIT 1"
_SQL_CAMPANAS_DESTINO = """
SELECT campaign_id, nombre, status
  FROM v_meli_ads_campana_estado_actual
 WHERE campaign_id = ANY(%s)
"""

# Texto llano por tipo (bloque C): nombra la campana real del contexto. Sin el
# dato degrada a una frase que no inventa nombres ni conteos (regla 3).
_INCLUIR_SIN_CAMPANA = "Activa esta publicación en Mercado Libre Ads"
_MOVER_SIN_DESTINO = "Mueve esta publicación a la campaña que le toca por su margen"
_PRUEBA_SIN_CAMPANA = "Pruébala: no ha vendido y hay presupuesto sin usar"
_TERMINAR_SIN_CLICS = "Pausa este anuncio: no vendió durante la prueba"


def _vacio(modo: str, *, visible: bool) -> dict:
    """Forma estable del bloque para que la plantilla no tenga ramas raras."""
    return {
        "visible": visible,
        "disponible": True,
        "modo": modo,
        "fecha_corte": None,
        "atraso_dias": None,
        "aviso_atraso": False,
        "abiertas": [],
        "bloqueos": [],
        "historial": [],
        "campanas_pausadas": [],
        "total_abiertas": 0,
    }


def _modo_actual(conn: psycopg.Connection) -> str:
    """Modo vigente con su propio savepoint: ilegible = `off` (fail-closed)."""
    try:
        with conn.transaction():
            return modo_vigente(conn)
    except Exception as exc:  # noqa: BLE001 - la pantalla nunca muere por esto
        logger.warning("cortes: modo de MeLi Ads ilegible: %s", scrub(str(exc)))
        return "off"


def _permalink_seguro(valor: Any) -> str | None:
    """Solo `https://*.mercadolibre.com.mx`; cualquier otro valor es `None`."""
    if not isinstance(valor, str):
        return None
    limpio = valor.strip()
    if not limpio:
        return None
    partes = urlsplit(limpio)
    if partes.scheme != "https":
        return None
    host = (partes.hostname or "").lower()
    if host == HOST_MELI or host.endswith(f".{HOST_MELI}"):
        return limpio
    return None


def _texto(valor: Any) -> str | None:
    """Decimal -> texto; `None` se queda `None` (regla 3, nunca cero inventado)."""
    if valor is None:
        return None
    return str(valor)


def _sugeridos(fila: dict) -> dict:
    sugeridos = fila.get("valores_sugeridos")
    return sugeridos if isinstance(sugeridos, dict) else {}


def _acos_sugerido(apertura: dict, refresco: dict | None) -> str | None:
    """ACoS objetivo que la tarjeta pide configurar; `None` = no hay numero.

    Solo existe para el ajuste de campana. Pedir pausa, o no tener dato, deja
    el campo sin pintar (regla 3).
    """
    if apertura["tipo"] != "ajustar_acos_margen" or apertura["nivel"] != "campaign":
        return None
    antes = (apertura.get("snapshot_antes") or {}).get("acos_target")
    if refresco is None:
        mostrado = acos.mostrado_en_apertura(_sugeridos(apertura), antes)
    else:
        mostrado = acos.mostrado_en_refresco(refresco, antes)
    return None if mostrado is None else _texto(mostrado.objetivo)


def _contexto(fila: dict) -> dict:
    contexto = fila.get("contexto")
    return contexto if isinstance(contexto, dict) else {}


def _nombre(valor: Any) -> str | None:
    """Nombre real del contexto; vacio o ausente queda `None` (regla 3)."""
    if not isinstance(valor, str):
        return None
    limpio = valor.strip()
    return limpio or None


def _texto_propuesta(fila: dict) -> str:
    """Frase que ve el dueno: dice la campana y el motivo en lenguaje llano."""
    contexto = _contexto(fila)
    tipo = fila["tipo"]
    if tipo == "incluir_publicacion":
        campana = _nombre(contexto.get("campana"))
        actual = _nombre(contexto.get("campana_actual"))
        if campana is None:
            return _INCLUIR_SIN_CAMPANA
        if actual is not None:
            # MELI CAMPANAS 02 (detalle 10): primero hay que moverla; el aviso
            # nombra las dos campanas reales.
            return f"Pásala de {actual} a {campana} y actívala"
        return f"Activa esta publicación en la campaña {campana}"
    if tipo == "mover_campana":
        actual = _nombre(contexto.get("campana_actual"))
        destino = _nombre(contexto.get("campana_destino")) or _nombre(contexto.get("campana"))
        if actual is not None and destino is not None:
            return f"Pásala de {actual} a {destino}"
        if destino is not None:
            return f"Mueve esta publicación a la campaña {destino}"
        return _MOVER_SIN_DESTINO
    if tipo == "iniciar_prueba":
        campana = _nombre(contexto.get("campana"))
        if campana is None:
            return _PRUEBA_SIN_CAMPANA
        return f"Pruébala en {campana}: no ha vendido y hay presupuesto sin usar"
    if tipo == "terminar_prueba":
        clics = contexto.get("clics_prueba")
        if isinstance(clics, int) and not isinstance(clics, bool):
            return f"Pausa este anuncio: recibió {clics} clics y no vendió"
        return _TERMINAR_SIN_CLICS
    return fila["accion_humana"]


def _frase(fila: dict) -> str:
    regla = REGLAS.get((fila["tipo"], fila["nivel"]))
    if regla is None:
        return _texto_propuesta(fila)
    return regla.frase(_contexto(fila), fila["accion_humana"])


def _roas_texto(valor: Decimal) -> str:
    """ROAS sin ceros de sobra: 6.0 -> «6», 4.5 -> «4.5»."""
    return format(valor.normalize(), "f") or "0"


def _campanas_pausadas(conn: psycopg.Connection, settings: Any) -> list[dict]:
    """Campanas destino del mapa que estan pausadas, con su nombre y ROAS reales.

    Solo aparece la linea cuando el mapa existe, la campana esta en la foto y su
    estado es `paused`; cualquier otro caso degrada sin inventar (regla 3).
    """
    try:
        mapa = campanas_meli.mapa_desde_settings(settings)
    except ValueError:
        logger.warning("cortes: mapa de campanas ilegible; sin aviso de campana")
        return []
    if mapa is None:
        return []
    destinos = (("alto", mapa.alto, mapa.roas_alto), ("medio", mapa.medio, mapa.roas_medio))
    try:
        # Savepoint propio: un fallo al leer el estado de las campanas deja sin
        # aviso, nunca sin propuestas (el llamador conserva su savepoint).
        with conn.transaction(), cursor_dict(conn) as cur:
            filas = cur.execute(
                _SQL_CAMPANAS_DESTINO,
                ([campaign_id for _grupo, campaign_id, _roas in destinos],),
            ).fetchall()
    except Exception as exc:  # noqa: BLE001 - la pantalla sigue con las propuestas
        logger.warning("cortes: estado de campanas destino ilegible: %s", scrub(str(exc)))
        return []
    estados = {fila["campaign_id"]: fila for fila in filas}
    pausadas: list[dict] = []
    for _grupo, campaign_id, roas in destinos:
        fila = estados.get(campaign_id)
        if fila is None or fila["status"] != "paused":
            continue
        nombre = _nombre(fila["nombre"]) or campaign_id
        roas_texto = _roas_texto(roas)
        pausadas.append(
            {
                "campaign_id": campaign_id,
                "nombre": nombre,
                "roas": roas_texto,
                "texto": (
                    f"{nombre} está pausada: actívala con ROAS {roas_texto} para que"
                    " Orbit pueda mandar publicaciones ahí."
                ),
            }
        )
    return pausadas


def _refrescos(resultado: Any) -> dict:
    if not isinstance(resultado, dict):
        return {}
    return resultado.get("refrescos") or {}


def _propuesta_abierta(apertura: dict, refresco: dict | None) -> dict:
    """La tarjeta con los datos del ultimo ciclo; sin refresco, los de apertura."""
    fila = apertura
    if refresco is not None:
        fila = apertura | {
            campo: refresco[campo]
            for campo in ("titulo", "accion_humana", "resumen", "dinero_en_juego", "contexto")
        }
    permalink = _contexto(fila).get("permalink") or _contexto(apertura).get("permalink")
    return {
        "id": int(fila["id"]),
        "tipo": fila["tipo"],
        "tipo_texto": etiqueta(fila["tipo"], "tipo_propuesta_meli"),
        "nivel": fila["nivel"],
        "entidad_id": fila["entidad_id"],
        "titulo": fila["titulo"],
        "accion_humana": fila["accion_humana"],
        "texto": _frase(fila),
        "resumen": fila["resumen"],
        "dinero": _texto(fila["dinero_en_juego"]),
        "moneda": fila["moneda"] or "MXN",
        "acos_objetivo_pct": _acos_sugerido(apertura, refresco),
        "permalink": _permalink_seguro(permalink),
        "abierta_el": fila["abierta_el"].isoformat() if fila["abierta_el"] else None,
        "datos_actualizados": refresco is not None,
        "estado": "abierta",
        "estado_texto": etiqueta("abierta", "estado_propuesta_meli"),
    }


def _medicion(crudo: Any) -> dict | None:
    """Medicion 14d ya guardada por el ciclo, solo con sus dos lados."""
    if not isinstance(crudo, dict):
        return None
    antes, despues = crudo.get("antes"), crudo.get("despues")
    if not isinstance(antes, dict) or not isinstance(despues, dict):
        return None
    return {"antes": antes, "despues": despues}


def _cierre(fila: dict) -> dict:
    return {
        "id": int(fila["id"]),
        "tipo": fila["tipo"],
        "tipo_texto": etiqueta(fila["tipo"], "tipo_propuesta_meli"),
        "nivel": fila["nivel"],
        "titulo": fila["titulo"],
        "resumen": fila["resumen"],
        "estado": fila["estado"],
        "estado_texto": etiqueta(fila["estado"], "estado_propuesta_meli"),
        "cerrada_el": fila["cerrada_el"].isoformat() if fila["cerrada_el"] else None,
        "cierre_motivo": fila["cierre_motivo"],
        "medicion": _medicion(fila["medicion_14d"]),
    }


def _importe(valor: Any) -> Decimal:
    try:
        return Decimal(str(valor))
    except (InvalidOperation, TypeError, ValueError):
        return Decimal(0)


def _bloqueo(crudo: Any) -> dict | None:
    if not isinstance(crudo, dict):
        return None
    causa = crudo.get("causa") or "hold_revisar_stock"
    return {
        "item_id": str(crudo.get("item_id") or ""),
        "titulo": crudo.get("titulo"),
        "permalink": _permalink_seguro(crudo.get("permalink")),
        "causa": causa,
        "causa_texto": etiqueta(causa, "causa_retencion_meli"),
        "ventas_30d": _texto(crudo.get("ventas_30d")),
        "stock": crudo.get("stock"),
    }


def _bloqueos(resultado: Any) -> list[dict]:
    if not isinstance(resultado, dict):
        return []
    crudos = resultado.get("bloqueos") or []
    if not isinstance(crudos, list):
        return []
    bloqueos = [bloqueo for bloqueo in (_bloqueo(crudo) for crudo in crudos) if bloqueo]
    # Mayor dinero en juego primero: lo detenido que mas vende se ve antes.
    return sorted(bloqueos, key=lambda fila: _importe(fila["ventas_30d"]), reverse=True)


def _frescura(fecha_corte: dt.date | None, ahora: dt.datetime) -> tuple[int | None, bool]:
    """Atraso en dias del corte contra hoy local y su aviso ambar (> 2 dias)."""
    if fecha_corte is None:
        return None, False
    atraso = max(0, (dia_local(ZONA, ahora) - fecha_corte).days)
    return atraso, atraso > DIAS_ATRASO_AVISO


def _proyecta(conn: psycopg.Connection, ahora: dt.datetime) -> dict:
    """Lecturas y armado del bloque; siempre dentro del savepoint del llamador."""
    with cursor_dict(conn) as cur:
        fecha = cur.execute(_SQL_FECHA_CORTE).fetchone()
        abiertas = cur.execute(_SQL_ABIERTAS).fetchall()
        historial = cur.execute(_SQL_HISTORIAL, (LIMITE_HISTORIAL,)).fetchall()
        ultima = cur.execute(_SQL_ULTIMO_RESULTADO).fetchone()
        ajustes = cur.execute(_SQL_SETTINGS).fetchone()

    settings = ajustes["settings"] if ajustes is not None else None
    fecha_corte = fecha["fecha_corte"] if fecha is not None else None
    resultado = ultima["resultado"] if ultima is not None else None
    refrescos = _refrescos(resultado)
    atraso, aviso = _frescura(fecha_corte, ahora)
    return {
        "visible": True,
        "disponible": True,
        "modo": MODO_VISIBLE,
        "fecha_corte": fecha_corte.isoformat() if fecha_corte is not None else None,
        "atraso_dias": atraso,
        "aviso_atraso": aviso,
        "abiertas": [_propuesta_abierta(fila, refrescos.get(str(fila["id"]))) for fila in abiertas],
        "bloqueos": _bloqueos(resultado),
        "historial": [_cierre(fila) for fila in historial],
        "campanas_pausadas": _campanas_pausadas(conn, settings),
        "total_abiertas": len(abiertas),
    }


def leer_propuestas_meli(conn: psycopg.Connection, *, ahora: dt.datetime | None = None) -> dict:
    """Bloque de Mercado Libre para `/cortes` y `/api/dashboard/chrome`.

    `ahora` solo lo inyectan las pruebas: la pantalla usa el reloj real en UTC
    y el atraso se mide en el dia local de MeLi (`America/Mexico_City`).
    """
    instante = dt.datetime.now(dt.UTC) if ahora is None else ahora
    modo = _modo_actual(conn)
    if modo != MODO_VISIBLE:
        return _vacio(modo, visible=False)
    try:
        with conn.transaction():
            datos = _proyecta(conn, instante)
    except Exception as exc:  # noqa: BLE001 - savepoint real, no un except cosmico
        logger.warning("cortes: propuestas de MeLi Ads ilegibles: %s", scrub(str(exc)))
        vacio = _vacio(modo, visible=True)
        vacio["disponible"] = False
        return vacio
    return datos
