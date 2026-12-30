"""Redaccion centralizada de secretos.

Un solo modulo para toda la app: DSNs de Postgres, URLs firmadas de
descarga (query string) y cualquier otro valor secreto que se registre en
tiempo de ejecucion (`register_secret`). `scrub()` es la ultima linea de
defensa (defensa en profundidad) sobre texto arbitrario -- logs y mensajes
de excepcion deberian evitar tocar secretos por construccion, pero si algo
se cuela, `scrub()` lo limpia.
"""

from __future__ import annotations

import logging
import re
import threading
import traceback
import unicodedata
from decimal import Decimal
from urllib.parse import urlsplit, urlunsplit

_lock = threading.Lock()
_secrets: list[str] = []

# `.*` codicioso hasta el ultimo `@` captura passwords que contienen `@` literal;
# `\s*` inicial evita dejar sin redactar DSNs con espacio accidental al inicio.
_DSN_URL_PASSWORD_RE = re.compile(
    r"^(?P<prefix>\s*\w[\w+]*://[^:/@]*:)(?P<password>.*)(?P<suffix>@[^@]*)$"
)
_DSN_KV_PASSWORD_RE = re.compile(r"(?i)(password)\s*=\s*('(?:[^'\\]|\\.)*'|\S+)")

REDACTED = "***REDACTED***"


def register_secret(value: str | None) -> None:
    """Registra un valor secreto para que `scrub()` lo limpie de cualquier texto.

    Redacta CUALQUIER valor no vacio, sin piso minimo: una password de DSN,
    un token o una credencial cortos son tan secretos como los largos y
    antes quedaban sin redactar en errores y logs (revision PR #240/#241).
    Trade-off aceptado: registrar un valor de 1-2 caracteres que colisiona
    con texto comun (p. ej. el token "T" de un fixture rompia "nextToken")
    deforma los logs que lo contengan; los fixtures deben usar secretos
    cortos pero distintivos.
    """
    if not value:
        return
    with _lock:
        if value not in _secrets:
            _secrets.append(value)


def scrub(text: str) -> str:
    """Reemplaza cualquier valor secreto registrado dentro de `text`."""
    if not text:
        return text
    with _lock:
        secrets = sorted(_secrets, key=len, reverse=True)
    result = text
    for secret in secrets:
        if secret:
            result = result.replace(secret, REDACTED)
    return result


def saneado(valor: object) -> object:
    """JSON seguro para guardar: sin NUL, sin secretos y sin `float` (Regla 4)."""
    if isinstance(valor, str):
        return scrub(valor).replace("\x00", "")
    if isinstance(valor, Decimal):
        return format(valor, "f")
    if valor is None or isinstance(valor, (bool, int)):
        return valor
    if isinstance(valor, float):
        return str(Decimal(str(valor)))
    if isinstance(valor, dict):
        return {str(clave): saneado(item) for clave, item in valor.items()}
    if isinstance(valor, (list, tuple)):
        return [saneado(item) for item in valor]
    return scrub(str(valor))


def texto_persistible(texto: str | None) -> str | None:
    """Escapa NUL y controles (C0 y C1) antes de persistir un motivo.

    PostgreSQL rechaza NUL en columnas de texto; si el sello de la corrida
    falla con el mismo error, la corrida queda abierta. El escape es central:
    no depende de que cada validacion limpie su propio mensaje. Se usa la
    categoria Unicode Cc para cubrir tambien los controles C1 (U+0085, etc.).
    """
    if texto is None:
        return None
    return "".join(
        f"\\x{ord(caracter):02x}" if unicodedata.category(caracter) == "Cc" else caracter
        for caracter in texto
    )


def redact_dsn(dsn: str | None) -> str | None:
    """Redacta la password de un DSN de Postgres.

    Cubre las dos formas: URL (`postgresql://user:pass@host/db`) y conninfo
    (`... password=... ...`). La password encontrada se registra tambien
    como secreto (defensa en profundidad para `scrub`).
    """
    if not dsn:
        return dsn
    result = dsn

    match = _DSN_URL_PASSWORD_RE.match(result)
    if match and match.group("password"):
        register_secret(match.group("password"))
        result = f"{match.group('prefix')}***{match.group('suffix')}"

    def _kv_replace(m: re.Match[str]) -> str:
        value = m.group(2)
        stripped = value[1:-1] if value.startswith("'") and value.endswith("'") else value
        register_secret(stripped)
        return f"{m.group(1)}=***"

    return _DSN_KV_PASSWORD_RE.sub(_kv_replace, result)


def redact_url(url: str | None) -> str | None:
    """Conserva scheme+host+path de una URL; ELIMINA query, fragment y userinfo.

    Las URLs firmadas (descargas de reportes) llevan el secreto en la
    query string (`X-Amz-Signature=...`); nunca debe aparecer en logs ni
    mensajes de error. El userinfo (`https://user:pass@host/...`) tambien
    se elimina: su password se registra como secreto para `scrub()`.
    """
    if not url:
        return url
    try:
        parsed = urlsplit(url)
    except ValueError:
        # p.ej. "http://[bad": jamas propagar el ValueError ni ecoar la URL.
        return "<url-no-parseable>"
    if not parsed.scheme or not parsed.netloc:
        # URL malformada (p.ej. espacio dentro del scheme): urlsplit mete
        # todo en `path`, incluido un posible userinfo con password. No se
        # rescatan pedazos: cualquiera podria contener el secreto.
        return "<url-malformada>"
    netloc = parsed.netloc
    userinfo, sep, hostport = netloc.rpartition("@")
    if sep:
        _, colon, password = userinfo.partition(":")
        if colon and password:
            register_secret(password)
        netloc = hostport
    return urlunsplit((parsed.scheme, netloc, parsed.path, "", ""))


class SecretScrubFilter(logging.Filter):
    """Filtro de logging que aplica `scrub()` al mensaje y a tracebacks."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:
            # Fail-closed: si getMessage() falla por args mal formados, dejar
            # el record crudo haria que logging imprima el secreto al emitir
            # el error de formato.
            record.msg = "<log-no-formateable>"
            record.args = ()
        else:
            record.msg = scrub(message)
            record.args = ()

        if record.exc_text:
            record.exc_text = scrub(record.exc_text)
        elif record.exc_info:
            try:
                if isinstance(record.exc_info, tuple):
                    texto_exc = "".join(traceback.format_exception(*record.exc_info)).rstrip("\n")
                else:
                    texto_exc = traceback.format_exc().rstrip("\n")
                record.exc_text = scrub(texto_exc)
            except Exception:
                record.exc_text = "<traceback-no-formateable>"
            record.exc_info = None
        if record.stack_info:
            record.stack_info = scrub(str(record.stack_info))
        return True


def install_scrub_filter(logger: logging.Logger) -> None:
    """Instala `SecretScrubFilter` en `logger` si todavia no lo tiene."""
    if not any(isinstance(f, SecretScrubFilter) for f in logger.filters):
        logger.addFilter(SecretScrubFilter())
