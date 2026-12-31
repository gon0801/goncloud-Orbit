"""Parte de la prueba de conducta identica que corre en un contenedor temporal.

`identidad.py` antepone PAQUETE (paso, relojes y los dos arboles `app/`) y manda
el guion por stdin. Solo lee la base, con la sesion en solo lectura, y no puede
hacer ninguna peticion HTTP.
"""

from __future__ import annotations

import base64
import dataclasses
import datetime as dt
import decimal
import enum
import gzip
import io
import json
import os
import signal
import subprocess
import sys
import tarfile
from collections import Counter

MERCADOS = ("amazon_mx", "amazon_us")


def canon(valor):
    if dataclasses.is_dataclass(valor) and not isinstance(valor, type):
        return {f.name: canon(getattr(valor, f.name)) for f in dataclasses.fields(valor)}
    if isinstance(valor, dict):
        return {str(k): canon(v) for k, v in sorted(valor.items(), key=lambda i: str(i[0]))}
    if isinstance(valor, list | tuple):
        return [canon(v) for v in valor]
    if isinstance(valor, set | frozenset):
        return sorted((canon(v) for v in valor), key=repr)
    if isinstance(valor, enum.Enum):
        return valor.value
    if isinstance(valor, decimal.Decimal | dt.date):
        return str(valor)
    if valor is None or isinstance(valor, bool | int | float | str):
        return valor
    if hasattr(valor, "__dict__"):
        return canon(vars(valor))
    ranuras = getattr(type(valor), "__slots__", ())
    if ranuras:
        return {r: canon(getattr(valor, r, None)) for r in ranuras}
    return repr(valor)


def _conexion():
    import httpx

    from app import db

    def sin_red(*_a, **_k):
        raise AssertionError("la comparacion no tiene cliente de Amazon")

    httpx.Client.send = httpx.AsyncClient.send = sin_red
    conn = db.connect(os.environ["ORBIT_DSN_READ"])
    conn.execute("SET SESSION default_transaction_read_only = on")
    conn.commit()
    return conn


def replay(_relojes):
    from app.optimizer.replay import reproduce

    salida = {}
    with _conexion() as conn:
        total = conn.execute("SELECT count(*) FROM decision").fetchone()[0]
        filas = conn.execute(
            "SELECT id, kind::text, new_value, value_currency::text, inputs"
            " FROM decision ORDER BY id"
        ).fetchall()
    for ident, kind, nuevo, moneda, inputs in filas:
        try:
            k, v, m = reproduce(inputs)
            igual = (k, v, m) == (kind, nuevo, moneda)
            salida[ident] = [k, None if v is None else str(v), m, igual]
        except Exception as exc:  # noqa: BLE001 - el error tambien se compara
            salida[ident] = [type(exc).__name__, str(exc)[:200], None, False]
    conteos = {
        "en_base": total,
        "ejercitadas": len(salida),
        "iguales_a_lo_guardado": sum(1 for r in salida.values() if r[3]),
        "por_kind": dict(Counter(fila[1] for fila in filas)),
    }
    return {"conteos": {"replay": conteos}, "datos": salida}


def produccion(relojes):
    from app import cycle
    from app.optimizer import windows

    guarda = windows.guarda_plataforma
    datos, conteos = {}, {}
    for nombre, texto, con_guarda in relojes:
        windows.guarda_plataforma = guarda if con_guarda else lambda *_a, **_k: None
        ahora = dt.datetime.fromisoformat(texto)
        for mercado in MERCADOS:
            with _conexion() as conn:
                _config, settings = cycle.cycle_persistencia._config_reciente(conn)
                modo = cycle.g.resuelve_modo(cycle.g.modo_desde_settings(settings), "live").modo
                siguiente = conn.execute("SELECT max(id) + 1 FROM optimizer_cycle").fetchone()[0]
                conn.commit()
                contadores, pendientes = cycle._Contadores(), []
                salto, meta, previos = cycle._fase_lecturas(
                    conn,
                    platform=mercado,
                    settings=settings,
                    modo=modo,
                    decided_at=ahora,
                    contadores=contadores,
                    pendientes=pendientes,
                    tick=lambda: None,
                    cycle_id=siguiente,
                    proteccion_version=cycle.subproteccion.version_desde_settings(settings),
                )
                conn.rollback()
            planos = canon(pendientes)
            clave = f"{nombre}/{mercado}"
            datos[clave] = {
                "guarda": canon(salto),
                "pendientes": planos,
                "contadores": canon(contadores),
                "meta": canon(meta),
                "saltos_previos": canon(previos),
            }
            conteos[clave] = {
                "entidades": contadores.entidades,
                "grupos": contadores.ad_groups,
                "terminos": contadores.terminos,
                "decisiones": dict(Counter(p.get("kind") for p in planos)),
                "temporada": sum(
                    1
                    for p in planos
                    if "temporada" in str((p.get("inputs") or {}).get("motivo"))
                    or (p.get("inputs") or {}).get("motor") == "temporada"
                ),
                "motivos_de_salto": len(
                    set(contadores.skips_entidad) | set(contadores.skips_termino)
                ),
                "guarda": canon(salto) and canon(salto).get("guarda"),
            }
    return {"conteos": conteos, "datos": datos}


def main() -> None:
    paquete = PAQUETE  # noqa: F821 - lo antepone identidad.py
    signal.alarm(840)
    for lado, b64 in paquete["arboles"].items():
        with tarfile.open(fileobj=io.BytesIO(base64.b64decode(b64))) as tar:
            tar.extractall(f"/tmp/{lado}", filter="data")
    guion = "/tmp/remoto.py"
    with open(guion, "w", encoding="utf-8") as destino:
        destino.write(paquete["fuente"])

    def corre(lado):
        hijo = subprocess.run(
            [sys.executable, guion, paquete["paso"], json.dumps(paquete["relojes"])],
            env={**os.environ, "PYTHONPATH": f"/tmp/{lado}", "ORBIT_SECRETS_DIR": "/tmp/nada"},
            cwd=f"/tmp/{lado}",
            capture_output=True,
            text=True,
        )
        if hijo.returncode:
            sys.exit(f"{lado} fallo:\n{hijo.stderr[-3000:]}")
        return json.loads(hijo.stdout.splitlines()[-1])

    # base, nuevo y otra vez base: si las dos bases difieren, los datos cambiaron.
    resultado = {"base": corre("base"), "head": corre("head")}
    if paquete["paso"] == "produccion":
        resultado["base2"] = corre("base")
    comprimido = gzip.compress(json.dumps(resultado).encode())
    print("PAQUETE_SALIDA " + base64.b64encode(comprimido).decode())


if __name__ == "__main__":
    if len(sys.argv) > 1:
        import app

        assert app.__file__.startswith(os.getcwd()), f"se importo app de otro arbol: {app.__file__}"
        funcion = {"replay": replay, "produccion": produccion}[sys.argv[1]]
        print(json.dumps(funcion(json.loads(sys.argv[2]))))
    else:
        main()
