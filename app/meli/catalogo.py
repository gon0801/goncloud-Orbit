"""Ingesta diaria del catalogo de MeLi (REPRICING 02, M.1)."""

from __future__ import annotations

import argparse
import os
import sys
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import Protocol

import psycopg
from psycopg.types.json import Json

from app.db import connect
from app.ingest_run import abrir_run, formato_skip_reason, sellar_fallo_seguro, sellar_run
from app.meli.client import (
    ClienteMeli,
    EsperaExcesivaError,
    MeliCredentials,
    PaseVencidoError,
    ReputacionError,
)
from app.meli.sku_map import AliasEnConflicto, mapa_sku_producto
from app.redaction import scrub

SOURCE = "meli_catalogo"
MONEDAS = ("MXN", "USD")
MAX_FALLOS_SEGUIDOS = 5
# Publicaciones sin leer que se detallan en `ingest_run.skip_reason`.
MAX_SIN_LEER = 20
# Plazo de reloj de una corrida: peticiones, timeouts y esperas.
PLAZO_CORRIDA_S = 600

SKIP_ITEM = "meli: item fallo (se reintenta manana)"
SKIP_SCAN = "meli: scan truncado"
SKIP_VISITAS = "meli: visitas sin dato"
SKIP_NO_ENCONTRADA = "meli: publicacion no encontrada"

_ERRORES_ITEM = (ReputacionError, ValueError, TypeError, KeyError)
# Cortan la corrida entera: seguir leyendo no tiene sentido.
_ERRORES_CORRIDA = (PaseVencidoError, EsperaExcesivaError)

_SQL_EXISTENTES = (
    "SELECT external_id, id, product_id, seller_sku FROM listing WHERE platform = 'meli'"
)
_SQL_VIVOS = "SELECT id, external_id FROM listing WHERE platform = 'meli'"
_SQL_INSERT_LISTING = """
INSERT INTO listing (product_id, platform, external_id, seller_sku)
VALUES (%s, 'meli', %s, %s)
ON CONFLICT (platform, external_id) DO UPDATE SET
    product_id = EXCLUDED.product_id,
    seller_sku = EXCLUDED.seller_sku
RETURNING id
"""
_SQL_CAMBIA_LISTING = "UPDATE listing SET product_id = %s, seller_sku = %s WHERE id = %s"
_SQL_MIEMBRO = """
INSERT INTO listing_miembro
    (listing_id, platform, variante_ext, seller_sku, product_id, activo, visto_at)
VALUES (%s, 'meli', %s, %s, %s, true, %s)
ON CONFLICT (listing_id, variante_ext) DO UPDATE SET
    seller_sku = EXCLUDED.seller_sku,
    product_id = EXCLUDED.product_id,
    activo = true,
    visto_at = EXCLUDED.visto_at
"""
_SQL_BAJA_MIEMBROS = (
    "UPDATE listing_miembro SET activo = false"
    " WHERE listing_id = %s AND activo = true AND NOT (variante_ext = ANY(%s))"
)
_SQL_BAJA_TODOS = (
    "UPDATE listing_miembro SET activo = false WHERE listing_id = %s AND activo = true"
)
_SQL_OBSERVA = """
INSERT INTO meli_publicacion_observation
    (item_id, metric_date, observed_at, estado, precio, moneda, stock,
     precio_original, precio_original_estado,
     tipo_publicacion, categoria_id, logistica, visitas, variantes, ingest_run_id)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
"""


class ClienteCatalogo(Protocol):
    def get(self, path: str, params: dict | None = None) -> tuple[dict, datetime]: ...
    def items_seller(self, seller_id: int) -> tuple[list[str], bool]: ...
    def close(self) -> None: ...


@dataclass
class PlanMiembro:
    variante_ext: str
    sku: str


