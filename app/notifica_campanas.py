"""Despacho IO de los avisos diarios de campana (BIDS 02, V.4).

Desactivado en Telegram: estos avisos operativos viven en Orbit (`/salud` y
Donde poner el dinero via `app/avisos_campana.py`). Telegram queda reservado
para fallos y urgencias.
"""

from __future__ import annotations


def avisar_campanas(conn, hoy=None, *, solo=None):
    """No-op silencioso: los avisos diarios de campana ya no se envian por
    Telegram; siguen calculandose para la pantalla web en `app/avisos_campana.py`."""
    del conn, hoy, solo
    return {}
