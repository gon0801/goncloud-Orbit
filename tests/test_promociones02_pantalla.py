"""PROMOCIONES 02 PR A: pantalla (A1, A2, A8 y A9).

A1: tope y referencia visibles, sin referencia deshabilita.
A2: LIGHTNING no pinta botones y remite al panel.
A8: «Salir» de Amazon solo en filas `amazon_listings`; los cupones remiten a
Seller Central.
A9: una invitacion con `aceptar` efectivo muestra «Aplicada, esperando
confirmación» y «Salir».
"""

from __future__ import annotations

import datetime as dt
import re
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from app.api import _conexion_lectura
from app.main import app
from app.promos.lectura import carga_promociones
from tests.helpers.pg import db_desde_template, pg_disponible
from tests.helpers.promos01 import corrida, cuenta, promo

pytestmark = pytest.mark.skipif(not pg_disponible(), reason="sin Postgres local")

AHORA = dt.datetime.now(dt.UTC).replace(microsecond=0)
HACE_1H = AHORA - dt.timedelta(hours=1)
HACE_2H = AHORA - dt.timedelta(hours=2)
NO_APLICABLE = "todavía no se puede aplicar desde Orbit"


@pytest.fixture
def base(monkeypatch):
    with db_desde_template("orbit_promos02_ui", autocommit=True) as (conn, _dsn):
        app.dependency_overrides[_conexion_lectura] = lambda: conn
        try:
            yield conn, TestClient(app)
        finally:
            app.dependency_overrides.pop(_conexion_lectura, None)


def _config(conn, *, meli: str = "live", amazon: str = "live") -> None:
    conn.execute(
        "INSERT INTO config_version (label, settings) VALUES ('PR A ui', %s)",
        (Jsonb({"promos_escritura": {"meli": meli, "amazon_mx": amazon}}),),
    )


def _siembra_meli(conn, *, tipo: str = "DEAL", con_cuenta: bool = True) -> int | None:
    run = corrida(conn, platform="meli", finished_at=HACE_2H)
    lid = None
    if con_cuenta:
        lid = cuenta(conn, external_id="MLM1", sku="SKU-1", observada_en=HACE_1H, precio="1189")
    promo(
        conn,
        run_id=run,
        promo_ref="P-MELI-DEAL",
        tipo=tipo,
        externo="MLM1",
        listing_id=lid,
        estado="candidata",
        precio_lista="1189",
        precio_min="470.84",
        precio_max="1129.54",
        precio_sugerido="980.00",
        observed_at=HACE_2H,
    )
    return lid


def _siembra_amazon(conn) -> int:
    lid = cuenta(
        conn,
        platform="amazon_mx",
        external_id="B0UI",
        sku="SKU-UI",
        observada_en=HACE_1H,
        precio="768.90",
    )
    run = corrida(conn, platform="amazon_mx", finished_at=HACE_2H, source="promos_amazon_mx")
    promo(
        conn,
        run_id=run,
        platform="amazon_mx",
        fuente="amazon_listings",
        promo_ref="discounted_price",
        tipo="PRICE_DISCOUNT",
        nombre="Precio rebajado",
        externo="SKU-UI",
        listing_id=lid,
        estado="activa",
        precio_lista="768.90",
        precio_promo="700.00",
        inicio=HACE_1H,
        fin=AHORA + dt.timedelta(days=2),
        observed_at=HACE_2H,
    )
    promo(
        conn,
        run_id=run,
        platform="amazon_mx",
        fuente="amazon_promociones",
        promo_ref="CUPON-1",
        tipo="COUPON",
        nombre="Cupón de la semana",
        externo="SKU-UI",
        listing_id=lid,
        estado="activa",
        precio_lista="768.90",
        precio_promo="700.00",
        inicio=HACE_1H,
        fin=AHORA + dt.timedelta(days=2),
        observed_at=HACE_2H,
    )
    return lid


def _accion_efectiva(
    conn,
    *,
    accion: str = "aceptar",
    externo: str = "MLM1",
    estado: str = "aceptada",
) -> int:
    pid = int(
        conn.execute(
            "INSERT INTO promo_accion"
            " (platform, promo_ref, clave_oferta, externo, accion, estado, modo,"
            "  precio_pedido, precio_pedido_currency, creada_en)"
            " VALUES ('meli', 'P-MELI-DEAL', '', %s, %s, 'pendiente', %s, %s, %s, %s)"
            " RETURNING id",
            (
                externo,
                accion,
                "live" if accion == "aceptar" else "off",
                Decimal("1100") if accion == "aceptar" else None,
                "MXN" if accion == "aceptar" else None,
                HACE_1H,
            ),
        ).fetchone()[0]
    )
    conn.execute(
        "UPDATE promo_accion SET estado = %s, acuse = '{}'::jsonb, sellada_en = %s WHERE id = %s",
        (estado, HACE_1H, pid),
    )
    if estado == "aceptada":
        # Espejo de `_SQL_SUPERA_CONTRARIA` en `_sella`: la accion contraria
        # anterior queda superada al sellar una aceptada nueva.
        conn.execute(
            "UPDATE promo_accion SET estado = 'superada'"
            " WHERE platform = 'meli' AND promo_ref = 'P-MELI-DEAL' AND clave_oferta = ''"
            "   AND externo = %s AND accion <> %s"
            "   AND estado IN ('aceptada', 'enviada_sin_acuse') AND id <> %s",
            (externo, accion, pid),
        )
    return pid


def _boton(html: str, atributo: str) -> str:
    hallado = re.search(rf"<button[^>]*{atributo}[^>]*>", html)
    assert hallado is not None, f"no se encontro el boton {atributo}"
    return hallado.group(0)


