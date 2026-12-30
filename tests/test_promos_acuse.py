"""MELI FIXES 03 2.3: una sola lectura de la respuesta al escribir promociones.

Entrada real: `acciones.aplicar_accion` con transporte falso, para POST y
DELETE de Mercado Libre y los dos PATCH de Amazon. La tabla es la conducta de
la base `a394e866`; el `estado_http` (que `aplicar_accion` no devuelve) se
compara con el volcado de paridad del PR.
"""

from __future__ import annotations

import threading
from decimal import Decimal

import httpx
import psycopg
import pytest

from app.promos import acciones, acciones_amazon
from tests import test_promociones01_p6_aplicar as meli
from tests import test_promociones01_p7_escritura as amazon
from tests.helpers.pg import db_desde_template, pg_disponible
from tests.helpers.promos01 import cuenta

pytestmark = pytest.mark.skipif(not pg_disponible(), reason="sin Postgres local")

OK = "aceptada"
NO = "rechazada"
SIN = "enviada_sin_acuse"

SIN_TIEMPO = "timeout"
SIN_RED = "red"
_EXCEPCIONES = {SIN_TIEMPO: httpx.ReadTimeout, SIN_RED: httpx.ConnectError}

AVISO_SALIR = "puede que ya hayas salido; la lectura siguiente lo confirma"

# caso: (estado, cuerpo) o una excepcion de red -> (estado, motivo)
CASOS_MELI = [
    ((201, {"a": 1}), OK, None),
    ((200, None), OK, None),
    ((401, {}), NO, "acceso rechazado: pase del bridge vencido o sin permiso"),
    ((403, {}), NO, "acceso rechazado: la cuenta no tiene permiso"),
    ((409, {}), NO, "la plataforma rechazó la acción"),
    ((429, {}), NO, "la plataforma sigue limitando el ritmo tras un reintento"),
    ((503, {}), SIN, "la plataforma falló al responder"),
    ((302, {}), SIN, "la plataforma respondió algo que Orbit no reconoce"),
    (SIN_TIEMPO, SIN, "la plataforma no respondió a tiempo"),
    (SIN_RED, SIN, "falló la red antes de recibir respuesta"),
]

ACEPTADO = {"status": "ACCEPTED", "submissionId": "s1"}
INVALIDO = {"status": "INVALID", "issues": [{"code": "INVALID_ATTRIBUTE"}]}
CASOS_AMAZON = [
    ((200, ACEPTADO), OK, None),
    ((200, INVALIDO), NO, "Amazon rechazó el cambio (códigos de Amazon: INVALID_ATTRIBUTE)"),
    ((200, None), NO, "Amazon respondió sin confirmar que aceptó el cambio"),
    ((401, {}), NO, "acceso rechazado: la llave de Amazon no tiene permiso"),
    ((403, {}), NO, "acceso rechazado: la llave de Amazon no tiene permiso"),
    ((429, {}), NO, "Amazon sigue limitando el ritmo tras un reintento"),
    ((400, {}), NO, "Amazon rechazó la acción"),
    ((400, {"status": "INVALID"}), NO, "Amazon no aceptó el cambio"),
    ((503, {}), SIN, "Amazon falló al responder"),
    ((302, {}), SIN, "Amazon respondió algo que Orbit no reconoce"),
    (SIN_TIEMPO, SIN, "Amazon no respondió a tiempo"),
    (SIN_RED, SIN, "falló la red antes de recibir respuesta"),
]


def _responde(caso, request: httpx.Request) -> httpx.Response:
    if isinstance(caso, str):
        raise _EXCEPCIONES[caso]("falso", request=request)
    estado, cuerpo = caso
    if cuerpo is None:
        return httpx.Response(estado, content=b"", request=request)
    return httpx.Response(estado, json=cuerpo, request=request)


def _codigo(operacion: str, caso, estado: str) -> str | None:
    if estado == OK:
        return None
    return f"{operacion} {caso if isinstance(caso, str) else caso[0]}"


def _cuerpo_guardado(caso) -> dict:
    if isinstance(caso, str):
        return {}
    return {"_texto": ""} if caso[1] is None else caso[1]


def _comprueba(conn, accion_id, resultado, *, operacion, caso, estado, motivo, salir):
    if salir and estado == NO and 400 <= caso[0] < 500:
        motivo = f"{motivo}. {AVISO_SALIR}"
    assert (resultado["estado"], resultado["codigo"], resultado["motivo"]) == (
        estado,
        _codigo(operacion, caso, estado),
        motivo,
    )
    fila = conn.execute("SELECT estado, acuse FROM promo_accion WHERE id = %s", (accion_id,))
    assert fila.fetchone() == (estado, _cuerpo_guardado(caso))


@pytest.fixture
def base_meli():
    with db_desde_template("orbit_promos_acuse_meli", autocommit=True) as (conn, _dsn):
        meli._config(conn, "live")
        meli._oferta(conn)
        yield conn


