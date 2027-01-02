"""tools/fabrica_campanas.py (FABRICA 01, tareas 6-10: plan, mutacion, registro).

SQL contra Postgres REAL (precedente: el %s::platform IndeterminateDatatype
solo lo vio una base de verdad); ventanas pineadas a la fecha UTC; dry-run y
guards sin HTTP; mutacion/registro/reversa con HTTP simulado y Postgres
desechable. Shapes de Amazon: HIPOTESIS hasta la sonda."""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
import os
import socket
import subprocess
import sys
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import httpx
import psycopg
import pytest
from psycopg.rows import tuple_row
from psycopg.types.json import Json
from test_fabrica_migracion import _dsn_propia, _entidad, _ledger_producto, _producto, db_fabrica
from test_schema import _postgres_obligatorio_ausente, _test_dsn

from app.ads.client import AdsClient
from app.ads.config import AdsCredentials
from app.ads.structure_api import PerfilAds
from app.ads.write import MUTATION_REQUEST_TYPES, AdsWriteClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import fabrica_campanas as fc  # noqa: E402

from app import fabrica_datos as fd  # noqa: E402
from app import fabrica_lotes as fl  # noqa: E402
from app import fabrica_motor as fm  # noqa: E402
from app import fabrica_plan as fp  # noqa: E402
from app import fabrica_registro as fr  # noqa: E402

_skip_db = pytest.mark.skipif(_postgres_obligatorio_ausente(), reason="sin Postgres")
# HOY en UTC (D-GLM-6-5): las siembras usan dias bien dentro/fuera de ventana
# para que el cruce de medianoche no flakee la suite.
HOY = dt.datetime.now(dt.UTC).date()
RAIZ = Path(__file__).resolve().parent.parent


def _config(conn, fraccion="0.5", platform="amazon_mx"):
    conn.execute(
        "INSERT INTO config_version (label, settings) VALUES ('t', %s)",
        (Json({f"ads_target_fraccion_margen_{platform}": fraccion}),),
    )


def _run(conn) -> int:
    return conn.execute("INSERT INTO ingest_run (source) VALUES ('t') RETURNING id").fetchone()[0]


def _campana_con_producto(conn, lid, external="c-old", status="ENABLED", platform="amazon_mx"):
    """Campana existente con ad group y product_ad ligado al listing: es
    'campana del producto' para semillas y para el reporte de existentes."""
    camp = _entidad(conn, platform, "campaign", external)
    conn.execute("UPDATE ad_entity SET name = %s WHERE id = %s", (f"vieja {external}", camp))
    conn.execute(
        "INSERT INTO ad_entity_state (ad_entity_id, status, synced_at) VALUES (%s, %s, now())",
        (camp, status),
    )
    ag = _entidad(conn, platform, "ad_group", f"ag-{external}", parent=camp)
    _entidad(conn, platform, "product_ad", f"pa-{external}", parent=ag, listing_id=lid)
    return camp, ag


def _termino(conn, run, origen, texto, fecha, orders, cost, revenue, asin_like=False, obs=1):
    conn.execute(
        "INSERT INTO search_term_observation (platform, ad_entity_id, search_term, metric_date,"
        " observed_at, metric_currency, cost, clicks, orders, ad_revenue, is_asin_like,"
        " ingest_run_id) VALUES ('amazon_mx', %s, %s, %s, %s, 'MXN', %s, 5, %s, %s, %s, %s)",
        (
            origen,
            texto,
            fecha,
            dt.datetime(2026, 9, 1, obs, tzinfo=dt.UTC),
            cost,
            orders,
            revenue,
            asin_like,
            run,
        ),
    )


# ---------------------------------------------------------------------------
# SQL contra Postgres real
# ---------------------------------------------------------------------------


@_skip_db
def test_fraccion_lee_el_setting_vigente_y_aborta_sin_el():
    with db_fabrica("orbit_fab_frac") as conn:
        with pytest.raises(fd.Abortar, match="fraccion"):
            fd._fraccion(conn, "amazon_mx")
        _config(conn, "0.25")
        assert fd._fraccion(conn, "amazon_mx") == Decimal("0.25")
        _config(conn, "abc")  # config CORRUPTA presente: ValueError ruidoso, no abstencion
        with pytest.raises(ValueError):
            fd._fraccion(conn, "amazon_mx")


@_skip_db
def test_terminos_del_producto_colapsan_bitemporal_y_suman_en_ventana():
    """Solo terminos de los AD GROUPS de campanas con product_ad del listing
    (grano unico sellado por la tarea 1 (f)); ultima observacion por
    (origen, termino, dia) (regla 5); ventana [D-105, D-15). Una fila en el
    grano campana NO cuenta: discrimina el UNION (si alguien lo regresa,
    'grano campana' aparece y este test truena)."""
    with db_fabrica("orbit_fab_term") as conn:
        pid, lid = _producto(conn)
        camp, ag = _campana_con_producto(conn, lid)
        _otra, otra_ag = _campana_con_producto(conn, None, external="c-ajena")
        run = _run(conn)
        d = HOY - dt.timedelta(days=40)
        _termino(conn, run, ag, "collar perro", d, 1, 10, 100, obs=1)
        _termino(conn, run, ag, "collar perro", d, 2, 12, 150, obs=2)  # re-observacion: manda
        _termino(conn, run, ag, "collar perro", d + dt.timedelta(days=1), 1, 5, 50)
        _termino(conn, run, ag, "b0zzzzzzzz", d, 1, 1, 10, asin_like=True)
        _termino(conn, run, otra_ag, "ajeno", d, 5, 1, 10)
        _termino(conn, run, ag, "viejo", HOY - dt.timedelta(days=120), 5, 1, 10)
        _termino(conn, run, ag, "inmaduro", HOY - dt.timedelta(days=5), 5, 1, 10)
        _termino(conn, run, camp, "grano campana", d, 5, 1, 10)  # grano que produccion NO tiene
        terminos = {t.texto: t for t in fd._terminos_producto(conn, "amazon_mx", [lid])}
        assert set(terminos) == {"collar perro", "b0zzzzzzzz"}
        assert terminos["collar perro"].orders == 3
        assert terminos["collar perro"].cost == Decimal("17")
        assert terminos["collar perro"].revenue == Decimal("200")
        assert terminos["b0zzzzzzzz"].is_asin_like is True


@_skip_db
def test_terminos_exact_usan_la_ventana_de_cortes():
    """Regla 6: los candidatos a semilla exact maduran con la ventana de
    CORTES del motor ([D-39, D-9)), no con la del margen ([D-105, D-15)):
    un termino de hace 12 dias entra a exact pero no al margen; uno de hace
    5 dias no entra a ninguna (inmaduro)."""
    with db_fabrica("orbit_fab_term2") as conn:
        _pid, lid = _producto(conn)
        _camp, ag = _campana_con_producto(conn, lid)
        run = _run(conn)
        _termino(conn, run, ag, "doce dias", HOY - dt.timedelta(days=12), 2, 10, 100)
        _termino(conn, run, ag, "cinco dias", HOY - dt.timedelta(days=5), 2, 10, 100)
        margen = {t.texto for t in fd._terminos_producto(conn, "amazon_mx", [lid])}
        exact = {
            t.texto
            for t in fd._terminos_producto(
                conn,
                "amazon_mx",
                [lid],
                sql=fd._SQL_TERMINOS_EXACT,
                ventana=fp.VENTANA_CORTES_DIAS,
            )
        }
        assert margen == set()  # ambos mas jovenes que D-15
        assert exact == {"doce dias"}


@_skip_db
@pytest.mark.parametrize("metrica", ["orders", "cost", "revenue"])
@pytest.mark.parametrize("cortes", [False, True], ids=["historial", "exact"])
def test_terminos_incompletos_conservan_none_y_no_siembran_exact(metrica, cortes):
    """SUM sin guarda inventaba un ACoS con datos parciales (revision #176).

    Solo la metrica faltante queda desconocida. Cero no es NULL y una
    reobservacion completa sana el dia antes de agregar la ventana.
    """
    with db_fabrica("orbit_fab_null") as conn:
        _pid, lid = _producto(conn)
        _camp, ag = _campana_con_producto(conn, lid)
        run = _run(conn)
        fecha = HOY - dt.timedelta(days=20)
        parcial = {"orders": 1, "cost": 10, "revenue": 100, metrica: None}
        _termino(conn, run, ag, "incompleto", fecha, **parcial)
        _termino(conn, run, ag, "incompleto", fecha - dt.timedelta(days=1), 2, 10, 100)
        _termino(conn, run, ag, "cero real", fecha, 2, 0, 100)
        _termino(conn, run, ag, "corregido", fecha, **parcial)
        _termino(conn, run, ag, "corregido", fecha, 2, 10, 100, obs=2)

        terminos = fd._terminos_producto(
            conn,
            "amazon_mx",
            [lid],
            sql=fd._SQL_TERMINOS_EXACT if cortes else fd._SQL_TERMINOS,
            ventana=fp.VENTANA_CORTES_DIAS if cortes else fp.VENTANA_DIAS,
        )
        por_texto = {t.texto: t for t in terminos}
        esperado = {"orders": 3, "cost": Decimal("20"), "revenue": Decimal("200")}
        esperado[metrica] = None
        incompleto = por_texto["incompleto"]
        assert (incompleto.orders, incompleto.cost, incompleto.revenue) == (
            esperado["orders"],
            esperado["cost"],
            esperado["revenue"],
        )
        assert por_texto["cero real"].cost == Decimal("0")
        corregido = por_texto["corregido"]
        assert (corregido.orders, corregido.cost, corregido.revenue) == (
            2,
            Decimal("10"),
            Decimal("100"),
        )
        semillas = fp.semillas_desde_terminos(
            terminos, [], [], Decimal("20"), terminos_exact=terminos
        )
        assert semillas.exact == ("cero real", "corregido")
        if metrica == "orders":
            assert "incompleto" not in semillas.keywords


@_skip_db
def test_las_ventanas_no_dependen_del_timezone_de_la_sesion():
    """D-GLM-6-1: el dia de referencia es un parametro UTC calculado en
    Python; si el SQL volviera a CURRENT_DATE, la fecha de la SESION moveria
    la ventana. Se elige una zona cuya fecha local DIFIERE de la UTC en el
    momento de la corrida y se siembran los bordes: HOY-16 dentro, HOY-15
    fuera (ventana del margen [D-105, D-15))."""
    tz = next(
        (
            z
            for z in (
                "Etc/GMT-14",
                "Etc/GMT-13",
                "Etc/GMT-12",
                "Etc/GMT+12",
                "Etc/GMT+11",
            )
            if dt.datetime.now(ZoneInfo(z)).date() != HOY
        ),
        None,
    )
    assert tz is not None, "siempre existe una zona con fecha distinta a la UTC"
    with db_fabrica("orbit_fab_tz") as conn:
        conn.execute(f"SET TIME ZONE '{tz}'")
        _pid, lid = _producto(conn)
        _camp, ag = _campana_con_producto(conn, lid)
        run = _run(conn)
        _termino(conn, run, ag, "dentro", HOY - dt.timedelta(days=16), 1, 1, 10)
        _termino(conn, run, ag, "borde", HOY - dt.timedelta(days=15), 1, 1, 10)
        terminos = {t.texto for t in fd._terminos_producto(conn, "amazon_mx", [lid])}
        assert terminos == {"dentro"}  # 'borde' queda fuera: metric_date < D-15


@_skip_db
def test_biblioteca_y_existentes():
    with db_fabrica("orbit_fab_bib") as conn:
        pid, lid = _producto(conn)
        conn.execute(
            "INSERT INTO keyword_biblioteca (tipo_producto, platform, texto, origen, orders)"
            " VALUES ('collar_perro', 'amazon_mx', 'con ventas', 'x', 2),"
            " ('collar_perro', 'amazon_mx', 'sin ventas', 'x', 0),"
            " ('otro_tipo', 'amazon_mx', 'ajena', 'x', 5)"
        )
        conn.execute(
            "INSERT INTO negative_biblioteca (tipo_producto, platform, texto, origen)"
            " VALUES ('collar_perro', 'amazon_mx', 'gato', 'x')"
        )
        kws, negs = fd._biblioteca(conn, "collar_perro", "amazon_mx")
        assert kws == ["con ventas"] and negs == ["gato"]
        _campana_con_producto(conn, lid, external="c-old", status="PAUSED")
        existentes = fd._existentes(conn, "amazon_mx", [lid])
        assert [(e["external_id"], e["status"]) for e in existentes] == [("c-old", "PAUSED")]


# ---------------------------------------------------------------------------
# Dry-run sin HTTP (conexion falsa)
# ---------------------------------------------------------------------------


class _ConnFalsa:
    """Sirve el plan enlatado por consulta y GRABA escrituras + commits +
    closes: el dry-run debe ser solo lectura y cerrar su conexion.

    D-GLM-7-10-4: kwargs opcionales para mutacion/registro/reversa sin romper
    el dry-run. RETURNING sintetico en INSERT de paso (id incremental) y
    campana_grupo (id=1)."""

    def __init__(
        self,
        *,
        settings=None,
        publicaciones=(),
        terminos=(),
        terminos_exact=None,
        biblioteca=([], []),
        existentes=(),
        secuencia=None,
        lote_fila=None,
        pendientes=(),
        pasos_ledger=(),
        grupo=(),
        lote_platform="amazon_mx",
        goals=(),
        familias_productos=(),
        productos_de_listings=(),
    ):
        self.settings = settings
        self.publicaciones = list(publicaciones)
        self.terminos = list(terminos)
        # candidatos a exact (ventana de cortes): por default los mismos terminos
        self.terminos_exact = list(terminos) if terminos_exact is None else list(terminos_exact)
        self.biblioteca = biblioteca
        self.existentes = list(existentes)
        self.secuencia = secuencia
        self.lote_fila = lote_fila
        self.pendientes = list(pendientes)
        self.pasos_ledger = list(pasos_ledger)
        self.grupo = list(grupo)
        self.lote_platform = lote_platform
        self.goals = list(goals)
        self.familias_productos = list(familias_productos)
        self.productos_de_listings = list(productos_de_listings)
        self.escrituras = []  # (sql plano, params)
        self.commits = 0
        self.closes = 0
        self.rollbacks = 0
        self._paso_seq = 0
        self.row_factory = None

    def execute(self, sql, params=None):
        plano = " ".join(str(sql).split())
        bajo = plano.lower()
        if self.secuencia is not None:
            self.secuencia.append(("sql", plano))
        if bajo.startswith(("insert", "update", "delete")):
            self.escrituras.append((plano, params))
            if "insert into fabrica_lote_paso" in bajo:
                self._paso_seq += 1
                return _Cursor([(self._paso_seq,)])
            if "insert into campana_grupo " in bajo:
                return _Cursor([(1,)])
            return _Cursor([])
        if "percentile_cont(0.9)" in bajo:
            # W-N: presupuesto_p90 sin campanas ENABLED en la moneda.
            return _Cursor([(None,)])
        if "from config_version" in bajo:
            return _Cursor([(1, self.settings)] if self.settings is not None else [])
        if "from listing l" in bajo and "join product p" in bajo:
            return _Cursor(self.publicaciones)
        # A2: productos de los listings (vacio = sin etiqueta, camino viejo).
        if "from listing l" in bajo:
            return _Cursor(self.productos_de_listings)
        if "from producto_familia" in bajo:
            return _Cursor(self.familias_productos)
        if "ventana_cortes" in bajo:  # _SQL_TERMINOS_EXACT (ventana de cortes)
            return _Cursor(self.terminos_exact)
        if "search_term_observation" in bajo:
            return _Cursor(self.terminos)
        if "from keyword_biblioteca" in bajo:
            return _Cursor([(t,) for t in self.biblioteca[0]])
        if "from negative_biblioteca" in bajo:
            return _Cursor([(t,) for t in self.biblioteca[1]])
        if "ad_entity_state" in bajo and "product_ad" in bajo:
            return _Cursor(self.existentes)
        if "max(orden)" in bajo:
            # R09-I: _desarmar fija ctx.orden con el maximo del lote.
            return _Cursor([(0,)])
        if "from fabrica_lote_paso" in bajo and "left join campana_grupo" in bajo:
            return _Cursor(self.grupo)
        if "from fabrica_lote_paso" in bajo and "join fabrica_lote" in bajo:
            return _Cursor(self._pendientes_filtrados(params))
        if "from fabrica_lote_paso" in bajo and "recurso in" in bajo:
            return _Cursor(self.pendientes)
        if "from fabrica_lote_paso" in bajo and "request_payload" in bajo:
            return _Cursor(self.pasos_ledger)
        if "from fabrica_lote" in bajo and "plan" in bajo:
            return _Cursor([self.lote_fila] if self.lote_fila is not None else [])
        if "pg_try_advisory_lock" in bajo or "pg_advisory_unlock" in bajo:
            return _Cursor([(True,)])
        if bajo.startswith("select estado from fabrica_lote"):
            return _Cursor([])
        if "from fabrica_lote" in bajo and "platform" in bajo:
            return _Cursor([(self.lote_platform,)])
        if "from ads_optimizer_goal" in bajo:
            return _Cursor(self.goals)
        if "from ad_entity" in bajo:
            return _Cursor([])
        raise AssertionError(f"SQL inesperado: {plano[:140]}")

    def _pendientes_filtrados(self, params):
        """_SQL_PENDIENTES: (lote, lote, plataforma, plataforma). Filtra en
        el fake para que el aislamiento MX/US no dependa de Postgres."""
        filas = list(self.pendientes)
        if not params or len(params) < 4:
            return filas
        lote, _lote2, plataforma, _plat2 = params[0], params[1], params[2], params[3]
        out = []
        for fila in filas:
            if lote is not None and fila[1] != lote:
                continue
            if plataforma is not None and fila[3] != plataforma:
                continue
            out.append(fila)
        return out

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def close(self):
        self.closes += 1


class _Cursor:
    def __init__(self, filas):
        self._filas = list(filas)

    def fetchone(self):
        return self._filas[0] if self._filas else None

    def fetchall(self):
        return list(self._filas)


# Fila de _SQL_PUBLICACIONES: (listing_id, product_id, asin, seller_sku, margen)
FILA_PUBLICACION = (11, 1, "B0AAAAAAAA", "SS-1", Decimal("38.20"))
ARGS_BASE = [
    "--plataforma",
    "amazon_mx",
    "--tipo-producto",
    "collar_perro",
    "--nombre-base",
    "Collar reflectante",
    "--listing-ids",
    "11",
    "--modo",
    "shadow",
    "--budget-auto",
    "150",
    "--budget-phrase",
    "120",
    "--budget-product",
    "120",
    "--budget-broad",
    "120",
    "--budget-exact",
    "150",
    "--bid-auto",
    "4.50",
    "--bid-phrase",
    "5.00",
    "--bid-product",
    "5.00",
    "--bid-broad",
    "4.00",
    "--bid-exact",
    "6.00",
]


def test_parametros_conservan_fuente_y_ternas_amazon_en_plan():
    args = fc._parser().parse_args(ARGS_BASE)
    args.fuente_bid_exact = "amazon_v4"
    args.recomendaciones_exact = [
        {
            "tipo": "KEYWORD_EXACT_MATCH",
            "valor": "arras",
            "minimo": "8.58",
            "sugerido": "9.80",
            "maximo": "11.37",
        }
    ]

    parametro = fd._parametros(args)["category_exact"]
    assert parametro.fuente_bid == "amazon_v4"
    assert parametro.recomendaciones == (
        fp.Recomendacion(
            fp.Expresion("KEYWORD_EXACT_MATCH", "arras"),
            Decimal("8.58"),
            Decimal("9.80"),
            Decimal("11.37"),
        ),
    )


def _frontera_lectura(monkeypatch, conn_read):
    monkeypatch.setenv("ORBIT_DSN_READ", "dsn-read")
    monkeypatch.setattr(fc, "connect", lambda dsn: {"dsn-read": conn_read}[dsn])


def _sin_red(monkeypatch):
    """Cualquier intento de socket (HTTP incluido) revienta (test D)."""

    def _revienta(*args, **kwargs):
        raise AssertionError("HTTP/red prohibidos en el dry-run de la tarea 6")

    monkeypatch.setattr(socket, "socket", _revienta)


def test_dry_run_imprime_plan_huella_y_no_abre_http(monkeypatch, capsys):
    conn = _ConnFalsa(
        settings={"ads_target_fraccion_margen_amazon_mx": "0.5"},
        publicaciones=[FILA_PUBLICACION],
        terminos=[("collar perro", False, 3, Decimal("10"), Decimal("100"))],
        biblioteca=(["collar led"], ["gato"]),
        existentes=[("c-old", "vieja", "PAUSED")],
    )
    _frontera_lectura(monkeypatch, conn)
    _sin_red(monkeypatch)  # cualquier HTTP revienta
    monkeypatch.setattr(sys, "argv", ["fabrica_campanas.py", *ARGS_BASE])
    assert fc.main() == 0
    salida = capsys.readouterr().out
    assert "target=19.10" in salida and "semillas=" in salida
    assert "huella del conjunto:" in salida
    eventos = [json.loads(linea) for linea in salida.splitlines() if linea.startswith("{")]
    assert any(e["evento"] == "dry_run" and e["existentes"] == 1 for e in eventos)
    assert conn.escrituras == [] and conn.commits >= 1 and conn.closes >= 1  # solo lectura y cierra


