"""PROMOCIONES 01 P6: `aplicar_accion` con la tabla de respuestas completa.

Transporte falso armado con los cuerpos que sello la sonda S5
(`docs/evidencia/promociones-01/sonda-meli-escritura.out.txt`):

- POST `/seller-promotions/items/{id}?app_version=v2` con
  `{"deal_price", "promotion_id", "promotion_type"}` -> 201.
- DELETE `/seller-promotions/items/{id}` con `promotion_type`, `promotion_id`
  y `app_version=v2` en `params` -> 200.

Cubre: 2xx/4xx/401/403/429/5xx/timeout, doble clic, salir sobre `aceptada` y
sobre `enviada_sin_acuse`, huerfana de 6 vs 1 minuto, aceptar -> salir ->
aceptar el mismo dia, modo `off`, y el subcomando `modo` (sin tocar
`app/cli.py`).
"""

from __future__ import annotations

import datetime as dt
import json
from decimal import Decimal

import httpx
import psycopg
import pytest
from psycopg.types.json import Jsonb

from app.meli.client import MeliCredentials
from app.meli.promo_write_client import MeliPromoWriteClient
from app.promos import acciones
from app.promos.__main__ import main as promos_main
from tests.helpers.pg import db_desde_template, pg_disponible
from tests.helpers.promos01 import corrida, promo

pytestmark = pytest.mark.skipif(not pg_disponible(), reason="sin Postgres local")


def _ahora(conn) -> dt.datetime:
    """Reloj de la BD al ejecutar la prueba, nunca el de la importacion.

    pytest importa todos los modulos al recolectar; en una suite larga un
    `AHORA` congelado a nivel de modulo envejece frente al `now()` que usa el
    trigger de los 5 minutos y la prueba mide un pendiente viejo como nuevo.
    """
    return conn.execute("SELECT now()").fetchone()[0].astimezone(dt.UTC).replace(microsecond=0)


PROMO = "P-MLM1"
TIPO = "DEAL"


@pytest.fixture
def base():
    with db_desde_template("orbit_promos_p6_apl", autocommit=True) as (conn, dsn):
        yield conn, dsn


def _config(conn, modo: str | None) -> None:
    settings = {} if modo is None else {"promos_escritura": {"meli": modo}}
    conn.execute(
        "INSERT INTO config_version (label, settings) VALUES ('P6 fixture', %s)",
        (Jsonb(settings),),
    )


def _oferta(conn, externo: str = "MLM1", *, run_id: int | None = None) -> int:
    ahora = _ahora(conn)
    if run_id is None:
        run_id = corrida(conn, platform="meli", finished_at=ahora)
    promo(
        conn,
        run_id=run_id,
        promo_ref=PROMO,
        tipo=TIPO,
        externo=externo,
        precio_min="470.84",
        precio_max="1129.54",
        precio_sugerido="1000.00",
        observed_at=ahora,
    )
    # Referencia del tope (PROMOCIONES 02 A1): lista 1189, precio pedido 1100.
    conn.execute(
        "INSERT INTO meli_publicacion_observation"
        " (item_id, metric_date, observed_at, estado, precio, moneda,"
        "  precio_original_estado, ingest_run_id)"
        " VALUES (%s, %s, %s, 'active', 1189, 'MXN', 'ninguno', %s)"
        " ON CONFLICT (item_id, observed_at) DO NOTHING",
        (externo, ahora.date(), ahora, run_id),
    )
    return run_id


def _cliente(handler, sleeps: list[float] | None = None) -> MeliPromoWriteClient:
    return MeliPromoWriteClient(
        creds=MeliCredentials("token-de-prueba"),
        transport=httpx.MockTransport(handler),
        sleep=(sleeps.append if sleeps is not None else (lambda _s: None)),
    )


def _handler(estado_http: int, *, cuerpo: dict | None = None):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            estado_http,
            json=cuerpo if cuerpo is not None else {"ok": True},
            request=request,
        )

    return handler


def _estado_fila(conn, accion_id: int) -> dict:
    fila = conn.execute(
        "SELECT estado, acuse, motivo FROM promo_accion WHERE id = %s", (accion_id,)
    ).fetchone()
    return {"estado": fila[0], "acuse": fila[1], "motivo": fila[2]}


