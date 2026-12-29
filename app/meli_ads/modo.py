"""Cambio atomico de modo de MeLi Ads 01 (MELI ADS 01, M4).

`cambia_modo_meli_ads` es el UNICO camino que escribe
`config_version.settings["meli_ads_propuestas_modo"]` (regla 1: una decision,
un dueno). Corre con `ORBIT_DSN_ADMIN` y en una sola transaccion con el candado
`pg_advisory_xact_lock(hashtext('meli-ads-modo'))`, el MISMO que toma
`app.meli_ads.ciclo`: un ciclo en vuelo y un cambio de modo nunca se cruzan.

Al pasar `shadow -> live` las propuestas abiertas de `shadow` se cierran como
`obsoleta` con `cierre_motivo = 'cambio_modo'` (NUNCA `descartada`: descartar
abriria un cooldown de 30 dias que no corresponde). Asi `live` arranca limpio
el mismo dia. Bajar de `live` a `shadow`/`off` NO toca las filas `live`: el
modo es el dueno del cierre y el operador conserva su historia.
"""

from __future__ import annotations

import datetime as dt

import psycopg

from app.config_write import config_vigente_id, guarda_config
from app.meli_ads.modo_config import CLAVE_MELI_ADS_MODO, MODOS_MELI_ADS

CANDADO_MODO = "meli-ads-modo"
SQL_CANDADO_MODO = "SELECT pg_advisory_xact_lock(hashtext('meli-ads-modo'))"
_SQL_SETTINGS = "SELECT settings FROM config_version ORDER BY id DESC LIMIT 1"
_SQL_CIERRA_SHADOW = """
WITH cerradas AS (
    UPDATE meli_ads_propuesta
       SET estado = 'obsoleta', cerrada_el = %s, cierre_motivo = 'cambio_modo'
     WHERE modo = 'shadow' AND estado = 'abierta'
 RETURNING id
)
SELECT count(*) FROM cerradas
"""


class ModoInvalido(Exception):
    """Modo fuera del vocabulario o falta la config base (uso invalido)."""


def modo_vigente(conn: psycopg.Connection) -> str:
    """Modo de MeLi Ads desde la config vigente. Fail-closed: `off`."""
    fila = conn.execute(_SQL_SETTINGS).fetchone()
    settings = fila[0] if fila is not None else None
    if not isinstance(settings, dict):
        return "off"
    valor = settings.get(CLAVE_MELI_ADS_MODO)
    return valor if isinstance(valor, str) and valor in MODOS_MELI_ADS else "off"


def cambia_modo_meli_ads(
    conn: psycopg.Connection,
    *,
    modo: str,
    actor: str,
    razon: str = "",
    ahora: dt.datetime | None = None,
) -> dict:
    """Persiste el modo y cierra las abiertas de `shadow` al encender `live`."""
    if modo not in MODOS_MELI_ADS:
        raise ModoInvalido(f"modo debe ser off, shadow o live, llego {modo!r}")
    actor_limpio = (actor or "").strip()
    if not actor_limpio:
        raise ModoInvalido("el cambio de modo exige un actor no vacio")
    ahora = dt.datetime.now(dt.UTC) if ahora is None else ahora
    if ahora.tzinfo is None:
        raise ModoInvalido("ahora debe ser tz-aware (UTC)")

    with conn.transaction():
        conn.execute(SQL_CANDADO_MODO)
        actual = modo_vigente(conn)
        if actual == modo:
            return {
                "modo": modo,
                "cambio": False,
                "cerradas": 0,
                "config_version_id": config_vigente_id(conn),
            }
        base = config_vigente_id(conn)
        if base is None:
            raise ModoInvalido("no hay config_version vigente: no se puede fijar el modo")
        cerradas = 0
        if actual == "shadow" and modo == "live":
            cerradas = int(conn.execute(_SQL_CIERRA_SHADOW, (ahora,)).fetchone()[0])
        firma = actor_limpio if not razon.strip() else f"{actor_limpio} ({razon.strip()})"
        guardado = guarda_config(
            conn,
            platform="meli",
            base_config_version_id=base,
            ahora=ahora,
            actor=firma,
            confirma=False,
            meli_ads_propuestas_modo=modo,
        )
    return {
        "modo": modo,
        "cambio": True,
        "cerradas": cerradas,
        "config_version_id": guardado["config_version_id"],
        "label": guardado["label"],
    }
