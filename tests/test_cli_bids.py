"""Comando `avisos-campana`: no-op silencioso en Telegram.

Los avisos diarios de campana siguen visibles en Orbit (`/salud` y Donde
poner el dinero via `app/avisos_campana.py`), pero ya no salen por Telegram ni
exigen metricas, placements ni DSN en el cron.
"""

from __future__ import annotations

from test_notifica import _canal

from app import cli_bids


def test_comando_es_noop_silencioso_sin_dsn_ni_telegram(monkeypatch, tmp_path):
    monkeypatch.delenv("ORBIT_DSN_READ", raising=False)
    monkeypatch.delenv("ORBIT_DSN_INGEST", raising=False)
    with _canal(tmp_path, monkeypatch) as mensajes:
        assert cli_bids.main_avisos_campana([]) == 0
        assert cli_bids.main_avisos_campana(["--forzar"]) == 0
    assert mensajes == []


def test_comando_ayuda_sale_0():
    assert cli_bids.main_avisos_campana(["--help"]) == 0
    assert cli_bids.main_avisos_campana(["-h"]) == 0


def test_comando_args_extra_sale_2():
    assert cli_bids.main_avisos_campana(["--foo"]) == 2