def test_dry_run_dice_semillas_cero_explicito(monkeypatch, capsys):
    conn = _ConnFalsa(
        settings={"ads_target_fraccion_margen_amazon_mx": "0.5"}, publicaciones=[FILA_PUBLICACION]
    )
    _frontera_lectura(monkeypatch, conn)
    monkeypatch.setattr(sys, "argv", ["fabrica_campanas.py", *ARGS_BASE])
    assert fc.main() == 0
    salida = capsys.readouterr().out
    assert "category_phrase" in salida and "semillas=0" in salida


def test_cli_v2_sin_target_acos_deriva_margen_y_declara_linea(monkeypatch, capsys):
    """A1: --target-acos es opcional; sin el, el CLI deriva margen_medido y
    el dry-run declara la linea de margen de plataforma (goals NULL)."""
    conn = _ConnFalsa(
        settings={"ads_target_fraccion_margen_amazon_mx": "0.5"},
        publicaciones=[FILA_PUBLICACION],
        biblioteca=([], []),
    )
    _frontera_lectura(monkeypatch, conn)
    _sin_red(monkeypatch)
    monkeypatch.setattr(sys, "argv", ["fabrica_campanas.py", *ARGS_BASE])
    assert fc.main() == 0
    salida = capsys.readouterr().out
    assert fp.TEXTO_TARGET_MARGEN_PLATAFORMA in salida
    assert "origen=margen_medido" in salida
    assert conn.escrituras == []


def test_cli_v2_con_target_acos_muestra_fijo_sin_linea_de_margen(monkeypatch, capsys):
    """Con manual confirmado, el dry-run muestra el numero fijo, no la linea."""
    args = [*ARGS_BASE, "--target-acos", "25.00"]
    conn = _ConnFalsa(
        publicaciones=[(11, 1, "B0AAAAAAAA", "SS-1", None)],
        biblioteca=([], []),
    )
    _frontera_lectura(monkeypatch, conn)
    _sin_red(monkeypatch)
    monkeypatch.setattr(sys, "argv", ["fabrica_campanas.py", *args])
    assert fc.main() == 0
    salida = capsys.readouterr().out
    assert "target=25.00" in salida
    assert fp.TEXTO_TARGET_MARGEN_PLATAFORMA not in salida
    assert conn.escrituras == []


def test_cli_v2_rechaza_manual_fuera_de_forma(monkeypatch):
    """F2 AI-review PR #381: 25.123 (en banda, 3 decimales) se rechaza con
    el mensaje de forma, igual que /plan, sin escribir nada."""
    args = [*ARGS_BASE, "--target-acos", "25.123"]
    conn = _ConnFalsa(
        publicaciones=[(11, 1, "B0AAAAAAAA", "SS-1", None)],
        biblioteca=([], []),
    )
    _frontera_lectura(monkeypatch, conn)
    _sin_red(monkeypatch)
    monkeypatch.setattr(sys, "argv", ["fabrica_campanas.py", *args])
    with pytest.raises(fd.Abortar, match="NUMERIC"):
        fc.main()
    assert conn.escrituras == []


@pytest.mark.parametrize("valor", ["0", "70"])
def test_cli_v2_rechaza_manual_fuera_de_banda(monkeypatch, valor):
    """0 y 70 se rechazan con el mensaje de la banda, sin escribir nada."""
    args = [*ARGS_BASE, "--target-acos", valor]
    conn = _ConnFalsa(
        publicaciones=[(11, 1, "B0AAAAAAAA", "SS-1", None)],
        biblioteca=([], []),
    )
    _frontera_lectura(monkeypatch, conn)
    _sin_red(monkeypatch)
    monkeypatch.setattr(sys, "argv", ["fabrica_campanas.py", *args])
    with pytest.raises(fd.Abortar, match="entre 10 % y 45 %"):
        fc.main()
    assert conn.escrituras == []


def test_cli_v2_manual_normaliza_listing_sin_margen_sin_http(monkeypatch, capsys):
    args = ARGS_BASE.copy()
    args[args.index("--listing-ids") + 1] = "11,12"
    args.extend(["--target-acos", "25.00"])
    conn = _ConnFalsa(
        publicaciones=[
            (11, 1, "B0AAAAAAAA", "SS-1", None),
            (12, 1, "B0AAAAAAAB", "SS-2", Decimal("-5")),
        ],
        biblioteca=([], []),
    )
    _frontera_lectura(monkeypatch, conn)
    _sin_red(monkeypatch)
    monkeypatch.setattr(sys, "argv", ["fabrica_campanas.py", *args])
    assert fc.main() == 0
    salida = capsys.readouterr().out
    assert "target=25.00" in salida
    assert "publicacion=11" in salida and "margen=None" in salida
    assert "publicacion=12" in salida and "margen=-5" in salida
    assert conn.escrituras == []


def test_cli_v2_rechaza_asin_ausente_antes_de_http(monkeypatch):
    args = [*ARGS_BASE, "--target-acos", "25.00"]
    conn = _ConnFalsa(publicaciones=[(11, 1, "", "SS-1", None)], biblioteca=([], []))
    _frontera_lectura(monkeypatch, conn)
    _sin_red(monkeypatch)
    monkeypatch.setattr(sys, "argv", ["fabrica_campanas.py", *args])
    with pytest.raises(fd.Abortar, match="ASIN"):
        fc.main()
    assert conn.escrituras == []


def test_cli_v2_dry_run_muestra_semillas_y_procedencia_reales(monkeypatch, capsys):
    args = [*ARGS_BASE, "--target-acos", "25.00"]
    conn = _ConnFalsa(
        publicaciones=[(11, 1, "B0AAAAAAAA", "SS-1", None)],
        biblioteca=(["semilla real"], ["bloquear"]),
    )
    _frontera_lectura(monkeypatch, conn)
    _sin_red(monkeypatch)
    monkeypatch.setattr(sys, "argv", ["fabrica_campanas.py", *args])
    assert fc.main() == 0
    salida = capsys.readouterr().out
    assert "category_phrase: budget=120 bid=5.00 target=25.00 origen=manual_lanzamiento" in salida
    assert "fuente_bid=manual" in salida
    assert "category_phrase: budget=120" in salida and "semillas=1" in salida
    assert "category_broad: budget=120" in salida and "semillas=1" in salida
    assert "auto_discovery: budget=150" in salida and "semillas=1" in salida
    assert "procedencia=manual_lanzamiento confirmado" in salida
    assert conn.escrituras == []


@pytest.mark.parametrize("margen", [None, Decimal("0"), Decimal("-5"), Decimal("5")])
def test_plan_v2_margen_medido_rechaza_margen_no_rentable_sin_http(monkeypatch, margen):
    parsed = fc._parser().parse_args(ARGS_BASE)
    parsed.origen_objetivo = "margen_medido"
    conn = _ConnFalsa(
        settings={"ads_target_fraccion_margen_amazon_mx": "0.5"},
        publicaciones=[(11, 1, "B0AAAAAAAA", "SS-1", margen)],
        biblioteca=([], []),
    )
    _sin_red(monkeypatch)
    with pytest.raises(fd.Abortar, match="manual_lanzamiento"):
        fd._arma_plan(parsed, conn)
    assert conn.escrituras == []


def test_cli_v2_reintento_reutiliza_lote_y_no_duplica_posts(monkeypatch):
    class _ConnLoteDurable(_ConnFalsa):
        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            self.estados_lote = {}

        def execute(self, sql, params=None):
            plano = " ".join(str(sql).split())
            bajo = plano.lower()
            if bajo.startswith("select estado from fabrica_lote"):
                estado = self.estados_lote.get(params[0])
                return _Cursor([] if estado is None else [(estado,)])
            if bajo.startswith("insert into fabrica_lote "):
                self.estados_lote[params[0]] = "planeado"
            elif bajo.startswith("update fabrica_lote "):
                self.estados_lote[params[2]] = params[0]
            return super().execute(sql, params)

    args = ARGS_BASE.copy()
    args[args.index("--listing-ids") + 1] = "11,12"
    args.extend(["--target-acos", "25.00"])
    publicaciones = [
        (11, 1, "B0AAAAAAAA", "SS-1", None),
        (12, 1, "B0AAAAAAAB", "SS-2", Decimal("-5")),
    ]
    plan = fd._arma_plan(
        fc._parser().parse_args(args),
        _ConnFalsa(publicaciones=publicaciones),
    )
    huella = fp.huella_plan_v2(plan)
    secuencia = []
    conn_admin = _ConnLoteDurable(secuencia=secuencia)
    amazon = _Amazon(secuencia=secuencia)
    _frontera_mutacion(
        monkeypatch,
        _ConnFalsa(publicaciones=publicaciones),
        conn_admin,
        amazon,
    )
    argv = [
        "fabrica_campanas.py",
        *args,
        "--acepto-mutacion-real",
        "--esperado",
        "5",
        "--huella",
        huella,
        "--go",
        "go simulado",
    ]
    monkeypatch.setattr(sys, "argv", argv)
    assert fc.main() == 0
    bloqueo = next(
        indice
        for indice, (tipo, valor) in enumerate(secuencia)
        if tipo == "sql" and "pg_try_advisory_lock" in valor.lower()
    )
    lwa = next(indice for indice, evento in enumerate(secuencia) if evento == ("http", "lwa"))
    assert bloqueo < lwa
    pedidos = list(amazon.pedidos)
    with pytest.raises(fd.Abortar, match="ya existe"):
        fc.main()
    assert amazon.pedidos == pedidos
    assert len(amazon.posts("/sp/campaigns")) == 5
    assert len(conn_admin.estados_lote) == 1


def test_sin_fraccion_o_bid_fuera_de_banda_aborta_sin_http(monkeypatch):
    conn = _ConnFalsa(settings={}, publicaciones=[FILA_PUBLICACION])
    _frontera_lectura(monkeypatch, conn)
    _sin_red(monkeypatch)
    monkeypatch.setattr(sys, "argv", ["fabrica_campanas.py", *ARGS_BASE])
    with pytest.raises(fd.Abortar, match="fraccion"):
        fc.main()
    assert conn.closes >= 1
    conn = _ConnFalsa(
        settings={"ads_target_fraccion_margen_amazon_mx": "0.5"}, publicaciones=[FILA_PUBLICACION]
    )
    _frontera_lectura(monkeypatch, conn)
    args = [a if a != "6.00" else "45.01" for a in ARGS_BASE]  # bid-exact sobre el techo MXN
    monkeypatch.setattr(sys, "argv", ["fabrica_campanas.py", *args])
    with pytest.raises(fd.Abortar, match="bid"):
        fc.main()
    assert conn.closes >= 1


def test_modo_es_obligatorio_y_cerrado(monkeypatch):
    sin_modo = ARGS_BASE.copy()
    del sin_modo[sin_modo.index("--modo") : sin_modo.index("--modo") + 2]
    monkeypatch.setattr(sys, "argv", ["fabrica_campanas.py", *sin_modo])
    with pytest.raises(SystemExit):
        fc.main()
    monkeypatch.setattr(
        sys, "argv", ["fabrica_campanas.py", *[a if a != "shadow" else "off" for a in ARGS_BASE]]
    )
    with pytest.raises(SystemExit):
        fc.main()


def test_despacho_prioriza_reconciliar_registrar_y_desarmar(monkeypatch):
    """D-GLM-7-10-2: reconciliar → registrar → desarmar → crear. Reemplaza
    el rechazo temporal de tarea 6; cada camino tiene su test propio."""
    llamados = []

    def _marca(nombre):
        return lambda _args: llamados.append(nombre) or 0

    monkeypatch.setattr(fl, "_reconciliar_cmd", _marca("reconciliar"))
    monkeypatch.setattr(fl, "_registrar_cmd", _marca("registrar"))
    monkeypatch.setattr(fl, "_desarmar", _marca("desarmar"))
    monkeypatch.setattr(fc, "_crear", _marca("crear"))
    monkeypatch.setattr(
        sys,
        "argv",
        ["fabrica_campanas.py", "--reconciliar", "--registrar", "L1", "--desarmar", "L2"],
    )
    assert fc.main() == 0 and llamados == ["reconciliar"]
    llamados.clear()
    monkeypatch.setattr(
        sys, "argv", ["fabrica_campanas.py", "--registrar", "L1", "--desarmar", "L2"]
    )
    assert fc.main() == 0 and llamados == ["registrar"]
    llamados.clear()
    monkeypatch.setattr(sys, "argv", ["fabrica_campanas.py", "--desarmar", "L2"])
    assert fc.main() == 0 and llamados == ["desarmar"]


def _con_presupuesto(args, monto):
    salida = list(args)
    for rol in ("auto", "phrase", "product", "broad", "exact"):
        salida[salida.index(f"--budget-{rol}") + 1] = monto
    return salida


def test_arreglos04_w_n_el_cli_avisa_por_el_numero_fijo_sin_campanas_activas(monkeypatch):
    """W-N: sin campanas activas en la base, 20000 MXN avisa contra el numero
    fijo (10708 MXN) y ya no rechaza. Solo la conexion falsa de lectura."""
    conn = _ConnFalsa(
        settings={"ads_target_fraccion_margen_amazon_mx": "0.5"},
        publicaciones=[FILA_PUBLICACION],
        biblioteca=([], []),
    )
    _frontera_lectura(monkeypatch, conn)
    args = fc._parser().parse_args(_con_presupuesto(ARGS_BASE, "20000"))
    plan = fd._arma_plan(args, conn)
    avisos = fd.avisos_presupuesto_alto(plan, fc.presupuesto_p90(conn, plan.moneda))
    assert avisos
    assert all("20,000.00 MXN" in aviso for aviso in avisos)
    assert all("no tienes campañas activas en MXN" in aviso for aviso in avisos)


# ---------------------------------------------------------------------------
# CLI end-to-end sobre la DB de pruebas (stdin y archivo)
# ---------------------------------------------------------------------------


@_skip_db
@pytest.mark.parametrize(
    ("plataforma", "moneda", "bid", "budget"),
    [("amazon_mx", "MXN", "5.00", "150"), ("amazon_us", "USD", "0.50", "30")],
)
def test_cli_dry_run_end_to_end_por_stdin_y_por_archivo(plataforma, moneda, bid, budget):
    """El margen del ledger MXN sirve tambien al plan US, cuyos bids son USD."""
    with db_fabrica("orbit_fab_cli") as conn:
        pid, lid = _producto(
            conn, sku="CLI", asin="B0CLICLI01", seller_sku="SS-CLI", platform=plataforma
        )
        _ledger_producto(conn, pid, hoy=HOY, platform=plataforma)
        _config(conn, "0.5", platform=plataforma)
        _campana_con_producto(conn, lid, external="c-vieja", status="PAUSED", platform=plataforma)
        dsn_db = _test_dsn().rsplit("/", 1)[0] + "/" + conn.info.dbname
        args = ARGS_BASE.copy()
        args[args.index("--listing-ids") + 1] = str(lid)
        args[args.index("--plataforma") + 1] = plataforma
        for rol in ("auto", "phrase", "product", "broad", "exact"):
            args[args.index(f"--bid-{rol}") + 1] = bid
            args[args.index(f"--budget-{rol}") + 1] = budget
        env = {k: v for k, v in os.environ.items() if not k.startswith("ORBIT_")}
        env.update(ORBIT_DSN_READ=dsn_db, PYTHONPATH=str(RAIZ), PYTHONIOENCODING="utf-8")
        fuente = (RAIZ / "tools" / "fabrica_campanas.py").read_text(encoding="utf-8")
        for argv in (
            [sys.executable, "-", *args],  # por stdin (como en el contenedor)
            [sys.executable, str(RAIZ / "tools" / "fabrica_campanas.py"), *args],  # por archivo
        ):
            corrida = subprocess.run(
                argv,
                input=fuente,
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
            )
            assert corrida.returncode == 0, corrida.stderr
            assert "huella del conjunto:" in corrida.stdout
            assert f"publicacion={lid}" in corrida.stdout
            assert f"bid={bid}" in corrida.stdout
            assert "target=20.00" in corrida.stdout
            eventos = [
                json.loads(linea) for linea in corrida.stdout.splitlines() if linea.startswith("{")
            ]
            assert any(
                e["evento"] == "dry_run"
                and e["platform"] == plataforma
                and e["target"] == "20.00"
                and e["publicaciones"] == [lid]
                and e["existentes"] == 1
                for e in eventos
            )


