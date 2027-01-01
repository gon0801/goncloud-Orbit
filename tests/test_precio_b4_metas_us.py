"""Bloque B.4 y prueba B7: herramienta de metas de US y cortes del despliegue.

La entrada real es `tools/ventas_b_metas_us.py` (foto y calcula, solo lectura)
y su salida de CSV entra tal cual en `tools/precio_goal.py`. Los cortes de los
pasos 2 a 6 y de la reversa corren muestras, estimacion y `app.cli precio` en
ese orden: ninguna publicacion de US se decide. Despues del commit del paso 6
solo se decide con cuenta nueva y con el P* de la foto.
"""

from __future__ import annotations

import csv
import json
import os
import re
import subprocess
import sys
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from helpers.pg import db_desde_template
from psycopg.types.json import Json
from test_envio_muestras import _cargo_us, _desglose, _fx, _venta_us
from test_precio_corrida import SETTINGS as _SETTINGS_CORRIDA
from test_schema import _postgres_obligatorio_ausente

from app.estimacion_repository import persistir_escenario, sembrar_escenario_desde_refs
from app.precio.objetivo import precio_estrella

RAIZ = Path(__file__).resolve().parents[1]
TOOL = "tools/ventas_b_metas_us.py"
PRECIO_GOAL = "tools/precio_goal.py"
GO_PUNTO_9 = "punto 9 encargo ventas-costos-ganancias: metas US en el mismo cambio"

_skip_sin_pg = pytest.mark.skipif(
    _postgres_obligatorio_ausente(),
    reason="sin Postgres utilizable en ORBIT_TEST_DSN/localhost:5432",
)

_POLITICA_B4 = {
    "iva_divisor": "1",
    "isr_tasa": "0.02",
    "retencion_iva_tasa": "0.03",
    "referral_fee_iva_multiplicador": "1",
    "logistica": "0",
    "logistica_semantica": "L sale de precio_envio_muestra, no de esta constante",
    "precio_incluye_iva": False,
    "fee_tax_amount_requiere_politica": True,
}

_SETTINGS = {
    **_SETTINGS_CORRIDA,
    "precio_modo_global": "shadow",
    "precio_modo_universo": {"amazon_us/fbm": "shadow"},
}


def _env_tool(dsn: str) -> dict[str, str]:
    env = dict(os.environ)
    muerta = "postgresql://orbit:orbit@127.0.0.1:1/nula"
    env["ORBIT_DSN_READ"] = dsn
    env["ORBIT_DSN_ADMIN"] = muerta
    env["ORBIT_DSN_DECIDE"] = muerta
    env.pop("ORBIT_PG_HOST", None)
    env["PYTHONPATH"] = RAIZ.as_posix()
    return env


def _tool(*args, dsn: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, TOOL, *args],
        capture_output=True,
        text=True,
        cwd=RAIZ,
        env=_env_tool(dsn),
    )


def _precio_goal(*args, dsn: str) -> subprocess.CompletedProcess:
    env = _env_tool(dsn)
    env["ORBIT_DSN_ADMIN"] = dsn
    env["ORBIT_DSN_READ"] = "postgresql://orbit:orbit@127.0.0.1:1/nula"
    return subprocess.run(
        [sys.executable, PRECIO_GOAL, *args],
        capture_output=True,
        text=True,
        cwd=RAIZ,
        env=env,
    )


def _huella(salida: str) -> str:
    encontrada = re.search(r"huella: ([0-9a-f]+)", salida)
    assert encontrada is not None, salida
    return encontrada.group(1)


def _aplica_cierre(dsn: str, csv_path: Path) -> None:
    seco = _precio_goal("--csv", str(csv_path), "--cerrar", dsn=dsn)
    assert seco.returncode == 0, seco.stderr
    res = _precio_goal(
        "--csv",
        str(csv_path),
        "--cerrar",
        "--acepto-mutacion-real",
        "--huella",
        _huella(seco.stdout),
        dsn=dsn,
    )
    assert res.returncode == 0, res.stderr


def _aplica_siembra(dsn: str, csv_path: Path, mode: str, confirmar=()) -> None:
    args = ["--csv", str(csv_path), "--mode", mode]
    for lid in confirmar:
        args += ["--confirmar-salto", str(lid)]
    seco = _precio_goal(*args, dsn=dsn)
    assert seco.returncode == 0, seco.stderr
    muta = [*args, "--acepto-mutacion-real", "--huella", _huella(seco.stdout)]
    if mode == "live":
        muta += ["--go", GO_PUNTO_9]
    res = _precio_goal(*muta, dsn=dsn)
    assert res.returncode == 0, res.stderr


