"""Unico validador de enlaces de Mercado Libre (fuente, ingesta y pantalla)."""

from __future__ import annotations

from urllib.parse import urlsplit

HOST_PERMALINK = "mercadolibre.com.mx"


def permalink_valido(valor: object) -> str | None:
    """`https://mercadolibre.com.mx/...` o subdominio; cualquier otro, None."""
    if not isinstance(valor, str):
        return None
    texto = valor.strip()
    if not texto:
        return None
    partes = urlsplit(texto)
    if partes.scheme != "https" or not partes.hostname:
        return None
    host = partes.hostname.lower()
    if host != HOST_PERMALINK and not host.endswith(f".{HOST_PERMALINK}"):
        return None
    return texto
