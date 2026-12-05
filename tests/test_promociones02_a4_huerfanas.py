"""PROMOCIONES 02 A4/A5/A6: huerfanas, reintento de Salir y sello tardio.

Entradas reales: los cuatro `crea_*` y `aplicar_accion`. Cubre la matriz de
fallos del INSERT: pendiente de menos de 5 min (409), huerfana que se cierra
al clic, `salir` que se reintenta tras `enviada_sin_acuse`, `aceptar`
efectivo que sigue bloqueando, y el sello que llega sobre una fila ya cerrada.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal
from pathlib import Path

import psycopg
import pytest

from app.meli.promo_write_client import AcusePromo
from app.promos import acciones, acciones_amazon
from app.promos.acciones import EsperandoConfirmacion
from tests.helpers.pg import db_desde_template, pg_disponible
from tests.helpers.promos01 import corrida, promo

pytestmark = pytest.mark.skipif(not pg_disponible(), reason="sin Postgres local")

AHORA = dt.datetime.now(dt.UTC).replace(microsecond=0)
PROMO = "P-A4"
MELI = "meli"
AMAZON = "amazon_mx"
SKU = "SKU-A4"


@pytest.fixture
def base():
    with db_desde_template("orbit_promos02_a4", autocommit=True) as (conn, _dsn):
        yield conn


def _config(conn, *, meli: str = "live", amazon: str = "live") -> None:
    from psycopg.types.json import Jsonb

    conn.execute(
        "INSERT INTO config_version (label, settings) VALUES ('A4 fixture', %s)",
        (Jsonb({"promos_escritura": {"meli": meli, "amazon_mx": amazon}}),),
    )


def _oferta_meli(conn, externo: str = "MLM1") -> None:
    run = corrida(conn, platform="meli", finished_at=AHORA)
    promo(
        conn,
        run_id=run,
        promo_ref=PROMO,
        tipo="DEAL",
        externo=externo,
        precio_min="50",
        precio_max="2000",
        observed_at=AHORA,
    )
    conn.execute(
        "INSERT INTO meli_publicacion_observation"
        " (item_id, metric_date, observed_at, estado, precio, moneda,"
        "  precio_original_estado)"
        " VALUES (%s, %s, %s, 'active', 1189, 'MXN', 'ninguno')"
        " ON CONFLICT (item_id, observed_at) DO NOTHING",
        (externo, AHORA.date(), AHORA),
    )


def _lista_amazon(conn) -> None:
    conn.execute(
        "INSERT INTO spapi_listing_estado_observation"
        " (seller_sku, asin, platform, status, product_type, last_updated_date,"
        "  api_version, observed_at, ingest_run_id, our_price, our_price_currency,"
        "  descuentos, descuento_estado)"
        " VALUES (%s, 'B0A4', 'amazon_mx', 'BUYABLE', 'STORAGE_BOX', NULL,"
        "         '2021-08-01', %s, NULL, 1189, 'MXN', NULL, 'ninguno')",
        (SKU, AHORA),
    )


def _fila(conn, accion_id: int) -> tuple[str, object, object]:
    fila = conn.execute(
        "SELECT estado, motivo, sellada_en FROM promo_accion WHERE id = %s", (accion_id,)
    ).fetchone()
    return fila[0], fila[1], fila[2]


def _pendiente(
    conn,
    *,
    plataforma: str,
    externo: str,
    accion: str = "aceptar",
    creada_en: dt.datetime | None = None,
    modo: str = "live",
    precio: str | None = "1100",
) -> int:
    promo_ref = "discounted_price" if plataforma == AMAZON else PROMO
    clave = ""
    ventana_inicio = AHORA + dt.timedelta(days=1) if plataforma == AMAZON else None
    ventana_fin = AHORA + dt.timedelta(days=2) if plataforma == AMAZON else None
    return int(
        conn.execute(
            "INSERT INTO promo_accion"
            " (platform, promo_ref, clave_oferta, externo, accion, estado, modo,"
            "  precio_pedido, precio_pedido_currency, ventana_inicio, ventana_fin,"
            "  creada_en)"
            " VALUES (%s, %s, %s, %s, %s, 'pendiente', %s, %s, %s, %s, %s, %s)"
            " RETURNING id",
            (
                plataforma,
                promo_ref,
                clave,
                externo,
                accion,
                modo,
                Decimal(precio) if precio is not None and accion == "aceptar" else None,
                "MXN" if precio is not None and accion == "aceptar" else None,
                ventana_inicio,
                ventana_fin,
                creada_en or AHORA,
            ),
        ).fetchone()[0]
    )


def _efectiva(
    conn,
    *,
    plataforma: str,
    externo: str,
    accion: str,
    estado: str = "aceptada",
    creada_en: dt.datetime | None = None,
) -> int:
    pid = _pendiente(
        conn,
        plataforma=plataforma,
        externo=externo,
        accion=accion,
        creada_en=creada_en,
        modo="live" if accion == "aceptar" else "off",
    )
    conn.execute(
        "UPDATE promo_accion SET estado = %s, acuse = '{}'::jsonb, sellada_en = %s WHERE id = %s",
        (estado, AHORA, pid),
    )
    return pid


def _aceptar_meli(conn, precio: str = "1100", externo: str = "MLM1") -> int:
    return acciones.crea_aceptar(
        conn,
        actor="prueba",
        plataforma="meli",
        promo_ref=PROMO,
        clave_oferta="",
        externo=externo,
        precio=Decimal(precio),
        ahora=AHORA,
    )


def _salir_meli(conn, externo: str = "MLM1") -> int:
    return acciones.crea_salir(
        conn,
        actor="prueba",
        plataforma="meli",
        promo_ref=PROMO,
        clave_oferta="",
        externo=externo,
        ahora=AHORA,
    )


def _aceptar_amazon(conn, precio: str = "1100") -> int:
    return acciones_amazon.crea_aceptar_amazon(
        conn,
        actor="prueba",
        plataforma=AMAZON,
        externo=SKU,
        precio=Decimal(precio),
        inicio=AHORA + dt.timedelta(days=1),
        fin=AHORA + dt.timedelta(days=2),
        ahora=AHORA,
    )


def _salir_amazon(conn) -> int:
    return acciones_amazon.crea_salir_amazon(
        conn, actor="prueba", plataforma=AMAZON, externo=SKU, ahora=AHORA
    )


def test_huerfana_salir_se_cierra_en_el_clic_meli(base):
    conn = base
    _config(conn, meli="off")
    _oferta_meli(conn)
    vieja = _pendiente(
        conn, plataforma=MELI, externo="MLM1", creada_en=AHORA - dt.timedelta(minutes=6)
    )
    salida = _salir_meli(conn)
    assert _fila(conn, vieja)[0] == "terminada_sin_observar"
    assert _fila(conn, salida)[0] == "pendiente"


def test_huerfana_salir_se_cierra_en_el_clic_amazon(base):
    conn = base
    _config(conn, amazon="off")
    vieja = _pendiente(
        conn, plataforma=AMAZON, externo=SKU, creada_en=AHORA - dt.timedelta(minutes=6)
    )
    salida = _salir_amazon(conn)
    assert _fila(conn, vieja)[0] == "terminada_sin_observar"
    assert _fila(conn, salida)[0] == "pendiente"


def test_huerfana_aceptar_amazon_se_cierra(base):
    conn = base
    _config(conn)
    _lista_amazon(conn)
    vieja = _pendiente(
        conn, plataforma=AMAZON, externo=SKU, creada_en=AHORA - dt.timedelta(minutes=6)
    )
    nueva = _aceptar_amazon(conn, "1100")
    assert _fila(conn, vieja)[0] == "terminada_sin_observar"
    assert _fila(conn, nueva)[0] == "pendiente"


def test_salir_reintenta_tras_sin_acuse_meli(base):
    conn = base
    _config(conn, meli="off")
    _oferta_meli(conn)
    previa = _efectiva(
        conn, plataforma=MELI, externo="MLM1", accion="salir", estado="enviada_sin_acuse"
    )
    nueva = _salir_meli(conn)
    assert _fila(conn, previa)[0] == "superada"
    assert _fila(conn, nueva)[0] == "pendiente"


def test_salir_reintenta_tras_sin_acuse_amazon(base):
    conn = base
    _config(conn, amazon="off")
    previa = _efectiva(
        conn, plataforma=AMAZON, externo=SKU, accion="salir", estado="enviada_sin_acuse"
    )
    nueva = _salir_amazon(conn)
    assert _fila(conn, previa)[0] == "superada"
    assert _fila(conn, nueva)[0] == "pendiente"


def test_aceptar_sin_acuse_sigue_bloqueando_meli(base):
    conn = base
    _config(conn)
    _oferta_meli(conn)
    _efectiva(conn, plataforma=MELI, externo="MLM1", accion="aceptar")
    with pytest.raises(acciones.AccionDuplicada):
        _aceptar_meli(conn)


def test_aceptar_sin_acuse_sigue_bloqueando_amazon(base):
    conn = base
    _config(conn)
    _lista_amazon(conn)
    _efectiva(conn, plataforma=AMAZON, externo=SKU, accion="aceptar")
    with pytest.raises(acciones.AccionDuplicada):
        _aceptar_amazon(conn)


def test_limite_5_min_da_409(base):
    conn = base
    _config(conn, meli="off")
    _oferta_meli(conn)
    _pendiente(conn, plataforma=MELI, externo="MLM1", creada_en=AHORA - dt.timedelta(minutes=1))
    with pytest.raises(EsperandoConfirmacion):
        _salir_meli(conn)


def test_check_del_insert_no_es_409(base, monkeypatch):
    """Un CHECK real del INSERT no se disfraza de espera (A5)."""
    conn = base
    _config(conn)
    _lista_amazon(conn)
    monkeypatch.setattr(
        acciones_amazon,
        "validar_precio_y_ventana",
        lambda precio, _inicio, _fin: (
            precio,
            AHORA + dt.timedelta(days=2),
            AHORA + dt.timedelta(days=1),
        ),
    )
    with pytest.raises(psycopg.errors.CheckViolation, match="ventana_orden"):
        _aceptar_amazon(conn)


def test_salir_en_off_tras_sin_acuse(base):
    conn = base
    _config(conn, amazon="off")
    previa = _efectiva(
        conn, plataforma=AMAZON, externo=SKU, accion="salir", estado="enviada_sin_acuse"
    )
    nueva = _salir_amazon(conn)
    assert _fila(conn, previa)[0] == "superada"
    assert _fila(conn, nueva)[0] == "pendiente"
    modo = conn.execute("SELECT modo FROM promo_accion WHERE id = %s", (nueva,)).fetchone()[0]
    assert modo == "off"


class _ClienteHuerfano:
    """`aceptar` cierra la fila como huerfana antes de que llegue el sello."""

    def __init__(self, conn, accion_id: int) -> None:
        self._conn = conn
        self._accion_id = accion_id

    def aceptar(self, *_args, **_kwargs):
        self._conn.execute(
            "UPDATE promo_accion SET estado = 'terminada_sin_observar', sellada_en = %s"
            " WHERE id = %s",
            (AHORA, self._accion_id),
        )
        return AcusePromo(
            estado="aceptada",
            codigo=None,
            motivo=None,
            cuerpo={"ok": True},
            estado_http=201,
        )

    def salir(self, *_args, **_kwargs):  # pragma: no cover
        raise AssertionError("no se esperaba un salir")


class _ClienteRechazaSalir:
    def salir(self, *_args, **_kwargs):
        return AcusePromo(
            estado="rechazada",
            codigo="DELETE /seller-promotions/items/MLM1 409",
            motivo="la plataforma rechazo la accion",
            cuerpo={},
            estado_http=409,
        )

    def aceptar(self, *_args, **_kwargs):  # pragma: no cover
        raise AssertionError("no se esperaba un aceptar")


def test_salir_rechazado_avisa_que_la_lectura_confirma(base):
    conn = base
    _config(conn, meli="off")
    _oferta_meli(conn)
    salida = _salir_meli(conn)
    resultado = acciones.aplicar_accion(conn, salida, cliente=_ClienteRechazaSalir(), ahora=AHORA)
    assert resultado["estado"] == "rechazada"
    assert "puede que ya hayas salido" in (resultado["motivo"] or "")


def test_js_muestra_el_motivo_del_sello_en_los_dos_manejadores():
    fuente = (
        Path(__file__).resolve().parents[1] / "app" / "static" / "js" / "promociones.js"
    ).read_text(encoding="utf-8")
    # A6: enviaAccion (MeLi/corriendo) y enviaAmazon pintan el motivo del 200.
    assert fuente.count("respuesta.data && respuesta.data.motivo") == 2
    assert "la siguiente lectura confirma el estado" not in fuente  # el texto lo manda la API


def test_sello_sobre_huerfana_no_supera(base):
    conn = base
    _config(conn)
    _oferta_meli(conn)
    # Primero la accion contraria efectiva; despues el `aceptar` pendiente
    # (el indice 1 solo permite un pendiente por oferta).
    contraria = _efectiva(conn, plataforma=MELI, externo="MLM1", accion="salir")
    aceptar = _pendiente(
        conn,
        plataforma=MELI,
        externo="MLM1",
        accion="aceptar",
        creada_en=AHORA - dt.timedelta(minutes=6),
    )
    resultado = acciones.aplicar_accion(
        conn, aceptar, cliente=_ClienteHuerfano(conn, aceptar), ahora=AHORA
    )
    assert resultado["estado"] == "terminada_sin_observar"
    assert resultado["motivo"] == (
        "la acción se envió pero ya se había dado por perdida; "
        "la siguiente lectura confirma el estado"
    )
    assert _fila(conn, contraria)[0] == "aceptada"