@_skip_db
def test_arreglos04_w_n_el_cli_end_to_end_avisa_y_sale_cero():
    """W-N: con 20000 MXN y sin campanas activas, el dry-run del CLI sale 0,
    imprime el aviso contra el numero fijo y conserva la huella del conjunto."""
    with db_fabrica("orbit_fab_cli_techo") as conn:
        pid, lid = _producto(
            conn, sku="CLI", asin="B0CLICLI01", seller_sku="SS-CLI", platform="amazon_mx"
        )
        _ledger_producto(conn, pid, hoy=HOY, platform="amazon_mx")
        _config(conn, "0.5", platform="amazon_mx")
        _campana_con_producto(conn, lid, external="c-vieja", status="PAUSED", platform="amazon_mx")
        dsn_db = _test_dsn().rsplit("/", 1)[0] + "/" + conn.info.dbname
        args = ARGS_BASE.copy()
        args[args.index("--listing-ids") + 1] = str(lid)
        for rol in ("auto", "phrase", "product", "broad", "exact"):
            args[args.index(f"--budget-{rol}") + 1] = "20000"
        env = {k: v for k, v in os.environ.items() if not k.startswith("ORBIT_")}
        env.update(ORBIT_DSN_READ=dsn_db, PYTHONPATH=str(RAIZ), PYTHONIOENCODING="utf-8")
        fuente = (RAIZ / "tools" / "fabrica_campanas.py").read_text(encoding="utf-8")
        corrida = subprocess.run(
            [sys.executable, "-", *args],
            input=fuente,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        assert corrida.returncode == 0, corrida.stderr
        assert "20,000.00 MXN" in corrida.stdout
        assert "no tienes campañas activas en MXN" in corrida.stdout
        assert "huella del conjunto:" in corrida.stdout


def test_arreglos04_w_n_la_terminal_pide_la_bandera(monkeypatch, capsys):
    """W-N: la corrida de practica imprime el aviso y sale 0; la que crea,
    sin --acepto-presupuesto-alto, aborta (salida 2) antes de _mutar."""
    conn = _ConnFalsa(
        settings={"ads_target_fraccion_margen_amazon_mx": "0.5"},
        publicaciones=[FILA_PUBLICACION],
        biblioteca=([], []),
    )
    _frontera_lectura(monkeypatch, conn)
    args = _con_presupuesto(ARGS_BASE, "20000")
    monkeypatch.setattr(sys, "argv", ["fabrica_campanas.py", *args])
    assert fc.main() == 0
    salida = capsys.readouterr().out
    assert "20,000.00 MXN" in salida and "huella del conjunto:" in salida

    llamadas = []
    monkeypatch.setattr(fm, "_mutar", lambda *a, **k: llamadas.append(a) or 0)
    argv = [
        *args,
        "--acepto-mutacion-real",
        "--esperado",
        "5",
        "--huella",
        "0" * 64,
        "--go",
        "go simulado",
    ]
    monkeypatch.setattr(sys, "argv", ["fabrica_campanas.py", *argv])
    with pytest.raises(fd.Abortar, match="--acepto-presupuesto-alto"):
        fc.main()
    assert llamadas == []


# ---------------------------------------------------------------------------
# Mutacion (tarea 7): autorizacion, ledger pre-HTTP, readback, detencion
# ---------------------------------------------------------------------------

_CREDS = AdsCredentials(client_id="cid", client_secret="sec", refresh_token="rt")


def _perfil(platform="amazon_mx", profile_id=101):
    moneda = "MXN" if platform == "amazon_mx" else "USD"
    pais = "MX" if platform == "amazon_mx" else "US"
    return PerfilAds(
        profile_id=profile_id,
        country=pais,
        currency_code=moneda,
        account_type="seller",
        valid_payment_method=True,
        account_name="t",
        aceptado=True,
        platform=platform,
        moneda=moneda,
        motivo=None,
    )


class _Amazon:
    """MockTransport: LWA + creates por path (cola) + readbacks por LIST.

    HIPOTESIS hasta la sonda (tarea 11): el 207 con success/error anidado
    lo inventa este mock siguiendo el sello del probe 2.5."""

    def __init__(self, fallar_en=None, readback_malo=None, secuencia=None):
        self.pedidos = []
        self.creados = {}
        self.fallar_en = fallar_en
        self.readback_malo = readback_malo
        self.objetos = {}
        self.secuencia = secuencia if secuencia is not None else []
        # P2 #1 (cross review kimi): todo request no-LWA del tool lleva el
        # sello de identidad; el LIST no porque viaja por AdsClient real.
        self.perfil_esperado = 101

    def _sello(self, request):
        assert request.headers["Amazon-Advertising-API-ClientId"] == _CREDS.client_id
        assert request.headers["Amazon-Advertising-API-Scope"] == str(self.perfil_esperado)
        assert request.headers["Authorization"] == "Bearer tok"

    def __call__(self, request):
        self.pedidos.append(request)
        url = str(request.url)
        if "auth/o2/token" in url:
            self.secuencia.append(("http", "lwa"))
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
        path = url.replace(fm.API, "")
        self.secuencia.append(("http", path))
        if path.endswith("/list"):
            return self._list(path, json.loads(request.content))
        self._sello(request)
        vendor = MUTATION_REQUEST_TYPES[(request.method, path)]
        assert request.headers["Content-Type"] == vendor
        assert request.headers["Accept"] == vendor
        cuerpo = json.loads(request.content)
        assert list(cuerpo) == [fp.ENVOLTURA_POR_PATH[path]]
        assert len(cuerpo[fp.ENVOLTURA_POR_PATH[path]]) == 1
        n = self.creados[path] = self.creados.get(path, 0) + 1
        if self.fallar_en == (path, n):
            return httpx.Response(400, json={"code": "400", "details": "rechazado"})
        clave = fp.CLAVE_ID_POR_PATH[path]
        ext = f"{fp.ENVOLTURA_POR_PATH[path]}-{n}"
        self.objetos[ext] = cuerpo[fp.ENVOLTURA_POR_PATH[path]][0]
        return httpx.Response(
            207,
            json={
                fp.ENVOLTURA_POR_PATH[path]: {"success": [{"index": 0, clave: ext}], "error": []}
            },
        )

    def _list(self, path, body):
        filtro = fp.FILTRO_ID_POR_LIST[path]
        ext = body[filtro]["include"][0]
        contenedor = fp.CONTENEDOR_POR_LIST[path]
        clave = fp.CLAVE_ID_POR_PATH[path.removesuffix("/list")]
        estado = "PAUSED" if ext == self.readback_malo else "ENABLED"
        return httpx.Response(
            200, json={contenedor: [{**self.objetos.get(ext, {}), clave: ext, "state": estado}]}
        )

    def posts(self, path):
        return [
            p
            for p in self.pedidos
            if str(p.url).endswith(path) and not str(p.url).endswith("/list")
        ]


class _ClienteLectura:
    def __init__(self, transporte):
        self._c = httpx.Client(transport=transporte)

    def list_objects(self, path, body, *, profile_id):
        return self._c.post(f"{fm.API}{path}", json=body)


def test_readback_contra_ads_client_real():
    """P2 #2 (cross review kimi): `_readback` ejercitado contra el AdsClient
    REAL (no el stub): el LIST sale al endpoint v3 con el filtro include y el
    sello de identidad que construye el propio cliente."""
    pedidos = []

    def handler(request):
        pedidos.append(request)
        if "auth/o2/token" in str(request.url):
            return httpx.Response(200, json={"access_token": "tok-r", "expires_in": 3600})
        return httpx.Response(
            200, json={"campaigns": [{"campaignId": "camp-77", "state": "ENABLED", "name": "n"}]}
        )

    cliente = AdsClient(_CREDS, transport=httpx.MockTransport(handler), sleep=lambda s: None)
    assert fm._readback(cliente, 101, "/sp/campaigns", "camp-77") == {
        "campaignId": "camp-77",
        "state": "ENABLED",
        "name": "n",
    }
    assert fm._readback(cliente, 101, "/sp/campaigns", "no-esta") is None
    (lista, segunda) = [p for p in pedidos if str(p.url).endswith("/sp/campaigns/list")]
    assert json.loads(segunda.content) == {"campaignIdFilter": {"include": ["no-esta"]}}
    assert json.loads(lista.content) == {"campaignIdFilter": {"include": ["camp-77"]}}
    assert lista.headers["Amazon-Advertising-API-ClientId"] == "cid"
    assert lista.headers["Amazon-Advertising-API-Scope"] == "101"
    assert lista.headers["Authorization"] == "Bearer tok-r"
    assert lista.headers["Content-Type"] == "application/vnd.spcampaign.v3+json"


def _frontera_mutacion(
    monkeypatch, conn_read, conn_admin, amazon, perfiles=None, stub_registrar=True
):
    _frontera_lectura(monkeypatch, conn_read)
    monkeypatch.setenv("ORBIT_DSN_ADMIN", "dsn-admin")
    # D-CURSOR-177-F3: mutacion autorizada exige INGEST antes de POST.
    monkeypatch.setenv("ORBIT_DSN_INGEST", "dsn-ingest")

    def _conecta(dsn):
        return {
            "dsn-read": conn_read,
            "dsn-admin": conn_admin,
            "dsn-ingest": conn_admin,
        }[dsn]

    monkeypatch.setattr(fc, "connect", _conecta)
    monkeypatch.setattr(fm, "connect", _conecta)
    monkeypatch.setattr(fr, "connect", _conecta)
    monkeypatch.setattr(
        AdsCredentials, "from_secrets_dir", classmethod(lambda cls, *a, **k: _CREDS)
    )
    transporte = httpx.MockTransport(amazon)
    amazon.perfil_esperado = (perfiles if perfiles is not None else [_perfil()])[0].profile_id
    monkeypatch.setattr(fm, "AdsClient", lambda cred: _ClienteLectura(transporte))
    monkeypatch.setattr(
        fm, "evaluar_perfiles", lambda c: perfiles if perfiles is not None else [_perfil()]
    )
    monkeypatch.setattr(
        fm,
        "AdsWriteClient",
        lambda *a, **kw: AdsWriteClient(*a, **{**kw, "transport": transporte}),
    )
    monkeypatch.setattr(fm.time, "sleep", lambda s: None)
    if stub_registrar:
        monkeypatch.setattr(fr, "_registrar", lambda ctx, plan, externos: None)


def _conn_plan(**extra):
    base = dict(
        settings={"ads_target_fraccion_margen_amazon_mx": "0.5"},
        publicaciones=[FILA_PUBLICACION],
        terminos=[("collar noche", False, 2, Decimal("10"), Decimal("100"))],
        biblioteca=(["collar led", "B0DDDDDDDD"], ["gato"]),
    )
    base.update(extra)
    return _ConnFalsa(**base)


def _args_go(huella, esperado=5, go="go"):
    return [
        "fabrica_campanas.py",
        *ARGS_BASE,
        "--acepto-mutacion-real",
        "--esperado",
        str(esperado),
        "--huella",
        huella,
        "--go",
        go,
    ]


def _huella_de(monkeypatch):
    conn = _conn_plan()
    _frontera_lectura(monkeypatch, conn)
    monkeypatch.setattr(sys, "argv", ["fabrica_campanas.py", *ARGS_BASE])
    fc.main()
    return conn


def _pasos(conn_admin):
    return [
        p for s, p in conn_admin.escrituras if s.lower().startswith("insert into fabrica_lote_paso")
    ]


def _sellos(conn_admin, estado):
    return [
        p
        for s, p in conn_admin.escrituras
        if s.lower().startswith("update fabrica_lote_paso") and f"'{estado}'" in s.lower()
    ]


def _eventos(capsys):
    return [
        json.loads(linea) for linea in capsys.readouterr().out.splitlines() if linea.startswith("{")
    ]


def test_go_exige_esperado_huella_y_literal(monkeypatch, capsys):
    _huella_de(monkeypatch)
    huella = [x for x in capsys.readouterr().out.splitlines() if x.startswith("huella")][0].split(
        ": "
    )[1]
    for argv, patron in (
        (["fabrica_campanas.py", *ARGS_BASE, "--acepto-mutacion-real"], "esperado"),
        (_args_go(huella, esperado=4), "esperado 4"),
        (_args_go("deadbeef"), "huella"),
        (_args_go(huella, go=""), "go"),
    ):
        conn_admin = _ConnFalsa()
        _frontera_mutacion(monkeypatch, _conn_plan(), conn_admin, _Amazon())
        monkeypatch.setattr(sys, "argv", argv)
        with pytest.raises(fd.Abortar, match=patron):
            fc.main()
        assert conn_admin.escrituras == [], "ningun guard debe escribir el ledger"


def test_ack_ok_e_id_creado_usan_la_gramatica_unica_del_207():
    """ARREGLOS 05 D: el juicio por item del ledger lo hace el ejecutor con
    `app.ads.sp_wire` (una sola gramatica del 207)."""
    assert fm.ack_ok({"status": 207, "cuerpo": {"campaigns": {"success": [{}], "error": []}}})
    assert not fm.ack_ok({"status": 207, "cuerpo": {"campaigns": {"error": [{"index": 0}]}}})
    assert not fm.ack_ok({"status": 400, "cuerpo": {}})
    assert fm.errores_207({"status": 207, "cuerpo": "no json"}) == [{"no_json": None}]
    plano = {
        "status": 207,
        "cuerpo": {"campaigns": {"success": [{"index": 0, "campaignId": "c1"}]}},
    }
    anidado = {"status": 207, "cuerpo": {"keywords": {"success": [{"keyword": {"keywordId": 9}}]}}}
    assert fm.id_creado(plano, "campaignId") == "c1"
    assert fm.id_creado(anidado, "keywordId") == "9"
    assert (
        fm.id_creado({"status": 207, "cuerpo": {"keywords": {"success": []}}}, "keywordId") is None
    )
    assert fm.id_creado({"status": 500, "cuerpo": {}}, "keywordId") is None


def test_mutacion_orden_fijo_ledger_pre_http_y_readback(monkeypatch, capsys):
    """exact -> phrase -> broad -> product -> auto; ledger COMMIT antes del POST."""
    _huella_de(monkeypatch)
    huella = [x for x in capsys.readouterr().out.splitlines() if x.startswith("huella")][0].split(
        ": "
    )[1]
    secuencia = []
    conn_admin = _ConnFalsa(secuencia=secuencia)
    amazon = _Amazon(secuencia=secuencia)
    _frontera_mutacion(monkeypatch, _conn_plan(), conn_admin, amazon)
    monkeypatch.setattr(sys, "argv", _args_go(huella))
    assert fc.main() == 0
    campanas = [
        json.loads(p.content)["campaigns"][0]["name"] for p in amazon.posts("/sp/campaigns")
    ]
    assert [n.split(" | ")[2] for n in campanas] == list(fp.ROLES_ORDEN_CREACION)
    assert len(amazon.posts("/sp/adGroups")) == 5 and len(amazon.posts("/sp/productAds")) == 5
    assert len(amazon.posts("/sp/keywords")) == 1 + 2 + 2
    assert len(amazon.posts("/sp/targets")) == 1 and len(amazon.posts("/sp/negativeKeywords")) == 4
    kw_exact = json.loads(amazon.posts("/sp/keywords")[0].content)["keywords"][0]
    assert (
        kw_exact["matchType"] == "EXACT"
        and kw_exact["campaignId"] == "campaigns-1"
        and kw_exact["adGroupId"] == "adGroups-1"
    )
    pa = json.loads(amazon.posts("/sp/productAds")[0].content)["productAds"][0]
    assert pa == {
        "campaignId": "campaigns-1",
        "adGroupId": "adGroups-1",
        "sku": "SS-1",
        "state": "ENABLED",
    }
    total_posts = 5 + 5 + 5 + 5 + 1 + 4
    assert (
        len(_pasos(conn_admin)) == total_posts
        and len(_sellos(conn_admin, "applied")) == total_posts
    )
    lote = [
        p for s, p in conn_admin.escrituras if s.lower().startswith("insert into fabrica_lote ")
    ]
    assert len(lote) == 1 and lote[0][4] == "go" and lote[0][5] == huella
    assert lote[0][0] == "cli-" + huella
    assert conn_admin.commits >= 1 + 2 * total_posts
    i_lote = next(
        i
        for i, (t, x) in enumerate(secuencia)
        if t == "sql" and x.lower().startswith("insert into fabrica_lote ")
    )
    i_paso = next(
        i
        for i, (t, x) in enumerate(secuencia)
        if t == "sql" and x.lower().startswith("insert into fabrica_lote_paso")
    )
    i_campana = next(i for i, (t, x) in enumerate(secuencia) if (t, x) == ("http", "/sp/campaigns"))
    posts_creacion = [
        i
        for i, (t, x) in enumerate(secuencia)
        if t == "http" and x != "lwa" and not x.endswith("/list")
    ]
    assert posts_creacion, "no hubo POSTs de creacion"
    assert all(i_lote < i for i in posts_creacion), "un POST corrio antes del INSERT del lote"
    assert i_paso < i_campana, "el POST /sp/campaigns corrio antes del INSERT del paso"
    eventos = _eventos(capsys)
    assert eventos[-1]["evento"] == "reconciliacion_final" and eventos[-1]["ok"] is True


@_skip_db
def test_mutacion_persiste_lote_web_antes_de_crear_campanas(monkeypatch):
    """El lote web no se reemplaza por el timestamp y es durable antes del POST."""
    import psycopg

    with db_fabrica("orbit_fab_web") as conn:
        plan = _plan_min()
        huella = fp.huella_plan_v2(plan)
        lote_web = "web-" + huella
        args = SimpleNamespace(esperado=5, huella=huella, go="crear desde web")

        class _AmazonConLedger(_Amazon):
            def __call__(self, request):
                if request.url.path == "/sp/campaigns":
                    assert conn.execute(
                        "SELECT lote, huella, go_literal FROM fabrica_lote"
                    ).fetchall() == [(lote_web, huella, "crear desde web")]
                return super().__call__(request)

        with psycopg.connect(_test_dsn(), dbname=conn.info.dbname) as conn_motor:
            amazon = _AmazonConLedger()
            _frontera_mutacion(monkeypatch, _conn_plan(), conn_motor, amazon)
            assert fm._mutar(args, plan, huella, lote=lote_web) == 0

        assert conn.execute("SELECT lote, estado FROM fabrica_lote").fetchall() == [
            (lote_web, "applied")
        ]
        assert conn.execute("SELECT DISTINCT lote FROM fabrica_lote_paso").fetchall() == [
            (lote_web,)
        ]
        assert len(amazon.posts("/sp/campaigns")) == 5


def test_rechazo_sella_failed_y_detiene_declarando_lo_creado(monkeypatch, capsys):
    _huella_de(monkeypatch)
    huella = [x for x in capsys.readouterr().out.splitlines() if x.startswith("huella")][0].split(
        ": "
    )[1]
    conn_admin = _ConnFalsa()
    amazon = _Amazon(fallar_en=("/sp/campaigns", 3))
    _frontera_mutacion(monkeypatch, _conn_plan(), conn_admin, amazon)
    monkeypatch.setattr(sys, "argv", _args_go(huella))
    with pytest.raises(fd.Abortar, match="category_broad"):
        fc.main()
    assert len(amazon.posts("/sp/campaigns")) == 3 and len(amazon.posts("/sp/adGroups")) == 2
    assert len(_sellos(conn_admin, "failed")) == 1
    lote_failed = [
        p
        for s, p in conn_admin.escrituras
        if s.lower().startswith("update fabrica_lote ") and p[0] == "failed"
    ]
    assert len(lote_failed) == 1
    detenido = [e for e in _eventos(capsys) if e["evento"] == "lote_detenido"][0]
    assert detenido["creadas"] == ["category_exact", "category_phrase"]


def test_readback_que_no_cuadra_detiene(monkeypatch, capsys):
    """Readback malo: sella failed CON external; el resumen declara el id
    (conocidos) para no empujar a re-autorizar otro grupo (Grok SF1)."""
    _huella_de(monkeypatch)
    huella = [x for x in capsys.readouterr().out.splitlines() if x.startswith("huella")][0].split(
        ": "
    )[1]
    conn_admin = _ConnFalsa()
    amazon = _Amazon(readback_malo="campaigns-1")
    _frontera_mutacion(monkeypatch, _conn_plan(), conn_admin, amazon)
    monkeypatch.setattr(sys, "argv", _args_go(huella))
    with pytest.raises(fd.Abortar, match="external_id=campaigns-1"):
        fc.main()
    assert len(amazon.posts("/sp/campaigns")) == 1 and amazon.posts("/sp/adGroups") == []
    assert len(_sellos(conn_admin, "failed")) == 1
    detenido = [e for e in _eventos(capsys) if e["evento"] == "lote_detenido"][0]
    assert detenido["conocidos"] == [
        {"rol": "category_exact", "recurso": "campaign", "external": "campaigns-1"}
    ]
    assert "campaigns-1" in detenido["motivo"]
    lote_failed = [
        p
        for s, p in conn_admin.escrituras
        if s.lower().startswith("update fabrica_lote ") and p[0] == "failed"
    ]
    assert len(lote_failed) == 1 and "campaigns-1" in lote_failed[0][1]


def test_sin_perfil_aceptado_no_muta(monkeypatch, capsys):
    _huella_de(monkeypatch)
    huella = [x for x in capsys.readouterr().out.splitlines() if x.startswith("huella")][0].split(
        ": "
    )[1]
    conn_admin = _ConnFalsa()
    amazon = _Amazon()
    _frontera_mutacion(
        monkeypatch, _conn_plan(), conn_admin, amazon, perfiles=[_perfil("amazon_us", 102)]
    )
    monkeypatch.setattr(sys, "argv", _args_go(huella))
    with pytest.raises(fd.Abortar, match="perfil"):
        fc.main()
    assert amazon.posts("/sp/campaigns") == [] and conn_admin.escrituras == []


def test_readback_cuadra_exige_expresion_y_bid():
    payload_t = {
        "expressionType": "MANUAL",
        "expression": [{"type": "ASIN_SAME_AS", "value": "B0X"}],
        "state": "ENABLED",
        "bid": 5.0,
    }
    exp = [{"type": "ASIN_SAME_AS", "value": "B0X"}]
    base = {"state": "ENABLED", "expression": exp, "bid": 5.0}
    assert fm._readback_cuadra(base, payload_t)
    assert not fm._readback_cuadra(
        {**base, "expression": [{"type": "ASIN_SAME_AS", "value": "B0OTRO"}]}, payload_t
    )
    assert not fm._readback_cuadra({**base, "expression": []}, payload_t)
    assert not fm._readback_cuadra({**base, "bid": 4.0}, payload_t)
    assert not fm._readback_cuadra({k: v for k, v in base.items() if k != "bid"}, payload_t)
    assert fm._readback_cuadra({**base, "bid": "5.00"}, payload_t)
    payload_kw = {"keywordText": "k", "matchType": "PHRASE", "state": "ENABLED", "bid": 6.0}
    leido_kw = {"keywordText": "k", "matchType": "PHRASE", "state": "ENABLED", "bid": 6.0}
    assert fm._readback_cuadra(leido_kw, payload_kw)
    assert not fm._readback_cuadra({**leido_kw, "matchType": "EXACT"}, payload_kw)
    payload_ag = {"name": "g", "state": "ENABLED", "defaultBid": 4.5}
    leido_ag = {"name": "g", "state": "ENABLED", "defaultBid": 4.5}
    assert fm._readback_cuadra(leido_ag, payload_ag)
    assert not fm._readback_cuadra({**leido_ag, "defaultBid": 4.0}, payload_ag)
    assert not fm._readback_cuadra({"name": "g", "state": "ENABLED"}, payload_ag)
    payload_c = {
        "name": "c",
        "state": "ENABLED",
        "budget": {"budgetType": "DAILY", "budget": 150.0},
    }
    leido_c = {"name": "c", "state": "ENABLED", "budget": {"budgetType": "DAILY", "budget": 150.0}}
    assert fm._readback_cuadra(leido_c, payload_c)
    assert not fm._readback_cuadra(
        {**leido_c, "budget": {"budgetType": "DAILY", "budget": 100.0}}, payload_c
    )
    assert not fm._readback_cuadra(
        {**leido_c, "budget": {"budgetType": "LIFETIME", "budget": 150.0}}, payload_c
    )
    payload_hijo = {
        "name": "g",
        "state": "ENABLED",
        "defaultBid": 4.5,
        "campaignId": "camp-A",
        "adGroupId": "ag-A",
    }
    leido_hijo = {
        "name": "g",
        "state": "ENABLED",
        "defaultBid": 4.5,
        "campaignId": "camp-A",
        "adGroupId": "ag-A",
    }
    assert fm._readback_cuadra(leido_hijo, payload_hijo)
    assert not fm._readback_cuadra({**leido_hijo, "campaignId": "camp-OTRA"}, payload_hijo)
    assert not fm._readback_cuadra({**leido_hijo, "adGroupId": "ag-OTRA"}, payload_hijo)


def test_post_incierto_declara_incierto_no_rechazado(monkeypatch, capsys):
    """Timeout/excepcion en POST: Abortar dice INCERTO, no 'rechazado'."""
    _huella_de(monkeypatch)
    huella = [x for x in capsys.readouterr().out.splitlines() if x.startswith("huella")][0].split(
        ": "
    )[1]
    conn_admin = _ConnFalsa()
    amazon = _Amazon()
    _frontera_mutacion(monkeypatch, _conn_plan(), conn_admin, amazon)

    class _AmazonSinRespuesta(_Amazon):
        def __call__(self, request):
            if request.url.path == "/sp/adGroups":
                raise httpx.ReadTimeout("simulado", request=request)
            return super().__call__(request)

    amazon = _AmazonSinRespuesta()
    _frontera_mutacion(monkeypatch, _conn_plan(), conn_admin, amazon)
    monkeypatch.setattr(sys, "argv", _args_go(huella))
    with pytest.raises(fd.Abortar, match="INCERTO"):
        fc.main()
    detenido = [e for e in _eventos(capsys) if e["evento"] == "lote_detenido"][0]
    assert "INCERTO" in detenido["motivo"]
    assert "rechazado" not in detenido["motivo"].lower()


def test_fallo_de_registro_sella_failed_con_rollback_previo(monkeypatch, capsys):
    _huella_de(monkeypatch)
    huella = [x for x in capsys.readouterr().out.splitlines() if x.startswith("huella")][0].split(
        ": "
    )[1]
    conn_admin = _ConnFalsa()
    _frontera_mutacion(monkeypatch, _conn_plan(), conn_admin, _Amazon())

    def _boom(ctx, plan, creadas):
        raise RuntimeError("sync caido")

    monkeypatch.setattr(fr, "_registrar", _boom)
    monkeypatch.setattr(sys, "argv", _args_go(huella))
    with pytest.raises(fd.Abortar, match="registro interno incompleto"):
        fc.main()
    sellos = [
        p
        for s, p in conn_admin.escrituras
        if s.lower().startswith("update fabrica_lote ") and p[0] == "failed"
    ]
    assert len(sellos) == 1 and "registro interno incompleto" in sellos[0][1]
    assert conn_admin.rollbacks >= 1, "rollback antes de sellar (la txn pudo quedar abortada)"


# ---------------------------------------------------------------------------
# Registro (tarea 8): sync, grupo, goals, --registrar idempotente
# ---------------------------------------------------------------------------

_CREADAS = [
    {"rol": rol, "campaign": f"c-{rol}", "ad_group": f"ag-{rol}", "product_ads": [], "semillas": []}
    for rol in fp.ROLES_ORDEN_CREACION
]


def _plan_min():
    r = fp.target_del_grupo([Decimal("38.20")], Decimal("0.5"))
    return fp.PlanGrupoV2(
        platform="amazon_mx",
        tipo_producto="collar_perro",
        nombre_base="Collar",
        fecha=HOY,
        moneda="MXN",
        modo="shadow",
        publicaciones=(
            fp.PublicacionGrupoV2(11, 1, "B0AAAAAAAA", "SS-1", "amazon_mx", Decimal("38.20")),
        ),
        parametros={
            rol: fp.ParametrosRol(rol, Decimal("120"), Decimal("6.00"))
            for rol in fp.ROLES_ORDEN_CREACION
        },
        objetivo=fp.ObjetivoPlanV2(
            "margen_medido", r.aplicado, r.procedencia, r.fraccion, r.derivado
        ),
        semillas=fp.Semillas((), (), (), ()),
    )


def _plan_v2_min():
    return fp.PlanGrupoV2(
        platform="amazon_mx",
        tipo_producto="collar_perro",
        nombre_base="Collar",
        fecha=HOY,
        moneda="MXN",
        modo="shadow",
        publicaciones=(
            fp.PublicacionGrupoV2(11, 1, "B0AAAAAAAA", "SS-1", "amazon_mx", None),
            fp.PublicacionGrupoV2(12, 1, "B0AAAAAAAB", "SS-2", "amazon_mx", Decimal("-5")),
        ),
        parametros={
            rol: fp.ParametrosRol(rol, Decimal("120"), Decimal("6.00"))
            for rol in fp.ROLES_ORDEN_CREACION
        },
        objetivo=fp.ObjetivoPlanV2("manual_lanzamiento", Decimal("25.00"), "confirmado"),
        semillas=fp.Semillas((), (), (), ()),
    )


def _plan_con_semillas():
    return dataclasses.replace(
        _plan_min(),
        semillas=fp.Semillas(("kw1",), ("B0ASINSAME1",), ("neg1",), ("exact1",)),
    )


def _filas_ledger(
    plan,
    *,
    omitir=None,
    forzar_estado=None,
    solo_camp_ag=False,
):
    """Filas (orden, rol, recurso, estado, external_id, payload, ack, readback).

    omitir: set de (rol, recurso) que nunca se insertan.
    forzar_estado: {(rol, recurso): estado} sobreescribe el estado applied.
    """
    omitir = omitir or set()
    forzar_estado = forzar_estado or {}
    filas = []
    orden = 0
    for rol in fp.ROLES_ORDEN_CREACION:
        camp, ag = f"c-{rol}", f"ag-{rol}"
        for paso in fp.pasos_del_rol(plan, rol):
            if solo_camp_ag and paso.recurso not in ("campaign", "ad_group"):
                continue
            orden += 1
            if (rol, paso.recurso) in omitir:
                continue
            if paso.recurso == "campaign":
                pedido, ext = dict(paso.payload), camp
            elif paso.recurso == "ad_group":
                pedido, ext = {**paso.payload, "campaignId": camp}, ag
            else:
                pedido = {**paso.payload, "campaignId": camp, "adGroupId": ag}
                ext = f"{paso.recurso}-{rol}-{orden}"
            estado = forzar_estado.get((rol, paso.recurso), "applied")
            ack = {"status": 207} if estado != "planeado" or ext else None
            readback = "ENABLED" if estado == "applied" else None
            filas.append((orden, rol, paso.recurso, estado, ext, pedido, ack, readback))
    return filas


def _camp_ag_de_ledger(filas):
    return [
        (rol, recurso, ext)
        for _o, rol, recurso, estado, ext, *_rest in filas
        if recurso in ("campaign", "ad_group") and estado == "applied"
    ]


def _siembra_ledger_pg(conn, lote, filas):
    for orden, rol, recurso, estado, ext, pedido, ack, readback in filas:
        conn.execute(
            "INSERT INTO fabrica_lote_paso (lote, orden, rol, recurso, request_payload,"
            " external_id, ack, readback_estado, estado) VALUES (%s, %s, %s::campana_rol,"
            " %s, %s::jsonb, %s, %s::jsonb, %s, %s)",
            (
                lote,
                orden,
                rol,
                recurso,
                Json(pedido),
                ext,
                Json(ack) if ack is not None else None,
                readback,
                estado,
            ),
        )


@_skip_db
def test_registrar_escribe_grupo_roles_productos_y_goals(monkeypatch):
    with db_fabrica("orbit_fab_reg") as conn:
        pid, lid = _producto(conn)
        for c in _CREADAS:
            camp = _entidad(conn, "amazon_mx", "campaign", c["campaign"])
            _entidad(conn, "amazon_mx", "ad_group", c["ad_group"], parent=camp)
        conn.execute(
            "INSERT INTO fabrica_lote (lote, platform, tipo_producto, nombre_base,"
            " go_literal, huella, plan, modo_goal, estado) VALUES"
            " ('L1', 'amazon_mx', 'collar_perro', 'Collar', 'go', 'h',"
            " '{}', 'shadow', 'planeado')"
        )
        monkeypatch.setattr(fr, "_sync", lambda cliente: None)
        plan = dataclasses.replace(
            _plan_min(),
            publicaciones=(
                fp.PublicacionGrupoV2(
                    lid, pid, "B0AAAAAAAA", "SS-1", "amazon_mx", Decimal("38.20")
                ),
            ),
        )
        ctx = fm._Ctx(None, None, 101, conn, "L1")
        grupo = fr._registrar(ctx, plan, _CREADAS)
        conn.row_factory = tuple_row
        fila = conn.execute(
            "SELECT target_acos_pct, target_derivado_pct, fraccion, lote"
            " FROM campana_grupo WHERE id = %s",
            (grupo,),
        ).fetchone()
        assert fila == (Decimal("19.10"), Decimal("19.1000"), Decimal("0.5000"), "L1")
        roles = conn.execute(
            "SELECT r.rol, c.external_id, g.external_id FROM campana_grupo_rol r"
            " JOIN ad_entity c ON c.id = r.ad_entity_id"
            " JOIN ad_entity g ON g.id = r.ad_group_ad_entity_id"
            " WHERE r.grupo_id = %s ORDER BY r.rol",
            (grupo,),
        ).fetchall()
        assert (
            len(roles) == 5 and ("category_exact", "c-category_exact", "ag-category_exact") in roles
        )
        assert conn.execute(
            "SELECT seller_sku, margen_neto_pct FROM campana_grupo_producto WHERE grupo_id = %s",
            (grupo,),
        ).fetchone() == ("SS-1", Decimal("38.2000"))
        goals = conn.execute(
            "SELECT g.mode, g.enabled, g.target_acos_pct, g.harvest_campaign_id,"
            " g.harvest_ad_group_id,"
            " g.harvest_default_bid, g.bid_floor FROM ads_optimizer_goal g"
            " JOIN campana_grupo_rol r ON r.ad_entity_id = g.ad_entity_id WHERE r.grupo_id = %s",
            (grupo,),
        ).fetchall()
        assert len(goals) == 5
        # A1: el grupo conserva el snapshot derivado (19.10 de arriba) pero los
        # goals nacen con target NULL (resuelven por margen_plataforma).
        assert all(
            g
            == (
                "shadow",
                True,
                None,
                "c-category_exact",
                "ag-category_exact",
                Decimal("6.0000"),
                Decimal("1.0000"),
            )
            for g in goals
        )


@_skip_db
def test_registrar_aborta_si_el_sync_no_trajo_la_campana(monkeypatch):
    with db_fabrica("orbit_fab_reg2") as conn:
        conn.execute(
            "INSERT INTO fabrica_lote (lote, platform, tipo_producto, nombre_base,"
            " go_literal, huella, plan, modo_goal, estado) VALUES"
            " ('L1', 'amazon_mx', 'collar_perro', 'Collar', 'go', 'h',"
            " '{}', 'shadow', 'planeado')"
        )
        monkeypatch.setattr(fr, "_sync", lambda cliente: None)
        ctx = fm._Ctx(None, None, 101, conn, "L1")
        with pytest.raises(fd.Abortar, match="ad_entity"):
            fr._registrar(ctx, _plan_min(), _CREADAS)
        assert conn.execute("SELECT count(*) FROM campana_grupo").fetchone()[0] == 0


def test_registrar_sincroniza_antes_de_escribir(monkeypatch):
    llamadas = []
    conn = _ConnFalsa()
    monkeypatch.setattr(fr, "_sync", lambda cliente: llamadas.append("sync"))
    monkeypatch.setattr(fr, "_id_entidad", lambda c, p, k, e: llamadas.append(f"id:{k}:{e}") or 7)
    monkeypatch.setattr(
        fr.goals_write, "crea_goal", lambda c, **kw: llamadas.append("goal") or {"id": 1}
    )
    ctx = fm._Ctx(None, "cliente", 101, conn, "L1")
    fr._registrar(ctx, _plan_min(), _CREADAS)
    assert llamadas[0] == "sync" and llamadas.count("goal") == 5
    assert any(s.lower().startswith("insert into campana_grupo ") for s, _ in conn.escrituras)


def test_registrar_v2_conserva_dos_listings_y_objetivo_manual(monkeypatch):
    llamadas = []
    conn = _ConnFalsa()
    monkeypatch.setattr(fr, "_sync", lambda cliente: llamadas.append("sync"))
    monkeypatch.setattr(fr, "_id_entidad", lambda c, p, k, e: 7)
    monkeypatch.setattr(
        fr.goals_write, "crea_goal", lambda c, **kw: llamadas.append(kw) or {"id": 1}
    )
    ctx = fm._Ctx(None, "cliente", 101, conn, "L2")
    fr._registrar(ctx, _plan_v2_min(), _CREADAS)
    grupo = next(
        params for sql, params in conn.escrituras if "insert into campana_grupo " in sql.lower()
    )
    productos = [
        params
        for sql, params in conn.escrituras
        if "insert into campana_grupo_producto" in sql.lower()
    ]
    assert grupo[4:9] == (Decimal("25.00"), None, None, "manual_lanzamiento", "confirmado")
    assert [(fila[2], fila[3], fila[4]) for fila in productos] == [
        (11, "SS-1", None),
        (12, "SS-2", Decimal("-5")),
    ]
    assert len(llamadas) == 6
    # A1: con manual confirmado, los 5 goals SI fijan el target del dueno.
    goals = [kw for kw in llamadas if isinstance(kw, dict)]
    assert len(goals) == 5
    assert all(kw["target_acos_pct"] == Decimal("25.00") for kw in goals)


def test_sync_usa_dsn_ingest_y_el_escritor_unico(monkeypatch):
    llamadas = {}
    monkeypatch.setenv("ORBIT_DSN_INGEST", "dsn-ingest")
    monkeypatch.setattr(
        fr, "connect", lambda dsn: llamadas.setdefault("dsn", dsn) and "conn-ingest"
    )
    monkeypatch.setattr(fr, "fetch_structure", lambda cliente: "estructura")
    monkeypatch.setattr(
        fr, "sync_structure", lambda conn, est: llamadas.setdefault("sync", (conn, est))
    )
    fr._sync("cliente")
    assert llamadas == {"dsn": "dsn-ingest", "sync": ("conn-ingest", "estructura")}


def test_registrar_cmd_reintenta_solo_el_registro(monkeypatch):
    plan = _plan_min()
    plan_json = fp.plan_v2_como_json(plan)
    ledger = _filas_ledger(plan)
    conn_admin = _ConnFalsa(
        lote_fila=(plan_json, "failed"),
        pendientes=_camp_ag_de_ledger(ledger),
        pasos_ledger=ledger,
    )
    amazon = _Amazon()
    llamadas = []
    _frontera_mutacion(monkeypatch, _ConnFalsa(), conn_admin, amazon, stub_registrar=False)
    monkeypatch.setattr(fr, "_sync", lambda cliente: llamadas.append("sync"))
    monkeypatch.setattr(fr, "_id_entidad", lambda c, p, k, e: llamadas.append(f"id:{k}:{e}") or 7)
    monkeypatch.setattr(
        fr.goals_write, "crea_goal", lambda c, **kw: llamadas.append("goal") or {"id": 1}
    )
    monkeypatch.setattr(sys, "argv", ["fabrica_campanas.py", "--registrar", "L1"])
    assert fc.main() == 0
    assert llamadas[0] == "sync" and llamadas.count("goal") == 5
    sellos = [
        p
        for s, p in conn_admin.escrituras
        if s.lower().startswith("update fabrica_lote ") and p[0] == "applied"
    ]
    assert len(sellos) == 1
    assert amazon.pedidos == [], "el reintento del registro no abre HTTP"


@_skip_db
def test_registrar_cmd_doble_corrida_es_idempotente(monkeypatch):
    with db_fabrica("orbit_fab_reg3") as conn:
        pid, lid = _producto(conn)
        for c in _CREADAS:
            camp = _entidad(conn, "amazon_mx", "campaign", c["campaign"])
            _entidad(conn, "amazon_mx", "ad_group", c["ad_group"], parent=camp)
        plan = dataclasses.replace(
            _plan_min(),
            publicaciones=(
                fp.PublicacionGrupoV2(
                    lid, pid, "B0AAAAAAAA", "SS-1", "amazon_mx", Decimal("38.20")
                ),
            ),
        )
        conn.execute(
            "INSERT INTO fabrica_lote (lote, platform, tipo_producto, nombre_base, go_literal,"
            " huella, plan, modo_goal, estado) VALUES ('L1', 'amazon_mx', 'collar_perro',"
            " 'Collar', 'go', 'h', %s, 'shadow', 'failed')",
            (Json(fp.plan_v2_como_json(plan)),),
        )
        _siembra_ledger_pg(conn, "L1", _filas_ledger(plan))
        monkeypatch.setattr(fm, "connect", lambda dsn: conn)
        conn.close = lambda: None  # el cmd cierra; la fixture reusa esta conn
        monkeypatch.setenv("ORBIT_DSN_ADMIN", "postgresql://fake")
        monkeypatch.setattr(
            AdsCredentials, "from_secrets_dir", classmethod(lambda cls, *a, **k: _CREDS)
        )
        monkeypatch.setattr(fm, "AdsClient", lambda cred: None)
        monkeypatch.setattr(fm, "evaluar_perfiles", lambda c: [_perfil()])
        monkeypatch.setattr(fr, "_sync", lambda cliente: None)
        monkeypatch.setattr(sys, "argv", ["fabrica_campanas.py", "--registrar", "L1"])
        assert fc.main() == 0
        conn.execute("UPDATE fabrica_lote SET estado = 'failed' WHERE lote = 'L1'")
        conn.row_factory = tuple_row
        assert fc.main() == 0
        conn.row_factory = tuple_row
        filas = conn.execute(
            "SELECT id, target_procedencia, go_literal FROM campana_grupo WHERE lote = 'L1'"
        ).fetchall()
        assert len(filas) == 1 and filas[0][2] == "go"
        grupo = filas[0][0]
        assert "margen_minimo_grupo" in filas[0][1]
        n_roles = conn.execute(
            "SELECT count(*) FROM campana_grupo_rol WHERE grupo_id = %s", (grupo,)
        ).fetchone()[0]
        n_prods = conn.execute(
            "SELECT count(*) FROM campana_grupo_producto WHERE grupo_id = %s", (grupo,)
        ).fetchone()[0]
        n_goals = conn.execute(
            "SELECT count(*) FROM ads_optimizer_goal g JOIN campana_grupo_rol r"
            " ON r.ad_entity_id = g.ad_entity_id WHERE r.grupo_id = %s",
            (grupo,),
        ).fetchone()[0]
        assert (n_roles, n_prods, n_goals) == (5, 1, 5)


def test_registrar_rechaza_lote_desarmado(monkeypatch):
    conn_admin = _ConnFalsa(lote_fila=({"x": 1}, "desarmado"))
    _frontera_mutacion(monkeypatch, _ConnFalsa(), conn_admin, _Amazon())
    monkeypatch.setattr(sys, "argv", ["fabrica_campanas.py", "--registrar", "L9"])
    with pytest.raises(fd.Abortar, match="desarmado"):
        fc.main()


def test_registrar_aborta_si_goal_existente_apagado(monkeypatch):
    plan = _plan_min()
    plan_json = fp.plan_v2_como_json(plan)
    ledger = _filas_ledger(plan)
    goals = [(50, False, "shadow", "c-category_exact", "ag-category_exact", Decimal("6.00"))]
    conn_admin = _ConnFalsa(
        lote_fila=(plan_json, "failed"),
        pendientes=_camp_ag_de_ledger(ledger),
        pasos_ledger=ledger,
        goals=goals,
    )
    _frontera_mutacion(monkeypatch, _ConnFalsa(), conn_admin, _Amazon(), stub_registrar=False)
    monkeypatch.setattr(fr, "_sync", lambda cliente: None)
    monkeypatch.setattr(fr, "_id_entidad", lambda c, p, k, e: 7)
    monkeypatch.setattr(sys, "argv", ["fabrica_campanas.py", "--registrar", "L1"])
    with pytest.raises(fd.Abortar, match="no esta listo"):
        fc.main()
    sellos = [
        p
        for s, p in conn_admin.escrituras
        if s.lower().startswith("update fabrica_lote ") and p[0] == "applied"
    ]
    assert sellos == []


def test_f1_registrar_aborta_si_ultimo_product_ad_failed(monkeypatch):
    plan = _plan_min()
    ultimo = fp.ROLES_ORDEN_CREACION[-1]
    ledger = _filas_ledger(plan, forzar_estado={(ultimo, "product_ad"): "failed"})
    conn_admin = _ConnFalsa(
        lote_fila=(fp.plan_v2_como_json(plan), "failed"),
        pendientes=_camp_ag_de_ledger(ledger),
        pasos_ledger=ledger,
    )
    llamadas = []
    _frontera_mutacion(monkeypatch, _ConnFalsa(), conn_admin, _Amazon(), stub_registrar=False)
    monkeypatch.setattr(fr, "_sync", lambda c: llamadas.append("sync"))
    monkeypatch.setattr(
        fr.goals_write, "crea_goal", lambda c, **kw: llamadas.append("goal") or {"id": 1}
    )
    monkeypatch.setattr(sys, "argv", ["fabrica_campanas.py", "--registrar", "L1"])
    with pytest.raises(fd.Abortar, match="incompleto"):
        fc.main()
    assert llamadas == []
    assert not any(
        p[0] == "applied"
        for s, p in conn_admin.escrituras
        if s.lower().startswith("update fabrica_lote ")
    )


def test_f1_registrar_aborta_si_semilla_final_planeada(monkeypatch):
    plan = _plan_con_semillas()
    ledger = _filas_ledger(plan, forzar_estado={("auto_discovery", "negative_keyword"): "planeado"})
    conn_admin = _ConnFalsa(
        lote_fila=(fp.plan_v2_como_json(plan), "failed"),
        pendientes=_camp_ag_de_ledger(ledger),
        pasos_ledger=ledger,
    )
    llamadas = []
    _frontera_mutacion(monkeypatch, _ConnFalsa(), conn_admin, _Amazon(), stub_registrar=False)
    monkeypatch.setattr(fr, "_sync", lambda c: llamadas.append("sync"))
    monkeypatch.setattr(
        fr.goals_write, "crea_goal", lambda c, **kw: llamadas.append("goal") or {"id": 1}
    )
    monkeypatch.setattr(sys, "argv", ["fabrica_campanas.py", "--registrar", "L1"])
    with pytest.raises(fd.Abortar, match="incompleto"):
        fc.main()
    assert llamadas == []


def test_f1_registrar_aborta_si_paso_nunca_insertado(monkeypatch):
    plan = _plan_min()
    ultimo = fp.ROLES_ORDEN_CREACION[-1]
    ledger = _filas_ledger(plan, omitir={(ultimo, "product_ad")})
    conn_admin = _ConnFalsa(
        lote_fila=(fp.plan_v2_como_json(plan), "failed"),
        pendientes=_camp_ag_de_ledger(ledger),
        pasos_ledger=ledger,
    )
    llamadas = []
    _frontera_mutacion(monkeypatch, _ConnFalsa(), conn_admin, _Amazon(), stub_registrar=False)
    monkeypatch.setattr(fr, "_sync", lambda c: llamadas.append("sync"))
    monkeypatch.setattr(
        fr.goals_write, "crea_goal", lambda c, **kw: llamadas.append("goal") or {"id": 1}
    )
    monkeypatch.setattr(sys, "argv", ["fabrica_campanas.py", "--registrar", "L1"])
    with pytest.raises(fd.Abortar, match="ausente"):
        fc.main()
    assert llamadas == []


@_skip_db
def test_f1_exige_ledger_completo_contra_postgres(monkeypatch):
    with db_fabrica("orbit_fab_f1") as conn:
        plan = _plan_min()
        conn.execute(
            "INSERT INTO fabrica_lote (lote, platform, tipo_producto, nombre_base, go_literal,"
            " huella, plan, modo_goal, estado) VALUES ('L1', 'amazon_mx', 'collar_perro',"
            " 'Collar', 'go', 'h', %s, 'shadow', 'failed')",
            (Json(fp.plan_v2_como_json(plan)),),
        )
        omitir_pa = {(r, "product_ad") for r in fp.ROLES_ORDEN_CREACION}
        _siembra_ledger_pg(conn, "L1", _filas_ledger(plan, omitir=omitir_pa))
        with pytest.raises(fd.Abortar, match="incompleto|ausente"):
            fr._exige_ledger_completo(conn, plan, "L1")
        assert conn.execute("SELECT estado FROM fabrica_lote WHERE lote='L1'").fetchone()[0] == (
            "failed"
        )
        _siembra_ledger_pg(conn, "L1", [f for f in _filas_ledger(plan) if f[2] == "product_ad"])
        fr._exige_ledger_completo(conn, plan, "L1")  # completo: no aborta


# ---------------------------------------------------------------------------
# D-CURSOR-177 F2/F3/F4
# ---------------------------------------------------------------------------


class _AmazonReadbackMalformado(_Amazon):
    def __init__(self, modo="not_json"):
        super().__init__()
        self.modo = modo

    def _list(self, path, body):
        if self.modo == "not_json":
            return httpx.Response(200, content=b"not json")
        if self.modo == "raiz_lista":
            return httpx.Response(200, json=["no-dict"])
        return httpx.Response(200, json={"campaigns": {"no": "lista"}})


def test_f2_json_malformado_sella_failed_con_id_sin_siguiente_post(monkeypatch, capsys):
    _huella_de(monkeypatch)
    huella = [x for x in capsys.readouterr().out.splitlines() if x.startswith("huella")][0].split(
        ": "
    )[1]
    conn_admin = _ConnFalsa()
    amazon = _AmazonReadbackMalformado("not_json")
    visto_en_list = []

    def _list_con_orden(path, body):
        acks = [
            p
            for s, p in conn_admin.escrituras
            if "set external_id" in s.lower() and "readback_estado" not in s.lower()
        ]
        visto_en_list.append((conn_admin.commits, acks[:]))
        return httpx.Response(200, content=b"not json")

    amazon._list = _list_con_orden
    _frontera_mutacion(monkeypatch, _conn_plan(), conn_admin, amazon)
    monkeypatch.setattr(sys, "argv", _args_go(huella))
    with pytest.raises(fd.Abortar, match="external_id="):
        fc.main()
    assert visto_en_list, "LIST debio invocarse"
    commits_antes, acks_antes = visto_en_list[0]
    assert commits_antes >= 1 and acks_antes, "ID/ACK durables ANTES del LIST"
    assert len(amazon.posts("/sp/campaigns")) == 1
    assert amazon.posts("/sp/adGroups") == []
    failed = _sellos(conn_admin, "failed")
    assert failed and failed[0][0] is not None
    detenido = [e for e in _eventos(capsys) if e["evento"] == "lote_detenido"]
    assert detenido and detenido[0]["conocidos"]


@pytest.mark.parametrize("modo", ["raiz_lista", "contenedor_dict"])
def test_f2_shape_malformado_no_escapa(monkeypatch, capsys, modo):
    _huella_de(monkeypatch)
    huella = [x for x in capsys.readouterr().out.splitlines() if x.startswith("huella")][0].split(
        ": "
    )[1]
    conn_admin = _ConnFalsa()
    amazon = _AmazonReadbackMalformado(modo)
    _frontera_mutacion(monkeypatch, _conn_plan(), conn_admin, amazon)
    monkeypatch.setattr(sys, "argv", _args_go(huella))
    with pytest.raises(fd.Abortar, match="external_id=|no cuadra"):
        fc.main()
    assert _sellos(conn_admin, "failed")
    assert len(amazon.posts("/sp/campaigns")) == 1


@_skip_db
def test_f2_ack_visible_en_otra_conexion_antes_de_list(monkeypatch):
    import psycopg

    with db_fabrica("orbit_fab_f2") as conn:
        plan = _plan_min()
        fm._inserta_lote(conn, "L2", plan, "h", "go")
        visto = {}

        class _Cliente:
            def list_objects(self, path, body, *, profile_id):
                with psycopg.connect(_test_dsn(), dbname=conn.info.dbname, autocommit=True) as c2:
                    c2.row_factory = tuple_row
                    visto["fila"] = c2.execute(
                        "SELECT external_id, ack IS NOT NULL, estado"
                        " FROM fabrica_lote_paso WHERE lote='L2' ORDER BY id"
                    ).fetchone()
                return httpx.Response(200, content=b"not json")

        class _Escritor:
            moneda = "MXN"

            def crear_campana(self, **_kw):
                return httpx.Response(
                    207,
                    json={
                        "campaigns": {
                            "success": [{"index": 0, "campaignId": "camp-f2"}],
                            "error": [],
                        }
                    },
                )

        ctx = fm._Ctx(_Escritor(), _Cliente(), 101, conn, "L2")
        monkeypatch.setattr(fm.time, "sleep", lambda s: None)
        paso = fp.pasos_del_rol(plan, "category_exact")[0]
        with pytest.raises(fd.Abortar, match="external_id=camp-f2"):
            fm._ejecuta_paso(ctx, paso, {})
        assert visto["fila"] == ("camp-f2", True, "planeado")
        final = conn.execute(
            "SELECT external_id, estado FROM fabrica_lote_paso WHERE lote='L2'"
        ).fetchone()
        assert final == ("camp-f2", "failed")


@pytest.mark.parametrize("ausente", [True, False])
def test_f3_dsn_ingest_antes_de_mutar(monkeypatch, capsys, ausente):
    _huella_de(monkeypatch)
    huella = [x for x in capsys.readouterr().out.splitlines() if x.startswith("huella")][0].split(
        ": "
    )[1]
    conn_admin = _ConnFalsa()
    amazon = _Amazon()
    _frontera_mutacion(monkeypatch, _conn_plan(), conn_admin, amazon)
    if ausente:
        monkeypatch.delenv("ORBIT_DSN_INGEST", raising=False)
    else:
        monkeypatch.setenv("ORBIT_DSN_INGEST", "")
    monkeypatch.setattr(sys, "argv", _args_go(huella))
    with pytest.raises(fd.Abortar, match="ORBIT_DSN_INGEST"):
        fc.main()
    assert amazon.pedidos == []
    assert conn_admin.escrituras == []


@pytest.mark.parametrize("status", [500, 501, 502, 503, 504, 507, 520, 599])
def test_f4_http_5xx_es_incierto(monkeypatch, capsys, status):
    _huella_de(monkeypatch)
    huella = [x for x in capsys.readouterr().out.splitlines() if x.startswith("huella")][0].split(
        ": "
    )[1]
    conn_admin = _ConnFalsa()

    class _Amazon5xx(_Amazon):
        def __call__(self, request):
            if "auth/o2/token" in str(request.url):
                return super().__call__(request)
            if str(request.url).endswith("/sp/campaigns") and not str(request.url).endswith(
                "/list"
            ):
                self.pedidos.append(request)
                self._sello(request)
                return httpx.Response(status, json={"error": "internal"})
            return super().__call__(request)

    amazon = _Amazon5xx()
    _frontera_mutacion(monkeypatch, _conn_plan(), conn_admin, amazon)
    monkeypatch.setattr(sys, "argv", _args_go(huella))
    with pytest.raises(fd.Abortar, match="INCERTO"):
        fc.main()
    detenido = [e for e in _eventos(capsys) if e["evento"] == "lote_detenido"][0]
    assert "INCERTO" in detenido["motivo"]
    assert "rechazado" not in detenido["motivo"].lower()
    assert "no reintentar" in str(detenido).lower()
    assert len(amazon.posts("/sp/campaigns")) == 1
    assert amazon.posts("/sp/adGroups") == []
    assert _sellos(conn_admin, "failed")


def test_f4_http_400_sigue_rechazado(monkeypatch, capsys):
    _huella_de(monkeypatch)
    huella = [x for x in capsys.readouterr().out.splitlines() if x.startswith("huella")][0].split(
        ": "
    )[1]
    conn_admin = _ConnFalsa()
    amazon = _Amazon(fallar_en=("/sp/campaigns", 1))
    _frontera_mutacion(monkeypatch, _conn_plan(), conn_admin, amazon)
    monkeypatch.setattr(sys, "argv", _args_go(huella))
    with pytest.raises(fd.Abortar, match="rechazado"):
        fc.main()
    detenido = [e for e in _eventos(capsys) if e["evento"] == "lote_detenido"][0]
    assert "INCERTO" not in detenido["motivo"]


# ---------------------------------------------------------------------------
# Reversa y reconciliacion (tarea 9)
# ---------------------------------------------------------------------------


class _AmazonDesarme(_Amazon):
    def __init__(self, estado_readback="PAUSED"):
        super().__init__()
        self.puts = []
        self.estado_readback = estado_readback

    def __call__(self, request):
        if request.method == "PUT":
            self.puts.append(request)
            self._sello(request)
            assert (
                request.headers["Content-Type"] == MUTATION_REQUEST_TYPES[("POST", "/sp/campaigns")]
            )
            cuerpo = json.loads(request.content)["campaigns"][0]
            assert cuerpo["state"] == "PAUSED" and isinstance(cuerpo["campaignId"], str)
            return httpx.Response(
                207,
                json={
                    "campaigns": {
                        "success": [{"index": 0, "campaignId": cuerpo["campaignId"]}],
                        "error": [],
                    }
                },
            )
        if str(request.url).endswith("/sp/campaigns/list"):
            ext = json.loads(request.content)["campaignIdFilter"]["include"][0]
            return httpx.Response(
                200, json={"campaigns": [{"campaignId": ext, "state": self.estado_readback}]}
            )
        return super().__call__(request)


class _AmazonRecuperacion(_Amazon):
    """Doble que refleja cada pausa para que el readback la compruebe."""

    def __init__(self):
        super().__init__()
        self.puts = []
        self.pausadas = set()

    def __call__(self, request):
        if request.method == "PUT":
            self.puts.append(request)
            self._sello(request)
            externo = json.loads(request.content)["campaigns"][0]["campaignId"]
            self.pausadas.add(externo)
            return httpx.Response(
                207,
                json={"campaigns": {"success": [{"index": 0, "campaignId": externo}], "error": []}},
            )
        if str(request.url).endswith("/sp/campaigns/list"):
            externo = json.loads(request.content)["campaignIdFilter"]["include"][0]
            estado = "PAUSED" if externo in self.pausadas else "ENABLED"
            return httpx.Response(
                200,
                json={"campaigns": [{"campaignId": externo, "state": estado}]},
            )
        return super().__call__(request)


_FILAS_LOTE = [(rol, f"c-{rol}", 50 + i) for i, rol in enumerate(fp.ROLES_ORDEN_CREACION)]


def test_desarmar_pausa_las_5_y_apaga_sus_goals(monkeypatch, capsys):
    conn_admin = _ConnFalsa(grupo=_FILAS_LOTE)
    amazon = _AmazonDesarme()
    apagados = []
    _frontera_mutacion(monkeypatch, _ConnFalsa(), conn_admin, amazon)
    monkeypatch.setattr(
        fl.goals_write,
        "edita_goal",
        lambda c, gid, **kw: apagados.append((gid, kw["enabled"])) or {},
    )
    monkeypatch.setattr(
        sys,
        "argv",
        ["fabrica_campanas.py", "--desarmar", "L1", "--acepto-mutacion-real", "--go", "pausa"],
    )
    assert fc.main() == 0
    assert len(amazon.puts) == 5
    assert apagados == [(gid, False) for _, _, gid in _FILAS_LOTE]
    sellos = [
        p
        for s, p in conn_admin.escrituras
        if s.lower().startswith("update fabrica_lote ") and p[0] == "desarmado"
    ]
    assert len(sellos) == 1
    assert _eventos(capsys)[-1]["evento"] == "reconciliacion_final"


def test_desarmar_sin_go_es_dry_run_y_readback_malo_detiene(monkeypatch, capsys):
    conn_admin = _ConnFalsa(grupo=_FILAS_LOTE)
    amazon = _AmazonDesarme()
    _frontera_mutacion(monkeypatch, _ConnFalsa(), conn_admin, amazon)
    monkeypatch.setattr(sys, "argv", ["fabrica_campanas.py", "--desarmar", "L1"])
    assert fc.main() == 0 and amazon.puts == [] and conn_admin.escrituras == []
    monkeypatch.setattr(
        sys, "argv", ["fabrica_campanas.py", "--desarmar", "L1", "--acepto-mutacion-real"]
    )
    with pytest.raises(fd.Abortar, match="go"):
        fc.main()
    amazon = _AmazonDesarme(estado_readback="ENABLED")
    _frontera_mutacion(monkeypatch, _ConnFalsa(), conn_admin, amazon)
    monkeypatch.setattr(
        sys,
        "argv",
        ["fabrica_campanas.py", "--desarmar", "L1", "--acepto-mutacion-real", "--go", "pausa"],
    )
    with pytest.raises(fd.Abortar, match="readback"):
        fc.main()
    assert len(amazon.puts) == 1


def test_desarmar_lote_sin_pasos_applied_aborta(monkeypatch):
    conn_admin = _ConnFalsa(grupo=[])
    _frontera_mutacion(monkeypatch, _ConnFalsa(), conn_admin, _AmazonDesarme())
    monkeypatch.setattr(
        sys,
        "argv",
        ["fabrica_campanas.py", "--desarmar", "L9", "--acepto-mutacion-real", "--go", "x"],
    )
    with pytest.raises(fd.Abortar, match="L9") as exc_info:
        fc.main()
    assert "applied, o failed" not in str(exc_info.value)


def test_desarmar_lote_failed_a_medias_pausa_lo_applied_y_lo_failed_con_external(
    monkeypatch, capsys
):
    filas = [(rol, f"c-{rol}", None) for rol in fp.ROLES_ORDEN_CREACION[:3]]
    rol_broad = fp.ROLES_ORDEN_CREACION[3]
    filas.append((rol_broad, f"c-{rol_broad}", None))
    conn_admin = _ConnFalsa(grupo=filas)
    amazon = _AmazonDesarme()
    apagados = []
    _frontera_mutacion(monkeypatch, _ConnFalsa(), conn_admin, amazon)

    def _edita(c, gid, **kw):
        apagados.append((gid, kw))
        return {}

    monkeypatch.setattr(fl.goals_write, "edita_goal", _edita)
    monkeypatch.setattr(
        sys,
        "argv",
        ["fabrica_campanas.py", "--desarmar", "L7", "--acepto-mutacion-real", "--go", "pausa"],
    )
    assert fc.main() == 0
    assert len(amazon.puts) == 4
    assert apagados == []
    sellos = [
        p
        for s, p in conn_admin.escrituras
        if s.lower().startswith("update fabrica_lote ") and p[0] == "desarmado"
    ]
    assert len(sellos) == 1
    assert _eventos(capsys)[-1]["evento"] == "reconciliacion_final"


def test_lote_v2_parcial_se_recupera_sin_post_de_creacion(monkeypatch):
    class _ConnParcialV2(_ConnFalsa):
        def execute(self, sql, params=None):
            plano = " ".join(str(sql).split())
            bajo = plano.lower()
            if bajo.startswith("update fabrica_lote_paso set estado = 'applied'"):
                paso_id = params[-1]
                self.pasos_ledger = [
                    (
                        orden,
                        rol,
                        recurso,
                        "applied" if orden == paso_id else estado,
                        external,
                        payload,
                        ack,
                        "ENABLED" if orden == paso_id else readback,
                    )
                    for (
                        orden,
                        rol,
                        recurso,
                        estado,
                        external,
                        payload,
                        ack,
                        readback,
                    ) in self.pasos_ledger
                ]
            if "from fabrica_lote_paso" in bajo and "recurso in" in bajo:
                return _Cursor(_camp_ag_de_ledger(self.pasos_ledger))
            return super().execute(sql, params)

    plan = _plan_v2_min()
    ledger = _filas_ledger(plan)
    orden, rol, recurso, _estado, external, payload, _ack, _readback = ledger[-1]
    ledger[-1] = (orden, rol, recurso, "failed", external, payload, {"status": 207}, None)
    pendiente = ledger[-1]
    orden, rol, recurso, _estado, external, payload, _ack, _readback = pendiente
    assert external is not None
    conn_admin = _ConnParcialV2(
        lote_fila=(fp.plan_v2_como_json(plan), "failed"),
        pendientes=[
            (
                orden,
                "L2",
                rol,
                "amazon_mx",
                recurso,
                "/sp/productAds",
                external,
                payload,
            )
        ],
        pasos_ledger=ledger,
        grupo=[(rol, f"c-{rol}", None) for rol in fp.ROLES_ORDEN_CREACION],
    )
    amazon = _AmazonRecuperacion()
    amazon.objetos[external] = payload
    _frontera_mutacion(monkeypatch, _ConnFalsa(), conn_admin, amazon, stub_registrar=False)
    monkeypatch.setattr(fr, "_sync", lambda cliente: None)
    monkeypatch.setattr(fr, "_id_entidad", lambda c, p, k, e: 7)
    monkeypatch.setattr(fr.goals_write, "crea_goal", lambda c, **kw: {"id": 1})

    monkeypatch.setattr(sys, "argv", ["fabrica_campanas.py", "--reconciliar", "--lote", "L2"])
    assert fc.main() == 0
    monkeypatch.setattr(sys, "argv", ["fabrica_campanas.py", "--registrar", "L2"])
    assert fc.main() == 0
    monkeypatch.setattr(
        sys,
        "argv",
        ["fabrica_campanas.py", "--desarmar", "L2", "--acepto-mutacion-real", "--go", "pausa"],
    )
    assert fc.main() == 0

    assert len(amazon.puts) == 5
    assert not [
        pedido
        for pedido in amazon.pedidos
        for path in fp.PATH_CREATE.values()
        if pedido.method == "POST" and pedido.url.path == path
    ]
    assert any("estado = 'applied'" in sql.lower() for sql, _ in conn_admin.escrituras)
    assert any("insert into campana_grupo " in sql.lower() for sql, _ in conn_admin.escrituras)


@_skip_db
def test_ensayo_staging_lote_v2_parcial_se_recupera_sin_post_de_creacion(monkeypatch):
    """Ensayo aislado: recupera un lote v2 parcial sin repetir POST de creacion."""
    import psycopg

    with db_fabrica("orbit_fab_rollback_v2") as conn:
        product_id, listing_id_1 = _producto(conn, asin="B0AAAAAAAA", seller_sku="SS-1")
        listing_id_2 = conn.execute(
            "INSERT INTO listing (product_id, platform, external_id, seller_sku)"
            " VALUES (%s, 'amazon_mx', 'B0AAAAAAAB', 'SS-2') RETURNING id",
            (product_id,),
        ).fetchone()[0]
        plan = dataclasses.replace(
            _plan_v2_min(),
            publicaciones=(
                fp.PublicacionGrupoV2(
                    listing_id_1,
                    product_id,
                    "B0AAAAAAAA",
                    "SS-1",
                    "amazon_mx",
                    None,
                ),
                fp.PublicacionGrupoV2(
                    listing_id_2,
                    product_id,
                    "B0AAAAAAAB",
                    "SS-2",
                    "amazon_mx",
                    Decimal("-5"),
                ),
            ),
        )
        ledger = _filas_ledger(plan)
        orden, rol, recurso, _estado, external, payload, _ack, _readback = ledger[-1]
        ledger[-1] = (orden, rol, recurso, "failed", external, payload, {"status": 207}, None)
        assert external is not None
        conn.execute(
            "INSERT INTO fabrica_lote (lote, platform, tipo_producto, nombre_base, go_literal,"
            " huella, plan, modo_goal, estado) VALUES"
            " (%s, 'amazon_mx', 'collar_perro', 'Collar', 'go', 'h-v2', %s, 'shadow', 'failed')",
            ("L2", Json(fp.plan_v2_como_json(plan))),
        )
        _siembra_ledger_pg(conn, "L2", ledger)
        for rol_actual in fp.ROLES_ORDEN_CREACION:
            campaign = next(
                external_id
                for _orden, rol_ledger, recurso_ledger, _estado, external_id, *_rest in ledger
                if rol_ledger == rol_actual and recurso_ledger == "campaign"
            )
            ad_group = next(
                external_id
                for _orden, rol_ledger, recurso_ledger, _estado, external_id, *_rest in ledger
                if rol_ledger == rol_actual and recurso_ledger == "ad_group"
            )
            campaign_id = _entidad(conn, "amazon_mx", "campaign", campaign)
            _entidad(conn, "amazon_mx", "ad_group", ad_group, parent=campaign_id)

        amazon = _AmazonRecuperacion()
        amazon.objetos[external] = payload
        _frontera_mutacion(monkeypatch, _ConnFalsa(), _ConnFalsa(), amazon, stub_registrar=False)
        monkeypatch.setattr(fr, "_sync", lambda cliente: None)

        def conecta_admin(dsn):
            assert dsn == "dsn-admin"
            return psycopg.connect(_test_dsn(), dbname=conn.info.dbname)

        monkeypatch.setattr(fm, "connect", conecta_admin)
        monkeypatch.setattr(sys, "argv", ["fabrica_campanas.py", "--reconciliar", "--lote", "L2"])
        assert fc.main() == 0
        monkeypatch.setattr(sys, "argv", ["fabrica_campanas.py", "--registrar", "L2"])
        assert fc.main() == 0
        monkeypatch.setattr(
            sys,
            "argv",
            ["fabrica_campanas.py", "--desarmar", "L2", "--acepto-mutacion-real", "--go", "pausa"],
        )
        assert fc.main() == 0

        assert conn.execute("SELECT estado FROM fabrica_lote WHERE lote = 'L2'").fetchone() == (
            "desarmado",
        )
        # R09-I: el desarme deja una fila de pausa sellada applied por
        # rol, continuando el ledger (antes no escribia ninguna).
        assert conn.execute(
            "SELECT count(*) FROM fabrica_lote_paso WHERE lote = 'L2' AND estado = 'applied'"
        ).fetchone()[0] == len(ledger) + len(fp.ROLES_ORDEN_CREACION)
        assert (
            conn.execute("SELECT count(*) FROM campana_grupo WHERE lote = 'L2'").fetchone()[0] == 1
        )
        assert (
            conn.execute(
                "SELECT count(*) FROM campana_grupo_producto p"
                " JOIN campana_grupo g ON g.id = p.grupo_id WHERE g.lote = 'L2'"
            ).fetchone()[0]
            == 2
        )
        assert (
            conn.execute(
                "SELECT count(*) FROM ads_optimizer_goal WHERE enabled = false"
            ).fetchone()[0]
            == 5
        )
        assert len(amazon.puts) == 5
        assert amazon.posts("/sp/campaigns") == []


_PENDIENTES = [
    (
        1,
        "L1",
        "category_exact",
        "amazon_mx",
        "campaign",
        "/sp/campaigns",
        "campaigns-1",
        {"name": "x"},
    ),
    (2, "L1", "category_exact", "amazon_mx", "ad_group", "/sp/adGroups", None, {"name": "y"}),
    (
        3,
        "L1",
        "category_phrase",
        "amazon_mx",
        "keyword",
        "/sp/keywords",
        "keywords-9",
        {"keywordText": "k", "matchType": "PHRASE"},
    ),
]


def test_reconciliar_promueve_solo_lo_verificado_y_aborta_si_queda_sin_verificar(
    monkeypatch, capsys
):
    conn_admin = _ConnFalsa(pendientes=_PENDIENTES)
    amazon = _Amazon()
    amazon.objetos = {
        "campaigns-1": {"name": "x"},
        "keywords-9": {"keywordText": "k", "matchType": "PHRASE"},
    }
    _frontera_mutacion(monkeypatch, _ConnFalsa(), conn_admin, amazon)
    monkeypatch.setattr(sys, "argv", ["fabrica_campanas.py", "--reconciliar", "--lote", "L1"])
    with pytest.raises(fd.Abortar, match="sin verificar"):
        fc.main()
    promovidos = [p for s, p in conn_admin.escrituras if "estado = 'applied'" in s.lower()]
    assert [p[-1] for p in promovidos] == [1, 3]
    resumen = [e for e in _eventos(capsys) if e["evento"] == "reconciliacion"][0]
    assert resumen["recuperadas"] == 2 and resumen["sin_verificar"] == 1


def test_reconciliar_aborta_si_vive_pero_no_cuadra(monkeypatch, capsys):
    conn_admin = _ConnFalsa(pendientes=_PENDIENTES)
    amazon = _Amazon()
    amazon.objetos = {
        "campaigns-1": {"name": "x"},
        "keywords-9": {"keywordText": "OTRA", "matchType": "PHRASE"},
    }
    _frontera_mutacion(monkeypatch, _ConnFalsa(), conn_admin, amazon)
    monkeypatch.setattr(sys, "argv", ["fabrica_campanas.py", "--reconciliar", "--lote", "L1"])
    with pytest.raises(fd.Abortar, match="no cuadran"):
        fc.main()
    promovidos = [p for s, p in conn_admin.escrituras if "estado = 'applied'" in s.lower()]
    assert [p[-1] for p in promovidos] == [1]
    resumen = [e for e in _eventos(capsys) if e["evento"] == "reconciliacion"][0]
    assert resumen["ausentes"] == 1 and resumen["sin_verificar"] == 1


def test_reconciliar_con_plataforma_excluye_la_otra_y_no_la_cuenta(monkeypatch, capsys):
    pendientes = _PENDIENTES + [
        (
            4,
            "L2",
            "category_exact",
            "amazon_us",
            "campaign",
            "/sp/campaigns",
            "campaigns-9",
            {"name": "us"},
        ),
    ]
    conn_admin = _ConnFalsa(pendientes=pendientes)
    amazon = _Amazon()
    amazon.objetos = {
        "campaigns-1": {"name": "x"},
        "keywords-9": {"keywordText": "k", "matchType": "PHRASE"},
        "campaigns-9": {"name": "us"},
    }
    _frontera_mutacion(monkeypatch, _ConnFalsa(), conn_admin, amazon)
    monkeypatch.setattr(
        sys, "argv", ["fabrica_campanas.py", "--reconciliar", "--plataforma", "amazon_mx"]
    )
    with pytest.raises(fd.Abortar, match="sin verificar"):
        fc.main()
    assert amazon.posts("/sp/campaigns") == []
    lists = [p for p in amazon.pedidos if str(p.url).endswith("/list")]
    assert all(b"campaigns-9" not in p.content for p in lists), "el paso US no se LISTea"
    promovidos = [p for s, p in conn_admin.escrituras if "estado = 'applied'" in s.lower()]
    assert [p[-1] for p in promovidos] == [1, 3]
    resumen = [e for e in _eventos(capsys) if e["evento"] == "reconciliacion"][0]
    assert resumen["pendientes"] == 3 and resumen["recuperadas"] == 2
    assert resumen["sin_verificar"] == 1


def test_reconciliar_lote_y_plataforma_cruzados_aborta(monkeypatch):
    conn_admin = _ConnFalsa(lote_platform="amazon_mx", pendientes=_PENDIENTES)
    _frontera_mutacion(monkeypatch, _ConnFalsa(), conn_admin, _Amazon())
    monkeypatch.setattr(
        sys,
        "argv",
        ["fabrica_campanas.py", "--reconciliar", "--lote", "L1", "--plataforma", "amazon_us"],
    )
    with pytest.raises(fd.Abortar, match="contradictorios"):
        fc.main()


@_skip_db
def test_sql_del_ledger_contra_postgres_real():
    with db_fabrica("orbit_fab_sql") as conn:
        fm._inserta_lote(conn, "L1", _plan_min(), "h", "go")
        ctx = fm._Ctx(None, None, 101, conn, "L1")
        paso_c = fp.Paso("category_exact", "campaign", "/sp/campaigns", {"name": "x"}, "c")
        paso_a = fp.Paso("category_phrase", "ad_group", "/sp/adGroups", {"name": "y"}, "a")
        pid1 = fm._inserta_paso(ctx, paso_c, {"name": "x"})
        fm._sella_paso(ctx, pid1, True, "c-1", {"ok": 1}, "ENABLED")
        pid2 = fm._inserta_paso(ctx, paso_a, {"name": "y"})
        fm._sella_paso(ctx, pid2, False, "ag-2", {"status": 207}, "PAUSED")
        paso_c2 = fp.Paso("category_broad", "campaign", "/sp/campaigns", {"name": "z"}, "c")
        pid3 = fm._inserta_paso(ctx, paso_c2, {"name": "z"})
        fm._sella_paso(ctx, pid3, False, "c-3", {"status": 207}, "PAUSED")
        paso_c3 = fp.Paso("auto_discovery", "campaign", "/sp/campaigns", {"name": "w"}, "c")
        pid4 = fm._inserta_paso(ctx, paso_c3, {"name": "w"})
        fm._sella_paso(ctx, pid4, False, None, {"status": 400}, None)
        filas = conn.execute(fl._SQL_CAMPANAS_DEL_LOTE, ("L1",)).fetchall()
        assert [(f[0], f[1], f[2]) for f in filas] == [
            ("category_exact", "c-1", None),
            ("category_broad", "c-3", None),
        ]
        pend = conn.execute(fl._SQL_PENDIENTES, ("L1", "L1", None, None)).fetchall()
        esperado = [
            (pid2, "ad_group", "/sp/adGroups", "ag-2"),
            (pid3, "campaign", "/sp/campaigns", "c-3"),
            (pid4, "campaign", "/sp/campaigns", None),
        ]
        assert [(p[0], p[4], p[5], p[6]) for p in pend] == esperado
        assert {p[3] for p in pend} == {"amazon_mx"}
        conn.execute(fl._SQL_PROMUEVE_APPLIED, (json.dumps({"fuente": "t"}), "ENABLED", pid2))
        conn.execute(fl._SQL_PROMUEVE_APPLIED, (json.dumps({"fuente": "t"}), "ENABLED", pid3))
        conn.commit()
        pend_final = conn.execute(fl._SQL_PENDIENTES, ("L1", "L1", None, None)).fetchall()
        assert [(p[0], p[6]) for p in pend_final] == [(pid4, None)]
        fm._sella_lote(conn, "L1", "failed", "detalle")
        fila = conn.execute("SELECT estado, detalle FROM fabrica_lote WHERE lote = 'L1'").fetchone()
        assert fila == ("failed", "detalle")


# I.1 (BIDS 02 s5): grupo de dos ------------------------------------------------------------------


def _plan_dos_roles():
    import dataclasses

    base = _plan_v2_min()
    return dataclasses.replace(
        base,
        roles=("category_exact", "auto_discovery"),
        parametros={
            rol: fp.ParametrosRol(rol, Decimal("120"), Decimal("6.00"))
            for rol in ("category_exact", "auto_discovery")
        },
    )


@_skip_db
def test_mutar_plan_dos_roles_crea_dos_y_registra_impulso(monkeypatch):
    """I.1: con un plan de dos roles y --esperado 2, _mutar crea 2 campanas,
    2 ad groups, 2 filas de rol y 2 goals, y el grupo queda tipo impulso."""
    import psycopg
    from test_migracion_0064 import SQL64

    with db_fabrica("orbit_i1_mutar") as conn:
        conn.execute(SQL64)
        plan = _plan_dos_roles()
        huella = fp.huella_plan_v2(plan)
        args = SimpleNamespace(esperado=2, huella=huella, go="impulso test")
        for i in (1, 2):
            camp = _entidad(conn, "amazon_mx", "campaign", f"campaigns-{i}")
            _entidad(conn, "amazon_mx", "ad_group", f"adGroups-{i}", parent=camp)
        conn.execute(
            "INSERT INTO product (id, odoo_sku, name) OVERRIDING SYSTEM VALUE"
            " VALUES (1, 'SS-1', 'SS-1')"
        )
        conn.execute(
            "INSERT INTO listing (id, product_id, platform, external_id, seller_sku)"
            " OVERRIDING SYSTEM VALUE VALUES (11, 1, 'amazon_mx', 'B0AAAAAAAA', 'SS-1'),"
            " (12, 1, 'amazon_mx', 'B0AAAAAAAB', 'SS-2')"
        )
        with psycopg.connect(_test_dsn(), dbname=conn.info.dbname) as conn_motor:
            amazon = _Amazon()
            _frontera_mutacion(monkeypatch, _conn_plan(), conn_motor, amazon, stub_registrar=False)
            monkeypatch.setattr(fr, "_sync", lambda cliente: None)
            assert fm._mutar(args, plan, huella, lote="i1-dos") == 0
        assert len(amazon.posts("/sp/campaigns")) == 2
        assert len(amazon.posts("/sp/adGroups")) == 2
        assert conn.execute("SELECT count(*) FROM campana_grupo_rol").fetchone() == (2,)
        assert conn.execute("SELECT tipo FROM campana_grupo").fetchone() == ("impulso",)
        assert conn.execute("SELECT count(*) FROM ads_optimizer_goal").fetchone() == (2,)


@_skip_db
def test_registrar_tipifica_por_roles_de_impulso_no_literal(monkeypatch):
    """R09-r2: _registrar compara plan.roles contra ROLES_IMPULSO (si
    cambian, el grupo ya no sale impulso)."""
    import psycopg
    from test_migracion_0064 import SQL64

    with db_fabrica("orbit_i1_tupla") as conn:
        conn.execute(SQL64)
        plan = _plan_dos_roles()
        huella = fp.huella_plan_v2(plan)
        args = SimpleNamespace(esperado=2, huella=huella, go="impulso test")
        for i in (1, 2):
            camp = _entidad(conn, "amazon_mx", "campaign", f"campaigns-{i}")
            _entidad(conn, "amazon_mx", "ad_group", f"adGroups-{i}", parent=camp)
        conn.execute(
            "INSERT INTO product (id, odoo_sku, name) OVERRIDING SYSTEM VALUE"
            " VALUES (1, 'SS-1', 'SS-1')"
        )
        conn.execute(
            "INSERT INTO listing (id, product_id, platform, external_id, seller_sku)"
            " OVERRIDING SYSTEM VALUE VALUES (11, 1, 'amazon_mx', 'B0AAAAAAAA', 'SS-1'),"
            " (12, 1, 'amazon_mx', 'B0AAAAAAAB', 'SS-2')"
        )
        with psycopg.connect(_test_dsn(), dbname=conn.info.dbname) as conn_motor:
            amazon = _Amazon()
            _frontera_mutacion(monkeypatch, _conn_plan(), conn_motor, amazon, stub_registrar=False)
            monkeypatch.setattr(fr, "_sync", lambda cliente: None)
            monkeypatch.setattr(fp, "ROLES_IMPULSO", ("solo_un_rol",))
            assert fm._mutar(args, plan, huella, lote="i1-tupla") == 0
        assert conn.execute("SELECT tipo FROM campana_grupo").fetchone() == ("fabrica5",)


def test_mutar_plan_dos_roles_con_esperado_cinco_aborta_sin_post(monkeypatch):
    """I.1: con --esperado 5 y un plan de dos, _mutar aborta sin POST."""
    plan = _plan_dos_roles()
    huella = fp.huella_plan_v2(plan)
    args = SimpleNamespace(esperado=5, huella=huella, go="impulso test")
    amazon = _Amazon()
    _frontera_mutacion(monkeypatch, _conn_plan(), _ConnFalsa(), amazon)
    with pytest.raises(fd.Abortar, match="esperado 5"):
        fm._mutar(args, plan, huella, lote="i1-aborta")
    assert amazon.pedidos == []


# I.3 (BIDS 02 s5): pausar y reanudar un lote sin desarmarlo ----------------------------


def _ctx_pausa(conn, transporte, lote):
    proveedor = transporte.handler

    def handler(request):
        if request.url.host == "api.amazon.com":
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
        return proveedor(request)

    escritor = AdsWriteClient(
        _CREDS,
        platform="amazon_mx",
        profile_id=101,
        modo_confirmado="live",
        transport=httpx.MockTransport(handler),
        sleep=lambda _s: None,
    )
    return fm._Ctx(escritor, _ClienteLectura(httpx.MockTransport(handler)), 101, conn, lote)


def _lote_applied_dos(conn):
    from test_migracion_0064 import SQL64
    from test_migracion_0065 import SQL65
    from test_migracion_0066 import SQL66
    from test_migracion_0068 import SQL68

    conn.execute(SQL64)
    conn.execute(SQL65)
    conn.execute(SQL66)
    conn.execute(SQL68)
    conn.execute(
        "INSERT INTO fabrica_lote (lote, platform, tipo_producto, nombre_base,"
        " go_literal, huella, plan, modo_goal, estado) VALUES ('LP2', 'amazon_mx',"
        " 'aros', 'Base', 'go', 'h', '{}', 'shadow', 'applied')"
    )
    for i, rol in enumerate(("category_exact", "auto_discovery")):
        conn.execute(
            "INSERT INTO fabrica_lote_paso (lote, orden, rol, recurso, request_payload,"
            " estado, external_id, ack, readback_estado) VALUES ('LP2', %s, %s, 'campaign',"
            " '{}', 'applied', %s, '{}', 'ENABLED')",
            (10 + i, rol, f"c-{i}"),
        )


def _handler_pausa(estado):
    def handler(request):
        if request.url.path == "/sp/campaigns":
            cuerpo = json.loads(request.content)["campaigns"][0]
            assert cuerpo["state"] == estado
            return httpx.Response(207, json={"campaigns": {"success": [{"index": 0}], "error": []}})
        pedido = json.loads(request.content)["campaignIdFilter"]["include"][0]
        return httpx.Response(
            200, json={"campaigns": [{"campaignId": pedido, "state": estado, "name": "n"}]}
        )

    return handler


@_skip_db
def test_pausar_lote_fila_pre_put_y_no_toca_goals():
    """I.3: pausar_lote deja fila en el ledger antes de cada PUT, pausa
    con readback, sella pausado y no toca los goals."""
    with db_fabrica("orbit_i3_pl") as conn:
        _lote_applied_dos(conn)
        gid = conn.execute(
            "INSERT INTO ad_entity (platform, kind, external_id) VALUES ('amazon_mx',"
            " 'campaign', 'c-0') RETURNING id"
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO ads_optimizer_goal (scope, ad_entity_id, enabled, mode,"
            " bid_currency, bid_floor, bid_ceiling) VALUES ('campaign', %s, true,"
            " 'shadow', 'MXN', 0.10, 2.50)",
            (gid,),
        )
        ctx = _ctx_pausa(conn, httpx.MockTransport(_handler_pausa("PAUSED")), "LP2")
        fl.pausar_lote(ctx, "LP2", "dueno")
        assert conn.execute("SELECT estado FROM fabrica_lote WHERE lote = 'LP2'").fetchone() == (
            "pausado",
        )
        filas = conn.execute(
            "SELECT request_payload, estado FROM fabrica_lote_paso WHERE lote = 'LP2'"
            " AND request_payload::text LIKE '%PAUSED%'"
        ).fetchall()
        assert len(filas) == 2 and all(f[1] == "applied" for f in filas)
        assert conn.execute(
            "SELECT enabled, mode FROM ads_optimizer_goal WHERE ad_entity_id = %s", (gid,)
        ).fetchone() == (True, "shadow")


@_skip_db
def test_reanudar_lote_revive():
    """I.3: reanudar_lote revive un lote pausado."""
    with db_fabrica("orbit_i3_rl") as conn:
        _lote_applied_dos(conn)
        conn.execute("UPDATE fabrica_lote SET estado = 'pausado' WHERE lote = 'LP2'")
        ctx = _ctx_pausa(conn, httpx.MockTransport(_handler_pausa("ENABLED")), "LP2")
        fl.reanudar_lote(ctx, "LP2", "dueno")
        assert conn.execute("SELECT estado FROM fabrica_lote WHERE lote = 'LP2'").fetchone() == (
            "applied",
        )


def _lote_applied_orden_real(conn, lote="LP1"):
    """Lote applied con pasos 1..2 como los deja _mutar (no 10+i)."""
    from test_migracion_0064 import SQL64
    from test_migracion_0065 import SQL65
    from test_migracion_0066 import SQL66
    from test_migracion_0068 import SQL68

    conn.execute(SQL64)
    conn.execute(SQL65)
    conn.execute(SQL66)
    conn.execute(SQL68)
    conn.execute(
        "INSERT INTO fabrica_lote (lote, platform, tipo_producto, nombre_base,"
        " go_literal, huella, plan, modo_goal, estado) VALUES (%s, 'amazon_mx',"
        " 'aros', 'Base', 'go', 'h', '{}', 'shadow', 'applied')",
        (lote,),
    )
    for i, rol in enumerate(("category_exact", "auto_discovery"), start=1):
        conn.execute(
            "INSERT INTO fabrica_lote_paso (lote, orden, rol, recurso, request_payload,"
            " estado, external_id, ack, readback_estado) VALUES (%s, %s, %s, 'campaign',"
            " '{}', 'applied', %s, '{}', 'ENABLED')",
            (lote, i, rol, f"c-{i}"),
        )
    conn.commit()


def _handler_pausa_cuenta(puts):
    def handler(request):
        if request.url.path == "/sp/campaigns" and request.method == "PUT":
            cuerpo = json.loads(request.content)["campaigns"][0]
            puts.append((cuerpo["campaignId"], cuerpo["state"]))
            return httpx.Response(207, json={"campaigns": {"success": [{"index": 0}], "error": []}})
        pedido = json.loads(request.content)["campaignIdFilter"]["include"][0]
        estado = next((e for _c, e in reversed(puts) if _c == pedido), "ENABLED")
        return httpx.Response(
            200, json={"campaigns": [{"campaignId": pedido, "state": estado, "name": "n"}]}
        )

    return handler


@_skip_db
def test_pausar_lote_continua_el_ledger_y_no_repite_puts():
    """R09-r2 A-1/A-8: con pasos 1..2 de _mutar, pausar no colisiona
    UNIQUE(lote, orden), pausa una vez por rol, y reanudar no repite
    los PUTs historicos."""
    with db_fabrica("orbit_i3_pl1") as conn:
        _lote_applied_orden_real(conn)
        puts: list = []
        ctx = _ctx_pausa(conn, httpx.MockTransport(_handler_pausa_cuenta(puts)), "LP1")
        fl.pausar_lote(ctx, "LP1", "dueno")
        assert conn.execute("SELECT estado FROM fabrica_lote WHERE lote = 'LP1'").fetchone() == (
            "pausado",
        )
        assert [p for _, p in puts] == ["PAUSED", "PAUSED"]
        assert conn.execute(
            "SELECT orden FROM fabrica_lote_paso WHERE lote = 'LP1' ORDER BY orden"
        ).fetchall() == [(1,), (2,), (3,), (4,)]
        puts.clear()
        ctx2 = _ctx_pausa(conn, httpx.MockTransport(_handler_pausa_cuenta(puts)), "LP1")
        fl.reanudar_lote(ctx2, "LP1", "dueno")
        assert [p for _, p in puts] == ["ENABLED", "ENABLED"]


@_skip_db
def test_r09i_desarmar_con_pasos_1_a_n_continua_el_ledger(monkeypatch):
    """R09-I: desarmar un lote aplicado con pasos 1..N deja los pasos
    de pausa en N+1.. sin chocar UNIQUE(lote, orden), como ya hace
    pausar_lote (A-1)."""
    with db_fabrica("orbit_fc_r09i") as conn:
        _lote_applied_orden_real(conn, lote="LI1")
        dsn = _dsn_propia(conn)
        dbname = conn.info.dbname
        _frontera_mutacion(monkeypatch, conn, conn, _AmazonDesarme(), stub_registrar=False)
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "fabrica_campanas",
                "--desarmar",
                "LI1",
                "--acepto-mutacion-real",
                "--go",
                "DESARMAR LI1",
            ],
        )
        assert fc.main() == 0
        conn2 = psycopg.connect(dsn, dbname=dbname)
        try:
            filas = conn2.execute(
                "SELECT orden, estado, request_payload::text FROM fabrica_lote_paso"
                " WHERE lote = 'LI1' ORDER BY orden"
            ).fetchall()
            assert [f[0] for f in filas] == [1, 2, 3, 4]
            nuevos = filas[2:]
            assert all(f[1] == "applied" and "PAUSED" in f[2] for f in nuevos)
            assert conn2.execute(
                "SELECT estado FROM fabrica_lote WHERE lote = 'LI1'"
            ).fetchone() == ("desarmado",)
        finally:
            conn2.close()