@dataclass
class PlanItem:
    item_id: str
    estado: str
    precio: Decimal | None
    moneda: str | None
    precio_original: Decimal | None
    precio_original_estado: str
    stock: int | None
    tipo: str | None
    categoria: str | None
    logistica: str | None
    visitas: int | None
    variantes: list
    miembros: list
    sin_sku: int
    visitas_ok: bool


@dataclass
class ResultadoCatalogo:
    observadas: int = 0
    listings_nuevos: int = 0
    listings_actualizados: int = 0
    miembros_escritos: int = 0
    con_todos: int = 0
    con_alguno: int = 0
    sin_ninguno: int = 0
    reconciliados: int = 0
    ok: bool = True
    run_id: int | None = None
    skips: Counter = field(default_factory=Counter)


@dataclass
class _DeltaPlan:
    """Escrituras de UN item dentro de su savepoint (ARREGLOS 03 D-M, TN14).

    El delta es local: se fusiona al resultado y a los mapas compartidos
    solo tras salir del savepoint sin error, para que un rollback del item
    no deje observadas, skips de exito ni existentes adelantados. La TX
    exterior sella contador y filas juntos.
    """

    observadas: int = 0
    listings_nuevos: int = 0
    listings_actualizados: int = 0
    miembros_escritos: int = 0
    con_todos: int = 0
    con_alguno: int = 0
    sin_ninguno: int = 0
    skips: Counter = field(default_factory=Counter)
    existentes: dict = field(default_factory=dict)


def _sku_de_atributos(atributos: object) -> str | None:
    if not isinstance(atributos, list):
        return None
    for atributo in atributos:
        if not isinstance(atributo, dict):
            continue
        if atributo.get("id") != "SELLER_SKU":
            continue
        valor = atributo.get("value_name")
        if isinstance(valor, str) and valor.strip():
            return valor.strip()
    return None


def _texto_o_none(valor: object) -> str | None:
    return valor if isinstance(valor, str) else None


def _entero_o_none(valor: object) -> int | None:
    if isinstance(valor, bool):
        return None
    return valor if isinstance(valor, int) else None


def _precio_moneda(datos: dict) -> tuple[Decimal | None, str | None]:
    moneda = datos.get("currency_id")
    if moneda not in MONEDAS:
        return None, None
    try:
        precio = Decimal(str(datos.get("price")))
    except InvalidOperation:
        return None, None
    if not precio.is_finite() or precio <= 0:
        return None, None
    return precio, moneda


def _precio_original(datos: dict, moneda: str | None) -> tuple[Decimal | None, str]:
    """`original_price` del item y su estado (PROMOCIONES 01, 0108).

    `ninguno`: el item no trae original_price (hoy todos los activos).
    `con_original`: monto valido y positivo con la moneda del item; el monto
    sin moneda no entra (regla 4) y por eso cae en `ilegible`.
    `ilegible`: vino algo que no se puede leer como monto.
    """
    bruto = datos.get("original_price")
    if bruto is None:
        return None, "ninguno"
    if isinstance(bruto, bool):
        return None, "ilegible"
    try:
        monto = Decimal(str(bruto))
    except (InvalidOperation, ValueError, TypeError):
        return None, "ilegible"
    if not monto.is_finite() or monto <= 0 or moneda is None:
        return None, "ilegible"
    return monto, "con_original"


def _visitas(cliente: ClienteCatalogo, item_id: str) -> int | None:
    try:
        respuesta, _ = cliente.get(
            f"/items/{item_id}/visits/time_window", {"last": 1, "unit": "day"}
        )
    except _ERRORES_CORRIDA:
        raise
    except _ERRORES_ITEM:
        return None
    total = respuesta.get("total_visits")
    if isinstance(total, bool) or not isinstance(total, int):
        return None
    return total


