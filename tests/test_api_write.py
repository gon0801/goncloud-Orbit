"""Tests del router de ESCRITURA `/api/ads-optimizer` (ORBIT 04, task 3.1).

Contrato sellado (plans/orbit-04.md decisiones 18, 20, 12, 4; docs/APPLY.md §10):

1. AUTH: token estatico en `<ORBIT_SECRETS_DIR>/api_write_token` (0600 en el
   server), SOLO header `x-orbit-token`, comparado con `hmac.compare_digest`.
   La query string JAMAS autentica (con test). Sin secrets dir / sin archivo /
   archivo vacio -> 503 FAIL-CLOSED con mensaje GENERICO (ADV-4: la razon
   especifica solo va al logger, no da oraculo sin autenticar), jamas
   fail-open. Sin `ORBIT_DSN_ADMIN` -> 503 (mensaje del DSN, estandar del
   repo). El guard de token corre ANTES de abrir el DSN (sin token Y sin DSN
   -> 401, no 503).
2. VETO: transicion a `vetoed` con actor (`vetoed_by`), `vence_el` editable
   al vetar (default 30d, sellado 3). Corre con el DSN admin (el trigger de
   0002 exige pg_has_role(current_user, 'app_admin')): la integracion crea un
   rol LOGIN temporal miembro de app_admin. Estados: pending_veto/released
   vetables; applying -> 409 (SOLO applying es punto de no retorno, sellado
   4); terminal -> 409; inexistente -> 404.
3. REVERSAS: `apply.reversa_manual` (regla 7, sellado 12) despachada por
   endpoints; mapeo de errores: ReversaNoAplicada -> 409,
   ReversaInexistente -> 404, NegativeIdNoResoluble -> 422, ReversaYaHecha ->
   409 "ya revertida" (ADV-3: una reversa es UNA por decision — segunda
   llamada sin segundo HTTP). El negative_id del DELETE sale SIEMPRE del ack
   del ledger de ESA fila (ADV-2: el body JAMAS lo acepta — regla 1, una
   fuente; borrar el negativo de OTRO con un id a mano es imposible).
   `transport` es la puerta de tests del camino HTTP (cero escrituras vivas:
   todo MockTransport, mismo patron que test_apply_cola).
4. PANTALLA /cortes: consume el endpoint GET /api/dashboard/cortes (regla 22,
   la UI no reimplementa queries); XSS del search_term cubierto (regla 9).

La integracion PG (skip fail-closed sin Postgres, patron test_apply_schema)
aplica 0001+0002 sobre una DB temporal; el rol admin temporal se suelta en el
teardown (REVOKE + DROP ROLE).
"""

from __future__ import annotations

import datetime as dt
import json
import os
import secrets as mod_secrets
import socket
from contextlib import contextmanager
from pathlib import Path

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql as pgsql
from psycopg.conninfo import make_conninfo
from psycopg.types.json import Json
from test_schema import SQL, SQL2, SQL3, _postgres_obligatorio_ausente, _test_dsn

from app import apply, apply_ajustes, apply_cola_ejecuta, apply_regreso_dueno
from app.ads.client import AdsApiError, AdsApiErrorMutacion
from app.ads.config import AdsCredentials
from app.apply_reversa import (
    NegativeIdNoResoluble,
    ReversaInexistente,
    ReversaNoAplicada,
    ReversaYaHecha,
    SinPerfilAjuste,
)
from app.main import app

# BIDS 01 (1.2): los ciclos reales leen v_entidad_inerte en TX2 (lo usa
# goals_write): la DB de prueba ES la de produccion.
SQL13 = (Path(__file__).resolve().parents[1] / "migrations" / "0013_entidad_inerte.sql").read_text(
    encoding="utf-8"
)

# ORBIT 06 (2.3): los ciclos reales leen v_target_margen_plataforma en TX2.
SQL15 = (
    Path(__file__).resolve().parents[1] / "migrations" / "0015_target_margen_plataforma.sql"
).read_text(encoding="utf-8")
# Cross-review de la implementacion (kimi + grok): 0016 REEMPLAZA la vista de
# 0015. Se aplican EN ORDEN, como en produccion.
SQL16 = (
    Path(__file__).resolve().parents[1] / "migrations" / "0016_target_margen_correcciones.sql"
).read_text(encoding="utf-8")
# ARREGLOS 02 D + TEMPORADA 01 I: la cadena del ciclo publica el margen desde
# v_ledger_cargo con el margen vigente (costo de hoy); sin la 0092 el ciclo
# revienta con UndefinedColumn cogs_vigente.
SQL86 = (
    Path(__file__).resolve().parents[1] / "migrations" / "0086_arreglos02_cargos.sql"
).read_text(encoding="utf-8")
SQL92 = (
    Path(__file__).resolve().parents[1] / "migrations" / "0092_temporada01_margen_vigente.sql"
).read_text(encoding="utf-8")
SQL42 = (
    Path(__file__).resolve().parents[1] / "migrations" / "0042_ads_campaign_proposal.sql"
).read_text(encoding="utf-8")
# ADS C.2a (0046): el ciclo real de test_edicion_visible... escribe el freeze
# del target en TX3.
SQL46 = (
    Path(__file__).resolve().parents[1] / "migrations" / "0046_target_acos_ciclo.sql"
).read_text(encoding="utf-8")
# AUTO-03 F.2: la TX3 del ciclo escribe decision.evaluacion_producto_id (0077,
# que tambien amplia ads_report_result de la 0040).
SQL40 = (
    Path(__file__).resolve().parents[1] / "migrations" / "0040_ads_report_result.sql"
).read_text(encoding="utf-8")
SQL77 = (
    Path(__file__).resolve().parents[1] / "migrations" / "0077_auto03_evaluacion_producto.sql"
).read_text(encoding="utf-8")
# A5: el peldano familiar lee kind 'product_ad' (0004) y v_margen_familia
# (0048) en TX2 — sin estas TODO ciclo revienta.
SQL4 = (
    Path(__file__).resolve().parents[1] / "migrations" / "0004_ad_entity_kind_product_ad.sql"
).read_text(encoding="utf-8")
SQL48 = (Path(__file__).resolve().parents[1] / "migrations" / "0048_margen_familia.sql").read_text(
    encoding="utf-8"
)
# M.3: los ciclos con politica niveles_v3 leen v_hoja_activa/v_cambio_bid/
# v_metric_latest (0060) en TX2 — sin esta TODO ciclo revienta.
SQL60 = (
    Path(__file__).resolve().parents[1] / "migrations" / "0060_bids02_base_lectura.sql"
).read_text(encoding="utf-8")
# A7: el ciclo cruza campana_grupo_rol (0018, harvest_destino) y familia
# (0047, mapa A5) en TX2 — sin estas TODO ciclo revienta con UndefinedTable.
SQL18 = (
    Path(__file__).resolve().parents[1] / "migrations" / "0018_fabrica_campanas.sql"
).read_text(encoding="utf-8")
SQL47 = (Path(__file__).resolve().parents[1] / "migrations" / "0047_familias.sql").read_text(
    encoding="utf-8"
)
# ORBIT 07 M1: el ciclo lee la proteccion de venta reciente en TX2. 0081
# amplia el CHECK de decision_sin_aplicar, que nace en 0044/0045.
SQL44 = (
    Path(__file__).resolve().parents[1] / "migrations" / "0044_decision_sin_aplicar.sql"
).read_text(encoding="utf-8")
SQL45 = (
    Path(__file__).resolve().parents[1] / "migrations" / "0045_sin_aplicar_choque_clave.sql"
).read_text(encoding="utf-8")
SQL81 = (
    Path(__file__).resolve().parents[1] / "migrations" / "0081_orbit07_proteccion_venta.sql"
).read_text(encoding="utf-8")
# ARREGLOS 01 J: la guarda de estructura lee el acta de listado (0051).
SQL51 = (
    Path(__file__).resolve().parents[1] / "migrations" / "0051_ads_acta_listado.sql"
).read_text(encoding="utf-8")

TOKEN = "token-escritura-de-test-314159"
SQL61 = (
    Path(__file__).resolve().parents[1] / "migrations" / "0061_bids02_campana_config.sql"
).read_text(encoding="utf-8")
SQL67 = (
    Path(__file__).resolve().parents[1] / "migrations" / "0067_bids02_campana_ajuste.sql"
).read_text(encoding="utf-8")
SQL93 = (
    Path(__file__).resolve().parents[1] / "migrations" / "0093_temporada01_episodio.sql"
).read_text(encoding="utf-8")
SQL94 = (
    Path(__file__).resolve().parents[1] / "migrations" / "0094_arreglos05_ciclo_origen.sql"
).read_text(encoding="utf-8")
SQL95 = (
    Path(__file__).resolve().parents[1] / "migrations" / "0095_arreglos05_evidencia_previa.sql"
).read_text(encoding="utf-8")
SQL96 = (
    Path(__file__).resolve().parents[1]
    / "migrations"
    / "0096_arreglos05_regreso_destino_efectivo.sql"
).read_text(encoding="utf-8")
SQL98 = (
    Path(__file__).resolve().parents[1] / "migrations" / "0098_arreglos05_indice_shadow.sql"
).read_text(encoding="utf-8")

_skip_db = pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)


# ---------------------------------------------------------------------------
# Helpers de secrets (el token del archivo, jamas en el repo)
# ---------------------------------------------------------------------------


def _secrets_token(tmp_path, monkeypatch, token: str = TOKEN) -> None:
    """Siembra <tmp>/secrets/api_write_token y apunta ORBIT_SECRETS_DIR ahi."""
    d = tmp_path / "secrets"
    d.mkdir(exist_ok=True)
    (d / "api_write_token").write_text(token, encoding="utf-8")
    monkeypatch.setenv("ORBIT_SECRETS_DIR", str(d))


# ---------------------------------------------------------------------------
# UNIT (sin Postgres, corren siempre): auth fail-closed + superficie
# ---------------------------------------------------------------------------


def test_sin_header_token_401(tmp_path, monkeypatch):
    """DoD: sin el header x-orbit-token -> 401 (la dependencia revienta ANTES
    de abrir el DSN: no requiere Postgres)."""
    _secrets_token(tmp_path, monkeypatch)
    monkeypatch.delenv("ORBIT_DSN_ADMIN", raising=False)
    resp = TestClient(app).post("/api/ads-optimizer/veto", json={"queue_id": 1, "actor": "dueno"})
    assert resp.status_code == 401
    assert "x-orbit-token" in resp.json()["detail"]


def test_query_string_no_autentica(tmp_path, monkeypatch):
    """DoD: el token correcto en la query string (incluso con el MISMO nombre
    del header) NO autentica: solo header, jamas fail-open por query."""
    _secrets_token(tmp_path, monkeypatch)
    monkeypatch.delenv("ORBIT_DSN_ADMIN", raising=False)
    resp = TestClient(app).post(
        "/api/ads-optimizer/veto",
        params={"x-orbit-token": TOKEN, "token": TOKEN},
        json={"queue_id": 1, "actor": "dueno"},
    )
    assert resp.status_code == 401


def test_token_incorrecto_401(tmp_path, monkeypatch):
    _secrets_token(tmp_path, monkeypatch)
    monkeypatch.delenv("ORBIT_DSN_ADMIN", raising=False)
    resp = TestClient(app).post(
        "/api/ads-optimizer/veto",
        json={"queue_id": 1, "actor": "dueno"},
        headers={"x-orbit-token": "no-es-el-token"},
    )
    assert resp.status_code == 401


# ADV-4: TODOS los 503 de configuracion del token comparten UN detalle
# generico — la razon especifica (sin dir / sin archivo / vacio / ilegible)
# va SOLO al logger.warning (scrubbed): un caller sin autenticar no recibe
# un oraculo del estado interno del server. El 503 de ORBIT_DSN_ADMIN no se
# toca (mensaje estandar del repo para DSNs).
DETAIL_TOKEN_503 = "escrituras no disponibles: configuración de token incompleta"


def test_sin_secrets_dir_503_fail_closed_mensaje_generico(monkeypatch):
    """DoD: sin ORBIT_SECRETS_DIR -> 503 fail-closed con el detalle generico
    (ADV-4: la razon especifica NO viaja en la respuesta)."""
    monkeypatch.delenv("ORBIT_SECRETS_DIR", raising=False)
    resp = TestClient(app).post("/api/ads-optimizer/veto", json={"queue_id": 1, "actor": "dueno"})
    assert resp.status_code == 503
    assert resp.json()["detail"] == DETAIL_TOKEN_503
    assert "ORBIT_SECRETS_DIR" not in resp.json()["detail"]