class _AmazonDesarmeRechaza(_AmazonDesarme):
    def __call__(self, request):
        if request.method == "PUT":
            self.puts.append(request)
            cuerpo = json.loads(request.content)["campaigns"][0]
            return httpx.Response(
                207,
                json={
                    "campaigns": {
                        "success": [],
                        "error": [{"index": 0, "campaignId": cuerpo["campaignId"]}],
                    }
                },
            )
        return super().__call__(request)


def _corre_desarmar(monkeypatch, amazon, lote="LI1"):
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "fabrica_campanas",
            "--desarmar",
            lote,
            "--acepto-mutacion-real",
            "--go",
            f"DESARMAR {lote}",
        ],
    )
    return fc.main()


@_skip_db
def test_r14r2_desarmar_con_put_rechazado_sella_el_paso_failed(monkeypatch):
    """R14-r2: el lote no se marca desarmado si el PUT de pausa cae."""
    with db_fabrica("orbit_fc_r14r2_fallo") as conn:
        _lote_applied_orden_real(conn, lote="LI1")
        dsn = _dsn_propia(conn)
        dbname = conn.info.dbname
        amazon = _AmazonDesarmeRechaza()
        _frontera_mutacion(monkeypatch, conn, conn, amazon, stub_registrar=False)
        with pytest.raises(fd.Abortar, match="rechazado"):
            _corre_desarmar(monkeypatch, amazon)
        conn2 = psycopg.connect(dsn, dbname=dbname)
        try:
            filas = conn2.execute(
                "SELECT orden, estado FROM fabrica_lote_paso WHERE lote = 'LI1' ORDER BY orden"
            ).fetchall()
            assert filas[:2] == [(1, "applied"), (2, "applied")]
            assert filas[2][1] == "failed"
            assert conn2.execute(
                "SELECT estado FROM fabrica_lote WHERE lote = 'LI1'"
            ).fetchone() == ("applied",)
        finally:
            conn2.close()


