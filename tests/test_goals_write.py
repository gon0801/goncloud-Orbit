"""Tests de la escritura amigable de goals (ORBIT 04, task 3.2; sellado 26).

UN camino (regla 1): `app/goals_write.edita_goal` — el endpoint POST
`/api/ads-optimizer/goals/{goal_id}` y el CLI `goals set` lo DESPACHAN, jamas
duplican su SQL (candado en test_architecture). Contrato:

1. UPDATE con `updated_at` EXPLICITO y OBLIGATORIO (dashboard-01 r2: no hay
   trigger que lo mantenga — omitirlo seria historia falsa). El test pinea un
   instante fijo y afirma que la fila queda con ESE valor exacto (regla 9:
   demostrado en rojo con el mutante que omite la columna del SET).
2. PRE-VALIDACION en espanol ANTES del UPDATE combinando valores NUEVOS con
   los EXISTENTES de la fila: floor <= ceiling (positivos), target > 0,
   harvest_default_bid > 0 o NULL y la terna harvest all-or-nothing del CHECK
   goal_harvest_completo (el flag `harvest_limpia` pone los TRES a NULL).
   GoalInvalido -> 422 (endpoint) / exit 2 (CLI: uso invalido, patron
   argparse); GoalInexistente -> 404 / exit 1.
3. La edicion es VISIBLE al ciclo siguiente: el ciclo que corre tras editar
   target congela inputs.target_acos_pct_usado == valor nuevo en su decision
   (la MISMA fuente _SQL_GOALS de app/cycle, regla 2 — un numero una fuente).
4. AUTH: la del router de escritura (sellado 18) — token solo header ANTES de
   abrir el DSN admin; sin token -> 401 aunque el DSN tambien falte.

Los tests CLI viven en test_cli.py (ahi esta el patron de envoltorio delgado);
aqui van la implementacion (unit + PG16 real) y el endpoint.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

import psycopg
import pytest
from fastapi.testclient import TestClient
from test_api_write import TOKEN, _ConnFake, _db_con_rol_admin, _secrets_token
from test_cycle import DECIDED_AT, _entidad, _estado, _metrica, _obs, _rango, _siembra_maestra
from test_schema import _postgres_obligatorio_ausente

from app import goals_write
from app.main import app

_skip_db = pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)

# Reloj FIJO de la edicion: distinto del now() de la DB y del valor sembrado,
# para que el test distinga "la fila quedo con el instante PASADO" de cualquier
# otra cosa (mutante que omite updated_at del SET: la fila quedaria en 2020).
T_EDITADO = dt.datetime(2026, 8, 26, 10, 0, tzinfo=dt.UTC)
T_SEMBRADO = dt.datetime(2020, 1, 1, 0, 0, tzinfo=dt.UTC)


def _siembra_goal_plataforma(
    conn, *, target="25", floor="0.40", ceiling="2.50", harvest=None
) -> int:
    """Goal de plataforma amazon_us; `harvest` None = terna NULL, o la tupla
    completa (campaign, ad_group, bid). updated_at sembrado EN 2020: cualquier
    UPDATE honesto lo mueve, el mutante que omite la columna lo deja ahi."""
    cols = [
        "scope",
        "platform",
        "target_acos_pct",
        "bid_floor",
        "bid_ceiling",
        "bid_currency",
        "enabled",
        "mode",
        "updated_at",
    ]
    params: list = [
        "platform",
        "amazon_us",
        Decimal(target),
        Decimal(floor),
        Decimal(ceiling),
        "USD",
        True,
        "shadow",
        T_SEMBRADO,
    ]
    if harvest is not None:
        cols += ["harvest_campaign_id", "harvest_ad_group_id", "harvest_default_bid"]
        params += [harvest[0], harvest[1], Decimal(harvest[2])]
    marcadores = ", ".join(["%s"] * len(cols))
    return conn.execute(
        f"INSERT INTO ads_optimizer_goal ({', '.join(cols)}) VALUES ({marcadores}) RETURNING id",
        params,
    ).fetchone()[0]


# ---------------------------------------------------------------------------
# UNIT del endpoint (sin Postgres): auth primero, despacho y mapeo de errores
# ---------------------------------------------------------------------------


def _goal_monkeypatcheada(monkeypatch, tmp_path, resultado=None, error=None, captura=None):
    """Entorno del endpoint de goals SIN Postgres: token al dia, connect falso
    y edita_goal espiada (resultado fijo o excepcion) — mismo patron que
    _reversa_monkeypatcheada de test_api_write."""
    import app.api_write as api_write

    _secrets_token(tmp_path, monkeypatch)
    monkeypatch.setenv("ORBIT_DSN_ADMIN", "postgresql://fake:fake@127.0.0.1:5432/fake")
    monkeypatch.setattr(api_write, "connect", lambda dsn, **kw: _ConnFake())

    def _edita(conn, goal_id, *, updated_at, **kw):
        if captura is not None:
            captura.clear()
            captura["goal_id"] = goal_id
            captura["updated_at"] = updated_at
            captura.update(kw)
        if error is not None:
            raise error
        return resultado

    monkeypatch.setattr(goals_write, "edita_goal", _edita)


def test_endpoint_goals_sin_token_401(tmp_path, monkeypatch):
    """DoD: sin el header x-orbit-token -> 401 ANTES de abrir el DSN (el test
    ni siquiera define ORBIT_DSN_ADMIN)."""
    _secrets_token(tmp_path, monkeypatch)
    monkeypatch.delenv("ORBIT_DSN_ADMIN", raising=False)
    resp = TestClient(app).post("/api/ads-optimizer/goals/1", json={"target_acos_pct": "20"})
    assert resp.status_code == 401
    assert "x-orbit-token" in resp.json()["detail"]


def test_endpoint_goals_happy_path_despacha_a_edita_goal(tmp_path, monkeypatch):
    """Token ok -> 200 con la fila que devuelve edita_goal (mismo shape que GET
    /goals); el despacho pasa goal_id del path, los campos del body y un
    updated_at tz-aware (now UTC del servidor)."""
    fila = {
        "id": 7,
        "scope": "platform",
        "platform": "amazon_us",
        "target_acos_pct": "20.00",
        "enabled": True,
        "bid_floor": "0.4000",
        "bid_ceiling": "2.5000",
        "bid_currency": "USD",
        "harvest_campaign_id": None,
        "harvest_ad_group_id": None,
        "harvest_default_bid": None,
        "mode": "shadow",
        "created_at": dt.datetime(2026, 1, 1, tzinfo=dt.UTC),
        "updated_at": T_EDITADO,
    }
    captura: dict = {}
    _goal_monkeypatcheada(monkeypatch, tmp_path, resultado=fila, captura=captura)
    resp = TestClient(app).post(
        "/api/ads-optimizer/goals/7",
        json={
            "target_acos_pct": "20",
            "enabled": True,
            "bid_floor": "0.40",
            "campo_ajeno": "ignorado",
        },
        headers={"x-orbit-token": TOKEN},
    )
    assert resp.status_code == 200, resp.text
    # Las fechas viajan ISO (Python escribe 'Z' por UTC): se comparan
    # PARSEADAS de vuelta (mismo instante), el resto campo por campo.
    cuerpo = resp.json()
    for campo in ("created_at", "updated_at"):
        assert dt.datetime.fromisoformat(cuerpo[campo]) == fila[campo], campo
        del cuerpo[campo]
    sin_fechas = dict(fila)
    del sin_fechas["created_at"]
    del sin_fechas["updated_at"]
    assert cuerpo == sin_fechas
    assert captura["goal_id"] == 7
    assert captura["target_acos_pct"] == Decimal("20")
    assert captura["enabled"] is True
    assert captura["bid_floor"] == Decimal("0.40")
    assert captura["updated_at"].tzinfo is not None  # now UTC del servidor


def test_endpoint_goals_inexistente_404(tmp_path, monkeypatch):
    _goal_monkeypatcheada(
        monkeypatch, tmp_path, error=goals_write.GoalInexistente("goal 99999 no existe")
    )
    resp = TestClient(app).post(
        "/api/ads-optimizer/goals/99999", json={}, headers={"x-orbit-token": TOKEN}
    )
    assert resp.status_code == 404
    assert "99999" in resp.json()["detail"]


def test_endpoint_goals_invalido_422_con_motivo(tmp_path, monkeypatch):
    """GoalInvalido -> 422 y el detail ES el motivo (harvest incompleto,
    floor>ceiling: la pre-validacion combina nuevo+existente)."""
    for motivo in (
        "config de harvest incompleta: los tres campos van juntos o no van",
        "bid_floor 3.00 > bid_ceiling 2.50",
    ):
        _goal_monkeypatcheada(monkeypatch, tmp_path, error=goals_write.GoalInvalido(motivo))
        resp = TestClient(app).post(
            "/api/ads-optimizer/goals/1",
            json={"target_acos_pct": "20"},
            headers={"x-orbit-token": TOKEN},
        )
        assert resp.status_code == 422, resp.text
        assert resp.json()["detail"] == motivo


def test_endpoint_goals_valida_montos_positivos_422(tmp_path, monkeypatch):
    """El body valida gt=0: target/floor/ceiling/harvest-bid en 0 o negativos
    son 422 de pydantic ANTES de tocar la base (edita_goal JAMAS se llama)."""
    _goal_monkeypatcheada(monkeypatch, tmp_path, resultado={"id": 1})
    cliente = TestClient(app)
    for cuerpo in (
        {"target_acos_pct": 0},
        {"target_acos_pct": "-5"},
        {"bid_floor": 0},
        {"bid_ceiling": "-1"},
        {"harvest_default_bid": 0},
    ):
        resp = cliente.post(
            "/api/ads-optimizer/goals/1", json=cuerpo, headers={"x-orbit-token": TOKEN}
        )
        assert resp.status_code == 422, f"{cuerpo} deberia ser 422, no {resp.status_code}"


# ---------------------------------------------------------------------------
# Validacion de ENTRADA pura (sin I/O): hallazgos #1-#3 de la review 3.2
# ---------------------------------------------------------------------------

# Conn centinela: la validacion de entrada corre ANTES de leer/tocar la fila;
# si edita_goal la toca, AttributeError y el test revienta (el guard no disparo).
_CONN_INTOCABLE = object()


def test_edita_goal_rechaza_cadenas_vacias_en_la_terna_harvest():
    """#1: '' (o solo espacios) en harvest_campaign_id/harvest_ad_group_id
    cuenta como "presente" para la terna y almacenaria config harvest
    "completa" con ids vacios (regla 3: faltante no es cadena vacia). Lo
    rechaza el camino UNICO antes de cualquier I/O, con el nombre del campo."""
    with pytest.raises(goals_write.GoalInvalido, match="harvest_campaign_id"):
        goals_write.edita_goal(_CONN_INTOCABLE, 7, harvest_campaign_id="", updated_at=T_EDITADO)
    with pytest.raises(goals_write.GoalInvalido, match="harvest_ad_group_id"):
        goals_write.edita_goal(_CONN_INTOCABLE, 7, harvest_ad_group_id="   ", updated_at=T_EDITADO)


def test_edita_goal_rechaza_edicion_vacia_antes_de_leer_la_fila():
    """#2: un body/argv sin NINGUN campo no es edicion — ejecutaria un UPDATE
    que solo mueve updated_at (rastro que miente en espiritu). GoalInvalido
    ANTES de leer la fila, por el camino unico (el CLI ya lo rechazaba; el
    endpoint re-sellaba la fila con 200)."""
    with pytest.raises(goals_write.GoalInvalido, match="Nada que cambiar"):
        goals_write.edita_goal(_CONN_INTOCABLE, 7, updated_at=T_EDITADO)


def test_edita_goal_rechaza_decimales_no_finitos():
    """#3: Decimal('Infinity') pasa el gt=0 de pydantic y las comparaciones de
    pre-validacion (NaN las esquiva: toda comparacion es False), y PG16
    ACEPTA ambos valores en NUMERIC. El camino unico exige finitos antes de
    cualquier I/O. (El endpoint ya los rechaza pydantic: test mas abajo.)"""
    for nombre, valor in (
        ("target_acos_pct", Decimal("Infinity")),
        ("target_acos_pct", Decimal("NaN")),
        ("bid_floor", Decimal("Infinity")),
        ("bid_ceiling", Decimal("NaN")),
        ("harvest_default_bid", Decimal("Infinity")),
    ):
        with pytest.raises(goals_write.GoalInvalido, match="finito"):
            goals_write.edita_goal(_CONN_INTOCABLE, 7, **{nombre: valor}, updated_at=T_EDITADO)


def test_edita_goal_mode_fuera_de_vocabulario_antes_de_leer():
    """`mode` solo admite el vocabulario del CHECK de 0001 (off, shadow,
    live): otro valor es GoalInvalido PURO, antes de leer la fila (la
    conexion intocable revienta si la toca)."""
    with pytest.raises(goals_write.GoalInvalido, match="El modo debe ser"):
        goals_write.edita_goal(_CONN_INTOCABLE, 7, mode="vigente", updated_at=T_EDITADO)


def test_endpoint_goals_ids_harvest_vacios_422(tmp_path, monkeypatch):
    """#1 (regresion review 3.2): '' en harvest_campaign_id/harvest_ad_group_id
    -> 422 de pydantic (min_length=1 en CuerpoGoal) ANTES de despachar; el
    whitespace-only lo caza goals_write antes del UPDATE (tambien 422)."""
    _goal_monkeypatcheada(monkeypatch, tmp_path, resultado={"id": 1})
    cliente = TestClient(app)
    for cuerpo in (
        {"harvest_campaign_id": ""},
        {"harvest_ad_group_id": ""},
    ):
        resp = cliente.post(
            "/api/ads-optimizer/goals/1", json=cuerpo, headers={"x-orbit-token": TOKEN}
        )
        assert resp.status_code == 422, f"{cuerpo} deberia ser 422, no {resp.status_code}"


def test_endpoint_goals_numericos_no_finitos_422(tmp_path, monkeypatch):
    """#3 (documentacion de la capa pydantic): Infinity/NaN en los montos del
    body los RECHAZA pydantic por si solo (verificado en vivo contra la
    version instalada) — el endpoint jamas los despacha. Quien si puede llegar
    a goals_write es el CLI (Decimal('NaN') parsea en argparse), y ese caso lo
    cubre el guard del camino unico (test de arriba + test_cli)."""
    _goal_monkeypatcheada(monkeypatch, tmp_path, resultado={"id": 1})
    cliente = TestClient(app)
    for cuerpo in (
        {"target_acos_pct": "Infinity"},
        {"target_acos_pct": "NaN"},
        {"bid_floor": "Infinity"},
        {"bid_ceiling": "NaN"},
        {"harvest_default_bid": "Infinity"},
    ):
        resp = cliente.post(
            "/api/ads-optimizer/goals/1", json=cuerpo, headers={"x-orbit-token": TOKEN}
        )
        assert resp.status_code == 422, f"{cuerpo} deberia ser 422, no {resp.status_code}"


# ---------------------------------------------------------------------------
# Defaults de piso/techo POR MONEDA al persistir (ORBIT 05 preflight 1.2)
# ---------------------------------------------------------------------------


class _ConnFila:
    """Conn minima del guard de defaults: la lectura devuelve la fila dada y
    el UPDATE se CAPTURA (sql + params) sin tocar base. El guard corre entre
    la lectura y el persist; este test lo pinea sin Postgres."""

    def __init__(self, fila: dict):
        self.fila = fila
        self.sql = ""
        self.params: tuple = ()

    def execute(self, sql, params=None):
        if sql.lstrip().upper().startswith("SELECT"):
            return self
        self.sql, self.params = sql, tuple(params or ())
        return self

    def fetchone(self):
        return self.fila

    def commit(self):
        pass


def _fila_mxn(**sobreescribe) -> dict:
    """Fila completa de un goal MXN con floor/ceiling AUSENTES: la forma que
    la DB (NOT NULL desde 0001) jamas produce hoy y que el guard de
    goals_write debe resolver por moneda antes de persistir."""
    fila = {
        "id": 7,
        "scope": "platform",
        "ad_entity_id": None,
        "platform": "amazon_mx",
        "target_acos_pct": Decimal("25"),
        "bid_floor": None,
        "bid_ceiling": None,
        "bid_currency": "MXN",
        "harvest_campaign_id": None,
        "harvest_ad_group_id": None,
        "harvest_default_bid": None,
        "enabled": True,
        "mode": "shadow",
        "created_at": T_SEMBRADO,
        "updated_at": T_SEMBRADO,
    }
    fila.update(sobreescribe)
    return fila


def test_edita_goal_mxn_sin_piso_techo_persiste_defaults_de_su_moneda():
    """(d) ROJO del preflight 1.2: si el estado efectivo del goal queda con
    floor/ceiling ausentes, edita_goal los resuelve con DEFAULTS_POR_MONEDA
    de LA MONEDA DE LA FILA antes del UPDATE -- un goal MXN JAMAS se guarda
    con 0.10/2.50 implicitos (spot-check 4.4: ese techo en USD aplastaba
    bids vivos de MX). El UPDATE persiste 1.00/45.00 EXPLICITOS."""
    conn_falso = _ConnFila(_fila_mxn())
    goals_write.edita_goal(conn_falso, 7, target_acos_pct=Decimal("30"), updated_at=T_EDITADO)
    assert "bid_floor = %s" in conn_falso.sql, (
        "el UPDATE debe llevar el piso resuelto por moneda, no omitirlo"
    )
    assert "bid_ceiling = %s" in conn_falso.sql, (
        "el UPDATE debe llevar el techo resuelto por moneda, no omitirlo"
    )
    assert Decimal("1.00") in conn_falso.params
    assert Decimal("45.00") in conn_falso.params


def test_edita_goal_moneda_sin_defaults_revierte_antes_de_persistir():
    """(d) OTRA moneda = error explicito (regla 3): una fila con moneda fuera
    de DEFAULTS_POR_MONEDA revienta ValueError y el UPDATE JAMAS se ejecuta
    (no se persiste nada con defaults inventados)."""
    conn_falso = _ConnFila(_fila_mxn(bid_currency="EUR"))
    with pytest.raises(ValueError, match="DEFAULTS_POR_MONEDA"):
        goals_write.edita_goal(conn_falso, 7, target_acos_pct=Decimal("30"), updated_at=T_EDITADO)
    assert conn_falso.sql == "", "con moneda sin defaults no se ejecuta ningun UPDATE"


def test_arreglos04_w_i_goal_fuera_de_rango_se_rechaza():
    """La meta editada de un goal vive en [10, 45] % y las pujas editadas bajo
    el tope humano de la moneda; un goal viejo fuera de rango sigue editable."""
    for meta_invalida in (Decimal("0.2"), Decimal("2000")):
        conn = _ConnFila(_fila_mxn(bid_floor=Decimal("1"), bid_ceiling=Decimal("45")))
        with pytest.raises(goals_write.GoalInvalido, match="entre 10 % y 45 %"):
            goals_write.edita_goal(conn, 7, target_acos_pct=meta_invalida, updated_at=T_EDITADO)
        assert conn.sql == ""

    conn_techo = _ConnFila(_fila_mxn(bid_floor=Decimal("1"), bid_ceiling=Decimal("45")))
    with pytest.raises(goals_write.GoalInvalido, match="180 MXN"):
        goals_write.edita_goal(conn_techo, 7, bid_ceiling=Decimal("4500"), updated_at=T_EDITADO)
    assert conn_techo.sql == ""

    conn_piso = _ConnFila(_fila_mxn(bid_floor=Decimal("1"), bid_ceiling=Decimal("500")))
    with pytest.raises(goals_write.GoalInvalido, match="180 MXN"):
        goals_write.edita_goal(conn_piso, 7, bid_floor=Decimal("180.01"), updated_at=T_EDITADO)
    assert conn_piso.sql == ""

    conn_harvest = _ConnFila(
        _fila_mxn(
            bid_floor=Decimal("1"),
            bid_ceiling=Decimal("45"),
            harvest_campaign_id="c-1",
            harvest_ad_group_id="ag-1",
            harvest_default_bid=Decimal("5"),
        )
    )
    with pytest.raises(goals_write.GoalInvalido, match="180 MXN"):
        goals_write.edita_goal(
            conn_harvest, 7, harvest_default_bid=Decimal("180.01"), updated_at=T_EDITADO
        )
    assert conn_harvest.sql == ""

    conn_ok = _ConnFila(_fila_mxn(bid_floor=Decimal("1"), bid_ceiling=Decimal("40")))
    goals_write.edita_goal(
        conn_ok, 7, target_acos_pct=Decimal("20"), bid_ceiling=Decimal("45"), updated_at=T_EDITADO
    )
    assert conn_ok.params == (Decimal("20"), Decimal("45"), T_EDITADO, 7)

    conn_viejo = _ConnFila(
        _fila_mxn(
            target_acos_pct=Decimal("60"),
            bid_floor=Decimal("1"),
            bid_ceiling=Decimal("500"),
        )
    )
    goals_write.edita_goal(conn_viejo, 7, enabled=False, updated_at=T_EDITADO)
    assert conn_viejo.params == (False, T_EDITADO, 7)


# ---------------------------------------------------------------------------
# PG16 REAL: UPDATE honesto, pre-validacion combinada y visibilidad al ciclo
# ---------------------------------------------------------------------------


@_skip_db
def test_edita_target_actualiza_fila_y_updated_at_es_el_pasado():
    """DoD (regla 9): tras editar target, la fila trae el target NUEVO y
    updated_at == el instante PASADO por quien llama — exacto, no now() de la
    DB (no hay trigger que lo mantenga; dashboard-01 r2). El mutante que omite
    updated_at del SET deja la fila en el 2020 sembrado y este test revienta."""
    with _db_con_rol_admin("orbit_g_upd") as (conn, dsn_admin, _dsn_l):
        goal_id = _siembra_goal_plataforma(conn, target="25")
        conn_admin = psycopg.connect(dsn_admin)
        try:
            fila = goals_write.edita_goal(
                conn_admin, goal_id, target_acos_pct=Decimal("30"), updated_at=T_EDITADO
            )
        finally:
            conn_admin.close()

        assert fila["id"] == goal_id
        assert fila["target_acos_pct"] == "30.00"
        assert fila["updated_at"] == T_EDITADO, (
            "updated_at debe quedar con el instante EXPLICITO pasado por quien llama"
        )
        en_db = conn.execute(
            "SELECT target_acos_pct, updated_at FROM ads_optimizer_goal WHERE id = %s",
            (goal_id,),
        ).fetchone()
        assert en_db[0] == Decimal("30.00")
        assert en_db[1] == T_EDITADO
        assert en_db[1] != T_SEMBRADO, "el UPDATE sin updated_at dejaria la fila en 2020"


@_skip_db
def test_goal_inexistente_reviene_con_excepcion_propia():
    with _db_con_rol_admin("orbit_g_404") as (conn, dsn_admin, _dsn_l):
        conn_admin = psycopg.connect(dsn_admin)
        try:
            with pytest.raises(goals_write.GoalInexistente, match="99999"):
                goals_write.edita_goal(
                    conn_admin, 99999, target_acos_pct=Decimal("20"), updated_at=T_EDITADO
                )
        finally:
            conn_admin.close()


@_skip_db
def test_floor_mayor_que_ceiling_combinado_con_valor_existente():
    """La pre-validacion combina NUEVO+EXISTENTE: solo el floor nuevo (3.00)
    contra el ceiling VIEJO (2.50) ya es invalido — y al reves (ceiling 0.20
    contra floor 0.40). El UPDATE jamas se ejecuta con datos que violarian
    goal_piso_bajo_techo/goal_bids_positivos (mensajes en espanol, 422)."""
    with _db_con_rol_admin("orbit_g_piso") as (conn, dsn_admin, _dsn_l):
        goal_id = _siembra_goal_plataforma(conn)
        conn_admin = psycopg.connect(dsn_admin)
        try:
            with pytest.raises(goals_write.GoalInvalido, match="puja mínima"):
                goals_write.edita_goal(
                    conn_admin, goal_id, bid_floor=Decimal("3.00"), updated_at=T_EDITADO
                )
            with pytest.raises(goals_write.GoalInvalido, match="no puede superar la máxima"):
                goals_write.edita_goal(
                    conn_admin, goal_id, bid_ceiling=Decimal("0.20"), updated_at=T_EDITADO
                )
            # un floor valido dentro del ceiling existente SI pasa
            fila = goals_write.edita_goal(
                conn_admin, goal_id, bid_floor=Decimal("0.50"), updated_at=T_EDITADO
            )
        finally:
            conn_admin.close()
        assert fila["bid_floor"] == "0.5000"
        assert fila["bid_ceiling"] == "2.5000"


@_skip_db
def test_arreglos01_x_editar_bid_ceiling_de_11_usd_se_rechaza():
    with _db_con_rol_admin("orbit_g_techo") as (conn, dsn_admin, _dsn_l):
        goal_id = _siembra_goal_plataforma(conn)
        conn_admin = psycopg.connect(dsn_admin)
        try:
            with pytest.raises(goals_write.GoalInvalido, match="supera el maximo"):
                goals_write.edita_goal(
                    conn_admin, goal_id, bid_ceiling=Decimal("11"), updated_at=T_EDITADO
                )
            fila = goals_write.edita_goal(
                conn_admin, goal_id, bid_ceiling=Decimal("10"), updated_at=T_EDITADO
            )
        finally:
            conn_admin.close()
        assert fila["bid_ceiling"] == "10.0000"


@_skip_db
def test_harvest_all_or_nothing_terna_o_nada():
    """DoD: la terna harvest es all-or-nothing (CHECK goal_harvest_completo,
    pre-validado con mensaje claro ANTES del UPDATE):
    - solo harvest_campaign_id sobre terna NULL -> GoalInvalido;
    - la terna COMPLETA pasa y queda visible en la fila;
    - harvest_limpia deja los TRES en NULL;
    - harvest_limpia JAMAS se combina con campos harvest individuales
      (contradiccion de uso, rechazada con mensaje).
    (El UPDATE directo que viola el CHECK ya lo cubre test_schema: no se
    duplica aqui.)"""
    with _db_con_rol_admin("orbit_g_harv") as (conn, dsn_admin, _dsn_l):
        goal_id = _siembra_goal_plataforma(conn)  # terna NULL
        conn_admin = psycopg.connect(dsn_admin)
        try:
            with pytest.raises(goals_write.GoalInvalido, match="harvest"):
                goals_write.edita_goal(
                    conn_admin, goal_id, harvest_campaign_id="9002", updated_at=T_EDITADO
                )
            fila = goals_write.edita_goal(
                conn_admin,
                goal_id,
                harvest_campaign_id="9002",
                harvest_ad_group_id="9102",
                harvest_default_bid=Decimal("1.00"),
                updated_at=T_EDITADO,
            )
        finally:
            conn_admin.close()

        assert fila["harvest_campaign_id"] == "9002"
        assert fila["harvest_ad_group_id"] == "9102"
        assert fila["harvest_default_bid"] == "1.0000"
        en_db = conn.execute(
            "SELECT harvest_campaign_id, harvest_ad_group_id, harvest_default_bid"
            " FROM ads_optimizer_goal WHERE id = %s",
            (goal_id,),
        ).fetchone()
        assert en_db == ("9002", "9102", Decimal("1.0000"))

        # reemplazo parcial VALIDO: la terna existente completa lo que falta
        conn_admin = psycopg.connect(dsn_admin)
        try:
            fila = goals_write.edita_goal(
                conn_admin, goal_id, harvest_campaign_id="9003", updated_at=T_EDITADO
            )
        finally:
            conn_admin.close()
        assert fila["harvest_campaign_id"] == "9003"

        # limpieza: los TRES a NULL
        conn_admin = psycopg.connect(dsn_admin)
        try:
            fila = goals_write.edita_goal(
                conn_admin, goal_id, harvest_limpia=True, updated_at=T_EDITADO
            )
            with pytest.raises(goals_write.GoalInvalido, match="harvest_limpia"):
                goals_write.edita_goal(
                    conn_admin,
                    goal_id,
                    harvest_limpia=True,
                    harvest_campaign_id="9002",
                    updated_at=T_EDITADO,
                )
        finally:
            conn_admin.close()
        assert fila["harvest_campaign_id"] is None
        assert fila["harvest_ad_group_id"] is None
        assert fila["harvest_default_bid"] is None
        en_db = conn.execute(
            "SELECT harvest_campaign_id, harvest_ad_group_id, harvest_default_bid"
            " FROM ads_optimizer_goal WHERE id = %s",
            (goal_id,),
        ).fetchone()
        assert en_db == (None, None, None)


def _relleno_calendario(conn, ag) -> None:
    """M.3: keyword PAUSED con ceros 05-24..08-21 (calendario completo para
    los tramos de niveles_v3)."""
    run_id = conn.execute("SELECT id FROM ingest_run LIMIT 1").fetchone()[0]
    relleno = _entidad(
        conn, "amazon_us", "keyword", "9999", parent=ag, match_type="EXACT", keyword_text="relleno"
    )
    _estado(conn, relleno, synced_at=DECIDED_AT - dt.timedelta(hours=4), status="PAUSED")
    for fecha in _rango(dt.date(2026, 5, 24), dt.date(2026, 8, 21)):
        _metrica(
            conn, run_id, relleno, fecha, _obs(fecha), cost="0", ad_revenue="0", clicks=0, orders=0
        )


@_skip_db
def test_edicion_visible_al_ciclo_siguiente_con_rastro():
    """DoD: siembro el goal de plataforma con target A (25), EDITO a B (20)
    por el camino unico y corro UN ciclo real: la decision del motor lleva
    inputs.target_acos_pct_usado == B y congela el goal con B — la fuente del
    ciclo (_SQL_GOALS de app/cycle) lee la fila EDITADA (regla 2). Con B=20 el
    recorte sigue disparando (ACoS 36% sobre el target 20), asi que la
    decision bid existe y su unico cambio es el target."""
    with _db_con_rol_admin("orbit_g_cycle") as (conn, dsn_admin, _dsn_l):
        # M.3: politica niveles_v3 + relleno de calendario (la kw 9201 emite
        # bid bajo el motor nuevo; el objeto del test es el target editado).
        ids = _siembra_maestra(
            conn, settings={"ads_bid_politica_amazon_us": "niveles_v3"}
        )  # goal de plataforma target 25, escalera shadow
        _relleno_calendario(conn, ids["ag"])
        goal_id = conn.execute(
            "SELECT id FROM ads_optimizer_goal WHERE scope = 'platform'"
        ).fetchone()[0]
        conn_admin = psycopg.connect(dsn_admin)
        try:
            fila = goals_write.edita_goal(
                conn_admin, goal_id, target_acos_pct=Decimal("20"), updated_at=T_EDITADO
            )
        finally:
            conn_admin.close()
        assert fila["target_acos_pct"] == "20.00"

        from app import cycle as ciclo

        res = ciclo.corre_ciclo(
            conn,
            platform="amazon_us",
            owner="test-goals:1",
            decided_at=DECIDED_AT,
            heartbeat_cada=1,
        )
        assert res.status == "done", res.notes

        inputs = conn.execute(
            "SELECT inputs FROM decision WHERE cycle_id = %s AND ad_entity_id = %s"
            " AND kind = 'bid'",
            (res.cycle_id, ids["kw_bid"]),
        ).fetchone()[0]
        assert inputs["target_acos_pct_usado"] == "20.00", (
            "la decision del ciclo POST-edicion congela el target EDITADO, no el sembrado"
        )
        assert inputs["goal"]["target_acos_pct"] == "20.00"
        # M.3: con B=20 el recorte sigue disparando (ACoS 36 % sobre el
        # target con el grupo en sangrado) bajo el motivo nuevo.
        assert inputs["motivo"] == "grupo_sangra_vendedora"


@_skip_db
def test_endpoint_pg_happy_path_con_harvest(tmp_path, monkeypatch):
    """Integracion del endpoint contra PG16 real con el ROL admin (como
    produccion): 200, la fila actualizada en el shape de GET /goals y la
    terna harvest visible; updated_at en la respuesta == el instante del
    servidor (isoformat)."""
    with _db_con_rol_admin("orbit_g_ep") as (conn, dsn_admin, _dsn_l):
        goal_id = _siembra_goal_plataforma(conn)
        _secrets_token(tmp_path, monkeypatch)
        monkeypatch.setenv("ORBIT_DSN_ADMIN", dsn_admin)

        resp = TestClient(app).post(
            f"/api/ads-optimizer/goals/{goal_id}",
            json={
                "target_acos_pct": "18",
                "enabled": True,
                "harvest_campaign_id": "9002",
                "harvest_ad_group_id": "9102",
                "harvest_default_bid": "0.75",
            },
            headers={"x-orbit-token": TOKEN},
        )
        assert resp.status_code == 200, resp.text
        cuerpo = resp.json()
        assert cuerpo["id"] == goal_id
        assert cuerpo["target_acos_pct"] == "18.00"
        assert cuerpo["harvest_default_bid"] == "0.7500"
        assert dt.datetime.fromisoformat(cuerpo["updated_at"]) > T_SEMBRADO

        en_db = conn.execute(
            "SELECT target_acos_pct, harvest_campaign_id FROM ads_optimizer_goal WHERE id = %s",
            (goal_id,),
        ).fetchone()
        assert en_db == (Decimal("18.00"), "9002")


@_skip_db
def test_endpoint_pg_harvest_incompleto_422_sin_tocar_la_fila(tmp_path, monkeypatch):
    """422 con motivo y la fila queda INTACTA (la pre-validacion corre ANTES
    del UPDATE): ni target ni updated_at se movieron."""
    with _db_con_rol_admin("orbit_g_ep422") as (conn, dsn_admin, _dsn_l):
        goal_id = _siembra_goal_plataforma(conn)
        _secrets_token(tmp_path, monkeypatch)
        monkeypatch.setenv("ORBIT_DSN_ADMIN", dsn_admin)

        resp = TestClient(app).post(
            f"/api/ads-optimizer/goals/{goal_id}",
            json={"target_acos_pct": "18", "harvest_campaign_id": "9002"},
            headers={"x-orbit-token": TOKEN},
        )
        assert resp.status_code == 422
        assert "harvest" in resp.json()["detail"]
        en_db = conn.execute(
            "SELECT target_acos_pct, updated_at FROM ads_optimizer_goal WHERE id = %s",
            (goal_id,),
        ).fetchone()
        assert en_db == (Decimal("25"), T_SEMBRADO)


@_skip_db
def test_endpoint_pg_body_vacio_422_sin_re_sellar_la_fila(tmp_path, monkeypatch):
    """#2 (regresion review 3.2, edita_goal REAL sin mock): body {} NO es
    edicion — 422 'edicion vacia' (antes re-sellaba la fila con 200: un
    updated_at movido sin ningun cambio real). La fila queda intacta."""
    with _db_con_rol_admin("orbit_g_vacio") as (conn, dsn_admin, _dsn_l):
        goal_id = _siembra_goal_plataforma(conn)
        _secrets_token(tmp_path, monkeypatch)
        monkeypatch.setenv("ORBIT_DSN_ADMIN", dsn_admin)

        resp = TestClient(app).post(
            f"/api/ads-optimizer/goals/{goal_id}", json={}, headers={"x-orbit-token": TOKEN}
        )
        assert resp.status_code == 422, resp.text
        assert "Nada que cambiar" in resp.json()["detail"]
        en_db = conn.execute(
            "SELECT target_acos_pct, updated_at FROM ads_optimizer_goal WHERE id = %s",
            (goal_id,),
        ).fetchone()
        assert en_db == (Decimal("25"), T_SEMBRADO), "un body vacio no mueve NADA de la fila"


@_skip_db
def test_endpoint_pg_body_con_mode_422_y_fila_intacta(tmp_path, monkeypatch):
    """Decision sellada: POST /goals/{id} NO expone `mode` (el modo cambia
    solo desde shell admin con ceremonia). Un body con `mode` cae como
    extra ignorado y, sin otro campo, es 422 'edicion vacia' — la fila
    queda intacta (mode y updated_at sin mover)."""
    with _db_con_rol_admin("orbit_g_nomode") as (conn, dsn_admin, _dsn_l):
        goal_id = _siembra_goal_plataforma(conn)
        _secrets_token(tmp_path, monkeypatch)
        monkeypatch.setenv("ORBIT_DSN_ADMIN", dsn_admin)

        resp = TestClient(app).post(
            f"/api/ads-optimizer/goals/{goal_id}",
            json={"mode": "live"},
            headers={"x-orbit-token": TOKEN},
        )
        assert resp.status_code == 422, resp.text
        en_db = conn.execute(
            "SELECT mode, updated_at FROM ads_optimizer_goal WHERE id = %s",
            (goal_id,),
        ).fetchone()
        assert en_db == ("shadow", T_SEMBRADO), "el endpoint no mueve mode ni re-sella"


@_skip_db
def test_endpoint_pg_mode_con_otro_campo_200_pero_mode_ignorado(tmp_path, monkeypatch):
    """`mode` en el body con otro campo valido: 200 (CuerpoGoal es
    extra=ignore, como pinza `test_endpoint_goals_happy_path` con
    `campo_ajeno`), el otro campo SI cambia y `mode` queda intacto.
    Sin riesgo de datos: el endpoint jamas mueve el modo."""
    with _db_con_rol_admin("orbit_g_mixmode") as (conn, dsn_admin, _dsn_l):
        goal_id = _siembra_goal_plataforma(conn)
        _secrets_token(tmp_path, monkeypatch)
        monkeypatch.setenv("ORBIT_DSN_ADMIN", dsn_admin)

        resp = TestClient(app).post(
            f"/api/ads-optimizer/goals/{goal_id}",
            json={"mode": "live", "target_acos_pct": "33"},
            headers={"x-orbit-token": TOKEN},
        )
        assert resp.status_code == 200, resp.text
        en_db = conn.execute(
            "SELECT mode, target_acos_pct, updated_at FROM ads_optimizer_goal WHERE id = %s",
            (goal_id,),
        ).fetchone()
        assert en_db[0] == "shadow", "el endpoint no mueve mode aunque venga en el body"
        assert en_db[1] == Decimal("33")
        assert en_db[2] != T_SEMBRADO


@_skip_db
def test_endpoint_pg_harvest_whitespace_422_sin_tocar_la_fila(tmp_path, monkeypatch):
    """#1 (cadena de espacios, edita_goal REAL): pydantic la deja pasar
    (min_length=1); la rechaza el camino unico antes del UPDATE — la fila
    queda intacta."""
    with _db_con_rol_admin("orbit_g_ws") as (conn, dsn_admin, _dsn_l):
        goal_id = _siembra_goal_plataforma(conn)
        _secrets_token(tmp_path, monkeypatch)
        monkeypatch.setenv("ORBIT_DSN_ADMIN", dsn_admin)

        resp = TestClient(app).post(
            f"/api/ads-optimizer/goals/{goal_id}",
            json={"harvest_ad_group_id": "   "},
            headers={"x-orbit-token": TOKEN},
        )
        assert resp.status_code == 422, resp.text
        assert "harvest_ad_group_id" in resp.json()["detail"]
        en_db = conn.execute(
            "SELECT harvest_ad_group_id, updated_at FROM ads_optimizer_goal WHERE id = %s",
            (goal_id,),
        ).fetchone()
        assert en_db == (None, T_SEMBRADO)


# ---------------------------------------------------------------------------
# crea_goal: alta de goal de campana (FABRICA 01 tarea 4)
# ---------------------------------------------------------------------------

T_CREADO = dt.datetime(2026, 9, 5, 12, 0, tzinfo=dt.UTC)


def _kw_crea(**cambios):
    base = dict(
        ad_entity_id=1,
        target_acos_pct=Decimal("19.10"),
        bid_currency="MXN",
        mode="shadow",
        harvest_campaign_id="c-exact",
        harvest_ad_group_id="ag-exact",
        harvest_default_bid=Decimal("6.00"),
        created_at=T_CREADO,
    )
    base.update(cambios)
    return base


class _ConnMuda:
    """Fail-closed: la validacion pura de crea_goal NO abre SQL — cualquier
    execute revienta el test. (`_ConnFake` de test_api_write solo expone
    `close`: no tiene `execute` ni `ejecutadas`, asi que la guarda es este
    fake local.)"""

    row_factory = None

    def execute(self, *a):
        raise AssertionError("SQL prohibido en la validacion pura de crea_goal")


def test_crea_goal_valida_sin_io():
    """Validacion PURA antes de tocar la base: modo fuera de shadow/live,
    target <= 0, bid <= 0, ids vacios, moneda desconocida y created_at naive.
    Si cualquier rama abriera SQL, _ConnMuda.execute ya revento."""
    conn = _ConnMuda()
    for malo in (
        _kw_crea(mode="off"),
        _kw_crea(mode="LIVE"),
        _kw_crea(target_acos_pct=Decimal("0")),
        _kw_crea(harvest_default_bid=Decimal("-1")),
        _kw_crea(harvest_campaign_id="  "),
        _kw_crea(harvest_ad_group_id=""),
        _kw_crea(target_acos_pct=Decimal("Infinity")),
    ):
        with pytest.raises(goals_write.GoalInvalido):
            goals_write.crea_goal(conn, **malo)
    with pytest.raises(goals_write.GoalInvalido, match="moneda"):
        goals_write.crea_goal(conn, **_kw_crea(bid_currency="EUR"))
    with pytest.raises(ValueError, match="created_at"):
        goals_write.crea_goal(conn, **_kw_crea(created_at=dt.datetime(2026, 9, 5, 12, 0)))
    # nada que afirmar sobre la conexion: _ConnMuda.execute revienta solo


@_skip_db
@pytest.mark.parametrize(
    ("plataforma", "moneda", "piso", "techo"),
    [
        ("amazon_mx", "MXN", Decimal("1.00"), Decimal("45.00")),
        ("amazon_us", "USD", Decimal("0.10"), Decimal("2.50")),
    ],
)
def test_crea_goal_inserta_con_defaults_de_su_moneda_y_terna_completa(
    plataforma, moneda, piso, techo
):
    """PG real: INSERT de goal de campana con floor/ceiling de
    DEFAULTS_POR_MONEDA de SU moneda (MXN 1.00/45.00; USD 0.10/2.50, jamas
    1.00/45.00), enabled, mode, bid_currency persistida y la terna harvest
    completa; created_at/updated_at = el instante pasado. D-GLM-4-5-6: el caso
    USD es la prueba commiteada que antes faltaba (solo se probaba MXN)."""
    from test_cycle import _db_temporal, _entidad

    with _db_temporal("orbit_goals_crea") as (conn, _):
        camp = _entidad(conn, plataforma, "campaign", "c-1")
        fila = goals_write.crea_goal(conn, **_kw_crea(ad_entity_id=camp, bid_currency=moneda))
        assert Decimal(fila["bid_floor"]) == piso
        assert Decimal(fila["bid_ceiling"]) == techo
        assert fila["bid_currency"] == moneda
        assert fila["mode"] == "shadow" and fila["enabled"] is True
        assert fila["harvest_campaign_id"] == "c-exact"
        assert Decimal(fila["harvest_default_bid"]) == Decimal("6.00")
        assert fila["created_at"] == T_CREADO and fila["updated_at"] == T_CREADO
        # segundo goal para la MISMA campana: goal_unico_campana -> GoalInvalido
        with pytest.raises(goals_write.GoalInvalido, match="ya tiene goal"):
            goals_write.crea_goal(conn, **_kw_crea(ad_entity_id=camp, bid_currency=moneda))


@_skip_db
def test_crea_goal_rechaza_entidad_que_no_es_campana():
    """Trigger goal_scope_campana_real traducido a GoalInvalido (no un
    CheckViolation crudo)."""
    from test_cycle import _db_temporal, _entidad

    with _db_temporal("orbit_goals_crea_kind") as (conn, _):
        camp = _entidad(conn, "amazon_mx", "campaign", "c-1")
        ag = _entidad(conn, "amazon_mx", "ad_group", "ag-1", parent=camp)
        with pytest.raises(goals_write.GoalInvalido, match="kind=campaign"):
            goals_write.crea_goal(conn, **_kw_crea(ad_entity_id=ag))


# ---------------------------------------------------------------------------
# mode: edicion del modo del goal (precondicion de D.3)
# ---------------------------------------------------------------------------


@_skip_db
def test_edita_goal_mode_solo_cambia_fila_y_updated_at():
    """`mode` es una columna mas: solo-mode mueve mode y updated_at (el
    sello explicito, mismo contrato que los demas campos)."""
    with _db_con_rol_admin("orbit_g_mode") as (conn, _dsn_admin, _dsn_l):
        goal_id = _siembra_goal_plataforma(conn)
        fila = goals_write.edita_goal(conn, goal_id, mode="off", updated_at=T_EDITADO)
        assert fila["mode"] == "off"
        assert fila["updated_at"] == T_EDITADO
        en_db = conn.execute(
            "SELECT mode, updated_at FROM ads_optimizer_goal WHERE id = %s",
            (goal_id,),
        ).fetchone()
        assert en_db == ("off", T_EDITADO)


@_skip_db
def test_edita_goal_mode_se_combina_con_otros_campos():
    """`mode` se combina libremente: mode + target cambian ambos en el
    mismo UPDATE."""
    with _db_con_rol_admin("orbit_g_mode_amb") as (conn, _dsn_admin, _dsn_l):
        goal_id = _siembra_goal_plataforma(conn)
        fila = goals_write.edita_goal(
            conn, goal_id, mode="live", target_acos_pct=Decimal("19"), updated_at=T_EDITADO
        )
        assert fila["mode"] == "live"
        assert fila["target_acos_pct"] == "19.00"


@_skip_db
def test_edita_goal_mode_los_tres_valores_en_plataforma():
    """Los tres valores del vocabulario valen; un goal de plataforma no
    tiene regla de destino (tambien `live` sin terna)."""
    with _db_con_rol_admin("orbit_g_mode_tres") as (conn, _dsn_admin, _dsn_l):
        goal_id = _siembra_goal_plataforma(conn)
        for modo in ("off", "shadow", "live"):
            fila = goals_write.edita_goal(conn, goal_id, mode=modo, updated_at=T_EDITADO)
            assert fila["mode"] == modo


@_skip_db
def test_edita_goal_live_en_grupo_con_exacta_sin_terna_ok():
    """Regla post-lectura, rama exacta: goal de grupo sin terna pasa a
    `live` porque el grupo resuelve destino (rol category_exact)."""
    from test_fabrica_f2 import _semilla_grupo, db_f2

    with db_f2("orbit_g_mode_exact") as conn:
        g = _semilla_grupo(conn, con_terna=False, mode="shadow")
        camp = g["roles"]["auto_discovery"]["camp"]
        goal_id = conn.execute(
            "SELECT id FROM ads_optimizer_goal WHERE scope = 'campaign' AND ad_entity_id = %s",
            (camp,),
        ).fetchone()[0]
        fila = goals_write.edita_goal(conn, goal_id, mode="live", updated_at=T_EDITADO)
        assert fila["mode"] == "live"


@_skip_db
def test_edita_goal_live_en_grupo_sin_exacta_ni_terna_rechaza():
    """Regla post-lectura: pasar a `live` un goal de grupo sin exacta y
    sin terna es GoalInvalido (un goal en vivo que no puede cosechar
    gasta sin cosechar); la fila queda intacta."""
    from test_fabrica_f2 import _semilla_grupo, db_f2

    with db_f2("orbit_g_mode_sindest") as conn:
        g = _semilla_grupo(conn, con_terna=False, mode="shadow")
        conn.execute(
            "DELETE FROM campana_grupo_rol WHERE grupo_id = %s AND rol = 'category_exact'",
            (g["grupo_id"],),
        )
        camp = g["roles"]["auto_discovery"]["camp"]
        goal_id = conn.execute(
            "SELECT id FROM ads_optimizer_goal WHERE scope = 'campaign' AND ad_entity_id = %s",
            (camp,),
        ).fetchone()[0]
        with pytest.raises(goals_write.GoalInvalido, match="live sin destino de harvest"):
            goals_write.edita_goal(conn, goal_id, mode="live", updated_at=T_EDITADO)
        en_db = conn.execute(
            "SELECT mode FROM ads_optimizer_goal WHERE id = %s",
            (goal_id,),
        ).fetchone()[0]
        assert en_db == "shadow"


@_skip_db
def test_edita_goal_live_en_grupo_sin_exacta_con_terna_efectiva_ok():
    """Regla post-lectura, rama terna: sin exacta en el grupo, una terna
    completa EFECTIVA (puesta en la misma edicion) autoriza el `live`."""
    from test_fabrica_f2 import _semilla_grupo, db_f2

    with db_f2("orbit_g_mode_terna") as conn:
        g = _semilla_grupo(conn, con_terna=False, mode="shadow")
        conn.execute(
            "DELETE FROM campana_grupo_rol WHERE grupo_id = %s AND rol = 'category_exact'",
            (g["grupo_id"],),
        )
        camp = g["roles"]["auto_discovery"]["camp"]
        goal_id = conn.execute(
            "SELECT id FROM ads_optimizer_goal WHERE scope = 'campaign' AND ad_entity_id = %s",
            (camp,),
        ).fetchone()[0]
        fila = goals_write.edita_goal(
            conn,
            goal_id,
            mode="live",
            harvest_campaign_id="c-dest",
            harvest_ad_group_id="ag-dest",
            harvest_default_bid=Decimal("3.00"),
            updated_at=T_EDITADO,
        )
        assert fila["mode"] == "live"
        assert fila["harvest_campaign_id"] == "c-dest"


@_skip_db
def test_edita_goal_mode_live_sobre_bid_solo_en_grupo_escribe():
    """Bid-solo es el estado post-D.2: un goal de grupo en bid-solo pasa
    a `live` (la exacta del grupo le da destino). Sin esto, el tool
    aborta en el primer goal del grupo 1."""
    from test_fabrica_f2 import _semilla_grupo, db_f2

    with db_f2("orbit_g_mode_bslive") as conn:
        g = _semilla_grupo(conn, mode="shadow")
        camp = g["roles"]["auto_discovery"]["camp"]
        goal_id = conn.execute(
            "SELECT id FROM ads_optimizer_goal WHERE scope = 'campaign' AND ad_entity_id = %s",
            (camp,),
        ).fetchone()[0]
        goals_write.edita_goal(
            conn, goal_id, harvest_limpia_destino=True, updated_at=dt.datetime.now(dt.UTC)
        )
        fila = goals_write.edita_goal(conn, goal_id, mode="live", updated_at=T_EDITADO)
        assert fila["mode"] == "live"


@_skip_db
def test_edita_goal_kill_switch_sobre_bid_solo_live_escribe():
    """El kill switch funciona en estado post-D.2: bajar a `shadow` un
    goal live en bid-solo escribe."""
    from test_fabrica_f2 import _semilla_grupo, db_f2

    with db_f2("orbit_g_mode_bskill") as conn:
        g = _semilla_grupo(conn, mode="live")
        camp = g["roles"]["auto_discovery"]["camp"]
        goal_id = conn.execute(
            "SELECT id FROM ads_optimizer_goal WHERE scope = 'campaign' AND ad_entity_id = %s",
            (camp,),
        ).fetchone()[0]
        goals_write.edita_goal(
            conn, goal_id, harvest_limpia_destino=True, updated_at=dt.datetime.now(dt.UTC)
        )
        fila = goals_write.edita_goal(conn, goal_id, mode="shadow", updated_at=T_EDITADO)
        assert fila["mode"] == "shadow"


@_skip_db
def test_edita_goal_cualquier_edicion_sobre_bid_solo_en_grupo_escribe():
    """No solo `mode`: CUALQUIER edicion sobre bid-solo en grupo escribe
    (el estado post-D.2 no congela el goal)."""
    from test_fabrica_f2 import _semilla_grupo, db_f2

    with db_f2("orbit_g_mode_bstarget") as conn:
        g = _semilla_grupo(conn, mode="shadow")
        camp = g["roles"]["auto_discovery"]["camp"]
        goal_id = conn.execute(
            "SELECT id FROM ads_optimizer_goal WHERE scope = 'campaign' AND ad_entity_id = %s",
            (camp,),
        ).fetchone()[0]
        goals_write.edita_goal(
            conn, goal_id, harvest_limpia_destino=True, updated_at=dt.datetime.now(dt.UTC)
        )
        fila = goals_write.edita_goal(
            conn, goal_id, target_acos_pct=Decimal("19"), updated_at=T_EDITADO
        )
        assert fila["target_acos_pct"] == "19.00"


@_skip_db
def test_edita_goal_bid_solo_suelto_sigue_rechazado():
    """Bid-solo sin grupo sigue prohibido (espejo del trigger 0038):
    un suelto o un platform que quedaria bid-solo se rechaza con
    'config de harvest incompleta'."""
    from test_fabrica_f2 import db_f2

    with db_f2("orbit_g_mode_bsrech") as conn:
        camp = conn.execute(
            "INSERT INTO ad_entity (platform, kind, external_id)"
            " VALUES ('amazon_us', 'campaign', 'c-sola') RETURNING id",
        ).fetchone()[0]
        suelto = conn.execute(
            "INSERT INTO ads_optimizer_goal (scope, ad_entity_id, target_acos_pct,"
            " bid_floor, bid_ceiling, bid_currency, enabled, mode)"
            " VALUES ('campaign', %s, 20, 0.10, 2.50, 'USD', true, 'shadow') RETURNING id",
            (camp,),
        ).fetchone()[0]
        with pytest.raises(goals_write.GoalInvalido, match="config de harvest incompleta"):
            goals_write.edita_goal(
                conn, suelto, harvest_default_bid=Decimal("3.00"), updated_at=T_EDITADO
            )
        plat = conn.execute(
            "INSERT INTO ads_optimizer_goal (scope, platform, target_acos_pct, bid_floor,"
            " bid_ceiling, bid_currency, enabled, mode) VALUES ('platform', 'amazon_us',"
            " 20, 0.10, 2.50, 'USD', true, 'shadow') RETURNING id"
        ).fetchone()[0]
        with pytest.raises(goals_write.GoalInvalido, match="config de harvest incompleta"):
            goals_write.edita_goal(
                conn, plat, harvest_default_bid=Decimal("3.00"), updated_at=T_EDITADO
            )


@_skip_db
def test_edita_goal_live_mas_limpia_destino_sin_exacta_rechaza():
    """`live` + `harvest_limpia_destino` en grupo SIN exacta se rechaza:
    la terna EFECTIVA es bid-solo (los NULL nuevos mandan sobre la terna
    vieja), y bid-solo sin exacta no autoriza `live`. Sella contra el
    mutante `cambios.get(col) or fila[col]`, que resucitaria la terna
    vieja y dejaria un live bid-solo sin exacta."""
    from test_fabrica_f2 import _semilla_grupo, db_f2

    with db_f2("orbit_g_mode_limpia") as conn:
        g = _semilla_grupo(conn, mode="shadow")
        conn.execute(
            "DELETE FROM campana_grupo_rol WHERE grupo_id = %s AND rol = 'category_exact'",
            (g["grupo_id"],),
        )
        camp = g["roles"]["auto_discovery"]["camp"]
        goal_id = conn.execute(
            "SELECT id FROM ads_optimizer_goal WHERE scope = 'campaign' AND ad_entity_id = %s",
            (camp,),
        ).fetchone()[0]
        with pytest.raises(goals_write.GoalInvalido, match="live sin destino de harvest"):
            goals_write.edita_goal(
                conn, goal_id, mode="live", harvest_limpia_destino=True, updated_at=T_EDITADO
            )


@_skip_db
def test_edita_goal_live_sobre_bid_solo_sin_exacta_lo_frena_primera_barrera():
    """Bid-solo sin exacta no autoriza `live`: lo frena
    `_valida_live_destino_post_lectura` ('live sin destino'), NO la
    segunda barrera (desde el fix post-D.2, `_valida_pre_editar`
    ADMITE bid-solo en grupo — sin este pin, quitar la primera
    barrera escribiria en silencio)."""
    from test_fabrica_f2 import _semilla_grupo, db_f2

    with db_f2("orbit_g_mode_bssinex") as conn:
        g = _semilla_grupo(conn, mode="shadow", con_terna=False)
        conn.execute(
            "DELETE FROM campana_grupo_rol WHERE grupo_id = %s AND rol = 'category_exact'",
            (g["grupo_id"],),
        )
        camp = g["roles"]["auto_discovery"]["camp"]
        goal_id = conn.execute(
            "SELECT id FROM ads_optimizer_goal WHERE scope = 'campaign' AND ad_entity_id = %s",
            (camp,),
        ).fetchone()[0]
        conn.execute(
            "UPDATE ads_optimizer_goal SET harvest_default_bid = 5 WHERE id = %s", (goal_id,)
        )
        with pytest.raises(goals_write.GoalInvalido, match="live sin destino de harvest"):
            goals_write.edita_goal(conn, goal_id, mode="live", updated_at=T_EDITADO)


@_skip_db
def test_edita_goal_live_en_suelto_sin_grupo_ok():
    """Fuera de grupo no hay regla de destino: un goal suelto pasa a
    `live` con o sin terna (su destino lo resuelven terna/excepcion)."""
    from test_fabrica_f2 import db_f2

    with db_f2("orbit_g_mode_suelto") as conn:
        ids = []
        for ext, terna in (("c-terna", True), ("c-sola", False)):
            camp = conn.execute(
                "INSERT INTO ad_entity (platform, kind, external_id)"
                " VALUES ('amazon_us', 'campaign', %s) RETURNING id",
                (ext,),
            ).fetchone()[0]
            goal_id = conn.execute(
                "INSERT INTO ads_optimizer_goal (scope, ad_entity_id, target_acos_pct,"
                " bid_floor, bid_ceiling, bid_currency, harvest_campaign_id,"
                " harvest_ad_group_id, harvest_default_bid, enabled, mode)"
                " VALUES ('campaign', %s, 20, 0.10, 2.50, 'USD', %s, %s, %s,"
                " true, 'shadow') RETURNING id",
                (
                    camp,
                    "c-dest" if terna else None,
                    "ag-dest" if terna else None,
                    Decimal("3.00") if terna else None,
                ),
            ).fetchone()[0]
            ids.append(goal_id)
        for goal_id in ids:
            fila = goals_write.edita_goal(conn, goal_id, mode="live", updated_at=T_EDITADO)
            assert fila["mode"] == "live"


# ---------------------------------------------------------------------------
# A1: target NULL — los goals de fabrica resuelven por margen_plataforma
# ---------------------------------------------------------------------------


def test_edita_goal_limpia_target_rechaza_combo_con_target_antes_de_leer():
    """`limpia_target` + `target_acos_pct` a la vez es contradiccion (limpiar
    y fijar): se rechaza en puro, antes de leer la fila, simetrico a
    `harvest_limpia` con campos harvest individuales."""
    with pytest.raises(goals_write.GoalInvalido, match="limpia_target"):
        goals_write.edita_goal(
            _CONN_INTOCABLE,
            7,
            target_acos_pct=Decimal("25"),
            limpia_target=True,
            updated_at=T_EDITADO,
        )


@_skip_db
def test_edita_goal_limpia_target_pone_null_y_deja_floor():
    """`limpia_target=True` escribe target NULL y deja `bid_floor` (y el
    resto) intacto: el goal resuelve por `margen_plataforma` al ciclo
    siguiente en vez de cargar el congelado."""
    with _db_con_rol_admin("orbit_g_limpia") as (conn, dsn_admin, _dsn_l):
        goal_id = _siembra_goal_plataforma(conn, target="21.08", floor="0.40", ceiling="2.50")
        conn_admin = psycopg.connect(dsn_admin)
        try:
            fila = goals_write.edita_goal(
                conn_admin, goal_id, limpia_target=True, updated_at=T_EDITADO
            )
        finally:
            conn_admin.close()
        assert fila["target_acos_pct"] is None
        assert fila["bid_floor"] == "0.4000"
        assert fila["bid_ceiling"] == "2.5000"
        en_db = conn.execute(
            "SELECT target_acos_pct, bid_floor, bid_ceiling, updated_at"
            " FROM ads_optimizer_goal WHERE id = %s",
            (goal_id,),
        ).fetchone()
        assert en_db[0] is None
        assert en_db[1] == Decimal("0.4000")
        assert en_db[2] == Decimal("2.5000")
        assert en_db[3] == T_EDITADO


@_skip_db
def test_crea_goal_con_target_none_escribe_null():
    """`crea_goal(target_acos_pct=None)` persiste NULL (la columna ya es
    nullable y el CHECK admite NULL): asi nacen los 5 goals de un grupo sin
    objetivo manual."""
    from test_cycle import _db_temporal, _entidad

    with _db_temporal("orbit_goals_crea_null") as (conn, _):
        camp = _entidad(conn, "amazon_mx", "campaign", "c-1")
        fila = goals_write.crea_goal(conn, **_kw_crea(ad_entity_id=camp, target_acos_pct=None))
        assert fila["target_acos_pct"] is None
        assert fila["bid_floor"] == "1.0000"
        en_db = conn.execute(
            "SELECT target_acos_pct FROM ads_optimizer_goal WHERE id = %s", (fila["id"],)
        ).fetchone()
        assert en_db[0] is None
