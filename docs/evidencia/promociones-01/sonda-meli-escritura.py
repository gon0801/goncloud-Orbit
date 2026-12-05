"""Sonda de sellado de escritura de promociones de Mercado Libre (PROMOCIONES 01, S5).

Ceremonia igual a `tools/precio_sonda.py`: por omision es **dry-run** (solo
lecturas) e imprime la candidata, el precio inicial, el precio al descuento
minimo y el plan exacto, sin escribir. Solo muta cuando se pasan juntos
`--acepto-mutacion-real` y `--go <literal>`.

Que sella, sobre UNA publicacion:

1. Antes de escribir:
   - elige la publicacion activa con invitacion DEAL abierta (`v_promo_vigente`)
     con menos piezas vendidas en 180 dias y cuenta S4 valida;
   - exige `GET /items/{id}` con `status=active` y `original_price` nulo, y
     guarda `price` y `original_price`;
   - exige `GET /seller-promotions/items/{id}?app_version=v2` sin ninguna
     oferta `started` ni `pending`;
   - prueba las dos rutas con GET y escribe en `/seller-promotions` si responde;
     `/marketplace/seller-promotions` solo si la primera no responde.
2. `POST` de aceptacion al descuento minimo (`max_discounted_price`, ~5 %).
3. Sondeo acotado de GET (hasta 2 minutos) hasta ver la oferta `pending` o
   `started`, registrando tambien `GET /items/{id}` durante la promocion.
4. `DELETE` de salida (`promotion_type` y `promotion_id` en params).
5. Sondeo acotado de GET (hasta 2 minutos) hasta que no quede ninguna oferta
   `started` ni `pending`.
6. `GET /items/{id}` final: `price` y `original_price` iguales a los del paso 1.

Leccion de P5: en la API de Mercado Libre `max_discounted_price` es el precio
MAS ALTO permitido (el descuento MINIMO, ~5 %) y `min_discounted_price` es el
mas bajo (descuento maximo, 60-80 %). La sonda elige el primero y aborta antes
de escribir si el descuento real supera 10 %.

Limpieza ante cualquier fallo: los pasos 2 a 5 van en `try ... finally`. Si se
intento el POST y no se confirmo la salida, el `finally` manda el DELETE
SIEMPRE (3 reintentos) y confirma con un sondeo acotado. Si aun asi queda una
oferta activa o pendiente, la salida empieza con el aviso para salir desde el
panel de Mercado Libre y termina con codigo distinto de 0.

Toda la salida y todo cuerpo de respuesta pasan por `app.redaction.scrub`:
cero tokens, cookies, Authorization, refresh_token ni DSN.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
import time
from decimal import Decimal, InvalidOperation

import httpx

from app.ceremonia import ErrorCeremonia, valida_ceremonia
from app.db import OrbitDbError, connect
from app.estimacion_reader import leer_cuentas_para_promos
from app.meli.client import MELI_BASE, MeliCredentials
from app.promos.evaluacion import CuentaBase
from app.redaction import register_secret, scrub

RUTA_PROMOCIONES = "/seller-promotions/items/{item}"
RUTA_MARKETPLACE = "/marketplace/seller-promotions/items/{item}"
RUTA_ITEM = "/items/{item}"

SEGUNDOS_SONDEO = 120.0
INTERVALO_SONDEO = 5.0
MAX_REINTENTOS_DELETE = 3
DESCUENTO_MAXIMO = Decimal("0.10")
ESTADOS_ACTIVOS = ("started", "pending")
_PROMO_ID = re.compile(r"^[A-Za-z0-9_-]+$")

AVISO_LEFTOVER = (
    "ALERTA: la oferta de Mercado Libre QUEDO ACTIVA o PENDIENTE en la publicacion {item}."
    " Sal a la promocion AHORA desde el panel de Mercado Libre (Ventas > Promociones)"
    " y confirma que la publicacion vuelve a su precio de lista. Exposicion maxima:"
    " 1 publicacion con ~5 % de descuento."
)

# Candidatas DEAL abiertas de la ultima foto valida, con las piezas vendidas en
# 180 dias por publicacion. `GROUP BY` colapsa las dos rutas de MeLi (la fila
# por promocion y la fila por publicacion) en una sola oferta por publicacion.
_SQL_CANDIDATAS = """
WITH cand AS (
    SELECT externo, listing_id, promo_ref,
           max(limite_aceptar) AS limite_aceptar,
           max(nombre)         AS nombre
      FROM v_promo_vigente
     WHERE platform = 'meli'
       AND tipo = 'DEAL'
       AND es_invitacion
       AND estado = 'candidata'
       AND listing_id IS NOT NULL
     GROUP BY externo, listing_id, promo_ref
), ventas AS (
    SELECT a.listing_id,
           sum(le.quantity) FILTER (WHERE le.event_date >= current_date - 180) AS unid_180d
      FROM ledger_event le
      JOIN ledger_event_atribucion a
        ON a.ledger_event_id = le.id AND a.platform = 'meli'
     WHERE le.platform = 'meli' AND le.kind = 'sale'
     GROUP BY 1
)
SELECT c.externo, c.listing_id, c.promo_ref, c.nombre, c.limite_aceptar,
       l.seller_sku, coalesce(v.unid_180d, 0) AS unid_180d
  FROM cand c
  JOIN listing l ON l.id = c.listing_id AND l.platform = 'meli'
  LEFT JOIN ventas v ON v.listing_id = c.listing_id
 ORDER BY unid_180d ASC, c.externo ASC