def _pendiente(conn, externo: str, creada_en: dt.datetime) -> int:
    fila = conn.execute(
        "INSERT INTO promo_accion"
        " (platform, promo_ref, clave_oferta, externo, accion, estado, modo,"
        "  precio_pedido, precio_pedido_currency, creada_en)"
        " VALUES ('meli', %s, '', %s, 'aceptar', 'pendiente', 'live', 1100, 'MXN', %s)"
        " RETURNING id",
        (PROMO, externo, creada_en),
    ).fetchone()
    return int(fila[0])


@pytest.mark.parametrize(
    "estado_http,esperado",
    [
        (201, "aceptada"),
        (200, "aceptada"),
        (400, "rechazada"),
        (404, "rechazada"),
        (409, "rechazada"),
        (401, "rechazada"),
        (403, "rechazada"),
        (500, "enviada_sin_acuse"),
        (302, "enviada_sin_acuse"),
    ],
)
def test_tabla_de_respuestas(base, estado_http, esperado):
    conn, _dsn = base
    _config(conn, "live")
    _oferta(conn)
    accion_id = acciones.crea_aceptar(
        conn,
        actor="prueba",
        plataforma="meli",
        promo_ref=PROMO,
        clave_oferta="",
        externo="MLM1",
        precio=Decimal("1100"),
    )
    resultado = acciones.aplicar_accion(conn, accion_id, cliente=_cliente(_handler(estado_http)))
    assert resultado["estado"] == esperado
    assert _estado_fila(conn, accion_id)["estado"] == esperado


def test_cuerpo_y_params_sellados(base):
    conn, _dsn = base
    _config(conn, "live")
    _oferta(conn)
    vistos: list[tuple] = []

    def handler(request: httpx.Request) -> httpx.Response:
        vistos.append((request.method, request.url.path, dict(request.url.params), request.content))
        if request.method == "DELETE":
            return httpx.Response(200, content=b"", request=request)
        return httpx.Response(201, json={"price": 1100, "currency_id": "MXN"}, request=request)

    accion_id = acciones.crea_aceptar(
        conn,
        actor="prueba",
        plataforma="meli",
        promo_ref=PROMO,
        clave_oferta="",
        externo="MLM1",
        precio=Decimal("1100"),
    )
    acciones.aplicar_accion(conn, accion_id, cliente=_cliente(handler))
    metod, ruta, params, cuerpo = vistos[0]
    assert metod == "POST"
    assert ruta == "/seller-promotions/items/MLM1"
    assert params == {"app_version": "v2"}
    assert json.loads(cuerpo) == {
        "deal_price": 1100.0,
        "promotion_id": PROMO,
        "promotion_type": TIPO,
    }

    # Salir: DELETE con las tres llaves en params y sin cuerpo.
    salir_id = acciones.crea_salir(
        conn, actor="prueba", plataforma="meli", promo_ref=PROMO, clave_oferta="", externo="MLM1"
    )
    acciones.aplicar_accion(conn, salir_id, cliente=_cliente(handler))
    metod, ruta, params, cuerpo = vistos[1]
    assert metod == "DELETE"
    assert ruta == "/seller-promotions/items/MLM1"
    assert params == {"promotion_type": TIPO, "promotion_id": PROMO, "app_version": "v2"}
    assert cuerpo in (b"", None)


def test_429_reintenta_una_vez_honrando_retry_after(base):
    conn, _dsn = base
    _config(conn, "live")
    _oferta(conn)
    llamadas: list[int] = []
    sleeps: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        llamadas.append(1)
        if len(llamadas) == 1:
            return httpx.Response(429, headers={"Retry-After": "3"}, json={}, request=request)
        return httpx.Response(201, json={"price": 1100}, request=request)

    accion_id = acciones.crea_aceptar(
        conn,
        actor="prueba",
        plataforma="meli",
        promo_ref=PROMO,
        clave_oferta="",
        externo="MLM1",
        precio=Decimal("1100"),
    )
    resultado = acciones.aplicar_accion(conn, accion_id, cliente=_cliente(handler, sleeps))
    assert resultado["estado"] == "aceptada"
    assert len(llamadas) == 2
    assert sleeps == [3.0]


