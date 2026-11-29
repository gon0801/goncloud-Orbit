"""Descarte manual de una propuesta de MeLi Ads (MELI ADS 01, M4).

El descarte es del DUENO: cierra una propuesta `abierta` del modo `live` con
actor, fecha y vencimiento del cooldown (`descartada_hasta`), y NUNCA borra la
fila (el trigger de 0106 lo impide: la historia de lo propuesto es rastro).
Corre con `ORBIT_DSN_ADMIN` desde `POST /api/ads-optimizer/meli-ads/
propuestas/{id}/descartar`; el endpoint solo traduce las excepciones a
401/404/409/422.
"""

from __future__ import annotations

import datetime as dt

import psycopg

from app.dia_cerrado import dia_local

DIAS_DESCARTE_DEFAULT = 30
DIAS_MIN = 1
DIAS_MAX = 365

_SQL_DESCARTAR = """
UPDATE meli_ads_propuesta
   SET estado = 'descartada',
       cerrada_el = %s,
       descartada_por = %s,
       descartada_hasta = %s
 WHERE id = %s AND estado = 'abierta' AND modo = 'live'
 RETURNING id, descartada_hasta
"""
_SQL_ESTADO = "SELECT estado, modo FROM meli_ads_propuesta WHERE id = %s"


class DescarteInvalido(Exception):
    """Dias fuera de [1, 365] o actor vacio (422)."""


class PropuestaNoEncontrada(Exception):
    """La propuesta no existe (404)."""


class PropuestaNoDescartable(Exception):
    """Ya cerrada o fuera del modo live (409)."""


def descartar_propuesta(
    conn: psycopg.Connection,
    propuesta_id: int,
    *,
    dias: int = DIAS_DESCARTE_DEFAULT,
    actor: str,
    ahora: dt.datetime | None = None,
) -> dict:
    """Cierra una propuesta abierta y `live`; devuelve su vencimiento."""
    if isinstance(dias, bool) or not isinstance(dias, int) or not DIAS_MIN <= dias <= DIAS_MAX:
        raise DescarteInvalido(f"dias debe ser un entero entre {DIAS_MIN} y {DIAS_MAX}")
    actor_limpio = (actor or "").strip()
    if not actor_limpio:
        raise DescarteInvalido("el descarte exige un actor no vacio")
    if isinstance(propuesta_id, bool) or not isinstance(propuesta_id, int) or propuesta_id < 1:
        raise DescarteInvalido("la propuesta debe tener un id entero positivo")
    ahora = dt.datetime.now(dt.UTC) if ahora is None else ahora
    if ahora.tzinfo is None:
        raise DescarteInvalido("ahora debe ser tz-aware (UTC)")
    hasta = dia_local("meli", ahora) + dt.timedelta(days=dias)

    with conn.transaction():
        fila = conn.execute(_SQL_DESCARTAR, (ahora, actor_limpio, hasta, propuesta_id)).fetchone()
    if fila is not None:
        return {"id": fila[0], "estado": "descartada", "descartada_hasta": fila[1]}

    actual = conn.execute(_SQL_ESTADO, (propuesta_id,)).fetchone()
    if actual is None:
        raise PropuestaNoEncontrada(f"la propuesta {propuesta_id} no existe")
    estado, modo = actual
    if modo != "live":
        raise PropuestaNoDescartable(
            f"la propuesta {propuesta_id} es del modo {modo}: solo se descartan las de live"
        )
    raise PropuestaNoDescartable(f"la propuesta {propuesta_id} ya esta {estado}")