def test_dir_sin_archivo_de_token_503_mensaje_generico(tmp_path, monkeypatch):
    """DoD: secrets dir presente pero SIN el archivo api_write_token -> 503
    generico (ADV-4: sin nombrar el archivo en la respuesta)."""
    d = tmp_path / "secrets-vacios"
    d.mkdir()
    monkeypatch.setenv("ORBIT_SECRETS_DIR", str(d))
    resp = TestClient(app).post("/api/ads-optimizer/veto", json={"queue_id": 1, "actor": "dueno"})
    assert resp.status_code == 503
    assert resp.json()["detail"] == DETAIL_TOKEN_503
    assert "api_write_token" not in resp.json()["detail"]


def test_token_vacio_503_mensaje_generico(tmp_path, monkeypatch):
    """DoD: archivo presente pero VACIO -> 503 generico (ADV-4)."""
    d = tmp_path / "secrets-vacio"
    d.mkdir()
    (d / "api_write_token").write_text("   \n", encoding="utf-8")
    monkeypatch.setenv("ORBIT_SECRETS_DIR", str(d))
    resp = TestClient(app).post("/api/ads-optimizer/veto", json={"queue_id": 1, "actor": "dueno"})
    assert resp.status_code == 503
    assert resp.json()["detail"] == DETAIL_TOKEN_503


def test_token_ok_sin_dsn_admin_503(tmp_path, monkeypatch):
    """DoD: token correcto PERO sin ORBIT_DSN_ADMIN -> 503 fail-closed con
    mensaje claro (la escritura no puede operar sin el DSN admin)."""
    _secrets_token(tmp_path, monkeypatch)
    monkeypatch.delenv("ORBIT_DSN_ADMIN", raising=False)
    resp = TestClient(app).post(
        "/api/ads-optimizer/veto",
        json={"queue_id": 1, "actor": "dueno"},
        headers={"x-orbit-token": TOKEN},
    )
    assert resp.status_code == 503
    assert "ORBIT_DSN_ADMIN" in resp.json()["detail"]


def test_sin_token_y_sin_dsn_es_401_no_503(tmp_path, monkeypatch):
    """Orden de guards: sin token Y sin DSN -> 401 (el guard de auth corre
    ANTES de abrir la conexion; si el DSN se abriera primero seria 503)."""
    _secrets_token(tmp_path, monkeypatch)
    monkeypatch.delenv("ORBIT_DSN_ADMIN", raising=False)
    resp = TestClient(app).post("/api/ads-optimizer/veto", json={"queue_id": 1, "actor": "dueno"})
    assert resp.status_code == 401


def test_cuerpo_invalido_sin_token_sigue_siendo_401(tmp_path, monkeypatch):
    """Sin token, incluso un cuerpo invalido (queue_id 0) responde 401: el
    guard de auth va antes que la validacion del body."""
    _secrets_token(tmp_path, monkeypatch)
    monkeypatch.delenv("ORBIT_DSN_ADMIN", raising=False)
    resp = TestClient(app).post("/api/ads-optimizer/veto", json={"queue_id": 0, "actor": ""})
    assert resp.status_code == 401


def test_cuerpo_invalido_con_token_422(tmp_path, monkeypatch):
    """Con token correcto, el cuerpo valida los rangos sellados: queue_id >= 1,
    actor 1..200, dias 1..365."""
    import app.api_write as api_write

    _secrets_token(tmp_path, monkeypatch)
    monkeypatch.setenv("ORBIT_DSN_ADMIN", "postgresql://fake:fake@127.0.0.1:5432/fake")

    class _ConnFake:
        def close(self):
            pass

    monkeypatch.setattr(api_write, "connect", lambda dsn, **kw: _ConnFake())
    cliente = TestClient(app)
    cuerpos = (
        {"queue_id": 0, "actor": "dueno"},
        {"queue_id": 1, "actor": ""},
        {"queue_id": 1, "actor": "x" * 201},
        {"queue_id": 1, "actor": "dueno", "dias": 0},
        {"queue_id": 1, "actor": "dueno", "dias": 366},
    )
    for cuerpo in cuerpos:
        resp = cliente.post(
            "/api/ads-optimizer/veto", json=cuerpo, headers={"x-orbit-token": TOKEN}
        )
        assert resp.status_code == 422, f"{cuerpo} deberia ser 422, no {resp.status_code}"


def test_toda_ruta_post_declara_exige_token_antes_de_la_conexion():
    """Candado de superficie: cada ruta POST de todos los routers del modulo
    declara `exige_token` como dependencia y ANTES que `_conexion_escritura`
    (guard de auth antes de abrir el DSN)."""
    from fastapi import APIRouter
    from fastapi.routing import APIRoute

    import app.api_write as api_write

    routers = [valor for valor in vars(api_write).values() if isinstance(valor, APIRouter)]
    posts = [
        ruta
        for router in routers
        for ruta in router.routes
        if isinstance(ruta, APIRoute) and set(ruta.methods) == {"POST"}
    ]
    assert posts, "el modulo de escritura no registro rutas POST"
    assert {
        "/api/jev-bloqueo/aprobar",
        "/api/jev-bloqueo/rechazar",
        "/api/jev-bloqueo/quitar",
        "/api/jev-bloqueo/reanudar",
    } <= {ruta.path for ruta in posts}
    for ruta in posts:
        llamadas = [d.call for d in ruta.dependant.dependencies]
        assert api_write.exige_token in llamadas, f"{ruta.path} sin la dependencia exige_token"
        assert api_write._conexion_escritura in llamadas, (
            f"{ruta.path} sin la dependencia ConexionEscritura"
        )
        assert llamadas.index(api_write.exige_token) < llamadas.index(
            api_write._conexion_escritura
        ), f"{ruta.path}: el guard de auth va ANTES de abrir el DSN"


# ---------------------------------------------------------------------------
# UNIT: endpoints de reversa (conn falsa + reversa_manual monkeypatcheada)
# ---------------------------------------------------------------------------


class _ConnFake:
    def close(self):
        pass


def _reversa_monkeypatcheada(monkeypatch, tmp_path, resultado=None, error=None, captura=None):
    """Prepara el entorno del endpoint de reversa SIN Postgres: token al dia,
    connect devolviendo una conn falsa y reversa_manual espiada (resultado
    fijo o excepcion)."""
    import app.api_write as api_write

    _secrets_token(tmp_path, monkeypatch)
    monkeypatch.setenv("ORBIT_DSN_ADMIN", "postgresql://fake:fake@127.0.0.1:5432/fake")
    monkeypatch.setattr(api_write, "connect", lambda dsn, **kw: _ConnFake())

    def _reversa(conn, *, tipo, **kw):
        if captura is not None:
            captura.clear()
            captura["tipo"] = tipo
            captura.update(kw)
        if error is not None:
            raise error
        return resultado

    monkeypatch.setattr(apply, "reversa_manual", _reversa)


def test_reversa_endpoints_pasando_tipo_e_identificadores(tmp_path, monkeypatch):
    """Cada endpoint despacha a reversa_manual con su tipo y su identificador
    (decision_id para bid; queue_id para pause y negative). ADV-2: el body de
    negative JAMAS acepta negative_id — el id sale del ledger, una fuente
    (regla 1); un extra en el body se ignora, no viaja al despacho."""
    captura: dict = {}
    _reversa_monkeypatcheada(
        monkeypatch, tmp_path, resultado={"tipo": "x", "confirmada": True}, captura=captura
    )
    cliente = TestClient(app)
    cabecera = {"x-orbit-token": TOKEN}

    r = cliente.post("/api/ads-optimizer/reversa/bid", json={"decision_id": 5}, headers=cabecera)
    assert r.status_code == 200
    assert captura == {"tipo": "bid", "decision_id": 5}

    r = cliente.post("/api/ads-optimizer/reversa/pause", json={"queue_id": 7}, headers=cabecera)
    assert r.status_code == 200
    assert captura == {"tipo": "pause", "queue_id": 7}

    r = cliente.post("/api/ads-optimizer/reversa/negative", json={"queue_id": 9}, headers=cabecera)
    assert r.status_code == 200
    assert captura == {"tipo": "negative", "queue_id": 9}

    # ADV-2 (regla 9): un negative_id en el body se IGNORA — contra el codigo
    # que lo reenviaba al despacho, este assert reventaba.
    r = cliente.post(
        "/api/ads-optimizer/reversa/negative",
        json={"queue_id": 9, "negative_id": "AJENO-999"},
        headers=cabecera,
    )
    assert r.status_code == 200
    assert captura == {"tipo": "negative", "queue_id": 9}


def test_reversa_endpoints_mapean_errores_409_404_422_ya_revertida(tmp_path, monkeypatch):
    """Mapeo sellado: ReversaNoAplicada -> 409, ReversaInexistente -> 404,
    NegativeIdNoResoluble -> 422, ReversaYaHecha -> 409 "ya revertida" (ADV-3);
    y la respuesta 200 lleva confirmada: bool."""
    for error, codigo, fragmento in (
        (ReversaNoAplicada("no aplicada"), 409, None),
        (ReversaInexistente("no existe"), 404, None),
        (NegativeIdNoResoluble("sin id"), 422, None),
        (ReversaYaHecha("ya revertida: decision 1"), 409, "ya revertida"),
    ):
        _reversa_monkeypatcheada(monkeypatch, tmp_path, error=error)
        resp = TestClient(app).post(
            "/api/ads-optimizer/reversa/bid",
            json={"decision_id": 1},
            headers={"x-orbit-token": TOKEN},
        )
        assert resp.status_code == codigo, f"{type(error).__name__} -> {resp.status_code}"
        if fragmento is not None:
            assert fragmento in resp.json()["detail"]

    _reversa_monkeypatcheada(
        monkeypatch, tmp_path, resultado={"tipo": "bid", "decision_id": 1, "confirmada": False}
    )
    resp = TestClient(app).post(
        "/api/ads-optimizer/reversa/bid",
        json={"decision_id": 1},
        headers={"x-orbit-token": TOKEN},
    )
    assert resp.status_code == 200
    cuerpo = resp.json()
    assert cuerpo["confirmada"] is False, (
        "confirmada false = reversa sellada como fallo en el ledger (el detalle vive ahi)"
    )


def test_reversa_sin_token_401(tmp_path, monkeypatch):
    _reversa_monkeypatcheada(monkeypatch, tmp_path, resultado={"tipo": "bid", "confirmada": True})
    resp = TestClient(app).post("/api/ads-optimizer/reversa/bid", json={"decision_id": 1})
    assert resp.status_code == 401


# ---------------------------------------------------------------------------
# INTEGRACION PG16 (skip fail-closed): DB temporal + rol LOGIN admin temporal
# ---------------------------------------------------------------------------