def test_segundo_429_rechaza_con_motivo(base):
    conn, _dsn = base
    _config(conn, "live")
    _oferta(conn)
    llamadas: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        llamadas.append(1)
        return httpx.Response(429, headers={"Retry-After": "0"}, json={}, request=request)

    accion_id = acciones.crea_aceptar(
        conn,
        actor="prueba",
        plataforma="meli",
        promo_ref=PROMO,
        clave_oferta="",
        externo="MLM1",
        precio=Decimal("1100"),
    )
    resultado = acciones.aplicar_accion(conn, accion_id, cliente=_cliente(handler))
    assert resultado["estado"] == "rechazada"
    assert "reintento" in (resultado["motivo"] or "")
    assert len(llamadas) == 2


def test_5xx_no_se_reintenta(base):
    conn, _dsn = base
    _config(conn, "live")
    _oferta(conn)
    llamadas: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        llamadas.append(1)
        return httpx.Response(503, json={}, request=request)

    accion_id = acciones.crea_aceptar(
        conn,
        actor="prueba",
        plataforma="meli",
        promo_ref=PROMO,
        clave_oferta="",
        externo="MLM1",
        precio=Decimal("1100"),
    )
    resultado = acciones.aplicar_accion(conn, accion_id, cliente=_cliente(handler))
    assert resultado["estado"] == "enviada_sin_acuse"
    assert len(llamadas) == 1


def test_timeout_queda_enviada_sin_acuse(base):
    conn, _dsn = base
    _config(conn, "live")
    _oferta(conn)
    llamadas: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        llamadas.append(1)
        raise httpx.ReadTimeout("sin respuesta", request=request)

    accion_id = acciones.crea_aceptar(
        conn,
        actor="prueba",
        plataforma="meli",
        promo_ref=PROMO,
        clave_oferta="",
        externo="MLM1",
        precio=Decimal("1100"),
    )
    resultado = acciones.aplicar_accion(conn, accion_id, cliente=_cliente(handler))
    assert resultado["estado"] == "enviada_sin_acuse"
    assert len(llamadas) == 1


def test_doble_clic_lo_rechaza_el_indice(base):
    conn, _dsn = base
    _config(conn, "live")
    _oferta(conn)
    acciones.crea_aceptar(
        conn,
        actor="prueba",
        plataforma="meli",
        promo_ref=PROMO,
        clave_oferta="",
        externo="MLM1",
        precio=Decimal("1100"),
    )
    # PROMOCIONES 02 A4: el segundo clic dentro de los 5 minutos es una espera
    # (409), no un duplicado del indice.
    with pytest.raises(acciones.EsperandoConfirmacion):
        acciones.crea_aceptar(
            conn,
            actor="prueba",
            plataforma="meli",
            promo_ref=PROMO,
            clave_oferta="",
            externo="MLM1",
            precio=Decimal("1100"),
        )


def test_salir_inmediato_sobre_aceptada_y_enviada_sin_acuse(base):
    conn, _dsn = base
    _config(conn, "live")
    _oferta(conn)
    aceptada = acciones.crea_aceptar(
        conn,
        actor="prueba",
        plataforma="meli",
        promo_ref=PROMO,
        clave_oferta="",
        externo="MLM1",
        precio=Decimal("1100"),
    )
    acciones.aplicar_accion(conn, aceptada, cliente=_cliente(_handler(201)))
    salida = acciones.crea_salir(
        conn, actor="prueba", plataforma="meli", promo_ref=PROMO, clave_oferta="", externo="MLM1"
    )
    acciones.aplicar_accion(conn, salida, cliente=_cliente(_handler(200, cuerpo={})))
    assert _estado_fila(conn, aceptada)["estado"] == "superada"
    assert _estado_fila(conn, salida)["estado"] == "aceptada"

    # Otra oferta: aceptar queda `enviada_sin_acuse` (5xx) y Salir tambien pasa.
    _oferta(conn, externo="MLM2")
    dudosa = acciones.crea_aceptar(
        conn,
        actor="prueba",
        plataforma="meli",
        promo_ref=PROMO,
        clave_oferta="",
        externo="MLM2",
        precio=Decimal("1100"),
    )
    acciones.aplicar_accion(conn, dudosa, cliente=_cliente(_handler(503)))
    assert _estado_fila(conn, dudosa)["estado"] == "enviada_sin_acuse"
    salida2 = acciones.crea_salir(
        conn, actor="prueba", plataforma="meli", promo_ref=PROMO, clave_oferta="", externo="MLM2"
    )
    acciones.aplicar_accion(conn, salida2, cliente=_cliente(_handler(200, cuerpo={})))
    assert _estado_fila(conn, dudosa)["estado"] == "superada"


