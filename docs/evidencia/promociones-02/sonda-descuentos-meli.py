"""Sonda S8 (PROMOCIONES 02): descuentos en pedidos de Mercado Libre. SOLO LECTURA.

Para que: saber como aparece en un pedido lo que Mercado Libre pone en una
promocion (compartida o no) y medir la base fiscal del reembolso en vez de
suponerla (diseno de PROMOCIONES 01, seccion 11, punto 3).

Que hace:

1. Lee los `order_id` de las ventas de Mercado Libre de los ultimos 120 dias
   desde `ledger_event` (`kind = 'sale'`, `platform = 'meli'`) con el rol de
   lectura (`ORBIT_DSN_READ`). Nunca llama a `/orders/search`: no se traen
   datos del comprador.
2. Para cada pedido hace su PROPIO GET de solo lectura a
   `https://api.mercadolibre.com/orders/{id}/discounts`, con `httpx` y el pase
   del bridge (`MeliCredentials.from_secrets_dir()`), a 1 llamada por segundo.
   No usa `ClienteMeli` porque este solo acepta objetos y `get_lista` solo la
   ruta de promociones; la sonda debe aceptar objeto o lista.
3. Cuenta aparte los 404 ("sin descuentos"), reintenta 3 veces con espera
   creciente los 429/5xx/timeout (respetando `Retry-After`) y se detiene sin
   concluir nada ante 401/403.
4. Escribe un reporte redactado (`app.redaction.scrub`): montos, tipo de
   promocion y reparto vendedor/plataforma, SIN codigos de cupon, nombres ni
   emails. Solo imprime los `order_id` de los pedidos con descuento (no son
   datos personales).
5. Para cada pedido con aporte de plataforma cruza sus filas `sale`, `fee` y
   `withholding` de `ledger_event` y compara la comision y las retenciones
   contra TRES bases (`sale - plataforma`, `sale`, `sale + plataforma`), sin
   asumir que `sale` sea el precio pagado. `sale` es el monto bruto del ledger.
6. Cierra con una conclusion explicita: (A) CONTRATO SELLADO solo si hay un
   pedido CO-FONDEADO (`vendedor > 0` y `plataforma > 0`) con reparto y base
   fiscal legibles; (B) DESCUENTOS SIN COMPARTIDOS si hay descuentos pero
   ninguno co-fondeado; o (C) SIN PEDIDOS CON DESCUENTO.

Cero escrituras a plataformas: solo GET y SELECT. Toda salida pasa por `scrub`.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from urllib.parse import urlsplit, urlunsplit

import httpx
import psycopg

from app.meli.client import MELI_BASE, MeliCredentials
from app.redaction import redact_dsn, register_secret, scrub

DIAS_VENTANA = 120
INTERVALO_SEGUNDOS = 1.0
MAX_REINTENTOS = 3
ESPERA_INICIAL = 2.0
TIMEOUT = 30.0
PASO_REDONDO = Decimal("0.05")  # puntos porcentuales (5 pb)
IVA = Decimal("1.16")  # IVA 16 % de referencia para la base de retenciones
RUTA = "/orders/{oid}/discounts"

_SQL_ORDENES = """
SELECT DISTINCT order_id
  FROM ledger_event
 WHERE platform = 'meli' AND kind = 'sale' AND order_id IS NOT NULL
   AND event_date >= current_date - %s
 ORDER BY order_id
"""

_SQL_LEDGER = """
SELECT order_id, kind, event_date, amount, amount_currency, fee_type, quantity
  FROM ledger_event
 WHERE platform = 'meli'
   AND order_id = ANY(%s)
   AND kind IN ('sale', 'fee', 'withholding')
 ORDER BY order_id, event_date, kind, id
