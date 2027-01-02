"""VENTAS 01 C.8: lo que dicen Precios y Fabrica en EE. UU.

- `/precios` explica sobre que base se mide su «Margen hoy» (lo que paga el
  comprador: precio del articulo y envio, cuando la plataforma lo cobra) y que
  Fabrica mide el mismo margen solo sobre el precio del articulo.
- El desglose de Fabrica nombra el envio que paga el cliente y no llama
  «Precio con impuestos» a un precio que no los trae (Amazon EE. UU.).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from test_ui_precios_familias_rediseno import _get, _precios

from tests.formato_js import con_formato

RAIZ = Path(__file__).resolve().parents[1]
HARNESS = RAIZ / "tests" / "helpers" / "fabrica_estimacion_dom.js"
VISTAS_JS = RAIZ / "app" / "static" / "js" / "fabrica_vistas.js"


def _componente(nombre: str, importe: str = "100.0000") -> dict:
    return {
        "nombre": nombre,
        "importe_original": importe,
        "moneda_original": "USD",
        "importe_normalizado": importe,
        "moneda_normalizada": "USD",
        "fuente": "oferta",
        "fecha_fuente": "2026-09-08",
        "observed_at": "2026-09-08T12:00:00+00:00",
        "vigencia": None,
        "estado": None,
        "pertenencia": True,
    }


def _est(precio_incluye_iva: bool | None, *nombres: str) -> dict:
    escenario: dict = {
        "unidad": "1",
        "canal": "fbm",
        "fecha_valoracion": "2026-09-08",
        "version_formula": "S4",
        "version_politica": 3,
    }
    if precio_incluye_iva is not None:
        escenario["precio_incluye_iva"] = precio_incluye_iva
    return {
        "estado": "disponible",
        "motivos": [],
        "snapshot_id": 1,
        "escenario": escenario,
        "moneda": "USD",
        "contribucion": "30.0000",
        "contribucion_pct": "30.0000",
        "base_porcentaje": "precio_bruto",
        "componentes": [_componente(nombre) for nombre in nombres],
        "exclusiones": [],
        "detalle": None,
    }


def _dom_estimacion(tmp_path: Path, est: dict) -> dict:
    """Lo que Fabrica pinta para una publicacion, en texto (principal y desglose)."""
    node = shutil.which("node")
    if not node:
        if "CI" in os.environ:
            pytest.fail("Node es obligatorio en CI para probar el DOM de Fabrica")
        pytest.skip("Node no disponible")
    guion = tmp_path / "fabrica_estimacion_dom.js"
    guion.write_text(con_formato(HARNESS.read_text(encoding="utf-8")), encoding="utf-8")
    datos = tmp_path / "est.json"
    datos.write_text(json.dumps({"est": est}), encoding="utf-8")
    resultado = subprocess.run(
        [node, str(guion), str(VISTAS_JS), str(datos)],
        capture_output=True,
        timeout=30,
        check=False,
    )
    salida = resultado.stdout.decode("utf-8", "replace")
    errores = resultado.stderr.decode("utf-8", "replace")
    assert resultado.returncode == 0, salida + errores
    return json.loads(salida.strip().splitlines()[-1])


def test_precios_explica_la_base_del_margen_de_hoy(monkeypatch):
    html = _get(monkeypatch, "/precios", precios=_precios())
    assert "«Margen hoy» es la contribución por venta sobre lo que paga el comprador" in html
    assert "el precio del artículo y el envío, cuando la plataforma lo cobra" in html
    assert "el mismo margen se muestra sobre el precio del artículo" in html
    assert "las dos cifras son correctas" in html


def test_fabrica_no_dice_precio_con_impuestos_en_ee_uu(tmp_path):
    dom = _dom_estimacion(
        tmp_path, _est(False, "precio_bruto", "envio_cobrado", "ingreso_normalizado")
    )
    assert "Envío cobrado al cliente" in dom["detalle"]
    assert "Precio del artículo" in dom["detalle"]
    assert "Precio con impuestos" not in dom["detalle"]
    assert "sobre precio del artículo" in dom["principal"]
    assert "con impuestos" not in dom["principal"]
    assert "sobre ingreso sin impuestos" not in dom["principal"]


def test_fabrica_en_mexico_conserva_precio_con_impuestos(tmp_path):
    dom = _dom_estimacion(tmp_path, _est(True, "precio_bruto", "envio_cobrado"))
    assert "Precio con impuestos" in dom["detalle"]
    assert "sobre precio con impuestos" in dom["principal"]
    assert "Envío cobrado al cliente" in dom["detalle"]
