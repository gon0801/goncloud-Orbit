"""Registro de las reglas de oportunidades de MeLi Ads, por `(tipo, nivel)`."""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

from app.meli_ads.reglas import presupuesto
from app.meli_ads.reglas.base import Regla

REGLAS: Mapping[tuple[str, str], Regla] = MappingProxyType(
    {("subir_presupuesto", "campaign"): presupuesto.REGLA}
)
