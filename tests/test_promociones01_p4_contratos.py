"""PROMOCIONES 01 P4: contratos de las tres rutas GET, cron, docs y p4.sh.

Sin base: valida el guard default-deny de `app.spapi.client`, las dos lineas del
crontab canonico, la tabla de horarios de `docs/DEPLOY.md` y que `p4.sh` sea de
solo lectura y compare el booleano de Postgres sin cast a texto.
"""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from app.spapi.client import (
    SpapiClient,
    SpapiNoPermitida,
    construir_ruta_promocion,
    construir_ruta_seleccion,
    validar_get,
)

RAIZ = Path(__file__).resolve().parents[1]
CRED = {"lwa_app_id": "app", "lwa_client_secret": "secreto", "refresh_token": "refresh"}

PROMO = "a1b2c3d4-e5f6-7890-abcd-ef1234567890"
SELECCION = "b1b2c3d4-e5f6-7890-abcd-ef1234567890"


def test_validar_get_acepta_las_tres_rutas_de_promotions():
    assert validar_get("/promotions/2025-12-01/promotions")
    assert validar_get(f"/promotions/2025-12-01/promotions/{PROMO}")
    assert validar_get(f"/promotions/2025-12-01/promotions/{PROMO}/selections/{SELECCION}")
    assert construir_ruta_promocion(PROMO) == f"/promotions/2025-12-01/promotions/{PROMO}"
    assert (
        construir_ruta_seleccion(PROMO, SELECCION)
        == f"/promotions/2025-12-01/promotions/{PROMO}/selections/{SELECCION}"
    )


@pytest.mark.parametrize(
    "ruta",
    [
        "/promotions/2025-12-01/promotions/",
        "/promotions/2025-12-01/promotions/a/b",
        f"/promotions/2025-12-01/promotions/{PROMO}/selections",
        f"/promotions/2025-12-01/promotions/{PROMO}/selections/{SELECCION}/extra",
        f"/promotions/2025-12-01/promotions/{PROMO}/selecciones/{SELECCION}",
        "/promotions/2025-12-01/promotions/../promotions",
        "/promotions/2025-12-01/promotions/%2e%2e",
        "/promotions/2025-12-01/promotions/a b",
    ],
)
def test_validar_get_rechaza_rutas_de_promotions_fuera_del_contrato(ruta):
    with pytest.raises(SpapiNoPermitida):
        validar_get(ruta)


def test_el_cliente_rechaza_antes_de_red_las_rutas_no_autorizadas():
    llamadas: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        llamadas.append(request)
        return httpx.Response(200, json={"payload": {}})

    cliente = SpapiClient(
        credentials=CRED,
        transport=httpx.MockTransport(handler),
        sleep=lambda _segundos: None,
        clock=lambda: 1000.0,
    )
    for ruta in (
        "/promotions/2025-12-01/promotions/a/b",
        "/promotions/2025-12-01/promotions/../promotions",
        f"/promotions/2025-12-01/promotions/{PROMO}/selections/{SELECCION}/extra",
    ):
        with pytest.raises(SpapiNoPermitida):
            cliente.get(ruta)
    assert llamadas == []


def _bloque_cron() -> list[str]:
    return (RAIZ / "tools/despliegue/crontab-orbit.txt").read_text(encoding="utf-8").splitlines()


@pytest.mark.parametrize(
    ("minuto", "job_key", "plataforma"),
    [
        ("5 6 * * *", "promos:amazon_mx", "amazon_mx"),
        ("10 6 * * *", "promos:amazon_us", "amazon_us"),
    ],
)
def test_el_cron_agenda_las_dos_ingestas_de_amazon(minuto, job_key, plataforma):
    lineas = _bloque_cron()
    indices = [i for i, linea in enumerate(lineas) if _linea_minuto(linea, minuto)]
    assert len(indices) == 1, f"se esperaba una linea '{minuto}'"
    linea = lineas[indices[0]]
    assert f"# job_key={job_key}" in lineas[indices[0] - 1]
    assert "cron-avisa" in linea
    assert "flock -n -E 75" in linea
    assert f"/tmp/promos-{plataforma.replace('_', '-')}.lock" in linea
    assert f"python -m app.promos ingest --platform {plataforma}" in linea


def _linea_minuto(linea: str, minuto: str) -> bool:
    return linea.startswith(minuto + " ") and not linea.startswith("#")


def test_deploy_documenta_los_dos_horarios_de_amazon():
    deploy = (RAIZ / "docs/DEPLOY.md").read_text(encoding="utf-8")
    filas_mx = [
        linea for linea in deploy.splitlines() if linea.startswith("| 06:05 | `promos:amazon_mx` |")
    ]
    filas_us = [
        linea for linea in deploy.splitlines() if linea.startswith("| 06:10 | `promos:amazon_us` |")
    ]
    assert len(filas_mx) == 1
    assert len(filas_us) == 1
    assert "python -m app.promos ingest --platform amazon_mx" in filas_mx[0]
    assert "python -m app.promos ingest --platform amazon_us" in filas_us[0]


def test_p4_es_solo_lectura_y_compara_booleano_postgres_sin_cast_text():
    script = (RAIZ / "docs" / "evidencia" / "promociones-01" / "despliegue" / "p4.sh").read_text(
        encoding="utf-8"
    )
    assert "::text" not in script
    assert '"$aplicada" != "t"' in script
    assert "tr -d '[:space:]'" in script
    for verbo in ("INSERT ", "UPDATE ", "DELETE ", "TRUNCATE ", "DROP "):
        assert verbo not in script, f"p4.sh no debe escribir: {verbo!r}"
    assert 'replace("127.0.0.1", "orbit-db-1")' in script
    assert 'os.environ["ORBIT_DSN_READ"]' in script
    assert "LectorAmazon" in script


def test_la_entrada_de_promos_acepta_amazon_mx_y_amazon_us():
    from app.promos.__main__ import PLATAFORMAS

    assert set(PLATAFORMAS) == {"meli", "amazon_mx", "amazon_us"}