def _fetch_item(cliente: ClienteCatalogo, item_id: str) -> PlanItem:
    """Trae y parsea una publicacion. Puro-red, sin DB."""
    datos, _ = cliente.get(f"/items/{item_id}", {"include_attributes": "all"})
    estado = datos["status"]
    variaciones = datos.get("variations") or []
    miembros: list = []
    variantes: list = []
    sin_sku = 0
    for variacion in variaciones:
        ext = str(variacion["id"])
        sku = _sku_de_atributos(variacion.get("attributes"))
        stock = _entero_o_none(variacion.get("available_quantity"))
        variantes.append({"variante_ext": ext, "seller_sku": sku, "stock": stock})
        if sku is None:
            sin_sku += 1
        else:
            miembros.append(PlanMiembro(ext, sku))
    if not variaciones:
        sku_raiz = _sku_de_atributos(datos.get("attributes"))
        stock_raiz = _entero_o_none(datos.get("available_quantity"))
        variantes.append({"variante_ext": "", "seller_sku": sku_raiz, "stock": stock_raiz})
        if sku_raiz is None:
            sin_sku += 1
        else:
            miembros.append(PlanMiembro("", sku_raiz))
    if variaciones:
        stocks = [_entero_o_none(v.get("available_quantity")) for v in variaciones]
        stock = sum(stocks) if all(s is not None for s in stocks) else None
    else:
        stock = _entero_o_none(datos.get("available_quantity"))
    precio, moneda = _precio_moneda(datos)
    precio_original, precio_original_estado = _precio_original(datos, moneda)
    envio = datos.get("shipping")
    logistica = _texto_o_none(envio.get("mode")) if isinstance(envio, dict) else None
    visitas = _visitas(cliente, item_id) if estado == "active" else None
    return PlanItem(
        item_id=item_id,
        estado=estado,
        precio=precio,
        moneda=moneda,
        precio_original=precio_original,
        precio_original_estado=precio_original_estado,
        stock=stock,
        tipo=_texto_o_none(datos.get("listing_type_id")),
        categoria=_texto_o_none(datos.get("category_id")),
        logistica=logistica,
        visitas=visitas,
        variantes=variantes,
        miembros=miembros,
        sin_sku=sin_sku,
        visitas_ok=estado != "active" or visitas is not None,
    )


def _observa(
    conn: psycopg.Connection,
    plan: PlanItem,
    *,
    hoy: date,
    ahora: datetime,
    run_id: int,
) -> None:
    conn.execute(
        _SQL_OBSERVA,
        (
            plan.item_id,
            hoy,
            ahora,
            plan.estado,
            plan.precio,
            plan.moneda,
            plan.stock,
            plan.precio_original,
            plan.precio_original_estado,
            plan.tipo,
            plan.categoria,
            plan.logistica,
            plan.visitas,
            Json(plan.variantes),
            run_id,
        ),
    )


def _cuenta_mapeo(delta: _DeltaPlan, mapeados: int, total: int) -> None:
    if mapeados == 0:
        delta.sin_ninguno += 1
    elif mapeados == total:
        delta.con_todos += 1
    else:
        delta.con_alguno += 1


