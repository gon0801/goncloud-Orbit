"""Registro de las reglas de oportunidades de MeLi Ads, por `(tipo, nivel)`."""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

from app.meli_ads.reglas import (
    acos_anuncio,
    acos_campana,
    fuga,
    inclusion,
    movimiento,
    presupuesto,
    prueba_inicio,
)
from app.meli_ads.reglas.base import Regla

REGLAS: Mapping[tuple[str, str], Regla] = MappingProxyType(
    {
        ("iniciar_prueba", "item"): prueba_inicio.REGLA,
        ("mover_campana", "item"): movimiento.REGLA,
        ("incluir_publicacion", "item"): inclusion.REGLA,
        ("ajustar_acos_margen", "campaign"): acos_campana.REGLA,
        ("ajustar_acos_margen", "item"): acos_anuncio.REGLA,
        ("pausar_fuga_30d", "item"): fuga.REGLA,
        ("subir_presupuesto", "campaign"): presupuesto.REGLA,
    }
)