@_skip_db
def test_r14r2_desarmar_no_duplica_pasos_por_rol(monkeypatch):
    """R14-r2: el paso repetido del mismo rol no genera un segundo PUT."""
    with db_fabrica("orbit_fc_r14r2_dup") as conn:
        _lote_applied_orden_real(conn, lote="LI1")
        conn.execute(
            "INSERT INTO fabrica_lote_paso (lote, orden, rol, recurso, request_payload,"
            " estado, external_id, ack, readback_estado) VALUES ('LI1', 3, 'category_exact',"
            " 'campaign', '{}', 'applied', 'c-1', '{}', 'PAUSED')"
        )
        conn.commit()
        amazon = _AmazonDesarme()
        dsn = _dsn_propia(conn)
        dbname = conn.info.dbname
        _frontera_mutacion(monkeypatch, conn, conn, amazon, stub_registrar=False)
        assert _corre_desarmar(monkeypatch, amazon) == 0
        assert len(amazon.puts) == 2
        conn2 = psycopg.connect(dsn, dbname=dbname)
        try:
            assert conn2.execute(
                "SELECT estado FROM fabrica_lote WHERE lote = 'LI1'"
            ).fetchone() == ("desarmado",)
        finally:
            conn2.close()


class _AmazonDesarmeTimeout(_AmazonDesarme):
    def __call__(self, request):
        if request.method == "PUT":
            self.puts.append(request)
            raise httpx.ReadTimeout("t", request=request)
        return super().__call__(request)


