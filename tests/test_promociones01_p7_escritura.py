"""PROMOCIONES 01 P7: escritura del precio rebajado de Amazon.

Transporte falso armado con los cuerpos que sello la sonda S7
(`docs/evidencia/promociones-01/sonda-amazon-merge.out.txt`):

- PATCH `/listings/2021-08-01/items/{seller}/{sku}?marketplaceIds=...` con
  `productType=PRODUCT`, `op=merge`, `path=/attributes/purchasable_offer`, los
  selectores (`marketplace_id`, `currency`, `audience=ALL`) y los importes como
  texto de 2 decimales.
- Poner descuento: `discounted_price=[{"schedule": [{"start_at", "end_at",
  "value_with_tax": "767.90"}]}]`.
- Quitar descuento (Salir): `discounted_price=None`.

Entrada real: `aplicar_accion(conn, accion_id, cliente=SpapiWriteClient)`, con
el clic creado por `crea_aceptar_amazon` / `crea_salir_amazon`. Cubre la tabla
de respuestas (ACCEPTED -> aceptada, INVALID -> rechazada, 5xx ->
enviada_sin_acuse), las tres causas de rechazo del clic, el modo `off` con su
permiso de reversa, el cuerpo serializable y la durabilidad con una conexion
`autocommit=False` leida desde OTRA conexion.
"""

from __future__ import annotations

import datetime as dt
import json
from decimal import Decimal

import httpx
import psycopg
import pytest
from psycopg.types.json import Json

from app.promos import acciones, acciones_amazon
from app.promos.amazon_escritura import construir_cuerpo_merge
from app.promos.modelo import moneda_de
from app.spapi.client import MERCADOS, SpapiClient
from app.spapi.write_client import (
    MutationNotAllowedError,
    SpapiWriteClient,
    _exigir_cuerpo_serializable,
)
from tests.helpers.pg import db_desde_template, pg_disponible
from tests.helpers.promos01 import cuenta

pytestmark = pytest.mark.skipif(not pg_disponible(), reason="sin Postgres local")

AHORA = dt.datetime.now(dt.UTC).replace(microsecond=0)
SKU = "9C-IXLT-VNZQ"
ASIN = "B0D89WBJCX"
PLATAFORMA = "amazon_mx"
MARKETPLACE = MERCADOS[PLATAFORMA]
MONEDA = moneda_de(PLATAFORMA)  # type: ignore[arg-type]
INICIO = AHORA + dt.timedelta(days=1)
FIN = INICIO + dt.timedelta(days=1)
PRECIO = Decimal("767.90")
CRED = {"lwa_app_id": "id-falsa", "lwa_client_secret": "secreto-falso", "refresh_token": "r"}


@pytest.fixture
def base():
    with db_desde_template("orbit_promos_p7_esc", autocommit=True) as (conn, _dsn):
        cuenta(
            conn,
            platform=PLATAFORMA,
            external_id=ASIN,
            sku=SKU,
            observada_en=AHORA,
            precio="768.90",
        )
        yield conn


def _config(conn, modo: str | None) -> None:
    settings = {} if modo is None else {"promos_escritura": {PLATAFORMA: modo}}
    conn.execute(
        "INSERT INTO config_version (label, settings) VALUES ('P7 fixture', %s)",
        (Json(settings),),
    )


def _lista(
    conn,
    *,
    observed_at: dt.datetime = AHORA,
    estado: str = "ninguno",
    descuentos: list | None = None,
) -> None:
    conn.execute(
        "INSERT INTO spapi_listing_estado_observation"
        " (seller_sku, asin, platform, status, product_type, last_updated_date,"
        "  api_version, observed_at, ingest_run_id, our_price, our_price_currency,"
        "  descuentos, descuento_estado)"
        " VALUES (%s, %s, %s, 'BUYABLE', 'STORAGE_BOX', NULL, '2021-08-01', %s,"
        "         NULL, %s, %s, %s, %s)",
        (
            SKU,
            ASIN,
            PLATAFORMA,
            observed_at,
            Decimal("768.90"),
            MONEDA,
            Json(descuentos) if descuentos is not None else None,
            estado,
        ),
    )


class _Red:
    """LWA automatico y PATCH scripteado; guarda el cuerpo que viajo."""

    def __init__(self, respuestas: list[tuple[int, dict]]):
        self.respuestas = list(respuestas)
        self.patchs: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/auth/o2/token":
            return httpx.Response(
                200, json={"access_token": "tok-1", "expires_in": 3600}, request=request
            )
        self.patchs.append(request)
        estado, cuerpo = self.respuestas.pop(0)
        return httpx.Response(estado, json=cuerpo, request=request)

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self)

    def cuerpos(self) -> list[dict]:
        return [json.loads(peticion.content) for peticion in self.patchs]