@contextmanager
def _db_con_rol_admin(prefijo: str, *, con_decide: bool = False):
    """DB temporal (0001+0002) + rol LOGIN temporal miembro de app_admin.

    Yields (conn_semillas, dsn_admin, dsn_lectura): la conn siembra como
    orbit_test (dueno de las tablas de la DB temporal), el dsn_admin apunta a
    la MISMA DB con el rol temporal (miembro de app_admin, como orbit_admin en
    produccion) y el dsn_lectura es el del rol de test (lectura del dashboard).
    El rol se crea con CREATEROLE de orbit_test y se suelta en el teardown
    (REVOKE + DROP ROLE).

    `con_decide` (hallazgo del test de endpoint de reversa): las REVERSAS
    insertan filas de ledger y el INSERT de apply_attempt es SOLO de
    app_decide en 0002 — el DSN de escritura necesita AMBAS membresias para
    el camino reversa. DECLARADO para 4.1 (env por servicio): las migraciones
    no se tocan aqui."""
    dsn = _test_dsn()
    db = f"{prefijo}_{socket.gethostname().lower()}_{os.getpid()}"
    rol = f"orbit_wtest_{mod_secrets.token_hex(4)}"
    password = mod_secrets.token_urlsafe(24)
    admin = psycopg.connect(dsn, autocommit=True)
    conn = None
    try:
        admin.execute(pgsql.SQL("CREATE DATABASE {}").format(pgsql.Identifier(db)))
        conn = psycopg.connect(dsn, dbname=db, autocommit=True)
        conn.execute("SET TIME ZONE 'UTC'")
        conn.execute(SQL)  # 0001: roles, esquema sellado, grants
        conn.execute(SQL2)  # 0002: cola de cortes, ledger, sellos de quota
        conn.execute(SQL3)  # 0003: ads_optimizer_goal sin DEFAULT en piso/techo
        conn.execute(SQL13)  # 0013 (BIDS 01): los ciclos reales leen la vista en TX2
        conn.execute(SQL15)  # 0015 (ORBIT 06 2.3): el peldano margen lee su vista en TX2
        conn.execute(SQL16)  # 0016: correcciones del margen de plataforma (en orden)
        conn.execute(SQL42)
        conn.execute(SQL46)  # 0046 (C.2a): la TX3 del ciclo escribe el freeze
        conn.execute(SQL40)
        conn.execute(SQL77)  # 0077 (AUTO-03 F.2): la TX3 escribe evaluacion_producto_id
        conn.execute(SQL18)  # 0018 (A4): campana_grupo_rol en TX2
        conn.execute(SQL47)  # 0047 (A4): familia en TX2
        conn.execute(SQL4)  # 0004 (A5): kind 'product_ad' en TX2
        conn.execute(SQL48)  # 0048 (A5): v_margen_familia en TX2
        # ARREGLOS 02 D + TEMPORADA 01 I: el margen lee v_ledger_cargo y
        # publica el margen vigente (costo de hoy), que el ciclo gobierna.
        conn.execute(SQL86)
        conn.execute(SQL92)
        conn.execute(SQL60)  # 0060 (M.3): base de lectura de niveles_v3 en TX2
        conn.execute(SQL44)  # 0044 (D.1): decision_sin_aplicar
        conn.execute(SQL45)  # 0045 (D.1b): CHECK nombrado
        conn.execute(SQL81)  # 0081 (M1): proteccion de venta reciente
        # TEMPORADA 01 B (0093): episodia + bid_cambiado_fuera; la vista nueva
        # viene de 0067 (campana_ajuste), que exige 0061.
        conn.execute(SQL61)
        conn.execute(SQL67)
        conn.execute(SQL93)
        conn.execute(SQL94)  # 0094 (ARREGLOS 05 A): sello de TX3 y origen del ejecutor
        conn.execute(SQL95)  # 0095 (ARREGLOS 05 B): evidencia previa del ledger
        conn.execute(SQL96)  # 0096 (ARREGLOS 05 B): historial del regreso del dueno
        conn.execute(SQL98)  # 0098 (ARREGLOS 05 E): practica vencida y efecto live conviven
        conn.execute(SQL51)  # ARREGLOS 01 J: acta de listado por plataforma
        # CREATE ROLE es utility statement: NO admite parametros posicionales
        # (revienta con syntax error en $1); la password va como sql.Literal
        # (composicion segura de psycopg, no interpolacion de strings).
        admin.execute(
            pgsql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                pgsql.Identifier(rol), pgsql.Literal(password)
            )
        )
        admin.execute(pgsql.SQL("GRANT app_admin TO {}").format(pgsql.Identifier(rol)))
        if con_decide:
            admin.execute(pgsql.SQL("GRANT app_decide TO {}").format(pgsql.Identifier(rol)))
        yield (
            conn,
            make_conninfo(dsn, dbname=db, user=rol, password=password),
            make_conninfo(dsn, dbname=db),
        )
    finally:
        if conn is not None:
            conn.close()
        admin.execute(
            pgsql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(pgsql.Identifier(db))
        )
        if con_decide:
            admin.execute(pgsql.SQL("REVOKE app_decide FROM {}").format(pgsql.Identifier(rol)))
        admin.execute(pgsql.SQL("REVOKE app_admin FROM {}").format(pgsql.Identifier(rol)))
        admin.execute(pgsql.SQL("DROP ROLE {}").format(pgsql.Identifier(rol)))
        admin.close()


def _entidad(conn, kind: str, external: str, parent=None) -> int:
    # keyword exige match_type/keyword_text por el CHECK ad_entity_keyword_coherente
    if kind == "keyword":
        return conn.execute(
            "INSERT INTO ad_entity (platform, kind, external_id, parent_id,"
            " match_type, keyword_text) VALUES ('amazon_us', %s, %s, %s, 'EXACT', %s)"
            " RETURNING id",
            (kind, external, parent, f"kw {external}"),
        ).fetchone()[0]
    return conn.execute(
        "INSERT INTO ad_entity (platform, kind, external_id, parent_id)"
        " VALUES ('amazon_us', %s, %s, %s) RETURNING id",
        (kind, external, parent),
    ).fetchone()[0]


def _semilla_veto(conn) -> dict:
    """Ciclo + campaign->ad_group->keyword + helpers de decision/cola/estados."""
    config = conn.execute(
        "INSERT INTO config_version (label, settings) VALUES ('t-veto', '{}'::jsonb) RETURNING id"
    ).fetchone()[0]
    ciclo = conn.execute(
        "INSERT INTO optimizer_cycle (mode, platform) VALUES ('live', 'amazon_us') RETURNING id"
    ).fetchone()[0]
    camp = _entidad(conn, "campaign", "7001")
    ag = _entidad(conn, "ad_group", "7101", parent=camp)
    kw = _entidad(conn, "keyword", "7201", parent=ag)
    kw2 = _entidad(conn, "keyword", "7202", parent=ag)

    def decision(kind, entidad, term=None, *, old=None, new=None, moneda=None) -> int:
        return conn.execute(
            "INSERT INTO decision (cycle_id, ad_entity_id, kind, config_version_id,"
            " data_observed_at, window_start, window_end, search_term, old_value,"
            " new_value, value_currency, inputs)"
            " VALUES (%s, %s, %s, %s, now() - interval '40 days', CURRENT_DATE - 60,"
            " CURRENT_DATE - 30, %s, %s, %s, %s, '{}'::jsonb) RETURNING id",
            (ciclo, entidad, kind, config, term, old, new, moneda),
        ).fetchone()[0]

    def encola(dec_id, entidad, kind, term=None) -> int:
        payload: object = "{}"
        if kind == "negative":
            # ARREGLOS 05 B: la fila de un negative trae el payload espejo del
            # wire (como apply_cola._payload_term); la reversa lee su identidad.
            grupo_ext, campana_ext = conn.execute(
                "SELECT g.external_id, c.external_id FROM ad_entity g"
                " JOIN ad_entity c ON c.id = g.parent_id WHERE g.id = %s",
                (entidad,),
            ).fetchone()
            payload = Json(
                {
                    "adGroupId": grupo_ext,
                    "campaignId": campana_ext,
                    "keywordText": term,
                    "matchType": "NEGATIVE_EXACT",
                    "state": "ENABLED",
                }
            )
        return conn.execute(
            "INSERT INTO apply_queue (platform, ad_entity_id, kind, search_term,"
            " decision_id, modo, estado, vence_el, request_payload)"
            " VALUES ('amazon_us', %s, %s, %s, %s, 'live', 'pending_veto',"
            " now() + interval '48 hours', %s) RETURNING id",
            (entidad, kind, term, dec_id, payload),
        ).fetchone()[0]

    def avanza(q, estado) -> None:
        sello = {
            "released": "released_at",
            "applying": "applying_at",
            "applied": "applied_at",
            "failed": "failed_at",
        }[estado]
        conn.execute(
            f"UPDATE apply_queue SET estado = %s, {sello} = now() WHERE id = %s", (estado, q)
        )

    return {
        "ciclo": ciclo,
        "ag": ag,
        "kw": kw,
        "kw2": kw2,
        "decision": decision,
        "encola": encola,
        "avanza": avanza,
    }


@_skip_db
def test_veto_sobre_pending_veto_con_actor_y_vence_el_default_30(tmp_path, monkeypatch):
    """DoD: veto sobre fila pending_veto -> 200; la fila queda vetoed con
    vetoed_by=actor y vence_el = vetoed_at + 30d (default sellado 3)."""
    with _db_con_rol_admin("orbit_w_veto1") as (conn, dsn_admin, _dsn_l):
        s = _semilla_veto(conn)
        q = s["encola"](s["decision"]("pause", s["kw"]), s["kw"], "pause")
        _secrets_token(tmp_path, monkeypatch)
        monkeypatch.setenv("ORBIT_DSN_ADMIN", dsn_admin)

        resp = TestClient(app).post(
            "/api/ads-optimizer/veto",
            json={"queue_id": q, "actor": "dueno"},
            headers={"x-orbit-token": TOKEN},
        )
        assert resp.status_code == 200, resp.text
        cuerpo = resp.json()
        assert cuerpo["estado"] == "vetoed"
        assert cuerpo["vetoed_by"] == "dueno"
        fila = conn.execute(
            "SELECT estado, vetoed_by, vence_el - vetoed_at FROM apply_queue WHERE id = %s", (q,)
        ).fetchone()
        assert fila[0] == "vetoed"
        assert fila[1] == "dueno"
        # now() es estable dentro de la sentencia: la diferencia es EXACTA.
        assert fila[2] == dt.timedelta(days=30), "el default del veto durable es 30d (sellado 3)"


@_skip_db
def test_veto_dias_editable_se_distingue_del_default(tmp_path, monkeypatch):
    """DoD: dias editable al vetar: 7 produce un vence_el distinguible del
    default 30 (mismo reloj de now() dentro de la sentencia)."""
    with _db_con_rol_admin("orbit_w_veto2") as (conn, dsn_admin, _dsn_l):
        s = _semilla_veto(conn)
        q1 = s["encola"](s["decision"]("pause", s["kw"]), s["kw"], "pause")
        q2 = s["encola"](
            s["decision"]("negative", s["ag"], term="zapato blanco"),
            s["ag"],
            "negative",
            "zapato blanco",
        )
        _secrets_token(tmp_path, monkeypatch)
        monkeypatch.setenv("ORBIT_DSN_ADMIN", dsn_admin)
        cliente = TestClient(app)

        r1 = cliente.post(
            "/api/ads-optimizer/veto",
            json={"queue_id": q1, "actor": "dueno", "dias": 7},
            headers={"x-orbit-token": TOKEN},
        )
        r2 = cliente.post(
            "/api/ads-optimizer/veto",
            json={"queue_id": q2, "actor": "dueno"},
            headers={"x-orbit-token": TOKEN},
        )
        assert r1.status_code == 200 and r2.status_code == 200, (r1.text, r2.text)
        delta7 = dt.datetime.fromisoformat(r1.json()["vence_el"]) - dt.datetime.fromisoformat(
            r1.json()["vetoed_at"]
        )
        delta30 = dt.datetime.fromisoformat(r2.json()["vence_el"]) - dt.datetime.fromisoformat(
            r2.json()["vetoed_at"]
        )
        assert delta7 == dt.timedelta(days=7)
        assert delta30 == dt.timedelta(days=30)


@_skip_db
def test_veto_sobre_released_tambien_procede(tmp_path, monkeypatch):
    """DoD: released sigue vetable (espera quota FIFO, r2 grok)."""
    with _db_con_rol_admin("orbit_w_veto3") as (conn, dsn_admin, _dsn_l):
        s = _semilla_veto(conn)
        q = s["encola"](s["decision"]("pause", s["kw"]), s["kw"], "pause")
        s["avanza"](q, "released")
        _secrets_token(tmp_path, monkeypatch)
        monkeypatch.setenv("ORBIT_DSN_ADMIN", dsn_admin)

        resp = TestClient(app).post(
            "/api/ads-optimizer/veto",
            json={"queue_id": q, "actor": "dueno"},
            headers={"x-orbit-token": TOKEN},
        )
        assert resp.status_code == 200
        assert resp.json()["estado"] == "vetoed"


@_skip_db
def test_veto_sobre_applying_409_en_vuelo(tmp_path, monkeypatch):
    """DoD: applying es punto de no retorno (sellado 4): 409 con el mensaje
    de en vuelo, jamas un veto silencioso."""
    with _db_con_rol_admin("orbit_w_veto4") as (conn, dsn_admin, _dsn_l):
        s = _semilla_veto(conn)
        q = s["encola"](s["decision"]("pause", s["kw"]), s["kw"], "pause")
        s["avanza"](q, "released")
        s["avanza"](q, "applying")
        _secrets_token(tmp_path, monkeypatch)
        monkeypatch.setenv("ORBIT_DSN_ADMIN", dsn_admin)

        resp = TestClient(app).post(
            "/api/ads-optimizer/veto",
            json={"queue_id": q, "actor": "dueno"},
            headers={"x-orbit-token": TOKEN},
        )
        assert resp.status_code == 409
        assert "en vuelo" in resp.json()["detail"]
        estado = conn.execute("SELECT estado FROM apply_queue WHERE id = %s", (q,)).fetchone()[0]
        assert estado == "applying", "el veto rechazado no toca la fila"


