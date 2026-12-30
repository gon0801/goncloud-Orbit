"""Contrato de las lineas de cron de MeLi Ads en el bloque canonico."""

import shlex
from datetime import UTC, datetime, timedelta
from pathlib import Path

from app.dia_cerrado import dia_local

BLOQUE = Path(__file__).resolve().parents[1] / "tools/despliegue/crontab-orbit.txt"

LINEA_PROPUESTAS = (
    "35 13,17,21 * * * /usr/local/bin/cron-avisa "
    '--nombre "Propuestas de Mercado Libre Ads" --cada 24 -- '
    "/bin/bash -c '/usr/bin/flock -n -E 75 /tmp/meli-ads-detalle.lock "
    '/bin/bash -c "docker exec orbit-app-1 python -m app.cli ingest meli-ads-detalle'
    ' && docker exec orbit-app-1 python -m app.cli meli-ads-evaluar"\' '
    ">> /mnt/data/appdata/orbit/logs/meli-ads.log 2>&1"
)


def _lineas() -> list[tuple[str, str]]:
    """(comentario inmediato, linea) de cada tarea que ingiere MeLi Ads."""
    todas = BLOQUE.read_text(encoding="utf-8").splitlines()
    return [
        (todas[i - 1], ln)
        for i, ln in enumerate(todas)
        if "ingest meli-ads-detalle" in ln and not ln.startswith("#")
    ]


def _propuestas() -> tuple[str, str]:
    (par,) = [p for p in _lineas() if "meli-ads-evaluar" in p[1]]
    return par


def _temprana() -> tuple[str, str]:
    (par,) = [p for p in _lineas() if "meli-ads-evaluar" not in p[1]]
    return par


def _nombre(linea: str) -> str:
    partes = shlex.split(linea)
    return partes[partes.index("--nombre") + 1]


def test_la_linea_de_propuestas_queda_igual():
    comentario, linea = _propuestas()
    assert comentario.startswith("# job_key=meli-ads:detalle ")
    assert linea == LINEA_PROPUESTAS


def test_ingesta_y_evaluacion_corren_bajo_el_mismo_candado():
    partes = shlex.split(_propuestas()[1])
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


def test_lectura_temprana_solo_ingesta_bajo_el_mismo_candado():
    comentario, linea = _temprana()
    assert comentario.startswith("# job_key=meli-ads:lectura-temprana ")
    partes = shlex.split(linea)
    corte = partes.index("--")
    assert partes[:corte] == [
        "20",
        "8,10",
        "*",
        "*",
        "*",
        "/usr/local/bin/cron-avisa",
        "--nombre",
        "Lectura temprana de publicidad de Mercado Libre",
        "--cada",
        "24",
        "--tras",
        "2",
    ]
    assert partes[corte + 1 : corte + 3] == ["/bin/bash", "-c"]
    assert shlex.split(partes[corte + 3]) == [
        "/usr/bin/flock",
        "-n",
        "-E",
        "75",
        "/tmp/meli-ads-detalle.lock",
        "docker",
        "exec",
        "orbit-app-1",
        "python",
        "-m",
        "app.cli",
        "ingest",
        "meli-ads-detalle",
    ]
    assert partes[corte + 4 :] == [">>", "/mnt/data/appdata/orbit/logs/meli-ads.log", "2>&1"]


def test_cada_linea_tiene_nombre_propio():
    nombres = [_nombre(linea) for _, linea in _lineas()]
    assert len(nombres) == 2
    assert len(set(nombres)) == 2


def test_la_lectura_temprana_corre_con_ayer_ya_cerrado():
    minuto, horas = _temprana()[1].split()[:2]
    for hora in horas.split(","):
        ahora = datetime(2026, 12, 31, int(hora), int(minuto), tzinfo=UTC)
        assert dia_local("meli", ahora) - timedelta(days=1) == ahora.date() - timedelta(days=1)