def _escritor(red: _Red, *, modo: str = "live") -> SpapiWriteClient:
    lector = SpapiClient(credentials=dict(CRED), transport=red.transport, sleep=lambda _s: None)
    return SpapiWriteClient(
        platform=PLATAFORMA,
        modo_confirmado=modo,
        lector=lector,
        transport=red.transport,
        sleep=lambda _s: None,
    )


def _aceptar(conn, *, precio: Decimal = PRECIO) -> int:
    return acciones_amazon.crea_aceptar_amazon(
        conn,
        actor="prueba",
        plataforma=PLATAFORMA,
        externo=SKU,
        precio=precio,
        inicio=INICIO,
        fin=FIN,
        ahora=AHORA,
    )


def _estado(conn, accion_id: int) -> tuple[str, object, object]:
    fila = conn.execute(
        "SELECT estado, acuse, motivo FROM promo_accion WHERE id = %s", (accion_id,)
    ).fetchone()
    return fila[0], fila[1], fila[2]


ACEPTADO = (200, {"issues": [], "sku": SKU, "status": "ACCEPTED", "submissionId": "5bc424"})
INVALIDO = (
    200,
    {"issues": [{"code": "INVALID_ATTRIBUTE"}], "sku": SKU, "status": "INVALID"},
)


def test_200_accepted_queda_aceptada_y_manda_el_cuerpo_de_s7(base):
    conn = base
    _config(conn, "live")
    _lista(conn)
    accion_id = _aceptar(conn)
    red = _Red([ACEPTADO])
    resultado = acciones.aplicar_accion(conn, accion_id, cliente=_escritor(red))
    assert resultado["estado"] == "aceptada"
    estado, acuse, _motivo = _estado(conn, accion_id)
    assert estado == "aceptada"
    assert acuse is not None

    (cuerpo,) = red.cuerpos()
    assert cuerpo == {
        "productType": "PRODUCT",
        "patches": [
            {
                "op": "merge",
                "path": "/attributes/purchasable_offer",
                "value": [
                    {
                        "marketplace_id": MARKETPLACE,
                        "currency": MONEDA,
                        "audience": "ALL",
                        "discounted_price": [
                            {
                                "schedule": [
                                    {
                                        "start_at": INICIO.strftime("%Y-%m-%dT%H:%M:%SZ"),
                                        "end_at": FIN.strftime("%Y-%m-%dT%H:%M:%SZ"),
                                        "value_with_tax": "767.90",
                                    }
                                ]
                            }
                        ],
                    }
                ],
            }
        ],
    }
    # Regla 4: el importe viaja como texto, nunca como numero binario.
    assert isinstance(
        cuerpo["patches"][0]["value"][0]["discounted_price"][0]["schedule"][0]["value_with_tax"],
        str,
    )
    _exigir_cuerpo_serializable(cuerpo)


def test_200_con_invalid_queda_rechazada(base):
    conn = base
    _config(conn, "live")
    _lista(conn)
    accion_id = _aceptar(conn)
    resultado = acciones.aplicar_accion(conn, accion_id, cliente=_escritor(_Red([INVALIDO])))
    assert resultado["estado"] == "rechazada"
    estado, acuse, _motivo = _estado(conn, accion_id)
    assert estado == "rechazada"
    assert acuse is not None


def test_5xx_queda_enviada_sin_acuse_y_no_se_reintenta(base):
    conn = base
    _config(conn, "live")
    _lista(conn)
    accion_id = _aceptar(conn)
    red = _Red([(503, {"message": "boom"})])
    resultado = acciones.aplicar_accion(conn, accion_id, cliente=_escritor(red))
    assert resultado["estado"] == "enviada_sin_acuse"
    assert len(red.patchs) == 1
    assert _estado(conn, accion_id)[0] == "enviada_sin_acuse"


def test_rechaza_el_clic_si_listings_dice_vigente_o_futuro(base):
    conn = base
    _config(conn, "live")
    _lista(conn, estado="vigente_o_futuro")
    with pytest.raises(acciones.AccionNoPermitida, match="vigente"):
        _aceptar(conn)
    total = conn.execute("SELECT count(*) FROM promo_accion").fetchone()[0]
    assert total == 0


def test_rechaza_el_clic_si_hay_un_aceptar_abierto_del_mismo_sku(base):
    conn = base
    _config(conn, "live")
    _lista(conn)
    accion_id = _aceptar(conn)
    acciones.aplicar_accion(conn, accion_id, cliente=_escritor(_Red([ACEPTADO])))
    with pytest.raises(acciones.AccionDuplicada, match="Aplicar"):
        _aceptar(conn)


