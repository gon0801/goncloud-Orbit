"""Motor de pujas, etapa 1 (plan 2026-12-31-motor-cierre-etapa-1).

Cada prueba entra por `app.cycle.atender_plataforma` contra PostgreSQL
desechable con TODAS las migraciones y Amazon simulado con
`httpx.MockTransport`. Datos sinteticos. El ciclo corre con el rol
`app_decide`, como en produccion: la siembra, como superusuario.
"""

from __future__ import annotations

import json

from test_arreglos05_a_ciclo import REMOTO_INICIAL, _db
from test_cycle_apply import secrets_falsos  # noqa: F401 - fixture de la fabrica real
from test_motor_seis_arreglos import (
    DIA,
    HOY,
    _AmazonCortes,
    _atiende_cortes,
    _como_app_decide,  # noqa: F401 - fixture autouse: el ciclo corre como app_decide
    _encola_y_deja_solo_el_bloqueo,
    _mundo_bloqueo,
    _skip_db,
)


# Punto 7: la espera por proteccion se ve en las notas
@_skip_db
def test_e7_la_espera_por_proteccion_aparece_en_las_notas():
    with _db("orbit_e1_7") as (conn, _extra):
        mundo = _mundo_bloqueo(conn, cubierto_hasta=HOY - 2 * DIA)
        amazon = _AmazonCortes(**REMOTO_INICIAL)
        _encola_y_deja_solo_el_bloqueo(conn, mundo, amazon)

        ciclo = _atiende_cortes(conn, amazon)

        liberados = json.loads(ciclo.notes)["apply"]["cortes_liberados"]
        assert liberados["espera_proteccion"] == 1
