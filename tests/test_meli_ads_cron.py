"""Contrato de la linea de cron de `meli-ads:detalle` en el bloque canonico."""

import shlex
from pathlib import Path

BLOQUE = Path(__file__).resolve().parents[1] / "tools/despliegue/crontab-orbit.txt"


def _linea() -> str:
    lineas = [
        ln
        for ln in BLOQUE.read_text(encoding="utf-8").splitlines()
        if "ingest meli-ads-detalle" in ln and not ln.startswith("#")
    ]
    assert len(lineas) == 1
    return lineas[0]


def test_una_sola_linea_con_dos_reintentos_el_mismo_dia():
    assert _linea().startswith("35 13,17,21 * * * /usr/local/bin/cron-avisa")


def test_ingesta_y_evaluacion_corren_bajo_el_mismo_candado():
    partes = shlex.split(_linea())
    orden = partes[partes.index("--") + 1 :]
    assert orden[:2] == ["/bin/bash", "-c"]
    assert shlex.split(orden[2]) == [
        "/usr/bin/flock",
        "-n",
        "-E",
        "75",
        "/tmp/meli-ads-detalle.lock",
        "/bin/bash",
        "-c",
        "docker exec orbit-app-1 python -m app.cli ingest meli-ads-detalle"
        " && docker exec orbit-app-1 python -m app.cli meli-ads-evaluar",
    ]