@_skip_db
def test_veto_sobre_terminal_409_e_inexistente_404(tmp_path, monkeypatch):
    with _db_con_rol_admin("orbit_w_veto5") as (conn, dsn_admin, _dsn_l):
        s = _semilla_veto(conn)
        q = s["encola"](s["decision"]("pause", s["kw"]), s["kw"], "pause")
        for estado in ("released", "applying", "applied"):
            s["avanza"](q, estado)  # applied es terminal
        _secrets_token(tmp_path, monkeypatch)
        monkeypatch.setenv("ORBIT_DSN_ADMIN", dsn_admin)
        cliente = TestClient(app)
        cabecera = {"x-orbit-token": TOKEN}

        resp = cliente.post(
            "/api/ads-optimizer/veto", json={"queue_id": q, "actor": "dueno"}, headers=cabecera
        )
        assert resp.status_code == 409
        assert "terminal" in resp.json()["detail"]

        resp = cliente.post(
            "/api/ads-optimizer/veto", json={"queue_id": 99999, "actor": "dueno"}, headers=cabecera
        )
        assert resp.status_code == 404


def _practica_vencida(conn, kw: int, decision_id: int, *, vence: str = "-1 hour") -> int:
    """Practica shadow vencida de una clave (la que 0098 deja de bloquear)."""
    return conn.execute(
        "INSERT INTO apply_queue (platform, ad_entity_id, kind, search_term, decision_id,"
        " modo, estado, vence_el, request_payload)"
        f" VALUES ('amazon_us', %s, 'pause', NULL, %s, 'shadow', 'pending_veto',"
        f" now() + interval '{vence}', '{{}}'::jsonb) RETURNING id",
        (kw, decision_id),
    ).fetchone()[0]


def _decision_en_ciclo_nuevo(conn, kw: int) -> int:
    """Decision de pausa en su propio ciclo: `decision` es unica por
    (cycle_id, ad_entity_id) y la practica necesita una decision distinta de la
    del corte real."""
    config = conn.execute("SELECT id FROM config_version ORDER BY id DESC LIMIT 1").fetchone()[0]
    ciclo = conn.execute(
        "INSERT INTO optimizer_cycle (mode, platform) VALUES ('live', 'amazon_us') RETURNING id"
    ).fetchone()[0]
    return conn.execute(
        "INSERT INTO decision (cycle_id, ad_entity_id, kind, config_version_id,"
        " data_observed_at, window_start, window_end, inputs)"
        " VALUES (%s, %s, 'pause', %s, now() - interval '40 days', CURRENT_DATE - 60,"
        " CURRENT_DATE - 30, '{}'::jsonb) RETURNING id",
        (ciclo, kw, config),
    ).fetchone()[0]


