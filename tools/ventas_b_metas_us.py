"""Metas de ganancia de Amazon US para el cambio de cuenta del Bloque B (B.4).

Herramienta temporal (se borra en el Bloque D). Nunca escribe en la base: usa
`ORBIT_DSN_READ` en solo lectura. Los archivos van en `--dir`, FUERA del repo.

- `--foto`: guarda las metas vigentes de amazon_us (id, modo, porcentaje,
  insumos de su ultima cuenta disponible y P* viejo) en
  `foto_metas_us.json`, y el CSV `cerrar_us.csv` para cerrarlas con
  `tools/precio_goal.py --csv ... --cerrar`.
- `--calcula`: parte del porcentaje de la foto, lee la muestra nueva de envio
  (en USD y con cobro) y escribe `sembrar_<modo>.csv` para
  `tools/precio_goal.py --csv ... --mode <modo>`. Aborta sin escribir CSV si
  alguna meta de la foto sigue vigente, si falta un insumo de una sola, si la
  meta nueva sale de la banda o si |P* nuevo - P* viejo| > 0.05 USD.

La meta nueva es la que pide el mismo P*: se calcula con `precio_estrella` y
`margen_a_precio` del codigo. La consola solo imprime conteos, la diferencia
maxima de P* y el rango de metas en %.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import os
import sys
from collections import Counter
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation
from pathlib import Path

from app.db import OrbitDbError, connect
from app.estimacion_universo import envio_a_logistica, logistica_del_universo, universo_de
from app.precio.goals_write import (
    PrecioGoalInvalido,
    banda_desde_settings,
    config_vigente_settings,
    fraccion_desde_porcentaje,
)
from app.precio.objetivo import ErrorObjetivo, margen_a_precio, precio_estrella
from app.precio.tipos import divisor_de_iva

RAIZ = Path(__file__).resolve().parents[1]
PLATAFORMA = "amazon_us"
CANAL = "fbm"
FOTO = "foto_metas_us.json"
CERRAR = "cerrar_us.csv"
_CUATRO = Decimal("0.0001")
_LIMITE_P = Decimal("0.05")
_INSUMOS = ("costo", "ref", "fijo", "isr_tasa", "iva_divisor", "envio")


class Abortar(RuntimeError):
    """Fallo fail-closed de la herramienta: mensaje al dueno, exit 2."""


def _dir_fuera_del_repo(texto: str) -> Path:
    ruta = Path(texto).expanduser().resolve()
    try:
        ruta.relative_to(RAIZ)
    except ValueError:
        return ruta
    raise Abortar("--dir debe estar FUERA del repo")


def _conectar():
    dsn = os.environ.get("ORBIT_DSN_READ")
    if not dsn:
        raise Abortar("ORBIT_DSN_READ no esta en el entorno (conexion de solo lectura)")
    conn = connect(dsn, autocommit=True)
    conn.execute("SET default_transaction_read_only = on")
    return conn


def _decimal(valor, campo: str) -> Decimal:
    try:
        numero = Decimal(str(valor))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise Abortar(f"{campo} no numerico") from exc
    if not numero.is_finite():
        raise Abortar(f"{campo} no finito")
    return numero


def _importe(partes: dict, nombre: str, defecto: Decimal | None = None) -> Decimal:
    parte = partes.get(nombre)
    if not isinstance(parte, dict) or parte.get("importe_normalizado") is None:
        if defecto is not None:
            return defecto
        raise Abortar(f"falta insumo {nombre} en la cuenta")
    return _decimal(parte["importe_normalizado"], f"insumo {nombre}")


def _insumos_de_cuenta(conn, listing_id: int) -> tuple[int, dict]:
    fila = conn.execute(
        "SELECT product_id FROM listing WHERE id = %s AND platform = %s",
        (listing_id, PLATAFORMA),
    ).fetchone()
    if fila is None:
        raise Abortar(f"listing {listing_id} inexistente en {PLATAFORMA}")
    product_id = int(fila[0])
    cuenta = conn.execute(
        "SELECT componentes, fee_variable, fee_fijo, fee_observation_id"
        " FROM estimacion_escenario"
        " WHERE listing_id = %s AND platform = %s AND estado = 'disponible'"
        " ORDER BY observed_at DESC, id DESC LIMIT 1",
        (listing_id, PLATAFORMA),
    ).fetchone()
    if cuenta is None:
        raise Abortar(f"sin cuenta disponible para listing {listing_id}")
    componentes, fee_variable, fee_fijo, fee_obs_id = cuenta
    if fee_variable is None or fee_fijo is None or fee_obs_id is None:
        raise Abortar(f"cuenta sin comision partida o fee para listing {listing_id}")
    fee = conn.execute(
        "SELECT quoted_price_amount, estado FROM estimacion_fee_observation WHERE id = %s",
        (fee_obs_id,),
    ).fetchone()
    if fee is None or fee[1] != "success" or fee[0] is None:
        raise Abortar(f"fee no utilizable para listing {listing_id}")
    precio_cotizado = _decimal(fee[0], "quoted_price_amount")
    if precio_cotizado <= 0:
        raise Abortar(f"precio cotizado no positivo para listing {listing_id}")
    partes = {
        item["nombre"]: item
        for item in (componentes or [])
        if isinstance(item, dict) and "nombre" in item
    }
    precio_bruto = _importe(partes, "precio_bruto")
    ingreso = _importe(partes, "ingreso_normalizado")
    costo = _importe(partes, "costo_normalizado")
    envio = _importe(partes, "logistica")
    isr = _importe(partes, "isr")
    ret_iva = Decimal(0)
    if isinstance(partes.get("retencion_iva"), dict) and (
        partes["retencion_iva"].get("pertenece_a_total") is True
    ):
        ret_iva = _importe(partes, "retencion_iva")
    envio_cobrado = _importe(partes, "envio_cobrado", Decimal(0))
    if ingreso <= 0:
        raise Abortar(f"ingreso no positivo para listing {listing_id}")
    try:
        divisor = divisor_de_iva(precio_bruto, ingreso, envio_cobrado)
    except ValueError as exc:
        raise Abortar(f"cuenta invalida para listing {listing_id}: {exc}") from exc
    insumos = {
        "costo": costo,
        "ref": _decimal(fee_variable, "fee_variable") / precio_cotizado,
        "fijo": _decimal(fee_fijo, "fee_fijo"),
        "isr_tasa": (isr + ret_iva) / ingreso,
        "iva_divisor": divisor,
        "incluye_iva": divisor != 1,
        "envio": envio,
    }
    return product_id, insumos


def _p_star(insumos: dict, goal: Decimal, *, envio: Decimal, cobrado: Decimal) -> Decimal:
    try:
        return precio_estrella(
            insumos["costo"],
            insumos["fijo"],
            envio,
            insumos["isr_tasa"],
            goal,
            insumos["iva_divisor"],
            bool(insumos["incluye_iva"]),
            insumos["ref"],
            cobrado=cobrado,
        )
    except ErrorObjetivo as exc:
        raise Abortar(f"P* imposible ({exc.motivo})") from exc


def _escribir_csv(ruta: Path, filas: list[tuple]) -> None:
    with ruta.open("w", newline="", encoding="utf-8") as archivo:
        escritor = csv.writer(archivo, lineterminator="\n")
        for fila in filas:
            escritor.writerow(fila)


def _csv_texto(filas: list[tuple]) -> str:
    salida = io.StringIO()
    escritor = csv.writer(salida, lineterminator="\n")
    for fila in filas:
        escritor.writerow(fila)
    return salida.getvalue()


def _foto_existente(dir_path: Path, nombre: str) -> str:
    return f"ya hay una foto en {dir_path} ({nombre}); no se toco: use otro --dir"


def _escribir_exclusivo(ruta: Path, texto: str) -> None:
    """Crea el archivo solo si no existe: una foto anterior nunca se pisa."""
    try:
        with ruta.open("x", encoding="utf-8", newline="") as archivo:
            archivo.write(texto)
    except FileExistsError as exc:
        raise Abortar(_foto_existente(ruta.parent, ruta.name)) from exc


def _foto(conn, dir_path: Path) -> None:
    for nombre in (FOTO, CERRAR):
        if (dir_path / nombre).exists():
            raise Abortar(_foto_existente(dir_path, nombre))
    filas = conn.execute(
        "SELECT listing_id, goal_id, margen_goal_pct, mode::text"
        " FROM v_precio_goal_vigente WHERE platform = %s ORDER BY listing_id, goal_id",
        (PLATAFORMA,),
    ).fetchall()
    if not filas:
        raise Abortar(f"sin metas vigentes en {PLATAFORMA}")
    metas = []
    vistos: set[int] = set()
    for listing_id, goal_id, margen, mode in filas:
        listing_id = int(listing_id)
        if listing_id in vistos:
            raise Abortar(f"dos metas vigentes para listing {listing_id}")
        vistos.add(listing_id)
        if mode not in ("shadow", "live"):
            raise Abortar(f"modo invalido para listing {listing_id}: {mode!r}")
        goal = _decimal(margen, "margen_goal_pct")
        goal_pct = f"{goal * 100:.2f}"
        if fraccion_desde_porcentaje(goal_pct) != goal.quantize(_CUATRO):
            raise Abortar(f"meta {goal_id} no cabe en porcentaje con 2 decimales")
        product_id, insumos = _insumos_de_cuenta(conn, listing_id)
        p_star = _p_star(insumos, goal, envio=insumos["envio"], cobrado=Decimal(0))
        metas.append(
            {
                "listing_id": listing_id,
                "platform": PLATAFORMA,
                "product_id": product_id,
                "goal_id": int(goal_id),
                "mode": mode,
                "goal_pct": goal_pct,
                "insumos": {
                    campo: (insumos[campo] if campo == "incluye_iva" else str(insumos[campo]))
                    for campo in (*_INSUMOS, "incluye_iva")
                },
                "p_star": str(p_star),
            }
        )
    dir_path.mkdir(parents=True, exist_ok=True)
    ruta_foto = dir_path / FOTO
    _escribir_exclusivo(
        ruta_foto,
        json.dumps({"version": 1, "metas": metas}, ensure_ascii=False, indent=2) + "\n",
    )
    try:
        _escribir_exclusivo(
            dir_path / CERRAR,
            _csv_texto(
                [("listing_id", "platform")] + [(m["listing_id"], PLATAFORMA) for m in metas]
            ),
        )
    except Abortar:
        ruta_foto.unlink(missing_ok=True)
        raise
    modos = Counter(m["mode"] for m in metas)
    pcts = [Decimal(m["goal_pct"]) for m in metas]
    print(
        f"foto: metas={len(metas)} modos="
        + ",".join(f"{modo}:{modos[modo]}" for modo in sorted(modos))
        + f" rango={min(pcts):.2f}%-{max(pcts):.2f}% dir={dir_path}"
    )


def _cuenta_con_cobro(conn, listing_id: int) -> bool:
    """La ultima cuenta disponible ya trae `envio_cobrado` (cuenta nueva)."""
    fila = conn.execute(
        'SELECT componentes @> \'[{"nombre": "envio_cobrado"}]\'::jsonb'
        " FROM estimacion_escenario"
        " WHERE listing_id = %s AND platform = %s AND estado = 'disponible'"
        " ORDER BY observed_at DESC, id DESC LIMIT 1",
        (listing_id, PLATAFORMA),
    ).fetchone()
    return bool(fila and fila[0])


def _leer_foto(ruta: Path) -> list[dict]:
    if not ruta.is_file():
        raise Abortar(f"no existe {ruta}")
    try:
        datos = json.loads(ruta.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise Abortar(f"foto ilegible: {exc}") from exc
    metas = datos.get("metas") if isinstance(datos, dict) else None
    if not isinstance(metas, list) or not metas:
        raise Abortar("foto sin metas")
    return metas


def _insumos_de_meta(meta: dict, lid: int) -> tuple[Decimal, dict]:
    try:
        goal_viejo = fraccion_desde_porcentaje(str(meta["goal_pct"]))
        datos = meta["insumos"]
        if not isinstance(datos, dict):
            raise KeyError("insumos")
        insumos = {campo: _decimal(datos[campo], campo) for campo in _INSUMOS}
        incluye = datos["incluye_iva"]
        if not isinstance(incluye, bool):
            raise Abortar(f"incluye_iva invalido para listing {lid}")
        insumos["incluye_iva"] = incluye
    except (KeyError, PrecioGoalInvalido, TypeError, ValueError) as exc:
        raise Abortar(f"falta o es invalido un insumo de la meta {lid}") from exc
    return goal_viejo, insumos


def _meta_calculada(conn, meta: dict, universo, minimo, maximo) -> tuple[str, Decimal, bool]:
    """`(goal_pct nuevo, |P* nuevo - P* viejo|, tiene cuenta nueva)` de una meta."""
    lid = int(meta["listing_id"])
    goal_viejo, insumos = _insumos_de_meta(meta, lid)
    fila = conn.execute(
        "SELECT product_id FROM listing WHERE id = %s AND platform = %s",
        (lid, PLATAFORMA),
    ).fetchone()
    if fila is None:
        raise Abortar(f"listing {lid} inexistente en {PLATAFORMA}")
    envio = logistica_del_universo(conn, universo, product_id=int(fila[0]), politica_settings={})
    if isinstance(envio, str):
        raise Abortar(f"muestra nueva no utilizable para listing {lid}: {envio}")
    res = envio_a_logistica(envio)
    if res.logistica is None or res.envio_cobrado is None:
        raise Abortar(f"muestra nueva incompleta para listing {lid}")
    p_viejo = _p_star(insumos, goal_viejo, envio=insumos["envio"], cobrado=Decimal(0))
    try:
        nuevo_exacto = margen_a_precio(
            p_viejo,
            insumos["costo"],
            insumos["ref"],
            insumos["fijo"],
            res.logistica,
            insumos["isr_tasa"],
            insumos["iva_divisor"],
            bool(insumos["incluye_iva"]),
            cobrado=res.envio_cobrado,
        )
    except (ArithmeticError, ValueError) as exc:
        raise Abortar(f"metas nuevas imposibles para listing {lid}: {exc}") from exc
    goal_nuevo = nuevo_exacto.quantize(_CUATRO, rounding=ROUND_HALF_EVEN)
    if not minimo <= goal_nuevo <= maximo:
        raise Abortar(f"meta nueva fuera de banda para listing {lid}: {minimo}-{maximo}")
    p_nuevo = _p_star(insumos, goal_nuevo, envio=res.logistica, cobrado=res.envio_cobrado)
    dif = abs(p_nuevo - p_viejo)
    if dif > _LIMITE_P:
        raise Abortar(f"P* se mueve {dif:.4f} USD (> 0.05) para listing {lid}")
    goal_pct = f"{goal_nuevo * 100:.2f}"
    if fraccion_desde_porcentaje(goal_pct) != goal_nuevo:
        raise Abortar(f"meta nueva de listing {lid} no cabe en 2 decimales")
    return goal_pct, dif, _cuenta_con_cobro(conn, lid)


def _calcula(conn, dir_path: Path) -> None:
    metas = _leer_foto(dir_path / FOTO)
    listings: list[int] = []
    for meta in metas:
        if not isinstance(meta, dict):
            raise Abortar("meta de la foto con forma invalida")
        try:
            lid = int(meta["listing_id"])
            if meta["platform"] != PLATAFORMA:
                raise Abortar(f"platform invalida en la foto para listing {lid}")
            if meta["mode"] not in ("shadow", "live"):
                raise Abortar(f"mode invalido en la foto para listing {lid}")
        except (KeyError, TypeError, ValueError) as exc:
            raise Abortar("meta de la foto incompleta") from exc
        listings.append(lid)
    if len(set(listings)) != len(listings):
        raise Abortar("listing repetido en la foto")
    vigentes = conn.execute(
        "SELECT listing_id FROM v_precio_goal_vigente WHERE platform = %s AND listing_id = ANY(%s)",
        (PLATAFORMA, listings),
    ).fetchall()
    if vigentes:
        raise Abortar(f"metas de la foto aun vigentes: {len(vigentes)} listing(s)")
    try:
        minimo, maximo = banda_desde_settings(config_vigente_settings(conn))
    except ValueError as exc:
        raise Abortar(f"banda de metas invalida: {exc}") from exc
    universo = universo_de(PLATAFORMA, CANAL)
    if universo is None or not universo.cobra_envio:
        raise Abortar(f"universo {PLATAFORMA}/{CANAL} no cobra envio")
    por_modo: dict[str, list[tuple[int, str, str]]] = {}
    difs: list[Decimal] = []
    pcts: list[Decimal] = []
    con_cuenta_nueva = 0
    for meta in metas:
        goal_pct, dif, cuenta_nueva = _meta_calculada(conn, meta, universo, minimo, maximo)
        con_cuenta_nueva += int(cuenta_nueva)
        difs.append(dif)
        pcts.append(Decimal(goal_pct))
        por_modo.setdefault(meta["mode"], []).append(
            (int(meta["listing_id"]), PLATAFORMA, goal_pct)
        )
    dir_path.mkdir(parents=True, exist_ok=True)
    for modo in sorted(por_modo):
        filas = sorted(por_modo[modo])
        _escribir_csv(
            dir_path / f"sembrar_{modo}.csv",
            [("listing_id", "platform", "goal_pct")] + filas,
        )
    modos = Counter(meta["mode"] for meta in metas)
    print(
        f"calcula: metas={len(metas)} modos="
        + ",".join(f"{modo}:{modos[modo]}" for modo in sorted(modos))
        + f" P*_max_diff={max(difs):.4f} USD rango={min(pcts):.2f}%-{max(pcts):.2f}%"
        + f" cuenta_nueva={con_cuenta_nueva} cuenta_vieja={len(metas) - con_cuenta_nueva}"
        + " csv="
        + ",".join(f"sembrar_{modo}.csv" for modo in sorted(por_modo))
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    modo = ap.add_mutually_exclusive_group(required=True)
    modo.add_argument("--foto", action="store_true")
    modo.add_argument("--calcula", action="store_true")
    ap.add_argument("--dir", required=True)
    args = ap.parse_args(argv)
    try:
        dir_path = _dir_fuera_del_repo(args.dir)
        conn = _conectar()
        try:
            if args.foto:
                _foto(conn, dir_path)
            else:
                _calcula(conn, dir_path)
        finally:
            conn.close()
    except (Abortar, OrbitDbError) as exc:
        print(f"ventas_b_metas_us: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