def _pasos_del_desarme(conn, lote="LI1"):
    return conn.execute(
        "SELECT orden, estado, readback_estado FROM fabrica_lote_paso"
        " WHERE lote = %s ORDER BY orden",
        (lote,),
    ).fetchall()


@_skip_db
def test_r14r3_desarmar_con_put_timeout_sella_el_paso_failed(monkeypatch):
    """R14-r3 B2: el lote sigue applied si el PUT muere a mitad."""
    with db_fabrica("orbit_fc_r14r3_timeout") as conn:
        _lote_applied_orden_real(conn, lote="LI1")
        dsn = _dsn_propia(conn)
        dbname = conn.info.dbname
        amazon = _AmazonDesarmeTimeout()
        _frontera_mutacion(monkeypatch, conn, conn, amazon, stub_registrar=False)
        with pytest.raises(fd.Abortar, match="INCERTO"):
            _corre_desarmar(monkeypatch, amazon)
        conn2 = psycopg.connect(dsn, dbname=dbname)
        try:
            filas = _pasos_del_desarme(conn2)
            assert filas[:2] == [(1, "applied", "ENABLED"), (2, "applied", "ENABLED")]
            assert filas[2][1] == "failed"
            assert conn2.execute(
                "SELECT estado FROM fabrica_lote WHERE lote = 'LI1'"
            ).fetchone() == ("applied",)
        finally:
            conn2.close()