def test_meli_muestra_tope_y_referencia(base):
    conn, api = base
    _config(conn)
    _siembra_meli(conn)
    html = api.get("/promociones").text
    assert 'data-precio-referencia="1189.0000"' in html
    assert "Tope: 30 % de descuento sobre $1189.0000." in html
    assert "data-tipo" not in html
    assert "disabled" not in _boton(html, "data-accion-aplicar")


def test_meli_sin_referencia_deshabilita_aplicar(base):
    conn, api = base
    _config(conn)
    _siembra_meli(conn, con_cuenta=False)
    html = api.get("/promociones").text
    assert "sin precio de referencia reciente: no se puede aplicar desde aquí" in html
    assert "disabled" in _boton(html, "data-accion-aplicar")


def test_meli_lightning_no_pinta_botones(base):
    conn, api = base
    _config(conn)
    run = corrida(conn, platform="meli", finished_at=HACE_2H)
    lid = cuenta(conn, external_id="MLM1", sku="SKU-1", observada_en=HACE_1H)
    promo(
        conn,
        run_id=run,
        promo_ref="LGH-1",
        tipo="LIGHTNING",
        externo="MLM1",
        listing_id=lid,
        estado="candidata",
        precio_min="470.84",
        precio_max="1129.54",
        observed_at=HACE_2H,
    )
    html = api.get("/promociones").text
    assert NO_APLICABLE in html
    assert "data-accion-aplicar" not in html
    assert "data-accion-salir" not in html


def test_amazon_salir_solo_en_amazon_listings(base):
    conn, api = base
    _config(conn)
    _siembra_amazon(conn)
    html = api.get("/promociones?plataforma=amazon_mx").text
    assert html.count("/amazon_mx/precio-rebajado/salir") == 2  # formulario + fila
    assert '<form class="promo-accion-form promo-salir"' in html
    assert "Cancélala desde Seller Central." in html
    assert 'data-externo="SKU-UI"' in html


def test_amazon_dos_ventanas_del_mismo_sku_llevan_su_clave(base):
    conn, api = base
    _config(conn)
    lid = cuenta(
        conn,
        platform="amazon_mx",
        external_id="B0DOS",
        sku="SKU-DOS",
        observada_en=HACE_1H,
        precio="768.90",
    )
    run = corrida(conn, platform="amazon_mx", finished_at=HACE_2H, source="promos_amazon_mx")
    for clave, dias in (("ventana-1", 1), ("ventana-2", 3)):
        promo(
            conn,
            run_id=run,
            platform="amazon_mx",
            fuente="amazon_listings",
            promo_ref="discounted_price",
            clave_oferta=clave,
            tipo="PRICE_DISCOUNT",
            externo="SKU-DOS",
            listing_id=lid,
            estado="activa",
            precio_lista="768.90",
            precio_promo="700.00",
            inicio=HACE_1H,
            fin=AHORA + dt.timedelta(days=dias),
            observed_at=HACE_2H,
        )
    html = api.get("/promociones?plataforma=amazon_mx").text
    formularios = re.findall(r'<form class="promo-accion-form promo-salir"[^>]*>', html)
    claves = [re.search(r'data-clave-oferta="([^"]*)"', f) for f in formularios]
    assert [c and c.group(1) for c in claves] == ["ventana-1", "ventana-2"]


def test_invitacion_aceptada_muestra_salir(base):
    conn, api = base
    _config(conn)
    _siembra_meli(conn)
    _accion_efectiva(conn)
    datos = carga_promociones(conn, "meli", ahora=AHORA)
    fila = datos["invitaciones"][0]["ofertas"][0]
    assert fila["aplicada_esperando"] is True
    assert fila["se_puede_aplicar"] is True
    html = api.get("/promociones").text
    assert "Aplicada, esperando confirmación." in html
    assert 'data-accion="salir"' in html
    assert 'data-promo-ref="P-MELI-DEAL"' in html
    assert 'data-accion="aplicar"' not in html


def test_invitacion_con_salir_sin_acuse_sigue_ofreciendo_salir(base):
    """A9 no esconde el reintento de Salir que A4 deja abierto (P2 review).

    El `aceptar` sigue `aceptada`; la `salir` quedo `enviada_sin_acuse` (5xx o
    timeout). La invitacion debe seguir mostrando «Salir», no un «Aplicar» que
    responde 409 por el indice unico.
    """
    conn, api = base
    _config(conn)
    _siembra_meli(conn)
    _accion_efectiva(conn, accion="aceptar")
    _accion_efectiva(conn, accion="salir", estado="enviada_sin_acuse")
    datos = carga_promociones(conn, "meli", ahora=AHORA)
    fila = datos["invitaciones"][0]["ofertas"][0]
    assert fila["aplicada_esperando"] is True
    html = api.get("/promociones").text
    assert "Aplicada, esperando confirmación." in html
    assert 'data-accion="salir"' in html
    assert 'data-accion="aplicar"' not in html


def test_invitacion_con_salir_aceptado_vuelve_a_aplicar(base):
    """Una `salir` sellada `aceptada` supera el `aceptar` (flujo real)."""
    conn, api = base
    _config(conn)
    _siembra_meli(conn)
    _accion_efectiva(conn, accion="aceptar")
    _accion_efectiva(conn, accion="salir")
    datos = carga_promociones(conn, "meli", ahora=AHORA)
    fila = datos["invitaciones"][0]["ofertas"][0]
    assert fila["aplicada_esperando"] is False
    html = api.get("/promociones").text
    assert 'data-accion="aplicar"' in html