def _aplica_plan(
    conn: psycopg.Connection,
    plan: PlanItem,
    *,
    mapa: dict,
    existentes: dict,
    hoy: date,
    ahora: datetime,
    run_id: int,
) -> _DeltaPlan:
    """Aplica un item y devuelve su delta local (sin mutar nada global).

    ARREGLOS 03 D-M (TN14): quien llama abre el savepoint; el delta se
    fusiona al resultado y a `existentes` solo si el savepoint sale sin
    error. Un fallo SQL tras `_observa` revierte la fila del item y no
    deja contadores ni mapas adelantados.
    """
    delta = _DeltaPlan()
    _observa(conn, plan, hoy=hoy, ahora=ahora, run_id=run_id)
    delta.observadas = 1
    if not plan.visitas_ok:
        delta.skips[SKIP_VISITAS] += 1
    mapeados = [m for m in plan.miembros if m.sku in mapa]
    _cuenta_mapeo(delta, len(mapeados), len(plan.miembros) + plan.sin_sku)
    previo = existentes.get(plan.item_id)
    if plan.estado != "active":
        if previo is not None:
            conn.execute(_SQL_BAJA_TODOS, (previo[0],))
        return delta
    vistos = [m.variante_ext for m in plan.miembros]
    if not mapeados:
        if previo is not None:
            for miembro in plan.miembros:
                conn.execute(
                    _SQL_MIEMBRO, (previo[0], miembro.variante_ext, miembro.sku, None, ahora)
                )
            if vistos:
                conn.execute(_SQL_BAJA_MIEMBROS, (previo[0], vistos))
            else:
                conn.execute(_SQL_BAJA_TODOS, (previo[0],))
        return delta
    ancla_sku = min(m.sku for m in mapeados)
    nuevo = (mapa[ancla_sku], ancla_sku)
    if previo is None:
        params = (nuevo[0], plan.item_id, nuevo[1])
        listing_id = conn.execute(_SQL_INSERT_LISTING, params).fetchone()[0]
        delta.listings_nuevos += 1
        delta.existentes[plan.item_id] = (listing_id, nuevo[0], nuevo[1])
    elif previo[1:] != nuevo:
        listing_id = previo[0]
        conn.execute(_SQL_CAMBIA_LISTING, (*nuevo, listing_id))
        delta.listings_actualizados += 1
        delta.existentes[plan.item_id] = (listing_id, *nuevo)
    else:
        listing_id = previo[0]
    for miembro in plan.miembros:
        conn.execute(
            _SQL_MIEMBRO,
            (listing_id, miembro.variante_ext, miembro.sku, mapa.get(miembro.sku), ahora),
        )
    conn.execute(_SQL_BAJA_MIEMBROS, (listing_id, vistos))
    delta.miembros_escritos += len(vistos)
    return delta


def _reconcilia_ausentes(
    conn: psycopg.Connection,
    vistos: set,
    *,
    resultado: ResultadoCatalogo,
) -> None:
    for listing_id, externo in conn.execute(_SQL_VIVOS).fetchall():
        if externo in vistos:
            continue
        conn.execute(_SQL_BAJA_TODOS, (listing_id,))
        resultado.reconciliados += 1


def _motivo_de_red(cliente: ClienteCatalogo, exc: Exception) -> str:
    """Lista cerrada: el texto de la excepcion puede traer URL o cuerpo."""
    estado = getattr(cliente, "ultimo_estado", None)
    if estado == 200:
        return "HTTP 200 respuesta mal formada"
    if estado is not None:
        return f"HTTP {estado}"
    return getattr(cliente, "ultimo_error", None) or f"sin respuesta ({type(exc).__name__})"


def _sin_leer(item_id: str, etapa: str, motivo: str) -> str:
    return f"{item_id[:32]} {etapa} {motivo}"


def _con_sin_leer(motivo: str | None, sin_leer: list[str]) -> str | None:
    if not sin_leer:
        return motivo
    detalle = sin_leer[:MAX_SIN_LEER]
    if len(sin_leer) > MAX_SIN_LEER:
        detalle.append(f"y {len(sin_leer) - MAX_SIN_LEER} mas")
    return f"{motivo}; sin leer: {' | '.join(detalle)}"


def _lee_publicaciones(
    cliente: ClienteCatalogo, skips: Counter, max_fallos_seguidos: int, sin_leer: list[str]
) -> tuple[list[str], bool, list[PlanItem]]:
    """Las lecturas de red, sin base: devuelve (ids, scan truncado, planes)."""
    datos_me, _ = cliente.get("/users/me")
    seller = datos_me.get("id")
    if isinstance(seller, bool) or not isinstance(seller, int):
        raise ReputacionError("meli: /users/me sin id entero")
    ids, truncado = cliente.items_seller(seller)
    ids = list(dict.fromkeys(str(i) for i in ids))
    if truncado:
        skips[SKIP_SCAN] += 1
    planes: list[PlanItem] = []
    fallos = 0
    for item_id in ids:
        try:
            planes.append(_fetch_item(cliente, item_id))
        except _ERRORES_CORRIDA:
            raise
        except _ERRORES_ITEM as exc:
            # 404 es una publicacion cerrada o borrada: salto normal.
            if isinstance(exc, ReputacionError) and getattr(cliente, "ultimo_estado", None) == 404:
                skips[SKIP_NO_ENCONTRADA] += 1
                continue
            skips[SKIP_ITEM] += 1
            sin_leer.append(_sin_leer(item_id, "red", _motivo_de_red(cliente, exc)))
            fallos += 1
            if fallos >= max_fallos_seguidos:
                raise ReputacionError(
                    f"meli: {fallos} fallos seguidos, se aborta la corrida"
                ) from None
            continue
        fallos = 0
    return ids, truncado, planes