@_skip_db
def test_arreglos05_e_veto_de_practica_detiene_el_corte_real_de_la_clave(tmp_path, monkeypatch):
    """Devin P1: tras 0098 una practica vencida y un corte real conviven. Vetar
    la PRACTICA debe vetar el corte real de la misma clave y el barrido no debe
    enviar la mutacion."""
    from app.apply_cola import libera_vencidos

    with _db_con_rol_admin("orbit_w_e_veto_clave") as (conn, dsn_admin, _dsn_l):
        s = _semilla_veto(conn)
        q_sh = _practica_vencida(conn, s["kw"], _decision_en_ciclo_nuevo(conn, s["kw"]))
        q_live = s["encola"](s["decision"]("pause", s["kw"]), s["kw"], "pause")
        s["avanza"](q_live, "released")
        _secrets_token(tmp_path, monkeypatch)
        monkeypatch.setenv("ORBIT_DSN_ADMIN", dsn_admin)

        resp = TestClient(app).post(
            "/api/ads-optimizer/veto",
            json={"queue_id": q_sh, "actor": "dueno"},
            headers={"x-orbit-token": TOKEN},
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["estado"] == "vetoed"

        filas = conn.execute(
            "SELECT id, estado, vence_el > now() FROM apply_queue ORDER BY id"
        ).fetchall()
        assert {f[0] for f in filas} == {q_sh, q_live}
        assert all(f[1] == "vetoed" and f[2] for f in filas), (
            "la practica y el corte real quedan vetados y el bloqueo sigue vigente"
        )
        assert set(resp.json()["filas_vetadas"]) == {q_sh, q_live}
        res = libera_vencidos(conn, "amazon_us", ahora=dt.datetime.now(dt.UTC), aplicador=object())
        assert res.aplicadas == 0 and res.liberadas == 0, (
            "el corte real vetado no vuelve a salir en el barrido"
        )


@_skip_db
def test_arreglos05_e_veto_con_corte_equivalente_en_vuelo_409_sin_tocar(tmp_path, monkeypatch):
    """Devin P1: si el corte real equivalente ya esta `applying` (punto de no
    retorno), vetar la practica es 409 y no toca ninguna fila."""
    with _db_con_rol_admin("orbit_w_e_veto_vuelo") as (conn, dsn_admin, _dsn_l):
        s = _semilla_veto(conn)
        q_sh = _practica_vencida(conn, s["kw"], _decision_en_ciclo_nuevo(conn, s["kw"]))
        q_live = s["encola"](s["decision"]("pause", s["kw"]), s["kw"], "pause")
        s["avanza"](q_live, "released")
        s["avanza"](q_live, "applying")
        _secrets_token(tmp_path, monkeypatch)
        monkeypatch.setenv("ORBIT_DSN_ADMIN", dsn_admin)

        resp = TestClient(app).post(
            "/api/ads-optimizer/veto",
            json={"queue_id": q_sh, "actor": "dueno"},
            headers={"x-orbit-token": TOKEN},
        )
        assert resp.status_code == 409
        assert "en vuelo" in resp.json()["detail"]
        estados = dict(conn.execute("SELECT id, estado FROM apply_queue ORDER BY id").fetchall())
        assert estados == {q_sh: "pending_veto", q_live: "applying"}, (
            "el veto rechazado no toca ni la practica ni el corte en vuelo"
        )


@_skip_db
def test_arreglos05_e_veto_bloquea_el_alta_de_una_decision_calculada_antes(tmp_path, monkeypatch):
    """Astra P1 ronda 2: una decision calculada ANTES del veto no puede entrar
    en la cola despues de confirmado; el candado asesor serializa veto y alta y
    el trigger de 0098 comprueba el veto vigente al INSERTAR."""
    from app import apply_cola
    from app.apply_cola import encola_cortes

    with _db_con_rol_admin("orbit_w_e_veto_alta") as (conn, dsn_admin, _dsn_l):
        s = _semilla_veto(conn)
        q_sh = _practica_vencida(conn, s["kw"], _decision_en_ciclo_nuevo(conn, s["kw"]))
        # Decision calculada ANTES del veto, en su ciclo, todavia sin encolar.
        config = conn.execute("SELECT id FROM config_version ORDER BY id DESC LIMIT 1").fetchone()[
            0
        ]
        ciclo = conn.execute(
            "INSERT INTO optimizer_cycle (mode, platform) VALUES ('live', 'amazon_us') RETURNING id"
        ).fetchone()[0]
        dec = conn.execute(
            "INSERT INTO decision (cycle_id, ad_entity_id, kind, config_version_id,"
            " data_observed_at, window_start, window_end, inputs)"
            " VALUES (%s, %s, 'pause', %s, now() - interval '40 days', CURRENT_DATE - 60,"
            " CURRENT_DATE - 30, '{}'::jsonb) RETURNING id",
            (ciclo, s["kw"], config),
        ).fetchone()[0]
        _secrets_token(tmp_path, monkeypatch)
        monkeypatch.setenv("ORBIT_DSN_ADMIN", dsn_admin)

        resp = TestClient(app).post(
            "/api/ads-optimizer/veto",
            json={"queue_id": q_sh, "actor": "dueno"},
            headers={"x-orbit-token": TOKEN},
        )
        assert resp.status_code == 200, resp.text

        # El encolado de la decision ya calculada ocurre DESPUES del veto.
        monkeypatch.setattr(apply_cola, "_modo_efectivo_corte", lambda *_a, **_k: "live")
        resumen = encola_cortes(
            conn, object(), ciclo, modo_envelope="live", ahora=dt.datetime.now(dt.UTC)
        )

        assert resumen.encoladas_live == 0, "el veto vigente bloquea el alta"
        assert len(resumen.choques) == 1
        assert (
            conn.execute(
                "SELECT count(*) FROM apply_queue WHERE decision_id = %s", (dec,)
            ).fetchone()[0]
            == 0
        ), "la decision calculada antes del veto no entra a la cola"
        assert conn.execute(
            "SELECT motivo FROM decision_sin_aplicar WHERE decision_id = %s", (dec,)
        ).fetchone() == ("choque_clave",), "el alta bloqueada queda registrada"


# ---------------------------------------------------------------------------
# INTEGRACION: pantalla de cortes (endpoint GET del dashboard + pagina /cortes)
# ---------------------------------------------------------------------------


@_skip_db
def test_cortes_dashboard_y_pantalla_con_xss(tmp_path, monkeypatch):
    """DoD UI: GET /api/dashboard/cortes devuelve SOLO pending_veto/released
    ordenadas por vence_el; la pagina /cortes renderiza con data-pantalla y el
    search_term (`<script>...`, el vector XSS real) queda ESCAPADO (regla 9)."""
    with _db_con_rol_admin("orbit_w_cortes") as (conn, dsn_admin, dsn_lectura):
        s = _semilla_veto(conn)
        payload = '<script>alert("xss")</script>'
        q1 = s["encola"](
            s["decision"]("negative", s["ag"], term=payload), s["ag"], "negative", payload
        )
        q2 = s["encola"](s["decision"]("pause", s["kw"]), s["kw"], "pause")
        s["avanza"](q2, "released")
        q3 = s["encola"](
            s["decision"]("negative", s["ag"], term="otro"), s["ag"], "negative", "otro"
        )
        for estado in ("released", "applying", "applied"):
            s["avanza"](q3, estado)  # terminal: JAMAS aparece

        monkeypatch.setenv("ORBIT_DSN_READ", dsn_lectura)
        cliente = TestClient(app)

        r = cliente.get("/api/dashboard/cortes")
        assert r.status_code == 200, r.text
        items = r.json()["items"]
        assert [i["id"] for i in items] == [q1, q2], "orden por vence_el, sin terminales"
        fila_xss = items[0]
        assert fila_xss["search_term"] == payload
        assert fila_xss["estado"] == "pending_veto"
        assert fila_xss["external_id"] == "7101"
        assert fila_xss["familia"] == "term_cut"
        assert fila_xss["decision_id"] is not None
        assert all(i["estado"] in ("pending_veto", "released") for i in items)

        html = cliente.get("/cortes").text
        assert 'data-pantalla="cortes"' in html
        assert payload not in html, "el search_term crudo JAMAS viaja al navegador"
        assert "&lt;script&gt;" in html


# ---------------------------------------------------------------------------
# INTEGRACION: reversa_manual (PG + MockTransport, cero HTTP vivo)
# ---------------------------------------------------------------------------

PERFIL_US_RAW = {
    "profileId": 404040,
    "countryCode": "US",
    "currencyCode": "USD",
    "accountInfo": {"type": "seller", "name": "Test US", "validPaymentMethod": True},
}


def _handler_reversas(negativos_vivos: tuple[dict, ...] = ()):
    """Amazon mock del camino completo de reversa_manual con el shape REAL
    del probe 2.5: LWA + /v2/profiles (perfil US aceptado: MISMA resolucion
    del ciclo) + PUT envuelto en el contenedor del recurso (bid NUMERO) +
    readback por POST /list (el GET directo de entidad responde 403) +
    delete v3 POST /sp/negativeKeywords/delete con filtro de ids.

    ARREGLOS 05 B: la reversa del negative relee su lista antes del DELETE;
    `negativos_vivos` es lo que Amazon tiene y el delete lo archiva."""
    vistos: list[httpx.Request] = []
    remoto: dict[str, object] = {}
    negativos: list[dict] = [dict(x) for x in negativos_vivos]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.amazon.com":
            return httpx.Response(200, json={"access_token": "fake-access-1", "expires_in": 3600})
        vistos.append(request)
        path, metodo = request.url.path, request.method
        if metodo == "GET" and path == "/v2/profiles":
            return httpx.Response(200, json=[PERFIL_US_RAW])
        body = json.loads(request.content) if request.content else {}
        if metodo == "POST" and path == "/sp/negativeKeywords/list":
            dentro = {str(x) for x in (body.get("adGroupIdFilter") or {}).get("include", [])}
            filas = [x for x in negativos if not dentro or str(x["adGroupId"]) in dentro]
            return httpx.Response(200, json={"negativeKeywords": filas, "totalResults": len(filas)})
        if metodo == "POST" and path.endswith("/list"):
            contenedor, campo = (
                ("targetingClauses", "targetId")
                if path == "/sp/targets/list"
                else ("keywords", "keywordId")
            )
            filas = []
            for ext, val in remoto.items():
                if isinstance(val, dict) and "bid" in val:
                    filas.append({campo: ext, "bid": val["bid"], "state": "ENABLED"})
                else:
                    filas.append({campo: ext, "state": val})
            return httpx.Response(200, json={contenedor: filas, "totalResults": len(filas)})
        if metodo == "PUT":
            obj = body["keywords"][0] if "keywords" in body else body["targetingClauses"][0]
            ext = str(obj.get("keywordId") or obj.get("targetId"))
            if "state" in obj:
                # El REQUEST ya viaja UPPER (sello 2026-08-27): mapa identidad.
                remoto[ext] = {"PAUSED": "PAUSED", "ENABLED": "ENABLED"}.get(
                    obj["state"], obj["state"]
                )
            else:
                remoto[ext] = {"bid": obj["bid"]}
            return httpx.Response(207, json={"ack": obj})
        if metodo == "POST" and path == "/sp/negativeKeywords/delete":
            nid = (body.get("negativeKeywordIdFilter") or {}).get("include", [None])[0]
            for negativo in negativos:
                if str(negativo["keywordId"]) == str(nid):
                    negativo["state"] = "ARCHIVED"
            return httpx.Response(
                207,
                json={
                    "negativeKeywords": {
                        "error": [],
                        "success": [{"index": 0, "negativeKeywordId": nid}],
                    }
                },
            )
        raise AssertionError(f"request inesperado: {metodo} {path}")

    return handler, vistos, remoto


def _creds_fake(monkeypatch) -> None:
    creds = AdsCredentials(
        client_id="fake-client-id",
        client_secret="fake-client-secret",
        refresh_token="fake-refresh-token",
    )
    monkeypatch.setattr(
        AdsCredentials, "from_secrets_dir", classmethod(lambda cls, *a, **kw: creds)
    )


def _mutaciones(vistos: list[httpx.Request]) -> list[httpx.Request]:
    """HTTP de mutacion: PUT y POST /delete. El POST /list es readback."""
    return [
        r
        for r in vistos
        if r.method == "PUT" or (r.method == "POST" and r.url.path.endswith("/delete"))
    ]


def _obj_de_put(request: httpx.Request) -> dict:
    """Unica entrada del contenedor del recurso (shape real probe 2.5)."""
    body = json.loads(request.content)
    return body.get("keywords", body.get("targetingClauses"))[0]


@_skip_db
def test_reversa_manual_pause_sobre_fila_applied(tmp_path, monkeypatch):
    """Fila applied -> reversa_manual(tipo=pause) resuelve perfil por /v2/profiles
    (camino del ciclo), hace el HTTP de resume y devuelve confirmada True; el
    ledger queda con fila reversa EXENTA de quota (sellado 12)."""
    with _db_con_rol_admin("orbit_w_rev1") as (conn, dsn_admin, _dsn_l):
        s = _semilla_veto(conn)
        dec = s["decision"]("pause", s["kw"])
        q = s["encola"](dec, s["kw"], "pause")
        for estado in ("released", "applying", "applied"):
            s["avanza"](q, estado)
        handler, vistos, _remoto = _handler_reversas()
        _creds_fake(monkeypatch)

        resultado = apply.reversa_manual(
            conn, tipo="pause", queue_id=q, transport=httpx.MockTransport(handler)
        )

        assert resultado == {"tipo": "pause", "queue_id": q, "confirmada": True}
        puts = [r for r in _mutaciones(vistos) if r.method == "PUT"]
        assert [_obj_de_put(p) for p in puts] == [{"keywordId": "7201", "state": "ENABLED"}]
        ledger = conn.execute(
            "SELECT tipo, quota_cobrada, resultado FROM apply_attempt WHERE decision_id = %s",
            (dec,),
        ).fetchall()
        assert ledger == [("reversa", False, "ok")], "reversa exenta de quota (sellado 12)"
        # una reversa NO limpia el cooldown ni re-escribe el resumen (sellado 12)
        resumen = conn.execute(
            "SELECT count(*) FROM decision_application WHERE decision_id = %s", (dec,)
        ).fetchone()[0]
        assert resumen == 0


@_skip_db
def test_reversa_manual_pause_fila_no_applied_revienta(tmp_path, monkeypatch):
    with _db_con_rol_admin("orbit_w_rev2") as (conn, dsn_admin, _dsn_l):
        s = _semilla_veto(conn)
        dec = s["decision"]("pause", s["kw"])
        q = s["encola"](dec, s["kw"], "pause")  # sigue pending_veto
        handler, _v, _r = _handler_reversas()
        _creds_fake(monkeypatch)

        with pytest.raises(ReversaNoAplicada):
            apply.reversa_manual(
                conn, tipo="pause", queue_id=q, transport=httpx.MockTransport(handler)
            )


@_skip_db
def test_reversa_manual_bid_confirmada_y_no_aplicada(tmp_path, monkeypatch):
    """tipo=bid: exige decision_application.applied_cycle_id; con el resumen
    sellado hace el PUT con old_value y el readback confirma."""
    with _db_con_rol_admin("orbit_w_rev3") as (conn, dsn_admin, _dsn_l):
        s = _semilla_veto(conn)
        dec1 = s["decision"]("bid", s["kw"], old=1.00, new=0.88, moneda="USD")
        # segunda keyword: el schema sella UNA decision por entidad y ciclo
        dec2 = s["decision"]("bid", s["kw2"], old=1.00, new=0.77, moneda="USD")
        # dec1 confirmada aplicada; dec2 sin resumen
        conn.execute(
            "INSERT INTO decision_application (decision_id, confirmed_at, platform_ack,"
            " verify_ok, applied_cycle_id) VALUES (%s, now(), %s, true, %s)",
            (dec1, Json({"ok": True}), s["ciclo"]),
        )
        handler, vistos, remoto = _handler_reversas()
        _creds_fake(monkeypatch)
        # ARREGLOS 05 B: la reversa relee la hoja antes del PUT; Amazon tiene
        # el bid que Orbit aplico.
        remoto["7201"] = {"bid": 0.88}

        resultado = apply.reversa_manual(
            conn, tipo="bid", decision_id=dec1, transport=httpx.MockTransport(handler)
        )
        assert resultado == {"tipo": "bid", "decision_id": dec1, "confirmada": True}
        puts = [r for r in _mutaciones(vistos) if r.method == "PUT"]
        assert [_obj_de_put(p) for p in puts] == [{"keywordId": "7201", "bid": 1.0}]

        with pytest.raises(ReversaNoAplicada):
            apply.reversa_manual(
                conn, tipo="bid", decision_id=dec2, transport=httpx.MockTransport(handler)
            )


@_skip_db
def test_reversa_manual_negative_resuelve_id_del_ledger(tmp_path, monkeypatch):
    """negative_id None -> se resuelve del ULTIMO intento normal resultado ok
    del ledger, parseando el ack con el MISMO helper del camino de apply_cola."""
    with _db_con_rol_admin("orbit_w_rev4") as (conn, dsn_admin, _dsn_l):
        s = _semilla_veto(conn)
        dec = s["decision"]("negative", s["ag"], term="zapato blanco")
        q = s["encola"](dec, s["ag"], "negative", "zapato blanco")
        for estado in ("released", "applying", "applied"):
            s["avanza"](q, estado)
        conn.execute(
            "INSERT INTO apply_attempt (decision_id, seq, tipo, request_payload, quota_cobrada,"
            " ack, resultado, finished_at)"
            " VALUES (%s, 1, 'normal', '{}'::jsonb, true, %s, 'ok', now())",
            (dec, Json({"negativeKeywordId": "n-77"})),
        )
        # ARREGLOS 05 B: la reversa relee antes del DELETE; el negativo propio
        # vive en Amazon con la identidad de su fila de cola.
        payload = apply_cola_ejecuta.fila_cola(conn, q).request_payload
        handler, vistos, _r = _handler_reversas(({**payload, "keywordId": "n-77"},))
        _creds_fake(monkeypatch)

        resultado = apply.reversa_manual(
            conn, tipo="negative", queue_id=q, transport=httpx.MockTransport(handler)
        )

        assert resultado["confirmada"] is True
        assert resultado["negative_id"] == "n-77"
        deletes = [r for r in _mutaciones(vistos) if r.url.path.endswith("/delete")]
        assert [json.loads(d.content) for d in deletes] == [
            {"negativeKeywordIdFilter": {"include": ["n-77"]}}
        ]


@_skip_db
def test_reversa_manual_negative_sin_ack_resoluble(tmp_path, monkeypatch):
    """Sin intento ok con ack legible -> NegativeIdNoResoluble (regla 3: el id
    jamas se inventa; el endpoint lo mapea a 422)."""
    with _db_con_rol_admin("orbit_w_rev5") as (conn, dsn_admin, _dsn_l):
        s = _semilla_veto(conn)
        dec = s["decision"]("negative", s["ag"], term="zapato blanco")
        q = s["encola"](dec, s["ag"], "negative", "zapato blanco")
        for estado in ("released", "applying", "applied"):
            s["avanza"](q, estado)
        # ledger SIN filas: nada de donde resolver el id
        handler, _v, _r = _handler_reversas()
        _creds_fake(monkeypatch)

        with pytest.raises(NegativeIdNoResoluble):
            apply.reversa_manual(
                conn, tipo="negative", queue_id=q, transport=httpx.MockTransport(handler)
            )


@_skip_db
def test_reversa_manual_fila_o_decision_inexistente(tmp_path, monkeypatch):
    with _db_con_rol_admin("orbit_w_rev6") as (conn, dsn_admin, _dsn_l):
        handler, _v, _r = _handler_reversas()
        _creds_fake(monkeypatch)
        with pytest.raises(ReversaInexistente):
            apply.reversa_manual(
                conn, tipo="pause", queue_id=99999, transport=httpx.MockTransport(handler)
            )
        with pytest.raises(ReversaInexistente):
            apply.reversa_manual(
                conn, tipo="bid", decision_id=99999, transport=httpx.MockTransport(handler)
            )


# ---------------------------------------------------------------------------
# ADV-2/ADV-3 (cross-review de la task): el id del DELETE es del ledger y una
# reversa es UNA por decision — ambos demostrados fallando contra el codigo
# que aceptaba negative_id del body / repetia la reversa sin tope.
# ---------------------------------------------------------------------------


@_skip_db
def test_reversa_negative_por_endpoint_borra_el_id_del_ledger_no_el_del_body(tmp_path, monkeypatch):
    """ADV-2: el negative_id del body viajaba VERBATIM al DELETE de Amazon —
    permitia borrar un negativo AJENO con un id a mano. Tras el fix el body ya
    no acepta negative_id (pydantic ignora extras): el DELETE sale SIEMPRE del
    ack del ledger de ESA fila (regla 1, una fuente)."""
    with _db_con_rol_admin("orbit_w_adv2", con_decide=True) as (conn, dsn_admin, _dsn_l):
        s = _semilla_veto(conn)
        dec = s["decision"]("negative", s["ag"], term="zapato blanco")
        q = s["encola"](dec, s["ag"], "negative", "zapato blanco")
        for estado in ("released", "applying", "applied"):
            s["avanza"](q, estado)
        conn.execute(
            "INSERT INTO apply_attempt (decision_id, seq, tipo, request_payload, quota_cobrada,"
            " ack, resultado, finished_at)"
            " VALUES (%s, 1, 'normal', '{}'::jsonb, true, %s, 'ok', now())",
            (dec, Json({"negativeKeywordId": "n-propio-123"})),
        )
        # ARREGLOS 05 B: la reversa relee antes del DELETE; el negativo propio
        # vive en Amazon con la identidad de su fila de cola.
        payload = apply_cola_ejecuta.fila_cola(conn, q).request_payload
        handler, vistos, _r = _handler_reversas(({**payload, "keywordId": "n-propio-123"},))
        # El endpoint NO recibe transport (produccion): la puerta de mock del
        # camino REAL es la construccion del cliente (_cliente_reversa).
        from app.ads.write import AdsWriteClient

        creds = AdsCredentials(
            client_id="fake-client-id",
            client_secret="fake-client-secret",
            refresh_token="fake-refresh-token",
        )

        def _cliente_mock(platform, *, transport):
            return AdsWriteClient(
                creds,
                platform=platform,
                profile_id=PERFIL_US_RAW["profileId"],
                modo_confirmado="live",
                transport=httpx.MockTransport(handler),
                sleep=lambda seconds: None,
            )

        monkeypatch.setattr(apply, "_cliente_reversa", _cliente_mock)
        _secrets_token(tmp_path, monkeypatch)
        monkeypatch.setenv("ORBIT_DSN_ADMIN", dsn_admin)

        resp = TestClient(app).post(
            "/api/ads-optimizer/reversa/negative",
            json={"queue_id": q, "negative_id": "AJENO-999"},
            headers={"x-orbit-token": TOKEN},
        )

        assert resp.status_code == 200, resp.text
        deletes = [r for r in _mutaciones(vistos) if r.url.path.endswith("/delete")]
        assert [json.loads(d.content) for d in deletes] == [
            {"negativeKeywordIdFilter": {"include": ["n-propio-123"]}}
        ], "el id del DELETE es SIEMPRE el del ledger de ESA fila, jamas el del body"
        assert resp.json()["negative_id"] == "n-propio-123"


@_skip_db
def test_reversa_manual_no_repite_una_reversa_confirmada(tmp_path, monkeypatch):
    """ADV-3: la fila queda 'applied' y las reversas estan exentas de quota y
    del tope-3 — nada impedia llamar /reversa/* en loop con HTTP real
    ilimitado. Tras el fix, una reversa confirmada (tipo 'reversa' resultado
    'ok') bloquea la segunda llamada con ReversaYaHecha ANTES de despachar
    HTTP (regla 7: una reversa es UNA por decision)."""
    with _db_con_rol_admin("orbit_w_adv3") as (conn, dsn_admin, _dsn_l):
        s = _semilla_veto(conn)
        dec = s["decision"]("pause", s["kw"])
        q = s["encola"](dec, s["kw"], "pause")
        for estado in ("released", "applying", "applied"):
            s["avanza"](q, estado)
        handler, vistos, _r = _handler_reversas()
        _creds_fake(monkeypatch)
        transport = httpx.MockTransport(handler)

        primera = apply.reversa_manual(conn, tipo="pause", queue_id=q, transport=transport)
        assert primera["confirmada"] is True

        with pytest.raises(ReversaYaHecha, match="ya revertida"):
            apply.reversa_manual(conn, tipo="pause", queue_id=q, transport=transport)

        puts = [r for r in _mutaciones(vistos) if r.method == "PUT"]
        assert len(puts) == 1, "la segunda llamada NO despacha un segundo HTTP"


@_skip_db
def test_reversa_manual_reversa_fallida_puede_reintentarse(tmp_path, monkeypatch):
    """La cara complementaria del ADV-3: solo una reversa CONFIRMADA (resultado
    'ok') bloquea — una reversa sellada como fallo se puede reintentar (el
    candado no sobre-bloquea el camino de recuperacion)."""
    with _db_con_rol_admin("orbit_w_adv3b") as (conn, dsn_admin, _dsn_l):
        s = _semilla_veto(conn)
        dec = s["decision"]("pause", s["kw"])
        q = s["encola"](dec, s["kw"], "pause")
        for estado in ("released", "applying", "applied"):
            s["avanza"](q, estado)
        # una reversa previa que FALLO (divergencia de readback): sello no-ok
        conn.execute(
            "INSERT INTO apply_attempt (decision_id, seq, tipo, request_payload, quota_cobrada,"
            " ack, resultado, finished_at)"
            " VALUES (%s, 1, 'reversa', '{}'::jsonb, false, NULL,"
            " 'fallo:readback_sin_estado', now())",
            (dec,),
        )
        handler, vistos, _r = _handler_reversas()
        _creds_fake(monkeypatch)

        resultado = apply.reversa_manual(
            conn, tipo="pause", queue_id=q, transport=httpx.MockTransport(handler)
        )

        assert resultado["confirmada"] is True, "la reversa fallida NO bloquea el reintento"
        puts = [r for r in _mutaciones(vistos) if r.method == "PUT"]
        assert len(puts) == 1


# ---------------------------------------------------------------------------
# M.5: rutas del regreso del dueno (unit: conn falsa + apply espiado)
# ---------------------------------------------------------------------------


def _regreso_monkeypatcheado(monkeypatch, tmp_path, *, resultado=None, error=None, captura=None):
    """Entorno del endpoint de regreso SIN Postgres: token al dia, connect
    con conn falsa y regreso_del_dueno / regreso_del_dueno_todas espiados."""
    import app.api_write as api_write

    _secrets_token(tmp_path, monkeypatch)
    monkeypatch.setenv("ORBIT_DSN_ADMIN", "postgresql://fake:fake@127.0.0.1:5432/fake")
    monkeypatch.setattr(api_write, "connect", lambda dsn, **kw: _ConnFake())

    def _uno(conn, *, hoja_id, actor, **kw):
        if captura is not None:
            captura.clear()
            captura.update({"hoja_id": hoja_id, "actor": actor})
        if error is not None:
            raise error
        return resultado

    def _todas(conn, *, plataforma, confirmacion, actor, **kw):
        if captura is not None:
            captura.clear()
            captura.update({"plataforma": plataforma, "confirmacion": confirmacion, "actor": actor})
        if error is not None:
            raise error
        return resultado

    monkeypatch.setattr(apply_regreso_dueno, "regreso_del_dueno", _uno)
    monkeypatch.setattr(apply_regreso_dueno, "regreso_del_dueno_todas", _todas)


def _hecho_m5(hoja_id=11, sello=None):
    from decimal import Decimal

    return apply_regreso_dueno.RegresoHecho(
        hoja_id=hoja_id,
        bid_antes=Decimal("3.73"),
        bid_ahora=Decimal("9.74"),
        moneda="MXN",
        decision_revertida_id=77,
        actor="dueno",
        regreso_confirmado_at=sello,
    )


def test_regresar_endpoints_despachan_con_sus_parametros(tmp_path, monkeypatch):
    """/bid/regresar despacha hoja_id y actor; /bid/regresar-todas despacha
    plataforma, confirmacion y actor."""
    captura: dict = {}
    _regreso_monkeypatcheado(monkeypatch, tmp_path, resultado=_hecho_m5(), captura=captura)
    cliente = TestClient(app)
    cabecera = {"x-orbit-token": TOKEN}

    r = cliente.post(
        "/api/ads-optimizer/bid/regresar", json={"hoja_id": 11, "actor": "dueno"}, headers=cabecera
    )
    assert r.status_code == 200
    assert captura == {"hoja_id": 11, "actor": "dueno"}
    assert r.json()["bid_ahora"] == "9.74"

    _regreso_monkeypatcheado(monkeypatch, tmp_path, resultado=(_hecho_m5(),), captura=captura)
    r = cliente.post(
        "/api/ads-optimizer/bid/regresar-todas",
        json={"plataforma": "amazon_mx", "confirmacion": "REGRESAR 1 KEYWORDS", "actor": "dueno"},
        headers=cabecera,
    )
    assert r.status_code == 200
    assert captura == {
        "plataforma": "amazon_mx",
        "confirmacion": "REGRESAR 1 KEYWORDS",
        "actor": "dueno",
    }


def test_regresar_endpoints_mapean_errores(tmp_path, monkeypatch):
    """SinRachaDeRecortes, ReversaYaHecha y VigentePorEncima -> 409 en
    /bid/regresar; ConfirmacionDesactualizada -> 409 en /bid/regresar-todas;
    RegresoNoConfirmado -> 502; actor vacio (ValueError) -> 422."""
    casos = (
        (
            "/api/ads-optimizer/bid/regresar",
            {"hoja_id": 11, "actor": "dueno"},
            apply_regreso_dueno.SinRachaDeRecortes("sin racha"),
            409,
        ),
        (
            "/api/ads-optimizer/bid/regresar",
            {"hoja_id": 11, "actor": "dueno"},
            ReversaYaHecha(7),
            409,
        ),
        (
            "/api/ads-optimizer/bid/regresar",
            {"hoja_id": 11, "actor": "dueno"},
            apply_regreso_dueno.VigentePorEncima("vigente 12 por encima del destino 10"),
            409,
        ),
        (
            "/api/ads-optimizer/bid/regresar-todas",
            {"plataforma": "amazon_mx", "confirmacion": "REGRESAR 5 KEYWORDS", "actor": "dueno"},
            apply_regreso_dueno.ConfirmacionDesactualizada("esperaba 'REGRESAR 6 KEYWORDS'"),
            409,
        ),
        (
            "/api/ads-optimizer/bid/regresar",
            {"hoja_id": 11, "actor": "dueno"},
            apply_regreso_dueno.RegresoNoConfirmado("sin confirmar: fallo http 500"),
            502,
        ),
        (
            "/api/ads-optimizer/bid/regresar",
            {"hoja_id": 11, "actor": "dueno"},
            ValueError("actor vacio"),
            422,
        ),
    )
    for ruta, cuerpo, error, codigo in casos:
        _regreso_monkeypatcheado(monkeypatch, tmp_path, error=error)
        resp = TestClient(app).post(ruta, json=cuerpo, headers={"x-orbit-token": TOKEN})
        assert resp.status_code == codigo, f"{ruta} {type(error).__name__} -> {resp.status_code}"


def test_regresar_sin_token_401(tmp_path, monkeypatch):
    """Las dos rutas de regreso responden 401 sin token."""
    _regreso_monkeypatcheado(monkeypatch, tmp_path, resultado=_hecho_m5())
    cliente = TestClient(app)
    sin_token = cliente.post("/api/ads-optimizer/bid/regresar", json={"hoja_id": 1, "actor": "d"})
    assert sin_token.status_code == 401
    assert (
        cliente.post(
            "/api/ads-optimizer/bid/regresar-todas",
            json={"plataforma": "amazon_mx", "confirmacion": "REGRESAR 1 KEYWORDS", "actor": "d"},
        ).status_code
        == 401
    )


def test_regresar_todas_responde_ok_y_motivo_por_hoja(tmp_path, monkeypatch):
    """La respuesta trae cada regreso con ok true y su sello regreso_confirmado_at,
    y cada falla con ok false y su motivo (la pantalla dice cual quedo pendiente)."""
    _regreso_monkeypatcheado(
        monkeypatch,
        tmp_path,
        resultado=(
            _hecho_m5(hoja_id=11, sello="2026-10-09T12:00:00+00:00"),
            "hoja 12: ya revertida la 5",
        ),
    )
    resp = TestClient(app).post(
        "/api/ads-optimizer/bid/regresar-todas",
        json={"plataforma": "amazon_mx", "confirmacion": "REGRESAR 2 KEYWORDS", "actor": "dueno"},
        headers={"x-orbit-token": TOKEN},
    )
    assert resp.status_code == 200
    cuerpo = resp.json()
    assert cuerpo["plataforma"] == "amazon_mx"
    assert cuerpo["resultados"] == [
        {
            "ok": True,
            "hoja_id": 11,
            "bid_antes": "3.73",
            "bid_ahora": "9.74",
            "moneda": "MXN",
            "decision_revertida_id": 77,
            "actor": "dueno",
            "regreso_confirmado_at": "2026-10-09T12:00:00+00:00",
        },
        {"ok": False, "motivo": "hoja 12: ya revertida la 5"},
    ]


# ---------------------------------------------------------------------------
# V.3: rutas de ajustes de campana (vista previa sin token, aplicar/regresar
# con token). PG + MockTransport, cero HTTP vivo.
# ---------------------------------------------------------------------------


def _db_ajustes(prefijo: str):
    """_db_con_rol_admin: la cadena base ya trae 0061 y 0067 (TEMPORADA 01 B
    las agrego a la cadena para la vista de 0093)."""

    @contextmanager
    def _ctx():
        with _db_con_rol_admin(prefijo) as (conn, dsn_admin, dsn_l):
            yield conn, dsn_admin, dsn_l

    return _ctx()


def _siembra_ajuste(conn) -> int:
    import datetime as _dt
    from decimal import Decimal as _Decimal

    from app.ads.campana_config import ConfigCampana, guarda_config

    camp = conn.execute(
        "INSERT INTO ad_entity (platform, kind, external_id) VALUES ('amazon_mx',"
        " 'campaign', '93529333080113') RETURNING id"
    ).fetchone()[0]
    conn.execute(
        "INSERT INTO ad_entity_state (ad_entity_id, status, synced_at) VALUES"
        " (%s, 'ENABLED', now())",
        (camp,),
    )
    guarda_config(
        conn,
        "amazon_mx",
        [
            ConfigCampana(
                campana_externa="93529333080113",
                presupuesto_diario=_Decimal("100"),
                moneda="MXN",
                estrategia_puja="LEGACY_FOR_SALES",
                ajuste_top_pct=0,
                ajuste_resto_pct=0,
                ajuste_producto_pct=40,
                fuera_de_amazon=None,
            )
        ],
        _dt.datetime.now(_dt.UTC),
    )
    return camp


def _handler_ajustes(remoto: dict):
    vistos: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.amazon.com":
            return httpx.Response(200, json={"access_token": "fake", "expires_in": 3600})
        vistos.append(request)
        path, metodo = request.url.path, request.method
        if metodo == "GET" and path == "/v2/profiles":
            return httpx.Response(200, json=[{**PERFIL_US_RAW, "countryCode": "MX"}])
        if metodo == "PUT" and path == "/sp/campaigns":
            obj = json.loads(request.content)["campaigns"][0]
            remoto[str(obj["campaignId"])] = {k: v for k, v in obj.items() if k != "campaignId"}
            return httpx.Response(207, json={"campaigns": [{"code": "200"}]})
        if metodo == "POST" and path == "/sp/campaigns/list":
            ext = json.loads(request.content)["campaignIdFilter"]["include"][0]
            return httpx.Response(
                200, json={"campaigns": [{"campaignId": str(ext), **remoto[str(ext)]}]}
            )
        raise AssertionError(f"request inesperado: {metodo} {path}")

    return handler, vistos


def _mock_cliente_ajuste(monkeypatch, handler):
    from app.ads.write import AdsWriteClient

    creds = AdsCredentials(
        client_id="fake-client-id",
        client_secret="fake-client-secret",
        refresh_token="fake-refresh-token",
    )

    def _cliente_mock(platform, *, transport):
        return AdsWriteClient(
            creds,
            platform=platform,
            profile_id=404040,
            modo_confirmado="live",
            transport=httpx.MockTransport(handler),
            sleep=lambda seconds: None,
        )

    monkeypatch.setattr(apply, "_cliente_ajuste", _cliente_mock)


@_skip_db
def test_plan_sin_token_devuelve_frase_y_huella(tmp_path, monkeypatch):
    with _db_ajustes("orbit_wa_plan") as (conn, _dsn_admin, dsn_l):
        camp = _siembra_ajuste(conn)
        monkeypatch.setenv("ORBIT_DSN_READ", dsn_l)
        resp = TestClient(app).get(
            "/api/ads-optimizer/campana-ajuste/plan",
            params={"campana_id": camp, "clase": "presupuesto", "presupuesto": 120},
        )
        assert resp.status_code == 200, resp.text
        dato = resp.json()
        assert "120" in dato["frase"] and "100" in dato["frase"]
        assert len(dato["huella"]) == 64
        assert dato["despues"]["presupuesto_diario"] == "120.00"
        assert conn.execute("SELECT count(*) FROM campana_ajuste").fetchone()[0] == 0


@_skip_db
def test_regresar_sin_token_da_401(tmp_path, monkeypatch):
    with _db_ajustes("orbit_wa_401r") as (_conn, dsn_admin, _dsn_l):
        _secrets_token(tmp_path, monkeypatch)
        monkeypatch.setenv("ORBIT_DSN_ADMIN", dsn_admin)
        resp = TestClient(app).post(
            "/api/ads-optimizer/campana-ajuste/1/regresar",
            json={"actor": "dueno"},
        )
        assert resp.status_code == 401


@_skip_db
def test_aplicar_sin_token_da_401(tmp_path, monkeypatch):
    with _db_ajustes("orbit_wa_401") as (conn, dsn_admin, _dsn_l):
        camp = _siembra_ajuste(conn)
        _secrets_token(tmp_path, monkeypatch)
        monkeypatch.setenv("ORBIT_DSN_ADMIN", dsn_admin)
        resp = TestClient(app).post(
            "/api/ads-optimizer/campana-ajuste/aplicar",
            json={
                "campana_id": camp,
                "clase": "presupuesto",
                "presupuesto": 120,
                "huella": "x",
                "confirmacion": "APLICAR AJUSTE",
                "actor": "dueno",
            },
        )
        assert resp.status_code == 401


@_skip_db
def test_aplicar_con_token_confirma(tmp_path, monkeypatch):
    with _db_ajustes("orbit_wa_ok") as (conn, dsn_admin, dsn_l):
        camp = _siembra_ajuste(conn)
        remoto = {"93529333080113": {"budget": {"budget": 100.0, "budgetType": "DAILY"}}}
        handler, _vistos = _handler_ajustes(remoto)
        _mock_cliente_ajuste(monkeypatch, handler)
        _secrets_token(tmp_path, monkeypatch)
        monkeypatch.setenv("ORBIT_DSN_ADMIN", dsn_admin)
        monkeypatch.setenv("ORBIT_DSN_READ", dsn_l)
        plan = (
            TestClient(app)
            .get(
                "/api/ads-optimizer/campana-ajuste/plan",
                params={"campana_id": camp, "clase": "presupuesto", "presupuesto": 120},
            )
            .json()
        )
        resp = TestClient(app).post(
            "/api/ads-optimizer/campana-ajuste/aplicar",
            json={
                "campana_id": camp,
                "clase": "presupuesto",
                "presupuesto": 120,
                "huella": plan["huella"],
                "confirmacion": "APLICAR AJUSTE",
                "actor": "dueno",
            },
            headers={"x-orbit-token": TOKEN},
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["confirmada"] is True
        assert remoto["93529333080113"]["budget"]["budget"] == 120.0


@_skip_db
def test_aplicar_huella_vieja_da_409_con_plan_nuevo(tmp_path, monkeypatch):
    with _db_ajustes("orbit_wa_409") as (conn, dsn_admin, dsn_l):
        import datetime as _dt
        from dataclasses import replace as _replace
        from decimal import Decimal as _Decimal

        from app.ads.campana_config import config_vigente, guarda_config

        camp = _siembra_ajuste(conn)
        monkeypatch.setenv("ORBIT_DSN_READ", dsn_l)
        plan = (
            TestClient(app)
            .get(
                "/api/ads-optimizer/campana-ajuste/plan",
                params={"campana_id": camp, "clase": "presupuesto", "presupuesto": 120},
            )
            .json()
        )
        guarda_config(
            conn,
            "amazon_mx",
            [_replace(config_vigente(conn, camp), presupuesto_diario=_Decimal("110"))],
            _dt.datetime.now(_dt.UTC),
        )
        _secrets_token(tmp_path, monkeypatch)
        monkeypatch.setenv("ORBIT_DSN_ADMIN", dsn_admin)
        resp = TestClient(app).post(
            "/api/ads-optimizer/campana-ajuste/aplicar",
            json={
                "campana_id": camp,
                "clase": "presupuesto",
                "presupuesto": 120,
                "huella": plan["huella"],
                "confirmacion": "APLICAR AJUSTE",
                "actor": "dueno",
            },
            headers={"x-orbit-token": TOKEN},
        )
        assert resp.status_code == 409, resp.text
        nuevo = resp.json()["detail"]["plan_nuevo"]
        assert nuevo["despues"]["presupuesto_diario"] == "120.00"
        assert nuevo["antes"]["presupuesto_diario"] == "110.0000"


@_skip_db
def test_aplicar_otro_literal_da_422(tmp_path, monkeypatch):
    with _db_ajustes("orbit_wa_422") as (conn, dsn_admin, _dsn_l):
        camp = _siembra_ajuste(conn)
        _secrets_token(tmp_path, monkeypatch)
        monkeypatch.setenv("ORBIT_DSN_ADMIN", dsn_admin)
        resp = TestClient(app).post(
            "/api/ads-optimizer/campana-ajuste/aplicar",
            json={
                "campana_id": camp,
                "clase": "presupuesto",
                "presupuesto": 120,
                "huella": "x",
                "confirmacion": "aplicar ajuste",
                "actor": "dueno",
            },
            headers={"x-orbit-token": TOKEN},
        )
        assert resp.status_code == 422


@_skip_db
def test_regresar_confirma_y_segundo_da_409(tmp_path, monkeypatch):
    with _db_ajustes("orbit_wa_reg") as (conn, dsn_admin, dsn_l):
        camp = _siembra_ajuste(conn)
        remoto = {"93529333080113": {"budget": {"budget": 100.0, "budgetType": "DAILY"}}}
        handler, _vistos = _handler_ajustes(remoto)
        _mock_cliente_ajuste(monkeypatch, handler)
        _secrets_token(tmp_path, monkeypatch)
        monkeypatch.setenv("ORBIT_DSN_ADMIN", dsn_admin)
        monkeypatch.setenv("ORBIT_DSN_READ", dsn_l)
        plan = (
            TestClient(app)
            .get(
                "/api/ads-optimizer/campana-ajuste/plan",
                params={"campana_id": camp, "clase": "presupuesto", "presupuesto": 120},
            )
            .json()
        )
        aplicado = (
            TestClient(app)
            .post(
                "/api/ads-optimizer/campana-ajuste/aplicar",
                json={
                    "campana_id": camp,
                    "clase": "presupuesto",
                    "presupuesto": 120,
                    "huella": plan["huella"],
                    "confirmacion": "APLICAR AJUSTE",
                    "actor": "dueno",
                },
                headers={"x-orbit-token": TOKEN},
            )
            .json()
        )
        web = TestClient(app)
        resp = web.post(
            f"/api/ads-optimizer/campana-ajuste/{aplicado['ajuste_id']}/regresar",
            json={"actor": "dueno"},
            headers={"x-orbit-token": TOKEN},
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["confirmada"] is True
        assert remoto["93529333080113"]["budget"]["budget"] == 100.0
        resp2 = web.post(
            f"/api/ads-optimizer/campana-ajuste/{aplicado['ajuste_id']}/regresar",
            json={"actor": "dueno"},
            headers={"x-orbit-token": TOKEN},
        )
        assert resp2.status_code == 409


@_skip_db
def test_regresar_inexistente_da_404(tmp_path, monkeypatch):
    with _db_ajustes("orbit_wa_404") as (conn, dsn_admin, _dsn_l):
        _secrets_token(tmp_path, monkeypatch)
        monkeypatch.setenv("ORBIT_DSN_ADMIN", dsn_admin)
        resp = TestClient(app).post(
            "/api/ads-optimizer/campana-ajuste/999/regresar",
            json={"actor": "dueno"},
            headers={"x-orbit-token": TOKEN},
        )
        assert resp.status_code == 404


@_skip_db
def test_aplicar_actor_blanco_da_422(tmp_path, monkeypatch):
    """Panel: ValueError de apply (actor en blanco) mapea a 422, no 500."""
    with _db_ajustes("orbit_wa_blanco") as (conn, dsn_admin, dsn_l):
        camp = _siembra_ajuste(conn)
        remoto = {"93529333080113": {"budget": {"budget": 100.0, "budgetType": "DAILY"}}}
        handler, _vistos = _handler_ajustes(remoto)
        _mock_cliente_ajuste(monkeypatch, handler)
        _secrets_token(tmp_path, monkeypatch)
        monkeypatch.setenv("ORBIT_DSN_ADMIN", dsn_admin)
        monkeypatch.setenv("ORBIT_DSN_READ", dsn_l)
        plan = (
            TestClient(app)
            .get(
                "/api/ads-optimizer/campana-ajuste/plan",
                params={"campana_id": camp, "clase": "presupuesto", "presupuesto": 120},
            )
            .json()
        )
        resp = TestClient(app).post(
            "/api/ads-optimizer/campana-ajuste/aplicar",
            json={
                "campana_id": camp,
                "clase": "presupuesto",
                "presupuesto": 120,
                "huella": plan["huella"],
                "confirmacion": "APLICAR AJUSTE",
                "actor": " ",
            },
            headers={"x-orbit-token": TOKEN},
        )
        assert resp.status_code == 422, resp.text


@_skip_db
def test_aplicar_put_rechazado_da_502(tmp_path, monkeypatch):
    """Panel: PUT rechazado por Amazon mapea a 502, no 500."""
    with _db_ajustes("orbit_wa_502") as (conn, dsn_admin, dsn_l):
        camp = _siembra_ajuste(conn)

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.host == "api.amazon.com":
                return httpx.Response(200, json={"access_token": "fake", "expires_in": 3600})
            if request.method == "GET" and request.url.path == "/v2/profiles":
                return httpx.Response(200, json=[{**PERFIL_US_RAW, "countryCode": "MX"}])
            if request.method == "PUT" and request.url.path == "/sp/campaigns":
                return httpx.Response(
                    207, json={"campaigns": [{"code": "400", "description": "nope"}]}
                )
            raise AssertionError(f"request inesperado: {request.method} {request.url.path}")

        _mock_cliente_ajuste(monkeypatch, handler)
        _secrets_token(tmp_path, monkeypatch)
        monkeypatch.setenv("ORBIT_DSN_ADMIN", dsn_admin)
        monkeypatch.setenv("ORBIT_DSN_READ", dsn_l)
        plan = (
            TestClient(app)
            .get(
                "/api/ads-optimizer/campana-ajuste/plan",
                params={"campana_id": camp, "clase": "presupuesto", "presupuesto": 120},
            )
            .json()
        )
        resp = TestClient(app).post(
            "/api/ads-optimizer/campana-ajuste/aplicar",
            json={
                "campana_id": camp,
                "clase": "presupuesto",
                "presupuesto": 120,
                "huella": plan["huella"],
                "confirmacion": "APLICAR AJUSTE",
                "actor": "dueno",
            },
            headers={"x-orbit-token": TOKEN},
        )
        assert resp.status_code == 502, resp.text


@_skip_db
def test_aplicar_actor_largo_da_422(tmp_path, monkeypatch):
    """Un actor de mas de 200 caracteres se veta en el borde con 422 en texto,
    sin llegar a apply."""
    with _db_ajustes("orbit_wa_largo") as (conn, dsn_admin, _dsn_l):
        camp = _siembra_ajuste(conn)
        _secrets_token(tmp_path, monkeypatch)
        monkeypatch.setenv("ORBIT_DSN_ADMIN", dsn_admin)
        resp = TestClient(app).post(
            "/api/ads-optimizer/campana-ajuste/aplicar",
            json={
                "campana_id": camp,
                "clase": "presupuesto",
                "presupuesto": 120,
                "huella": "x",
                "confirmacion": "APLICAR AJUSTE",
                "actor": "d" * 201,
            },
            headers={"x-orbit-token": TOKEN},
        )
        assert resp.status_code == 422, resp.text
        assert isinstance(resp.json()["detail"], str)


@_skip_db
def test_plan_presupuesto_fraccionario_llega_exacta_sin_float(tmp_path, monkeypatch):
    """CodeRabbit/regla 4: 100.125 por query llega Decimal exacta (el plan
    la cuantiza a 100.12); ningun float en el borde."""
    with _db_ajustes("orbit_wa_dec") as (conn, _dsn_admin, dsn_l):
        camp = _siembra_ajuste(conn)
        _secrets_token(tmp_path, monkeypatch)
        monkeypatch.setenv("ORBIT_DSN_READ", dsn_l)
        resp = TestClient(app).get(
            "/api/ads-optimizer/campana-ajuste/plan",
            params={"campana_id": camp, "clase": "presupuesto", "presupuesto": "100.125"},
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["despues"]["presupuesto_diario"] == "100.12"


def test_mapeo_errores_ajuste_trae_sus_codigos():
    """Puro: el dict de la ruta mapea cada error de ajuste a su codigo.
    (ConfirmacionInvalida es inalcanzable por HTTP — pydantic veta el
    literal antes — pero el mapeo existe y este test lo fija.)"""
    from app.api_write import _ERRORES_AJUSTE

    assert {
        apply_ajustes.ConfirmacionInvalida: 422,
        apply_ajustes.AjusteSinRegreso: 422,
        apply_ajustes.AjusteInexistente: 404,
        apply_ajustes.AjusteYaRegresado: 409,
        apply_ajustes.AjusteEnCurso: 409,
        apply_ajustes.AjusteNoConfirmado: 502,
        apply_ajustes.HuellaDesactualizada: 409,
        AdsApiErrorMutacion: 502,
        AdsApiError: 502,
        SinPerfilAjuste: 503,
    } == _ERRORES_AJUSTE
    from app.api_write import _codigo_error_ajuste

    assert _codigo_error_ajuste(apply_ajustes.CambioExternoDetectado("x", None)) == 409
    assert _codigo_error_ajuste(apply_ajustes.HuellaDesactualizada("x", None)) == 409


@_skip_db
def test_replay_identico_tras_exito_devuelve_mismo_hecho(tmp_path, monkeypatch):
    """B4-A: repetir el mismo envio por HTTP devuelve el mismo hecho
    (200, mismo ajuste_id, sin segundo PUT), no un 422."""
    with _db_ajustes("orbit_wa_b4a") as (conn, dsn_admin, dsn_l):
        camp = _siembra_ajuste(conn)
        remoto = {"93529333080113": {"budget": {"budget": 100.0, "budgetType": "DAILY"}}}
        handler, vistos = _handler_ajustes(remoto)
        _mock_cliente_ajuste(monkeypatch, handler)
        _secrets_token(tmp_path, monkeypatch)
        monkeypatch.setenv("ORBIT_DSN_ADMIN", dsn_admin)
        monkeypatch.setenv("ORBIT_DSN_READ", dsn_l)
        web = TestClient(app)
        plan = web.get(
            "/api/ads-optimizer/campana-ajuste/plan",
            params={"campana_id": camp, "clase": "presupuesto", "presupuesto": 120},
        ).json()
        cuerpo = {
            "campana_id": camp,
            "clase": "presupuesto",
            "presupuesto": 120,
            "huella": plan["huella"],
            "confirmacion": "APLICAR AJUSTE",
            "actor": "dueno",
        }
        r1 = web.post(
            "/api/ads-optimizer/campana-ajuste/aplicar",
            json=cuerpo,
            headers={"x-orbit-token": TOKEN},
        )
        assert r1.status_code == 200, r1.text
        r2 = web.post(
            "/api/ads-optimizer/campana-ajuste/aplicar",
            json=cuerpo,
            headers={"x-orbit-token": TOKEN},
        )
        assert r2.status_code == 200, r2.text
        assert r2.json() == r1.json()
        puts = [r for r in vistos if r.method == "PUT"]
        assert len(puts) == 1


@_skip_db
def test_reintento_tras_sync_sella_y_permite_regreso(tmp_path, monkeypatch):
    """B4-B: PUT aplicado + readback que fallo + sync que observo el
    destino: el reintento HTTP sella la fila (sin PUT) y el ajuste se
    puede regresar."""
    with _db_ajustes("orbit_wa_b4b") as (conn, dsn_admin, dsn_l):
        camp = _siembra_ajuste(conn)
        remoto = {"93529333080113": {"budget": {"budget": 100.0, "budgetType": "DAILY"}}}
        base, vistos = _handler_ajustes(remoto)
        divergente = {"list": True}

        def handler(request: httpx.Request) -> httpx.Response:
            if (
                divergente["list"]
                and request.method == "POST"
                and request.url.path == "/sp/campaigns/list"
            ):
                divergente["list"] = False
                return httpx.Response(
                    200,
                    json={
                        "campaigns": [
                            {
                                "campaignId": "93529333080113",
                                "budget": {"budget": 100.0, "budgetType": "DAILY"},
                            }
                        ]
                    },
                )
            return base(request)

        _mock_cliente_ajuste(monkeypatch, handler)
        _secrets_token(tmp_path, monkeypatch)
        monkeypatch.setenv("ORBIT_DSN_ADMIN", dsn_admin)
        monkeypatch.setenv("ORBIT_DSN_READ", dsn_l)
        web = TestClient(app)
        plan = web.get(
            "/api/ads-optimizer/campana-ajuste/plan",
            params={"campana_id": camp, "clase": "presupuesto", "presupuesto": 120},
        ).json()
        cuerpo = {
            "campana_id": camp,
            "clase": "presupuesto",
            "presupuesto": 120,
            "huella": plan["huella"],
            "confirmacion": "APLICAR AJUSTE",
            "actor": "dueno",
        }
        r1 = web.post(
            "/api/ads-optimizer/campana-ajuste/aplicar",
            json=cuerpo,
            headers={"x-orbit-token": TOKEN},
        )
        assert r1.status_code == 502, r1.text
        assert remoto["93529333080113"]["budget"]["budget"] == 120.0
        conn.execute(
            "INSERT INTO ads_campana_config_observation (ad_entity_id, observed_at,"
            " presupuesto_diario, presupuesto_moneda, estrategia_puja, ajuste_top_pct,"
            " ajuste_resto_pct, ajuste_producto_pct, fuera_de_amazon)"
            " VALUES (%s, now(), 120, 'MXN', 'LEGACY_FOR_SALES', 0, 0, 40, NULL)",
            (camp,),
        )
        r2 = web.post(
            "/api/ads-optimizer/campana-ajuste/aplicar",
            json=cuerpo,
            headers={"x-orbit-token": TOKEN},
        )
        assert r2.status_code == 200, r2.text
        assert r2.json()["confirmada"] is True
        assert len([r for r in vistos if r.method == "PUT"]) == 1
        fila = conn.execute(
            "SELECT confirmado_el IS NOT NULL FROM campana_ajuste WHERE huella = %s",
            (plan["huella"],),
        ).fetchone()[0]
        assert fila is True
        r3 = web.post(
            f"/api/ads-optimizer/campana-ajuste/{r2.json()['ajuste_id']}/regresar",
            json={"actor": "dueno"},
            headers={"x-orbit-token": TOKEN},
        )
        assert r3.status_code == 200, r3.text


@_skip_db
def test_arreglos04_w_n_ajuste_alto_no_se_aplica_sin_confirmar(tmp_path, monkeypatch):
    """W-N: el segundo paso recalcula el aviso. Sin `acepto_presupuesto_alto`
    responde 422 con la frase y no llama al aplicador; con true si lo llama."""
    with _db_ajustes("orbit_wa_w_n") as (conn, dsn_admin, dsn_l):
        camp = _siembra_ajuste(conn)
        _secrets_token(tmp_path, monkeypatch)
        monkeypatch.setenv("ORBIT_DSN_ADMIN", dsn_admin)
        monkeypatch.setenv("ORBIT_DSN_READ", dsn_l)
        plan = (
            TestClient(app)
            .get(
                "/api/ads-optimizer/campana-ajuste/plan",
                params={"campana_id": camp, "clase": "presupuesto", "presupuesto": 300},
            )
            .json()
        )
        assert "esta campaña tiene hoy" in plan["aviso_presupuesto"]

        llamadas = []

        class _Hecho:
            def como_dict(self):
                return {"confirmada": True}

        def _espia(*args, **kwargs):
            llamadas.append((args, kwargs))
            return _Hecho()

        monkeypatch.setattr(apply_ajustes, "aplica_ajuste_campana", _espia)
        cuerpo = {
            "campana_id": camp,
            "clase": "presupuesto",
            "presupuesto": 300,
            "huella": plan["huella"],
            "confirmacion": "APLICAR AJUSTE",
            "actor": "dueno",
        }
        sin = TestClient(app).post(
            "/api/ads-optimizer/campana-ajuste/aplicar",
            json=cuerpo,
            headers={"x-orbit-token": TOKEN},
        )
        assert sin.status_code == 422, sin.text
        assert "Falta confirmar" in sin.json()["detail"]
        assert llamadas == []

        con = TestClient(app).post(
            "/api/ads-optimizer/campana-ajuste/aplicar",
            json={**cuerpo, "acepto_presupuesto_alto": True},
            headers={"x-orbit-token": TOKEN},
        )
        assert con.status_code == 200, con.text
        assert len(llamadas) == 1
