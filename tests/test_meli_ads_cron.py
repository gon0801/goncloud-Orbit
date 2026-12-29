"""Contrato de la linea de cron de `meli-ads:detalle` en el bloque canonico."""

from pathlib import Path

BLOQUE = Path(__file__).resolve().parents[1] / "tools/despliegue/crontab-orbit.txt"


def test_una_sola_linea_con_dos_reintentos_el_mismo_dia():
    lineas = [
        ln
        for ln in BLOQUE.read_text(encoding="utf-8").splitlines()
        if "ingest meli-ads-detalle" in ln and not ln.startswith("#")
    ]
    assert len(lineas) == 1
    assert lineas[0].startswith("35 13,17,21 * * * /usr/local/bin/cron-avisa")
    assert (
        "meli-ads-detalle && docker exec orbit-app-1 python -m app.cli meli-ads-evaluar"
        in lineas[0]
    )
