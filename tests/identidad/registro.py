"""Plugin de pytest de la prueba de conducta identica.

Anota por prueba su desenlace y, con IDENTIDAD_GRABA=1, cada peticion a
`httpx.MockTransport` y cada INSERT/UPDATE/DELETE que sale de `app/`, en orden.
Escribe un JSON en IDENTIDAD_SALIDA.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import json
import os
import re
import socket
import sys
from pathlib import Path

import httpx
import psycopg
import pytest

import app

APP = os.path.dirname(os.path.abspath(app.__file__))
assert APP.startswith(os.getcwd()), f"se importo app de otro arbol: {APP}"
ESCRITURA = re.compile(r"\b(INSERT\s+INTO|(?<!FOR )(?<!DO )UPDATE|DELETE\s+FROM)\s+([a-z_]+)", re.I)
RUIDO = (
    (re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"), "<uuid>"),
    (re.compile(r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d\.\d+(\+00:00|Z)?"), "<t>"),
    (re.compile(r"0x[0-9a-fA-F]{6,}"), "<dir>"),
    (re.compile(rf"\b{os.getpid()}\b"), "<pid>"),
    # El sufijo aleatorio de los duenos de reposicion: `archiva_inertes:<pid>:1a2b3c4d`.
    (re.compile(r"(?<=<pid>:)[0-9a-f]{8}\b"), "<azar>"),
    (re.compile(re.escape(socket.gethostname()), re.I), "<host>"),
)

# Literales, o una tira de espacios y comentarios.
SQL_TROZOS = re.compile(r"('(?:[^']|'')*')|(?:\s|--[^\n]*|/\*.*?\*/)+", re.S)

pruebas: dict[str, dict] = {}
actual: list[str] | None = None


def _plano(valor):
    valor = getattr(valor, "obj", valor)  # Json / Jsonb
    if isinstance(valor, dict):
        return {str(k): _plano(v) for k, v in sorted(valor.items(), key=lambda i: str(i[0]))}
    if isinstance(valor, list | tuple):
        return [_plano(v) for v in valor]
    if isinstance(valor, set | frozenset):
        return sorted((_plano(v) for v in valor), key=repr)
    reciente = isinstance(valor, dt.datetime) and valor.tzinfo is not None
    if reciente and abs((dt.datetime.now(dt.UTC) - valor).total_seconds()) < 3600:
        return "<t>"
    if valor is None or isinstance(valor, bool | int | float | str):
        return valor
    return str(valor)


def _anota(evento) -> None:
    if actual is None:
        return
    texto = json.dumps(evento, ensure_ascii=False, sort_keys=True)
    for patron, marca in RUIDO:
        texto = patron.sub(marca, texto)
    actual.append(texto)


def _desde_app() -> bool:
    marco = sys._getframe(2)
    while marco is not None:
        if marco.f_code.co_filename.startswith(APP):
            return True
        marco = marco.f_back
    return False


def _huella(sql: str) -> str:
    """Hash del texto sin espacios ni comentarios: delata un literal o un WHERE distinto."""
    texto = SQL_TROZOS.sub(lambda m: m.group(1) or " ", sql).strip()
    for patron, marca in RUIDO:
        texto = patron.sub(marca, texto)
    return hashlib.sha256(texto.encode()).hexdigest()[:12]


def _anota_sql(cursor, consulta, params) -> None:
    if hasattr(consulta, "as_string"):
        consulta = consulta.as_string(cursor)
    elif isinstance(consulta, bytes):
        consulta = consulta.decode()
    hallado = ESCRITURA.search(consulta)
    if actual is not None and hallado and _desde_app():
        verbo = hallado.group(1).split()[0].upper()
        _anota(["sql", verbo, hallado.group(2).lower(), _huella(consulta), _plano(params)])


def _envuelve() -> None:
    execute, executemany = psycopg.Cursor.execute, psycopg.Cursor.executemany
    pide, pide_async = httpx.MockTransport.handle_request, httpx.MockTransport.handle_async_request

    def _execute(self, query, params=None, **kw):
        _anota_sql(self, query, params)
        return execute(self, query, params, **kw)

    def _executemany(self, query, params_seq, **kw):
        params_seq = list(params_seq)
        for params in params_seq:
            _anota_sql(self, query, params)
        return executemany(self, query, params_seq, **kw)

    def _http(request) -> None:
        cuerpo = request.read().decode("utf-8", "replace")
        with contextlib.suppress(ValueError):
            cuerpo = json.loads(cuerpo)
        url = request.url
        _anota(["http", request.method, url.host + url.raw_path.decode(), cuerpo])

    def _request(self, request):
        _http(request)
        return pide(self, request)

    async def _async_request(self, request):
        _http(request)
        return await pide_async(self, request)

    psycopg.Cursor.execute, psycopg.Cursor.executemany = _execute, _executemany
    httpx.MockTransport.handle_request = _request
    httpx.MockTransport.handle_async_request = _async_request


if os.environ.get("IDENTIDAD_GRABA") == "1":
    _envuelve()


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_protocol(item):
    global actual
    actual = pruebas.setdefault(item.nodeid, {"estado": "ok", "eventos": []})["eventos"]
    yield
    actual = None


def pytest_runtest_logreport(report):
    prueba = pruebas.setdefault(report.nodeid, {"estado": "ok", "eventos": []})
    if report.failed:
        prueba["estado"] = "falla"
    elif report.skipped and prueba["estado"] == "ok":
        prueba["estado"] = "saltada"


def pytest_collectreport(report):
    if report.failed:
        pruebas[report.nodeid or "coleccion"] = {"estado": "falla", "eventos": []}


def pytest_sessionfinish(session):
    Path(os.environ["IDENTIDAD_SALIDA"]).write_text(json.dumps(pruebas), encoding="utf-8")