@_skip_db
def test_r14r3_desarmar_con_readback_distinto_sella_el_paso_failed(monkeypatch):
    """R14-r3 B2: el readback_estado guardado es el que volvio."""
    with db_fabrica("orbit_fc_r14r3_readback") as conn:
        _lote_applied_orden_real(conn, lote="LI1")
        dsn = _dsn_propia(conn)
        dbname = conn.info.dbname
        amazon = _AmazonDesarme(estado_readback="ENABLED")
        _frontera_mutacion(monkeypatch, conn, conn, amazon, stub_registrar=False)
        with pytest.raises(fd.Abortar, match="readback"):
            _corre_desarmar(monkeypatch, amazon)
        conn2 = psycopg.connect(dsn, dbname=dbname)
        try:
            filas = _pasos_del_desarme(conn2)
            assert filas[2][1] == "failed"
            assert filas[2][2] == "ENABLED"
            assert conn2.execute(
                "SELECT estado FROM fabrica_lote WHERE lote = 'LI1'"
            ).fetchone() == ("applied",)
        finally:
            conn2.close()


@_skip_db
def test_r14r3_desarmar_con_readback_que_levanta_sella_el_paso_failed(monkeypatch):
    """R14-r3 B2: ningun fallo de _pausa_una deja su fila en planeado."""
    with db_fabrica("orbit_fc_r14r3_rblevanta") as conn:
        _lote_applied_orden_real(conn, lote="LI1")
        dsn = _dsn_propia(conn)
        dbname = conn.info.dbname
        amazon = _AmazonDesarme()
        _frontera_mutacion(monkeypatch, conn, conn, amazon, stub_registrar=False)

        def _truena(*args, **kwargs):
            raise RuntimeError("lectura caida")

        monkeypatch.setattr(fm, "_readback", _truena)
        with pytest.raises(fd.Abortar, match="readback"):
            _corre_desarmar(monkeypatch, amazon)
        conn2 = psycopg.connect(dsn, dbname=dbname)
        try:
            filas = _pasos_del_desarme(conn2)
            assert filas[2][1] == "failed"
            assert conn2.execute(
                "SELECT estado FROM fabrica_lote WHERE lote = 'LI1'"
            ).fetchone() == ("applied",)
        finally:
            conn2.close()


@_skip_db
def test_r14r3_sql_campanas_del_lote_respeta_el_orden_del_ledger():
    """R14-r3: el orden no es el alfabetico de rol."""
    with db_fabrica("orbit_fc_r14r3_orden") as conn:
        fm._inserta_lote(conn, "L1", _plan_min(), "h", "go")
        ctx = fm._Ctx(None, None, 101, conn, "L1")
        for rol, ext in (("auto_discovery", "c-auto"), ("category_exact", "c-exact")):
            paso = fp.Paso(rol, "campaign", "/sp/campaigns", {"name": "x"}, "c")
            pid = fm._inserta_paso(ctx, paso, {"name": "x"})
            fm._sella_paso(ctx, pid, True, ext, {"ok": 1}, "ENABLED")
        filas = conn.execute(fl._SQL_CAMPANAS_DEL_LOTE, ("L1",)).fetchall()
        assert [f[0] for f in filas] == ["auto_discovery", "category_exact"]


@_skip_db
def test_r14r4_desarmar_un_lote_ya_desarmado_aborta_sin_puts(monkeypatch):
    """R14-r4 F7: desarmar dos veces no repite los PUT ni engorda el
    ledger: la segunda corrida aborta por el estado del lote."""
    with db_fabrica("orbit_fc_r14r4_ya") as conn:
        _lote_applied_orden_real(conn, lote="LI1")
        conn.execute("UPDATE fabrica_lote SET estado = 'desarmado' WHERE lote = 'LI1'")
        conn.commit()
        amazon = _AmazonDesarme()
        _frontera_mutacion(monkeypatch, conn, conn, amazon, stub_registrar=False)
        with pytest.raises(fd.Abortar, match="desarmado"):
            _corre_desarmar(monkeypatch, amazon)
        assert amazon.puts == []


@_skip_db
def test_arreglos04_w_j_desarmar_pausa_campana_planeada_con_id(monkeypatch):
    with db_fabrica("orbit_w_j_desarme") as conn:
        _lote_applied_orden_real(conn, lote="LX1")
        conn.execute("UPDATE fabrica_lote SET estado = 'planeado' WHERE lote = 'LX1'")
        conn.execute("DELETE FROM fabrica_lote_paso WHERE lote = 'LX1' AND orden = 2")
        conn.execute(
            "INSERT INTO fabrica_lote_paso (lote, orden, rol, recurso, request_payload,"
            " estado, external_id, ack) VALUES ('LX1', 2, 'category_phrase', 'campaign',"
            " '{}', 'planeado', 'c-phrase', '{}')"
        )
        conn.commit()
        dsn, dbname = _dsn_propia(conn), conn.info.dbname
        amazon = _AmazonDesarme()
        _frontera_mutacion(monkeypatch, conn, conn, amazon, stub_registrar=False)
        assert _corre_desarmar(monkeypatch, amazon, lote="LX1") == 0
        pausadas = sorted(json.loads(p.content)["campaigns"][0]["campaignId"] for p in amazon.puts)
        conn2 = psycopg.connect(dsn, dbname=dbname)
        try:
            estado = conn2.execute("SELECT estado FROM fabrica_lote WHERE lote = 'LX1'").fetchone()
        finally:
            conn2.close()
        assert estado == ("desarmado",)
        assert pausadas == ["c-1", "c-phrase"], (
            f"solo se pauso {pausadas}; c-phrase (id conocido) sigue ENABLED gastando"
        )


@_skip_db
def test_pausar_lote_rechaza_transiciones_ilegales():
    """I.3: desarmado nunca revive, pausar exige applied, reanudar exige
    pausado, lote ausente aborta."""
    with db_fabrica("orbit_i3_nop") as conn:
        _lote_applied_dos(conn)
        conn.execute(
            "INSERT INTO fabrica_lote (lote, platform, tipo_producto, nombre_base,"
            " go_literal, huella, plan, modo_goal, estado) VALUES ('LD', 'amazon_mx',"
            " 'aros', 'Base', 'go', 'h', '{}', 'shadow', 'desarmado')"
        )
        ctx = _ctx_pausa(conn, httpx.MockTransport(_handler_pausa("PAUSED")), "LD")
        with pytest.raises(fd.Abortar, match="nunca revive"):
            fl.pausar_lote(ctx, "LD", "dueno")
        with pytest.raises(fd.Abortar, match="no existe"):
            fl.pausar_lote(ctx, "LX", "dueno")
        ctx2 = _ctx_pausa(conn, httpx.MockTransport(_handler_pausa("ENABLED")), "LP2")
        with pytest.raises(fd.Abortar, match="desde pausado"):
            fl.reanudar_lote(ctx2, "LP2", "dueno")


class _AmazonConPausa(_Amazon):
    """_Amazon con PUT real: pausa y refleja el state en LIST."""

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.pausadas = []
        self.puts = []
        self.post_500_creando = set()

    def __call__(self, request):
        if request.method == "PUT" and str(request.url).endswith("/sp/campaigns"):
            cuerpo = json.loads(request.content)["campaigns"][0]
            self.pausadas.append(cuerpo["campaignId"])
            self.puts.append((cuerpo["campaignId"], cuerpo["state"]))
            self.objetos.setdefault(cuerpo["campaignId"], {})["state"] = cuerpo["state"]
            return httpx.Response(207, json={"campaigns": {"success": [{"index": 0}], "error": []}})
        if request.method == "POST":
            path = str(request.url).replace(fm.API, "")
            n = self.creados.get(path, 0) + 1
            if (path, n) in self.post_500_creando:
                cuerpo = json.loads(request.content)
                envoltura = fp.ENVOLTURA_POR_PATH[path]
                ext = f"{envoltura}-{n}"
                self.creados[path] = n
                self.objetos[ext] = cuerpo[envoltura][0]
                return httpx.Response(500, text="Internal error")
        return super().__call__(request)

    def _list(self, path, body):
        filtro = fp.FILTRO_ID_POR_LIST[path]
        ext = body[filtro]["include"][0]
        contenedor = fp.CONTENEDOR_POR_LIST[path]
        clave = fp.CLAVE_ID_POR_PATH[path.removesuffix("/list")]
        estado = self.objetos.get(ext, {}).get("state", "ENABLED")
        return httpx.Response(
            200, json={contenedor: [{**self.objetos.get(ext, {}), clave: ext, "state": estado}]}
        )


@_skip_db
def test_mutar_revierte_pausa_creadas_al_fallar_segunda(monkeypatch):
    """R09 B2 (A): con revierte_al_fallar, si cae la 2a campana la 1a queda
    PAUSED en Amazon y el lote failed anota el rollback."""
    import psycopg
    from test_migracion_0064 import SQL64

    with db_fabrica("orbit_r3_revierte") as conn:
        conn.execute(SQL64)
        plan = _plan_dos_roles()
        huella = fp.huella_plan_v2(plan)
        args = SimpleNamespace(esperado=2, huella=huella, go="impulso test")
        with psycopg.connect(_test_dsn(), dbname=conn.info.dbname) as conn_motor:
            amazon = _AmazonConPausa(fallar_en=("/sp/campaigns", 2))
            _frontera_mutacion(monkeypatch, _conn_plan(), conn_motor, amazon)
            with pytest.raises(fd.Abortar):
                fm._mutar(args, plan, huella, lote="r3-revierte", revierte_al_fallar=True)
        assert amazon.pausadas == ["campaigns-1"]
        assert amazon.objetos["campaigns-1"]["state"] == "PAUSED"
        fila = conn.execute(
            "SELECT estado, detalle FROM fabrica_lote WHERE lote = 'r3-revierte'"
        ).fetchone()
        assert fila[0] == "failed"
        assert "revertidas: ['campaigns-1']" in fila[1]


@_skip_db
def test_r09r4_n10_activar_lote_sin_campanas_aborta():
    """R09-r4 B6 (N10): activar un lote sin campanas con external
    aborta, no sigue a applied vacio."""
    from types import SimpleNamespace

    with db_fabrica("orbit_r4_n10") as conn:
        from test_migracion_0064 import SQL64
        from test_migracion_0065 import SQL65

        conn.execute(SQL64)
        conn.execute(SQL65)
        conn.execute(
            "INSERT INTO fabrica_lote (lote, platform, tipo_producto, nombre_base,"
            " go_literal, huella, plan, modo_goal, estado) VALUES ('r4-n10', 'amazon_mx',"
            " 'aros', 'Base', 'go', 'h', '{}', 'shadow', 'planeado')"
        )
        ctx = SimpleNamespace(conn_admin=conn, lote="r4-n10")
        with pytest.raises(fd.Abortar, match="nada que activar"):
            fm._activa_campanas(ctx, "r4-n10")


@_skip_db
def test_r09r4_n19_reactiva_no_revive_desarmado():
    """R09-r4 B6 (N19): reactiva_lote sobre un lote desarmado aborta
    (nunca revive), sin PUTs."""
    from types import SimpleNamespace

    with db_fabrica("orbit_r4_n19") as conn:
        from test_migracion_0064 import SQL64
        from test_migracion_0065 import SQL65

        conn.execute(SQL64)
        conn.execute(SQL65)
        conn.execute(
            "INSERT INTO fabrica_lote (lote, platform, tipo_producto, nombre_base,"
            " go_literal, huella, plan, modo_goal, estado) VALUES ('r4-n19', 'amazon_mx',"
            " 'aros', 'Base', 'go', 'h', '{}', 'shadow', 'desarmado')"
        )
        ctx = SimpleNamespace(conn_admin=conn, lote="r4-n19")
        with pytest.raises(fd.Abortar, match="nunca revive"):
            fl.reactiva_lote(ctx, "r4-n19", "impulso-vigia")