"""


class Abortar(RuntimeError):
    """Fallo fail-closed de la sonda: mensaje al dueno, exit 2."""


class RechazoCandidata(Abortar):
    """La candidata no cumple una precondicion; se prueba la siguiente."""


class Bitacora:
    """Acumula la salida para poder anteponer el aviso de oferta leftover.

    El aviso tiene que quedar en la PRIMERA linea del archivo de evidencia, y
    solo se sabe al final; por eso se guarda todo y se emite al cerrar.
    """

    def __init__(self) -> None:
        self.lineas: list[str] = []

    def linea(self, texto: str = "") -> None:
        self.lineas.append(scrub(texto))

    def emitir(self, alerta: str | None = None) -> None:
        if alerta:
            print(scrub(alerta), flush=True)
        for linea in self.lineas:
            print(linea, flush=True)


def _json(valor: object) -> str:
    return scrub(json.dumps(valor, ensure_ascii=False, sort_keys=True, default=str))


def _decimal(valor: object) -> Decimal | None:
    """Monto de la fuente como `Decimal`; invalido o no finito, `None`."""
    if valor is None or isinstance(valor, bool):
        return None
    try:
        numero = Decimal(str(valor).strip())
    except (InvalidOperation, ValueError):
        return None
    return numero if numero.is_finite() else None


def _monto(valor: Decimal) -> str:
    return f"{valor:.2f}"


def _dsn_lectura() -> str:
    dsn = os.environ.get("ORBIT_DSN_READ")
    if not dsn:
        raise Abortar("ORBIT_DSN_READ no esta en el entorno (la sonda jamas usa admin)")
    return dsn


class ApiMeli:
    """HTTP crudo con el pase del bridge: GET, POST y DELETE a MeLi."""

    def __init__(self, token: str) -> None:
        register_secret(token)
        self._cliente = httpx.Client(base_url=MELI_BASE, timeout=30.0)
        self._headers = {"Authorization": "Bearer " + token, "Accept": "application/json"}

    def close(self) -> None:
        self._cliente.close()

    @staticmethod
    def _cuerpo(respuesta: httpx.Response) -> object:
        try:
            return respuesta.json()
        except ValueError:
            return {"_texto": scrub(respuesta.text[:500])}

    def get(self, ruta: str, params: dict | None = None) -> tuple[int, object]:
        respuesta = self._cliente.get(ruta, params=params, headers=self._headers)
        return respuesta.status_code, self._cuerpo(respuesta)

    def post(self, ruta: str, params: dict, cuerpo: str) -> tuple[int, object]:
        respuesta = self._cliente.request(
            "POST",
            ruta,
            params=params,
            content=cuerpo.encode("utf-8"),
            headers={**self._headers, "Content-Type": "application/json"},
        )
        return respuesta.status_code, self._cuerpo(respuesta)

    def delete(self, ruta: str, params: dict) -> tuple[int, object]:
        respuesta = self._cliente.request("DELETE", ruta, params=params, headers=self._headers)
        return respuesta.status_code, self._cuerpo(respuesta)


def _candidatas(conn, ahora: dt.datetime) -> tuple[list[tuple], dict]:
    filas = conn.execute(_SQL_CANDIDATAS).fetchall()
    if not filas:
        raise Abortar("v_promo_vigente no tiene candidatas DEAL abiertas")
    ids = sorted({int(fila[1]) for fila in filas})
    cuentas = leer_cuentas_para_promos(conn, ids, as_of=ahora)
    validas = [fila for fila in filas if isinstance(cuentas.get(int(fila[1])), CuentaBase)]
    if not validas:
        raise Abortar("ninguna candidata DEAL tiene cuenta S4 valida")
    return validas, cuentas


def _filas_promocion(cuerpo: object, ruta: str) -> list[dict]:
    if not isinstance(cuerpo, list):
        raise RechazoCandidata(f"{ruta} no respondio una lista")
    if any(not isinstance(fila, dict) for fila in cuerpo):
        raise RechazoCandidata(f"{ruta} trajo un elemento que no es objeto")
    return cuerpo


def _elige_ruta(api: ApiMeli, item: str, bitacora: Bitacora) -> tuple[str, list[dict]]:
    """Prueba las dos rutas con GET; prefiere `/seller-promotions` si responde."""
    resultados: list[tuple[str, int, object, bool]] = []
    for ruta in (RUTA_PROMOCIONES.format(item=item), RUTA_MARKETPLACE.format(item=item)):
        estado, cuerpo = api.get(ruta, {"app_version": "v2"})
        es_lista = isinstance(cuerpo, list) and all(isinstance(f, dict) for f in cuerpo)
        bitacora.linea(
            f"[rutas] GET {ruta}?app_version=v2 -> HTTP {estado}"
            f" ({'lista' if es_lista else type(cuerpo).__name__})"
        )
        resultados.append((ruta, estado, cuerpo, es_lista))
    for ruta, estado, cuerpo, es_lista in resultados:
        if estado == 200 and es_lista:
            return ruta, _filas_promocion(cuerpo, ruta)
    estados = ", ".join(f"{ruta} -> HTTP {estado}" for ruta, estado, _, _ in resultados)
    if any(estado in (401, 403) for _, estado, _, _ in resultados):
        raise Abortar(f"acceso rechazado al leer promociones ({estados})")
    raise Abortar(f"ninguna ruta de seller-promotions respondio una lista ({estados})")


def _preflight(
    api: ApiMeli, candidata: tuple, bitacora: Bitacora
) -> tuple[str, str, Decimal, Decimal | None, dict, list[dict], str]:
    """Valida la candidata y devuelve lo que se sella.

    Devuelve `(item, ruta, precio_inicial, original_inicial, oferta_deal, filas,
    promo_id)`.
    """
    item, _listing, promo_ref, _nombre, _limite, sku, unid = candidata
    bitacora.linea(f"[candidata] item={item} sku={sku} unidades_180d={unid} promo={promo_ref}")

    estado, detalle = api.get(RUTA_ITEM.format(item=item))
    bitacora.linea(
        f"[paso1] GET {RUTA_ITEM.format(item=item)} -> HTTP {estado}"
        f" status={_json(detalle.get('status') if isinstance(detalle, dict) else detalle)}"
    )
    if estado in (401, 403):
        raise Abortar(f"acceso rechazado ({estado}) a /items/{item}: pase del bridge vencido")
    if estado != 200 or not isinstance(detalle, dict):
        raise RechazoCandidata(f"/items/{item} no respondio objeto con HTTP 200")
    if detalle.get("status") != "active":
        raise RechazoCandidata(f"/items/{item} no esta activa (status={detalle.get('status')})")
    original = _decimal(detalle.get("original_price"))
    if detalle.get("original_price") is not None:
        raise RechazoCandidata(
            f"/items/{item} ya tiene original_price={detalle.get('original_price')}"
        )
    precio = _decimal(detalle.get("price"))
    if precio is None or precio <= 0:
        raise RechazoCandidata(f"/items/{item} sin price valido ({detalle.get('price')!r})")

    ruta, filas = _elige_ruta(api, item, bitacora)
    activas = [fila for fila in filas if fila.get("status") in ESTADOS_ACTIVOS]
    if activas:
        raise RechazoCandidata(
            f"/items/{item} ya tiene ofertas {sorted({f.get('status') for f in activas})}"
        )
    deal = next(
        (
            fila
            for fila in filas
            if fila.get("type") == "DEAL" and fila.get("status") == "candidate"
        ),
        None,
    )
    if deal is None:
        raise RechazoCandidata(f"/items/{item} no tiene invitacion DEAL en estado candidate")
    promo_id = deal.get("id")
    if not isinstance(promo_id, str) or not _PROMO_ID.fullmatch(promo_id):
        raise RechazoCandidata(f"DEAL de {item} sin id de promocion valido: {promo_id!r}")
    if deal.get("original_price") is not None:
        base_deal = _decimal(deal.get("original_price"))
        if base_deal != precio:
            raise RechazoCandidata(
                f"original_price del DEAL ({base_deal}) no coincide con /items ({precio})"
            )

    minimo = _decimal(deal.get("min_discounted_price"))
    maximo = _decimal(deal.get("max_discounted_price"))
    sugerido = _decimal(deal.get("suggested_discounted_price"))
    bitacora.linea(
        f"[paso1] oferta DEAL {promo_id}: price_inicial={_monto(precio)}"
        f" original_price={detalle.get('original_price')!r}"
        f" min={_monto(minimo) if minimo is not None else None}"
        f" max={_monto(maximo) if maximo is not None else None}"
        f" sugerido={_monto(sugerido) if sugerido is not None else None}"
    )
    if maximo is None or maximo <= 0:
        raise RechazoCandidata(f"DEAL de {item} sin max_discounted_price valido ({maximo!r})")
    if maximo >= precio:
        raise RechazoCandidata(
            f"max_discounted_price ({maximo}) no es menor que el precio de lista ({precio})"
        )
    return item, ruta, precio, original, deal, filas, promo_id


def _plan(precio: Decimal, maximo: Decimal | None) -> tuple[Decimal, Decimal]:
    """Precio elegido y su descuento real; aborta si supera el 10 %."""
    if maximo is None:
        raise Abortar("sin max_discounted_price para elegir el descuento minimo")
    elegido = maximo
    if elegido != maximo:  # asercion dura: se elige exactamente max_discounted_price
        raise Abortar(f"precio elegido {elegido} != max_discounted_price {maximo}")
    if elegido != elegido.quantize(Decimal("0.01")):
        raise Abortar(f"max_discounted_price {elegido} tiene mas de 2 decimales; no se redondea")
    descuento = Decimal(1) - (elegido / precio)
    if descuento <= 0:
        raise Abortar(f"descuento no positivo ({descuento}); el precio elegido no rebaja")
    if descuento > DESCUENTO_MAXIMO:
        raise Abortar(
            f"descuento {descuento:.4%} supera el tope {DESCUENTO_MAXIMO:.0%}:"
            f" elegido={elegido} precio={precio}"
        )
    return elegido, descuento


def _hay_activas(filas: list[dict]) -> list[dict]:
    return [fila for fila in filas if fila.get("status") in ESTADOS_ACTIVOS]


def _estado_deal(filas: list[dict], promo_id: str) -> str | None:
    for fila in filas:
        if fila.get("type") == "DEAL" and (fila.get("id") == promo_id or "id" not in fila):
            estado = fila.get("status")
            return estado if isinstance(estado, str) else None
    return None


def _sondea_activa(
    api: ApiMeli, ruta: str, promo_id: str, bitacora: Bitacora, titulo: str
) -> tuple[bool, list[dict], float]:
    inicio = time.monotonic()
    filas: list[dict] = []
    while time.monotonic() - inicio < SEGUNDOS_SONDEO:
        estado, cuerpo = api.get(ruta, {"app_version": "v2"})
        if estado == 200 and isinstance(cuerpo, list):
            filas = cuerpo
            activas = [f for f in _hay_activas(filas) if f.get("type") == "DEAL"]
            if activas:
                bitacora.linea(
                    f"[{titulo}] oferta DEAL {promo_id} activa tras"
                    f" {time.monotonic() - inicio:.1f}s estado={activas[0].get('status')}"
                )
                return True, filas, time.monotonic() - inicio
        time.sleep(INTERVALO_SONDEO)
    bitacora.linea(f"[{titulo}] sin oferta activa tras {SEGUNDOS_SONDEO:.0f}s")
    return False, filas, time.monotonic() - inicio


def _sondea_limpia(
    api: ApiMeli, ruta: str, promo_id: str, bitacora: Bitacora, titulo: str
) -> tuple[bool, list[dict]]:
    inicio = time.monotonic()
    filas: list[dict] = []
    while time.monotonic() - inicio < SEGUNDOS_SONDEO:
        estado, cuerpo = api.get(ruta, {"app_version": "v2"})
        if estado == 200 and isinstance(cuerpo, list):
            filas = cuerpo
            if not _hay_activas(filas):
                bitacora.linea(
                    f"[{titulo}] sin ofertas started/pending tras {time.monotonic() - inicio:.1f}s;"
                    f" DEAL={_estado_deal(filas, promo_id) or 'ausente'}"
                )
                return True, filas
        time.sleep(INTERVALO_SONDEO)
    bitacora.linea(f"[{titulo}] siguen ofertas activas tras {SEGUNDOS_SONDEO:.0f}s")
    return False, filas


def _item_durante(api: ApiMeli, item: str, bitacora: Bitacora) -> None:
    estado, detalle = api.get(RUTA_ITEM.format(item=item))
    if isinstance(detalle, dict):
        bitacora.linea(
            f"[paso3] GET /items/{item} durante la promo -> HTTP {estado}"
            f" price={detalle.get('price')!r} original_price={detalle.get('original_price')!r}"
        )
    else:
        bitacora.linea(f"[paso3] GET /items/{item} durante la promo -> HTTP {estado}")


def _delete(api: ApiMeli, ruta: str, promo_id: str, bitacora: Bitacora, etiqueta: str):
    params = {"promotion_type": "DEAL", "promotion_id": promo_id, "app_version": "v2"}
    estado, respuesta = api.delete(ruta, params)
    bitacora.linea(
        f"[{etiqueta}] DELETE {ruta} params={_json(params)} -> HTTP {estado}"
        f" respuesta={_json(respuesta)}"
    )
    return estado, respuesta


def _limpia_siempre(api: ApiMeli, ruta: str, promo_id: str, item: str, bitacora: Bitacora) -> bool:
    """DELETE con 3 reintentos y sondeo; True si no queda oferta activa."""
    bitacora.linea(
        f"[limpieza] item={item} POST intentado sin salida confirmada: DELETE incondicional"
    )
    for intento in range(1, MAX_REINTENTOS_DELETE + 1):
        try:
            estado, _ = _delete(api, ruta, promo_id, bitacora, f"limpieza-intento-{intento}")
            if 200 <= estado < 300 or estado == 404:
                break
        except (httpx.HTTPError, OSError) as exc:
            bitacora.linea(f"[limpieza] DELETE intento {intento} fallo: {scrub(str(exc))}")
        time.sleep(INTERVALO_SONDEO)
    try:
        limpio, filas = _sondea_limpia(api, ruta, promo_id, bitacora, "limpieza-sondeo")
    except (httpx.HTTPError, OSError) as exc:
        bitacora.linea(f"[limpieza] sondeo fallo: {scrub(str(exc))}")
        return False
    if not limpio:
        activas = _hay_activas(filas)
        bitacora.linea(
            f"[limpieza] quedan ofertas activas: {_json([f.get('status') for f in activas])}"
        )
    return limpio


def _corre_vivo(
    api: ApiMeli,
    ruta: str,
    item: str,
    promo_id: str,
    precio: Decimal,
    original: Decimal | None,
    elegido: Decimal,
    body: str,
    bitacora: Bitacora,
) -> tuple[int, str | None]:
    """Pasos 2 a 6 dentro de try/finally; devuelve (exit, aviso_first_line)."""
    post_intentado = False
    salida_confirmada = False
    aviso: str | None = None
    fallo: str | None = None
    try:
        # Paso 2: POST de aceptacion al descuento minimo.
        post_intentado = True
        params_post = {"app_version": "v2"}
        estado, respuesta = api.post(ruta, params_post, body)
        bitacora.linea(f"[paso2] POST {ruta} params={_json(params_post)} body={scrub(body)}")
        bitacora.linea(f"[paso2] HTTP {estado} respuesta={_json(respuesta)}")
        if not 200 <= estado < 300:
            raise Abortar(f"POST de aceptacion rechazado con HTTP {estado}")

        # Paso 3: la oferta pasa a pending o started.
        visto, _, _ = _sondea_activa(api, ruta, promo_id, bitacora, "paso3")
        if not visto:
            raise Abortar("la oferta no paso a pending/started en 2 minutos")
        _item_durante(api, item, bitacora)

        # Paso 4: DELETE de salida.
        estado_del, _ = _delete(api, ruta, promo_id, bitacora, "paso4")
        if not (200 <= estado_del < 300 or estado_del == 404):
            raise Abortar(f"DELETE de salida rechazado con HTTP {estado_del}")

        # Paso 5: la oferta vuelve a candidate (sin started ni pending).
        limpio, _ = _sondea_limpia(api, ruta, promo_id, bitacora, "paso5")
        if not limpio:
            raise Abortar("la oferta no volvio a candidate en 2 minutos")
        salida_confirmada = True
    except Abortar as exc:
        fallo = scrub(str(exc))
        bitacora.linea(f"[error] {fallo}")
    except (httpx.HTTPError, OSError) as exc:
        fallo = f"red en los pasos 2-5: {scrub(str(exc))}"
        bitacora.linea(f"[error] {fallo}")
    finally:
        if post_intentado and not salida_confirmada:
            if _limpia_siempre(api, ruta, promo_id, item, bitacora):
                salida_confirmada = True
                bitacora.linea("[limpieza] salida confirmada: no queda oferta activa")
            else:
                aviso = AVISO_LEFTOVER.format(item=item)

    if aviso:
        return 3, aviso
    if not salida_confirmada:
        bitacora.linea("[error] no se pudo confirmar la salida de la promocion")
        return 1, None

    # Paso 6: estado final identico al inicial (se registra aun si hubo fallo).
    try:
        confirmado = _confirma_final(api, ruta, item, promo_id, precio, original, bitacora)
    except (httpx.HTTPError, OSError) as exc:
        bitacora.linea(f"[paso6] fallo de red: {scrub(str(exc))}")
        confirmado = False
    if not confirmado:
        return 1, None
    if fallo:
        bitacora.linea(f"[error] la sonda no sello la ida y vuelta: {fallo}")
        return 1, None
    bitacora.linea("[paso6] OK: precio, original_price y ofertas iguales al estado inicial")
    return 0, None


def _confirma_final(
    api: ApiMeli,
    ruta: str,
    item: str,
    promo_id: str,
    precio: Decimal,
    original: Decimal | None,
    bitacora: Bitacora,
) -> bool:
    inicio = time.monotonic()
    while time.monotonic() - inicio < SEGUNDOS_SONDEO:
        estado_item, detalle = api.get(RUTA_ITEM.format(item=item))
        estado_promo, cuerpo = api.get(ruta, {"app_version": "v2"})
        filas = cuerpo if isinstance(cuerpo, list) else []
        precio_final = _decimal(detalle.get("price")) if isinstance(detalle, dict) else None
        original_final = (
            _decimal(detalle.get("original_price")) if isinstance(detalle, dict) else None
        )
        sin_activas = not _hay_activas(filas)
        iguales = precio_final == precio and original_final == original
        if estado_item == 200 and estado_promo == 200 and sin_activas and iguales:
            bitacora.linea(
                f"[paso6] GET /items/{item} price={_monto(precio_final)}"
                f" original_price={detalle.get('original_price')!r}"
                f" DEAL={_estado_deal(filas, promo_id) or 'ausente'}"
            )
            return True
        time.sleep(INTERVALO_SONDEO)
    precio_txt = detalle.get("price") if isinstance(detalle, dict) else None
    original_txt = detalle.get("original_price") if isinstance(detalle, dict) else None
    bitacora.linea(
        f"[paso6] estado final distinto al inicial tras {SEGUNDOS_SONDEO:.0f}s:"
        f" price={precio_txt!r} original_price={original_txt!r}"
    )
    return False


def _ceremonia(args) -> bool:
    try:
        return valida_ceremonia(acepto=args.acepto_mutacion_real, go=args.go, exige_huella=False)
    except ErrorCeremonia as exc:
        raise Abortar(str(exc)) from None


def main(argv=None, *, api: ApiMeli | None = None, conn=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--acepto-mutacion-real", action="store_true")
    ap.add_argument("--go", default=None)
    args = ap.parse_args(argv)

    bitacora = Bitacora()
    propio_api = api is None
    propia_conn = conn is None
    try:
        mutar = _ceremonia(args)
        if conn is None:
            conn = connect(_dsn_lectura(), autocommit=True)
        if api is None:
            api = ApiMeli(MeliCredentials.from_secrets_dir().access_token)
        ahora = dt.datetime.now(dt.UTC)
        validas, _cuentas = _candidatas(conn, ahora)
        bitacora.linea(
            f"== PROMOCIONES 01 S5: sonda de escritura de Mercado Libre"
            f" ({'EN VIVO' if mutar else 'DRY-RUN'}) =="
        )
        bitacora.linea(
            f"[candidatas] {len(validas)} publicaciones DEAL con cuenta S4 valida;"
            f" se elige la de menos piezas en 180 dias"
        )

        elegida = None
        for candidata in validas:
            try:
                elegida = _preflight(api, candidata, bitacora)
                break
            except RechazoCandidata as exc:
                bitacora.linea(f"[descarta] {scrub(str(exc))}")

        if elegida is None:
            raise Abortar("ninguna candidata paso las precondiciones de lectura")

        item, ruta, precio, original, deal, filas, promo_id = elegida
        elegido, descuento = _plan(precio, _decimal(deal.get("max_discounted_price")))
        body = (
            '{"deal_price": '
            + _monto(elegido)
            + ', "promotion_id": "'
            + promo_id
            + '", "promotion_type": "DEAL"}'
        )
        params_delete = {
            "promotion_type": "DEAL",
            "promotion_id": promo_id,
            "app_version": "v2",
        }
        bitacora.linea(
            f"[plan] item={item} ruta={ruta}"
            f" precio_inicial={_monto(precio)} original_price={original!r}"
            f" elegido=max_discounted_price={_monto(elegido)}"
            f" descuento={descuento:.4%} (tope {DESCUENTO_MAXIMO:.0%})"
        )
        bitacora.linea(f"[plan] POST body={scrub(body)}")
        bitacora.linea(f"[plan] DELETE params={_json(params_delete)}")
        bitacora.linea(
            f"[plan] ofertas started/pending iniciales: {len(_hay_activas(filas))}"
            f" (DEAL={_estado_deal(filas, promo_id) or 'ausente'})"
        )

        if not mutar:
            bitacora.linea("[dry-run] sin --acepto-mutacion-real --go: no se escribe nada")
            bitacora.emitir()
            return 0

        codigo, aviso = _corre_vivo(
            api, ruta, item, promo_id, precio, original, elegido, body, bitacora
        )
        bitacora.linea(f"== RESULTADO: {'OK' if codigo == 0 else 'FALLA'} (exit {codigo}) ==")
        bitacora.emitir(alerta=aviso)
        return codigo
    except Abortar as exc:
        bitacora.linea(f"sonda: {scrub(str(exc))}")
        bitacora.linea("== RESULTADO: FALLA (exit 2) ==")
        bitacora.emitir()
        return 2
    except OrbitDbError as exc:
        bitacora.linea(f"sonda: {scrub(str(exc))}")
        bitacora.linea("== RESULTADO: FALLA (exit 2) ==")
        bitacora.emitir()
        return 2
    finally:
        if propio_api and api is not None:
            api.close()
        if propia_conn and conn is not None:
            conn.close()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Abortar as exc:
        print(f"sonda-meli-escritura: {scrub(str(exc))}", file=sys.stderr)
        sys.exit(2)
