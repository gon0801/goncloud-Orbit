"""Cliente HTTP de Mercado Libre solo lectura (solo GET, pase del bridge).

Hogar canonico del cliente MeLi (movido desde `app/reputacion_clientes.py` en
Fase 3.1 para eliminar fugas de `app/meli/*` hacia el dominio de reputacion).
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import httpx

from app.http_base import Plazo, parse_retry_after_finito, validar_ruta_relativa
from app.meli.lectura import (
    Agotada,
    Fin,
    PoliticaLectura,
    Presupuesto,
    Reintentable,
    SinPresupuesto,
    SobreTope,
    paginar,
    reintentar,
    total_valido,
)
from app.redaction import install_scrub_filter, register_secret, scrub
from app.secrets import directorio_secretos

logger = logging.getLogger(__name__)
install_scrub_filter(logger)

MELI_BASE = "https://api.mercadolibre.com"
MELI_TOKENS_FILENAME = "meli_tokens.json"

# `get_lista` solo sirve a un endpoint que responde un ARREGLO: las promociones
# de una publicacion. La ruta se fija aqui para que ningun llamador pueda sacar
# una lista de otra parte (una lista en un endpoint de objeto es un contrato
# roto que debe doler, no adivinarse).
RUTA_LISTA_PROMOCIONES = re.compile(r"^/seller-promotions/items/MLM\d+$")


class ReputacionError(Exception):
    """Error del cliente MeLi/reputacion. El mensaje NUNCA lleva secretos."""

    def __init__(self, message: str) -> None:
        super().__init__(scrub(message))


MeliClientError = ReputacionError


class PaseVencidoError(ReputacionError):
    """401: el pase del bridge vencio; seguir leyendo no tiene sentido."""


class EsperaExcesivaError(ReputacionError):
    """MeLi pide esperar mas de lo que esta corrida puede: no se insiste."""


class PlazoVencidoError(EsperaExcesivaError):
    """Se acabo el plazo de reloj de la corrida: nada mas sale a la red."""


class PlazoCorrida(Plazo):
    """El plazo de un cliente: una vez vencido, sigue vencido."""

    def __init__(
        self,
        total_s: float,
        reloj: Callable[[], float] | None,
        al_vencer: Callable[[], None],
    ) -> None:
        super().__init__(total_s, reloj)
        self.vencido = False
        self._al_vencer = al_vencer

    def exigir(self, espera: float = 0.0) -> float:
        """Segundos que quedan; levanta si no alcanzan para `espera`."""
        resta = self.resta()
        if self.vencido or resta <= espera:
            self.vencido = True
            self._al_vencer()
            raise PlazoVencidoError(f"plazo de la corrida vencido ({self.total_s:g} s)")
        return resta


def _load_json(path: Path) -> dict:
    if not path.is_file():
        raise ReputacionError(f"no existe el archivo de credenciales: {path.name}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        raise ReputacionError(f"JSON invalido en {path.name}") from None
    if not isinstance(data, dict):
        raise ReputacionError(f"formato invalido en {path.name}: se esperaba objeto JSON")
    return data


def _require(data: dict, key: str, filename: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value:
        raise ReputacionError(f"falta la clave '{key}' (string no vacio) en {filename}")
    return value


@dataclass(repr=False)
class MeliCredentials:
    """Pase del bridge: SOLO el `access_token` que el cron del bridge deja en
    `meli_tokens.json`. Orbit nunca refresca tokens de MeLi."""

    access_token: str

    def __repr__(self) -> str:
        return "MeliCredentials(***)"

    __str__ = __repr__

    @classmethod
    def from_secrets_dir(cls, secrets_dir: str | Path | None = None) -> MeliCredentials:
        base = Path(secrets_dir) if secrets_dir else directorio_secretos()
        data = _load_json(base / MELI_TOKENS_FILENAME)
        access = _require(data, "access_token", MELI_TOKENS_FILENAME)
        register_secret(access)
        return cls(access)


def _id_item_valido(valor: object) -> str | None:
    """Normaliza un ID de item; bool, estructura o vacio no son identidad."""
    if isinstance(valor, bool):
        return None
    if isinstance(valor, int):
        return str(valor)
    if isinstance(valor, str):
        texto = valor.strip()
        return texto or None
    return None


class ClienteMeli:
    """GET a api.mercadolibre.com. Cualquier otro metodo levanta sin red.

    Ante 401 levanta `ReputacionError` ("pase del bridge vencido"):
    el token lo renueva el cron del bridge, Orbit nunca refresca.

    Un cliente es una corrida: si MeLi pide una espera sobre `max_retry_after`
    o las esperas pasarian de `presupuesto_espera`, levanta
    `EsperaExcesivaError` y queda cerrado a la red. Con `max_intentos=1` no
    duerme y nada de eso aplica.

    `plazo_s` es el plazo de reloj de la corrida (cuenta peticiones y esperas,
    desde que se construye): al vencer levanta `PlazoVencidoError`.
    """

    def __init__(
        self,
        creds: MeliCredentials,
        transport: httpx.BaseTransport | None = None,
        max_intentos: int = 3,
        backoff_base: float = 0.5,
        timeout: float = 30.0,
        max_retry_after: float = 60.0,
        presupuesto_espera: float = 300.0,
        *,
        plazo_s: float,
        reloj: Callable[[], float] | None = None,
    ) -> None:
        register_secret(creds.access_token)
        logging.getLogger("httpx").setLevel(logging.WARNING)
        logging.getLogger("httpcore").setLevel(logging.WARNING)
        self._creds = creds
        self._politica = PoliticaLectura(max_intentos, backoff_base, max_retry_after, "cortar")
        self._presupuesto = Presupuesto(presupuesto_espera)
        self.espera_agotada = False
        self._timeout = timeout
        self.plazo = PlazoCorrida(plazo_s, reloj, lambda: setattr(self, "espera_agotada", True))
        self._client = httpx.Client(base_url=MELI_BASE, transport=transport, timeout=timeout)
        # Ultimo estado HTTP visto y el `Retry-After` que lo acompano (si lo
        # hubo). Los lectores que manejan su propio backoff (MeLi Ads 01)
        # construyen el cliente con `max_intentos=1` y distinguen 401/403 de
        # 429/5xx con estos dos valores, sin abrir un segundo cliente HTTP.
        self.ultimo_estado: int | None = None
        self.ultimo_retry_after: float | None = None
        # Por que la ultima peticion no obtuvo respuesta; None si la hubo.
        self.ultimo_error: str | None = None

    def close(self) -> None:
        self._client.close()

    def _enviar(self, path: str, params: dict | None) -> httpx.Response:
        """El unico camino a la red: devuelve la respuesta 200 o levanta."""
        self.ultimo_estado = None
        self.ultimo_retry_after = None
        self.ultimo_error = None
        self.plazo.exigir()
        if self.espera_agotada:
            raise EsperaExcesivaError(
                f"MeLi GET {path}: sin salir a la red, esta corrida ya agoto su espera"
            )
        validar_ruta_relativa(path, error_cls=ReputacionError, etiqueta="cliente MeLi path")
        headers = {"Authorization": "Bearer " + self._creds.access_token}

        def intentar() -> httpx.Response:
            self.ultimo_estado = None
            self.ultimo_retry_after = None
            self.ultimo_error = None
            resta = self.plazo.exigir()
            try:
                resp = self._client.request(
                    "GET",
                    path,
                    params=params,
                    headers=headers,
                    timeout=min(self._timeout, resta),
                )
            except httpx.HTTPError as exc:
                self.ultimo_error = (
                    "tiempo agotado" if isinstance(exc, httpx.TimeoutException) else "error de red"
                )
                self.plazo.exigir()
                raise Reintentable(None, None, exc) from None
            self.ultimo_estado = resp.status_code
            if resp.status_code == 401:
                raise PaseVencidoError(
                    f"MeLi GET {path}: 401 (pase del bridge vencido;"
                    " Orbit nunca refresca: lo renueva el cron del bridge)"
                )
            if resp.status_code != 429 and resp.status_code < 500:
                if resp.status_code != 200:
                    raise ReputacionError(f"MeLi GET {path} -> {resp.status_code}")
                return resp
            self.ultimo_retry_after = parse_retry_after_finito(
                resp.headers.get("Retry-After"), techo=None, ahora_ts=time.time()
            )
            self.plazo.exigir()
            raise Reintentable(
                resp.status_code,
                self.ultimo_retry_after,
                ReputacionError(f"MeLi GET {path} -> {resp.status_code}"),
            )

        def dormir(espera: float) -> None:
            self.plazo.exigir(espera)
            time.sleep(espera)

        intentos = self._politica.intentos
        try:
            return reintentar(
                intentar, self._politica, dormir=dormir, presupuesto=self._presupuesto
            )
        except SobreTope as exc:
            self.espera_agotada = True
            raise EsperaExcesivaError(
                f"MeLi GET {path}: {exc.fallo.estado} pide esperar"
                f" {exc.fallo.anunciada:.0f} s, sobre el tope de {self._politica.tope_s:g} s"
            ) from None
        except SinPresupuesto:
            self.espera_agotada = True
            raise EsperaExcesivaError(
                f"MeLi GET {path}: la corrida pasaria de {self._presupuesto.total_s:g} s de espera"
            ) from None
        except Agotada as exc:
            if exc.fallo.estado is None:
                causa = exc.fallo.causa
                raise ReputacionError(
                    f"MeLi GET {path}: error de red tras {intentos} intentos"
                    f" ({type(causa).__name__}: {scrub(str(causa))})"
                ) from None
            raise ReputacionError(
                f"MeLi GET {path}: agotados {intentos} intentos (ultimo {exc.fallo.estado})"
            ) from None

    def _request(self, metodo: str, path: str, params: dict | None = None) -> dict:
        if metodo != "GET":
            raise ReputacionError(f"cliente MeLi solo-GET: metodo {metodo} bloqueado")
        resp = self._enviar(path, params)
        try:
            data = resp.json()
        except ValueError:
            raise ReputacionError(f"MeLi GET {path}: respuesta no JSON") from None
        if not isinstance(data, dict):
            raise ReputacionError(f"MeLi GET {path}: respuesta no-objeto")
        return data

    def get(self, path: str, params: dict | None = None) -> tuple[dict, dt.datetime]:
        """GET + instante de la respuesta (fetched_at)."""
        data = self._request("GET", path, params)
        return data, dt.datetime.now(dt.UTC)

    def get_lista(self, path: str, params: dict | None = None) -> tuple[list[dict], dt.datetime]:
        """GET de una ruta que responde un ARREGLO de objetos.

        Contrato (PROMOCIONES 01 P3): solo la ruta de promociones de una
        publicacion (`/seller-promotions/items/MLM<n>`), con la query fuera de
        la ruta (`prohibir_query`), y TODOS los elementos tienen que ser
        objetos: un objeto donde va una lista, o un elemento suelto, es un
        contrato roto y aborta. Deja `ultimo_estado` y `ultimo_retry_after`
        (parseado con `parse_retry_after_finito`) para que el llamador
        distinga 401/403 de 429/5xx y honre la espera anunciada. Los
        reintentos propios tambien la honran, con los topes de la clase.

        PROMOCIONES 02 C: el estado se limpia ANTES de validar la ruta, para
        que un llamador que rechaza la ruta no lea el estado de la peticion
        anterior como si fuera de esta.
        """
        self.ultimo_estado = None
        self.ultimo_retry_after = None
        if not isinstance(path, str) or not RUTA_LISTA_PROMOCIONES.fullmatch(path):
            raise ReputacionError(
                "cliente MeLi get_lista: ruta fuera del contrato (/seller-promotions/items/MLM<n>)"
            )
        validar_ruta_relativa(
            path,
            error_cls=ReputacionError,
            etiqueta="cliente MeLi path",
            prohibir_query=True,
        )
        resp = self._enviar(path, params)
        try:
            data = resp.json()
        except ValueError:
            raise ReputacionError(f"MeLi GET {path}: respuesta no JSON") from None
        if not isinstance(data, list):
            raise ReputacionError(f"MeLi GET {path}: se esperaba una lista")
        if any(not isinstance(elemento, dict) for elemento in data):
            raise ReputacionError(f"MeLi GET {path}: elemento de la lista no-objeto")
        return data, dt.datetime.now(dt.UTC)

    def items_seller(self, seller_id: int, max_paginas: int = 50) -> tuple[list[str], bool]:
        """IDs unicos de items via scan paginado. Devuelve (ids, truncado)."""
        ids: list[str] = []
        vistos: set[str] = set()
        total_certificado: int | None = None
        parcial = Fin("parcial")

        def paso(data: dict) -> dict | Fin:
            nonlocal total_certificado
            resultados = data.get("results")
            if not isinstance(resultados, list):
                return parcial
            pagina: list[str] = []
            for crudo in resultados:
                item_id = _id_item_valido(crudo)
                if item_id is None:
                    return parcial
                pagina.append(item_id)
            paging = data.get("paging")
            if paging is not None and not isinstance(paging, dict):
                return parcial
            total = total_valido(paging.get("total")) if paging is not None else None
            nuevos: list[str] = []
            for item_id in pagina:
                if item_id not in vistos:
                    vistos.add(item_id)
                    nuevos.append(item_id)
            ids.extend(nuevos)
            if total is not None:
                if total_certificado is not None and total != total_certificado:
                    return parcial
                total_certificado = total
            if total_certificado is not None:
                if len(vistos) > total_certificado:
                    return parcial
                if total is not None and len(vistos) == total_certificado:
                    return Fin()
            if not pagina:
                return parcial
            scroll = data.get("scroll_id")
            if not isinstance(scroll, str) or not scroll.strip():
                return parcial
            if not nuevos:
                return parcial
            return {"search_type": "scan", "scroll_id": scroll}

        fin = paginar(
            lambda params: self.get(f"/users/{seller_id}/items/search", params)[0],
            {"search_type": "scan", "limit": 100},
            paso,
            max_paginas=max_paginas,
        )
        return ids, fin.corte is not None


class LecturaFallida(Exception):
    """Lectura que no salio: estado HTTP, error del cliente y si se reintento."""

    def __init__(self, estado: int | None, causa: Exception, definitiva: bool) -> None:
        super().__init__(estado, causa, definitiva)
        self.estado = estado
        self.causa = causa
        self.definitiva = definitiva


def leer_con_reintentos[T](
    cliente: object,
    pedir: Callable[[], tuple[T, dt.datetime]],
    politica: PoliticaLectura,
    *,
    dormir: Callable[[float], None],
) -> T:
    """Reintentos de un lector con politica propia sobre un cliente de un intento.

    El estado y el `Retry-After` se leen de `ultimo_estado` y `ultimo_retry_after`.
    `PaseVencidoError` y `PlazoVencidoError` pasan tal cual; lo demas sale como
    `LecturaFallida`. Las esperas respetan el plazo del cliente.
    """
    plazo = getattr(cliente, "plazo", None)

    def dormir_en_plazo(espera: float) -> None:
        if plazo is not None:
            plazo.exigir(espera)
        dormir(espera)

    def intentar() -> T:
        try:
            datos, _ = pedir()
        except (PaseVencidoError, PlazoVencidoError):
            raise
        except ReputacionError as exc:
            estado = getattr(cliente, "ultimo_estado", None)
            if estado in politica.definitivos:
                raise LecturaFallida(estado, exc, True) from None
            anunciada = getattr(cliente, "ultimo_retry_after", None)
            raise Reintentable(estado, anunciada, exc) from None
        return datos

    try:
        return reintentar(intentar, politica, dormir=dormir_en_plazo)
    except Agotada as exc:
        raise LecturaFallida(exc.fallo.estado, exc.fallo.causa, False) from None