def test_huerfana_de_seis_minutos_se_cierra_y_de_uno_espera(base):
    conn, _dsn = base
    ahora = _ahora(conn)
    _config(conn, "live")
    _oferta(conn)
    vieja = _pendiente(conn, "MLM1", ahora - dt.timedelta(minutes=6))
    salida = acciones.crea_salir(
        conn, actor="prueba", plataforma="meli", promo_ref=PROMO, clave_oferta="", externo="MLM1"
    )
    assert _estado_fila(conn, vieja)["estado"] == "terminada_sin_observar"
    assert _estado_fila(conn, salida)["estado"] == "pendiente"

    _oferta(conn, externo="MLM2")
    nueva = _pendiente(conn, "MLM2", ahora - dt.timedelta(minutes=1))
    with pytest.raises(acciones.EsperandoConfirmacion):
        acciones.crea_salir(
            conn,
            actor="prueba",
            plataforma="meli",
            promo_ref=PROMO,
            clave_oferta="",
            externo="MLM2",
        )
    assert _estado_fila(conn, nueva)["estado"] == "pendiente"
    total = conn.execute("SELECT count(*) FROM promo_accion WHERE externo = 'MLM2'").fetchone()[0]
    assert total == 1


def test_aceptar_salir_aceptar_el_mismo_dia(base):
    conn, _dsn = base
    _config(conn, "live")
    _oferta(conn)
    primera = acciones.crea_aceptar(
        conn,
        actor="prueba",
        plataforma="meli",
        promo_ref=PROMO,
        clave_oferta="",
        externo="MLM1",
        precio=Decimal("1100"),
    )
    acciones.aplicar_accion(conn, primera, cliente=_cliente(_handler(201)))
    salida = acciones.crea_salir(
        conn, actor="prueba", plataforma="meli", promo_ref=PROMO, clave_oferta="", externo="MLM1"
    )
    acciones.aplicar_accion(conn, salida, cliente=_cliente(_handler(200, cuerpo={})))
    segunda = acciones.crea_aceptar(
        conn,
        actor="prueba",
        plataforma="meli",
        promo_ref=PROMO,
        clave_oferta="",
        externo="MLM1",
        precio=Decimal("1100"),
    )
    acciones.aplicar_accion(conn, segunda, cliente=_cliente(_handler(201)))
    assert _estado_fila(conn, primera)["estado"] == "superada"
    assert _estado_fila(conn, salida)["estado"] == "superada"
    assert _estado_fila(conn, segunda)["estado"] == "aceptada"


def test_off_rechaza_aplicar_y_deja_salir(base):
    conn, _dsn = base
    _config(conn, None)  # ausencia = off por diseno
    _oferta(conn)
    with pytest.raises(acciones.AccionNoPermitida, match="modo apagado"):
        acciones.crea_aceptar(
            conn,
            actor="prueba",
            plataforma="meli",
            promo_ref=PROMO,
            clave_oferta="",
            externo="MLM1",
            precio=Decimal("1100"),
        )
    salida = acciones.crea_salir(
        conn, actor="prueba", plataforma="meli", promo_ref=PROMO, clave_oferta="", externo="MLM1"
    )
    resultado = acciones.aplicar_accion(conn, salida, cliente=_cliente(_handler(200, cuerpo={})))
    assert resultado["estado"] == "aceptada"


