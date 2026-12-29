"""Texto del rastro que `config_write` deja en el label de `config_version`."""

from __future__ import annotations


def antes(valor) -> str:
    """El valor previo en el rastro del label: clave ausente se dice."""
    return "ausente" if valor is None else str(valor)
