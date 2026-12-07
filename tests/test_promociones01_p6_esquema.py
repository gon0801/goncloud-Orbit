"""PROMOCIONES 01 P6: migracion 0110 (`promo_accion`), triggers, indices y roles.

Aplica la cadena canonica completa (la crea `tests/helpers/pg.py`) y comprueba:

- columnas del diseno, incluida la ventana de Amazon para P7;
- CHECKs de la pareja precio/moneda, "salir" sin precio y ventana coherente;
- el trigger de nacimiento (solo `pendiente`, sin sellos, "aceptar" exige live);
- la progresion de estados con sus roles (`app_admin` sella, `app_ingest`
  cierra por observacion, la huerfana solo a los 5 minutos);
- los dos indices unicos que impiden doble clic y doble accion;
- la reversa: vuelve atras sin filas y se niega con filas.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal
from pathlib import Path

import psycopg
import pytest
from psycopg.types.json import Jsonb

from tests.helpers.pg import db_desde_template, pg_disponible

RAIZ = Path(__file__).resolve().parents[1]
REVERSA = RAIZ / "migrations" / "0110_reversa_promociones01_acciones.sql"

pytestmark = pytest.mark.skipif(not pg_disponible(), reason="sin Postgres local")


def _ahora(conn) -> dt.datetime:
    """Reloj de la BD al ejecutar la prueba, nunca el de la importacion.

    La importacion de modulos ocurre al recolectar; en una suite larga un
    `AHORA` congelado envejece frente al `now()` del trigger de los 5 minutos
    y el pendiente que la prueba cree de 1 minuto ya es viejo.
    """
    return conn.execute("SELECT now()").fetchone()[0].astimezone(dt.UTC).replace(microsecond=0)


@pytest.fixture
def base():
    with db_desde_template("orbit_promos_p6_esq", autocommit=True) as (conn, _dsn):
        yield conn


def _columnas(conn) -> set[str]:
    return {
        fila[0]
        for fila in conn.execute(
            "SELECT column_name FROM information_schema.columns"
            " WHERE table_schema = 'public' AND table_name = 'promo_accion'"
        ).fetchall()
    }


def _insertar(conn, **cambios) -> int:
    valores = {
        "platform": "meli",
        "promo_ref": "P-MLM1",
        "clave_oferta": "",
        "externo": "MLM1",
        "accion": "aceptar",
        "estado": "pendiente",
        "modo": "live",
        "precio_pedido": Decimal("1129.54"),
        "precio_pedido_currency": "MXN",
        "ventana_inicio": None,
        "ventana_fin": None,
        "acuse": None,
        "motivo": None,
        "creada_en": _ahora(conn),
        "sellada_en": None,
    }
    if cambios.get("accion") == "salir" and "precio_pedido" not in cambios:
        valores["precio_pedido"] = None
        valores["precio_pedido_currency"] = None
    valores.update(cambios)
    if valores.get("acuse") is not None and not isinstance(valores["acuse"], Jsonb):
        valores["acuse"] = Jsonb(valores["acuse"])
    columnas = ", ".join(valores)
    marcadores = ", ".join(["%s"] * len(valores))
    return int(
        conn.execute(
            f"INSERT INTO promo_accion ({columnas}) VALUES ({marcadores}) RETURNING id",
            tuple(valores.values()),
        ).fetchone()[0]
    )


def test_0110_crea_las_columnas_del_diseno(base):
    columnas = _columnas(base)
    assert {
        "id",
        "platform",
        "promo_ref",
        "clave_oferta",
        "externo",
        "accion",
        "estado",
        "modo",
        "precio_pedido",
        "precio_pedido_currency",
        "ventana_inicio",
        "ventana_fin",
        "acuse",
        "motivo",
        "creada_en",
        "sellada_en",
    } <= columnas


def test_0110_crea_triggers_e_indices(base):
    triggers = {
        fila[0]
        for fila in base.execute(
            "SELECT tgname FROM pg_trigger WHERE tgrelid = 'public.promo_accion'::regclass"
            " AND NOT tgisinternal"
        ).fetchall()
    }
    assert {
        "promo_accion_nacimiento",
        "promo_accion_sella_transicion",
        "promo_accion_append_only_truncate",
    } <= triggers
    indices = {
        fila[0]: fila[1]
        for fila in base.execute(
            "SELECT indexname, indexdef FROM pg_indexes WHERE tablename = 'promo_accion'"
        ).fetchall()
    }
    assert "estado = 'pendiente'" in indices["promo_accion_pendiente_unico"]
    assert (
        "estado = ANY (ARRAY['pendiente'::text, 'aceptada'::text, 'enviada_sin_acuse'::text])"
        in indices["promo_accion_efectiva_unica"]
    ) or ("estado IN" in indices["promo_accion_efectiva_unica"])


def test_0110_conserva_los_privilegios_y_roles(base):
    assert base.execute(
        "SELECT has_table_privilege('app_admin', 'promo_accion', 'INSERT')"
    ).fetchone()[0]
    assert base.execute(
        "SELECT has_column_privilege('app_ingest', 'promo_accion', 'estado', 'UPDATE')"
    ).fetchone()[0]
    assert base.execute(
        "SELECT has_column_privilege('app_admin', 'promo_accion', 'acuse', 'UPDATE')"
    ).fetchone()[0]
    assert base.execute(
        "SELECT has_table_privilege('app_read', 'promo_accion', 'SELECT')"
    ).fetchone()[0]
    for rol, privilegio in (
        ("app_read", "INSERT"),
        ("app_ingest", "INSERT"),
        ("app_admin", "DELETE"),
    ):
        assert (
            base.execute(
                "SELECT has_table_privilege(%s, 'promo_accion', %s)", (rol, privilegio)
            ).fetchone()[0]
            is False
        )


def test_nace_solo_pendiente_y_sin_sellos(base):
    with pytest.raises(psycopg.errors.CheckViolation, match="nace `pendiente`"):
        _insertar(base, estado="aceptada")
    with pytest.raises(psycopg.errors.CheckViolation, match="nace sin sellos"):
        _insertar(base, acuse={"x": 1})


def test_aceptar_exige_modo_live(base):
    with pytest.raises(psycopg.errors.CheckViolation, match="exige modo live"):
        _insertar(base, modo="off")


def test_salir_no_lleva_precio_y_aceptar_lo_exige(base):
    with pytest.raises(psycopg.errors.CheckViolation):
        _insertar(base, precio_pedido_currency=None)
    with pytest.raises(psycopg.errors.CheckViolation, match="aceptar_con_precio"):
        _insertar(base, precio_pedido=None, precio_pedido_currency=None)
    with pytest.raises(psycopg.errors.CheckViolation):
        _insertar(
            base,
            accion="salir",
            precio_pedido=Decimal("100"),
            precio_pedido_currency="MXN",
        )
    _insertar(base, accion="salir", precio_pedido=None, precio_pedido_currency=None)


def test_moneda_de_la_plataforma(base):
    with pytest.raises(psycopg.errors.CheckViolation, match="moneda_de_la_plataforma"):
        _insertar(base, platform="amazon_us", precio_pedido_currency="MXN")
    _insertar(
        base,
        platform="amazon_us",
        externo="SKU-1",
        precio_pedido_currency="USD",
        ventana_inicio=_ahora(base) + dt.timedelta(days=1),
        ventana_fin=_ahora(base) + dt.timedelta(days=2),
    )


def test_ventana_de_p7_ambas_o_ninguna_y_en_orden(base):
    with pytest.raises(psycopg.errors.CheckViolation, match="ventana_pareja"):
        _insertar(base, ventana_inicio=_ahora(base))
    with pytest.raises(psycopg.errors.CheckViolation, match="ventana_orden"):
        _insertar(
            base,
            ventana_inicio=_ahora(base) + dt.timedelta(days=2),
            ventana_fin=_ahora(base) + dt.timedelta(days=1),
        )
    _insertar(
        base,
        ventana_inicio=_ahora(base) + dt.timedelta(days=1),
        ventana_fin=_ahora(base) + dt.timedelta(days=2),
    )


def test_progresion_de_estados_y_roles(base):
    pid = _insertar(base)
    base.execute(
        "UPDATE promo_accion SET estado = 'aceptada', acuse = '{\"ok\": true}'::jsonb,"
        " sellada_en = %s WHERE id = %s",
        (_ahora(base), pid),
    )
    assert base.execute("SELECT estado FROM promo_accion WHERE id = %s", (pid,)).fetchone()[0] == (
        "aceptada"
    )
    # Lectura por observacion: app_ingest (aqui superusuario) cierra.
    base.execute(
        "UPDATE promo_accion SET estado = 'observada_activa', sellada_en = %s WHERE id = %s",
        (_ahora(base), pid),
    )
    # Terminal: no se toca ni con un UPDATE que solo cambie el motivo.
    with pytest.raises(psycopg.errors.RestrictViolation, match="terminal"):
        base.execute("UPDATE promo_accion SET motivo = 'otra' WHERE id = %s", (pid,))


def test_salto_de_estado_imposible(base):
    pid = _insertar(base)
    with pytest.raises(psycopg.errors.CheckViolation, match="fuera de la progresion"):
        base.execute("UPDATE promo_accion SET estado = 'superada' WHERE id = %s", (pid,))


def test_superada_solo_desde_efectiva(base):
    pid = _insertar(base, estado="pendiente")
    base.execute(
        "UPDATE promo_accion SET estado = 'aceptada', acuse = '{\"ok\": true}'::jsonb,"
        " sellada_en = %s WHERE id = %s",
        (_ahora(base), pid),
    )
    base.execute("UPDATE promo_accion SET estado = 'superada' WHERE id = %s", (pid,))
    assert (
        base.execute("SELECT estado FROM promo_accion WHERE id = %s", (pid,)).fetchone()[0]
        == "superada"
    )


def test_identidad_y_precio_inmutables(base):
    pid = _insertar(base)
    with pytest.raises(psycopg.errors.RestrictViolation, match="inmutables"):
        base.execute("UPDATE promo_accion SET precio_pedido = 1000 WHERE id = %s", (pid,))
    with pytest.raises(psycopg.errors.RestrictViolation, match="inmutables"):
        base.execute("UPDATE promo_accion SET externo = 'MLM2' WHERE id = %s", (pid,))


def test_huerfana_solo_despues_de_cinco_minutos(base):
    ahora = _ahora(base)
    nueva = _insertar(base, externo="MLM-NUEVA", creada_en=ahora - dt.timedelta(minutes=1))
    vieja = _insertar(base, externo="MLM-VIEJA", creada_en=ahora - dt.timedelta(minutes=6))
    with pytest.raises(psycopg.errors.CheckViolation, match="< 5 minutos"):
        base.execute(
            "UPDATE promo_accion SET estado = 'terminada_sin_observar' WHERE id = %s", (nueva,)
        )
    base.execute(
        "UPDATE promo_accion SET estado = 'terminada_sin_observar' WHERE id = %s", (vieja,)
    )


def test_dos_indices_unicos(base):
    _insertar(base, externo="MLM-A")
    with pytest.raises(psycopg.errors.UniqueViolation):
        _insertar(base, externo="MLM-A")  # indice 1: dos llamadas en vuelo
    _insertar(base, externo="MLM-B")
    base.execute(
        "UPDATE promo_accion SET estado = 'aceptada', acuse = '{}'::jsonb, sellada_en = %s"
        " WHERE externo = 'MLM-B'",
        (_ahora(base),),
    )
    with pytest.raises(psycopg.errors.UniqueViolation):
        _insertar(base, externo="MLM-B")  # indice 2: doble Aplicar
    _insertar(base, accion="salir", externo="MLM-B")  # Salir si puede


def test_app_ingest_no_sella_el_acuse_pero_si_cierra(base):
    pid = _insertar(base, externo="MLM-ROL")
    base.execute("SET ROLE app_ingest")
    try:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            base.execute(
                "UPDATE promo_accion SET estado = 'aceptada', acuse = '{}'::jsonb WHERE id = %s",
                (pid,),
            )
    finally:
        base.execute("RESET ROLE")
    base.execute(
        "UPDATE promo_accion SET estado = 'aceptada', acuse = '{}'::jsonb, sellada_en = %s"
        " WHERE id = %s",
        (_ahora(base), pid),
    )
    base.execute("SET ROLE app_ingest")
    try:
        base.execute("UPDATE promo_accion SET estado = 'observada_activa' WHERE id = %s", (pid,))
    finally:
        base.execute("RESET ROLE")


def test_reversa_sin_datos_vuelve_atras(base):
    base.execute(REVERSA.read_text(encoding="utf-8"))
    assert base.execute("SELECT to_regclass('public.promo_accion')").fetchone()[0] is None


def test_reversa_con_datos_se_niega(base):
    _insertar(base)
    with pytest.raises(psycopg.errors.RestrictViolation) as excinfo:
        base.execute(REVERSA.read_text(encoding="utf-8"))
    assert "reversa 0110" in str(excinfo.value)
    assert base.execute("SELECT to_regclass('public.promo_accion')").fetchone()[0]
