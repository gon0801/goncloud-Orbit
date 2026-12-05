"""PROMOCIONES 01 P6: cierre por observacion de `promo_accion`.

Entrada real: `cerrar_acciones_por_observacion(conn, run_id)` y, en la prueba
de integracion, `ingesta_promos(conn, "meli", cliente=...)` que la llama al
final. La red de la ingesta es un cliente falso con las tres lecturas de MeLi.

Cubre: pending de MeLi como activa, comparacion del precio pedido, "no vista"
(publicacion saltada) no cierra nada, relampago terminado antes de la lectura,
acciones anteriores a `terminada_sin_observar`, margen de 2 minutos y huerfana
de mas de 5 minutos cerrada por la lectura.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

import psycopg
import pytest

from app.promos.acciones import cerrar_acciones_por_observacion
from app.promos.meli import ingesta_promos
from tests.helpers.pg import db_desde_template, pg_disponible
from tests.helpers.promos01 import corrida, promo

pytestmark = pytest.mark.skipif(not pg_disponible(), reason="sin Postgres local")

PROMO = "P-MLM1"
AHORA = dt.datetime.now(dt.UTC).replace(microsecond=0)


@pytest.fixture
def base():
    with db_desde_template("orbit_promos_p6_cie", autocommit=True) as (conn, _dsn):
        yield conn


def _accion(
    conn,
    *,
    externo: str,
    accion: str = "aceptar",
    estado: str = "aceptada",
    precio: str | None = "1100",
    sellada_en: dt.datetime | None,
    creada_en: dt.datetime | None = None,
) -> int:
    fila = conn.execute(
        "INSERT INTO promo_accion"
        " (platform, promo_ref, clave_oferta, externo, accion, estado, modo,"
        "  precio_pedido, precio_pedido_currency, creada_en)"
        " VALUES ('meli', %s, '', %s, %s, 'pendiente', 'live', %s, %s, %s)"
        " RETURNING id",
        (
            PROMO,
            externo,
            accion,
            Decimal(precio) if precio is not None else None,
            "MXN" if precio is not None else None,
            creada_en or sellada_en or AHORA,
        ),
    ).fetchone()
    pid = int(fila[0])
    if estado != "pendiente":
        assert sellada_en is not None
        conn.execute(
            "UPDATE promo_accion SET estado = %s, acuse = '{}'::jsonb, sellada_en = %s"
            " WHERE id = %s",
            (estado, sellada_en, pid),
        )
    return pid


def _corrida_con_observacion(
    conn, *, externo: str, estado: str, precio_promo: str | None, fin: dt.datetime | None = None
) -> tuple[int, dt.datetime]:
    fin_corrida = AHORA
    run = corrida(conn, platform="meli", finished_at=fin_corrida)
    promo(
        conn,
        run_id=run,
        promo_ref=PROMO,
        tipo="DEAL",
        externo=externo,
        estado=estado,
        precio_promo=precio_promo,
        fin=fin,
        observed_at=fin_corrida,
        precio_min="470.84",
        precio_max="1129.54",
        precio_sugerido="1000.00",
    )
    return run, fin_corrida - dt.timedelta(minutes=4)


def test_pending_de_meli_cuenta_como_activa(base):
    conn = base
    run, started = _corrida_con_observacion(
        conn, externo="MLM1", estado="pendiente", precio_promo="1100"
    )
    pid = _accion(conn, externo="MLM1", sellada_en=started - dt.timedelta(minutes=3))
    cuenta = cerrar_acciones_por_observacion(conn, run)
    assert cuenta["observada_activa"] == 1
    assert (
        conn.execute("SELECT estado FROM promo_accion WHERE id = %s", (pid,)).fetchone()[0]
        == "observada_activa"
    )


def test_precio_observado_distinto_no_activa(base):
    conn = base
    run, started = _corrida_con_observacion(
        conn, externo="MLM1", estado="activa", precio_promo="900"
    )
    pid = _accion(conn, externo="MLM1", sellada_en=started - dt.timedelta(minutes=3))
    cerrar_acciones_por_observacion(conn, run)
    assert (
        conn.execute("SELECT estado FROM promo_accion WHERE id = %s", (pid,)).fetchone()[0]
        == "observada_no_activa"
    )


def test_no_vista_no_cierra_nada(base):
    conn = base
    run = corrida(conn, platform="meli", finished_at=AHORA)
    # La publicacion MLM1 no aparece en esta corrida (se salto).
    started = AHORA - dt.timedelta(minutes=4)
    pid = _accion(conn, externo="MLM1", sellada_en=started - dt.timedelta(minutes=3))
    cerrar_acciones_por_observacion(conn, run)
    assert (
        conn.execute("SELECT estado FROM promo_accion WHERE id = %s", (pid,)).fetchone()[0]
        == "aceptada"
    )


def test_relampago_terminado_antes_de_la_lectura(base):
    conn = base
    inicio = AHORA - dt.timedelta(minutes=4)
    run, started = _corrida_con_observacion(
        conn,
        externo="MLM1",
        estado="terminada",
        precio_promo=None,
        fin=inicio - dt.timedelta(minutes=1),
    )
    pid = _accion(conn, externo="MLM1", sellada_en=started - dt.timedelta(minutes=3))
    cerrar_acciones_por_observacion(conn, run)
    assert (
        conn.execute("SELECT estado FROM promo_accion WHERE id = %s", (pid,)).fetchone()[0]
        == "terminada_sin_observar"
    )


def test_anteriores_cierran_terminada_sin_observar(base):
    conn = base
    run, started = _corrida_con_observacion(
        conn, externo="MLM1", estado="candidata", precio_promo=None
    )
    sello = started - dt.timedelta(minutes=3)
    aceptar = _accion(conn, externo="MLM1", sellada_en=sello)
    salir = _accion(
        conn,
        externo="MLM1",
        accion="salir",
        estado="enviada_sin_acuse",
        precio=None,
        sellada_en=sello + dt.timedelta(minutes=1),
    )
    cerrar_acciones_por_observacion(conn, run)
    estados = dict(
        conn.execute(
            "SELECT id, estado FROM promo_accion WHERE id = ANY(%s)", ([aceptar, salir],)
        ).fetchall()
    )
    assert estados[aceptar] == "terminada_sin_observar"
    assert estados[salir] == "observada_no_activa"


def test_margen_de_dos_minutos_no_juzga(base):
    conn = base
    run, started = _corrida_con_observacion(
        conn, externo="MLM1", estado="activa", precio_promo="1100"
    )
    pid = _accion(conn, externo="MLM1", sellada_en=started - dt.timedelta(minutes=1))
    cerrar_acciones_por_observacion(conn, run)
    assert (
        conn.execute("SELECT estado FROM promo_accion WHERE id = %s", (pid,)).fetchone()[0]
        == "aceptada"
    )


def test_huerfana_pendiente_la_cierra_la_lectura(base):
    conn = base
    run = corrida(conn, platform="meli", finished_at=AHORA)
    ahora_real = conn.execute("SELECT now()").fetchone()[0]
    vieja = _accion(
        conn,
        externo="MLM-ORF",
        estado="pendiente",
        sellada_en=None,
        creada_en=ahora_real - dt.timedelta(minutes=6),
    )
    cerrar_acciones_por_observacion(conn, run)
    assert (
        conn.execute("SELECT estado FROM promo_accion WHERE id = %s", (vieja,)).fetchone()[0]
        == "terminada_sin_observar"
    )


class _ClienteFalso:
    """Las tres lecturas de MeLi (forma real de `extraer.sh`)."""

    ultimo_estado = None
    ultimo_retry_after = None

    def get(self, path, params=None):
        if path == "/users/me":
            return {"id": 135734858}, AHORA
        if path == "/seller-promotions/users/135734858":
            return {
                "results": [{"id": PROMO, "type": "DEAL", "name": "Descuentos"}],
                "paging": {"total": 1},
            }, AHORA
        if path == f"/seller-promotions/promotions/{PROMO}/items":
            return {
                "results": [
                    {
                        "id": "MLM1",
                        "type": "DEAL",
                        "status": "started",
                        "price": 1100,
                        "original_price": 1189,
                    }
                ],
                "paging": {},
            }, AHORA
        raise AssertionError(f"GET inesperado {path}")

    def get_lista(self, path, params=None):
        assert path == "/seller-promotions/items/MLM1"
        return [
            {
                "id": "REF-1",
                "type": "DEAL",
                "status": "started",
                "price": 1100,
                "original_price": 1189,
            }
        ], AHORA


def test_ingesta_promos_llama_al_cierre(base):
    """La funcion de entrada real (`ingesta_promos`) cierra la accion al ingerir."""
    conn = base
    ahora_real = conn.execute("SELECT now()").fetchone()[0]
    pid = _accion(
        conn,
        externo="MLM1",
        sellada_en=ahora_real - dt.timedelta(minutes=6),
        creada_en=ahora_real - dt.timedelta(minutes=6),
    )
    resultado = ingesta_promos(conn, "meli", cliente=_ClienteFalso(), ahora=dt.datetime.now(dt.UTC))
    assert resultado.ok is True
    assert (
        conn.execute("SELECT estado FROM promo_accion WHERE id = %s", (pid,)).fetchone()[0]
        == "observada_activa"
    )


def test_ingesta_promos_cierra_durable_sin_autocommit():
    """Con la conexion real (sin autocommit) el cierre se ve desde otra conexion."""
    with db_desde_template("orbit_promos_p6_cie_durable", autocommit=False) as (conn, dsn):
        observador = psycopg.connect(dsn, autocommit=True)
        try:
            ahora_real = observador.execute("SELECT now()").fetchone()[0]
            pid = _accion(
                conn,
                externo="MLM1",
                sellada_en=ahora_real - dt.timedelta(minutes=6),
                creada_en=ahora_real - dt.timedelta(minutes=6),
            )
            conn.commit()
            resultado = ingesta_promos(
                conn, "meli", cliente=_ClienteFalso(), ahora=dt.datetime.now(dt.UTC)
            )
            assert resultado.ok is True
            estado = observador.execute(
                "SELECT estado FROM promo_accion WHERE id = %s", (pid,)
            ).fetchone()[0]
            assert estado == "observada_activa"
        finally:
            observador.close()