def test_precio_fuera_de_rango_y_oferta_desconocida(base):
    conn, _dsn = base
    _config(conn, "live")
    _oferta(conn)
    with pytest.raises(acciones.PrecioFueraDeRango):
        acciones.crea_aceptar(
            conn,
            actor="prueba",
            plataforma="meli",
            promo_ref=PROMO,
            clave_oferta="",
            externo="MLM1",
            precio=Decimal("2000"),
        )
    with pytest.raises(acciones.OfertaDesconocida):
        acciones.crea_aceptar(
            conn,
            actor="prueba",
            plataforma="meli",
            promo_ref=PROMO,
            clave_oferta="",
            externo="MLM-SIN-OBS",
            precio=Decimal("1100"),
        )


def test_crea_aplicar_y_salir_son_durables_sin_autocommit():
    """El INSERT, el sello y el salir se confirman aunque la conexion no sea
    autocommit (rutas reales de `_conexion_escritura` y del CLI). Se leen desde
    OTRA conexion, no desde la que escribio."""
    with db_desde_template("orbit_promos_p6_durable", autocommit=False) as (conn, dsn):
        observador = psycopg.connect(dsn, autocommit=True)
        try:
            _config(conn, "live")
            _oferta(conn)
            conn.commit()

            accion_id = acciones.crea_aceptar(
                conn,
                actor="prueba",
                plataforma="meli",
                promo_ref=PROMO,
                clave_oferta="",
                externo="MLM1",
                precio=Decimal("1100"),
            )
            assert (
                observador.execute(
                    "SELECT estado FROM promo_accion WHERE id = %s", (accion_id,)
                ).fetchone()[0]
                == "pendiente"
            )
            acciones.aplicar_accion(conn, accion_id, cliente=_cliente(_handler(201)))
            estado, acuse = observador.execute(
                "SELECT estado, acuse FROM promo_accion WHERE id = %s", (accion_id,)
            ).fetchone()
            assert estado == "aceptada"
            assert acuse is not None

            salir_id = acciones.crea_salir(
                conn,
                actor="prueba",
                plataforma="meli",
                promo_ref=PROMO,
                clave_oferta="",
                externo="MLM1",
            )
            assert (
                observador.execute(
                    "SELECT estado FROM promo_accion WHERE id = %s", (salir_id,)
                ).fetchone()[0]
                == "pendiente"
            )
            acciones.aplicar_accion(conn, salir_id, cliente=_cliente(_handler(200, cuerpo={})))
            assert (
                observador.execute(
                    "SELECT estado FROM promo_accion WHERE id = %s", (salir_id,)
                ).fetchone()[0]
                == "aceptada"
            )
            assert (
                observador.execute(
                    "SELECT estado FROM promo_accion WHERE id = %s", (accion_id,)
                ).fetchone()[0]
                == "superada"
            )
        finally:
            observador.close()


def test_modo_es_durable_sin_autocommit():
    with db_desde_template("orbit_promos_p6_modo_durable", autocommit=False) as (conn, dsn):
        observador = psycopg.connect(dsn, autocommit=True)
        try:
            conn.execute(
                "INSERT INTO config_version (label, settings) VALUES ('base P6', '{}'::jsonb)"
            )
            conn.commit()
            acciones.cambia_modo_promos(conn, plataforma="meli", modo="live", actor="prueba")
            fila = observador.execute(
                "SELECT settings FROM config_version ORDER BY id DESC LIMIT 1"
            ).fetchone()
            assert fila[0]["promos_escritura"] == {"meli": "live"}
        finally:
            observador.close()


def test_subcomando_modo_escribe_y_quita_la_llave(base, monkeypatch):
    conn, dsn = base
    conn.execute("INSERT INTO config_version (label, settings) VALUES ('base P6', '{}'::jsonb)")
    monkeypatch.setenv("ORBIT_DSN_ADMIN", dsn)
    assert promos_main(["modo", "--platform", "meli", "--modo", "live", "--actor", "prueba"]) == 0
    fila = conn.execute("SELECT settings FROM config_version ORDER BY id DESC LIMIT 1").fetchone()
    assert fila[0]["promos_escritura"] == {"meli": "live"}
    assert acciones.modo_actual(conn, "meli") == "live"

    assert promos_main(["modo", "--platform", "meli", "--modo", "off", "--actor", "prueba"]) == 0
    fila = conn.execute("SELECT settings FROM config_version ORDER BY id DESC LIMIT 1").fetchone()
    assert "promos_escritura" not in fila[0]
    assert acciones.modo_actual(conn, "meli") == "off"
