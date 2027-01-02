"""VENTAS cierre, punto 3: el retiro manual «sin pedidos» usa la edad real del
dato (`v_margen_fresco_plataforma.ledger_fresco_at`), no la hora de la corrida.

Por el endpoint de la previa del retiro (POST /api/fabrica/retiro/plan): una
corrida de hoy con un dato de hace 5 dias se niega y dice la fecha del dato;
con el dato de ayer pasa.
"""

from __future__ import annotations

import datetime as dt

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_schema import _postgres_obligatorio_ausente

from app import api_fabrica
from tests.helpers.pg import db_desde_template
from tests.helpers.ventas_a2 import marca_ledger_fresco

pytestmark = pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable ORBIT_TEST_DSN/localhost:5432",
)


def _entidad(conn, platform, kind, external, parent=None, listing_id=None) -> int:
    return conn.execute(
        "INSERT INTO ad_entity (platform, kind, external_id, parent_id, listing_id)"
        " VALUES (%s, %s, %s, %s, %s) RETURNING id",
        (platform, kind, external, parent, listing_id),
    ).fetchone()[0]


def _siembra(conn) -> tuple[int, int]:
    """Producto con publicacion y un product_ad ENABLED: sin pedidos ni Ads."""
    pid = conn.execute(
        "INSERT INTO product (odoo_sku, name) VALUES ('SKU-RETIRO', 'SKU-RETIRO') RETURNING id"
    ).fetchone()[0]
    lid = conn.execute(
        "INSERT INTO listing (product_id, platform, external_id, seller_sku)"
        " VALUES (%s, 'amazon_mx', 'B0RETIRO01', 'SS-RETIRO') RETURNING id",
        (pid,),
    ).fetchone()[0]
    camp = _entidad(conn, "amazon_mx", "campaign", "c-ret")
    ag = _entidad(conn, "amazon_mx", "ad_group", "ag-ret", parent=camp)
    pa = _entidad(conn, "amazon_mx", "product_ad", "ad-ret", parent=ag, listing_id=lid)
    conn.execute(
        "INSERT INTO ad_entity_state (ad_entity_id, status, synced_at)"
        " VALUES (%s, 'ENABLED', now())",
        (pa,),
    )
    return pid, lid


def _fresco(conn, plataforma: str = "amazon_mx") -> dt.datetime | None:
    return conn.execute(
        "SELECT ledger_fresco_at FROM v_margen_fresco_plataforma WHERE platform = %s",
        (plataforma,),
    ).fetchone()[0]


def test_retiro_sin_pedidos_usa_la_edad_real_del_dato(monkeypatch):
    with db_desde_template("orbit_cierre3_retiro", autocommit=True) as (conn, dsn):
        conn.execute("SET TIME ZONE 'UTC'")
        monkeypatch.setenv("ORBIT_DSN_READ", dsn)
        _pid, lid = _siembra(conn)
        app = FastAPI()
        app.include_router(api_fabrica.router)
        cuerpo = {"plataforma": "amazon_mx", "motivo": "sin_pedidos", "listing_ids": [lid]}

        # Corrida de hoy, dato de hace 5 dias: no esta al dia y no sale nada.
        hace5 = dt.datetime.now(dt.UTC) - dt.timedelta(days=5)
        marca_ledger_fresco(conn, copia_max=hace5)
        with TestClient(app) as cliente:
            respuesta = cliente.post("/api/fabrica/retiro/plan", json=cuerpo)
            assert respuesta.status_code == 200, respuesta.text
            plan = respuesta.json()
            assert plan["ventas_al_dia"] is False
            assert plan["anuncios"] == []
            assert dt.datetime.fromisoformat(plan["ventas_al_dia_hasta"]) == _fresco(conn)

            # Dato de ayer: ya esta al dia y el anuncio sale.
            ayer = dt.datetime.now(dt.UTC) - dt.timedelta(days=1)
            marca_ledger_fresco(conn, copia_max=ayer)
            respuesta = cliente.post("/api/fabrica/retiro/plan", json=cuerpo)
            assert respuesta.status_code == 200, respuesta.text
            plan = respuesta.json()
            assert plan["ventas_al_dia"] is True
            assert [a["ad_id_externo"] for a in plan["anuncios"]] == ["ad-ret"]