class _AmazonPausaFalla(_AmazonConPausa):
    """PUT programable por numero: 'red' (ConnectError), 'expira'
    (aplica + ReadTimeout) o '400' (rechazo). Lo demas aplica."""

    def __init__(self, *a, put_falla=None, **k):
        super().__init__(*a, **k)
        self.put_falla = dict(put_falla or {})
        self.n_put = 0

    def __call__(self, request):
        if request.method == "PUT" and str(request.url).endswith("/sp/campaigns"):
            self.n_put += 1
            modo = self.put_falla.get(self.n_put)
            cuerpo = json.loads(request.content)["campaigns"][0]
            if modo == "red":
                raise httpx.ConnectError("red caida (falso)")
            if modo == "400":
                return httpx.Response(400, json={"code": "400", "details": "rechazado"})
            if modo == "expira":
                self.objetos.setdefault(cuerpo["campaignId"], {})["state"] = cuerpo["state"]
                self.puts.append((cuerpo["campaignId"], cuerpo["state"]))
                raise httpx.ReadTimeout("expiro (falso); Amazon SI aplico")
            if modo == "sordo":
                self.puts.append((cuerpo["campaignId"], cuerpo["state"]))
                return httpx.Response(
                    207, json={"campaigns": {"success": [{"index": 0}], "error": []}}
                )
            if modo == "miente":
                self.objetos.setdefault(cuerpo["campaignId"], {})["state"] = cuerpo["state"]
                self.puts.append((cuerpo["campaignId"], cuerpo["state"]))
                return httpx.Response(400, json={"code": "400", "details": "rechazado"})
        return super().__call__(request)


@_skip_db
def test_r09r4_l3_red_en_activacion_revierte_y_falla_cerrado(monkeypatch):
    """R09-r4 B1 (L3): ConnectError (no Abortar) en el PUT de activar:
    _mutar lo atrapa, revierte (ambas PAUSED) y falla con Abortar,
    no con la excepcion de red pelada."""
    import psycopg
    from test_migracion_0064 import SQL64

    with db_fabrica("orbit_r4_l3") as conn:
        conn.execute(SQL64)
        plan = _plan_dos_roles()
        huella = fp.huella_plan_v2(plan)
        args = SimpleNamespace(esperado=2, huella=huella, go="impulso test")
        with psycopg.connect(_test_dsn(), dbname=conn.info.dbname) as conn_motor:
            amazon = _AmazonPausaFalla(put_falla={2: "red"})
            _frontera_mutacion(monkeypatch, _conn_plan(), conn_motor, amazon)
            with pytest.raises(fd.Abortar):
                fm._mutar(
                    args, plan, huella, lote="r4-l3", revierte_al_fallar=True, crear_pausado=True
                )
        assert amazon.objetos["campaigns-1"]["state"] == "PAUSED"
        assert amazon.objetos["campaigns-2"]["state"] == "PAUSED"
        fila = conn.execute(
            "SELECT estado, detalle FROM fabrica_lote WHERE lote = 'r4-l3'"
        ).fetchone()
        assert fila[0] == "failed"
        assert "revertidas: ['campaigns-1', 'campaigns-2']" in fila[1]


@_skip_db
def test_r09r4_l3b_timeout_tras_aplicar_revierte_ambas(monkeypatch):
    """R09-r4 B1 (L3b): el PUT aplica en Amazon pero la respuesta
    expira: se revierte igual y nada queda ENABLED."""
    import psycopg
    from test_migracion_0064 import SQL64

    with db_fabrica("orbit_r4_l3b") as conn:
        conn.execute(SQL64)
        plan = _plan_dos_roles()
        huella = fp.huella_plan_v2(plan)
        args = SimpleNamespace(esperado=2, huella=huella, go="impulso test")
        with psycopg.connect(_test_dsn(), dbname=conn.info.dbname) as conn_motor:
            amazon = _AmazonPausaFalla(put_falla={2: "expira"})
            _frontera_mutacion(monkeypatch, _conn_plan(), conn_motor, amazon)
            with pytest.raises(fd.Abortar):
                fm._mutar(
                    args, plan, huella, lote="r4-l3b", revierte_al_fallar=True, crear_pausado=True
                )
        assert amazon.objetos["campaigns-1"]["state"] == "PAUSED"
        assert amazon.objetos["campaigns-2"]["state"] == "PAUSED"
        fila = conn.execute("SELECT estado FROM fabrica_lote WHERE lote = 'r4-l3b'").fetchone()
        assert fila[0] == "failed"


@_skip_db
def test_r09r4_n06_rollback_con_readback_malo_lo_registra(monkeypatch):
    """R09-r4 B6 (N06): PUT PAUSED con ack ok pero readback que no
    confirma (sordo): el rollback lo registra como error (no como
    revertida) y el mensaje lo dice."""
    import psycopg
    from test_migracion_0064 import SQL64

    with db_fabrica("orbit_r4_n06") as conn:
        conn.execute(SQL64)
        plan = _plan_dos_roles()
        huella = fp.huella_plan_v2(plan)
        args = SimpleNamespace(esperado=2, huella=huella, go="impulso test")
        with psycopg.connect(_test_dsn(), dbname=conn.info.dbname) as conn_motor:
            amazon = _AmazonPausaFalla(put_falla={2: "400", 3: "sordo", 4: "sordo"})
            _frontera_mutacion(monkeypatch, _conn_plan(), conn_motor, amazon)
            with pytest.raises(fd.Abortar) as exc:
                fm._mutar(
                    args, plan, huella, lote="r4-n06", revierte_al_fallar=True, crear_pausado=True
                )
        assert "rollback incompleto" in str(exc.value)
        assert "readback tras PUT: ENABLED" in str(exc.value)
        fila = conn.execute("SELECT detalle FROM fabrica_lote WHERE lote = 'r4-n06'").fetchone()
        # c2 nacio PAUSED (su PUT ENABLED fue el rechazado): el rollback
        # la confirma; c1 quedo ENABLED y se registra por readback.
        assert "revertidas: ['campaigns-2']" in fila[0]
        assert "campaigns-1: readback tras PUT: ENABLED" in fila[0]


@_skip_db
def test_r09r4_l2_rollback_fallido_lo_dice(monkeypatch):
    """R09-r4 B1 (L2): si la activacion falla Y el rollback tambien,
    el mensaje al dueno dice que puede quedar ENABLED y que el vigia
    la pausa al reconciliar."""
    import psycopg
    from test_migracion_0064 import SQL64

    with db_fabrica("orbit_r4_l2m") as conn:
        conn.execute(SQL64)
        plan = _plan_dos_roles()
        huella = fp.huella_plan_v2(plan)
        args = SimpleNamespace(esperado=2, huella=huella, go="impulso test")
        with psycopg.connect(_test_dsn(), dbname=conn.info.dbname) as conn_motor:
            amazon = _AmazonPausaFalla(put_falla={2: "400", 3: "400", 4: "400"})
            _frontera_mutacion(monkeypatch, _conn_plan(), conn_motor, amazon)
            with pytest.raises(fd.Abortar) as exc:
                fm._mutar(
                    args, plan, huella, lote="r4-l2m", revierte_al_fallar=True, crear_pausado=True
                )
        assert "rollback incompleto" in str(exc.value)
        assert "el vigia la pausa al reconciliar" in str(exc.value)
        assert "PUT PAUSED rechazado (status 400)" in str(exc.value)
        assert amazon.objetos["campaigns-1"]["state"] == "ENABLED"


@_skip_db
def test_r09r4_n08_activa_no_ignora_ack(monkeypatch):
    """R09-r4 B6 (N08): PUT ENABLED que aplica pero responde 400: se
    aborta por el ack (no se sigue porque el readback diga ENABLED)."""
    import psycopg
    from test_migracion_0064 import SQL64

    with db_fabrica("orbit_r4_n08") as conn:
        conn.execute(SQL64)
        plan = _plan_dos_roles()
        huella = fp.huella_plan_v2(plan)
        args = SimpleNamespace(esperado=2, huella=huella, go="impulso test")
        with psycopg.connect(_test_dsn(), dbname=conn.info.dbname) as conn_motor:
            amazon = _AmazonPausaFalla(put_falla={2: "miente"})
            _frontera_mutacion(monkeypatch, _conn_plan(), conn_motor, amazon)
            with pytest.raises(fd.Abortar) as exc:
                fm._mutar(
                    args, plan, huella, lote="r4-n08", revierte_al_fallar=True, crear_pausado=True
                )
        assert "PUT ENABLED de campaigns-2 rechazado (status 400)" in str(exc.value)
        assert conn.execute("SELECT estado FROM fabrica_lote WHERE lote = 'r4-n08'").fetchone() == (
            "failed",
        )


@_skip_db
def test_r09r4_n09_activa_verifica_readback(monkeypatch):
    """R09-r4 B6 (N09): PUT ENABLED sordo (ack ok, no aplica): el
    readback lo detecta y se aborta (no queda applied a medias)."""
    import psycopg
    from test_migracion_0064 import SQL64

    with db_fabrica("orbit_r4_n09") as conn:
        conn.execute(SQL64)
        plan = _plan_dos_roles()
        huella = fp.huella_plan_v2(plan)
        args = SimpleNamespace(esperado=2, huella=huella, go="impulso test")
        with psycopg.connect(_test_dsn(), dbname=conn.info.dbname) as conn_motor:
            amazon = _AmazonPausaFalla(put_falla={1: "sordo", 2: "sordo"})
            _frontera_mutacion(monkeypatch, _conn_plan(), conn_motor, amazon)
            with pytest.raises(fd.Abortar) as exc:
                fm._mutar(
                    args, plan, huella, lote="r4-n09", revierte_al_fallar=True, crear_pausado=True
                )
        assert "tras activar != ENABLED (PAUSED)" in str(exc.value)
        assert conn.execute("SELECT estado FROM fabrica_lote WHERE lote = 'r4-n09'").fetchone() == (
            "failed",
        )


@_skip_db
def test_mutar_sin_revierte_deja_enabled(monkeypatch):
    """R09 B2 (A): sin revierte_al_fallar (fabrica 01) el fallo no pausa:
    el contrato ENABLED + --desarmar queda intacto."""
    import psycopg
    from test_migracion_0064 import SQL64

    with db_fabrica("orbit_r3_sinrev") as conn:
        conn.execute(SQL64)
        plan = _plan_dos_roles()
        huella = fp.huella_plan_v2(plan)
        args = SimpleNamespace(esperado=2, huella=huella, go="impulso test")
        with psycopg.connect(_test_dsn(), dbname=conn.info.dbname) as conn_motor:
            amazon = _AmazonConPausa(fallar_en=("/sp/campaigns", 2))
            _frontera_mutacion(monkeypatch, _conn_plan(), conn_motor, amazon)
            with pytest.raises(fd.Abortar):
                fm._mutar(args, plan, huella, lote="r3-sinrev")
        assert amazon.pausadas == []
        fila = conn.execute(
            "SELECT estado, detalle FROM fabrica_lote WHERE lote = 'r3-sinrev'"
        ).fetchone()
        assert fila[0] == "failed"
        assert "revertidas" not in fila[1]


@_skip_db
def test_mutar_crear_pausado_nace_pausado_y_activa_al_final(monkeypatch):
    """R09 B2 (A2): con crear_pausado los POST nacen PAUSED y, con el lote
    completo, se activan (PUT ENABLED + readback) antes del applied."""
    import psycopg
    from test_migracion_0064 import SQL64

    with db_fabrica("orbit_r3_activar") as conn:
        conn.execute(SQL64)
        plan = _plan_dos_roles()
        huella = fp.huella_plan_v2(plan)
        args = SimpleNamespace(esperado=2, huella=huella, go="impulso test")
        with psycopg.connect(_test_dsn(), dbname=conn.info.dbname) as conn_motor:
            amazon = _AmazonConPausa()
            _frontera_mutacion(monkeypatch, _conn_plan(), conn_motor, amazon)
            assert (
                fm._mutar(
                    args,
                    plan,
                    huella,
                    lote="r3-activar",
                    revierte_al_fallar=True,
                    crear_pausado=True,
                )
                == 0
            )
        posts = [json.loads(p.content)["campaigns"][0] for p in amazon.posts("/sp/campaigns")]
        assert [p["state"] for p in posts] == ["PAUSED", "PAUSED"]
        assert amazon.puts == [("campaigns-1", "ENABLED"), ("campaigns-2", "ENABLED")]
        assert amazon.objetos["campaigns-1"]["state"] == "ENABLED"
        assert amazon.objetos["campaigns-2"]["state"] == "ENABLED"
        assert conn.execute(
            "SELECT estado FROM fabrica_lote WHERE lote = 'r3-activar'"
        ).fetchone() == ("applied",)


@_skip_db
def test_mutar_crear_pausado_fantasma_500_no_gasta(monkeypatch):
    """R09 B2 (A2): 500 incierto en la 2a campana: la fantasma nacio PAUSED
    (no gasta), la 1a se revierte y el lote queda failed."""
    import psycopg
    from test_migracion_0064 import SQL64

    with db_fabrica("orbit_r3_fantasma") as conn:
        conn.execute(SQL64)
        plan = _plan_dos_roles()
        huella = fp.huella_plan_v2(plan)
        args = SimpleNamespace(esperado=2, huella=huella, go="impulso test")
        with psycopg.connect(_test_dsn(), dbname=conn.info.dbname) as conn_motor:
            amazon = _AmazonConPausa()
            amazon.post_500_creando.add(("/sp/campaigns", 2))
            _frontera_mutacion(monkeypatch, _conn_plan(), conn_motor, amazon)
            with pytest.raises(fd.Abortar, match="INCERTO"):
                fm._mutar(
                    args,
                    plan,
                    huella,
                    lote="r3-fantasma",
                    revierte_al_fallar=True,
                    crear_pausado=True,
                )
        assert amazon.objetos["campaigns-2"]["state"] == "PAUSED"
        assert amazon.pausadas == ["campaigns-1"]
        # Ninguna CAMPANA en ENABLED (ad groups y ads bajo campana
        # pausada no sirven: sin vigia no se gasta).
        vivas = [
            e
            for e, o in amazon.objetos.items()
            if e.startswith("campaigns-") and o.get("state") == "ENABLED"
        ]
        assert vivas == []
        assert conn.execute(
            "SELECT estado FROM fabrica_lote WHERE lote = 'r3-fantasma'"
        ).fetchone() == ("failed",)


def _handler_estados(estados, puts):
    """Mock con state por campana: LIST lee, PUT escribe."""

    def handler(request):
        if request.url.path == "/sp/campaigns":
            cuerpo = json.loads(request.content)["campaigns"][0]
            puts.append((cuerpo["campaignId"], cuerpo["state"]))
            estados[cuerpo["campaignId"]] = cuerpo["state"]
            return httpx.Response(207, json={"campaigns": {"success": [{"index": 0}], "error": []}})
        pedido = json.loads(request.content)["campaignIdFilter"]["include"][0]
        return httpx.Response(
            200, json={"campaigns": [{"campaignId": pedido, "state": estados[pedido], "name": "n"}]}
        )

    return handler


@_skip_db
def test_reactiva_lote_pausado_activa_todo_y_sella_applied():
    """R09 B4 (D): lote pausado con las 2 pausadas en Amazon: PUT ENABLED
    a las 2 (ledger + readback) y el lote vuelve a applied."""
    with db_fabrica("orbit_r3_reactiva") as conn:
        _lote_applied_dos(conn)
        conn.execute("UPDATE fabrica_lote SET estado = 'pausado' WHERE lote = 'LP2'")
        conn.commit()
        estados = {"c-0": "PAUSED", "c-1": "PAUSED"}
        puts = []
        ctx = _ctx_pausa(conn, httpx.MockTransport(_handler_estados(estados, puts)), "LP2")
        fl.reactiva_lote(ctx, "LP2", "dueno")
        assert puts == [("c-0", "ENABLED"), ("c-1", "ENABLED")]
        assert estados == {"c-0": "ENABLED", "c-1": "ENABLED"}
        assert conn.execute("SELECT estado FROM fabrica_lote WHERE lote = 'LP2'").fetchone() == (
            "applied",
        )
        assert conn.execute(
            "SELECT count(*) FROM fabrica_lote_paso WHERE lote = 'LP2'"
            " AND request_payload->>'state' = 'ENABLED' AND estado = 'applied'"
        ).fetchone() == (2,)


@_skip_db
def test_reactiva_lote_applied_solo_suelta():
    """R09 B4 (A): lote applied con una campana PAUSED en Amazon: solo esa
    recibe PUT; el lote sigue applied."""
    with db_fabrica("orbit_r3_suelta") as conn:
        _lote_applied_dos(conn)
        conn.commit()
        estados = {"c-0": "ENABLED", "c-1": "PAUSED"}
        puts = []
        ctx = _ctx_pausa(conn, httpx.MockTransport(_handler_estados(estados, puts)), "LP2")
        fl.reactiva_lote(ctx, "LP2", "dueno")
        assert puts == [("c-1", "ENABLED")]
        assert conn.execute("SELECT estado FROM fabrica_lote WHERE lote = 'LP2'").fetchone() == (
            "applied",
        )


@_skip_db
def test_r09r5_g9_pausa_a_medias_deja_actor():
    """R09-r5 B2b (G9): si la pausa falla a medias (PUT#2 rechazado),
    el actor ya quedo anotado antes del primer PUT: al graduar no se
    reenciende lo que el dueno quiso pausar."""
    with db_fabrica("orbit_i3_r5g9") as conn:
        _lote_applied_dos(conn)
        n_put = 0

        def handler(request):
            nonlocal n_put
            if request.url.path == "/sp/campaigns":
                n_put += 1
                if n_put == 2:
                    return httpx.Response(400, json={"code": "400", "details": "no"})
                return httpx.Response(
                    207, json={"campaigns": {"success": [{"index": 0}], "error": []}}
                )
            pedido = json.loads(request.content)["campaignIdFilter"]["include"][0]
            return httpx.Response(
                200, json={"campaigns": [{"campaignId": pedido, "state": "PAUSED", "name": "n"}]}
            )

        ctx = _ctx_pausa(conn, httpx.MockTransport(handler), "LP2")
        with pytest.raises(fd.Abortar):
            fl.pausar_lote(ctx, "LP2", "dueno")
        assert conn.execute(
            "SELECT pausado_por FROM fabrica_lote WHERE lote = 'LP2'"
        ).fetchone() == ("dueno",)


def test_r09r5_f05_put_timeout_declara_incierto():
    """R09-r5 B6 (F05, L3b): timeout del PUT de campana: el sello dice
    INCERTO (pudo aplicarse), no 'rechazado' ni 'fallo (red'.

    ARREGLOS 05 D: `_put_estado_campana` ya no levanta —devuelve el ack para
    que el paso conserve su ID y la conciliacion lo lea—, asi que el INCERTO
    lo declara el dueno del ledger al sellar."""

    def _expira(request):
        if request.url.host == "api.amazon.com":
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
        raise httpx.ReadTimeout("simulado", request=request)

    escritor = AdsWriteClient(
        _CREDS,
        platform="amazon_mx",
        profile_id=101,
        modo_confirmado="live",
        transport=httpx.MockTransport(_expira),
        sleep=lambda _s: None,
    )
    ack = fm._put_estado_campana(fm._Ctx(escritor, None, 101, None, "L1"), "c-1", "PAUSED")
    assert ack["status"] == "excepcion"

    conn = _ConnFalsa(secuencia=None)
    ctx = fm._Ctx(escritor, None, 101, conn, "L1")
    with pytest.raises(fd.Abortar, match="INCERTO"):
        fm._aplica_estado_campana_con_ledger(
            ctx, "exact", "c-1", "PAUSED", descripcion="pausar", evento_log="cambio_estado"
        )
    sellos = [p for s, p in conn.escrituras if "fabrica_lote_paso" in s.lower()]
    assert len(sellos) == 2, "un INSERT del paso y un UPDATE de sello"
    (external, ack_json, _readback, _paso) = sellos[1]
    assert external == "c-1" and json.loads(ack_json)["status"] == "excepcion"


def test_arreglos04_w_n_la_terminal_rechaza_un_presupuesto_que_no_cabe(monkeypatch):
    """W-N: la terminal conserva el rango tecnico de ParametrosRol (la web):
    un monto como 1e26 no llega a la previa ni a monto_wire."""
    conn = _ConnFalsa(
        settings={"ads_target_fraccion_margen_amazon_mx": "0.5"},
        publicaciones=[FILA_PUBLICACION],
        biblioteca=([], []),
    )
    _frontera_lectura(monkeypatch, conn)
    monkeypatch.setattr(sys, "argv", ["fabrica_campanas.py", *_con_presupuesto(ARGS_BASE, "1e26")])
    with pytest.raises(fd.Abortar, match="fuera del rango permitido"):
        fc.main()
    assert conn.escrituras == [] and conn.closes >= 1