def sincronizar(
    conn: psycopg.Connection,
    cliente: ClienteCatalogo,
    *,
    hoy: date,
    ahora: datetime,
    max_fallos_seguidos: int = MAX_FALLOS_SEGUIDOS,
) -> ResultadoCatalogo:
    """Baja el scan, trae cada publicacion y escribe identidad + observacion.

    La corrida se abre antes de la red, asi que toda falla deja su fila
    `ok = false`. Un 401, un 403 en `/users/me` o el scan y el plazo vencido la
    detienen sin escribir nada: nada queda marcado como perdido. La red corre sin
    tocar la base y la escritura va despues en una transaccion corta con
    savepoint por publicacion. Falla tras `max_fallos_seguidos` seguidos.

    Una publicacion sin leer (salvo 404) o un scan truncado dejan lo leido y
    sellan `ok = false` («parcial: N sin leer»).

    ARREGLOS 03 D-M: los contadores del resultado solo suman escrituras
    confirmadas (el delta de cada item se fusiona al salir de su savepoint
    sin error) y el sello de la corrida se escribe en la misma TX que las
    filas: un rollback exterior no publica exito. Solo un scan con
    cobertura certificada (`truncado` False, decidido por el cliente)
    reconcilia ausentes; un scan parcial conserva los ausentes. Cero IDs
    solo es exito con catalogo vacio certificado: un scan fallido no se
    confunde con un catalogo vacio.
    """
    resultado = ResultadoCatalogo()
    sin_leer: list[str] = []
    with conn.transaction():
        resultado.run_id = abrir_run(conn, SOURCE)
    try:
        ids, truncado, planes = _lee_publicaciones(
            cliente, resultado.skips, max_fallos_seguidos, sin_leer
        )
        try:
            with conn.transaction():
                mapa = mapa_sku_producto(conn)
        except AliasEnConflicto as exc:
            raise ReputacionError(f"meli: {exc}") from None
        with conn.transaction():
            existentes = {
                ext: (lid, pid, sku)
                for ext, lid, pid, sku in conn.execute(_SQL_EXISTENTES).fetchall()
            }
            for plan in planes:
                try:
                    with conn.transaction():
                        delta = _aplica_plan(
                            conn,
                            plan,
                            mapa=mapa,
                            existentes=existentes,
                            hoy=hoy,
                            ahora=ahora,
                            run_id=resultado.run_id,
                        )
                except psycopg.Error as exc:
                    # El savepoint revirtio las escrituras del item (incluida su
                    # observacion): solo queda el skip de fallo, sin contadores
                    # ni mapas adelantados (ARREGLOS 03 D-M, TN14).
                    resultado.skips[SKIP_ITEM] += 1
                    sin_leer.append(_sin_leer(plan.item_id, "base", type(exc).__name__))
                else:
                    # Fusion solo tras salir del savepoint sin error: el item que
                    # sigue parte del mapa confirmado.
                    resultado.observadas += delta.observadas
                    resultado.listings_nuevos += delta.listings_nuevos
                    resultado.listings_actualizados += delta.listings_actualizados
                    resultado.miembros_escritos += delta.miembros_escritos
                    resultado.con_todos += delta.con_todos
                    resultado.con_alguno += delta.con_alguno
                    resultado.sin_ninguno += delta.sin_ninguno
                    resultado.skips.update(delta.skips)
                    existentes.update(delta.existentes)
            if not truncado:
                _reconcilia_ausentes(conn, set(ids), resultado=resultado)
            parcial = truncado or bool(sin_leer)
            # ARREGLOS 03 D-M (R2 de la revision): cero IDs solo es exito con el
            # catalogo vacio CERTIFICADO (scan completo).
            resultado.ok = not parcial and (
                not ids or resultado.observadas + resultado.skips[SKIP_NO_ENCONTRADA] > 0
            )
            motivo = formato_skip_reason(resultado.skips)
            if parcial:
                motivo = f"parcial: {len(sin_leer)} sin leer; {motivo}"
            sellar_run(
                conn,
                resultado.run_id,
                ok=resultado.ok,
                rows_written=resultado.observadas,
                rows_skipped=sum(resultado.skips.values()),
                skip_reason=_con_sin_leer(motivo, sin_leer),
            )
    except BaseException as exc:
        sellar_fallo_seguro(
            conn,
            resultado.run_id,
            exc,
            rows_written=0,
            rows_skipped=1,
            motivo=_con_sin_leer(f"1x error: {type(exc).__name__}: {scrub(str(exc))}", sin_leer),
        )
        raise
    return resultado