"""


class Abortar(RuntimeError):
    """Fallo fail-closed de la sonda: mensaje al dueno, exit 2."""


class AccesoRechazado(Abortar):
    """401/403: se detiene sin concluir nada (pase del bridge vencido)."""


def _emit(texto: str = "") -> None:
    print(scrub(texto), flush=True)


def _dsn_red(dsn: str) -> str:
    """La DSN del contenedor apunta a 127.0.0.1 (tunel del host); dentro de la
    red de docker la base es `orbit-db-1`. Solo se cambia el host."""
    partes = urlsplit(dsn)
    netloc = partes.netloc.replace("127.0.0.1", "orbit-db-1").replace("localhost", "orbit-db-1")
    return urlunsplit((partes.scheme, netloc, partes.path, partes.query, partes.fragment))


def _dsn_lectura() -> str:
    dsn = os.environ.get("ORBIT_DSN_READ")
    if not dsn:
        raise Abortar("ORBIT_DSN_READ no esta en el entorno (la sonda jamas usa admin)")
    redact_dsn(dsn)  # registra la password para `scrub` antes de cualquier error
    return _dsn_red(dsn)


def _decimal(valor: object) -> Decimal | None:
    """Monto de la fuente como `Decimal`; invalido o no finito, `None`."""
    if valor is None or isinstance(valor, bool):
        return None
    try:
        numero = Decimal(str(valor).strip())
    except (InvalidOperation, ValueError):
        return None
    return numero if numero.is_finite() else None


def _monto(valor: Decimal | None) -> str:
    return "None" if valor is None else f"{valor:.4f}"


def _retry_after(valor: str | None) -> float | None:
    if not valor:
        return None
    texto = valor.strip()
    return float(texto) if texto.isdigit() else None


def _json_o_none(respuesta: httpx.Response) -> object:
    try:
        return respuesta.json()
    except ValueError:
        return None


def _llaves(cuerpo: object) -> list[str]:
    if isinstance(cuerpo, dict):
        return sorted(str(k) for k in cuerpo)
    if isinstance(cuerpo, list):
        llaves: set[str] = set()
        for elemento in cuerpo:
            if isinstance(elemento, dict):
                llaves.update(str(k) for k in elemento)
        return sorted(llaves)
    return []


class Respuesta:
    """Resultado de una consulta: estado HTTP, cuerpo parseado y error de red."""

    def __init__(self, status: int | None, cuerpo: object, error: str | None = None) -> None:
        self.status = status
        self.cuerpo = cuerpo
        self.error = error


class ApiDescuentos:
    """GET crudo de solo lectura a `/orders/{id}/discounts` a 1 llamada/segundo."""

    def __init__(
        self,
        token: str,
        *,
        transport: httpx.BaseTransport | None = None,
        dormir=time.sleep,
        timeout: float = TIMEOUT,
    ) -> None:
        register_secret(token)
        self._dormir = dormir
        self._ultimo: float | None = None
        self.llamadas = 0
        self._cliente = httpx.Client(base_url=MELI_BASE, transport=transport, timeout=timeout)
        self._headers = {"Authorization": "Bearer " + token, "Accept": "application/json"}

    def close(self) -> None:
        self._cliente.close()

    def _ritmo(self) -> None:
        """Nunca dos llamadas separadas por menos de `INTERVALO_SEGUNDOS`."""
        if self._ultimo is not None:
            restante = INTERVALO_SEGUNDOS - (time.monotonic() - self._ultimo)
            if restante > 0:
                self._dormir(restante)
        self._ultimo = time.monotonic()

    def consulta(self, oid: str) -> Respuesta:
        espera = ESPERA_INICIAL
        error: str | None = None
        for intento in range(MAX_REINTENTOS + 1):
            self._ritmo()
            self.llamadas += 1
            try:
                resp = self._cliente.get(RUTA.format(oid=oid), headers=self._headers)
            except (httpx.HTTPError, OSError) as exc:
                error = f"{type(exc).__name__}: {scrub(str(exc))}"
                if intento == MAX_REINTENTOS:
                    break
                self._dormir(espera)
                espera *= 2
                continue

            if resp.status_code in (401, 403):
                raise AccesoRechazado(f"acceso rechazado (HTTP {resp.status_code})")

            if resp.status_code == 404:
                return Respuesta(404, _json_o_none(resp))

            if resp.status_code == 429 or 500 <= resp.status_code < 600:
                error = f"HTTP {resp.status_code}"
                if intento == MAX_REINTENTOS:
                    break
                retry_after = _retry_after(resp.headers.get("Retry-After"))
                self._dormir(retry_after if retry_after is not None else espera)
                espera = max(espera * 2, retry_after or 0.0)
                continue

            cuerpo = _json_o_none(resp)
            if resp.status_code == 200 and cuerpo is None:
                error = "HTTP 200 sin JSON legible"
                if intento == MAX_REINTENTOS:
                    break
                self._dormir(espera)
                espera *= 2
                continue
            return Respuesta(resp.status_code, cuerpo)

        return Respuesta(None, None, error or "reintentos agotados")


def _ordenes(conn) -> list[str]:
    filas = conn.execute(_SQL_ORDENES, (DIAS_VENTANA,)).fetchall()
    ordenes: list[str] = []
    for fila in filas:
        oid = fila[0] if not isinstance(fila, dict) else fila["order_id"]
        if oid is not None:
            ordenes.append(str(oid))
    return ordenes


def _filas_ledger(conn, order_ids: list[str]) -> dict[str, list[dict]]:
    por_orden: dict[str, list[dict]] = {}
    if not order_ids:
        return por_orden
    filas = conn.execute(_SQL_LEDGER, (order_ids,)).fetchall()
    for fila in filas:
        if isinstance(fila, dict):
            datos = fila
        else:
            datos = {
                "order_id": fila[0],
                "kind": fila[1],
                "event_date": fila[2],
                "amount": fila[3],
                "amount_currency": fila[4],
                "fee_type": fila[5],
                "quantity": fila[6],
            }
        por_orden.setdefault(str(datos["order_id"]), []).append(datos)
    return por_orden


def _descuentos_de(cuerpo: object) -> tuple[list[dict], list[str]]:
    """Normaliza objeto o lista a una lista de descuentos y sus llaves de nivel superior."""
    if isinstance(cuerpo, dict):
        detalles = cuerpo.get("details")
        if isinstance(detalles, list):
            return [d for d in detalles if isinstance(d, dict)], _llaves(detalles)
        return [], _llaves(cuerpo)
    if isinstance(cuerpo, list):
        return [d for d in cuerpo if isinstance(d, dict)], _llaves(cuerpo)
    return [], []


def _comparte(detalle: dict) -> tuple[Decimal | None, Decimal | None, Decimal | None]:
    """(vendedor, plataforma, total) sumando los `amounts` de los items.

    `amounts.total` es el descuento total; `amounts.seller` la parte del
    vendedor; la plataforma aporta `total - seller`. Ignora `coupon.id`.
    """
    vendedor = Decimal(0)
    total = Decimal(0)
    vistos = False
    items = detalle.get("items")
    if not isinstance(items, list):
        return None, None, None
    for item in items:
        if not isinstance(item, dict):
            continue
        montos = item.get("amounts")
        if not isinstance(montos, dict):
            continue
        monto_total = _decimal(montos.get("total"))
        monto_vendedor = _decimal(montos.get("seller"))
        if monto_total is None or monto_vendedor is None:
            continue
        total += monto_total
        vendedor += monto_vendedor
        vistos = True
    if not vistos:
        return None, None, None
    return vendedor, total - vendedor, total


def _ordena_reparto(
    descuentos: list[dict],
) -> tuple[Decimal | None, Decimal | None, Decimal | None]:
    vendedor = Decimal(0)
    plataforma = Decimal(0)
    total = Decimal(0)
    legible = False
    for descuento in descuentos:
        v, p, t = descuento["reparto"]
        if v is None or p is None or t is None:
            continue
        vendedor += v
        plataforma += p
        total += t
        legible = True
    if not legible:
        return None, None, None
    return vendedor, plataforma, total


def _distancia_redondo(ratio: Decimal) -> Decimal:
    """Distancia en puntos porcentuales al multiplo de 0.05 % mas cercano."""
    pct = ratio * 100
    multiplo = (pct / PASO_REDONDO).quantize(Decimal(1), rounding=ROUND_HALF_UP)
    return abs(pct - multiplo * PASO_REDONDO)


def _analiza_base(ledger: list[dict], plataforma: Decimal) -> dict:
    """Compara comision y retenciones sobre TRES bases, sin asumir que `sale`
    sea el precio pagado.

    `sale` es el monto bruto del ledger. Con `seller = 0` el comprador paga
    `sale - plataforma` y la plataforma aporta el resto. La base cuya tasa sale
    redonda (multiplo de 0.05 %) es la que se uso para cobrar.
    """
    venta = next((f for f in ledger if f["kind"] == "sale"), None)
    if venta is None:
        return {"legible": False, "motivo": "sin fila sale"}
    sale = _decimal(venta["amount"])
    if sale is None or sale <= 0:
        return {"legible": False, "motivo": "sale sin monto positivo legible"}
    moneda = venta["amount_currency"]

    candidatas = [
        ("sale - plataforma", sale - plataforma),
        ("sale", sale),
        ("sale + plataforma", sale + plataforma),
    ]
    bases = [(nombre, monto) for nombre, monto in candidatas if monto > 0]
    if not bases:
        return {"legible": False, "motivo": "ninguna base positiva"}

    distancias = {nombre: Decimal(0) for nombre, _ in bases}
    filas: list[dict] = []
    tiene_comision = False
    for fila in ledger:
        if fila["kind"] not in ("fee", "withholding"):
            continue
        fee_type = fila.get("fee_type")
        monto = _decimal(fila["amount"])
        if monto is None or monto == 0:
            continue
        importe = abs(monto)
        es_retencion = fila["kind"] == "withholding"
        if not es_retencion and fee_type == "shipping_fee":
            # El envio no es proporcional al precio: no sirve para probar la base.
            filas.append(
                {
                    "tipo": fee_type,
                    "importe": importe,
                    "retencion": False,
                    "ratios": None,
                }
            )
            continue
        if not es_retencion and fee_type == "referral_fee":
            tiene_comision = True
        ratios: dict[str, tuple[Decimal, Decimal]] = {}
        for nombre, monto_base in bases:
            divisor = IVA if es_retencion else Decimal(1)
            ratio = importe / (monto_base / divisor)
            distancia = _distancia_redondo(ratio)
            ratios[nombre] = (ratio, distancia)
            distancias[nombre] += distancia
        filas.append(
            {
                "tipo": fee_type,
                "importe": importe,
                "retencion": es_retencion,
                "ratios": ratios,
            }
        )

    if not filas:
        return {
            "legible": False,
            "motivo": "sin filas fee/withholding para comparar",
            "sale": sale,
            "moneda": moneda,
            "filas": [],
        }

    base = min(distancias, key=lambda nombre: distancias[nombre])
    if tiene_comision:
        comision = next(f for f in filas if f["tipo"] == "referral_fee")
        legible = comision["ratios"][base][1] <= Decimal("0.01")
    else:
        legible = distancias[base] <= Decimal("0.01")
    return {
        "legible": legible,
        "motivo": None,
        "sale": sale,
        "moneda": moneda,
        "filas": filas,
        "bases": [nombre for nombre, _ in bases],
        "base": base,
        "distancias": distancias,
    }


def _procesa(
    api: ApiDescuentos,
    ordenes: list[str],
    emit,
) -> dict:
    total = len(ordenes)
    con_descuento: dict[str, list[dict]] = {}
    sin_200: list[str] = []
    sin_404: list[str] = []
    fallidos: list[tuple[str, str]] = []
    formas: dict[str, int] = {}
    errores_formas: dict[str, int] = {}

    for indice, oid in enumerate(ordenes, start=1):
        respuesta = api.consulta(oid)
        if respuesta.status == 404:
            sin_404.append(oid)
            clave = "404: " + str(_llaves(respuesta.cuerpo))
            errores_formas[clave] = errores_formas.get(clave, 0) + 1
        elif respuesta.status == 200:
            cuerpo = respuesta.cuerpo
            tipo_cuerpo = type(cuerpo).__name__
            llaves_superiores = _llaves(cuerpo) if isinstance(cuerpo, dict) else []
            descuentos, llaves_detalle = _descuentos_de(cuerpo)
            clave = f"{tipo_cuerpo} llaves_superiores={llaves_superiores} detalle={llaves_detalle}"
            formas[clave] = formas.get(clave, 0) + 1
            if not descuentos:
                sin_200.append(oid)
            else:
                con_descuento[oid] = [
                    {
                        "tipo": d.get("type"),
                        "campaign_id": (d.get("supplier") or {}).get("campaign_id")
                        if isinstance(d.get("supplier"), dict)
                        else None,
                        "meli_campaign": (d.get("supplier") or {}).get("meli_campaign")
                        if isinstance(d.get("supplier"), dict)
                        else None,
                        "reparto": _comparte(d),
                    }
                    for d in descuentos
                ]
        else:
            fallidos.append((oid, respuesta.error or f"HTTP {respuesta.status}"))

        if indice % 20 == 0 or indice == total:
            emit(
                f"[progreso] {indice}/{total} consultados"
                f" (con_descuento={len(con_descuento)}, sin_200={len(sin_200)},"
                f" sin_404={len(sin_404)}, fallidos={len(fallidos)})"
            )

    return {
        "total": total,
        "con_descuento": con_descuento,
        "sin_200": sin_200,
        "sin_404": sin_404,
        "fallidos": fallidos,
        "formas": formas,
        "errores_formas": errores_formas,
    }


def _imprime_orden(oid: str, descuentos: list[dict], emit) -> None:
    emit(f"pedido {oid}")
    for numero, descuento in enumerate(descuentos, start=1):
        v, p, t = descuento["reparto"]
        emit(
            f"  descuento {numero}: tipo={descuento['tipo']}"
            f" campaign_id={descuento['campaign_id']}"
            f" meli_campaign={descuento['meli_campaign']}"
            f" vendedor={_monto(v)} plataforma={_monto(p)} total={_monto(t)}"
        )


def _imprime_base(
    oid: str, descuentos: list[dict], ledger: list[dict], emit, estricto: bool
) -> bool:
    vendedor, plataforma, total = _ordena_reparto(descuentos)
    if plataforma is None or total is None:
        emit(f"pedido {oid}: reparto ilegible (sin montos en la respuesta)")
        return False
    clase = (
        "COMPARTIDO (vendedor>0 y plataforma>0)" if estricto else "100 % PLATAFORMA (vendedor=0)"
    )
    emit(f"pedido {oid} [{clase}]:")
    emit(
        f"  descuento: vendedor={_monto(vendedor)} plataforma={_monto(plataforma)}"
        f" total={_monto(total)}"
    )

    analisis = _analiza_base(ledger, plataforma)
    if not analisis.get("sale"):
        emit(f"  ledger: {analisis.get('motivo', 'ilegible')}")
        return False
    sale = analisis["sale"]
    moneda = analisis["moneda"]
    emit(f"  sale (monto del ledger, NO precio pagado): {_monto(sale)} {moneda}")
    for fila in analisis["filas"]:
        if fila["ratios"] is None:
            emit(f"  {fila['tipo']}: {_monto(fila['importe'])} (no proporcional al precio)")
            continue
        etiqueta = " (neto IVA 16 %)" if fila["retencion"] else ""
        ratios = " | ".join(
            f"{nombre}={fila['ratios'][nombre][0] * 100:.4f}%" for nombre in analisis["bases"]
        )
        emit(f"  {fila['tipo']}: {_monto(fila['importe'])} -> {ratios}{etiqueta}")

    if analisis.get("base"):
        distancias = ", ".join(
            f"{nombre}={analisis['distancias'][nombre]:.4f} pp" for nombre in analisis["bases"]
        )
        emit(f"  lectura: la tasa redonda cae en {analisis['base']} (distancias: {distancias})")
        if vendedor == 0 and plataforma > 0:
            emit(
                "  nota: con vendedor=0 el comprador paga sale - plataforma;"
                " la base 'sale' incluye el aporte de la plataforma."
            )
    return bool(analisis.get("legible"))


def _clasifica(
    con_descuento: dict[str, list[dict]],
) -> tuple[dict, dict, list[str]]:
    compartidos: dict[str, list[dict]] = {}
    con_plataforma: dict[str, list[dict]] = {}
    cofundidos: list[str] = []
    for oid, descuentos in con_descuento.items():
        vendedor, plataforma, _total = _ordena_reparto(descuentos)
        v = vendedor or Decimal(0)
        p = plataforma or Decimal(0)
        if p > 0:
            con_plataforma[oid] = descuentos
        if p > 0 and v > 0:
            compartidos[oid] = descuentos
        if v > 0:
            cofundidos.append(oid)
    return compartidos, con_plataforma, cofundidos


def _imprime_resumen(
    resultado: dict,
    compartidos: dict,
    con_plataforma: dict,
    cofundidos: list[str],
    emit,
) -> None:
    emit("")
    emit("== RESUMEN ==")
    emit(f"pedidos_consultados: {resultado['total']}")
    emit(f"http_200_con_descuento: {len(resultado['con_descuento'])}")
    emit(f"http_200_sin_descuento: {len(resultado['sin_200'])}")
    emit(f"http_404_sin_descuento: {len(resultado['sin_404'])}")
    emit(f"fallidos: {len(resultado['fallidos'])}")
    emit("401/403: 0 (la sonda no se detuvo por acceso rechazado)")
    emit(f"pedidos_con_descuento_compartido_vendedor_y_plataforma_mayor_0: {len(compartidos)}")
    emit(f"pedidos_con_aporte_plataforma_mayor_0: {len(con_plataforma)}")
    emit(f"pedidos_con_aporte_vendedor_mayor_0: {len(cofundidos)}")
    emit("forma de la respuesta 200:")
    for clave, cuenta in sorted(resultado["formas"].items()):
        emit(f"  {cuenta}x {clave}")
    if resultado["errores_formas"]:
        emit("forma de la respuesta 404:")
        for clave, cuenta in sorted(resultado["errores_formas"].items()):
            emit(f"  {cuenta}x {clave}")
    for oid, error in resultado["fallidos"]:
        emit(f"  fallido {oid}: {error}")


def main(
    argv=None,
    *,
    api: ApiDescuentos | None = None,
    conn=None,
    dormir=time.sleep,
    emit=None,
) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.parse_args(argv)
    emit = emit or _emit

    propia_api = api is None
    propia_conn = conn is None
    try:
        if conn is None:
            conn = psycopg.connect(_dsn_lectura(), connect_timeout=15)
            conn.read_only = True
        if api is None:
            api = ApiDescuentos(MeliCredentials.from_secrets_dir().access_token, dormir=dormir)

        ordenes = _ordenes(conn)
        emit("== PROMOCIONES 02 S8: descuentos en pedidos de Mercado Libre (solo lectura) ==")
        emit(
            f"[base] ledger_event: {len(ordenes)} pedidos de venta MeLi"
            f" en los ultimos {DIAS_VENTANA} dias"
        )
        emit(f"[api] GET {MELI_BASE}{RUTA} a 1 llamada por segundo")
        if not ordenes:
            emit(
                "== RESULTADO: (C) SIN PEDIDOS CON DESCUENTO (no hay ventas MeLi en la ventana) =="
            )
            return 0

        resultado = _procesa(api, ordenes, emit)
        con_descuento = resultado["con_descuento"]
        compartidos, con_plataforma, cofundidos = _clasifica(con_descuento)
        _imprime_resumen(resultado, compartidos, con_plataforma, cofundidos, emit)

        emit("")
        emit("== PEDIDOS CON DESCUENTO (order_id) ==")
        if not con_descuento:
            emit("(ninguno)")
        for oid in con_descuento:
            emit(oid)

        if con_descuento:
            emit("")
            emit("== DETALLE POR PEDIDO CON DESCUENTO ==")
            for oid, descuentos in con_descuento.items():
                _imprime_orden(oid, descuentos, emit)

        legibles = 0
        if con_plataforma:
            emit("")
            emit("== BASE FISCAL: DESCUENTOS CON APORTE DE PLATAFORMA (informativo) ==")
            emit(
                "  Solo un pedido con vendedor>0 y plataforma>0 cuenta como co-fondeado."
                " Los pedidos 100 % plataforma se muestran para medir la forma, no como"
                " compartidos."
            )
            ledger = _filas_ledger(conn, list(con_plataforma))
            for oid, descuentos in con_plataforma.items():
                estricto = oid in compartidos
                if _imprime_base(oid, descuentos, ledger.get(oid, []), emit, estricto) and estricto:
                    legibles += 1

        emit("")
        emit("== CONCLUSION ==")
        if legibles >= 1:
            emit(
                "(A) CONTRATO SELLADO: hay al menos 1 pedido CO-FONDEADO"
                " (vendedor>0 y plataforma>0) con reparto y base fiscal legibles."
            )
        elif con_descuento:
            emit(
                "(B) DESCUENTOS SIN COMPARTIDOS: hay descuentos, pero ninguno"
                " co-fondeado (vendedor>0 y plataforma>0); la forma de la API queda"
                " sellada y el supuesto conservador se queda."
            )
            if not compartidos:
                emit(
                    "  nota: los descuentos observados son 100 % plataforma (vendedor=0);"
                    " cashback/cupon de MeLi no pasan por el vendedor, asi que no miden"
                    " la base de un reembolso."
                )
        else:
            emit(
                "(C) SIN PEDIDOS CON DESCUENTO: no hay descuentos en la ventana; la"
                " evidencia queda archivada y el supuesto conservador se queda."
            )
        emit("")
        emit("== FIN ==")
        return 0
    except AccesoRechazado as exc:
        emit(f"[abortado] {scrub(str(exc))}: se detiene sin concluir nada")
        emit("== RESULTADO: ABORTADO (exit 2) ==")
        return 2
    except Abortar as exc:
        emit(f"[abortado] {scrub(str(exc))}")
        emit("== RESULTADO: ABORTADO (exit 2) ==")
        return 2
    except (psycopg.Error, OSError) as exc:
        emit(f"[abortado] base de datos: {scrub(str(exc))}")
        emit("== RESULTADO: ABORTADO (exit 2) ==")
        return 2
    finally:
        if propia_api and api is not None:
            api.close()
        if propia_conn and conn is not None:
            conn.close()


if __name__ == "__main__":
    sys.exit(main())
