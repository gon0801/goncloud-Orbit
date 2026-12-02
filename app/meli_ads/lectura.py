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
from app.meli_ads.modo import modo_vigente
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
SELECT p.id, p.tipo, p.nivel, p.entidad_id, p.titulo, p.accion_humana, p.resumen,
       p.dinero_en_juego, p.moneda::text AS moneda, p.valores_sugeridos, p.contexto,
       p.abierta_el, a.campaign_id AS campana_id, c.nombre AS campana_nombre,
       c.status AS campana_status
  FROM meli_ads_propuesta p
  LEFT JOIN v_meli_ads_anuncio_estado_actual a
         ON p.nivel = 'item' AND a.item_id = p.entidad_id
  LEFT JOIN v_meli_ads_campana_estado_actual c ON c.campaign_id = a.campaign_id
 WHERE p.estado = 'abierta' AND p.modo = 'live'
 ORDER BY p.abierta_el DESC, p.id DESC
"""
_SQL_HISTORIAL = """
SELECT id, tipo, nivel, entidad_id, titulo, resumen, estado, dinero_en_juego,
       moneda::text AS moneda, cerrada_el, cierre_motivo, medicion_14d
  FROM meli_ads_propuesta
 WHERE estado <> 'abierta' AND modo = 'live'
 ORDER BY cerrada_el DESC NULLS LAST, id DESC
 LIMIT %s
"""
_SQL_BLOQUEOS = """
SELECT resultado
  FROM meli_ads_evaluacion
 WHERE modo = 'live'
 ORDER BY id DESC
 LIMIT 1
"""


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


def _acos_sugerido(fila: dict) -> str | None:
    """ACoS objetivo que el operador debe configurar, si la propuesta lo trae.

    Solo la propuesta de campana lo guarda (`politica._ajustar_acos_campana`);
    la variante sin ventas pide revisar una pausa y deja `acos_target` en
    `None`, asi que aqui tambien queda `None` y la pantalla no inventa un
    porcentaje que no existe (regla 3).
    """
    if fila["tipo"] != "ajustar_acos_margen" or fila["nivel"] != "campaign":
        return None
    return _texto(_sugeridos(fila).get("acos_target"))


def _contexto(fila: dict) -> dict:
    contexto = fila.get("contexto")
    return contexto if isinstance(contexto, dict) else {}


ESTADO_CAMPANA = {"active": "activa", "paused": "pausada"}


def _campana_actual(fila: dict) -> str | None:
    """Campana de hoy de la publicacion, con su estado en palabras.

    Sale de la foto vigente y no de la propuesta: una propuesta de publicacion
    vieja tambien dice donde vive el anuncio. Sin foto queda `None`.
    """
    if fila["nivel"] != "item" or not fila.get("campana_id"):
        return None
    nombre = fila.get("campana_nombre") or fila["campana_id"]
    estado = ESTADO_CAMPANA.get(fila.get("campana_status") or "", "sin estado conocido")
    return f"{nombre} ({estado})"


def _propuesta_abierta(fila: dict) -> dict:
    return {
        "campana_actual": _campana_actual(fila),
        "id": int(fila["id"]),
        "tipo": fila["tipo"],
        "tipo_texto": etiqueta(fila["tipo"], "tipo_propuesta_meli"),
        "nivel": fila["nivel"],
        "entidad_id": fila["entidad_id"],
        "titulo": fila["titulo"],
        "accion_humana": fila["accion_humana"],
        "resumen": fila["resumen"],
        "dinero": _texto(fila["dinero_en_juego"]),
        "moneda": fila["moneda"] or "MXN",
        "acos_objetivo_pct": _acos_sugerido(fila),
        "permalink": _permalink_seguro(_contexto(fila).get("permalink")),
        "abierta_el": fila["abierta_el"].isoformat() if fila["abierta_el"] else None,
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
        ultima = cur.execute(_SQL_BLOQUEOS).fetchone()

    fecha_corte = fecha["fecha_corte"] if fecha is not None else None
    atraso, aviso = _frescura(fecha_corte, ahora)
    return {
        "visible": True,
        "disponible": True,
        "modo": MODO_VISIBLE,
        "fecha_corte": fecha_corte.isoformat() if fecha_corte is not None else None,
        "atraso_dias": atraso,
        "aviso_atraso": aviso,
        "abiertas": [_propuesta_abierta(fila) for fila in abiertas],
        "bloqueos": _bloqueos(ultima["resultado"] if ultima is not None else None),
        "historial": [_cierre(fila) for fila in historial],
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