def test_rechaza_el_clic_si_la_lectura_de_listings_tiene_mas_de_36_horas(base):
    conn = base
    _config(conn, "live")
    _lista(conn, observed_at=AHORA - dt.timedelta(hours=37))
    with pytest.raises(acciones.AccionNoPermitida, match="36"):
        _aceptar(conn)


def test_salir_manda_discounted_price_none(base):
    conn = base
    _lista(conn)
    accion_id = acciones_amazon.crea_salir_amazon(
        conn,
        actor="prueba",
        plataforma=PLATAFORMA,
        externo=SKU,
        ahora=AHORA,
    )
    red = _Red([ACEPTADO])
    resultado = acciones.aplicar_accion(conn, accion_id, cliente=_escritor(red, modo="off"))
    assert resultado["estado"] == "aceptada"
    (cuerpo,) = red.cuerpos()
    entrada = cuerpo["patches"][0]["value"][0]
    assert entrada["discounted_price"] is None
    assert set(entrada) == {"marketplace_id", "currency", "audience", "discounted_price"}


def test_en_off_aplicar_se_rechaza_y_salir_pasa_por_el_permiso_de_reversa(base):
    conn = base
    _lista(conn)
    _config(conn, None)  # ausencia = off por diseno
    with pytest.raises(acciones.AccionNoPermitida, match="modo apagado"):
        _aceptar(conn)

    salir_id = acciones_amazon.crea_salir_amazon(
        conn, actor="prueba", plataforma=PLATAFORMA, externo=SKU, ahora=AHORA
    )
    red = _Red([ACEPTADO])
    resultado = acciones.aplicar_accion(conn, salir_id, cliente=_escritor(red, modo="off"))
    assert resultado["estado"] == "aceptada"

    # Un merge con contenido que no es la reversa sigue rechazado en off.
    red_ajena = _Red([ACEPTADO])
    escritor_off = _escritor(red_ajena, modo="off")
    cuerpo_ajeno = construir_cuerpo_merge(
        platform=PLATAFORMA,
        moneda=MONEDA,
        inicio=INICIO,
        fin=FIN,
        precio=PRECIO,
    )
    with pytest.raises(MutationNotAllowedError):
        escritor_off.patch_listing(SKU, cuerpo_ajeno)
    assert red_ajena.patchs == []


def test_cuerpo_pasa_exigir_cuerpo_serializable(base):
    conn = base
    _lista(conn)
    cuerpo = construir_cuerpo_merge(
        platform=PLATAFORMA,
        moneda=MONEDA,
        inicio=INICIO,
        fin=FIN,
        precio=PRECIO,
    )
    _exigir_cuerpo_serializable(cuerpo)
    reversa = construir_cuerpo_merge(platform=PLATAFORMA, moneda=MONEDA, quitar=True)
    _exigir_cuerpo_serializable(reversa)
    # El candado de verdad rechaza un Decimal colado.
    with pytest.raises(ValueError, match="serializable"):
        _exigir_cuerpo_serializable({"precio": Decimal("1.00")})


def test_durabilidad_autocommit_false_leida_desde_otra_conexion():
    """Crear + aplicar + salir se ven desde OTRA conexion sin autocommit."""
    with db_desde_template("orbit_promos_p7_durable", autocommit=False) as (conn, dsn):
        observador = psycopg.connect(dsn, autocommit=True)
        try:
            _config(conn, "live")
            _lista(conn)
            conn.commit()

            accion_id = _aceptar(conn)
            assert (
                observador.execute(
                    "SELECT estado FROM promo_accion WHERE id = %s", (accion_id,)
                ).fetchone()[0]
                == "pendiente"
            )
            acciones.aplicar_accion(conn, accion_id, cliente=_escritor(_Red([ACEPTADO])))
            estado, acuse = observador.execute(
                "SELECT estado, acuse FROM promo_accion WHERE id = %s", (accion_id,)
            ).fetchone()
            assert estado == "aceptada"
            assert acuse is not None

            salir_id = acciones_amazon.crea_salir_amazon(
                conn, actor="prueba", plataforma=PLATAFORMA, externo=SKU, ahora=AHORA
            )
            assert (
                observador.execute(
                    "SELECT estado FROM promo_accion WHERE id = %s", (salir_id,)
                ).fetchone()[0]
                == "pendiente"
            )
            acciones.aplicar_accion(conn, salir_id, cliente=_escritor(_Red([ACEPTADO]), modo="off"))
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