@pytest.mark.parametrize("accion", ["aceptar", "salir"])
@pytest.mark.parametrize("caso,estado,motivo", CASOS_MELI)
def test_tabla_de_mercado_libre(base_meli, accion, caso, estado, motivo):
    conn = base_meli
    oferta = dict(
        actor="prueba", plataforma="meli", promo_ref=meli.PROMO, clave_oferta="", externo="MLM1"
    )
    if accion == "aceptar":
        accion_id = acciones.crea_aceptar(conn, precio=Decimal("1100"), **oferta)
    else:
        accion_id = acciones.crea_salir(conn, **oferta)

    resultado = acciones.aplicar_accion(
        conn, accion_id, cliente=meli._cliente(lambda request: _responde(caso, request))
    )

    metodo = "POST" if accion == "aceptar" else "DELETE"
    _comprueba(
        conn,
        accion_id,
        resultado,
        operacion=f"{metodo} /seller-promotions/items/MLM1",
        caso=caso,
        estado=estado,
        motivo=motivo,
        salir=accion == "salir",
    )


@pytest.fixture
def base_amazon():
    with db_desde_template("orbit_promos_acuse_amazon", autocommit=True) as (conn, dsn):
        cuenta(
            conn,
            platform=amazon.PLATAFORMA,
            external_id=amazon.ASIN,
            sku=amazon.SKU,
            observada_en=amazon.AHORA,
            precio="768.90",
        )
        amazon._config(conn, "live")
        amazon._lista(conn)
        yield conn, dsn


@pytest.mark.parametrize("accion", ["aceptar", "salir"])
@pytest.mark.parametrize("caso,estado,motivo", CASOS_AMAZON)
def test_tabla_de_amazon(base_amazon, accion, caso, estado, motivo):
    conn, _dsn = base_amazon
    if accion == "aceptar":
        accion_id = amazon._aceptar(conn)
    else:
        accion_id = acciones_amazon.crea_salir_amazon(
            conn, actor="prueba", plataforma=amazon.PLATAFORMA, externo=amazon.SKU
        )

    def red(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/auth/o2/token":
            return httpx.Response(200, json={"access_token": "t", "expires_in": 3600})
        return _responde(caso, request)

    class _Falsa:
        transport = httpx.MockTransport(red)

    resultado = acciones.aplicar_accion(conn, accion_id, cliente=amazon._escritor(_Falsa()))

    _comprueba(
        conn,
        accion_id,
        resultado,
        operacion="PATCH listings",
        caso=caso,
        estado=estado,
        motivo=motivo,
        salir=accion == "salir",
    )


@pytest.mark.parametrize("estado", [OK, SIN])
def test_aplicar_sobre_uno_efectivo_lo_rechaza_el_indice_y_nombra_el_sku(base_amazon, estado):
    conn, _dsn = base_amazon
    previa = amazon._aceptar(conn)
    conn.execute("UPDATE promo_accion SET estado = %s WHERE id = %s", (estado, previa))

    with pytest.raises(acciones.AccionDuplicada) as rechazo:
        amazon._aceptar(conn)

    assert isinstance(rechazo.value.__cause__, psycopg.errors.UniqueViolation)
    assert str(rechazo.value) == (
        f"Ya se mandó Aplicar para el SKU {amazon.SKU}. Recarga la pantalla para ver cómo va."
    )
    assert conn.execute("SELECT count(*) FROM promo_accion").fetchone()[0] == 1


def _salir_repetido(conn, crea) -> str:
    previa = crea()
    conn.execute("UPDATE promo_accion SET estado = 'aceptada' WHERE id = %s", (previa,))
    with pytest.raises(acciones.AccionDuplicada) as rechazo:
        crea()
    return str(rechazo.value)


def test_salir_repetido_de_amazon_dice_este_sku(base_amazon):
    conn, _dsn = base_amazon

    def crea() -> int:
        return acciones_amazon.crea_salir_amazon(
            conn, actor="prueba", plataforma=amazon.PLATAFORMA, externo=amazon.SKU
        )

    assert _salir_repetido(conn, crea) == (
        "Ya se mandó Salir para este SKU. Recarga la pantalla para ver cómo va."
    )


def test_salir_repetido_de_meli_dice_esta_oferta(base_meli):
    def crea() -> int:
        return acciones.crea_salir(
            base_meli,
            actor="prueba",
            plataforma="meli",
            promo_ref=meli.PROMO,
            clave_oferta="",
            externo="MLM1",
        )

    assert _salir_repetido(base_meli, crea) == (
        "Ya se mandó Salir para esta oferta. Recarga la pantalla para ver cómo va."
    )


def test_dos_clics_de_aplicar_a_la_vez_dejan_una_sola_alta(base_amazon):
    _conn, dsn = base_amazon
    salidas: list[str] = []
    juntos = threading.Barrier(2)

    def clic() -> None:
        with psycopg.connect(dsn, autocommit=True) as conn:
            juntos.wait(timeout=30)
            try:
                amazon._aceptar(conn)
            except (acciones.AccionDuplicada, acciones.EsperandoConfirmacion):
                salidas.append("rechazo")
            else:
                salidas.append("alta")

    hilos = [threading.Thread(target=clic) for _ in range(2)]
    for hilo in hilos:
        hilo.start()
    for hilo in hilos:
        hilo.join(timeout=60)

    assert sorted(salidas) == ["alta", "rechazo"]
