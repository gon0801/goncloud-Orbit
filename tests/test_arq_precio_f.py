"""Candados de arquitectura del carril F de REPRICING 02.

0.a crea el archivo para que el patron del paso de guardas del job `rapido`
tenga donde encontrar; el carril escribe aqui sus candados (los de 0.a y 0.b
viven en `tests/test_architecture.py`).
"""

from __future__ import annotations

import ast
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
SONDA = RAIZ / "tools" / "precio_sonda.py"


def test_archivo_del_carril():
    """El carril existe y este es su archivo de candados."""
    assert Path(__file__).name == "test_arq_precio_f.py"


def _fugas_adaptador(fuente: str) -> list[str]:
    """Imports de runtime a `app.spapi.*` o `app.meli.*` (los comentarios no cuentan)."""
    fugas = []
    for nodo in ast.walk(ast.parse(fuente)):
        if isinstance(nodo, ast.Import):
            fugas.extend(a.name for a in nodo.names if a.name.startswith(("app.spapi", "app.meli")))
        elif isinstance(nodo, ast.ImportFrom) and (nodo.module or "").startswith(
            ("app.spapi", "app.meli")
        ):
            fugas.append(nodo.module or "")
    return fugas


def test_sonda_generica_no_importa_adaptadores():
    """F.4: `tools/precio_sonda.py` recibe el mercado, no lo conoce."""
    assert _fugas_adaptador(SONDA.read_text(encoding="utf-8")) == []


def test_candado_de_sonda_detecta_import_sembrado():
    """El candado si agarraria un import de adaptador en la sonda."""
    assert _fugas_adaptador("import app.spapi.precio_mercado") != []
    assert _fugas_adaptador("from app.meli import precio_mercado") != []


def test_soportados_fees_igualan_registro_con_cotizador():
    """F.3: la matriz de cable SP-API y el registro no pueden divergir.

    M.3: la matriz es solo SP-API (Amazon); `meli/meli` cotiza por su
    propio cable (`CotizadorMeli`, GET a `listing_prices`) y se fija aparte.
    """
    from app.estimacion_fees import _UNIVERSO_SOPORTADO
    from app.estimacion_universo import _REGISTRO
    from app.meli.estimacion import CotizadorMeli

    con_cotizador = {
        (u.plataforma, u.canal, u.moneda_venta)
        for u in _REGISTRO.values()
        if u.cotizador is not None and u.plataforma != "meli"
    }
    assert set(_UNIVERSO_SOPORTADO) == con_cotizador
    assert _REGISTRO[("meli", "meli")].cotizador is CotizadorMeli
