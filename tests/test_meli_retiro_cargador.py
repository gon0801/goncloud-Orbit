"""MELI FIXES 03 2.4: retiro del cargador de contabilidad del gasto de anuncios de MeLi.

El historial ya guardado se conserva y se lee (`test_meli_gasto_unico.py`); aqui se
fija que nada vuelva a escribirlo.
"""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import pytest

RAIZ = Path(__file__).resolve().parents[1]
REFRESCO = RAIZ / "tools" / "refresh_costos.sh"


@pytest.mark.parametrize("modulo", ["app.meli.ads_ingest", "app.meli.ads_source"])
def test_los_modulos_del_cargador_ya_no_existen(modulo):
    assert importlib.util.find_spec(modulo) is None


def test_el_refresco_diario_solo_corre_costos_fx_y_ledger():
    texto = REFRESCO.read_text(encoding="utf-8")
    pasos = re.findall(r"^corre (\S+) (\S+)", texto, flags=re.MULTILINE)
    assert pasos == [("costs", "costos.log"), ("fx", "fx.log"), ("ledger", "ledger.log")]
