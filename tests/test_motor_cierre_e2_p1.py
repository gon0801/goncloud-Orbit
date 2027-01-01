"""Motor de pujas, Etapa 2, P1: un solo bucle de conciliacion (A1) y la moneda
del cache (A2)."""

from __future__ import annotations

from decimal import Decimal

import httpx
import pytest
from test_cycle import DECIDED_AT, JOB_KEY, OWNER
from test_motor_cierre_etapa1 import (
    _AmazonLeeAtrasado,
    _concilia,
    _sellos_normales,
)
from test_motor_seis_arreglos import (
    _cache_hoja,
    _db,
    _decision_hoja,
    _directa,
    _motivos_sin_aplicar,
    _mundo_hereda,
    _skip_db,
)
from test_temporada01_f import _config, _episodio

from app import apply, lock
from app.apply_store import _actualiza_cache


class _AmazonDesplaza(_AmazonLeeAtrasado):
    """Corre `al_leer` cuando la conciliacion lee la hoja."""

    al_leer = None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if self.al_leer is not None and request.url.path == "/sp/targets/list":
            self.al_leer()
        return super().__call__(request)


def _put_perdido_con_puja_propia(conn):
    """La hoja tiene puja propia 1.00 y el PUT se pierde: Amazon la conserva."""
    mundo = _mundo_hereda(conn)
    amazon = _AmazonDesplaza(propia=1.0)
    amazon.pierde_put = True
    _concilia(conn, amazon, 0, "al_dia")
    amazon.pierde_put = False
    return mundo, amazon, _decision_hoja(conn, mundo)


def _probes(conn, decision) -> list:
    filas = conn.execute(
        "SELECT resultado FROM apply_attempt WHERE decision_id = %s AND tipo = 'probe'",
        (decision,),
    ).fetchall()
    return [resultado for (resultado,) in filas]


@_skip_db
@pytest.mark.parametrize("ambiguo", [False, True], ids=["sin_sello", "ambiguo_sellado"])
def test_a1_amazon_conserva_la_puja_anterior_queda_perdida_en_los_dos_caminos(ambiguo):
    with _db("orbit_e2_p1a") as (conn, _extra):
        mundo, amazon, decision = _put_perdido_con_puja_propia(conn)
        config_id, _settings = _config(conn)
        ciclo_id = conn.execute("SELECT max(id) FROM optimizer_cycle").fetchone()[0]
        episodio = _episodio(conn, config_id, ciclo_id, DECIDED_AT, cerrado=False)
        conn.execute(
            "INSERT INTO temporada_efecto (episodio_id, ad_entity_id, decision_id, tipo)"
            " VALUES (%s, %s, %s, 'entra')",
            (episodio, mundo["kw_bid"], decision),
        )
        if ambiguo:
            _concilia(conn, amazon, 1, "500")
            assert _sellos_normales(conn, decision) == ["fallo:readback_ambiguo"]

        _concilia(conn, amazon, 4, "al_dia")

        assert _motivos_sin_aplicar(conn, decision) == ["perdida"]
        assert conn.execute(
            "SELECT count(*) FROM decision_application WHERE decision_id = %s", (decision,)
        ).fetchone() == (0,)
        assert conn.execute(
            "SELECT desenlace FROM temporada_efecto WHERE decision_id = %s", (decision,)
        ).fetchone() == ("sin_aplicar",)
        if ambiguo:
            assert _sellos_normales(conn, decision) == ["fallo:readback_ambiguo"]
            assert _probes(conn, decision) == ["ok:no_aplicado"]
        else:
            assert _sellos_normales(conn, decision) == ["ok:no_aplicado"]
            assert _probes(conn, decision) == []
        assert _cache_hoja(conn, mundo) == (Decimal("1.00"), "USD")
        assert len(amazon.puts_target) == 1


def _escrito(conn) -> tuple:
    return tuple(
        conn.execute(consulta).fetchall()
        for consulta in (
            "SELECT id, resultado, finished_at FROM apply_attempt ORDER BY id",
            "SELECT decision_id, motivo FROM decision_sin_aplicar ORDER BY decision_id",
            "SELECT decision_id, verify_ok FROM decision_application ORDER BY decision_id",
            "SELECT ad_entity_id, current_bid, synced_at FROM ad_entity_state ORDER BY 1",
        )
    )


@_skip_db
@pytest.mark.parametrize(
    "caso", ["sin_sello", "ambiguo_sellado", "lectura_fallida", "ancestro_apagado"]
)
def test_a1_el_dueno_desplazado_no_escribe_nada_en_ningun_sello(caso):
    with _db("orbit_e2_p1d") as (conn, extra):
        mundo, amazon, _decision = _put_perdido_con_puja_propia(conn)
        if caso == "ambiguo_sellado":
            _concilia(conn, amazon, 1, "500")
        assert lock.claim_lock(conn, JOB_KEY, OWNER) is not None
        aplicador = _directa(amazon)(
            conn,
            platform="amazon_us",
            cycle_id_ejecutor=1,
            owner=OWNER,
            job_key=JOB_KEY,
            tick=lambda: None,
        )
        otra = extra()

        def desplaza():
            otra.execute(
                "UPDATE ads_optimizer_lock SET owner = 'sucesor' WHERE job_key = %s", (JOB_KEY,)
            )

        amazon.lectura = "500" if caso == "lectura_fallida" else "al_dia"
        if caso == "ancestro_apagado":
            conn.execute(
                "UPDATE ad_entity_state SET status = 'PAUSED' WHERE ad_entity_id = %s",
                (mundo["camp"],),
            )
            desplaza()
        else:
            amazon.al_leer = desplaza
        antes = _escrito(conn)

        with pytest.raises(apply.DuenoDelClaimCambio):
            apply.reconcilia_bids(conn, aplicador, "amazon_us")

        assert _escrito(conn) == antes


@_skip_db
def test_a2_la_hoja_sin_moneda_toma_la_de_la_decision_y_la_que_tiene_la_conserva():
    with _db("orbit_e2_p1m") as (conn, _extra):
        mundo = _mundo_hereda(conn)

        _actualiza_cache(conn, mundo["kw_bid"], Decimal("0.90"), "MXN")
        assert _cache_hoja(conn, mundo) == (Decimal("0.90"), "MXN")

        _actualiza_cache(conn, mundo["kw_bid"], Decimal("0.80"), "USD")
        assert _cache_hoja(conn, mundo) == (Decimal("0.80"), "MXN")