def _csv_rows(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8-sig") as archivo:
        return list(csv.DictReader(archivo))


def _muestra(
    conn,
    producto: int,
    *,
    valor: str,
    moneda: str,
    cobrado: str | None,
    regla: str,
    dia: date,
) -> int:
    return conn.execute(
        "INSERT INTO precio_envio_muestra (product_id, platform, canal, ventana_desde,"
        " ventana_hasta, envios, percentil, valor, valor_currency, mediana,"
        " mediana_currency, p90, p90_currency, maximo, maximo_currency, origen,"
        " familia_id, donantes, regla_version, cobrado_n, cobrado_mediana,"
        " cobrado_mediana_currency)"
        " VALUES (%s, 'amazon_us', 'fbm', %s, %s, 4, 'mediana', %s, %s, %s, %s,"
        " %s, %s, %s, %s, 'propio', NULL, NULL, %s, %s, %s, %s) RETURNING id",
        (
            producto,
            dia - timedelta(days=30),
            dia,
            Decimal(valor),
            moneda,
            Decimal(valor),
            moneda,
            Decimal(valor),
            moneda,
            Decimal(valor),
            moneda,
            regla,
            4 if cobrado is not None else None,
            None if cobrado is None else Decimal(cobrado),
            moneda if cobrado is not None else None,
        ),
    ).fetchone()[0]


def _mundo(conn, specs: list[dict]) -> dict[int, dict]:
    """Listings US con cuenta vieja (sin envio_cobrado) y meta vigente."""
    hoy = conn.execute("SELECT (now() AT TIME ZONE 'UTC')::date").fetchone()[0]
    ahora = conn.execute("SELECT now()").fetchone()[0]
    conn.execute(
        "INSERT INTO config_version (label, settings) VALUES ('b4', %s)",
        (Json(dict(_SETTINGS)),),
    )
    conn.execute(
        "UPDATE estimacion_politica_version SET valid_to = GREATEST(valid_from, %s)"
        " WHERE universo = 'amazon_us/fbm' AND valid_to IS NULL",
        (hoy,),
    )
    politica = specs[0].get("politica", _POLITICA_B4)
    conn.execute(
        "INSERT INTO estimacion_politica_version"
        " (created_at, label, universo, formula_version, settings, valid_from)"
        " VALUES (%s, 'b4', 'amazon_us/fbm', 'S4', %s, %s)",
        (ahora, Json(dict(politica)), hoy - timedelta(days=30)),
    )
    run_costo = conn.execute(
        "INSERT INTO ingest_run (source, started_at, finished_at, ok)"
        " VALUES ('accounting_sku_costs', %s, %s, true) RETURNING id",
        (ahora, ahora),
    ).fetchone()[0]
    dia_ledger = hoy - timedelta(days=5)
    _fx(conn, dia_ledger, "20")
    run_ledger = conn.execute(
        "INSERT INTO ingest_run (source) VALUES ('b4') RETURNING id"
    ).fetchone()[0]
    refs: dict[int, dict] = {}
    for indice, spec in enumerate(specs):
        sku = spec.get("sku", f"SKU-B4-{indice}")
        ext = spec.get("ext", f"B0B4US{indice:04d}")
        precio = Decimal(spec.get("price", "60.0000"))
        referral = Decimal(spec.get("referral", "9.0000"))
        costo = Decimal(spec.get("cost", "20.0000"))
        envio_viejo = Decimal(spec.get("old_envio", "10.0000"))
        envio_nuevo = Decimal(spec.get("new_envio", "12.0000"))
        cobro_nuevo = Decimal(spec.get("new_cobro", "8.0000"))
        goal = Decimal(spec.get("goal", "0.3000"))
        mode = spec.get("mode", "shadow")
        pid = conn.execute(
            "INSERT INTO product (odoo_sku, name) VALUES (%s, 'Producto B4') RETURNING id",
            (f"P-{sku}",),
        ).fetchone()[0]
        lid = conn.execute(
            "INSERT INTO listing (product_id, platform, external_id, seller_sku)"
            " VALUES (%s, 'amazon_us', %s, %s) RETURNING id",
            (pid, ext, sku),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO sku_cost (product_id, cost_amount, cost_currency, includes_tax,"
            " valid_from, ingest_run_id) VALUES (%s, %s, 'USD', false, %s, %s)",
            (pid, costo, hoy - timedelta(days=30), run_costo),
        )
        fp = f"fp-{sku}"
        oid = conn.execute(
            "INSERT INTO estimacion_oferta_observation"
            " (listing_id, platform, seller_sku, asin, canal, price_amount, price_currency,"
            "  fetched_at, observed_at, source_event_id, canonical_input, context_fingerprint)"
            " VALUES (%s, 'amazon_us', %s, %s, 'fbm', %s, 'USD', %s, %s, %s, '{}'::jsonb, %s)"
            " RETURNING id",
            (lid, sku, ext, precio, ahora, ahora, f"oferta-{sku}", fp),
        ).fetchone()[0]
        fid = conn.execute(
            "INSERT INTO estimacion_fee_observation"
            " (oferta_observation_id, listing_id, platform, seller_sku, asin, canal,"
            "  quoted_price_amount, quoted_price_currency, total_fees, fee_details,"
            "  fees_estimated_at, fetched_at, observed_at, estado, source_event_id,"
            "  canonical_input, context_fingerprint)"
            " VALUES (%s, %s, 'amazon_us', %s, %s, 'fbm', %s, 'USD', %s, %s, %s, %s, %s,"
            " 'success', %s, '{}'::jsonb, %s) RETURNING id",
            (
                oid,
                lid,
                sku,
                ext,
                precio,
                referral,
                Json([{"fee_type": "ReferralFee", "final_fee": str(referral)}]),
                ahora,
                ahora,
                ahora,
                f"fee-{sku}",
                fp,
            ),
        ).fetchone()[0]
        _muestra(
            conn,
            pid,
            valor=str(envio_viejo),
            moneda="USD",
            cobrado="0",
            regla="b1.0",
            dia=hoy,
        )
        observado = conn.execute("SELECT now()").fetchone()[0]
        esc = sembrar_escenario_desde_refs(
            conn,
            listing_id=lid,
            oferta_observation_id=oid,
            fee_observation_id=fid,
            valoracion_date=hoy,
            observed_at=observado,
        )
        assert esc.estado == "disponible"
        esc = replace(
            esc, componentes=[c for c in esc.componentes if c["nombre"] != "envio_cobrado"]
        )
        persistir_escenario(conn, esc)
        _muestra(conn, pid, valor="200.0000", moneda="MXN", cobrado=None, regla="f2.1", dia=hoy)
        conn.execute(
            "INSERT INTO precio_goal (listing_id, platform, margen_goal_pct, mode,"
            " valid_from, creado_por, go_literal)"
            " VALUES (%s, 'amazon_us', %s, %s, %s, 'test', %s)",
            (lid, goal, mode, hoy - timedelta(days=30), "go-b4" if mode == "live" else None),
        )
        conn.execute(
            "INSERT INTO spapi_price_observation (asin, platform, metric_date, observed_at,"
            " own_listing_price, own_listing_currency, buy_box_is_own)"
            " VALUES (%s, 'amazon_us', %s, %s, %s, 'USD', true)",
            (ext, hoy, ahora, precio),
        )
        conn.execute(
            "INSERT INTO spapi_listing_estado_observation (seller_sku, platform, status,"
            " api_version, observed_at, our_price, our_price_currency, descuento_estado)"
            " VALUES (%s, 'amazon_us', 'BUYABLE', '2021-08-01', %s, NULL, NULL, 'ninguno')",
            (sku, ahora),
        )
        if spec.get("ledger", True):
            orden = f"b4-{sku}"
            evento = _venta_us(conn, run_ledger, orden=orden, producto=pid, dia=dia_ledger)
            _desglose(conn, evento, run_ledger, cobro=str(cobro_nuevo))
            _cargo_us(
                conn,
                run_ledger,
                orden=orden,
                fuente="mfn_postage",
                monto=str(-envio_nuevo * Decimal("20")),
                dia=dia_ledger,
            )
        refs[lid] = {
            "product_id": pid,
            "sku": sku,
            "ext": ext,
            "oferta": oid,
            "fee": fid,
            "mode": mode,
        }
    return refs


def _corre_muestras(monkeypatch, dsn: str) -> None:
    from app.envio_muestras import main as main_muestras

    monkeypatch.setenv("ORBIT_DSN_DECIDE", dsn)
    assert main_muestras(["--platform", "amazon_us", "--canal", "fbm"]) == 0


def _corre_estimacion(conn, refs: dict[int, dict], *, solo: set[int] | None = None) -> None:
    hoy = conn.execute("SELECT (now() AT TIME ZONE 'UTC')::date").fetchone()[0]
    for lid, r in refs.items():
        if solo is not None and lid not in solo:
            continue
        observado = conn.execute("SELECT now()").fetchone()[0]
        esc = sembrar_escenario_desde_refs(
            conn,
            listing_id=lid,
            oferta_observation_id=r["oferta"],
            fee_observation_id=r["fee"],
            valoracion_date=hoy,
            observed_at=observado,
        )
        persistir_escenario(conn, esc)


def _corre_precio(monkeypatch, capsys, dsn: str) -> None:
    import app.cli as cli_mod
    from app import precio_avisos

    monkeypatch.setenv("ORBIT_DSN_DECIDE", dsn)
    monkeypatch.setattr(cli_mod, "_clientes_precio", lambda platform: (None, None, None, None))
    monkeypatch.setattr(precio_avisos, "avisar_precio", lambda *a, **k: None)
    codigo = cli_mod.main(["precio", "--platform", "amazon_us"])
    salida = capsys.readouterr()
    assert codigo == 0, salida.err


def _decisiones(conn) -> list[tuple]:
    return conn.execute(
        "SELECT listing_id, resultado, motivo FROM precio_decision"
        " WHERE platform = 'amazon_us' ORDER BY listing_id, id"
    ).fetchall()


def _p_star_de_insumos(insumos: dict, goal: Decimal, *, envio: Decimal, cobrado: Decimal):
    return precio_estrella(
        Decimal(insumos["costo"]),
        Decimal(insumos["fijo"]),
        envio,
        Decimal(insumos["isr_tasa"]),
        goal,
        Decimal(insumos["iva_divisor"]),
        bool(insumos["incluye_iva"]),
        Decimal(insumos["ref"]),
        cobrado=cobrado,
    )


def _preparar_hasta(conn, dsn, tmp_path, monkeypatch, *, paso: str):
    refs = _mundo(
        conn,
        [
            {"sku": "SKU-B4-A", "ext": "B0B4US0001", "mode": "live"},
            {"sku": "SKU-B4-B", "ext": "B0B4US0002", "mode": "shadow"},
        ],
    )
    foto_dir = tmp_path / "foto"
    hecho = _tool("--foto", "--dir", str(foto_dir), dsn=dsn)
    assert hecho.returncode == 0, hecho.stderr
    _aplica_cierre(dsn, foto_dir / "cerrar_us.csv")
    if paso in ("2", "3"):
        return refs, foto_dir, None
    _corre_muestras(monkeypatch, dsn)
    if paso == "4":
        return refs, foto_dir, None
    _corre_estimacion(conn, refs)
    if paso == "5":
        return refs, foto_dir, None
    calcula = _tool("--calcula", "--dir", str(foto_dir), dsn=dsn)
    assert calcula.returncode == 0, calcula.stderr
    return refs, foto_dir, calcula


@_skip_sin_pg
def test_b7_dir_dentro_del_repo_aborta():
    res = _tool(
        "--foto",
        "--dir",
        str(RAIZ / ".interno" / "b4-repo"),
        dsn="postgresql://orbit:orbit@127.0.0.1:1/nula",
    )
    assert res.returncode == 2
    assert "FUERA del repo" in res.stderr
    assert not (RAIZ / ".interno" / "b4-repo").exists()


@_skip_sin_pg
@pytest.mark.parametrize("paso", ["2", "3", "4", "5", "6_antes"])
def test_b7_corte_pasos_2_a_6_no_decide(paso, tmp_path, monkeypatch, capsys):
    with db_desde_template(f"orbit_b4_corte_{paso}", autocommit=True) as (conn, dsn):
        refs, _foto_dir, _calc = _preparar_hasta(conn, dsn, tmp_path, monkeypatch, paso=paso)
        _corre_muestras(monkeypatch, dsn)
        _corre_estimacion(conn, refs)
        _corre_precio(monkeypatch, capsys, dsn)
        assert _decisiones(conn) == []
        assert (
            conn.execute(
                "SELECT count(*) FROM precio_decision"
                " WHERE platform = 'amazon_us' AND resultado IN ('subir', 'bajar', 'mantener')"
            ).fetchone()[0]
            == 0
        )


@_skip_sin_pg
def test_b7_foto_calcula_conserva_p_y_respeta_banda(tmp_path, monkeypatch):
    with db_desde_template("orbit_b4_ok", autocommit=True) as (conn, dsn):
        refs = _mundo(
            conn,
            [
                {"sku": "SKU-B4-A", "ext": "B0B4US0001", "mode": "live"},
                {"sku": "SKU-B4-B", "ext": "B0B4US0002", "mode": "shadow"},
            ],
        )
        foto_dir = tmp_path / "foto"
        antes = conn.execute("SELECT count(*) FROM precio_goal").fetchone()[0]
        res = _tool("--foto", "--dir", str(foto_dir), dsn=dsn)
        assert res.returncode == 0, res.stderr
        assert conn.execute("SELECT count(*) FROM precio_goal").fetchone()[0] == antes
        foto = json.loads((foto_dir / "foto_metas_us.json").read_text(encoding="utf-8"))
        assert len(foto["metas"]) == 2
        assert sorted(m["mode"] for m in foto["metas"]) == ["live", "shadow"]
        assert {m["goal_pct"] for m in foto["metas"]} == {"30.00"}
        cerrar = _csv_rows(foto_dir / "cerrar_us.csv")
        assert {r["listing_id"] for r in cerrar} == {str(lid) for lid in refs}
        _aplica_cierre(dsn, foto_dir / "cerrar_us.csv")
        assert (
            conn.execute(
                "SELECT count(*) FROM v_precio_goal_vigente WHERE platform = 'amazon_us'"
            ).fetchone()[0]
            == 0
        )
        _corre_muestras(monkeypatch, dsn)
        _corre_estimacion(conn, refs)
        antes = conn.execute("SELECT count(*) FROM precio_goal").fetchone()[0]
        calc = _tool("--calcula", "--dir", str(foto_dir), dsn=dsn)
        assert calc.returncode == 0, calc.stderr
        assert conn.execute("SELECT count(*) FROM precio_goal").fetchone()[0] == antes
        assert "metas=2" in calc.stdout
        assert "P*_max_diff=" in calc.stdout
        assert "rango=" in calc.stdout
        assert "60.00" not in calc.stdout
        live = _csv_rows(foto_dir / "sembrar_live.csv")
        shadow = _csv_rows(foto_dir / "sembrar_shadow.csv")
        assert [r["platform"] for r in live + shadow] == ["amazon_us", "amazon_us"]
        assert {r["goal_pct"] for r in live + shadow} == {"34.71"}
        # El P* de la foto se conserva a menos de 0.05 USD con la meta nueva.
        difs = []
        for meta in foto["metas"]:
            goal_nuevo = Decimal("0.3471")
            p_nuevo = _p_star_de_insumos(
                meta["insumos"],
                goal_nuevo,
                envio=Decimal("12"),
                cobrado=Decimal("8"),
            )
            difs.append(abs(p_nuevo - Decimal(meta["p_star"])))
        assert max(difs) <= Decimal("0.05")
        _aplica_siembra(dsn, foto_dir / "sembrar_live.csv", "live")
        _aplica_siembra(dsn, foto_dir / "sembrar_shadow.csv", "shadow")
        vigentes = conn.execute(
            "SELECT listing_id, margen_goal_pct, mode::text FROM v_precio_goal_vigente"
            " WHERE platform = 'amazon_us' ORDER BY listing_id"
        ).fetchall()
        assert [(v[1], v[2]) for v in vigentes] == [
            (Decimal("0.3471"), "live"),
            (Decimal("0.3471"), "shadow"),
        ]
        snapshot = conn.execute(
            "SELECT id, listing_id, margen_goal_pct, mode::text, valid_to FROM precio_goal"
            " ORDER BY id"
        ).fetchall()
        rep = _tool("--calcula", "--dir", str(foto_dir), dsn=dsn)
        assert rep.returncode == 2
        assert (
            conn.execute(
                "SELECT id, listing_id, margen_goal_pct, mode::text, valid_to FROM precio_goal"
                " ORDER BY id"
            ).fetchall()
            == snapshot
        )


@_skip_sin_pg
def test_b7_reintento_de_foto_tras_sembrar_un_solo_modo_no_pisa(tmp_path, monkeypatch):
    """Repetir --foto con metas vigentes de un modo aborta y deja la foto original."""
    with db_desde_template("orbit_b4_refoto", autocommit=True) as (conn, dsn):
        refs = _mundo(
            conn,
            [
                {"sku": "SKU-B4-A", "ext": "B0B4US0001", "mode": "live"},
                {"sku": "SKU-B4-B", "ext": "B0B4US0002", "mode": "shadow"},
            ],
        )
        a, b = list(refs)
        foto_dir = tmp_path / "foto"
        assert _tool("--foto", "--dir", str(foto_dir), dsn=dsn).returncode == 0
        ruta_foto = foto_dir / "foto_metas_us.json"
        ruta_cerrar = foto_dir / "cerrar_us.csv"
        foto_antes = ruta_foto.read_bytes()
        cerrar_antes = ruta_cerrar.read_bytes()
        _aplica_cierre(dsn, ruta_cerrar)
        _corre_muestras(monkeypatch, dsn)
        _corre_estimacion(conn, refs)
        calc = _tool("--calcula", "--dir", str(foto_dir), dsn=dsn)
        assert calc.returncode == 0, calc.stderr
        _aplica_siembra(dsn, foto_dir / "sembrar_live.csv", "live")
        vigentes = conn.execute(
            "SELECT listing_id FROM v_precio_goal_vigente WHERE platform = 'amazon_us'"
        ).fetchall()
        assert [int(v[0]) for v in vigentes] == [a]
        res = _tool("--foto", "--dir", str(foto_dir), dsn=dsn)
        assert res.returncode == 2
        assert "ya hay una foto" in res.stderr
        assert "no se toco" in res.stderr
        assert "otro --dir" in res.stderr
        assert ruta_foto.read_bytes() == foto_antes
        assert ruta_cerrar.read_bytes() == cerrar_antes
        foto = json.loads(foto_antes.decode("utf-8"))
        assert sorted(m["mode"] for m in foto["metas"]) == ["live", "shadow"]
        assert {m["goal_pct"] for m in foto["metas"]} == {"30.00"}
        _aplica_siembra(dsn, foto_dir / "sembrar_shadow.csv", "shadow")
        vigentes = conn.execute(
            "SELECT listing_id, mode::text FROM v_precio_goal_vigente"
            " WHERE platform = 'amazon_us' ORDER BY listing_id"
        ).fetchall()
        assert [(int(v[0]), v[1]) for v in vigentes] == [(a, "live"), (b, "shadow")]


@_skip_sin_pg
def test_b7_falta_un_insumo_de_una_no_escribe_csv(tmp_path, monkeypatch):
    with db_desde_template("orbit_b4_falta", autocommit=True) as (conn, dsn):
        refs = _mundo(
            conn,
            [
                {"sku": "SKU-B4-A", "ext": "B0B4US0001", "mode": "shadow"},
                {"sku": "SKU-B4-B", "ext": "B0B4US0002", "mode": "shadow"},
            ],
        )
        foto_dir = tmp_path / "foto"
        assert _tool("--foto", "--dir", str(foto_dir), dsn=dsn).returncode == 0
        _aplica_cierre(dsn, foto_dir / "cerrar_us.csv")
        _corre_muestras(monkeypatch, dsn)
        _corre_estimacion(conn, refs)
        ruta = foto_dir / "foto_metas_us.json"
        foto = json.loads(ruta.read_text(encoding="utf-8"))
        del foto["metas"][0]["insumos"]["costo"]
        ruta.write_text(json.dumps(foto), encoding="utf-8")
        res = _tool("--calcula", "--dir", str(foto_dir), dsn=dsn)
        assert res.returncode == 2
        assert not (foto_dir / "sembrar_shadow.csv").exists()
        assert (
            conn.execute(
                "SELECT count(*) FROM v_precio_goal_vigente WHERE platform = 'amazon_us'"
            ).fetchone()[0]
            == 0
        )


@_skip_sin_pg
@pytest.mark.parametrize("variante", ["pesos", "sin_cobro"])
def test_b7_muestra_en_pesos_o_sin_cobro_de_una_no_escribe_csv(variante, tmp_path, monkeypatch):
    """La ultima muestra de una publicacion no sirve (como en produccion): ninguna CSV."""
    with db_desde_template(f"orbit_b4_muestra_{variante}", autocommit=True) as (conn, dsn):
        refs = _mundo(
            conn,
            [
                {"sku": "SKU-B4-A", "ext": "B0B4US0001", "mode": "shadow"},
                {"sku": "SKU-B4-B", "ext": "B0B4US0002", "mode": "shadow"},
            ],
        )
        foto_dir = tmp_path / "foto"
        assert _tool("--foto", "--dir", str(foto_dir), dsn=dsn).returncode == 0
        _aplica_cierre(dsn, foto_dir / "cerrar_us.csv")
        _corre_muestras(monkeypatch, dsn)
        b = list(refs)[1]
        hoy = conn.execute("SELECT (now() AT TIME ZONE 'UTC')::date").fetchone()[0]
        if variante == "pesos":
            _muestra(
                conn,
                refs[b]["product_id"],
                valor="200.0000",
                moneda="MXN",
                cobrado="8.0000",
                regla="b1.0",
                dia=hoy,
            )
        else:
            _muestra(
                conn,
                refs[b]["product_id"],
                valor="12.0000",
                moneda="USD",
                cobrado=None,
                regla="b1.0",
                dia=hoy,
            )
        _corre_estimacion(conn, refs)
        res = _tool("--calcula", "--dir", str(foto_dir), dsn=dsn)
        assert res.returncode == 2
        assert not (foto_dir / "sembrar_shadow.csv").exists()
        assert (
            conn.execute(
                "SELECT count(*) FROM v_precio_goal_vigente WHERE platform = 'amazon_us'"
            ).fetchone()[0]
            == 0
        )


@_skip_sin_pg
def test_b7_aborta_si_meta_nueva_sale_de_banda(tmp_path, monkeypatch):
    with db_desde_template("orbit_b4_banda", autocommit=True) as (conn, dsn):
        refs = _mundo(
            conn,
            [
                {
                    "sku": "SKU-B4-A",
                    "ext": "B0B4US0001",
                    "mode": "shadow",
                    "price": "120.0000",
                    "referral": "18.0000",
                    "goal": "0.5500",
                    "new_cobro": "25.0000",
                }
            ],
        )
        foto_dir = tmp_path / "foto"
        assert _tool("--foto", "--dir", str(foto_dir), dsn=dsn).returncode == 0
        _aplica_cierre(dsn, foto_dir / "cerrar_us.csv")
        _corre_muestras(monkeypatch, dsn)
        _corre_estimacion(conn, refs)
        res = _tool("--calcula", "--dir", str(foto_dir), dsn=dsn)
        assert res.returncode == 2
        assert "banda" in res.stderr.lower()
        assert not (foto_dir / "sembrar_shadow.csv").exists()


@_skip_sin_pg
def test_b7_aborta_si_p_star_se_mueve_mas_de_005(tmp_path, monkeypatch):
    politica = {
        **_POLITICA_B4,
        "isr_tasa": "0.49",
        "retencion_iva_tasa": "0",
    }
    with db_desde_template("orbit_b4_dif", autocommit=True) as (conn, dsn):
        refs = _mundo(
            conn,
            [
                {
                    "sku": "SKU-B4-A",
                    "ext": "B0B4US0001",
                    "mode": "shadow",
                    "price": "100.0000",
                    "referral": "1.0000",
                    "cost": "1.0000",
                    "old_envio": "4.0000",
                    "new_envio": "4.0000",
                    "new_cobro": "0.0834",
                    "goal": "0.4500",
                    "politica": politica,
                }
            ],
        )
        foto_dir = tmp_path / "foto"
        assert _tool("--foto", "--dir", str(foto_dir), dsn=dsn).returncode == 0
        _aplica_cierre(dsn, foto_dir / "cerrar_us.csv")
        _corre_muestras(monkeypatch, dsn)
        _corre_estimacion(conn, refs)
        res = _tool("--calcula", "--dir", str(foto_dir), dsn=dsn)
        assert res.returncode == 2
        assert "0.05" in res.stderr or "P*" in res.stderr
        assert not (foto_dir / "sembrar_shadow.csv").exists()


@_skip_sin_pg
def test_b7_paso_6_solo_decide_con_cuenta_nueva(tmp_path, monkeypatch, capsys):
    with db_desde_template("orbit_b4_paso6", autocommit=True) as (conn, dsn):
        refs = _mundo(
            conn,
            [
                {"sku": "SKU-B4-A", "ext": "B0B4US0001", "mode": "live"},
                {"sku": "SKU-B4-B", "ext": "B0B4US0002", "mode": "shadow"},
                {"sku": "SKU-B4-C", "ext": "B0B4US0003", "mode": "live"},
            ],
        )
        a, b, c = list(refs)
        foto_dir = tmp_path / "foto"
        assert _tool("--foto", "--dir", str(foto_dir), dsn=dsn).returncode == 0
        _aplica_cierre(dsn, foto_dir / "cerrar_us.csv")
        _corre_muestras(monkeypatch, dsn)
        _corre_estimacion(conn, refs, solo={a, b})
        calc = _tool("--calcula", "--dir", str(foto_dir), dsn=dsn)
        assert calc.returncode == 0, calc.stderr
        assert "cuenta_nueva=2 cuenta_vieja=1" in calc.stdout
        _aplica_siembra(dsn, foto_dir / "sembrar_live.csv", "live", confirmar=(c,))
        _aplica_siembra(dsn, foto_dir / "sembrar_shadow.csv", "shadow")
        _corre_precio(monkeypatch, capsys, dsn)
        filas = dict((lid, (res, mot)) for lid, res, mot in _decisiones(conn))
        assert filas[a][0] == "mantener" and filas[a][1] == "en_tolerancia"
        assert filas[b][0] == "mantener" and filas[b][1] == "en_tolerancia"
        assert filas[c] == ("no_evaluado", "envio_sin_historia")


@_skip_sin_pg
def test_b7_al_aparecer_cuenta_nueva_se_decide_con_el_p_de_la_foto(tmp_path, monkeypatch, capsys):
    with db_desde_template("orbit_b4_c_nueva", autocommit=True) as (conn, dsn):
        refs = _mundo(
            conn,
            [
                {"sku": "SKU-B4-A", "ext": "B0B4US0001", "mode": "live"},
                {"sku": "SKU-B4-B", "ext": "B0B4US0002", "mode": "shadow"},
                {"sku": "SKU-B4-C", "ext": "B0B4US0003", "mode": "live"},
            ],
        )
        a, b, c = list(refs)
        foto_dir = tmp_path / "foto"
        assert _tool("--foto", "--dir", str(foto_dir), dsn=dsn).returncode == 0
        foto = json.loads((foto_dir / "foto_metas_us.json").read_text(encoding="utf-8"))
        _aplica_cierre(dsn, foto_dir / "cerrar_us.csv")
        _corre_muestras(monkeypatch, dsn)
        _corre_estimacion(conn, refs)
        calc = _tool("--calcula", "--dir", str(foto_dir), dsn=dsn)
        assert calc.returncode == 0, calc.stderr
        _aplica_siembra(dsn, foto_dir / "sembrar_live.csv", "live")
        _aplica_siembra(dsn, foto_dir / "sembrar_shadow.csv", "shadow")
        _corre_precio(monkeypatch, capsys, dsn)
        filas = dict((lid, (res, mot)) for lid, res, mot in _decisiones(conn))
        assert filas[c][0] == "mantener" and filas[c][1] == "en_tolerancia"
        meta_c = next(m for m in foto["metas"] if m["listing_id"] == c)
        p_nuevo = _p_star_de_insumos(
            meta_c["insumos"], Decimal("0.3471"), envio=Decimal("12"), cobrado=Decimal("8")
        )
        assert abs(p_nuevo - Decimal(meta_c["p_star"])) <= Decimal("0.05")


@_skip_sin_pg
def test_b7_corte_en_la_reversa_no_decide(tmp_path, monkeypatch, capsys):
    with db_desde_template("orbit_b4_reversa", autocommit=True) as (conn, dsn):
        refs = _mundo(
            conn,
            [
                {"sku": "SKU-B4-A", "ext": "B0B4US0001", "mode": "shadow"},
                {"sku": "SKU-B4-B", "ext": "B0B4US0002", "mode": "shadow"},
            ],
        )
        foto_dir = tmp_path / "foto"
        assert _tool("--foto", "--dir", str(foto_dir), dsn=dsn).returncode == 0
        _aplica_cierre(dsn, foto_dir / "cerrar_us.csv")
        _corre_muestras(monkeypatch, dsn)
        _corre_estimacion(conn, refs)
        assert _tool("--calcula", "--dir", str(foto_dir), dsn=dsn).returncode == 0
        _aplica_siembra(dsn, foto_dir / "sembrar_shadow.csv", "shadow")
        # Reversa: cerrar las metas vigentes de US (corte a mitad de la reversa).
        cerrar = tmp_path / "reversa_cerrar.csv"
        with cerrar.open("w", newline="", encoding="utf-8") as archivo:
            escritor = csv.writer(archivo)
            escritor.writerow(["listing_id", "platform"])
            for lid in refs:
                escritor.writerow([lid, "amazon_us"])
        _aplica_cierre(dsn, cerrar)
        # Corte: seguido de muestras, estimacion y app.cli precio.
        _corre_muestras(monkeypatch, dsn)
        _corre_estimacion(conn, refs)
        _corre_precio(monkeypatch, capsys, dsn)
        assert _decisiones(conn) == []