def _sella_sin_cliente(conn: psycopg.Connection, exc: Exception) -> None:
    """Sin llave no hay lectura, pero la corrida fallida queda registrada."""
    with conn.transaction():
        run_id = abrir_run(conn, SOURCE)
    sellar_fallo_seguro(conn, run_id, exc, motivo=f"fallo antes de empezar: {type(exc).__name__}")


def main(argv: list[str] | None = None, *, cliente: ClienteCatalogo | None = None) -> int:
    parser = argparse.ArgumentParser(prog="catalogo", description=__doc__)
    args, extras = parser.parse_known_args(argv)
    if extras:
        parser.print_usage(sys.stderr)
        return 2
    dsn = os.environ.get("ORBIT_DSN_INGEST")
    if not dsn:
        print(
            "ORBIT_DSN_INGEST no esta definido: no se puede ingerir catalogo (fail-closed)",
            file=sys.stderr,
        )
        return 2
    propio = False
    try:
        with connect(dsn) as conn:
            if cliente is None:
                try:
                    creds = MeliCredentials.from_secrets_dir()
                    cliente = ClienteMeli(creds, plazo_s=PLAZO_CORRIDA_S)
                except ReputacionError as exc:
                    _sella_sin_cliente(conn, exc)
                    print(f"no se pudo crear el cliente MeLi: {scrub(str(exc))}", file=sys.stderr)
                    return 1
                propio = True
            ahora = datetime.now(UTC)
            try:
                resultado = sincronizar(conn, cliente, hoy=ahora.date(), ahora=ahora)
            except ReputacionError as exc:
                print(f"catalogo abortado: {scrub(str(exc))}", file=sys.stderr)
                return 1
            print(
                f"catalogo meli: observadas={resultado.observadas}"
                f" nuevos={resultado.listings_nuevos}"
                f" actualizados={resultado.listings_actualizados}"
                f" miembros={resultado.miembros_escritos}"
                f" todos={resultado.con_todos} alguno={resultado.con_alguno}"
                f" ninguno={resultado.sin_ninguno} reconciliados={resultado.reconciliados}"
                f" run={resultado.run_id} skips={dict(resultado.skips)}"
            )
            if not resultado.ok:
                print("catalogo meli: corrida parcial o sin observaciones", file=sys.stderr)
                return 1
            return 0
    except Exception as exc:
        print(f"catalogo meli fallo: {scrub(str(exc))}", file=sys.stderr)
        return 1
    finally:
        if propio:
            cliente.close()


if __name__ == "__main__":
    raise SystemExit(main())
